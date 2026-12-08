"""AI 三项工作流：引脚表审查 / 测试代码草稿 / Jenkinsfile 草稿。

对应用户需求 1/2/4：
  1. AI 根据 .eprj3 检查引脚表
  2. AI 增加生成测试代码
  4. AI 生成或更新 Jenkins 流水线脚本

共同硬边界（写死在代码里，不靠调用方自觉）：
  · 真值只来自确定性抽取 + 人工签核：frozen / knowledge / expected / issues 一律不写
  · 三项产物全部是「草稿 / 建议」，落到 reports/ 下独立文件，文件名带 .draft 或 _draft
  · 绝不覆盖 tests/test_all.py、jenkins/Jenkinsfile、任何 build/ 真值
  · 生成的代码要能被 ast 解析（语法自检），不合格就显式报错，不静默落盘

为什么这样设计：
  让 AI 生成「可执行的东西」没问题，但必须先把 AI 产出和真值隔离。
  AI 写的是「候选测试代码」和「候选流水线」，人 review 后才进主干。
  这样既用上 AI 的产出能力，又不让 AI 既当运动员又当裁判。
"""
from __future__ import annotations

import ast
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .apihub import ChatResult, chat
from .extract import ExtractError, build_frozen, load_eprj3, load_intermediate
from .model import FrozenNetlist
from .wiki import context_for_ai

ROOT = Path(__file__).resolve().parent.parent

# 草稿输出根目录（全部在 reports/ 下，与真值隔离）
REVIEW_DIR = ROOT / "reports" / "ai_review"
TESTS_DIR = ROOT / "reports" / "ai_tests"
JENKINS_DIR = ROOT / "reports" / "ai_jenkins"

# 生成代码里绝对不允许出现的真值文件写入（守门关键词）
FORBIDDEN_WRITES = (
    "device_library.json", "mcu_af_table.json", "frozen_netlist.json",
    "frozen.json", "expected.json", "issues.json", "pin_contract.json",
)


# ---------------------------------------------------------------- 上下文收集

PIN_REVIEW_SYSTEM = """你是硬件引脚审查助手。你会看到从嘉立创 EDA 工程（.eprj3/.enet）**确定性抽取**出来的引脚表。

硬约束：
1. 你只输出「审查意见」，不输出真值、不修改任何文件。
2. 抽取脚本的字段是事实；你的任务是发现**可疑点**：电源/地脚是否接了信号网络、
   启动脚（BOOT0/EN/GPIO0/GPIO2/GPIO15/MTDO 等）是否被普通功能占用、
   引脚名与网络名语义是否矛盾、同网络是否跨了不该跨的电平域、缺失上拉等。
3. 每条意见给出「位置（ref.脚号）+ 疑点 + 建议核查动作 + 严重度(高/中/低)」。
4. 不确定就说不确定，禁止编造数据手册里没有的电气参数。
5. 用中文，Markdown，控制在 700 字内。最后写一行：'以上为 AI 审查意见，非真值，需人工复核'。"""

TEST_GEN_SYSTEM = """你是测试代码助手。你会看到一份「源码树 wiki」（AST 抽取的模块/函数清单）
和一份「引脚契约摘要」。请生成 pytest 测试代码**草稿**。

硬约束：
1. 只测试确定性函数（纯函数：解析、比对、覆盖率、规则判定），不测需要真机的部分。
2. 生成的测试不得写任何文件（不用 open(...,'w') / write_text），不得修改真值。
3. 不得 import 或 import 后修改 device_library.json / frozen / expected 等真值文件。
4. 输出**只能是一个 Python 代码块**（```python ... ```），不要任何解释文字。
5. 每个测试函数以 test_ 开头，含中文 docstring 说明它验证什么。
6. 用 unittest.mock.patch 隔离外部依赖（模型 API、subprocess），保证离线可跑。"""

JENKINS_GEN_SYSTEM = """你是 CI/CD 助手。你会看到「源码树 wiki」和当前 Jenkinsfile 摘要。
请生成一份**更新后的 Jenkinsfile 草稿**，加入：代码变动自动触发（pollSCM + webhook）、
按变更路径条件执行（网表/知识库/源码变动分别触发）、AI 生成测试草稿的步骤、
以及资源限制（JVM 堆、并发数）。

硬约束：
1. 保持原有的真值边界：freeze 需人工签核，check 失败要 fail 流水线，不跳过校验。
2. 不得删除或弱化任何校验 stage。
3. 输出**只能是一个 Groovy 代码块**（```groovy ... ```），不要解释文字。
4. AI 步骤只生成草稿到 reports/，不得自动覆盖 tests/ 或 jenkins/Jenkinsfile。"""


