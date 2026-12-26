"""一条命令回答「这台机器现在能跑到哪一步、缺什么、怎么补」。

只读设计：不写任何文件、不修改真值、不调用模型；串口枚举与 Jenkins 探测都是
只读操作。退出码只有两种：0 = 没有缺失项（可能有可选提示），1 = 有必需项缺失。

分级含义：
  OK   正常
  WARN 可选组件或尚未初始化的步骤（全新克隆出现是正常的）
  MISS 必需项缺失或真值基线不一致（必须处理，否则后续结论会失真）
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .knowledge import KnowledgeBase
from .model import FrozenNetlist

OK, WARN, MISS = "OK", "WARN", "MISS"
DEFAULT_JENKINS = "http://127.0.0.1:8080"


def find_project_base(start: Path | None = None) -> Path:
    """从 start（默认 cwd）定位带器件知识库的项目根，找不到则返回 start。

    先向上找（在源码目录或其子目录运行），再向上逐级向下探一层常见源码布局
    （在仓库根或上层工作区运行），不必先 cd 到特定目录。
    """
    cur = Path(start) if start is not None else Path.cwd()
    try:
        probe = cur.resolve()
        chain = (probe, *probe.parents)

        def has_kb(d: Path) -> bool:
            return ((d / "data" / "device_library.json").is_file()
                    and (d / "data" / "mcu_af_table.json").is_file())

        for cand in chain:
            if has_kb(cand):
                return cand
        for cand in chain:
            for rel in ("src/pin-contract-agent", "pin-contract-agent"):
                sub = cand / rel
                if has_kb(sub):
                    return sub
    except OSError:
        pass
    return cur


def _item(level: str, name: str, detail: str, hint: str = "") -> dict[str, str]:
    return {"level": level, "name": name, "detail": detail, "hint": hint}


# ---------------------------------------------------------------- 单项检查


def _check_python() -> dict[str, str]:
    v = sys.version_info
    detail = f"{v.major}.{v.minor}.{v.micro}（要求 >= 3.9）"
    if (v.major, v.minor) >= (3, 9):
        return _item(OK, "Python", detail)
    return _item(MISS, "Python", detail, "升级到 Python 3.9 或更高版本")


def _check_kb(base: Path) -> dict[str, str]:
    lib_p = base / "data" / "device_library.json"
    af_p = base / "data" / "mcu_af_table.json"
    missing = [p.name for p in (lib_p, af_p) if not p.is_file()]
    if missing:
        return _item(
            MISS,
            "器件知识库",
            "缺少 " + "、".join(missing),
            "在 src/pin-contract-agent 目录下运行（data/ 随仓库分发）",
        )
    try:
        KnowledgeBase.load(lib_p, af_p)
        lib = json.loads(lib_p.read_text(encoding="utf-8"))
        af = json.loads(af_p.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _item(
            MISS,
            "器件知识库",
            f"无法加载：{type(exc).__name__}: {exc}",
            "恢复 data/device_library.json 与 data/mcu_af_table.json",
        )
    ndev = len(lib.get("devices") or {})
    naf = len(af.get("mcus") or {})
    return _item(OK, "器件知识库", f"{ndev} 个器件 / {naf} 个 MCU 复用表")


def _check_pyserial() -> tuple[dict[str, str], bool]:
    try:
        import serial

        ver = getattr(serial, "__version__", "")
        return _item(OK, "pyserial", f"已安装 {ver}".strip()), True
    except Exception:  # noqa: BLE001 - 未安装按可选组件处理
        return (
            _item(
                WARN,
                "pyserial",
                "未安装（只影响真机串口采集，静态校验/比对不受影响）",
                "python -m pip install pyserial",
            ),
            False,
        )


def _check_serial(has_pyserial: bool) -> dict[str, str]:
    if not has_pyserial:
        return _item(WARN, "串口", "无法枚举（pyserial 未安装）", "python -m pip install pyserial")
    from .serial_capture import pick_serial_port

    port, detail = pick_serial_port()
    if port:
        return _item(OK, "串口", f"{detail}，capture 可自动选口")
    return _item(WARN, "串口", detail, "插好板子；多个串口时运行时加 --port COMx 或 --prefer CH340")


def _load_frozen(base: Path) -> tuple[FrozenNetlist | None, dict[str, str]]:
    p = base / "build" / "frozen_netlist.json"
    if not p.is_file():
        return None, _item(
            WARN,
            "冻结网表",
            "尚未生成（全新克隆的正常状态）",
            "演练：python -m pincontract freeze --input data/samples/esp8266_fixed_netlist.json --sign 你的名字",
        )
    try:
        nl = FrozenNetlist.load(p)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, _item(
            MISS, "冻结网表", f"内容无法解析：{type(exc).__name__}: {exc}", "删除 build/frozen_netlist.json 后重新冻结"
        )
    if nl.is_signed:
        return nl, _item(
            OK, "冻结网表", f"已签核：{nl.signed_by}，{len(nl.pins)} 脚，哈希 {nl.sha256[:12]}…"
        )
    return nl, _item(
        WARN, "冻结网表", f"存在但未签核（{len(nl.pins)} 脚，不具备真值效力）", "重新冻结并带 --sign 你的名字"
    )


def _check_expected(base: Path, frozen: FrozenNetlist | None) -> dict[str, str]:
    p = base / "firmware" / "generated" / "expected.json"
    if not p.is_file():
        return _item(
            WARN,
            "期望表",
            "尚未生成（真机比对前需要）",
            "python -m pincontract firmware --frozen build/frozen_netlist.json",
        )
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _item(
            MISS, "期望表", f"内容无法解析：{type(exc).__name__}: {exc}", "重跑 pca firmware 重新生成"
        )
    cases = len(data.get("cases") or [])
    sha = str(data.get("source_sha256") or "")
    if frozen is not None and frozen.sha256 and sha and sha != frozen.sha256:
        return _item(
            MISS,
            "期望表",
            f"基线过期：期望表来自 {sha[:12]}…，当前冻结网表是 {frozen.sha256[:12]}…",
            "重跑 python -m pincontract firmware --frozen build/frozen_netlist.json（否则 PASS/EXTRA 会失真）",
        )
    if not sha:
        return _item(
            WARN,
            "期望表",
            f"{cases} 项用例，但缺少 source_sha256，无法追溯基线",
            "重跑 pca firmware 生成带源哈希的期望表",
        )
    if frozen is None:
        return _item(WARN, "期望表", f"{cases} 项用例，源哈希 {sha[:12]}…（无冻结网表可核对）")
    return _item(OK, "期望表", f"{cases} 项用例，源哈希 {sha[:12]}… 与冻结网表一致")


def _check_model_config(base: Path) -> dict[str, str]:
    p = base / "config" / "model_api.json"
    if not p.is_file():
        return _item(
            WARN,
            "模型配置",
            "未配置（只影响 AI 功能；静态链路不需要）",
            "复制 config/model_api.example.json 为 model_api.json 并填 Key",
        )
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
        n = len(cfg.get("providers") or [])
    except (OSError, ValueError, AttributeError) as exc:
        return _item(WARN, "模型配置", f"不是合法 JSON：{type(exc).__name__}", "修正 config/model_api.json 或从示例重新复制")
    return _item(OK, "模型配置", f"已配置 {n} 个模型端点（Key 不在此处显示）")


def _check_jenkins(url: str) -> dict[str, str]:
    base = url.rstrip("/")
    try:
        req = urllib.request.Request(
            f"{base}/api/json?tree=jobs[name]", headers={"User-Agent": "pincontract-doctor"}
        )
    except ValueError as exc:
        return _item(WARN, "Jenkins", f"地址非法：{exc}", "检查 --jenkins-url，例如 http://127.0.0.1:8080")
    try:
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return _item(WARN, "Jenkins", f"{base} 可达，但需要登录", "浏览器打开页面登录（默认 admin / pca-jenkins）")
        return _item(WARN, "Jenkins", f"{base} 返回 HTTP {exc.code}", "查看 Jenkins 服务日志")
    except ValueError as exc:
        return _item(WARN, "Jenkins", f"地址非法：{exc}", "检查 --jenkins-url，例如 http://127.0.0.1:8080")
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        rname = type(reason).__name__
        text = str(reason).lower()
        if "timeout" in rname.lower() or "timed out" in text:
            why = "连接超时"
        elif isinstance(reason, ConnectionRefusedError) or "refused" in text:
            why = "连接被拒绝"
        else:
            why = rname
        return _item(
            WARN,
            "Jenkins",
            f"{base} 未启动或未响应（{why}，可选）",
            "双击 scripts/start_jenkins_local.bat（独立控制台窗口）",
        )
    try:
        data = json.loads(body)
    except ValueError:
        return _item(WARN, "Jenkins", f"{base} 返回的不是 Jenkins JSON", "确认地址端口指向 Jenkins 首页")
    names = [str(j.get("name")) for j in data.get("jobs") or [] if isinstance(j, dict)]
    if "io-test-agent" in names:
        return _item(OK, "Jenkins", f"{base} 可达，job io-test-agent 已创建")
    return _item(
        WARN,
        "Jenkins",
        f"{base} 可达，但未见 job io-test-agent（现有 {len(names)} 个 job）",
        "跑 install_all.bat 或 python scripts/bootstrap.py 创建",
    )


# ---------------------------------------------------------------- 汇总


def run_doctor(
    base: Path | None = None,
    *,
    jenkins_url: str | None = DEFAULT_JENKINS,
    check_serial: bool = True,
) -> dict[str, Any]:
    """按当前目录（或指定 base）做只读体检，返回结构化结果。"""
    base = find_project_base(base)
    checks: list[dict[str, str]] = [_check_python(), _check_kb(base)]
    ps_item, has_ps = _check_pyserial()
    checks.append(ps_item)
    if check_serial:
        checks.append(_check_serial(has_ps))
    frozen, frozen_item = _load_frozen(base)
    checks.append(frozen_item)
    checks.append(_check_expected(base, frozen))
    checks.append(_check_model_config(base))
    if jenkins_url:
        checks.append(_check_jenkins(jenkins_url))
    counts = {lvl: sum(1 for c in checks if c["level"] == lvl) for lvl in (OK, WARN, MISS)}
    return {
        "version": __version__,
        "base": str(base),
        "checks": checks,
        "counts": counts,
        "ok": counts[MISS] == 0,
    }


def render_doctor(result: dict[str, Any]) -> str:
    lines = [f"环境自检  v{result['version']}  {result['base']}"]
    for c in result["checks"]:
        lines.append(f"  [{c['level']}] {c['name']}：{c['detail']}")
        if c["hint"]:
            lines.append(f"         → {c['hint']}")
    c = result["counts"]
    if not result["ok"]:
        verdict = f"结论：缺少必需项（{c[MISS]} 项），按 → 补齐后再继续；其余步骤不受影响。"
    elif c[WARN]:
        verdict = f"结论：可运行（{c[OK]} 项正常 / {c[WARN]} 项提示，均属可选或尚未初始化的步骤）。"
    else:
        verdict = f"结论：全部就绪（{c[OK]} 项）。"
    lines.extend(["", verdict])
    return "\n".join(lines)
