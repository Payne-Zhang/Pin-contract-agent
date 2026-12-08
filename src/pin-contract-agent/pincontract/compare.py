"""比对：板子实测结果 vs 期望结果表。

这是整条链路的关键一步，也是唯一的「真值校验点」。
期望值来自冻结契约（不来自 AI），观测值来自板子上报。
两者不相交，所以这个比对是有效的 —— 不像 AI 写文档、AI 写测试那种自证循环。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_MISSING = "MISSING"
VERDICT_EXTRA = "EXTRA"


@dataclass
class Observation:
    id: str
    verdict: str
    detail: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def parse_serial_log(text: str) -> list[Observation]:
    """从串口日志中提取 JSON 行。容忍前后夹杂的启动打印。"""
    out: list[Observation] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in obj and "verdict" in obj:
            out.append(
                Observation(
                    id=str(obj["id"]),
                    verdict=str(obj["verdict"]).upper(),
                    detail=str(obj.get("detail", "")),
                    raw=obj,
                )
            )
    return out


@dataclass
class DiffRow:
    id: str
    net: str
    role: str
    level: str
    expected: str
    observed: str
    status: str

    @property
    def ok(self) -> bool:
        return self.status == VERDICT_PASS


def compare(expected: dict[str, Any], observations: Iterable[Observation]) -> list[DiffRow]:
    """逐项比对。缺失的用例算 FAIL —— 沉默不等于通过。"""
    obs_by_id = {o.id: o for o in observations}
    rows: list[DiffRow] = []
    seen: set[str] = set()

    for case in expected.get("cases", []):
        cid = case["id"]
        seen.add(cid)
        o = obs_by_id.get(cid)
        if o is None:
            rows.append(
                DiffRow(
                    id=cid,
                    net=case.get("net") or "",
                    role=case.get("role") or "",
                    level=case.get("level") or "",
                    expected="submitted",
                    observed="(no report)",
                    status=VERDICT_MISSING,
                )
            )
        else:
            rows.append(
                DiffRow(
                    id=cid,
                    net=case.get("net") or "",
                    role=case.get("role") or "",
                    level=case.get("level") or "",
                    expected="PASS",
                    observed=o.verdict,
                    status=o.verdict,
                )
            )

    # 板子报了契约里没有的项 —— 说明固件和契约不同步，同样要报
    for o in observations:
        if o.id not in seen:
            rows.append(
                DiffRow(
                    id=o.id,
                    net="",
                    role="",
                    level="",
                    expected="(not in contract)",
                    observed=o.verdict,
                    status=VERDICT_EXTRA,
                )
            )

    return rows


def summarize(rows: list[DiffRow]) -> dict[str, int]:
    s = {VERDICT_PASS: 0, VERDICT_FAIL: 0, VERDICT_MISSING: 0, VERDICT_EXTRA: 0}
    for r in rows:
        s[r.status] = s.get(r.status, 0) + 1
    s["total"] = len(rows)
    s["ok"] = s[VERDICT_PASS]
    s["bad"] = s["total"] - s[VERDICT_PASS]
    return s


def render_report_md(
    rows: list[DiffRow], expected: dict[str, Any], build: dict[str, Any] | None = None
) -> str:
    s = summarize(rows)
    L: list[str] = []
    L.append("# IO 测试报告（板子实测 vs 引脚契约）")
    L.append("")
    if build:
        for k, v in build.items():
            L.append(f"- {k}：`{v}`")
    L.append(f"- 契约来源哈希：`{str(expected.get('source_sha256',''))[:16]}…`")
    L.append(f"- 签核人：`{expected.get('signed_by') or '未签核'}`")
    L.append("")
    L.append(f"## 结论：{'✅ PASS' if s['bad'] == 0 else '❌ FAIL'}")
    L.append("")
    L.append("| 通过 | 失败 | 缺失 | 多余 | 合计 |")
    L.append("|---|---|---|---|---|")
    L.append(
        f"| {s[VERDICT_PASS]} | {s[VERDICT_FAIL]} | {s[VERDICT_MISSING]} | "
        f"{s[VERDICT_EXTRA]} | {s['total']} |"
    )
    L.append("")

    bad = [r for r in rows if not r.ok]
    if bad:
        L.append("## 不一致明细")
        L.append("")
        L.append("| 引脚 | 网络 | 角色 | 级别 | 期望 | 实测 | 状态 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in bad:
            L.append(
                f"| {r.id} | {r.net or '—'} | {r.role or '—'} | {r.level or '—'} | "
                f"{r.expected} | {r.observed} | **{r.status}** |"
            )
        L.append("")
    else:
        L.append("## 全部一致")
        L.append("")
        L.append(f"契约内 {s['total']} 项全部 PASS，无缺失、无多余上报。")
        L.append("")

    if s["total"]:
        L.append("## 明细")
        L.append("")
        L.append("| 引脚 | 网络 | 角色 | 级别 | 状态 |")
        L.append("|---|---|---|---|---|")
        for r in rows:
            mark = "✅" if r.ok else "❌"
            L.append(
                f"| {r.id} | {r.net or '—'} | {r.role or '—'} | {r.level or '—'} | {mark} {r.status} |"
            )
        L.append("")

    L.append("---")
    L.append("")
    L.append("期望值来自冻结网表 + 人工签核 + 器件知识库；观测值来自板子实测。")
    L.append("两者独立，比对结果具备验证意义。")
    return "\n".join(L)


def write_junit(rows: list[DiffRow], path: Path, suite: str = "pin-contract") -> Path:
    """输出 JUnit XML，供 Jenkins 直接展示红/绿。"""
    from xml.sax.saxutils import escape

    s = summarize(rows)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<testsuite name="{escape(suite)}" tests="{s["total"]}" '
        f'failures="{s["bad"]}" errors="0" skipped="0">',
    ]
    for r in rows:
        parts.append(
            f'  <testcase classname="{escape(r.role or "pin")}" '
            f'name="{escape(r.id)}">'
        )
        if not r.ok:
            parts.append(
                f'    <failure message="{escape(r.status)}">'
                f"期望={escape(r.expected)} 实测={escape(r.observed)} "
                f"网络={escape(r.net)}</failure>"
            )
        parts.append("  </testcase>")
    parts.append("</testsuite>")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts), encoding="utf-8")
    return path


def load_expected(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))