def collect_pin_table(src: Path, af_path: Path | None = None) -> dict[str, Any]:
    """确定性抽取引脚表（真值侧），作为 AI 审查的输入。不改任何文件。

    .eprj3 工程常常是纯原理图、网表在旁边（.enet / netlist.json）。
    优先直接解析工程；解析不到时显式回退到同目录导出的网表，并在 source 里注明，
    绝不静默返回空表。
    """
    src = Path(src)
    used_as_source = src.name
    try:
        if src.suffix.lower() in (".eprj3", ".zip") or src.is_dir():
            raw = load_eprj3(src, af_path)
        else:
            raw = load_intermediate(src)
    except ExtractError:
        # 只在「工程目录 / .eprj3」场景回退到旁边导出的网表
        if not (src.is_dir() or src.suffix.lower() == ".eprj3"):
            raise
        # 网表可能在工程目录内，也可能作为 .eprj3 文件夹的兄弟文件存在
        roots_to_check = [src if src.is_dir() else src.parent, src.parent]
        candidates: list[Path] = []
        for root in roots_to_check:
            candidates = sorted(root.glob("*.enet")) + sorted(root.glob("netlist*.json"))
            if candidates:
                break
        if not candidates:
            raise
        raw = load_intermediate(candidates[0])
        used_as_source = f"{src.name}（回退到导出网表 {candidates[0].name}）"
    nl = build_frozen(raw, source=used_as_source)
    return {
        "source": used_as_source,
        "device_count": len(nl.devices),
        "pin_count": len(nl.pins),
        "devices": [d.to_dict() for d in nl.devices],
        "pins": [
            {"ref": p.ref, "number": p.number, "name": p.name, "net": p.net}
            for p in nl.pins
        ],
        "nets": sorted({p.net for p in nl.pins if p.net}),
    }


def _pin_table_text(table: dict[str, Any], max_pins: int = 120) -> str:
    lines = [
        f"来源: {table['source']}",
        f"器件 {table['device_count']} 个 / 引脚 {table['pin_count']} 个",
        "",
        "ref | 脚号 | 引脚名 | 网络",
        "--- | --- | --- | ---",
    ]
    for p in table["pins"][:max_pins]:
        lines.append(f"{p['ref']} | {p['number']} | {p['name'] or '-'} | {p['net'] or '(空)'}")
    if table["pin_count"] > max_pins:
        lines.append(f"… 其余 {table['pin_count'] - max_pins} 脚省略")
    return "\n".join(lines)


