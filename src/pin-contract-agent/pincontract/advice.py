"""LLM 决策建议 —— 只输出建议，绝不触碰真值。

边界（写死在这里，不靠调用方自觉）：
  · 读取：build/issues.json、coverage.json、pin_contract.json（摘要）、reports/diff.json
  · 写出：仅 reports/agent_advice.md
  · 不写：frozen_netlist.json、device_library.json、mcu_af_table.json、
          expected.json、pin_contract.json、issues.json、diff.json、junit.xml

LLM 的角色是「解释 + 排优先级 + 建议下一步」，不是判定者。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .apihub import ChatResult, chat

SYSTEM_PROMPT = """你是硬件调试助手，服务于一个「引脚契约与固件一致性 Agent」。
你会看到确定性脚本产生的校验结果、覆盖率、比对结果。

硬约束，必须遵守：
1. 你只能输出「下一步建议」，不得输出任何真值文件内容。
2. 绝对不要建议：跳过人工签核、降低覆盖率闸门、修改 expected.json 让测试变绿、
   修改冻结网表或知识库来掩盖问题。
3. 对每条建议说明「理由」和「风险」。
4. 如果信息不足，直接说不足，不要编造。
5. 用中文，Markdown，控制在 500 字以内。"""

FORBIDDEN_HINTS = (
    "修改 expected.json 让它通过",
    "跳过签核",
    "关掉覆盖率闸门",
)


def _read_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def collect_context(build_dir: Path, reports_dir: Path | None = None) -> dict[str, Any]:
    """只收集确定性产物，不读任何 AI 生成的文档。"""
    build_dir = Path(build_dir)
    ctx: dict[str, Any] = {"build": str(build_dir)}

    issues = _read_json(build_dir / "issues.json")
    if issues is not None:
        errs = [i for i in issues if i.get("severity") == "ERROR"]
        ctx["issues"] = {
            "total": len(issues),
            "errors": len(errs),
            "rules": sorted({i.get("rule", "") for i in errs}),
            "top": [
                {
                    "rule": i.get("rule"),
                    "location": i.get("location"),
                    "message": i.get("message"),
                    "table_ref": i.get("table_ref"),
                }
                for i in errs[:8]
            ],
        }

    cov = _read_json(build_dir / "coverage.json")
    if cov is not None:
        ctx["coverage"] = cov

    contract = _read_json(build_dir / "pin_contract.json")
    if contract is not None:
        ctx["contract"] = {
            "devices": len(contract.get("devices") or []),
            "pins": len(contract.get("pins") or []),
            "signed_by": contract.get("signed_by"),
            "sha256_prefix": str(contract.get("source_sha256", ""))[:16],
        }

    if reports_dir:
        diff = _read_json(Path(reports_dir) / "diff.json")
        if diff is not None:
            rows = diff if isinstance(diff, list) else (diff.get("rows") or [])
            ctx["comparison"] = {
                "rows": len(rows),
                "bad": sum(1 for r in rows if str(r.get("status", "PASS")) != "PASS"),
            }
    return ctx


def build_messages(context: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "以下是确定性脚本的产出（JSON）。请给出下一步建议：\n\n"
                + json.dumps(context, ensure_ascii=False, indent=2)
            ),
        },
    ]


def render_report(result: ChatResult, context: dict[str, Any]) -> str:
    lines = [
        "# Agent 决策建议（LLM 生成，仅供参考）",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 使用端点：`{result.provider}` / `{result.model}`",
        "- 真值来源：冻结网表 + 人工签核 + 器件知识库；**本建议不修改任何真值文件**",
        "",
        "---",
        "",
        result.text.strip(),
        "",
        "---",
        "",
        "## 本次输入的确定性证据",
        "",
        "```json",
        json.dumps(context, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    if result.attempts:
        lines += ["## 端点切换记录", ""]
        for a in result.attempts:
            lines.append(f"- `{a['provider']}`：{a['status']} — {a['reason']}")
        lines.append("")
    return "\n".join(lines)


def generate_advice(
    build_dir: Path,
    reports_dir: Path | None = None,
    config_path: Path | str | None = None,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """生成建议。唯一写出的文件是 reports/agent_advice.md。"""
    build_dir = Path(build_dir)
    context = collect_context(build_dir, reports_dir)
    result = chat(build_messages(context), config_path=config_path, timeout=180.0, max_tokens=3000)

    target_dir = Path(out_dir) if out_dir else (Path(reports_dir) if reports_dir else build_dir.parent / "reports")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "agent_advice.md"
    target.write_text(render_report(result, context), encoding="utf-8")

    return {
        "text": result.text,
        "provider": result.provider,
        "model": result.model,
        "attempts": result.attempts,
        "report": str(target),
        "context": context,
    }
