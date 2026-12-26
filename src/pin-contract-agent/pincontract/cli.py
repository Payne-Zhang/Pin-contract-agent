"""命令行入口。

完整链路（对应赛题要的「需求→执行→校验→反馈」闭环）：

  pca freeze    冻结网表（人签核）      -> frozen_netlist.json
  pca check     静态校验                -> issues.json / issues.md
  pca contract  生成引脚契约            -> pin_contract.{json,md,csv}
  pca firmware  生成自检固件 + 期望表   -> pin_tests.h / expected.json
  pca capture   采集串口实测（自动选端口，可 --compare 直接比对）
  pca sketch    把固件产物拼成 Arduino sketch 目录（IDE 可直接打开上传）
  pca compare   比对实测 vs 期望        -> report.md / junit.xml
  pca all       一把跑完前四步
  pca doctor    环境与基线自检（只读：缺什么、怎么补，一条一行）

AI 扩展（全部产出草稿，不碰真值）：
  pca wiki        扫描源码树生成 AI 上下文 wiki
  pca review      AI 根据 .eprj3 检查引脚表      -> reports/ai_review/pin_review.draft.md
  pca gentest     AI 生成测试代码草稿            -> reports/ai_tests/test_generated_draft.py
  pca jenkins-gen AI 生成 Jenkinsfile 草稿       -> reports/ai_jenkins/Jenkinsfile.draft
  pca advice      LLM 给下一步建议               -> reports/agent_advice.md

退出码约定（Jenkins 直接可用）：
  0 = 通过    1 = 有 ERROR 级问题 / 实测不一致    2 = 使用错误
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .advice import generate_advice
from .aiwork import generate_jenkins, generate_tests, review_pins
from .apihub import AllProvidersFailed
from .compare import (
    compare,
    load_expected,
    parse_serial_log,
    render_report_md,
    summarize,
    write_junit,
)
from .contract import build_contract, save_contract
from .extract import (
    ExtractError,
    build_frozen,
    load_eprj3,
    load_intermediate,
    selfcheck,
)
from .firmware import save_firmware
from .knowledge import KnowledgeBase
from .model import ERROR, INFO, FrozenNetlist, Issue, count_by_severity, sort_issues
from .rules import coverage, run_all
from .serial_capture import capture_serial, pick_serial_port, save_log
from .sketch import SketchError, build_sketch

DEFAULT_LIB = "data/device_library.json"
DEFAULT_AF = "data/mcu_af_table.json"
DEFAULT_FROZEN = "build/frozen_netlist.json"
DEFAULT_BUILD = "build"
DEFAULT_FIRMWARE_OUT = "firmware/generated"


# ---------------------------------------------------------------- 辅助


def _kb(args) -> KnowledgeBase:
    lib, af = Path(args.lib), Path(args.af)
    if not lib.is_file():
        raise SystemExit(f"[错误] 器件知识库不存在: {lib}")
    if not af.is_file():
        raise SystemExit(f"[错误] 复用功能表不存在: {af}")
    return KnowledgeBase.load(lib, af)


def _load_frozen(args) -> FrozenNetlist:
    p = Path(args.frozen)
    if not p.is_file():
        raise SystemExit(f"[错误] 冻结网表不存在: {p}\n请先运行: pca freeze ...")
    return FrozenNetlist.load(p)


def _print_issues(issues) -> None:
    if not issues:
        print("  未发现问题。")
        return
    for i in issues:
        print(f"  [{i.severity}] {i.rule}  {i.location}")
        print(f"      {i.message}")
        if i.suggestion:
            print(f"      → {i.suggestion}")


# ---------------------------------------------------------------- freeze


def cmd_freeze(args) -> int:
    src = Path(args.input)
    try:
        if src.suffix.lower() in (".eprj3", ".zip") or src.is_dir():
            raw = load_eprj3(src, Path(args.af))
        else:
            raw = load_intermediate(src)
    except ExtractError as e:
        print(f"[错误] 抽取失败：\n{e}", file=sys.stderr)
        return 2

    parts = {}
    if args.parts:
        parts = json.loads(Path(args.parts).read_text(encoding="utf-8"))

    nl = build_frozen(raw, source=src.name, device_parts=parts)
    nl.sha256 = _hash_of(src)

    kb = _kb(args)
    problems = selfcheck(nl, kb.packages)

    print(f"网表抽取完成：{len(nl.devices)} 个器件，{len(nl.pins)} 个引脚")
    print(f"来源：{src.name}")
    print(f"哈希：{nl.sha256[:16]}…")
    print()

    if problems:
        print("完整性自检未通过（这就是人签核要看的证据）：")
        for p in problems:
            print(f"  ✗ {p}")
        print()
        if not args.force:
            print("拒绝冻结。修好上述问题，或加 --force 强制冻结（不推荐）。")
            return 1
        print("--force 已指定，继续冻结。")

    if args.sign:
        nl.signed_by = args.sign
        print(f"已签核：{args.sign}")
    else:
        # 覆盖保护：已签核的真值不能被静默抹掉签核，否则「人签核」这道关形同虚设
        out_path = Path(args.out)
        if out_path.is_file() and not args.force:
            try:
                prev = json.loads(out_path.read_text(encoding="utf-8"))
                prev_sign = str((prev or {}).get("signed_by") or "")
            except Exception:  # noqa: BLE001
                prev_sign = ""
            if prev_sign:
                sys.stdout.flush()
                print()
                print(f"[拒绝] {out_path} 已是一份人工签核过的冻结网表（签核人：{prev_sign}）。", file=sys.stderr)
                print("  本次未给 --sign，继续会把它覆盖成「未签核」，真值随即失去效力。", file=sys.stderr)
                print("  改版请显式 --sign 你本人重新签核；确要覆盖可加 --force。", file=sys.stderr)
                return 2
        print("⚠ 未指定 --sign，签核人为空。未签核的网表不具备真值效力。")

    out = nl.save(Path(args.out))
    print(f"已写入：{out}")
    return 0 if (not problems or args.force) else 1


def _hash_of(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- check


def cmd_check(args) -> int:
    nl = _load_frozen(args)
    kb = _kb(args)

    issues = sort_issues(run_all(nl, kb))

    # 知识库覆盖率闸门：没数据不能伪装成没告警。
    cov = coverage(nl, kb)
    ratio = (cov["known"] / cov["total"]) if cov["total"] else 0.0
    min_cov = float(getattr(args, "min_coverage", 0.0) or 0.0)
    if min_cov > 0.0 and ratio + 1e-9 < min_cov:
        issues.append(
            Issue(
                rule="R0.knowledge_coverage",
                severity=ERROR,
                message=(
                    f"知识库覆盖率 {ratio:.1%} 低于闸门 {min_cov:.1%} "
                    f"({cov['known']}/{cov['total']} 脚)"
                ),
                evidence=[
                    "未登记的引脚会被静默跳过检查，低覆盖率下的 PASS 没有意义",
                    "覆盖率只统计引脚级电气属性是否登记，不代表数据一定正确",
                ],
                suggestion="在 device_library.json / mcu_af_table.json 补录缺失器件与引脚",
                table_ref="device_library.json:devices / mcu_af_table.json:mcus",
            )
        )
    elif cov["unknown"]:
        issues.append(
            Issue(
                rule="R0.knowledge_coverage",
                severity=INFO,
                message=(
                    f"知识库覆盖 {cov['known']}/{cov['total']} 脚 ({ratio:.1%})，"
                    f"{cov['unknown']} 脚未登记，相关规则未参与校验"
                ),
                evidence=["未登记引脚不产生 ERROR/WARN，避免把未知误报成错误"],
                suggestion="可用 --min-coverage 把覆盖率设为硬闸门",
                table_ref="device_library.json:devices / mcu_af_table.json:mcus",
            )
        )

    issues = sort_issues(issues)
    counts = count_by_severity(issues)

    print(f"静态校验：{nl.source}  ({len(nl.pins)} 脚)")
    print(f"签核人：{nl.signed_by or '未签核'}")
    print(f"知识库覆盖：{cov['known']}/{cov['total']} ({ratio:.1%})")
    print(
        f"结果：ERROR {counts[ERROR]} / WARN {counts['WARN']} / INFO {counts['INFO']}"
    )
    print()
    _print_issues(issues)
    print()

    out_dir = Path(args.build)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "issues.json").write_text(
        json.dumps([i.to_dict() for i in issues], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (out_dir / "issues.md").write_text(_issues_md(issues, nl), encoding="utf-8")
    (out_dir / "coverage.json").write_text(
        json.dumps({**cov, "ratio": round(ratio, 4)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"已写入：{out_dir / 'issues.json'}")
    print(f"已写入：{out_dir / 'issues.md'}")
    print(f"已写入：{out_dir / 'coverage.json'}")

    return 1 if counts[ERROR] else 0


def _issues_md(issues, nl: FrozenNetlist) -> str:
    counts = count_by_severity(issues)
    L = [
        "# 静态校验报告",
        "",
        f"- 网表：`{nl.source}`",
        f"- 哈希：`{nl.sha256[:16]}…`",
        f"- 签核人：`{nl.signed_by or '未签核'}`",
        f"- ERROR {counts[ERROR]} / WARN {counts['WARN']}",
        "",
    ]
    if not issues:
        L.append("✅ 未发现问题。")
        return "\n".join(L) + "\n"
    for i in issues:
        L.append(f"## [{i.severity}] {i.rule} — {i.location}")
        L.append("")
        L.append(i.message)
        L.append("")
        if i.evidence:
            L.append("**依据：**")
            for e in i.evidence:
                L.append(f"- {e}")
            L.append("")
        if i.suggestion:
            L.append(f"**建议：** {i.suggestion}")
            L.append("")
        if i.table_ref:
            L.append(f"**知识库出处：** `{i.table_ref}`")
            L.append("")
    return "\n".join(L)


# ---------------------------------------------------------------- contract


def cmd_contract(args) -> int:
    nl = _load_frozen(args)
    kb = _kb(args)
    issues = sort_issues(run_all(nl, kb))

    if not nl.is_signed and not args.allow_unsigned:
        print(
            "[错误] 网表未签核。契约是后续所有验证的真值来源，必须先人工签核。\n"
            "  用法: pca freeze ... --sign 你的名字\n"
            "  或显式加 --allow-unsigned（仅用于自测）",
            file=sys.stderr,
        )
        return 2

    contract = build_contract(nl, kb)
    paths = save_contract(contract, nl, issues, Path(args.build))
    print(f"引脚契约已生成：{len(contract['pins'])} 条")
    for k, p in paths.items():
        print(f"  {k:6s} -> {p}")
    return 0


# ---------------------------------------------------------------- firmware


def cmd_firmware(args) -> int:
    """生成自检固件与期望表。

    给了 --frozen 就按该冻结网表现场推导契约，不再依赖上一次 `pca contract`
    留在 build/ 里的 pin_contract.json——否则先跑缺陷版、再生成固件，会拿旧契约
    静默产出错误的期望表（比对随即出现莫名其妙的 EXTRA / MISSING）。
    """
    frozen = getattr(args, "frozen", None)
    if frozen:
        nl = _load_frozen(args)
        if not nl.is_signed:
            print(
                "[警告] 该冻结网表未签核，生成的期望表不具备真值效力（仅可用于自测）。",
                file=sys.stderr,
            )
        contract = build_contract(nl, _kb(args))
        print(f"按冻结网表生成契约：{len(contract['pins'])} 条，源哈希 {nl.sha256[:16]}…")
    else:
        cpath = Path(args.build) / "pin_contract.json"
        if not cpath.is_file():
            print(f"[错误] 契约不存在: {cpath}\n请先运行: pca contract", file=sys.stderr)
            return 2
        contract = json.loads(cpath.read_text(encoding="utf-8"))
        print(
            f"读取已有契约：{len(contract.get('pins', []))} 条，"
            f"源哈希 {str(contract.get('source_sha256', ''))[:16]}…、"
            f"签核 {contract.get('signed_by') or '未签核'}"
        )
    paths = save_firmware(contract, Path(args.out))
    print("自检固件已生成（表驱动）：")
    for k, p in paths.items():
        print(f"  {k:12s} -> {p}")
    print()
    print("注意：pin_hal.h 的平台实现需要人写，生成器不代写寄存器操作。")
    return 0


# ---------------------------------------------------------------- compare


def cmd_compare(args) -> int:
    epath = Path(args.expected)
    if not epath.is_file():
        print(f"[错误] 期望表不存在: {epath}\n请先运行: pca firmware", file=sys.stderr)
        return 2
    expected = load_expected(epath)

    # 比对基线必须能追溯来源：否则跑过缺陷版 all 之后再比对，会拿错误的期望表出 PASS/EXTRA
    src_sha = expected.get("source_sha256") or ""
    signer = expected.get("signed_by") or "未签核"
    print(
        f"期望表：{epath}（源哈希 {str(src_sha)[:16] or '未知'}…，签核 {signer}"
        f"，{len(expected.get('cases', []))} 项）"
    )
    frozen_path = Path(getattr(args, "frozen", DEFAULT_FROZEN))
    if src_sha and frozen_path.is_file():
        try:
            cur_sha = json.loads(frozen_path.read_text(encoding="utf-8")).get("sha256") or ""
        except (OSError, ValueError):
            cur_sha = ""
        if cur_sha and cur_sha != src_sha:
            print(
                f"[警告] 期望表不是由当前冻结网表生成的（当前 {cur_sha[:16]}…）。\n"
                f"  基线已过期，PASS/EXTRA 会失真；请先按当前契约重跑 pca firmware 再比对。",
                file=sys.stderr,
            )

    logp = Path(args.log)
    if not logp.is_file():
        print(f"[错误] 串口日志不存在: {logp}", file=sys.stderr)
        return 2
    obs = parse_serial_log(logp.read_text(encoding="utf-8", errors="replace"))

    rows = compare(expected, obs)
    s = summarize(rows)

    print(f"比对：期望 {len(expected.get('cases', []))} 项，板子上报 {len(obs)} 项")
    print(
        f"PASS {s['PASS']} / FAIL {s['FAIL']} / MISSING {s['MISSING']} / EXTRA {s['EXTRA']}"
    )
    print()

    for r in rows:
        if not r.ok:
            print(f"  ✗ {r.id:14s} {r.status:8s} {r.net or '—':20s} {r.observed}")

    build = {
        "build_number": args.build_number or "-",
        "git_commit": args.git_commit or "-",
        "board": args.board or "-",
    }
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "io_test_report.md").write_text(
        render_report_md(rows, expected, build), encoding="utf-8"
    )
    (out_dir / "diff.json").write_text(
        json.dumps([r.__dict__ for r in rows], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_junit(rows, out_dir / "junit.xml", suite=args.board or "pin-contract")

    print()
    print(f"报告：{out_dir / 'io_test_report.md'}")
    print(f"JUnit：{out_dir / 'junit.xml'}")
    print(f"结论：{'PASS' if s['bad'] == 0 else 'FAIL'}")
    return 0 if s["bad"] == 0 else 1


# ---------------------------------------------------------------- capture


def cmd_capture(args) -> int:
    """从串口读实测观测；可选择直接与期望表比对。"""
    port = args.port
    prefer = getattr(args, "prefer", None)
    if port:
        print(f"使用指定串口：{port}")
    else:
        port, detail = pick_serial_port(prefer_bridge=prefer)
        if not port:
            print(f"[错误] {detail}", file=sys.stderr)
            return 2
        print(f"自动选择串口：{detail}")
    secs = max(1.0, float(args.seconds))
    # 期望表可读时，采齐全部用例即提前结束；缺项仍读满 --seconds，不会漏判 MISSING
    stop_ids: set[str] | None = None
    exp_path = Path(args.expected)
    if exp_path.is_file():
        try:
            ep = json.loads(exp_path.read_text(encoding="utf-8"))
            ids = {str(c.get("id")) for c in ep.get("cases", []) if isinstance(c, dict) and c.get("id")}
            stop_ids = ids or None
        except (OSError, ValueError, AttributeError):
            stop_ids = None
    reset = not args.no_reset
    print(f"采集 {port} @ {args.baud}，上限 {secs:g} 秒"
          f"（{'板子会被自动复位；加 --no-reset 可关闭' if reset else '不自动复位板子'}）…")

    last_shown: tuple[int, int] | None = None

    def _progress(info: dict) -> None:
        nonlocal last_shown
        cur = (info["observations"], info["seen"])
        if last_shown is not None and cur == last_shown and info["elapsed"] < 3.0:
            return
        last_shown = cur
        goal = f"/{info['wanted']}" if info["wanted"] else ""
        print(f"  进度 {info['elapsed']:4.1f}s：有效观测 {info['observations']}{goal} 条，"
              f"原始 {info['lines']} 行")

    cap = capture_serial(port, int(args.baud), secs, reset=reset, stop_ids=stop_ids,
                         progress=_progress)
    if cap.get("error"):
        print(f"[错误] {cap['error']}", file=sys.stderr)
        return 1
    raw = cap.get("raw_lines", [])
    obs = cap.get("json_lines", [])
    out = Path(args.out)
    save_log(cap.get("log_text", ""), out)
    print(f"采集完成：原始 {len(raw)} 行，有效观测 {len(obs)} 条")
    if cap.get("stopped_early"):
        print(f"已集齐期望表全部 {len(stop_ids or ())} 项，提前结束（上限 {secs:g} 秒）")
    for line in obs:
        print(f"  {line}")
    if stop_ids and obs and not cap.get("stopped_early"):
        seen: set[str] = set()
        for line in obs:
            try:
                seen.add(str(json.loads(line).get("id")))
            except (ValueError, AttributeError):
                pass
        lack = sorted(str(x) for x in stop_ids - seen)
        if lack:
            shown = "、".join(lack[:6]) + ("…" if len(lack) > 6 else "")
            print(f"提示：缺 {len(lack)} 项未采到（{shown}）：固件可能不是按当前契约生成的，"
                  "或板子复位后还没跑完 / 接触不良中途断开。", file=sys.stderr)
    print(f"日志：{out}")
    if not obs:
        print(
            "提示：没有采到含 id/verdict 的 JSON 行。可能原因：板子未烧录自检固件、"
            "波特率不是 115200、或复位后未开始输出；按一下板子 RST 再试。",
            file=sys.stderr,
        )
    if args.compare:
        ns = argparse.Namespace(
            expected=args.expected,
            frozen=args.frozen,
            log=str(out),
            out=args.reports,
            board=args.board,
            build_number=args.build_number,
            git_commit=args.git_commit,
        )
        return cmd_compare(ns)
    if not obs:
        return 1
    print(f"下一步：python -m pincontract compare --expected {args.expected} --log {out}")
    return 0


def cmd_sketch(args) -> int:
    """把固件产物拼成 Arduino sketch 目录（只复制+写入一行 sketch.ino，不编译不烧录）。"""
    try:
        r = build_sketch(Path(args.firmware), Path(args.out), force=bool(args.force))
    except SketchError as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 2
    print(f"已拼装 Arduino sketch：{r['out']}")
    print(f"  文件：{'、'.join(r['files'])}")
    if r["excluded"]:
        print(f"  已排除：{'、'.join(r['excluded'])}（自带 main()，与 Arduino core 冲突）")
    port, _ = pick_serial_port()
    com = port or "COM3"
    out = r["out"]
    print("下一步：")
    print(f"  1) Arduino IDE 打开 {out}/sketch.ino，开发板选 NodeMCU 1.0 (ESP-12E Module)，选串口后点上传")
    print(f"  2) 或命令行：arduino-cli compile --fqbn esp8266:esp8266:nodemcu {out}")
    print(f"               arduino-cli upload -p {com} --fqbn esp8266:esp8266:nodemcu {out}")
    print("烧录完成后跑：python -m pincontract capture --compare --board ESP8266_NODEMCU")
    return 0


def cmd_doctor(args) -> int:
    """环境与基线自检（只读）：一条命令说清缺什么、怎么补。"""
    from .doctor import render_doctor, run_doctor

    result = run_doctor(
        Path(args.base) if getattr(args, "base", None) else None,
        jenkins_url=(args.jenkins_url or None),
    )
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render_doctor(result))
    return 0 if result.get("ok") else 1


# ---------------------------------------------------------------- all


def cmd_wiki(args) -> int:
    """扫描源码树生成 wiki，供 AI 生成测试代码使用。"""
    from .wiki import build_wiki

    roots = [Path(r) for r in args.roots] if args.roots else [Path(".")]
    out = Path(args.out) if args.out else None
    result = build_wiki(roots, out_dir=out)
    print(f"源码树 wiki 已生成：{result['module_count']} 个 Python 模块")
    print(f"  JSON -> {result['json']}")
    print(f"  MD   -> {result['md']}")
    return 0


def cmd_review(args) -> int:
    """需求1：AI 根据 .eprj3 检查引脚表，输出审查意见草稿。"""
    try:
        out = review_pins(
            Path(args.input),
            Path(args.af) if args.af else None,
            config_path=args.config,
        )
    except AllProvidersFailed as e:
        print(f"[错误] 所有模型端点均不可用：\n{e}", file=sys.stderr)
        return 1
    except ExtractError as e:
        print(f"[错误] 抽取失败：\n{e}", file=sys.stderr)
        return 2
    print(f"抽取引脚表：{out['table']['device_count']} 器件 / {out['table']['pin_count']} 脚")
    print(f"模型端点：{out['provider']} / {out['model']}")
    print(out["text"].strip())
    print()
    print(f"审查草稿：{out['report']}")
    print("边界：这是 AI 审查意见，不是真值，需人工复核。")
    return 0


def cmd_gentest(args) -> int:
    """需求2：AI 生成测试代码草稿（语法自检，不碰真值）。"""
    try:
        out = generate_tests(
            Path(args.contract) if args.contract else None,
            config_path=args.config,
        )
    except AllProvidersFailed as e:
        print(f"[错误] 所有模型端点均不可用：\n{e}", file=sys.stderr)
        return 1
    except (ValueError, ExtractError) as e:
        print(f"[错误] 测试草稿生成失败：{e}", file=sys.stderr)
        return 2
    print(f"模型端点：{out['provider']} / {out['model']}")
    print("生成的测试代码草稿：")
    print(out["code"])
    print()
    print(f"已写入：{out['report']}")
    print("边界：草稿不在默认测试套件内，需人工 review 后才可并入 tests/test_all.py。")
    return 0


def cmd_jenkinsgen(args) -> int:
    """需求4：AI 生成/更新 Jenkinsfile 草稿（不覆盖现有）。"""
    try:
        out = generate_jenkins(config_path=args.config)
    except AllProvidersFailed as e:
        print(f"[错误] 所有模型端点均不可用：\n{e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"[错误] Jenkinsfile 草稿生成失败：{e}", file=sys.stderr)
        return 2
    print(f"模型端点：{out['provider']} / {out['model']}")
    print(f"Jenkinsfile 草稿：{out['report']}")
    print("边界：草稿需人工 review 后才可替换 jenkins/Jenkinsfile。")
    return 0


def cmd_autopilot(args) -> int:
    """AI Jenkins 自愈闭环：生成→门禁→实测→失败回喂→通过后提升为常驻脚本。"""
    from pincontract import autopilot
    from webgui.server import autopilot_run

    mode = getattr(args, "mode", "local")
    if mode not in ("local", "jenkins"):
        print("[错误] --mode 只能是 local 或 jenkins", file=sys.stderr)
        return 2
    result = autopilot_run(mode=mode, max_rounds=int(getattr(args, "rounds", 3)))
    for line in result.get("log", []):
        print(line)
    if result.get("ok"):
        print(f"[完成] 第 {result.get('rounds')} 轮通过并已提升为常驻脚本：{autopilot.PROMOTE_TARGET}")
        print(f"回滚：python -m pincontract autopilot-rollback")
        return 0
    print(f"[失败] {result.get('rounds')} 轮均未通过，常驻脚本未被改动：", file=sys.stderr)
    for h in result.get("history", []):
        print(f"  第{h['round']}轮 {h['stage']}: {h.get('detail', '')[:200]}", file=sys.stderr)
    return 1


def cmd_autopilot_rollback(args) -> int:
    """回滚到最近一次提升前的 Jenkinsfile.local 备份。"""
    from pincontract import autopilot
    try:
        out = autopilot.rollback()
    except RuntimeError as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 1
    print(f"已回滚：{out['restored']} ← {out['from']}")
    return 0


def cmd_advice(args) -> int:
    """LLM 决策建议：只写 reports/agent_advice.md，不修改任何真值文件。"""
    try:
        out = generate_advice(
            Path(args.build),
            Path(args.reports) if args.reports else None,
            args.config,
        )
    except AllProvidersFailed as e:
        print(f"[错误] 所有模型端点均不可用：\n{e}", file=sys.stderr)
        print("  请检查 config/model_api.json 的 api_key / base_url / model。", file=sys.stderr)
        return 1

    print(f"模型端点：{out['provider']} / {out['model']}")
    for a in out["attempts"]:
        print(f"  已跳过 {a['provider']}: {a['reason']}")
    print()
    print(out["text"].strip())
    print()
    print(f"已写入：{out['report']}")
    print("边界提示：本建议不修改冻结网表、知识库、expected.json 或比对结论。")
    return 0


def cmd_all(args) -> int:
    """一把跑完：freeze -> check -> contract -> firmware。"""
    rc = cmd_freeze(args)
    if rc != 0 and not args.force:
        return rc
    # freeze 刚写的是 args.out；后面 check/contract/firmware 读的是 args.frozen，
    # 两者默认同值但 --out 可被改写，不指过去就会校验到上一次的旧网表。
    args.frozen = args.out
    rc = cmd_check(args)
    check_rc = rc
    cmd_contract(args)
    # freeze 的 --out 是「文件」，firmware 的 --out 是「目录」，同名不同义。
    # 不做切换就会拿 build/frozen_netlist.json 当目录去 mkdir，Windows 直接 WinError 183。
    frozen_out = args.out
    args.out = DEFAULT_FIRMWARE_OUT
    try:
        cmd_firmware(args)
    finally:
        args.out = frozen_out
    return 1 if check_rc else 0


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pca",
        description="引脚契约与固件一致性 Agent —— 网表冻结 / 静态校验 / 契约生成 / 实测比对",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--version", action="version", version=f"pca {__version__}")

    sp = p.add_subparsers(dest="cmd", required=True)

    def common(x):
        x.add_argument("--lib", default=DEFAULT_LIB, help="器件知识库 JSON")
        x.add_argument("--af", default=DEFAULT_AF, help="MCU 复用功能表 JSON")
        x.add_argument("--build", default=DEFAULT_BUILD, help="输出目录")
        x.add_argument("--frozen", default=DEFAULT_FROZEN, help="冻结网表路径")

    f = sp.add_parser("freeze", help="冻结网表（人签核）")
    common(f)
    f.add_argument("--input", required=True, help="netlist.json 或 .eprj3")
    f.add_argument("--out", default=DEFAULT_FROZEN)
    f.add_argument("--parts", help="ref->型号 映射 JSON")
    f.add_argument("--sign", help="签核人姓名")
    f.add_argument("--force", action="store_true", help="自检不通过也冻结，或覆盖已签核的冻结网表")
    f.set_defaults(func=cmd_freeze)

    c = sp.add_parser("check", help="静态校验")
    common(c)
    c.add_argument(
        "--min-coverage", type=float, default=0.0,
        help="知识库覆盖率硬闸门，如 0.8；低于该值判 ERROR（默认 0 不启用）",
    )
    c.set_defaults(func=cmd_check)

    k = sp.add_parser("contract", help="生成引脚契约")
    common(k)
    k.add_argument("--allow-unsigned", action="store_true")
    k.set_defaults(func=cmd_contract)

    w = sp.add_parser("firmware", help="生成自检固件与期望表")
    w.add_argument("--lib", default=DEFAULT_LIB, help="器件知识库 JSON")
    w.add_argument("--af", default=DEFAULT_AF, help="MCU 复用功能表 JSON")
    w.add_argument("--build", default=DEFAULT_BUILD, help="输出目录")
    w.add_argument(
        "--frozen",
        default=None,
        help="可选：直接从该冻结网表生成（省去先跑 pca contract）；缺省则读 build/pin_contract.json",
    )
    w.add_argument("--out", default=DEFAULT_FIRMWARE_OUT)
    w.set_defaults(func=cmd_firmware)

    sk = sp.add_parser("sketch", help="把固件产物拼成 Arduino sketch 目录（IDE 可直接打开上传）")
    sk.add_argument("--firmware", default=DEFAULT_FIRMWARE_OUT,
                    help="固件产物目录（含 board_pins.h/.c、pin_hal.h；默认 firmware/generated）")
    sk.add_argument("--out", default="sketch", help="输出 sketch 目录（默认 ./sketch）")
    sk.add_argument("--force", action="store_true", help="覆盖已存在的 sketch 目录")
    sk.set_defaults(func=cmd_sketch)

    cp = sp.add_parser("capture", help="采集串口实测（自动选唯一 USB 串口，可 --compare 直接比对）")
    cp.add_argument("--port", help="串口，如 COM5；省略则自动选唯一的 USB 串口")
    cp.add_argument("--prefer", help="多 USB 串口时按桥接芯片消歧，如 CH340 / CH9102 / CP210x / FT232 / PL2303")
    cp.add_argument("--baud", type=int, default=115200, help="波特率（默认 115200）")
    cp.add_argument("--seconds", type=float, default=12.0,
                    help="采集时长上限秒数（默认 12；期望表全部用例都采到时会提前结束）")
    cp.add_argument("--out", default="reports/serial.log", help="采集日志保存路径")
    cp.add_argument("--no-reset", action="store_true", help="不自动复位板子（DTR/RTS）")
    cp.add_argument("--compare", action="store_true", help="采集完直接按期望表比对（等价于接着跑 compare）")
    cp.add_argument("--expected", default=DEFAULT_FIRMWARE_OUT + "/expected.json",
                    help="--compare 使用的期望表（默认 firmware/generated/expected.json）")
    cp.add_argument("--frozen", default=DEFAULT_FROZEN, help="--compare 用于核对期望表是否过期的冻结网表")
    cp.add_argument("--reports", default="reports", help="--compare 的报告输出目录")
    cp.add_argument("--board", help="板子标识（写入报告）")
    cp.add_argument("--build-number", help="Jenkins BUILD_NUMBER")
    cp.add_argument("--git-commit", help="git commit")
    cp.set_defaults(func=cmd_capture)

    m = sp.add_parser("compare", help="比对实测与期望")
    m.add_argument("--expected", default="firmware/generated/expected.json")
    m.add_argument(
        "--frozen",
        default=DEFAULT_FROZEN,
        help="用于核对期望表是否过期的冻结网表（只做一致性提示，不参与比对）",
    )
    m.add_argument("--log", required=True, help="串口日志")
    m.add_argument("--out", default="reports")
    m.add_argument("--board", help="板子标识")
    m.add_argument("--build-number", help="Jenkins BUILD_NUMBER")
    m.add_argument("--git-commit", help="git commit")
    m.set_defaults(func=cmd_compare)

    d = sp.add_parser("doctor", help="环境与基线自检（只读：Python/知识库/串口/真值基线/模型配置/Jenkins）")
    d.add_argument("--base", help="项目根目录；省略则从当前目录向上自动定位")
    d.add_argument("--json", action="store_true", help="以 JSON 输出，便于 CI / 脚本读取")
    d.add_argument("--jenkins-url", default="http://127.0.0.1:8080",
                   help="Jenkins 地址；传空串跳过该项检查")
    d.set_defaults(func=cmd_doctor)

    v = sp.add_parser("advice", help="LLM 给下一步建议（不碰真值）")
    v.add_argument("--build", default=DEFAULT_BUILD)
    v.add_argument("--reports", help="报告目录，用于读取 diff.json")
    v.add_argument("--config", help="模型 API 配置路径")
    v.set_defaults(func=cmd_advice)

    # ---- AI 扩展工作流（全部产出草稿，不碰真值） ----
    w = sp.add_parser("wiki", help="扫描源码树生成 AI 上下文 wiki")
    w.add_argument("--roots", nargs="*", help="要扫描的源码目录，默认当前目录")
    w.add_argument("--out", help="wiki 输出目录，默认 wiki/")
    w.set_defaults(func=cmd_wiki)

    rv = sp.add_parser("review", help="AI 根据 .eprj3 检查引脚表（草稿）")
    rv.add_argument("--input", required=True, help=".eprj3 / .enet / netlist.json")
    rv.add_argument("--af", default=DEFAULT_AF)
    rv.add_argument("--config", help="模型 API 配置路径")
    rv.set_defaults(func=cmd_review)

    gt = sp.add_parser("gentest", help="AI 生成测试代码草稿（不碰真值）")
    gt.add_argument("--contract", help="pin_contract.json 路径（可选）")
    gt.add_argument("--config", help="模型 API 配置路径")
    gt.set_defaults(func=cmd_gentest)

    jg = sp.add_parser("jenkins-gen", help="AI 生成 Jenkinsfile 草稿（不覆盖现有）")
    jg.add_argument("--config", help="模型 API 配置路径")
    jg.set_defaults(func=cmd_jenkinsgen)

    ap = sp.add_parser("autopilot", help="AI Jenkins 自愈闭环（生成→实测→失败回喂→通过后提升）")
    ap.add_argument("--mode", default="local", choices=["local", "jenkins"],
                    help="local=本地实测链路；jenkins=触发真实 Jenkins 构建")
    ap.add_argument("--rounds", type=int, default=3, help="最多回喂重生成轮数")
    ap.set_defaults(func=cmd_autopilot)

    arb = sp.add_parser("autopilot-rollback", help="回滚最近一次 autopilot 提升的 Jenkinsfile.local")
    arb.set_defaults(func=cmd_autopilot_rollback)

    a = sp.add_parser("all", help="freeze+check+contract+firmware 一把跑")
    common(a)
    a.add_argument("--input", required=True)
    a.add_argument("--out", default=DEFAULT_FROZEN)
    a.add_argument("--parts")
    a.add_argument("--sign")
    a.add_argument("--force", action="store_true")
    a.add_argument("--min-coverage", type=float, default=0.0)
    a.set_defaults(func=cmd_all)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ExtractError as e:
        print(f"[错误] {e}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as e:
        # 输入文件内容不是合法 JSON（如 --parts / 配置 / 日志）：按使用错误退出，避免裸 traceback
        print(f"[错误] JSON 解析失败：{e}", file=sys.stderr)
        return 2
    except OSError as e:
        # 文件读写失败（不存在 / 无权限 / 把目录当文件）：同样按使用错误处理
        print(f"[错误] 读写失败：{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())