def _extract_code_block(text: str, lang: str) -> str:
    """从 LLM 输出里抠出第一个指定语言代码块。抠不到就返回原文 try。"""
    import re
    m = re.search(rf"```{lang}\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return text.strip()


def _strip_markdown(text: str) -> str:
    """清理可能的代码围栏。"""
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text.strip()


# ---------------------------------------------------------------- 1. 引脚表审查


def review_pins(
    src: Path,
    af_path: Path | None = None,
    config_path: Path | str | None = None,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """需求1：AI 根据 .eprj3 检查引脚表。产物是审查意见草稿。"""
    table = collect_pin_table(src, af_path)
    pin_text = _pin_table_text(table)
    messages = [
        {"role": "system", "content": PIN_REVIEW_SYSTEM},
        {"role": "user", "content": "从 EDA 工程抽取的引脚表如下，请审查可疑点：\n\n" + pin_text},
    ]
    result = chat(messages, config_path=config_path)

    target_dir = Path(out_dir) if out_dir else REVIEW_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "pin_review.draft.md"
    body = "\n".join([
        "# 引脚表 AI 审查意见（草稿，非真值）",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 抽取来源：`{table['source']}`",
        f"- 使用端点：`{result.provider}` / `{result.model}`",
        "- 边界：本意见不改冻结网表、知识库或任何 issues/expected 文件",
        "",
        "---",
        "",
        _strip_markdown(result.text),
        "",
        "---",
        "",
        "## 输入引脚表（确定性抽取）",
        "",
        "```text",
        pin_text,
        "```",
        "",
    ])
    target.write_text(body, encoding="utf-8")
    return {
        "report": str(target), "text": result.text,
        "provider": result.provider, "model": result.model,
        "table": table, "attempts": result.attempts,
    }


# ---------------------------------------------------------------- 2. 测试代码生成


def generate_tests(
    contract_path: Path | None = None,
    out_dir: Path | None = None,
    config_path: Path | str | None = None,
    wiki_out: Path | None = None,
) -> dict[str, Any]:
    """需求2：AI 基于 wiki + 契约生成测试代码草稿。语法自检，绝不落真值。"""
    wiki_text = context_for_ai(wiki_out)
    if not wiki_text:
        raise ValueError("未找到 wiki/code_tree.md，请先运行: pca wiki")

    contract_summary: dict[str, Any] = {"note": "未提供契约，仅基于 wiki 生成"}
    if contract_path and Path(contract_path).is_file():
        c = json.loads(Path(contract_path).read_text(encoding="utf-8"))
        contract_summary = {
            "devices": len(c.get("devices") or []),
            "pins": len(c.get("pins") or []),
            "rules_present": sorted({r.get("rule", "") for r in (c.get("issues") or [])}),
            "sample_pins": (c.get("pins") or [])[:5],
        }

    messages = [
        {"role": "system", "content": TEST_GEN_SYSTEM},
        {"role": "user", "content": (
            "源码树 wiki（AST 抽取）：\n" + wiki_text[:12000]
            + "\n\n引脚契约摘要：\n"
            + json.dumps(contract_summary, ensure_ascii=False, indent=2)
            + "\n\n请生成 pytest 测试代码草稿（仅一个 Python 代码块）。"
        )},
    ]
    result = chat(messages, config_path=config_path)
    code = _extract_code_block(result.text, "python")

    # 语法自检 + 真值写入守门：不合格不落盘
    try:
        ast.parse(code)
    except SyntaxError as exc:
        raise ValueError(f"AI 生成的测试代码语法错误，拒绝落盘: {exc}\n{code[:500]}")
    for bad in FORBIDDEN_WRITES:
        if bad in code:
            raise ValueError(f"AI 生成的测试代码疑似写入真值文件 '{bad}'，拒绝落盘")

    target_dir = Path(out_dir) if out_dir else TESTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "test_generated_draft.py"
    header = (
        '"""AI 生成的测试草稿 —— 需人工 review 后才可并入 tests/test_all.py。\n'
        "本文件由 pincontract.aiwork 生成，不在默认测试套件内，不写任何真值文件。\n"
        f"生成端点: {result.provider} / {result.model}\n"
        f"生成时间: {datetime.now().isoformat(timespec='seconds')}\n"
        '"""\n'
    )
    target.write_text(header + "\n" + code + "\n", encoding="utf-8")
    return {
        "report": str(target), "code": code, "text": result.text,
        "provider": result.provider, "model": result.model, "attempts": result.attempts,
    }


# ---------------------------------------------------------------- 3. Jenkinsfile 草稿


def generate_jenkins(
    out_dir: Path | None = None,
    config_path: Path | str | None = None,
    wiki_out: Path | None = None,
) -> dict[str, Any]:
    """需求4：AI 生成或更新 Jenkins 流水线脚本草稿。不覆盖现有 Jenkinsfile。"""
    wiki_text = context_for_ai(wiki_out)
    current = ROOT / "jenkins" / "Jenkinsfile"
    current_text = current.read_text(encoding="utf-8")[:4000] if current.is_file() else "(无)"

    messages = [
        {"role": "system", "content": JENKINS_GEN_SYSTEM},
        {"role": "user", "content": (
            "当前 Jenkinsfile：\n" + current_text
            + "\n\n源码树 wiki：\n" + wiki_text[:10000]
            + "\n\n请生成加入代码变动自动触发与资源限制后的 Jenkinsfile 草稿（仅一个 Groovy 代码块）。"
        )},
    ]
    result = chat(messages, config_path=config_path)
    code = _extract_code_block(result.text, "groovy")

    # 基本守门：必须保留校验 stage，且不得自动覆盖 tests/
    low = code.lower()
    if "check" not in low or "freeze" not in low:
        raise ValueError("AI 生成的 Jenkinsfile 缺少 freeze/check 阶段，拒绝落盘")
    if "jenkins/jenkinsfile" in low and "write" in low:
        raise ValueError("AI 生成的 Jenkinsfile 疑似覆盖自身，拒绝落盘")

    target_dir = Path(out_dir) if out_dir else JENKINS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "Jenkinsfile.draft"
    header = (
        "// AI 生成的 Jenkinsfile 草稿 —— 需人工 review 后才可替换 jenkins/Jenkinsfile。\n"
        f"// 生成端点: {result.provider} / {result.model}\n"
        f"// 生成时间: {datetime.now().isoformat(timespec='seconds')}\n"
    )
    target.write_text(header + "\n" + code + "\n", encoding="utf-8")
    return {
        "report": str(target), "code": code, "text": result.text,
        "provider": result.provider, "model": result.model, "attempts": result.attempts,
    }
