#!/usr/bin/env python3
"""本地网页 GUI 后端（仅标准库，只监听 127.0.0.1）。

启动：
    python webgui/server.py
然后浏览器打开 http://127.0.0.1:8765

安全边界：
  · 不执行用户提交的任意命令，只调用固定的 CLI 子命令
  · 样例选择走白名单，不接受任意路径
  · 模型密钥不回显给浏览器（只给掩码）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pincontract import __version__  # noqa: E402
from pincontract.advice import generate_advice  # noqa: E402
from pincontract.aiwork import (  # noqa: E402
    generate_jenkins,
    generate_tests,
    review_pins,
)
from pincontract.apihub import (  # noqa: E402
    AllProvidersFailed,
    _call_one,
    chat,
    default_config,
    load_config,
    mask_key,
    public_config,
    resolve_key,
    save_config,
)
from pincontract.wiki import build_wiki  # noqa: E402
from pincontract.serial_capture import capture_serial, list_serial_ports, save_log  # noqa: E402
from pincontract import autopilot  # noqa: E402
from pincontract.doctor import DEFAULT_JENKINS, render_doctor, run_doctor  # noqa: E402
from pincontract.filewatch import Watcher, read_state as read_watch_state  # noqa: E402

SAMPLES: dict[str, dict[str, str]] = {
    "esp8266_fixed": {
        "label": "ESP8266 修复版（预期 0 ERROR）",
        "input": "data/samples/esp8266_fixed_netlist.json",
    },
    "esp8266_defect": {
        "label": "ESP8266 缺陷版（预期 2 ERROR）",
        "input": "data/samples/esp8266_defect_netlist.json",
    },
    "stm32_fixed": {
        "label": "STM32 修复版（预期 0 ERROR）",
        "input": "data/samples/fixed_board_netlist.json",
    },
    "stm32_defect": {
        "label": "STM32 缺陷版（预期 7 ERROR）",
        "input": "data/samples/sample_board_netlist.json",
    },
    "esp12f_real": {
        "label": "ESP-12F 真实 EDA 工程（预期 0 ERROR）",
        "input": "../../eda/esp12f-dev/netlist.json",
    },
    "esp12f_real_defect": {
        "label": "ESP-12F 真实工程缺陷版（ADC 接 3.3V）",
        "input": "../../eda/esp12f-dev/netlist_defect.json",
    },
}

BUILD_ROOT = ROOT / "build_web"
REPORTS_ROOT = ROOT / "reports_web"
AI_REPORTS = REPORTS_ROOT / "ai"
WIKI_DIR = ROOT / "wiki"
WEBGUI_DIR = Path(__file__).resolve().parent
INDEX = WEBGUI_DIR / "index.html"
TUTORIAL_PAGE = WEBGUI_DIR / "tutorial.html"
TUTORIAL_MD = ROOT.parent.parent / "docs" / "使用教程.md"
ENV = {**os.environ, "PYTHONPATH": str(ROOT)}

# AI 审查引脚表的输入白名单：真实 .eprj3 工程 + 全部样例网表。
# 不接受任意路径，避免网页变成任意文件读取器。
REVIEW_TARGETS: dict[str, dict[str, str]] = {
    "esp12f_eprj3": {
        "label": "ESP-12F 真实工程 .eprj3（优先解析原理图）",
        "input": "../../eda/esp12f-dev/PCA-ESP12F-DEV.eprj3",
    },
    **{k: {"label": v["label"], "input": v["input"]} for k, v in SAMPLES.items()},
}


def _read_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def run_cli(args: list[str], allow_fail: bool = False) -> dict[str, Any]:
    r = subprocess.run(
        [sys.executable, "-m", "pincontract.cli", *args],
        cwd=ROOT,
        env=ENV,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if r.returncode != 0 and not allow_fail:
        raise RuntimeError(f"{args[0]} 失败 (rc={r.returncode}):\n{r.stdout}\n{r.stderr}")
    return {"cmd": args[0], "rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr}


def run_pipeline(sample: str, sign: str, min_coverage: float) -> dict[str, Any]:
    if sample not in SAMPLES:
        raise ValueError(f"未知样例: {sample}")
    meta = SAMPLES[sample]
    build = BUILD_ROOT / sample
    build.mkdir(parents=True, exist_ok=True)
    frozen = build / "frozen.json"
    steps: list[dict[str, Any]] = []

    common = [
        "--lib", str(ROOT / "data" / "device_library.json"),
        "--af", str(ROOT / "data" / "mcu_af_table.json"),
    ]

    steps.append(run_cli([
        "freeze", "--input", str(ROOT / meta["input"]),
        *common, "--build", str(build), "--out", str(frozen), "--sign", sign,
    ]))
    steps.append(run_cli([
        "check", *common, "--frozen", str(frozen), "--build", str(build),
        "--min-coverage", str(min_coverage),
    ], allow_fail=True))
    steps.append(run_cli([
        "contract", *common, "--frozen", str(frozen), "--build", str(build),
    ]))
    steps.append(run_cli([
        "firmware", *common, "--frozen", str(frozen), "--build", str(build),
        "--out", str(build / "firmware"),
    ]))

    issues = _read_json(build / "issues.json") or []
    errors = [i for i in issues if i.get("severity") == "ERROR"]
    expected = _read_json(build / "firmware" / "expected.json") or {}

    return {
        "sample": sample,
        "label": meta["label"],
        "build_dir": str(build),
        "steps": steps,
        "issues": {
            "total": len(issues),
            "errors": len(errors),
            "warnings": sum(1 for i in issues if i.get("severity") == "WARN"),
            "top": [
                {
                    "rule": i.get("rule"),
                    "location": i.get("location"),
                    "message": i.get("message"),
                    "suggestion": i.get("suggestion"),
                    "table_ref": i.get("table_ref"),
                }
                for i in errors[:12]
            ],
        },
        "coverage": _read_json(build / "coverage.json"),
        "cases": len(expected.get("cases") or []),
    }


def run_compare(sample: str, log_text: str, board: str) -> dict[str, Any]:
    if sample not in SAMPLES:
        raise ValueError(f"未知样例: {sample}")
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    log = REPORTS_ROOT / f"{sample}_serial.log"
    log.write_text(log_text, encoding="utf-8")
    expected = BUILD_ROOT / sample / "firmware" / "expected.json"
    if not expected.is_file():
        raise RuntimeError("请先对同一样例运行一次流水线，生成 expected.json")

    step = run_cli([
        "compare", "--expected", str(expected), "--log", str(log),
        "--out", str(REPORTS_ROOT), "--board", board or "WEB_MANUAL",
    ], allow_fail=True)
    diff = _read_json(REPORTS_ROOT / "diff.json")
    rows = diff if isinstance(diff, list) else ((diff or {}).get("rows") or [])
    report = REPORTS_ROOT / "io_test_report.md"
    return {
        "rc": step["rc"],
        "stdout": step["stdout"],
        "stderr": step["stderr"],
        "rows": rows[:60],
        "total": len(rows),
        "bad": sum(1 for r in rows if str(r.get("status", "PASS")) != "PASS"),
        "report": str(report) if report.is_file() else "",
    }


def local_probe(_code: str, _draft: Path) -> dict[str, Any]:
    """实测探针（本地）：跑一遍完整确定性链路 + mock 采集 + 比对。

    这是「编译实测一次」在无 Jenkins 环境下的落地：验证的是链路能否闭合，
    不是验证草稿 Groovy 的字面内容（那由门禁 + 语法检查负责）。
    真机板级结论仍以 scripts/run_hardware_test.sh 为准。
    """
    sample = "esp8266_fixed"
    pipe = run_pipeline(sample, "autopilot", 0.9)
    if pipe["issues"]["errors"]:
        return {"ok": False, "detail": f"静态校验 {pipe['issues']['errors']} 个 ERROR"}
    # mock 采集：读本次生成的探针表（与 expected 同源），不读 expected.json，避免自证
    probes = BUILD_ROOT / sample / "firmware" / "board_pins.c"
    r = subprocess.run(
        [sys.executable, "scripts/mock_selftest.py", "--input", str(probes)],
        cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        return {"ok": False, "detail": f"mock 自检失败：{(r.stderr or r.stdout)[-500:]}"}
    cmp = run_compare(sample, r.stdout, "AUTOPILOT_MOCK")
    return {
        "ok": cmp["bad"] == 0,
        "detail": f"流水线 PASS · mock 采集比对 {cmp['total'] - cmp['bad']}/{cmp['total']} · rc={cmp['rc']}",
    }


def jenkins_probe(code: str, draft: Path) -> dict[str, Any]:
    """实测探针（Jenkins）：把草稿临时放到 job 脚本路径，触发一次构建并等结果。

    用完恢复原脚本，避免「实测」本身把草稿变成常驻。
    """
    import urllib.error as ue
    import urllib.request as ur

    base = os.environ.get("PCA_JENKINS_URL", "http://127.0.0.1:8080")
    token = os.environ.get("PCA_JENKINS_TOKEN", "")
    target = autopilot.PROMOTE_TARGET
    original = target.read_bytes() if target.is_file() else None
    tmp = draft.with_suffix(".jenkins-new")
    tmp.write_text(code, encoding="utf-8")
    try:
        target.write_bytes(tmp.read_bytes())
        req = ur.Request(f"{base}/job/io-test-agent/build", method="POST")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        with ur.urlopen(req, timeout=10) as resp:
            if resp.status not in (200, 201, 204):
                return {"ok": False, "detail": f"触发构建返回 HTTP {resp.status}"}
        # 轮询最近一次构建结果，最多 5 分钟
        deadline = time.time() + 300
        while time.time() < deadline:
            time.sleep(4)
            try:
                r = ur.Request(f"{base}/job/io-test-agent/lastBuild/api/json")
                if token:
                    r.add_header("Authorization", f"Bearer {token}")
                with ur.urlopen(r, timeout=8) as resp:
                    d = json.loads(resp.read().decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                continue
            if d.get("building"):
                continue
            return {"ok": d.get("result") == "SUCCESS",
                    "detail": f"Jenkins 构建 #{d.get('number')} → {d.get('result')}"}
        return {"ok": False, "detail": "等待 Jenkins 构建超时（5 分钟）"}
    except (ue.URLError, OSError) as exc:
        return {"ok": False, "detail": f"Jenkins 不可达：{exc}"}
    finally:
        tmp.unlink(missing_ok=True)
        if original is None:
            target.unlink(missing_ok=True)
        else:
            target.write_bytes(original)  # 实测结束恢复，是否常驻由闭环决定


def autopilot_run(mode: str = "local", max_rounds: int = 3) -> dict[str, Any]:
    """跑一次自愈闭环。mode=local 用本地实测，mode=jenkins 用真实 Jenkins 构建。"""
    lines: list[str] = []
    def generate(feedback: str) -> dict[str, Any]:
        return generate_jenkins(
            out_dir=autopilot.AUTOROOT / "ai", feedback=feedback,
        )
    probe = jenkins_probe if mode == "jenkins" else local_probe
    result = autopilot.self_heal_cycle(
        generate, probe, max_rounds=max_rounds,
        draft_path=autopilot.AUTOROOT / "Jenkinsfile.draft",
        log=lines.append,
    )
    result["mode"] = mode
    result["log"] = lines
    (autopilot.AUTOROOT).mkdir(parents=True, exist_ok=True)
    (autopilot.AUTOROOT / "last_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def trigger_check() -> dict[str, Any]:
    """文件变动触发动作：跑一次确定性校验 + mock 比对，返回可展示的结果。"""
    pipe = run_pipeline("esp8266_fixed", "autopilot", 0.9)
    probes = BUILD_ROOT / "esp8266_fixed" / "firmware" / "board_pins.c"
    r = subprocess.run(
        [sys.executable, "scripts/mock_selftest.py", "--input", str(probes)],
        cwd=ROOT, env=ENV, capture_output=True, text=True, timeout=120,
    )
    cmp = run_compare("esp8266_fixed", r.stdout, "AUTOPILOT_MOCK")
    return {"ok": pipe["issues"]["errors"] == 0 and cmp["bad"] == 0,
            "total": cmp["total"], "bad": cmp["bad"], "rc": cmp["rc"],
            "errors": pipe["issues"]["errors"]}


def doctor_status(want_jenkins: bool = True) -> dict[str, Any]:
    """只读环境体检；want_jenkins=False 可跳过 Jenkins 探针快速出结果。"""
    result = run_doctor(ROOT, jenkins_url=(DEFAULT_JENKINS if want_jenkins else None))
    return {**result, "rendered": render_doctor(result)}


WATCHER = Watcher(trigger_check)


def port_details() -> list[dict[str, Any]]:
    """本机串口详情（已按 rank_serial_ports 排序：桥接芯片 > 其他 USB > 主板口）。"""
    return list_serial_ports()


def list_ports() -> list[str]:
    """列出本机串口端口名（已排序），供前端下拉与提示；无 pyserial 时返回空列表。"""
    return [p["device"] for p in port_details()]


def sample_ready(sample: str) -> bool:
    """该样例是否已生成 expected.json（网页第 2 节采集/比对的前提）。"""
    return (BUILD_ROOT / sample / "firmware" / "expected.json").is_file()


def samples_status() -> list[dict[str, Any]]:
    """样例清单 + 期望表就绪标记，避免用户选完样例点采集才发现没跑过流水线。"""
    return [
        {"key": k, "label": v["label"], "ready": sample_ready(k)}
        for k, v in SAMPLES.items()
    ]


def capture_and_compare(sample: str, port: str, baud: int, seconds: float, board: str,
                        reset: bool = True) -> dict[str, Any]:
    """自动采集串口 → 直接比对契约。观测值来自板子，期望值来自冻结契约。"""
    if sample not in SAMPLES:
        raise ValueError(f"未知样例: {sample}")
    port = (port or "").strip()
    if not port:
        raise ValueError("请填写串口（如 COM5）；可点「刷新」重新扫描本机串口")
    expected = BUILD_ROOT / sample / "firmware" / "expected.json"
    if not expected.is_file():
        raise RuntimeError("请先对同一样例运行一次流水线，生成 expected.json")
    stop_ids: set[str] | None = None
    try:
        ep = json.loads(expected.read_text(encoding="utf-8"))
        ids = {str(c.get("id")) for c in ep.get("cases", []) if isinstance(c, dict) and c.get("id")}
        stop_ids = ids or None
    except (OSError, ValueError, AttributeError):
        stop_ids = None
    secs = max(2.0, min(60.0, float(seconds)))
    # 期望表全部用例都采到即提前返回，少等几秒；缺项时仍读满 secs
    cap = capture_serial(port, int(baud or 115200), secs, stop_ids=stop_ids, reset=bool(reset))
    if cap.get("error"):
        raise RuntimeError(cap["error"])
    REPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    log_path = save_log(cap["log_text"], REPORTS_ROOT / f"{sample}_serial.log")
    # 复用现有比对：把采集到的日志当输入，不经过浏览器手工粘贴
    cmp = run_compare(sample, cap["log_text"], board or "ESP8266_NODEMCU")
    missing = [str(r.get("id")) for r in cmp["rows"] if str(r.get("status")) == "MISSING"]
    hint = ""
    if missing:
        shown = "、".join(missing[:6]) + ("…" if len(missing) > 6 else "")
        if len(missing) >= cmp["total"] and cmp["total"] > 0:
            hint = ("一条观测都没采到：确认板子烧的是按当前契约生成的固件、波特率 115200、"
                    "板子已复位（或取消勾选「采集前复位」手动按 RST 再采）。")
        else:
            hint = (f"缺 {len(missing)} 项未采到（{shown}）：固件可能不是按当前契约生成的、"
                    "板子复位后还没跑完，或 USB 线接触不良中途断开。")
    return {
        "port": port, "baud": baud, "seconds": secs,
        "stopped_early": bool(cap.get("stopped_early")),
        "raw_lines": len(cap["raw_lines"]),
        "observations": cap["observations"],
        "log_path": _rel(log_path),
        "log_tail": "\n".join(cap["raw_lines"][-12:]),
        # 完整日志回填到网页文本框，便于留档/手工复核；极端噪声下限制行数防页面卡死
        "log_full": "\n".join(cap["raw_lines"][-200:]),
        "compare": cmp,
        "rc": cmp["rc"], "bad": cmp["bad"], "total": cmp["total"], "rows": cmp["rows"],
        "missing": missing, "hint": hint,
        "report": cmp["report"],
    }


def _rel(p: Any) -> str:
    """把绝对路径转成相对项目根的路径，便于在网页上直接显示。"""
    try:
        return str(Path(str(p)).resolve().relative_to(ROOT))
    except (ValueError, OSError):
        return str(p)


def latest_build() -> str:
    """最近一次生成过 expected.json 的构建目录（相对路径）；没有就返回空串。

    用途：网页刷新后前端的 lastBuild 会丢，决策建议应自己找得到构建目录，
    不该逼用户为了一个建议重跑流水线。
    """
    if not BUILD_ROOT.is_dir():
        return ""
    cands = [d for d in BUILD_ROOT.iterdir()
             if d.is_dir() and (d / "firmware" / "expected.json").is_file()]
    if not cands:
        return ""
    return _rel(max(cands, key=lambda d: d.stat().st_mtime))


def artifacts() -> list[dict[str, Any]]:
    """最近产物清单：让网页能显示时间戳，避免拿旧草稿当新结果。"""
    picks = [
        ("源码树 wiki", WIKI_DIR / "code_tree.md"),
        ("AI 引脚审查草稿", AI_REPORTS / "review" / "pin_review.draft.md"),
        ("AI 测试草稿", AI_REPORTS / "tests" / "test_generated_draft.py"),
        ("AI Jenkinsfile 草稿", AI_REPORTS / "jenkins" / "Jenkinsfile.draft"),
        ("决策建议", REPORTS_ROOT / "agent_advice.md"),
    ]
    rows: list[dict[str, Any]] = []
    for label, p in picks:
        if p.is_file():
            st = p.stat()
            rows.append({
                "label": label,
                "path": _rel(p),
                "size": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
            })
    return rows


def ensure_wiki() -> dict[str, Any] | None:
    """wiki 不存在就顺手生成一次（纯 AST，不调模型），返回 None 表示本来就有。"""
    if (WIKI_DIR / "code_tree.md").is_file():
        return None
    return build_wiki([ROOT], out_dir=WIKI_DIR)


def ai_wiki() -> dict[str, Any]:
    """需求3 的前置：扫描源码树，产出供 AI 使用的 wiki。纯 AST，不调模型。"""
    result = build_wiki([ROOT], out_dir=WIKI_DIR)
    return {
        "module_count": result["module_count"],
        "json": _rel(result["json"]),
        "md": _rel(result["md"]),
        "trees": [
            {
                "label": t["label"],
                "module_count": t["module_count"],
                "modules": [
                    {"path": m["path"], "classes": len(m.get("classes") or []),
                     "functions": len(m.get("functions") or [])}
                    for m in (t.get("modules") or [])[:40]
                ],
            }
            for t in result["trees"]
        ],
    }


def wiki_graph() -> dict[str, Any]:
    """把 code_tree.json 转成 3D 星图数据：节点(模块/类/函数/方法) + 依赖边。

    纯数据转换，不调模型、不写真值。图数据只用于前端可视化和代码路径搜索。
    """
    ensure_wiki()
    jpath = WIKI_DIR / "code_tree.json"
    if not jpath.is_file():
        raise RuntimeError(f"wiki 数据不存在：{jpath}")
    data = json.loads(jpath.read_text(encoding="utf-8"))

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    mod_index: dict[str, str] = {}      # 文件路径 -> 节点 id
    dotted_to_path: dict[str, str] = {}  # pincontract.advice -> pincontract/advice.py
    seen_edges: set[tuple[str, str, str]] = set()

    def add_edge(s: str, t: str, kind: str) -> None:
        if s == t:
            return
        key = (s, t, kind)
        if key in seen_edges:
            return
        seen_edges.add(key)
        edges.append({"s": s, "t": t, "k": kind})

    for tree in data.get("trees", []):
        for m in tree.get("modules", []):
            path = m["path"]
            mid = "m:" + path
            mod_index[path] = mid
            dotted_to_path[path[:-3].replace("/", ".")] = path
            nodes.append({
                "id": mid, "type": "module", "label": path.rsplit("/", 1)[-1],
                "full": path, "lines": m.get("lines", 0),
                "doc": (m.get("module_doc") or "").split("\n")[0][:140],
                "error": m.get("error", ""),
                "imports": m.get("imports", []),
            })
            for fn in m.get("functions", []):
                fid = f"f:{path}:{fn.get('name')}:{fn.get('line', 0)}"
                nodes.append({
                    "id": fid, "type": "function", "label": fn.get("name", ""),
                    "full": path + "::" + fn.get("name", ""), "module": mid,
                    "line": fn.get("line", 0), "sig": fn.get("signature", "")[:160],
                    "doc": (fn.get("doc") or "").split("\n")[0][:140],
                })
                add_edge(mid, fid, "has")
            for c in m.get("classes", []):
                cid = f"c:{path}:{c.get('name')}:{c.get('line', 0)}"
                nodes.append({
                    "id": cid, "type": "class", "label": c.get("name", ""),
                    "full": path + "::" + c.get("name", ""), "module": mid,
                    "line": c.get("line", 0), "doc": (c.get("doc") or "").split("\n")[0][:140],
                })
                add_edge(mid, cid, "has")
                for meth in c.get("methods", []):
                    pid = f"p:{path}:{c.get('name')}:{meth.get('name')}:{meth.get('line', 0)}"
                    nodes.append({
                        "id": pid, "type": "method", "label": meth.get("name", ""),
                        "full": path + "::" + c.get("name", "") + "." + meth.get("name", ""),
                        "module": mid, "line": meth.get("line", 0),
                        "sig": meth.get("signature", "")[:160],
                        "doc": (meth.get("doc") or "").split("\n")[0][:140],
                    })
                    add_edge(cid, pid, "has")

        # 依赖边：优先用 wiki 的 internal_deps，再补充 imports 内部匹配
        for tree in data.get("trees", []):
            for src, dests in tree.get("internal_deps", {}).items():
                s = mod_index.get(src)
                if not s:
                    continue
                for d in dests:
                    t = mod_index.get(dotted_to_path.get(d, d))
                    if t:
                        add_edge(s, t, "import")
            for m in tree.get("modules", []):
                s = mod_index.get(m["path"])
                if not s:
                    continue
                for imp in m.get("imports", []):
                    tpath = None
                    if imp in dotted_to_path:
                        tpath = dotted_to_path[imp]
                    else:
                        for dotted, p in dotted_to_path.items():
                            if imp.startswith(dotted + "."):
                                tpath = p
                                break
                    if tpath:
                        add_edge(s, mod_index[tpath], "import")

    counts: dict[str, int] = {}
    for n in nodes:
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    return {
        "nodes": nodes, "edges": edges, "counts": counts,
        "generated_at": data.get("generated_at", ""),
        "source_label": data.get("source_label", ""),
    }


def ai_review(target: str) -> dict[str, Any]:
    """需求1：AI 根据 .eprj3 检查引脚表。产物只写 reports_web/ai/review/。"""
    if target not in REVIEW_TARGETS:
        raise ValueError(f"未知审查目标: {target}")
    meta = REVIEW_TARGETS[target]
    src = (ROOT / meta["input"]).resolve()
    if not src.exists():
        raise RuntimeError(f"输入不存在: {src}")
    out = review_pins(src, out_dir=AI_REPORTS / "review")
    return {
        "target": meta["label"],
        "source": out["table"]["source"],
        "device_count": out["table"]["device_count"],
        "pin_count": out["table"]["pin_count"],
        "text": out["text"],
        "report": _rel(out["report"]),
        "provider": out["provider"],
        "model": out["model"],
        "attempts": out["attempts"],
    }


def ai_gentest(sample: str) -> dict[str, Any]:
    """需求2：AI 基于代码树 wiki 生成 pytest 草稿。语法自检不过就报错，不落盘。"""
    contract = None
    if sample:
        cand = BUILD_ROOT / sample / "pin_contract.json"
        if cand.is_file():
            contract = cand
    built = ensure_wiki()  # 不再要求用户必须先点「扫描源码树」
    out = generate_tests(contract_path=contract, out_dir=AI_REPORTS / "tests")
    return {
        "wiki_auto_built": bool(built),
        "used_contract": _rel(contract) if contract else "(无，仅基于 wiki)",
        "report": _rel(out["report"]),
        "code": out["code"],
        "provider": out["provider"],
        "model": out["model"],
        "attempts": out["attempts"],
        "selftest": out.get("selftest", {}),
        "selftest_summary": out.get("selftest_summary", ""),
        "rounds": out.get("rounds", 1),
    }


def ai_jenkins() -> dict[str, Any]:
    """需求4：AI 生成 Jenkinsfile 草稿。绝不覆盖 jenkins/Jenkinsfile。"""
    out = generate_jenkins(out_dir=AI_REPORTS / "jenkins")
    return {
        "report": _rel(out["report"]),
        "code": out["code"],
        "provider": out["provider"],
        "model": out["model"],
        "attempts": out["attempts"],
    }


def _probe_provider(p: dict[str, Any], req: dict[str, Any]) -> dict[str, Any]:
    """探测单个端点。只依赖入参，便于并发与打桩测试。"""
    name = str(p.get("name", "?"))
    row: dict[str, Any] = {
        "provider": name, "model": str(p.get("model", "")),
        "has_key": bool(resolve_key(p)), "enabled": bool(p.get("enabled", True)),
    }
    started = time.monotonic()
    try:
        if not row["enabled"]:
            row.update(status="skip", detail="未启用")
        elif not row["has_key"]:
            row.update(status="no_key", detail="未填密钥")
        else:
            text = _call_one(p, [{"role": "user", "content": "只回复 OK 两个字"}], req)
            row.update(status="ok", detail=(text or "").strip()[:80])
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:160]
        hint = {
            401: "密钥无效或未生效",
            403: "无权访问该模型/该地区被限制",
            404: "base_url 或模型名不存在",
        }.get(exc.code, "")
        # 429 是「额度/频率到了」，不是「密钥错」：单独标记，避免误判成密钥失效
        if exc.code == 429:
            row.update(status="limited",
                       detail=f"限流（密钥有效，稍后重试或走自动切换）：{body}")
        else:
            row.update(status="fail", detail=f"HTTP {exc.code} {hint}：{body}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        row.update(status="fail", detail=f"网络错误（代理/防火墙？）：{exc}")
    except Exception as exc:  # noqa: BLE001
        row.update(status="fail", detail=f"{type(exc).__name__}: {exc}")
    row["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return row


def test_all_providers(timeout: float = 12.0) -> dict[str, Any]:
    """逐个端点探测，并发执行但按配置顺序输出。

    与 /api/llm-test 的区别：那个走 auto 路由（成功一个就停），
    这个不 fallback，用来确认「我填的这几个到底哪一个能用」。
    并发是为了避免 N 个端点串起等 N × timeout。
    """
    cfg = load_config()
    req = {**(cfg.get("request") or {}), "timeout": timeout, "max_tokens": 24}
    providers = cfg.get("providers", [])
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(providers)))) as pool:
        rows = list(pool.map(lambda p: _probe_provider(p, req), providers))
    ok = sum(1 for r in rows if r["status"] == "ok")
    return {
        "rows": rows, "ok": ok, "total": len(rows),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = f"PinContractWeb/{__version__}"

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[web] {self.address_string()} - {fmt % args}")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            raise ValueError("请求体不是合法 JSON")

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                self._send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            elif path == "/favicon.ico":
                # 没有图标就明确回 204：否则浏览器每次开页都留一条 404，控制台看着像报错
                self._send(204, b"", "image/x-icon")
            elif path in ("/help", "/tutorial", "/tutorial.html"):
                self._send(200, TUTORIAL_PAGE.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/tutorial":
                if not TUTORIAL_MD.is_file():
                    raise RuntimeError(f"教程文件不存在：{TUTORIAL_MD}")
                self._json({"text": TUTORIAL_MD.read_text(encoding="utf-8")})
            elif path == "/api/status":
                self._json({
                    "version": __version__,
                    "samples": samples_status(),
                    "review_targets": [{"key": k, "label": v["label"]} for k, v in REVIEW_TARGETS.items()],
                    "config": public_config(load_config()),
                    "ports": list_ports(),
                    "port_details": port_details(),
                    "latest_build": latest_build(),
                    "artifacts": artifacts(),
                })
            elif path == "/api/doctor":
                q = urlparse(self.path).query
                self._json(doctor_status(want_jenkins="jenkins=0" not in q))
            elif path == "/api/wiki/graph":
                self._json(wiki_graph())
            elif path == "/api/ports":
                self._json({"ports": list_ports(), "details": port_details()})
            elif path == "/api/config":
                self._json(public_config(load_config()))
            else:
                self._json({"error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": str(exc)}, 500)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            body = self._body()
            if path == "/api/run":
                self._json(run_pipeline(
                    str(body.get("sample", "")),
                    str(body.get("sign") or "web-user"),
                    float(body.get("min_coverage", 0.9)),
                ))
            elif path == "/api/compare":
                self._json(run_compare(
                    str(body.get("sample", "")),
                    str(body.get("log", "")),
                    str(body.get("board", "")),
                ))
            elif path == "/api/capture":
                self._json(capture_and_compare(
                    str(body.get("sample", "")),
                    str(body.get("port") or ""),
                    int(body.get("baud", 115200)),
                    float(body.get("seconds", 12)),
                    str(body.get("board", "")),
                    bool(body.get("reset", True)),
                ))
            elif path == "/api/config":
                cfg = load_config()
                incoming = body.get("config") or {}
                cfg["mode"] = str(incoming.get("mode", cfg.get("mode", "auto")))
                cfg["selected"] = str(incoming.get("selected", cfg.get("selected", "")))
                old = {p.get("name"): p for p in cfg.get("providers", [])}
                merged: list[dict[str, Any]] = []
                for p in incoming.get("providers", []):
                    name = str(p.get("name", ""))
                    if not name:
                        continue
                    prev = dict(old.get(name, {}))
                    item = {**prev, **{k: v for k, v in p.items() if k != "api_key"}}
                    item["name"] = name
                    # 掩码/占位符代表「不修改」，避免把 **** 或 "(未配置)" 写回配置
                    key = str(p.get("api_key", "")).strip()
                    prev_mask = mask_key(str(prev.get("api_key", "")))
                    if key and key != prev_mask and key != "(未配置)" and "*" not in key and "★" not in key:
                        item["api_key"] = key
                    merged.append(item)
                if merged:
                    cfg["providers"] = merged
                save_config(cfg)
                self._json({"ok": True, "config": public_config(cfg)})
            elif path == "/api/config/reset":
                # 恢复默认端点列表，但保留同名端点已保存的密钥
                fresh = default_config()
                prev = {p.get("name"): p.get("api_key", "") for p in load_config().get("providers", [])}
                for p in fresh["providers"]:
                    if prev.get(p["name"]):
                        p["api_key"] = prev[p["name"]]
                fresh["selected"] = fresh["providers"][0]["name"] if fresh["providers"] else ""
                save_config(fresh)
                self._json({"ok": True, "config": public_config(fresh)})
            elif path == "/api/llm-test":
                msg = str(body.get("message") or "回复 OK 两个字即可")
                result = chat([{"role": "user", "content": msg}], timeout=60.0, max_tokens=256)
                self._json({
                    "provider": result.provider,
                    "model": result.model,
                    "reply": result.text[:400],
                    "attempts": result.attempts,
                })
            elif path == "/api/advice":
                # 刷新网页后 lastBuild 会丢：后端自己找最近一次构建，不再逼用户重跑
                build_dir = str(body.get("build_dir") or "") or latest_build()
                if not build_dir:
                    raise ValueError("请先在第 1 节运行一次流水线，生成构建目录后再要建议")
                self._json(generate_advice(Path(build_dir), REPORTS_ROOT))
            elif path == "/api/llm-test-all":
                self._json(test_all_providers(float(body.get("timeout", 12))))
            elif path == "/api/ai/wiki":
                self._json(ai_wiki())
            elif path == "/api/ai/review":
                self._json(ai_review(str(body.get("target", ""))))
            elif path == "/api/ai/gentest":
                self._json(ai_gentest(str(body.get("sample", ""))))
            elif path == "/api/ai/jenkins":
                self._json(ai_jenkins())
            elif path == "/api/autopilot/run":
                self._json(autopilot_run(
                    str(body.get("mode") or "local"),
                    int(body.get("max_rounds", 3)),
                ))
            elif path == "/api/autopilot/rollback":
                self._json(autopilot.rollback())
            elif path == "/api/watch/start":
                self._json(WATCHER.start())
            elif path == "/api/watch/stop":
                self._json(WATCHER.stop())
            elif path == "/api/watch/status":
                self._json(read_watch_state())
            elif path == "/api/autopilot/status":
                last = _read_json(autopilot.AUTOROOT / "last_result.json") or {}
                backups = sorted(
                    autopilot.BACKUP_DIR.glob(f"{autopilot.PROMOTE_TARGET.stem}.*.bak"),
                    key=lambda p: p.stat().st_mtime, reverse=True,
                ) if autopilot.BACKUP_DIR.is_dir() else []
                self._json({
                    "last": last,
                    "backups": [{"name": b.name, "mtime": datetime.fromtimestamp(
                        b.stat().st_mtime).strftime("%m-%d %H:%M")} for b in backups[:8]],
                    "promoted": autopilot.PROMOTE_TARGET.is_file(),
                })
            else:
                self._json({"error": "not found"}, 404)
        except AllProvidersFailed as exc:
            self._json({"error": str(exc)}, 502)
        except (ValueError, RuntimeError) as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)


def already_running(port: int) -> str | None:
    """端口上已有本程序在跑就返回它的版本号；探测不到（端口空闲或被别人占）返回 None。"""
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/status", timeout=2
        ) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        version = str(data.get("version", ""))
        return version or "unknown"
    except Exception:  # noqa: BLE001 - 探测失败一律视为「不是我们」
        return None


def main() -> None:
    port = int(os.environ.get("PCA_WEB_PORT", "8765"))
    # 先探活再 bind：Windows 的 SO_REUSEADDR 允许两个进程占同一端口，
    # 只靠 bind 报错拦不住重复启动，会变成两个实例抢连接。
    ver = already_running(port)
    if ver is not None:
        print(f"端口 {port} 上已有 WebGUI 在运行（v{ver}），无需重复启动。")
        print(f"直接打开： http://127.0.0.1:{port}/")
        return
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        print(f"端口 {port} 被其他程序占用：{exc}")
        print("换个端口：PCA_WEB_PORT=9000 python webgui/server.py")
        raise SystemExit(1) from exc
    print(f"Pin Contract Agent Web GUI  v{__version__}")
    print(f"打开浏览器： http://127.0.0.1:{port}")
    print("按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
