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
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from .apihub import ChatResult, chat
from .extract import ExtractError, build_frozen, load_eprj3, load_intermediate
from .model import FrozenNetlist
from .wiki import context_for_ai

# 长输出任务的请求预算。
# 短问答 20s/1200 tokens 够用，但审查/生成类任务的输入长、输出长，
# 用同一预算会把"模型还在吐字"误报成"端点故障"。
LONG_TIMEOUT = 240.0
REVIEW_MAX_TOKENS = 4096
CODE_MAX_TOKENS = 6144

# 经过代码核对（非模型推断）的接口事实。写死在这里，避免模型反复猜错类型：
# 之前它能连续三轮把 dict 传进 compare()，因为它不知道 Observation 是什么。
API_FACTS = """已知接口事实（已核对源码，照此写，不要自行发明）：
- `from pincontract.compare import Observation, compare, summarize`
- `Observation` 是 dataclass，字段为 `id: str`、`verdict: str`；观测值必须用它构造，
  不能拿普通 dict 冒充。
- `compare(expected, observations)`：
  expected 形如 `{"cases": [{"id": "D1.1", "net": "LED_A", "role": "gpio", "level": "3.3V"}, ...]}`；
  observations 必须是 `[Observation(id="D1.1", verdict="PASS"), ...]`。
- `summarize(rows)` 返回 dict，键为 `PASS` / `FAIL` / `MISSING` / `EXTRA` / `total` / `ok` / `bad`
  （共 7 个键）。断言时只检查关心的键，**不要用整体 dict 相等**，否则会因多余键而失败。
- `pincontract.rules` 里的规则函数多为纯函数，输入字符串或列表即可，适合写小测试。"""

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
5. 输入每行的「→ 网络」才是该脚实际连接的网络；不要把引脚名当成网络名。
   例：`C3.1 | 引脚名 1 → 网络 EN` 表示 C3 的 1 脚接到了 EN 网络，不是接到了 VDD_3V3。
6. 本次工程是 ESP-12F 模块板：GPIO15 下拉、GPIO0/EN 上拉、GPIO2 上拉都是**正常的启动电路**，
   不要把它们报成缺陷；只报真正可疑的点。
7. **不要报无源器件的正常接法**：电容（C*）与电阻（R*）的引脚接 VDD/GND 是去耦、上拉、下拉，
   属于正常设计；把「C1.1 接 VDD_3V3」「R3.2 接 GND」写成缺陷是误报。
   无源器件本来就是跨接在两个网络之间的元件，它的脚接到任何网络都不构成"功能脚被占用"。
   输入端已按器件分组并标注角色（如『### R3（电阻：上拉/下拉/限流）』），请先看角色再判断。
8. 未连接（NC）的脚不要逐个列；如果确实要提，合并成一条，说明涉及哪些脚、为什么值得注意。
9. 只报这四类：① 芯片/模块的功能脚接了明显不该接的网络（如 GPIO6~11 未走 Flash、ADC 接 5V、
   EN 悬空）② 同一网络把两个输出脚短接 ③ 网络名与器件角色矛盾（仅限 U*/J*/SW*/D* 这类器件）
   ④ 缺少必需的上拉/下拉导致上电电平不确定。全部不属这四类的，不要写。
10. 最多 8 条，按严重度排序；没有真问题就明确写「未发现值得上报的问题」。
11. 用中文，Markdown，控制在 700 字内。最后写一行：'以上为 AI 审查意见，非真值，需人工复核'。"""

TEST_GEN_SYSTEM = """你是测试代码助手。你会看到一份「源码树 wiki」（AST 抽取的模块/函数清单）
和一份「引脚契约摘要」。请生成 pytest 测试代码**草稿**。

硬约束：
1. 只测试确定性函数（纯函数：解析、比对、覆盖率、规则判定），不测需要真机的部分。
2. 生成的测试不得写任何文件（不用 open(...,'w') / write_text），不得修改真值。
3. 不得 import 或 import 后修改 device_library.json / frozen / expected 等真值文件。
4. 输出**只能是一个 Python 代码块**（```python ... ```），不要任何解释文字。
5. 每个测试函数以 test_ 开头，含中文 docstring 说明它验证什么。
6. 用 unittest.mock.patch 隔离外部依赖（模型 API、subprocess），保证离线可跑。
7. **整体不超过 50 行**，最多 3 个测试函数。宁可少而完整，也不要多而被截断
   （被截断的代码块语法不完整，会被守门拒绝落盘）。
