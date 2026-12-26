"""可运行测试案例 —— 赛事要求「至少 3 个写明安装步骤/运行命令/预期结果」。

覆盖三条最关键的断言：
  T1 校验器能抓到埋入的缺陷（有效性）
  T2 校验器对正确设计零误报（可信度）
  T3 比对器能识别不一致，不把沉默当通过（闭环可靠性）

运行：
    python -m pytest tests/ -v
或不用 pytest：
    python tests/test_all.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pincontract.compare import (  # noqa: E402
    Observation,
    compare,
    parse_serial_log,
    summarize,
)
from pincontract.advice import collect_context, generate_advice  # noqa: E402
from pincontract.aiwork import (  # noqa: E402
    collect_pin_table,
    generate_jenkins,
    generate_tests,
    review_pins,
)
from pincontract.wiki import build_wiki, context_for_ai, scan_tree  # noqa: E402
from pincontract.apihub import (  # noqa: E402
    AllProvidersFailed,
    ChatResult,
    chat,
    mask_key,
)
from pincontract.contract import build_contract  # noqa: E402
from pincontract.extract import (  # noqa: E402
    ExtractError,
    build_frozen,
    load_eprj3,
    load_intermediate,
    selfcheck,
)
from pincontract.firmware import build_expected  # noqa: E402
from pincontract.knowledge import KnowledgeBase  # noqa: E402
from pincontract.model import ERROR  # noqa: E402
from pincontract.rules import coverage, run_all  # noqa: E402

LIB = ROOT / "data" / "device_library.json"
AF = ROOT / "data" / "mcu_af_table.json"
SAMPLES = ROOT / "data" / "samples"


def _kb() -> KnowledgeBase:
    return KnowledgeBase.load(LIB, AF)


def _board(name: str):
    raw = load_intermediate(SAMPLES / name)
    parts = {d["ref"]: d["part"] for d in raw["devices"]}
    return build_frozen(raw, name, device_parts=parts)


# ---------------------------------------------------------------- T1


def test_defective_board_is_caught() -> None:
    """T1：有缺陷的板子必须被抓出来，且命中的是预期的那几条。"""
    nl = _board("sample_board_netlist.json")
    issues = run_all(nl, _kb())
    errs = [i for i in issues if i.severity == ERROR]

    rules_hit = {i.rule for i in errs}
    assert "R1.abs_max" in rules_hit, "未抓到电平域冲突（5V 灌进 3.3V 脚）"
    assert "R2.debug_pin" in rules_hit, "未抓到 SWD 调试口被占用"
    assert "R3.missing_pullup" in rules_hit, "未抓到 I2C 缺上拉"
    assert "R2.af_unsupported" in rules_hit, "未抓到复用功能不支持"

    locations = {i.location for i in errs}
    assert any("U1.11" in x for x in locations), "应报 PA1 电平域冲突"
    assert any("U1.34" in x for x in locations), "应报 PA13 (SWDIO) 被占"
    assert any("U1.37" in x for x in locations), "应报 PA14 (SWCLK) 被占"

    print(f"  T1 通过：缺陷板命中 {len(errs)} 条 ERROR，覆盖 4 类规则")


# ---------------------------------------------------------------- T2


def test_fixed_board_has_no_false_alarm() -> None:
    """T2：修好的板子必须零 ERROR —— 否则校验器只会制造噪音。"""
    nl = _board("fixed_board_netlist.json")
    issues = run_all(nl, _kb())
    errs = [i for i in issues if i.severity == ERROR]

    assert not errs, "修复版仍有 ERROR（假告警）：\n" + "\n".join(
        f"  {i.rule} {i.location} {i.message}" for i in errs
    )
    print("  T2 通过：修复版零 ERROR，无假告警")


def test_selfcheck_catches_missing_pin() -> None:
    """T2 补充：完整性自检必须能发现「解析漏脚」。"""
    nl = _board("sample_board_netlist.json")
    kb = _kb()

    # 正常应通过
    assert not selfcheck(nl, kb.packages)

    # 人为删掉一个引脚，模拟解析漏脚
    nl.pins = [p for p in nl.pins if not (p.ref == "U1" and p.number == 5)]
    problems = selfcheck(nl, kb.packages)
    assert any("U1" in p and "脚" in p for p in problems), (
        "删掉一个引脚后自检应报错，实际：" + str(problems)
    )
    print("  T2b 通过：漏脚被自检抓到")


# ---------------------------------------------------------------- T3


def test_compare_detects_mismatch() -> None:
    """T3：比对器必须抓到不一致，且把「没上报」判为失败而非通过。"""
    contract = build_contract(_board("sample_board_netlist.json"), _kb())
    expected = build_expected(contract)
    ids = [c["id"] for c in expected["cases"]]
    assert len(ids) >= 5, "测试用例太少，无法有效比对"

    # 场景 A：全部通过
    obs_ok = [Observation(id=i, verdict="PASS") for i in ids]
    rows = compare(expected, obs_ok)
    assert summarize(rows)["bad"] == 0

    # 场景 B：一个失败
    obs_bad = [Observation(id=i, verdict=("FAIL" if i == ids[0] else "PASS")) for i in ids]
    rows = compare(expected, obs_bad)
    assert summarize(rows)["FAIL"] == 1, "应报 1 条 FAIL"

    # 场景 C：一项没上报 —— 沉默不等于通过
    obs_missing = [Observation(id=i, verdict="PASS") for i in ids[1:]]
    rows = compare(expected, obs_missing)
    s = summarize(rows)
    assert s["MISSING"] == 1, f"缺失项应计为 MISSING，实际 {s}"

    # 场景 D：板子报了契约外的项 —— 固件与契约不同步
    obs_extra = [Observation(id=i, verdict="PASS") for i in ids] + [
        Observation(id="U9.99", verdict="PASS")
    ]
    rows = compare(expected, obs_extra)
    assert summarize(rows)["EXTRA"] == 1, "契约外上报应计为 EXTRA"

    print("  T3 通过：FAIL / MISSING / EXTRA 三种不一致都能识别")


def test_parse_serial_log_tolerates_noise() -> None:
    """T3 补充：串口日志必然混有启动打印，解析不能因此崩掉。"""
    text = "\n".join(
        [
            "boot ok",
            "{\"event\":\"begin\",\"count\":2}",
            "{\"id\":\"U1.2\",\"verdict\":\"PASS\",\"detail\":\"toggle ok\"}",
            "garbage line ###",
            "{\"id\":\"U1.25\",\"verdict\":\"FAIL\",\"detail\":\"no effect\"}",
            "{\"event\":\"end\",\"pass\":1,\"fail\":1}",
        ]
    )
    obs = parse_serial_log(text)
    assert len(obs) == 2, f"应只提取 2 条设备上报，实际 {len(obs)}"
    assert obs[1].verdict == "FAIL"
    print("  T3b 通过：串口噪声被正确容忍")


# ---------------------------------------------------------------- T4 端到端


def test_end_to_end_with_generated_firmware() -> None:
    """T4：把生成的固件真编译、真跑、真比对 —— 证明不是纸面流程。"""
    import shutil

    gcc = shutil.which("gcc")
    if not gcc:
        print("  T4 跳过：本机没有 gcc（CI 里应安装 gcc 后重跑）")
        return

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        env = dict(
            PYTHONPATH=str(ROOT),
        )
        gen = td / "gen"
        rc = subprocess.run(
            [
                sys.executable, "-m", "pincontract.cli", "freeze",
                "--input", str(SAMPLES / "sample_board_netlist.json"),
                "--sign", "test", "--out", str(td / "frozen.json"),
            ],
            cwd=ROOT, env={**__import__("os").environ, **env},
            capture_output=True, text=True,
        )
        assert rc.returncode == 0, rc.stdout + rc.stderr

        for cmd in (
            ["check", "--frozen", str(td / "frozen.json"), "--build", str(td / "b")],
            ["contract", "--frozen", str(td / "frozen.json"), "--build", str(td / "b")],
            ["firmware", "--build", str(td / "b"), "--out", str(gen)],
        ):
            r = subprocess.run(
                [sys.executable, "-m", "pincontract.cli"] + cmd,
                cwd=ROOT, env={**__import__("os").environ, **env},
                capture_output=True, text=True,
            )
            # check 返回 1 是预期的（板上确实有缺陷）
            if cmd[0] != "check":
                assert r.returncode == 0, f"{cmd[0]} 失败:\n{r.stdout}\n{r.stderr}"

        exe = td / "selftest"
        r = subprocess.run(
            [
                gcc, "-std=c99", "-w",
                "-I", str(gen), "-I", str(ROOT / "firmware" / "mock"),
                str(gen / "board_pins.c"),
                str(gen / "main_selftest.c"),
                str(ROOT / "firmware" / "mock" / "hal_mock.c"),
                "-o", str(exe),
            ],
            capture_output=True, text=True,
        )
        assert r.returncode == 0, f"生成的固件编译失败:\n{r.stderr}"

        run = subprocess.run([str(exe)], capture_output=True, text=True)
        assert '"event":"end"' in run.stdout, f"固件无结束标记:\n{run.stdout}"

        log = td / "serial.log"
        log.write_text(run.stdout, encoding="utf-8")
        cmp = subprocess.run(
            [
                sys.executable, "-m", "pincontract.cli", "compare",
                "--expected", str(gen / "expected.json"),
                "--log", str(log), "--out", str(td / "rep"),
            ],
            cwd=ROOT, env={**__import__("os").environ, **env},
            capture_output=True, text=True,
        )
        assert cmp.returncode == 0, f"比对未通过:\n{cmp.stdout}\n{cmp.stderr}"
        assert "PASS" in cmp.stdout

        print("  T4 通过：生成的固件编译→运行→比对，端到端闭环")


# ---------------------------------------------------------------- T5-T8 v0.2


def _official_enet_from_sample() -> dict:
    """把示例板转成嘉立创 EDA 官方网表结构，用来测 .eprj3 入口。"""
    raw = load_intermediate(SAMPLES / "sample_board_netlist.json")
    out: dict = {}
    for d in raw["devices"]:
        pins = {
            str(p["number"]): (p["net"] or "NC")
            for p in raw["pins"]
            if p["ref"] == d["ref"]
        }
        out[d["ref"]] = {
            "props": {
                "Designator": d["ref"],
                "DeviceName": d["part"],
                "Value": d["part"],
                "Footprint": d["package"],
            },
            "pins": pins,
        }
    return out


def test_eprj3_folder_with_official_enet() -> None:
    """T5：真实 .eprj3 文件夹工程 + .enet 能走通，不是只认 zip。"""
    raw = load_intermediate(SAMPLES / "sample_board_netlist.json")
    enet = _official_enet_from_sample()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "Demo"
        (root / "sch").mkdir(parents=True)
        (root / "Demo.eprj3").write_text(
            json.dumps({"version": "3.0", "name": "Demo"}), encoding="utf-8"
        )
        (root / "netlist.enet").write_text(
            json.dumps(enet, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        got = load_eprj3(root / "Demo.eprj3", AF)
        assert len(got["pins"]) == len(raw["pins"]), (
            f"官方网表抽取脚数不对: {len(got['pins'])} != {len(raw['pins'])}"
        )
        u1 = next(d for d in got["devices"] if d["ref"] == "U1")
        assert u1["part"] == "STM32F103C8T6"
        assert u1["package"] == "LQFP48"

        pa9 = next(p for p in got["pins"] if p["ref"] == "U1" and p["number"] == 30)
        assert pa9["name"] == "PA9", "应从 MCU 复用表补出物理脚号对应的引脚名"

        parts = {d["ref"]: d["part"] for d in got["devices"]}
        nl = build_frozen(got, "Demo.eprj3", device_parts=parts)
        assert not selfcheck(nl, _kb().packages), "官方网表抽取结果应通过完整性自检"

    print("  T5 通过：.eprj3 文件夹 + 官方 .enet 抽取成功")


def test_eprj3_zip_with_enet() -> None:
    """T6：zip 容器里的 .enet 也要能识别，兼容迁移数据。"""
    enet = _official_enet_from_sample()
    with tempfile.TemporaryDirectory() as td:
        archive = Path(td) / "Demo.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Demo/netlist.enet", json.dumps(enet, ensure_ascii=False))
        got = load_eprj3(archive, AF)
        assert len(got["pins"]) > 40, "zip 内 .enet 未被识别"
    print("  T6 通过：zip 容器内 .enet 抽取成功")


def test_eprj3_without_netlist_fails_loudly() -> None:
    """T7：只有原理图没有导出网表时必须显式报错，不能静默返回空表。"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "Demo"
        (root / "sch").mkdir(parents=True)
        (root / "Demo.eprj3").write_text("{}", encoding="utf-8")
        (root / "sch" / "P1.esch2").write_text(
            "\n".join(
                [
                    json.dumps({"type": "COMPONENT", "id": "ie1"}),
                    json.dumps(
                        {
                            "type": "ATTR",
                            "parentId": "ie1",
                            "key": "Designator",
                            "value": "U1",
                        }
                    ),
                ]
            ),
            encoding="utf-8",
        )
        try:
            load_eprj3(root / "Demo.eprj3")
        except ExtractError as e:
            msg = str(e)
            assert ".enet" in msg and "原理图" in msg, msg
        else:
            raise AssertionError("缺少 .enet 时应抛 ExtractError，而不是返回空网表")
    print("  T7 通过：无网表时显式报错，不静默产生空表")


