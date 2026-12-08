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
        "providers": [
            {
                **{k: v for k, v in p.items() if k != "api_key"},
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


def chat(
    messages: list[dict[str, str]],
    cfg: dict[str, Any] | None = None,
    config_path: Path | str | None = None,
) -> ChatResult:
    """发一条对话。auto 模式自动 fallback；single 模式只用一个端点。"""
    cfg = cfg if cfg is not None else load_config(config_path)
    req_cfg = cfg.get("request") or {}
    mode = str(cfg.get("mode", "auto")).lower()
    providers = [p for p in cfg.get("providers", []) if p.get("enabled", True)]

    if mode == "single":
        selected = str(cfg.get("selected", ""))
        providers = [p for p in providers if p.get("name") == selected]
        if not providers:
            raise AllProvidersFailed(f"single 模式下没有可用端点（selected={selected}）")
    else:
        providers = sorted(providers, key=lambda p: int(p.get("priority", 99)))

    attempts: list[dict[str, str]] = []
    for p in providers:
        name = str(p.get("name", "?"))
        try:
            text = _call_one(p, messages, req_cfg)
            return ChatResult(text=text, provider=name, model=str(p.get("model", "")), attempts=attempts)
        except urllib.error.HTTPError as exc:
            reason = f"HTTP {exc.code}"
            body = exc.read().decode("utf-8", "replace")[:200]
            attempts.append({"provider": name, "status": "fail", "reason": f"{reason}: {body}"})
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            attempts.append({"provider": name, "status": "fail", "reason": f"网络错误: {exc}"})
        except (ValueError, json.JSONDecodeError) as exc:
            attempts.append({"provider": name, "status": "fail", "reason": str(exc)})

    detail = "；".join(f"{a['provider']}: {a['reason']}" for a in attempts)
    raise AllProvidersFailed(f"所有端点均失败：{detail}")
