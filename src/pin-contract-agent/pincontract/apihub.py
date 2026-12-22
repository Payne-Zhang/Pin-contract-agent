"""多端点模型 API 路由（零第三方依赖，仅用标准库）。

只做一件事：把 OpenAI 兼容的 `/chat/completions` 调用发给一组可用端点。

两种模式：
  auto   —— 按 priority 排序逐个尝试；401/429/5xx/网络错误自动切下一个
  single —— 只调用 selected 指定的那个端点，不 fallback

硬约束：本模块不参与真值判定，不写任何 build/ 下的文件。
它只返回文本建议，供人决定是否采纳。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "model_api.json"

# 端点与模型名来自公开免费层资料，额度/模型会变，以各平台控制台为准。
# api_key 留空表示需要用户填写；也支持 "env:变量名" 从环境变量读取。
BUILTIN_PROVIDERS: list[dict[str, Any]] = [
    {
        "name": "siliconflow",
        "base_url": "https://api.siliconflow.cn/v1",
        "api_key": "",
        "model": "Qwen/Qwen3-8B",
        "enabled": True,
        "priority": 1,
        "note": "硅基流动，国内直连，部分模型永久免费",
    },
    {
        "name": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "",
        "model": "glm-4.7-flash",
        "enabled": True,
        "priority": 2,
        "note": "智谱 GLM Flash 系列长期免费",
    },
    {
        "name": "dashscope",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "",
        "model": "qwen-plus",
        "enabled": True,
        "priority": 3,
        "note": "阿里百炼，新用户有赠送额度",
    },
    {
        "name": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "",
        "model": "deepseek/deepseek-chat:free",
        "enabled": True,
        "priority": 4,
        "note": "聚合网关，:free 模型每天有免费次数",
    },
    {
        "name": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": "",
        "model": "llama-3.3-70b-versatile",
        "enabled": True,
        "priority": 5,
        "note": "Groq 免费开发者层，约 30 rpm",
    },
    {
        "name": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "api_key": "",
        "model": "gemini-2.0-flash",
        "enabled": True,
        "priority": 6,
        "note": "Google AI Studio OpenAI 兼容端点，免费层",
    },
    {
        "name": "mistral",
        "base_url": "https://api.mistral.ai/v1",
        "api_key": "",
        "model": "mistral-small-latest",
        "enabled": True,
        "priority": 7,
        "note": "Mistral La Plateforme 免费层",
    },
]


# 预设端点目录：给网页下拉框用。选平台即自动带出 base_url 与候选模型，
# 避免手抄 URL 出错（这是首次配置最常见的失败原因）。
# 模型名与额度以各平台控制台为准，这里只放「常见可选值」，允许用户自己改。
PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "name": "siliconflow",
        "label": "硅基流动 SiliconFlow（国内直连，有永久免费模型）",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": [
            "Qwen/Qwen3-8B",
            "Qwen/Qwen2.5-7B-Instruct",
            "THUDM/GLM-4-9B-0414",
            "deepseek-ai/DeepSeek-V3",
            "Qwen/Qwen2.5-72B-Instruct",
        ],
        "key_url": "https://cloud.siliconflow.cn/account/ak",
        "note": "注册后控制台 → API 密钥。Qwen3-8B 等小模型在免费额度内。",
    },
    {
        "name": "zhipu",
        "label": "智谱 AI 开放平台（GLM Flash 免费）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": [
            "glm-4.7-flash",
            "glm-4-flash",
            "glm-4-flash-250414",
            "glm-4-plus",
        ],
        "key_url": "https://open.bigmodel.cn/usercenter/apikeys",
        "note": "Flash 系列长期免费，适合做审查/草稿这类短任务。",
    },
    {
        "name": "dashscope",
        "label": "阿里百炼 DashScope（新用户赠额）",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-plus", "qwen-turbo", "qwen-max", "qwen3-8b"],
        "key_url": "https://bailian.console.aliyun.com/?tab=model#/api-key",
        "note": "OpenAI 兼容模式端点，注意 base_url 要带 compatible-mode。",
    },
    {
        "name": "openrouter",
        "label": "OpenRouter（聚合网关，:free 模型）",
        "base_url": "https://openrouter.ai/api/v1",
        "models": [
            "deepseek/deepseek-chat:free",
            "meta-llama/llama-3.3-70b-instruct:free",
            "qwen/qwen-2.5-72b-instruct:free",
            "google/gemma-2-9b-it:free",
        ],
        "key_url": "https://openrouter.ai/keys",
        "note": "模型名必须带 ':free' 后缀才走免费额度，额度按天重置。",
    },
    {
        "name": "groq",
        "label": "Groq（免费开发者层，速度极快）",
        "base_url": "https://api.groq.com/openai/v1",
        "models": [
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "qwen/qwen3-32b",
        ],
        "key_url": "https://console.groq.com/keys",
        "note": "免费层约 30 rpm，速率限制比额度更容易碰到。",
    },
    {
        "name": "gemini",
        "label": "Google Gemini（AI Studio 免费层）",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "models": ["gemini-2.0-flash", "gemini-2.0-flash-lite", "gemini-1.5-flash"],
        "key_url": "https://aistudio.google.com/apikey",
        "note": "OpenAI 兼容端点，base_url 结尾斜杠必须保留。国内直连通常需要代理。",
    },
    {
        "name": "mistral",
        "label": "Mistral La Plateforme（免费层）",
        "base_url": "https://api.mistral.ai/v1",
        "models": ["mistral-small-latest", "open-mistral-7b", "mistral-large-latest"],
        "key_url": "https://console.mistral.ai/api-keys/",
        "note": "免费层有速率上限，适合低频调用。",
    },
    {
        "name": "deepseek",
        "label": "DeepSeek 官方（价格低，无免费层）",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "key_url": "https://platform.deepseek.com/api_keys",
        "note": "按量计费，无免费额度；预算敏感时排在 auto 列表末尾。",
    },
    {
        "name": "custom",
        "label": "自定义（任意 OpenAI 兼容端点）",
        "base_url": "",
        "models": [],
        "key_url": "",
        "note": "本地 Ollama / LM Studio / vLLM 等，base_url 形如 http://127.0.0.1:11434/v1",
    },
]

PRESET_BY_NAME = {p["name"]: p for p in PROVIDER_PRESETS}


def provider_presets() -> list[dict[str, Any]]:
    """给网页下拉框用的预设列表（不含任何密钥）。"""
    return [{k: v for k, v in p.items()} for p in PROVIDER_PRESETS]


def default_config() -> dict[str, Any]:
    return {
        "_comment": "模型 API 配置。api_key 支持 'env:变量名'；不要把真实密钥提交到赛事包。",
        "mode": "auto",
        "selected": "siliconflow",
        "request": {"timeout": 20, "max_tokens": 1200, "temperature": 0.2},
        "providers": [dict(p) for p in BUILTIN_PROVIDERS],
    }


def load_config(path: Path | str | None = None) -> dict[str, Any]:
    p = Path(path) if path else DEFAULT_CONFIG
    if not p.is_file():
        return default_config()
    data = json.loads(p.read_text(encoding="utf-8"))
    data.setdefault("mode", "auto")
    data.setdefault("providers", [])
    data.setdefault("request", {})
    return data


def save_config(data: dict[str, Any], path: Path | str | None = None) -> Path:
    p = Path(path) if path else DEFAULT_CONFIG
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def mask_key(key: str) -> str:
    if not key:
        return "(未配置)"
    if key.startswith("env:"):
        return f"env:{key[4:]} ({'已设置' if os.environ.get(key[4:]) else '未设置'})"
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "*" * (len(key) - 8) + key[-4:]


def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """给网页用的脱敏视图：只回显密钥掩码，不回显原文。"""
    return {
        "mode": cfg.get("mode", "auto"),
        "selected": cfg.get("selected", ""),
        "request": cfg.get("request", {}),
        "presets": provider_presets(),
        "providers": [
            {
                **{k: v for k, v in p.items() if k != "api_key"},
                "label": PRESET_BY_NAME.get(str(p.get("name")), {}).get("label", ""),
                "models": PRESET_BY_NAME.get(str(p.get("name")), {}).get("models", []),
                "key_url": PRESET_BY_NAME.get(str(p.get("name")), {}).get("key_url", ""),
                "has_key": bool(resolve_key(p)),
                "api_key_mask": mask_key(str(p.get("api_key", ""))),
            }
            for p in cfg.get("providers", [])
        ],
    }


def resolve_key(provider: dict[str, Any]) -> str:
    raw = str(provider.get("api_key") or "")
    if raw.startswith("env:"):
        return os.environ.get(raw[4:], "")
    return raw


@dataclass
class ChatResult:
    text: str
    provider: str
    model: str
    attempts: list[dict[str, str]] = field(default_factory=list)


class AllProvidersFailed(RuntimeError):
    pass


def _call_one(provider: dict[str, Any], messages: list[dict[str, str]], req_cfg: dict[str, Any]) -> str:
    base = str(provider.get("base_url") or "").rstrip("/")
    if not base:
        raise ValueError("端点缺少 base_url")
    url = base + "/chat/completions"
    key = resolve_key(provider)
    payload: dict[str, Any] = {
        "model": provider.get("model") or "",
        "messages": messages,
        "temperature": float(req_cfg.get("temperature", 0.2)),
        "max_tokens": int(req_cfg.get("max_tokens", 1200)),
    }
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    timeout = float(req_cfg.get("timeout", 20))
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    obj = json.loads(raw)
    try:
        return str(obj["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"返回结构不符合 OpenAI 格式: {raw[:300]}") from exc


def _error_body(exc: BaseException, limit: int = 200) -> str:
    """取 HTTP 错误响应体的前若干字符，取不到就给空串。

    真实网络错误一定带着 fp，正常走 read()；但 Python 3.9 里
    HTTPError(url, code, msg, {}, None).read() 会在临时文件包装器里抛 KeyError
    （3.10+ 才修），而单测/某些代理层会构造这种无 body 的错误。
    读错误体本该只是"多一条诊断信息"，不能反过来把处理流程打断。
    """
    try:
        raw = exc.read()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - 无 body 的退化情况，见上文
        return ""
    if isinstance(raw, (bytes, bytearray)):
        return raw.decode("utf-8", "replace")[:limit]
    return str(raw)[:limit]


def chat(
    messages: list[dict[str, str]],
    cfg: dict[str, Any] | None = None,
    config_path: Path | str | None = None,
    timeout: float | None = None,
    max_tokens: int | None = None,
    exclude: list[str] | None = None,
) -> ChatResult:
    """发一条对话。auto 模式自动 fallback；single 模式只用一个端点。

    timeout / max_tokens 用于按任务覆盖：短问答走配置默认值，
    引脚审查、测试代码生成这类长输出任务必须给更宽的预算，
    否则会在 20 秒读超时上被判成"端点失败"。
    """
    cfg = cfg if cfg is not None else load_config(config_path)
    req_cfg = dict(cfg.get("request") or {})
    if timeout is not None:
        req_cfg["timeout"] = float(timeout)
    if max_tokens is not None:
        req_cfg["max_tokens"] = int(max_tokens)
    mode = str(cfg.get("mode", "auto")).lower()
    providers = [p for p in cfg.get("providers", []) if p.get("enabled", True)]

    if mode == "single":
        selected = str(cfg.get("selected", ""))
        providers = [p for p in providers if p.get("name") == selected]
        if not providers:
            raise AllProvidersFailed(f"single 模式下没有可用端点（selected={selected}）")
    else:
        providers = sorted(providers, key=lambda p: int(p.get("priority", 99)))

    if exclude:
        blocked = {n for n in exclude}
        kept = [p for p in providers if str(p.get("name")) not in blocked]
        # 全被排除时不要空转，退回到完整列表
        providers = kept or providers

    attempts: list[dict[str, str]] = []
    for p in providers:
        name = str(p.get("name", "?"))
        try:
            text = _call_one(p, messages, req_cfg)
            return ChatResult(text=text, provider=name, model=str(p.get("model", "")), attempts=attempts)
        except urllib.error.HTTPError as exc:
            reason = f"HTTP {exc.code}"
            body = _error_body(exc)
            attempts.append({"provider": name, "status": "fail", "reason": f"{reason}: {body}"})
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            attempts.append({"provider": name, "status": "fail", "reason": f"网络错误: {exc}"})
        except (ValueError, json.JSONDecodeError) as exc:
            attempts.append({"provider": name, "status": "fail", "reason": str(exc)})

    detail = "；".join(f"{a['provider']}: {a['reason']}" for a in attempts)
    raise AllProvidersFailed(f"所有端点均失败：{detail}")