def test_coverage_gate_blocks_false_green() -> None:
    """T8：知识库没覆盖到的脚不能算出绿灯 —— 覆盖率闸门要能熔断。"""
    nl = _board("fixed_board_netlist.json")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        frozen = td / "frozen.json"
        nl.save(frozen)
        data = json.loads(frozen.read_text(encoding="utf-8"))
        for d in data["devices"]:
            d["part"] = ""
        frozen.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        r = subprocess.run(
            [
                sys.executable, "-m", "pincontract.cli", "check",
                "--frozen", str(frozen), "--build", str(td / "b"),
                "--min-coverage", "0.99",
            ],
            cwd=ROOT,
            env={**__import__("os").environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
        )
        assert r.returncode == 1, r.stdout + r.stderr
        assert "R0.knowledge_coverage" in r.stdout, r.stdout
    print("  T8 通过：覆盖率不足被判 ERROR，避免假绿灯")


# ---------------------------------------------------------------- T9-T10 ESP8266


def test_esp8266_fixed_board_has_no_false_alarm() -> None:
    """T9：ESP8266 修复版零误报，且能生成可比对的自检表。"""
    kb = _kb()
    nl = _board("esp8266_fixed_netlist.json")
    issues = run_all(nl, kb)
    errs = [i for i in issues if i.severity == ERROR]
    assert not errs, "ESP8266 修复版有假告警:\n" + "\n".join(
        f"  {i.rule} {i.location} {i.message}" for i in errs
    )

    cov = __import__("pincontract.rules", fromlist=["coverage"]).coverage(nl, kb)
    assert cov["known"] == cov["total"], f"知识库覆盖不完整: {cov}"

    expected = build_expected(build_contract(nl, kb))
    assert len(expected["cases"]) >= 3, "ESP8266 样例应至少生成 3 个自检项"
    ids = {c["id"] for c in expected["cases"]}
    assert "U1.16" in ids, "GPIO4 翻转应进入自检表"
    assert "U1.6" in ids, "TOUT ADC 读取应进入自检表"
    print("  T9 通过：ESP8266 修复版零 ERROR，覆盖率 100%，自检表可用")


def test_esp8266_defect_board_is_caught() -> None:
    """T10：ESP8266 缺陷版同时命中电平域和启动脚两类错误。"""
    nl = _board("esp8266_defect_netlist.json")
    errs = [i for i in run_all(nl, _kb()) if i.severity == ERROR]
    rules_hit = {i.rule for i in errs}
    assert "R1.abs_max" in rules_hit, "未抓到 TOUT 误接 5V"
    assert "R2.debug_pin" in rules_hit, "未抓到启动脚 GPIO15 被当普通 IO"
    assert len(errs) == 2, f"预期 2 条 ERROR，实际 {len(errs)}: {rules_hit}"
    assert any("U1.13" in i.location for i in errs), "应定位到 GPIO15"
    print("  T10 通过：ESP8266 缺陷版命中 2 条 ERROR（5V 误接 + 启动脚被占）")


# ---------------------------------------------------------------- T11-T12 API / 边界


def _fake_cfg() -> dict:
    return {
        "mode": "auto",
        "selected": "second",
        "request": {"timeout": 1, "max_tokens": 10, "temperature": 0},
        "providers": [
            {"name": "first", "base_url": "https://a.invalid", "api_key": "", "model": "m",
             "enabled": True, "priority": 1},
            {"name": "second", "base_url": "https://b.invalid", "api_key": "", "model": "m",
             "enabled": True, "priority": 2},
        ],
    }


def test_apihub_auto_fallback_and_single() -> None:
    """T11：自动模式遇 429 切下一个；单选模式不 fallback；密钥不回显。"""
    calls: list[str] = []

    def fake_call(provider, messages, req_cfg):  # noqa: ANN001
        calls.append(provider["name"])
        if provider["name"] == "first":
            raise urllib.error.HTTPError(
                "https://a.invalid", 429, "rate limit", {}, None
            )
        return "下一个端点成功"

    cfg = _fake_cfg()
    with patch("pincontract.apihub._call_one", side_effect=fake_call):
        result = chat([{"role": "user", "content": "hi"}], cfg=cfg)
    assert result.text == "下一个端点成功"
    assert result.provider == "second"
    assert calls == ["first", "second"], f"自动切换顺序不对: {calls}"
    assert result.attempts[0]["status"] == "fail"

    cfg["mode"] = "single"
    cfg["selected"] = "first"
    calls.clear()
    with patch("pincontract.apihub._call_one", side_effect=fake_call):
        try:
            chat([{"role": "user", "content": "hi"}], cfg=cfg)
        except AllProvidersFailed:
            pass
        else:
            raise AssertionError("单选模式下失败应抛出，不能偷偷切到别的端点")
    assert calls == ["first"], "单选模式不应尝试第二个端点"

    masked = mask_key("sk-1234567890abcdef")
    assert "1234567890" not in masked and masked.startswith("sk-1"), masked
    print("  T11 通过：auto 自动切换、single 不 fallback、密钥不回显")


def test_advice_never_touches_truth() -> None:
    """T12：LLM 建议只写报告，不改真值文件。"""
    nl = _board("esp8266_fixed_netlist.json")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        bdir = td / "b"
        frozen = td / "frozen.json"
        nl.save(frozen)
        r = subprocess.run(
            [
                sys.executable, "-m", "pincontract.cli", "check",
                "--frozen", str(frozen), "--build", str(bdir),
            ],
            cwd=ROOT,
            env={**__import__("os").environ, "PYTHONPATH": str(ROOT)},
            capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stdout + r.stderr

        issues_before = (bdir / "issues.json").read_bytes()
        contract_before = (bdir / "frozen.json").read_bytes() if (bdir / "frozen.json").exists() else None
        ctx = collect_context(bdir)
        assert ctx["coverage"]["total"] == 42

        fake = ChatResult(text="建议：先修电平域冲突", provider="mock", model="mock-model")
        with patch("pincontract.advice.chat", return_value=fake):
            out = generate_advice(bdir, td / "reports")

        assert (td / "reports" / "agent_advice.md").is_file()
        assert out["provider"] == "mock"
        assert (bdir / "issues.json").read_bytes() == issues_before, "建议流程修改了 issues.json"
        if contract_before is not None:
            assert (bdir / "frozen.json").read_bytes() == contract_before
    print("  T12 通过：LLM 只写建议报告，不修改真值文件")


# ---------------------------------------------------------------- T13/T14 真实 EDA 工程


def _find_eda_dir() -> Path:
    """兼容两种目录布局：工作区 src/ 下，或交付包里与 pin-contract-agent 平级。"""
    candidates = [
        ROOT.parent.parent / "eda" / "esp12f-dev",  # io-test-agent/src/pin-contract-agent
        ROOT.parent / "eda" / "esp12f-dev",          # 交付包解压后
        ROOT / "eda" / "esp12f-dev",
    ]
    for c in candidates:
        if (c / "netlist.json").is_file():
            return c
    return candidates[0]


EDA = _find_eda_dir()


def _eda_board(name: str):
    raw = load_intermediate(EDA / name)
    parts = {d["ref"]: d["part"] for d in raw["devices"]}
    return build_frozen(raw, name, device_parts=parts)


def test_real_eda_project_has_no_false_alarm() -> None:
    """嘉立创 EDA 官方网表导出的 ESP-12F 工程，必须零误报。"""
    if not (EDA / "netlist.json").is_file():
        print("  T13 跳过：未找到 eda/esp12f-dev/netlist.json")
        return
    nl = _eda_board("netlist.json")
    issues = run_all(nl, _kb())
    errs = [i for i in issues if i.severity == ERROR]
    assert not errs, "\n".join(f"{i.rule}: {i.message}" for i in errs)
    cov = coverage(nl, _kb())
    assert cov["unknown"] == 0, cov
    print(f"  T13 通过：真实 EDA 工程零 ERROR，覆盖 {cov['known']}/{cov['total']}")


def test_real_eda_project_adc_overvoltage_is_caught() -> None:
    """同一工程只把 ADC 误接 3.3V，必须被 pin_abs_max 抓到。"""
    if not (EDA / "netlist_defect.json").is_file():
        print("  T14 跳过：未找到 eda/esp12f-dev/netlist_defect.json")
        return
    nl = _eda_board("netlist_defect.json")
    issues = run_all(nl, _kb())
    hits = [
        i for i in issues
        if i.rule == "R1.abs_max" and i.ref == "U1" and i.pin == 2
    ]
    assert hits, f"未命中 ADC 过压：{[i.rule for i in issues]}"
    assert "1.0V" in hits[0].message, hits[0].message
    print("  T14 通过：真实工程 ADC 误接 3.3V 被精确命中")


# ---------------------------------------------------------------- T15-T18 AI 扩展工作流


def test_wiki_generator_scans_source_tree() -> None:
    """T15：源码树 wiki 用 AST 抽模块/函数，AI 上下文不为空，不写真值。"""
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "wiki"
        r = build_wiki([ROOT], out_dir=out)
        assert r["module_count"] >= 10, f"扫到的模块太少: {r['module_count']}"
        assert (out / "code_tree.md").is_file()
        assert (out / "code_tree.json").is_file()
        ctx = context_for_ai(out)
        assert "def " in ctx and "class " in ctx, "wiki 里应有函数/类签名"
        # 扫描不应产生真值文件
        assert not (out / "issues.json").exists()
    print(f"  T15 通过：wiki 扫描 {r['module_count']} 模块，AI 上下文非空")


def test_ai_review_reads_eprj3_without_touching_truth() -> None:
    """T16：需求1 —— AI 审查读 .eprj3（回退导出网表），只写草稿。"""
    eda_dir = EDA
    if not (eda_dir / "netlist.json").is_file():
        print("  T16 跳过：无真实 EDA 网表")
        return
    prior = (eda_dir / "netlist.json").read_bytes()
    fake = ChatResult(
        text=(
            "1. 【位置 U1.4】【疑点：该脚未连接】【建议核查：确认是否为预留脚】【严重度：低】\n"
            "以上为 AI 审查意见，非真值，需人工复核"
        ),
        provider="mock",
        model="mock-model",
    )
    with tempfile.TemporaryDirectory() as td:
        with patch("pincontract.aiwork.chat", return_value=fake):
            out = review_pins(eda_dir / "PCA-ESP12F-DEV.eprj3", AF, out_dir=Path(td))
        draft = Path(out["report"])
        assert draft.is_file() and draft.name.endswith(".draft.md")
        assert out["table"]["pin_count"] > 0
        assert "回退" in out["table"]["source"] or "enet" in out["table"]["source"].lower()
    assert (eda_dir / "netlist.json").read_bytes() == prior, "审查流程修改了源网表"
    print("  T16 通过：AI 审查读工程网表，只写 draft，不改源")


def test_ai_generated_tests_are_guarded_and_draft_only() -> None:
    """T17：需求2 —— AI 生成测试代码草稿；语法自检 + 真值写入守门 + 不覆盖真测试。"""
    build_wiki([ROOT])
    prior_test = (ROOT / "tests" / "test_all.py").read_bytes()

    good = ChatResult(
        text="```python\ndef test_dummy():\n    \"\"\"占位\"\"\"\n    assert True\n```",
        provider="mock", model="mock-model",
    )
    with tempfile.TemporaryDirectory() as td:
        with patch("pincontract.aiwork.chat", return_value=good):
            out = generate_tests(out_dir=Path(td))
        draft = Path(out["report"])
        assert draft.is_file() and draft.name == "test_generated_draft.py"
        import ast
        ast.parse(draft.read_text(encoding="utf-8"))

        # 守门：代码里出现真值文件名必须拒绝落盘
        bad = ChatResult(text="```python\nopen('expected.json','w')\n```",
                         provider="mock", model="mock-model")
        with patch("pincontract.aiwork.chat", return_value=bad):
            try:
                generate_tests(out_dir=Path(td))
                raise AssertionError("写入真值的代码竟被接受")
            except ValueError:
                pass
    assert (ROOT / "tests" / "test_all.py").read_bytes() == prior_test, "AI 覆盖了真测试文件"
    print("  T17 通过：AI 测试草稿语法自检、真值守门、不覆盖真测试")


def test_ai_jenkinsfile_draft_preserves_gates() -> None:
    """T18：需求4 —— AI 生成 Jenkinsfile 草稿必须保留 freeze/check，不覆盖现有。"""
    current = (ROOT / "jenkins" / "Jenkinsfile").read_bytes()
    weak = ChatResult(text="```groovy\npipeline { stages { stage('x') { steps { echo 'hi' } } } }```",
                      provider="mock", model="mock-model")
    with tempfile.TemporaryDirectory() as td:
        with patch("pincontract.aiwork.chat", return_value=weak):
            try:
                generate_jenkins(out_dir=Path(td))
                raise AssertionError("缺少 freeze/check 的流水线竟被接受")
            except ValueError:
                pass

        good = ChatResult(
            text="```groovy\npipeline {\n  stages {\n    stage('freeze') { steps { sh 'pca freeze' } }\n"
                 "    stage('check') { steps { sh 'pca check' } }\n  }\n}\n```",
            provider="mock", model="mock-model",
        )
        with patch("pincontract.aiwork.chat", return_value=good):
            out = generate_jenkins(out_dir=Path(td))
        assert (Path(out["report"])).is_file()
    assert (ROOT / "jenkins" / "Jenkinsfile").read_bytes() == current, "AI 覆盖了现有 Jenkinsfile"
    print("  T18 通过：Jenkinsfile 草稿保留校验 stage，不覆盖现有流水线")


def test_provider_probe_distinguishes_rate_limit() -> None:
    """T19：逐个探测必须分清「限流」和「密钥失效」，否则用户会以为 Key 填错了。"""
    import io as _io

    from webgui import server as webgui_server

    def fake_call(provider, messages, req_cfg):  # noqa: ANN001, ARG001
        if provider["name"] == "first":
            raise urllib.error.HTTPError(
                "https://a.invalid", 429, "rate limit", {},
                _io.BytesIO(b'{"message":"TPM limit reached"}'),
            )
        if provider["name"] == "second":
            raise urllib.error.HTTPError(
                "https://b.invalid", 401, "unauthorized", {},
                _io.BytesIO(b'{"message":"invalid api key"}'),
            )
        return "OK"

    cfg = _fake_cfg()
    cfg["providers"][0]["api_key"] = "sk-dummy-a"
    cfg["providers"][1]["api_key"] = "sk-dummy-b"
    cfg["providers"].append({"name": "third", "base_url": "https://c.invalid",
                             "api_key": "sk-dummy-c", "model": "m",
                             "enabled": True, "priority": 3})

    with patch.object(webgui_server, "load_config", return_value=cfg), \
            patch.object(webgui_server, "_call_one", side_effect=fake_call):
        out = webgui_server.test_all_providers(timeout=1)

    status = {r["provider"]: r["status"] for r in out["rows"]}
    assert status["first"] == "limited", f"429 应标为限流而不是失败：{status}"
    assert status["second"] == "fail", f"401 才是真的失败：{status}"
    assert status["third"] == "ok", f"正常端点应为 ok：{status}"
    assert out["ok"] == 1, f"可用计数不该把限流算进去：{out}"
    detail = next(r["detail"] for r in out["rows"] if r["provider"] == "first")
    assert "限流" in detail and "密钥有效" in detail, f"限流说明不够清楚：{detail}"
    print("  T19 通过：429 判为限流（密钥有效），401 判为失败，不混淆")


def test_duplicate_launch_is_not_an_error() -> None:
    """T20：重复启动应提示「已在运行」并正常返回，不该报端口错误/崩掉。

    Windows 的 SO_REUSEADDR 允许两进程占同一端口，只靠 bind 报错拦不住重复启动，
    所以 main() 必须先探活；这条测试锁住那个行为。
    """
    from webgui import server as webgui_server

    with patch.object(webgui_server, "already_running", return_value="0.6.0"):
        webgui_server.main()  # 应立刻返回：既不抛异常，也不真的起服务
    print("  T20 通过：重复启动被友好拦下（退出码 0，不起第二个实例）")


def test_serial_capture_extracts_json_lines() -> None:
    """假串口验证采集器：只认含 id/verdict 的 JSON 行，事件行忽略，日志可送比对。"""
    from pincontract.serial_capture import capture_serial

    payload = [
        b'{"event":"boot","platform":"esp8266"}',
        b'{"id":"D1.1","verdict":"PASS","detail":"toggle ok"}',
        b'{"id":"U1.6","verdict":"FAIL","detail":"stuck"}',
        b"garbage \xff bytes",
        b'{"event":"done"}',
    ]

    class FakeSer:
        def __init__(self):
            self.i = 0
            self.dtr = False
            self.rts = False

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def reset_input_buffer(self):
            pass

        def readline(self):
            if self.i >= len(payload):
                return b""
            v = payload[self.i]
            self.i += 1
            return v

    class Clock:
        def __init__(self):
            self.t = 0.0

        def __call__(self):
            self.t += 0.1
            return self.t

    cap = capture_serial("COM9", 115200, 1.0,
                         reader_factory=lambda p, b: FakeSer(),
                         sleep_fn=lambda s: None, now_fn=Clock())
    assert cap["observations"] == 2, cap
    assert len(cap["json_lines"]) == 2
    assert '{"id":"U1.6","verdict":"FAIL","detail":"stuck"}' in cap["log_text"]
    print("  T21 通过：串口采集只提取有效观测 JSON 行")


def test_autopilot_gate_retry_and_promote(tmp=None) -> None:
    """自愈闭环：门禁不过不提升、失败回喂、通过后提升且可回滚，全程不碰真值。"""
    import tempfile
    from unittest.mock import patch

    from pincontract import autopilot

    GOOD = ("pipeline { agent any stages { stage('freeze') { steps { echo 'freeze' } } "
            "stage('check') { steps { echo 'check' } } } "
            "triggers { pollSCM('H/5 * * * *') } }")
    feedbacks: list[str] = []
    calls = {"n": 0}

    def fake_gen(feedback: str) -> dict:
        feedbacks.append(feedback)
        calls["n"] += 1
        # 第一轮故意给坏草稿（缺 check），第二轮给好的
        code = "pipeline { stages { stage('freeze'){} } }" if calls["n"] == 1 else GOOD
        return {"code": code, "provider": "fake", "model": "fake"}

    def fake_probe(code: str, draft: Path) -> dict:
        return {"ok": True, "detail": "mock 比对 3/3"}

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        target = td / "jenkins" / "Jenkinsfile.local"
        target.parent.mkdir(parents=True)
        target.write_text("ORIGINAL\n", encoding="utf-8")
        baks = td / "backups"
        baks.mkdir()
        # 绕过 groovy jar（本测试只验编排逻辑）
        with patch.object(autopilot, "PROMOTE_TARGET", target), \
             patch.object(autopilot, "BACKUP_DIR", baks), \
             patch.object(autopilot, "groovy_syntax_check", return_value={"status": "skip", "detail": ""}):
            result = autopilot.self_heal_cycle(
                fake_gen, fake_probe, max_rounds=3,
                draft_path=td / "draft.groovy",
            )
        assert result["ok"] is True, result
        assert result["rounds"] == 2, result
        assert feedbacks[0] == "" and "check" in feedbacks[1], feedbacks
        assert "freeze" in target.read_text(encoding="utf-8") and "check" in target.read_text(encoding="utf-8")
        assert len(list(baks.glob("*.bak"))) == 1, "提升前必须留备份"
        with patch.object(autopilot, "PROMOTE_TARGET", target), \
             patch.object(autopilot, "BACKUP_DIR", baks):
            rb = autopilot.rollback()
        assert rb["restored"] == str(target)
        assert target.read_text(encoding="utf-8").strip() == "ORIGINAL"
    print("  T22 通过：自愈闭环门禁拦截→反馈回喂→提升→回滚")


def test_autopilot_never_promotes_when_gate_fails() -> None:
    """门禁始终不过时绝不提升常驻脚本（ protecting truth boundary）。"""
    from unittest.mock import patch
    from pincontract import autopilot

    with patch.object(autopilot, "groovy_syntax_check", return_value={"status": "skip", "detail": ""}):
        probs = autopilot.validate_draft("pipeline { stages { echo 'hi' } }")
    assert any("freeze" in p for p in probs), probs
    assert any("check" in p for p in probs), probs
    # 带 || true 的 check 必须被拦
    bad = "pipeline { stages { stage('freeze'){} stage('check'){ sh 'check || true' } } triggers{pollSCM('x')} }"
    with patch.object(autopilot, "groovy_syntax_check", return_value={"status": "skip", "detail": ""}):
        probs2 = autopilot.validate_draft(bad)
    assert any("|| true" in p for p in probs2), probs2
    print("  T23 通过：门禁拦截弱化了校验的草稿")


def test_doctor_is_read_only_and_flags_stale_baseline() -> None:
    """T24：自检只读、缺项分级、基线过期判 MISS；CLI --json 可被 CI 读取。"""
    import shutil

    from pincontract.doctor import MISS, WARN, render_doctor, run_doctor

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        # 空目录：知识库缺失是必需项 → 不能报「可运行」
        empty = run_doctor(base, jenkins_url=None, check_serial=False)
        assert empty["ok"] is False, empty
        assert any(c["level"] == MISS and c["name"] == "器件知识库" for c in empty["checks"]), empty
        assert "结论：" in render_doctor(empty)

        # 补上知识库：全新克隆状态应为 ok（其余是提示，不误报缺失）
        (base / "data").mkdir()
        for n in ("device_library.json", "mcu_af_table.json"):
            shutil.copyfile(ROOT / "data" / n, base / "data" / n)
        before = {p.relative_to(base) for p in base.rglob("*")}
        fresh = run_doctor(base, jenkins_url=None, check_serial=False)
        assert fresh["ok"] is True, fresh
        assert not any(c["level"] == MISS for c in fresh["checks"]), fresh
        assert any(c["level"] == WARN and c["name"] == "冻结网表" for c in fresh["checks"]), fresh

        # 冻结网表与期望表源哈希不一致 → MISS，并给出重跑 firmware 的指引
        (base / "build").mkdir()
        (base / "build" / "frozen_netlist.json").write_text(json.dumps({
            "schema": "t", "frozen_at": "", "source": "t", "sha256": "a" * 64,
            "signed_by": "tester", "devices": [], "pins": [],
        }), encoding="utf-8")
        exp = base / "firmware" / "generated"
        exp.mkdir(parents=True)
        (exp / "expected.json").write_text(json.dumps({
            "cases": [{"id": "A", "verdict": "PASS"}], "source_sha256": "b" * 64,
        }), encoding="utf-8")
        stale = run_doctor(base, jenkins_url=None, check_serial=False)
        assert stale["ok"] is False, stale
        hit = next(c for c in stale["checks"] if c["name"] == "期望表")
        assert hit["level"] == MISS and "基线过期" in hit["detail"], hit
        assert "firmware" in hit["hint"], hit

        # 全程只读：除测试自己写的文件外没有新增/改动
        after = {p.relative_to(base) for p in base.rglob("*")}
        assert after - before == {
            Path("build"), Path("build/frozen_netlist.json"),
            Path("firmware"), Path("firmware/generated"), Path("firmware/generated/expected.json"),
        }, (before, after)

    # CLI 接线：--json 输出可解析、退出码与 ok 一致
    r = subprocess.run(
        [sys.executable, "-m", "pincontract", "doctor", "--json", "--jenkins-url", ""],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    out = json.loads(r.stdout)
    assert out["version"] and out["checks"], out
    assert (r.returncode == 0) == bool(out["ok"]), (r.returncode, out.get("counts"))
    print("  T24 通过：doctor 分级准确、基线过期判 MISS、只读且 --json 可解析")


def test_capture_stops_early_only_when_all_expected_seen() -> None:
    """T25：期望表用例全采齐即提前结束；缺项时读满时长，不少报 MISSING。"""
    from pincontract.serial_capture import capture_serial

    payload = [
        b'{"event":"boot"}',
        b'{"id":"D1.1","verdict":"PASS"}',
        b'{"id":"U1.6","verdict":"PASS"}',
        b'{"id":"U1.13","verdict":"PASS"}',
        b'{"event":"done"}',
    ]

    class FakeSer:
        def __init__(self, data):
            self.data = list(data)
            self.i = 0
            self.calls = 0
            self.dtr = False
            self.rts = False

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def reset_input_buffer(self):
            pass

        def readline(self):
            self.calls += 1
            if self.i >= len(self.data):
                return b""
            v = self.data[self.i]
            self.i += 1
            return v

    class Clock:
        def __init__(self):
            self.t = 0.0

        def __call__(self):
            self.t += 0.1
            return self.t

    ser = FakeSer(payload)
    cap = capture_serial("COM9", 115200, 5.0, reader_factory=lambda p, b: ser,
                         stop_ids={"D1.1", "U1.6", "U1.13"},
                         sleep_fn=lambda s: None, now_fn=Clock())
    assert cap["stopped_early"] is True, cap
    assert cap["observations"] == 3, cap
    assert ser.calls == 4, f"采齐后不应继续读：calls={ser.calls}"

    # 期望表里有一项板子没上报 → 不提前结束，读满时长并把缺项留给 compare 判 MISSING
    ser2 = FakeSer(payload)
    cap2 = capture_serial("COM9", 115200, 5.0, reader_factory=lambda p, b: ser2,
                          stop_ids={"D1.1", "U1.6", "U1.13", "U9.9"},
                          sleep_fn=lambda s: None, now_fn=Clock())
    assert cap2["stopped_early"] is False, cap2
    assert cap2["observations"] == 3 and '"done"' in cap2["log_text"], cap2
    assert ser2.calls > len(payload), f"缺项时应继续读到超时：calls={ser2.calls}"
    print("  T25 通过：串口采集采齐即提前结束；缺项时读满不省略")


def test_serial_errors_distinguish_vanished_from_busy() -> None:
    """T26：串口报错要分清「没这个口 / 中途掉线 / 被占用」，别一股脑说被占用。"""
    from unittest.mock import patch

    from pincontract import serial_capture as sc

    class SerialException(Exception):
        pass

    class Boom:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def reset_input_buffer(self):
            pass

        def readline(self):
            raise SerialException("ClearCommError failed (PermissionError(13, '拒绝访问。', None, 5))")

    def open_fail(port, baud):
        raise SerialException(f"could not open port '{port}': PermissionError(13, '拒绝访问。', None, 5)")

    # 1) 打开就失败且系统里没有这个端口 → 直说「没有这个端口」
    with patch.object(sc, "_port_present", return_value=False):
        r1 = sc.capture_serial("COM99", 115200, 1.0, reader_factory=open_fail)
    assert "没有这个端口" in r1["error"], r1
    assert r1["stopped_early"] is False

    # 2) 已打开、采集中途设备从系统消失 → 指向 USB 松动/重新插拔，而不是「被占用」
    with patch.object(sc, "_port_present", return_value=False):
        r2 = sc.capture_serial("COM5", 115200, 1.0, reader_factory=lambda p, b: Boom(), reset=False)
    assert "从系统消失" in r2["error"] and "重新插拔" in r2["error"], r2

    # 3) 端口还在但打不开 → 才提示被占用/驱动
    with patch.object(sc, "_port_present", return_value=True):
        r3 = sc.capture_serial("COM5", 115200, 1.0, reader_factory=open_fail)
    assert "被别的程序占用" in r3["error"], r3
    print("  T26 通过：串口报错分清没这个口 / 中途掉线 / 被占用")


def test_serial_port_ranking_prefers_bridges_and_never_guesses() -> None:
    """T27：串口排序把 CH340/CP210x 等桥接芯片排前；多口只给候选不替用户猜。"""
    from types import SimpleNamespace

    from pincontract.serial_capture import pick_serial_port, rank_serial_ports

    def port(dev, desc, vid=None, pid=None):
        return SimpleNamespace(device=dev, description=desc, vid=vid, pid=pid)

    ports = [
        port("COM1", "通信端口"),
        port("COM7", "USB 串口设备", 0x1234, 0x5678),
        port("COM3", "USB-SERIAL CH340", 0x1A86, 0x7523),
    ]
    ranked = rank_serial_ports(ports)
    assert [p["device"] for p in ranked] == ["COM3", "COM7", "COM1"], ranked
    assert ranked[0]["bridge"] == "CH340" and ranked[0]["usb"] is True
    assert ranked[1]["usb"] is True and ranked[1]["bridge"] == ""
    assert ranked[2]["usb"] is False

    # 多个 USB 口：不自动选，候选按优先级列出并标「优先」
    chosen, detail = pick_serial_port(ports)
    assert chosen is None, chosen
    assert "发现 2 个 USB 串口" in detail and "COM3" in detail and "优先" in detail, detail
    assert detail.index("COM3") < detail.index("COM7"), detail
    assert "COM1" not in detail, detail

    # 唯一 USB 口（即使带主板 COM1）：自动选中并带上桥接芯片名
    chosen, detail = pick_serial_port([port("COM1", "通信端口"), port("COM5", "USB-SERIAL CH340", 0x1A86, 0x7523)])
    assert chosen == "COM5" and "CH340" in detail, (chosen, detail)

    # 只有主板口：明确说未发现 USB 串口
    chosen, detail = pick_serial_port([port("COM1", "通信端口")])
    assert chosen is None and "未发现 USB 串口" in detail, (chosen, detail)
    print("  T27 通过：串口按桥接芯片排序，唯一才自动选、多口只列候选")


def test_sketch_command_assembles_without_overwrite() -> None:
    """T28：sketch 命令只搬运固件产物 + 写 sketch.ino；排除 main_selftest.c；默认不覆盖。"""
    from pincontract.sketch import SketchError, build_sketch

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        fw = base / "fw"
        fw.mkdir()
        for n in ("board_pins.h", "board_pins.c", "pin_hal.h", "main_selftest.c"):
            (fw / n).write_text(f"// {n}\n", encoding="utf-8")
        out = base / "sketch"

        res = build_sketch(fw, out, glue_dir=ROOT / "firmware" / "esp8266")
        assert sorted(res["files"]) == sorted([
            "board_pins.h", "board_pins.c", "pin_hal.h",
            "esp8266_hal.cpp", "main_arduino.cpp", "sketch.ino",
        ]), res
        assert res["excluded"] == ["main_selftest.c"], res
        got = sorted(p.name for p in out.iterdir())
        assert "main_selftest.c" not in got, got
        assert "pin-contract-agent" in (out / "sketch.ino").read_text(encoding="utf-8")
        assert (out / "board_pins.c").read_text(encoding="utf-8") == "// board_pins.c\n"

        # 非空目录默认拒绝覆盖，--force 才覆盖
        try:
            build_sketch(fw, out, glue_dir=ROOT / "firmware" / "esp8266")
            raise AssertionError("非空目录应拒绝覆盖")
        except SketchError as e:
            assert "非空" in str(e), e
        res2 = build_sketch(fw, out, glue_dir=ROOT / "firmware" / "esp8266", force=True)
        assert len(res2["files"]) == 6

        # 固件产物不齐：报清楚缺哪个文件
        (fw / "pin_hal.h").unlink()
        try:
            build_sketch(fw, base / "s2", glue_dir=ROOT / "firmware" / "esp8266")
            raise AssertionError("缺文件应报错")
        except SketchError as e:
            assert "pin_hal.h" in str(e), e

        # CLI 接线：成功 rc=0；目标非空 rc=2
        (fw / "pin_hal.h").write_text("// pin_hal.h\n", encoding="utf-8")
        r = subprocess.run(
            [sys.executable, "-m", "pincontract", "sketch",
             "--firmware", str(fw), "--out", str(base / "cli_sk")],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert r.returncode == 0 and (base / "cli_sk" / "sketch.ino").is_file(), (r.returncode, r.stderr)
        r2 = subprocess.run(
            [sys.executable, "-m", "pincontract", "sketch",
             "--firmware", str(fw), "--out", str(base / "cli_sk")],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert r2.returncode == 2 and "--force" in r2.stderr, (r2.returncode, r2.stderr)
    print("  T28 通过：sketch 拼装齐全、排除 main_selftest.c、默认不覆盖、缺文件报错")


def test_mock_fault_injection_fails_any_board() -> None:
    """T29：mock 故障注入只打第一个探针，ESP8266 这类非 STM32 探针表同样能演示红灯。"""
    with tempfile.TemporaryDirectory() as td:
        pins = Path(td) / "board_pins.c"
        pins.write_text(
            "const pin_probe_t board_pin_probes[] = {\n"
            '  { "D1", 1, "GPIO5", "LED", "indicator", ACT_GPIO_TOGGLE, "toggle ok" },\n'
            '  { "U1", 6, "TOUT", "ADC", "analog_in", ACT_ADC_READ, "adc in range" },\n'
            "};\n",
            encoding="utf-8",
        )
        ok = subprocess.run(
            [sys.executable, "scripts/mock_selftest.py", "--input", str(pins)],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert ok.returncode == 0, ok.stdout + ok.stderr
        bad = subprocess.run(
            [sys.executable, "scripts/mock_selftest.py", "--input", str(pins), "--inject-fault"],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert bad.returncode == 1, bad.stdout + bad.stderr
        lines = [json.loads(x) for x in bad.stdout.splitlines() if x.startswith("{")]
        obs = [x for x in lines if "id" in x and "verdict" in x]
        assert obs[0]["verdict"] == "FAIL" and obs[1]["verdict"] == "PASS", obs
        assert any(x.get("event") == "fault_injected" and x.get("target") == "D1.1" for x in lines), lines
    print("  T29 通过：故障注入对任意板型都让第一个探针 FAIL（rc=1）")


def test_webgui_status_exposes_sample_readiness_and_reset() -> None:
    """T30：网页状态带样例就绪标记与排序后的串口详情；reset 开关透传到采集；缺项有原因提示。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("pca_webgui_server", ROOT / "webgui" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        (base / "esp8266_fixed" / "firmware").mkdir(parents=True)
        (base / "esp8266_fixed" / "firmware" / "expected.json").write_text("{}", encoding="utf-8")
        with patch.object(srv, "BUILD_ROOT", base):
            assert srv.sample_ready("esp8266_fixed") is True
            assert srv.sample_ready("esp8266_defect") is False
            rows = srv.samples_status()
            by = {r["key"]: r for r in rows}
            assert by["esp8266_fixed"]["ready"] is True and by["esp8266_defect"]["ready"] is False
            assert all("label" in r for r in rows)

        fake_ports = [{"device": "COM3", "description": "USB-SERIAL CH340", "usb": True, "bridge": "CH340"}]
        with patch.object(srv, "list_serial_ports", return_value=fake_ports):
            assert srv.list_ports() == ["COM3"]
            assert srv.port_details()[0]["bridge"] == "CH340"

        # capture_and_compare：reset=False 透传；缺 1 项给出原因提示
        (base / "reports").mkdir()
        calls = {}

        def fake_cap(port, baud, secs, stop_ids=None, reset=True):
            calls["reset"] = reset
            return {"raw_lines": ['{"id":"D1.1","verdict":"PASS"}'], "json_lines": [],
                    "log_text": '{"id":"D1.1","verdict":"PASS"}\n',
                    "observations": 1, "stopped_early": False}

        def fake_cmp(sample, log_text, board):
            return {"rc": 1, "stdout": "", "stderr": "",
                    "rows": [{"id": "D1.1", "status": "PASS"}, {"id": "D1.2", "status": "MISSING"}],
                    "total": 2, "bad": 1, "report": ""}

        with patch.object(srv, "BUILD_ROOT", base), patch.object(srv, "REPORTS_ROOT", base / "reports"), \
             patch.object(srv, "capture_serial", fake_cap), patch.object(srv, "run_compare", fake_cmp):
            res = srv.capture_and_compare("esp8266_fixed", "COM3", 115200, 5, "ESP8266_NODEMCU", reset=False)
        assert calls["reset"] is False, calls
        assert res["missing"] == ["D1.2"], res
        assert "缺 1 项" in res["hint"] and "D1.2" in res["hint"], res["hint"]
    print("  T30 通过：样例就绪标记、串口详情、reset 透传与缺项原因提示")


def test_doctor_finds_project_base_and_prefers_bridge() -> None:
    """T31：doctor 从任意子目录向上定位真值基线；多 USB 串口可按桥接芯片消歧。"""
    from types import SimpleNamespace

    from pincontract import cli
    from pincontract.doctor import find_project_base
    from pincontract.serial_capture import pick_serial_port

    def port(dev, desc, vid=None, pid=None):
        return SimpleNamespace(device=dev, description=desc, vid=vid, pid=pid)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        (base / "data").mkdir()
        (base / "data" / "device_library.json").write_text("{}", encoding="utf-8")
        (base / "data" / "mcu_af_table.json").write_text("{}", encoding="utf-8")
        sub = base / "a" / "b" / "c"
        sub.mkdir(parents=True)
        assert find_project_base(sub) == base.resolve(), find_project_base(sub)

    # 从知识库子目录或仓库根跑 CLI doctor，都应定位到同一项目根并报知识库 OK
    for cwd in (ROOT / "data", ROOT.parent.parent):
        r = subprocess.run(
            [sys.executable, "-m", "pincontract", "doctor", "--json", "--jenkins-url", ""],
            cwd=cwd, capture_output=True, text=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(ROOT)},
        )
        assert r.returncode == 0, r.stdout + r.stderr
        out = json.loads(r.stdout)
        assert Path(out["base"]).resolve() == ROOT.resolve(), (cwd, out["base"])
        kb = [c for c in out["checks"] if c["name"] == "器件知识库"]
        assert kb and kb[0]["level"] == "OK", (cwd, kb)

    # 两个 USB 串口：默认不猜；--prefer CH340（大小写不敏感）唯一命中才自动选
    ports = [
        port("COM1", "通信端口"),
        port("COM3", "USB-SERIAL CH340", 0x1A86, 0x7523),
        port("COM9", "CP210x USB to UART", 0x10C4, 0xEA60),
    ]
    p0, d0 = pick_serial_port(ports)
    assert p0 is None and "--prefer" in d0, (p0, d0)
    p1, d1 = pick_serial_port(ports, prefer_bridge="ch340")
    assert p1 == "COM3" and "按 CH340 筛选" in d1, (p1, d1)
    p2, d2 = pick_serial_port(ports, prefer_bridge="CP210x")
    assert p2 == "COM9", (p2, d2)
    p3, d3 = pick_serial_port(ports, prefer_bridge="PL2303")
    assert p3 is None and "未发现 PL2303" in d3, (p3, d3)
    assert cli.build_parser().parse_args(["capture", "--prefer", "CH340"]).prefer == "CH340"
    print("  T31 通过：doctor 自动定位项目根；多串口按桥接芯片消歧且不猜")


def test_capture_progress_and_webgui_doctor() -> None:
    """T32：采集进度回调可用且异常不中断；T33：网页环境自检只读并带渲染文本。"""
    from pincontract import serial_capture as sc

    payload = [
        b'{"event":"boot"}',
        b'{"id":"D1.1","verdict":"PASS"}',
        b'{"id":"U1.6","verdict":"PASS"}',
        b'{"id":"U1.13","verdict":"PASS"}',
    ]

    class FakeSer:
        def __init__(self, data):
            self.data = list(data)
            self.i = 0
            self.dtr = False
            self.rts = False

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def reset_input_buffer(self):
            pass

        def readline(self):
            if self.i >= len(self.data):
                return b""
            v = self.data[self.i]
            self.i += 1
            return v

    class Clock:
        def __init__(self):
            self.t = 0.0

        def __call__(self):
            self.t += 0.3
            return self.t

    events = []

    def bad_progress(info):
        events.append(dict(info))
        raise RuntimeError("UI 报错不该影响串口采集")

    cap = sc.capture_serial(
        "COM9", 115200, 5.0, reader_factory=lambda p, b: FakeSer(payload),
        stop_ids={"D1.1", "U1.6", "U1.13"}, sleep_fn=lambda s: None,
        now_fn=Clock(), progress=bad_progress,
    )
    assert cap["stopped_early"] is True and cap["observations"] == 3, cap
    assert events and events[-1]["seen"] == 3 and events[-1]["wanted"] == 3, events
    assert events[-1]["observations"] == 3, events
    print("  T32 通过：采集进度回调完整上报，回调异常不中断采集")

    import importlib.util

    spec = importlib.util.spec_from_file_location("pca_webgui_server2", ROOT / "webgui" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    real = srv.doctor_status(want_jenkins=False)
    assert real["rendered"].startswith("环境自检") and real["checks"], real
    assert real["ok"] == (real["counts"]["MISS"] == 0), real
    fake = {"version": "0.1", "base": "/tmp", "checks": [
        {"level": "MISS", "name": "期望表", "detail": "基线过期", "hint": "重跑 firmware"},
    ], "counts": {"OK": 0, "WARN": 0, "MISS": 1}, "ok": False}
    with patch.object(srv, "run_doctor", return_value=fake) as m:
        got = srv.doctor_status(want_jenkins=True)
    assert m.call_args.kwargs["jenkins_url"], m.call_args
    assert "结论" in got["rendered"] and "基线过期" in got["rendered"], got
    with patch.object(srv, "run_doctor", return_value=fake) as m:
        srv.doctor_status(want_jenkins=False)
    assert m.call_args.kwargs["jenkins_url"] is None, m.call_args
    print("  T33 通过：网页环境自检只读、可跳过 Jenkins，输出分级与结论")


def test_webgui_capture_returns_full_log_and_ux_hooks() -> None:
    """T34：网页采集回填完整日志（有上限），页面具备导航/串口说明/筛选/复制入口。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("pca_webgui_server3", ROOT / "webgui" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        (base / "esp8266_fixed" / "firmware").mkdir(parents=True)
        (base / "esp8266_fixed" / "firmware" / "expected.json").write_text("{}", encoding="utf-8")
        (base / "reports").mkdir()
        many = [f"line-{i}" for i in range(1, 26)]
        cap = {"raw_lines": many, "json_lines": [], "log_text": "\n".join(many) + "\n",
               "observations": 0, "stopped_early": False}
        cmp_res = {"rc": 0, "stdout": "", "stderr": "", "rows": [], "total": 0, "bad": 0, "report": ""}
        with patch.object(srv, "BUILD_ROOT", base), patch.object(srv, "REPORTS_ROOT", base / "reports"), \
             patch.object(srv, "capture_serial", return_value=cap), \
             patch.object(srv, "run_compare", return_value=cmp_res):
            res = srv.capture_and_compare("esp8266_fixed", "COM3", 115200, 5, "ESP8266_NODEMCU")
        assert res["log_full"].splitlines() == many, res["log_full"]
        assert len(res["log_tail"].splitlines()) == 12, res["log_tail"]
        assert res["log_full"] != res["log_tail"]

    html = (ROOT / "webgui" / "index.html").read_text(encoding="utf-8")
    for hook in ('class="quicknav"', 'id="portMeta"', 'id="onlyBad"',
                 'id="copyCmpBtn"', 'id="aiCopyBtn"', 'd.log_full'):
        assert hook in html, f"页面缺少交互入口：{hook}"
    print("  T34 通过：网页采集回填完整日志，导航/串口说明/异常筛选/复制入口齐备")


# ---------------------------------------------------------------- runner

def main() -> int:
    tests = [
        test_defective_board_is_caught,
        test_fixed_board_has_no_false_alarm,
        test_selfcheck_catches_missing_pin,
        test_compare_detects_mismatch,
        test_parse_serial_log_tolerates_noise,
        test_end_to_end_with_generated_firmware,
        test_eprj3_folder_with_official_enet,
        test_eprj3_zip_with_enet,
        test_eprj3_without_netlist_fails_loudly,
        test_coverage_gate_blocks_false_green,
        test_esp8266_fixed_board_has_no_false_alarm,
        test_esp8266_defect_board_is_caught,
        test_apihub_auto_fallback_and_single,
        test_advice_never_touches_truth,
        test_real_eda_project_has_no_false_alarm,
        test_real_eda_project_adc_overvoltage_is_caught,
        test_wiki_generator_scans_source_tree,
        test_ai_review_reads_eprj3_without_touching_truth,
        test_ai_generated_tests_are_guarded_and_draft_only,
        test_ai_jenkinsfile_draft_preserves_gates,
        test_provider_probe_distinguishes_rate_limit,
        test_duplicate_launch_is_not_an_error,
        test_serial_capture_extracts_json_lines,
        test_autopilot_gate_retry_and_promote,
        test_autopilot_never_promotes_when_gate_fails,
        test_doctor_is_read_only_and_flags_stale_baseline,
        test_capture_stops_early_only_when_all_expected_seen,
        test_serial_errors_distinguish_vanished_from_busy,
        test_serial_port_ranking_prefers_bridges_and_never_guesses,
        test_sketch_command_assembles_without_overwrite,
        test_mock_fault_injection_fails_any_board,
        test_webgui_status_exposes_sample_readiness_and_reset,
        test_doctor_finds_project_base_and_prefers_bridge,
        test_capture_progress_and_webgui_doctor,
        test_webgui_capture_returns_full_log_and_ux_hooks,
    ]
    failed = 0
    print(f"运行 {len(tests)} 个测试案例\n")
    for t in tests:
        name = t.__name__
        try:
            t()
        except AssertionError as e:
            failed += 1
            print(f"  ✗ {name}\n      {e}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {name} 异常: {type(e).__name__}: {e}")
    print()
    print(f"结果：{len(tests) - failed} / {len(tests)} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())