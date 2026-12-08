"""引脚契约生成：把冻结网表 + 知识库变成「板级接口规格书」。

注意用词：这叫 Pin Contract（引脚契约）/ 板级接口规格书，
不叫 datasheet —— datasheet 是原厂对器件的规定，是输入而不是产物。
本项目里 AI 生成的任何文档都不是真值来源，只做搬运与解释。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from .knowledge import KnowledgeBase
from .model import FrozenNetlist, Issue

# 实测等级说明（写进契约，让评审一眼看出验证深度）
TEST_LEVELS: list[tuple[str, str, str]] = [
    ("L0", "内部上下拉自回环", "引脚复用生效、未被硬件短路"),
    ("L1", "输出翻转 + 外部负载", "输出通路通"),
    ("L2", "器件 ID 回读", "总线语义正确（I²C/SPI 真的通了）"),
    ("L3", "外部治具回环", "双向通路（可选，需治具）"),
]


def build_contract(nl: FrozenNetlist, kb: KnowledgeBase) -> dict[str, Any]:
    """产出结构化契约。下游（固件生成、Jenkins 比对）都读这一份。"""
    rows: list[dict[str, Any]] = []

    for dev in nl.devices:
        info = kb.device(dev.part)
        for p in nl.pins_of(dev.ref):
            role = info.role_of(p.number) if info else ""
            funcs = kb.mcu_pin_functions(dev.part, p.name) if (info and info.is_mcu) else []
            special = kb.mcu_pin_special(dev.part, p.name) if (info and info.is_mcu) else None
            level = _suggest_level(role, bool(funcs), special)
            rows.append(
                {
                    "ref": dev.ref,
                    "part": dev.part,
                    "number": p.number,
                    "name": p.name,
                    "net": p.net,
                    "role": role,
                    "functions": funcs,
                    "special": special,
                    "test_level": level,
                }
            )

    return {
        "schema": "pincontract.contract/1",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source_sha256": nl.sha256,
        "signed_by": nl.signed_by,
        "devices": [d.to_dict() for d in nl.devices],
        "pins": rows,
        "test_levels": [{"level": a, "method": b, "proves": c} for a, b, c in TEST_LEVELS],
    }


def _suggest_level(role: str, is_mcu: bool, special: str | None) -> str:
    if special:
        return "skip"
    if role in ("i2c_scl", "i2c_sda", "spi_sck", "spi_mosi", "spi_miso"):
        return "L2"
    if role in ("gpio_out", "gpio_in", "indicator", "spi_cs", "pwm_in"):
        return "L1" if not is_mcu else "L0"
    if role in ("power", "ground", "nc", "resistor", "capacitor", "crystal"):
        return "skip"
    return "L0"


def render_contract_md(nl: FrozenNetlist, contract: dict[str, Any], issues: list[Issue]) -> str:
    """人可读的板级接口规格书（Markdown）。"""
    L: list[str] = []
    L.append("# 板级接口规格书 / Pin Contract")
    L.append("")
    L.append(f"- 生成时间：`{contract['generated_at']}`")
    L.append(f"- 网表来源：`{nl.source}`")
    L.append(f"- 网表哈希：`{nl.sha256[:16]}…`")
    L.append(f"- 签核人：`{nl.signed_by or '未签核'}`")
    L.append(f"- 器件数：{len(nl.devices)}　引脚数：{len(nl.pins)}")
    L.append("")
    L.append("> 本文档由确定性脚本从冻结网表生成，**不是** datasheet。")
    L.append("> 真值来源是「冻结网表 + 人工签核 + 器件知识库」，AI 不参与定义真值。")
    L.append("")

    L.append("## 实测等级定义")
    L.append("")
    L.append("| 级别 | 手段 | 能证明什么 |")
    L.append("|---|---|---|")
    for lv, method, proves in TEST_LEVELS:
        L.append(f"| {lv} | {method} | {proves} |")
    L.append("")

    L.append("## 引脚明细")
    L.append("")

    by_dev: dict[str, list[dict[str, Any]]] = {}
    for row in contract["pins"]:
        by_dev.setdefault(row["ref"], []).append(row)

    for dev in nl.devices:
        rows = by_dev.get(dev.ref, [])
        if not rows:
            continue
        L.append(f"### {dev.ref} — {dev.part or '型号未知'}（{dev.package or '封装未知'}）")
        L.append("")
        L.append("| 脚号 | 引脚名 | 网络 | 角色 | 实测级别 |")
        L.append("|---|---|---|---|---|")
        for r in sorted(rows, key=lambda x: x["number"]):
            net = r["net"] or "—"
            role = r["role"] or "—"
            flag = " ⚠" if r["special"] else ""
            L.append(
                f"| {r['number']} | {r['name']}{flag} | {net} | {role} | {r['test_level']} |"
            )
        L.append("")
        specials = [r for r in rows if r["special"]]
        if specials:
            L.append("**特殊引脚（不可挪作他用）：**")
            for r in specials:
                L.append(f"- `{r['name']}`（{r['number']} 脚）：{r['special']}")
            L.append("")

    L.append("## 静态校验结论")
    L.append("")
    if not issues:
        L.append("✅ 未发现问题。")
    else:
        errs = [i for i in issues if i.severity == "ERROR"]
        warns = [i for i in issues if i.severity == "WARN"]
        L.append(f"- 错误 **{len(errs)}** 条")
        L.append(f"- 警告 **{len(warns)}** 条")
        L.append("")
        for i in issues:
            L.append(f"- **[{i.severity}] {i.rule}** {i.location} — {i.message}")
            if i.suggestion:
                L.append(f"  - 建议：{i.suggestion}")
    L.append("")
    return "\n".join(L)


def render_contract_csv(contract: dict[str, Any]) -> str:
    """扁平 CSV，方便贴进表格或给工厂。"""
    head = [
        "ref",
        "part",
        "pin",
        "pin_name",
        "net",
        "role",
        "special",
        "test_level",
        "functions",
    ]
    lines = [",".join(head)]
    for r in contract["pins"]:
        fields = [
            r["ref"],
            r["part"],
            str(r["number"]),
            r["name"],
            r["net"] or "",
            r["role"] or "",
            r["special"] or "",
            r["test_level"],
            "|".join(r["functions"]),
        ]
        lines.append(",".join('"' + f.replace('"', '""') + '"' for f in fields))
    return "\n".join(lines) + "\n"


def save_contract(
    contract: dict[str, Any], nl: FrozenNetlist, issues: list[Issue], out_dir: Path
) -> dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    import json

    paths = {
        "json": out_dir / "pin_contract.json",
        "md": out_dir / "pin_contract.md",
        "csv": out_dir / "pin_contract.csv",
    }
    paths["json"].write_text(
        json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    paths["md"].write_text(render_contract_md(nl, contract, issues), encoding="utf-8")
    paths["csv"].write_text(render_contract_csv(contract), encoding="utf-8")
    return paths