8. 只调用模块真实存在的公开函数；不确定是否存在就不要使用 mock 去猜私有实现。
9. **严格按 wiki 里的函数签名调用**（参数数量、参数类型、必填项都要对上）。
   签名写成 `def compare(expected: dict, observations: Iterable[Observation]) -> ...` 时，
   第二个参数必须传 Observation 对象，不能传普通 dict；拿不准就别写这个测试。
10. 只测**纯逻辑**：不发起网络请求、不读写外部文件、不调模型。
    优先从 compare / rules / normalize / contract / model 这类模块里挑纯函数。
11. 禁止给 review_pins / generate_tests / generate_jenkins / generate_advice 这类
    会调模型或写报告的高层函数写测试——它们离不开真实网络与磁盘，离线必然失败。
12. 整份草稿必须能在 10 秒内跑完，且全部通过。"""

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


_ROLE_BY_PREFIX = {
    "C": "无源电容，去耦/耦合",
    "R": "无源电阻，上拉/下拉/限流",
    "L": "无源电感",
    "D": "二极管/LED",
    "Q": "三极管/MOS 管",
    "U": "芯片或模块",
    "J": "连接器",
    "P": "连接器/排针",
    "CN": "连接器",
    "SW": "开关/按键",
    "Y": "晶振",
    "X": "晶振",
    "F": "保险丝",
    "TP": "测试点",
}


def _device_role(ref: str) -> str:
    """按位号前缀推断器件角色（确定性，不靠模型猜）。

    审查误报的主要来源之一，是模型把一个电阻的脚当成"芯片功能脚被占用"。
    先把角色说清楚，它就不会把上拉/下拉当缺陷。
    """
    import re

    m = re.match(r"([A-Za-z]+)", ref or "")
    prefix = (m.group(1) or "").upper() if m else ""
    if prefix.startswith("TP"):
        return _ROLE_BY_PREFIX["TP"]
    if prefix.startswith("SW"):
        return _ROLE_BY_PREFIX["SW"]
    if prefix.startswith("CN"):
        return _ROLE_BY_PREFIX["CN"]
    return _ROLE_BY_PREFIX.get(prefix[:1], "其他")


def _is_functional_ref(ref: str) -> bool:
    """功能器件（参与 AI 审查）：芯片/模块、连接器、开关、二极管、晶振、晶体管。

    无源器件（R/C/L）不参与：它们的接法由确定性规则引擎判定，
    交给小模型只会产出"电阻接 GND 可疑"这类噪声。
    """
    import re

    m = re.match(r"([A-Za-z]+)", ref or "")
    prefix = (m.group(1) or "").upper() if m else ""
    if prefix.startswith(("TP", "CN", "SW")):
        return prefix[:2] in ("TP", "CN", "SW")
    return prefix[:1] in ("U", "J", "P", "SW", "D", "Q", "Y", "X")


def _pin_table_text(table: dict[str, Any], max_pins: int = 120) -> str:
    """把引脚表渲染成「脚位 → 网络」的单行描述，并按器件分组。

    不用表格：小模型在多列表格里容易串列（把 net 读成 pin name）。
    按器件分组并标注角色，能让模型分清"电阻的脚"和"芯片的功能脚"。
    """
    lines = [
        f"来源: {table['source']}",
        f"器件 {table['device_count']} 个 / 引脚 {table['pin_count']} 个",
        "",
        "每行格式：位号.脚号 | 该脚在器件上的名称 → 连接的网络；网络为『(空)』表示未连接（NC）。",
        "",
    ]
    shown = 0
    groups: dict[str, list[dict[str, Any]]] = {}
    for p in table["pins"]:
        groups.setdefault(p["ref"], []).append(p)
    for ref, pins in groups.items():
        if shown >= max_pins:
            break
        lines.append(f"### {ref}（{_device_role(ref)}）")
        for p in pins:
            if shown >= max_pins:
                break
            name = p["name"] or "(无名)"
            net = p["net"] or "(空)"
            lines.append(f"{ref}.{p['number']} | 引脚名 {name} → 网络 {net}")
            shown += 1
        lines.append("")
    if table["pin_count"] > shown:
        lines.append(f"… 其余 {table['pin_count'] - shown} 脚省略")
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


def _review_looks_useful(text: str) -> bool:
    """判断模型是否真的给了审查意见，而不是复述输入或只吐半截。

    判据：有一定篇幅、出现意见标记（严重度/未发现）、且复述行不超过 5 行。
    """
    import re

    if len(text) < 30:
        return False
    if "严重度" not in text and "未发现" not in text:
        return False
    echo = sum(1 for ln in text.splitlines() if re.match(r"^\S+\.\d+ \| 引脚名 .* → 网络 ", ln.strip()))
    return echo <= 5


def review_pins(
    src: Path,
    af_path: Path | None = None,
    config_path: Path | str | None = None,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """需求1：AI 根据 .eprj3 检查引脚表。产物是审查意见草稿。"""
    table = collect_pin_table(src, af_path)
    # 只把功能器件交给模型：无源器件（R/C/L）的接法由规则引擎判定。
    functional = [p for p in table["pins"] if _is_functional_ref(p["ref"])]
    review_table = dict(table)
    review_table["pins"] = functional or table["pins"]
    review_table["pin_count"] = len(review_table["pins"])
    pin_text = _pin_table_text(review_table)
    scope_note = (
        f"审查范围：仅功能器件（{review_table['pin_count']} 脚）；"
        f"无源器件 {table['pin_count'] - review_table['pin_count']} 脚由确定性规则引擎覆盖。"
        if functional else "审查范围：全部引脚"
    )
    messages = [
        {"role": "system", "content": PIN_REVIEW_SYSTEM},
        {"role": "user", "content": (
            scope_note + "\n\n" + pin_text
        )},
    ]
    # 质量闸门：模型有时会把输入表原样复述回来，甚至只吐半截。
    # 这种"空壳产物"如果落成审查意见，会让人误以为 AI 真的审过。
    result: ChatResult | None = None
    text = ""
    bad_providers: list[str] = []
    for attempt in range(3):
        result = chat(
            messages,
            config_path=config_path,
            timeout=LONG_TIMEOUT,
            max_tokens=REVIEW_MAX_TOKENS,
            exclude=bad_providers,
        )
        text = _strip_markdown(result.text).strip()
        if _review_looks_useful(text):
            break
        if result.provider not in bad_providers:
            bad_providers.append(result.provider)
        messages = messages + [
            {"role": "assistant", "content": result.text[:3000]},
            {"role": "user", "content": (
                "你上面的回答不合格：没有给出审查意见，或只是复述了输入引脚表。"
                "请直接输出审查意见列表，每条包含【位置 ref.脚号】+【疑点】+【建议核查】+【严重度】；"
                "没有真问题就明确写『未发现值得上报的问题』。不要复述输入表格。"
            )},
        ]
    assert result is not None
    if not _review_looks_useful(text):
        raise ValueError("AI 返回内容不合格（疑似复述输入或输出截断），拒绝落盘为审查意见")

    target_dir = Path(out_dir) if out_dir else REVIEW_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "pin_review.draft.md"
    body = "\n".join([
        "# 引脚表 AI 审查意见（草稿，非真值）",
        "",
        f"- 生成时间：{datetime.now().isoformat(timespec='seconds')}",
        f"- 抽取来源：`{table['source']}`",
        f"- 审查范围：功能器件 {review_table['pin_count']} 脚（无源器件由规则引擎覆盖）",
        f"- 使用端点：`{result.provider}` / `{result.model}`",
        "- 边界：本意见不改冻结网表、知识库或任何 issues/expected 文件",
        "",
        "---",
        "",
        text,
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


def _run_draft_selftest(path: Path, timeout: int = 180) -> dict[str, Any]:
    """用 pytest 跑一遍草稿，给出可量化的质量信号。

    草稿不需要进主干，但"能不能跑通"必须可验证：
    只在内存里跑测试，不改任何真值文件。失败结果会回喂给模型做一次修复。
    """
    import re

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(path), "-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        return {"skipped": True, "reason": "未安装 pytest"}
    except subprocess.TimeoutExpired:
        return {"skipped": False, "ok": False, "passed": 0, "failed": 0, "reason": f"运行超过 {timeout} 秒"}

    out = (proc.stdout or "") + (proc.stderr or "")
    passed = int(m.group(1)) if (m := re.search(r"(\d+) passed", out)) else 0
    failed = int(m.group(1)) if (m := re.search(r"(\d+) failed", out)) else 0
    errors = int(m.group(1)) if (m := re.search(r"(\d+) error", out)) else 0
    return {
        "ok": proc.returncode == 0,
        "passed": passed,
        "failed": failed + errors,
        "returncode": proc.returncode,
        "tail": "\n".join(out.strip().splitlines()[-8:])[-1500:],
    }


def _usage_examples(limit: int = 45) -> str:
    """从仓库自己的测试里抽真实调用片段，给模型当"照着写"的样板。

    比在提示词里反复强调类型更有效：模型看到 `Observation(id=..., verdict=...)`
    这种真实构造，就不会再把普通 dict 传进 compare()。
    """
    src = ROOT / "tests" / "test_all.py"
    if not src.is_file():
        return ""
    import re

    names = (
        "Observation", "compare(", "summarize(", "parse_serial_log(", "load_expected(",
        "_is_restricted_special(", "normalize_net_name(", "actual_max(", "check_rule",
    )
    picked: list[str] = []
    for line in src.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if any(n in s for n in names):
            picked.append(line.rstrip())
        if len(picked) >= limit:
            break
    return "\n".join(picked)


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
            "源码树 wiki（AST 抽取）：\n" + wiki_text[:7000]
            + "\n\n" + API_FACTS
            + "\n\n仓库里已有的真实调用写法（照这个传参，不要自己发明类型）：\n"
            + (_usage_examples() or "(无)")
            + "\n\n引脚契约摘要：\n"
            + json.dumps(contract_summary, ensure_ascii=False, indent=2)
            + "\n\n请生成 pytest 测试代码草稿（仅一个 Python 代码块）。"
        )},
    ]
    target_dir = Path(out_dir) if out_dir else TESTS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "test_generated_draft.py"

    def _gen(msgs: list[dict[str, Any]]) -> tuple[ChatResult, str]:
        r = chat(msgs, config_path=config_path, timeout=LONG_TIMEOUT, max_tokens=CODE_MAX_TOKENS)
        return r, _extract_code_block(r.text, "python")

    def _gate(code_text: str) -> str | None:
        """语法 + 真值守门。返回 None 表示合格。"""
        try:
            ast.parse(code_text)
        except SyntaxError as exc:
            return f"语法错误: {exc}"
        for bad in FORBIDDEN_WRITES:
            if bad in code_text:
                return f"疑似写入真值文件 '{bad}'"
        return None

    result: ChatResult | None = None
    code = ""
    gate_err: str | None = None
    selftest: dict[str, Any] = {}
    fail_note = ""

    # 最多 3 轮：首轮 → 语法/守门不合格回修 → 自测失败回修。
    # 全程只在内存与草稿文件里操作，绝不写 frozen/expected/issues。
    for attempt in range(3):
        result, code = _gen(messages)
        gate_err = _gate(code)
        if gate_err:
            fail_note = gate_err
            if attempt < 2:
                messages = messages + [
                    {"role": "assistant", "content": result.text[:4000]},
                    {"role": "user", "content": (
                        f"上面的代码不合格（{gate_err}）。请重新只输出一个完整、"
                        "能被 ast.parse 解析、不写任何真值文件的 Python 代码块，"
                        "不超过 40 行、最多 2 个测试函数，不要解释文字。"
                    )},
                ]
                continue
            break

        target.write_text(code + "\n", encoding="utf-8")
        selftest = _run_draft_selftest(target)
        if selftest.get("skipped") or selftest.get("ok"):
            fail_note = ""
            break

        fail_note = f"自测未通过：PASS {selftest.get('passed')} / FAIL {selftest.get('failed')}"
        if attempt < 2:
            messages = messages + [
                {"role": "assistant", "content": code[:4000]},
                {"role": "user", "content": (
                    "上面的草稿跑 pytest 失败了：\n"
                    + str(selftest.get("tail", ""))[-1200:]
                    + "\n\n请修正：只保留能真正通过的纯逻辑测试，"
                    "不要测会发网络请求或写文件的函数，按 wiki 里的签名传对参数类型。"
                    "重新只输出一个完整 Python 代码块，不超过 40 行。"
                )},
            ]
            continue
        break

    if gate_err:
        raise ValueError(f"AI 生成的测试代码语法错误，拒绝落盘: {gate_err}\n{code[:500]}")

    assert result is not None
    summary = (
        "未执行（环境无 pytest）"
        if selftest.get("skipped")
        else f"PASS {selftest.get('passed', 0)} / FAIL {selftest.get('failed', 0)}"
    )
    header = (
        '"""AI 生成的测试草稿 —— 需人工 review 后才可并入 tests/test_all.py。\n'
        "本文件由 pincontract.aiwork 生成，不在默认测试套件内，不写任何真值文件。\n"
        f"生成端点: {result.provider} / {result.model}\n"
        f"生成时间: {datetime.now().isoformat(timespec='seconds')}\n"
        f"草稿自测: {summary}{('（' + fail_note + '）') if fail_note and not selftest.get('ok') else ''}\n"
        '"""\n'
    )
    target.write_text(header + "\n" + code + "\n", encoding="utf-8")
    return {
        "report": str(target), "code": code, "text": result.text,
        "provider": result.provider, "model": result.model, "attempts": result.attempts,
        "selftest": selftest, "selftest_summary": summary, "rounds": attempt + 1,
    }


# ---------------------------------------------------------------- 3. Jenkinsfile 草稿


def generate_jenkins(
    out_dir: Path | None = None,
    config_path: Path | str | None = None,
    wiki_out: Path | None = None,
    feedback: str = "",
) -> dict[str, Any]:
    """需求4：AI 生成或更新 Jenkins 流水线脚本草稿。不覆盖现有 Jenkinsfile。

    feedback：自愈闭环上一轮的失败原因（静态门禁问题或实测失败详情）。
    非空时显式要求模型针对这些问题修订，而不是原样重吐。
    """
    wiki_text = context_for_ai(wiki_out)
    current = ROOT / "jenkins" / "Jenkinsfile"
    current_text = current.read_text(encoding="utf-8")[:4000] if current.is_file() else "(无)"

    user_msg = (
        "当前 Jenkinsfile：\n" + current_text
        + "\n\n源码树 wiki：\n" + wiki_text[:10000]
        + "\n\n请生成加入代码变动自动触发与资源限制后的 Jenkinsfile 草稿（仅一个 Groovy 代码块）。"
    )
    if feedback:
        user_msg += (
            "\n\n【上一版未通过，必须针对以下具体问题修订，不要重复同样的错误】\n"
            + feedback[:3000]
        )
    messages = [
        {"role": "system", "content": JENKINS_GEN_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    result: ChatResult | None = None
    code = ""
    problem = ""
    bad_providers: list[str] = []
    for attempt in range(3):
        result = chat(
            messages,
            config_path=config_path,
            timeout=LONG_TIMEOUT,
            max_tokens=CODE_MAX_TOKENS,
            exclude=bad_providers,
        )
        code = _extract_code_block(result.text, "groovy")
        low = code.lower()
        if "check" in low and "freeze" in low and not ("jenkins/jenkinsfile" in low and "write" in low):
            problem = ""
            break
        # 守门不过：换一个端点重试，而不是把半成品写成流水线草稿
        problem = (
            "缺少 freeze/check 阶段"
            if ("check" not in low or "freeze" not in low)
            else "疑似自动覆盖 jenkins/Jenkinsfile"
        )
        if result.provider not in bad_providers:
            bad_providers.append(result.provider)
        if attempt < 2:
            retry_problem = (feedback + "；" if feedback else "") + problem
            messages = messages + [
                {"role": "assistant", "content": result.text[:4000]},
                {"role": "user", "content": (
                    f"上面的流水线不合格（{retry_problem}）。请重新输出完整 Groovy 代码块："
                    "必须保留 freeze（人工签核）与 check（校验，失败要 fail 流水线）两个 stage，"
                    "并加 pollSCM 自动触发、按变更路径条件执行、资源限制；不得写 jenkins/Jenkinsfile 本身。"
                )},
            ]
    assert result is not None
    if problem:
        raise ValueError(f"AI 生成的 Jenkinsfile {problem}，拒绝落盘")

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
