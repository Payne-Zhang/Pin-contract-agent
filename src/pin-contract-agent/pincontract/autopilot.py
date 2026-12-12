"""AI Jenkins 自愈闭环：生成草稿 → 门禁 → 实测一次 → 失败回喂重生成 → 通过后提升为常驻流水线。

这个模块把「AI 只写草稿」的边界向前推进一步，但推得很克制：
  · AI 生成的脚本先落到 reports/ 草稿区，绝不直接进 jenkins/；
  · 只有同时通过静态门禁、Groovy 语法检查和一次实测探针，才允许提升；
  · 提升采用「备份旧文件 + 写新文件」两步，任何时刻都能一键回滚；
  · 回喂的是失败原因（门禁问题 / 实测详情），不是让模型自说自话地打分。

依赖注入：generate_fn / probe_fn 由调用方提供，测试时可用假函数，
不需要真的调模型或启动 Jenkins。
"""
from __future__ import annotations

import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
JENKINS_DIR = ROOT / "jenkins"
PROMOTE_TARGET = JENKINS_DIR / "Jenkinsfile.local"  # Jenkins job 实际读取的脚本
BACKUP_DIR = ROOT / "reports" / "jenkins_backups"
AUTOROOT = ROOT / "reports" / "autopilot"


# ---------------------------------------------------------------- 静态门禁
def validate_draft(code: str) -> list[str]:
    """返回问题列表；空列表表示通过。检查与 aiwork 的生成守门一致且更严。"""
    problems: list[str] = []
    low = code.lower()
    if "pipeline" not in low or "stages" not in low:
        problems.append("缺少 pipeline{} / stages{} 结构")
    if "freeze" not in low:
        problems.append("缺少 freeze（人工签核）阶段")
    if "check" not in low:
        problems.append("缺少 check（静态校验）阶段")
    if "pollscm" not in low:
        problems.append("缺少 pollSCM 自动触发")
    # 不能弱化校验：check 后面挂 || true 会吞掉失败
    for line in code.splitlines():
        if "check" in line.lower() and "|| true" in line.lower():
            problems.append("check 阶段带 || true，会吞掉校验失败")
            break
    # 不能让 AI 写回真值文件
    if "jenkins/jenkinsfile" in low and any(
        w in low for w in ("write ", "writefile", " overwrite", "覆盖")
    ):
        problems.append("草稿试图写回 jenkins/Jenkinsfile")
    # 括号配平（粗粒度，能抓到多数截断）
    for op, cl in (("{", "}"), ("(", ")"), ("[", "]")):
        if code.count(op) != code.count(cl):
            problems.append(f"括号不配平：{op}{cl} = {code.count(op)}/{code.count(cl)}")
    return problems


def groovy_syntax_check(
    code: str,
    *,
    jar: Path | None = None,
    java: Path | str = "java",
) -> dict[str, Any]:
    """用 Jenkins 自带的 groovy-all 做语法解析（只 parse，不执行 pipeline）。

    找不到 java 或 jar 时返回 status=skip —— 不因为环境缺工具而误判草稿不合格。
    """
    jar = jar or Path("D:/jenkins/home/war/WEB-INF/lib/groovy-all-2.4.21.jar")
    if not jar.is_file():
        return {"status": "skip", "detail": f"未找到 {jar}，跳过语法检查"}
    AUTOROOT.mkdir(parents=True, exist_ok=True)
    tmp = AUTOROOT / "_syntax_probe.groovy"
    tmp.write_text(code, encoding="utf-8")
    script = (
        "new groovy.lang.GroovyShell().parse(new java.io.File(args[0]))"
    )
    try:
        r = subprocess.run(
            [str(java), "-cp", str(jar), "groovy.ui.GroovyMain", "-e", script, str(tmp)],
            capture_output=True, text=True, timeout=60,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return {"status": "skip", "detail": f"语法检查不可用：{exc}"}
    finally:
        tmp.unlink(missing_ok=True)
    if r.returncode == 0:
        return {"status": "ok", "detail": "Groovy 语法解析通过"}
    return {"status": "fail", "detail": (r.stderr or r.stdout)[-1200:]}


# ---------------------------------------------------------------- 提升 / 回滚
def promote(code: str, target: Path | None = None, *, header: str = "") -> dict[str, Any]:
    """备份旧脚本 → 写入新脚本。返回备份路径，失败时保持旧文件不变。"""
    target = Path(target or PROMOTE_TARGET)
    target.parent.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / f"{target.stem}.{stamp}.bak"
    if target.is_file():
        backup.write_bytes(target.read_bytes())
    tmp = target.with_suffix(target.suffix + ".new")
    tmp.write_text((header + "\n" if header else "") + code.rstrip() + "\n", encoding="utf-8")
    tmp.replace(target)  # 原子替换，避免出现半截文件
    return {"promoted": str(target), "backup": str(backup) if backup.exists() else "",
            "at": stamp}


def rollback(target: Path | None = None) -> dict[str, Any]:
    """从最近一份备份恢复；没有备份则显式报错，不猜。"""
    target = Path(target or PROMOTE_TARGET)
    baks = sorted(BACKUP_DIR.glob(f"{target.stem}.*.bak"), key=lambda p: p.stat().st_mtime)
    if not baks:
        raise RuntimeError("没有可回滚的备份")
    latest = baks[-1]
    content = latest.read_bytes()
    tmp = target.with_suffix(target.suffix + ".new")
    tmp.write_bytes(content)
    tmp.replace(target)
    # 用掉的备份改个名，避免回滚两次都回到同一份
    latest.rename(latest.with_suffix(".bak.used"))
    return {"restored": str(target), "from": str(latest)}


# ---------------------------------------------------------------- 闭环编排
def self_heal_cycle(
    generate_fn: Callable[[str], dict[str, Any]],
    probe_fn: Callable[[str, Path], dict[str, Any]],
    *,
    max_rounds: int = 3,
    draft_path: Path | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """生成 → 门禁/语法 → 实测一次 → 失败回喂 → 通过后提升。

    generate_fn(feedback) -> {"code","report","provider","model",...}
    probe_fn(code, draft_path) -> {"ok": bool, "detail": str}
    """
    say = log or (lambda s: None)
    draft_path = Path(draft_path or (AUTOROOT / "Jenkinsfile.draft"))
    draft_path.parent.mkdir(parents=True, exist_ok=True)
    history: list[dict[str, Any]] = []
    last = ""
    passed = False
    result: dict[str, Any] = {}

    for rnd in range(1, max(1, max_rounds) + 1):
        say(f"第 {rnd} 轮：AI 生成草稿" + ("（带失败反馈）" if last else ""))
        try:
            gen = generate_fn(last)
        except Exception as exc:  # noqa: BLE001
            history.append({"round": rnd, "stage": "generate", "ok": False,
                            "detail": f"{type(exc).__name__}: {exc}"})
            last = str(exc)
            continue
        code = str(gen.get("code") or "")
        draft_path.write_text(code, encoding="utf-8")

        problems = validate_draft(code)
        syn = groovy_syntax_check(code)
        if problems or syn["status"] == "fail":
            issues = problems + ([f"Groovy 语法：{syn['detail']}"] if syn["status"] == "fail" else [])
            say(f"  门禁未过：{'; '.join(issues)}")
            history.append({"round": rnd, "stage": "gate", "ok": False,
                            "detail": "; ".join(issues), "provider": gen.get("provider", "")})
            last = "；".join(issues)
            continue

        say("  门禁通过，实测一次…")
        try:
            probe = probe_fn(code, draft_path)
        except Exception as exc:  # noqa: BLE001
            probe = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        if not probe.get("ok"):
            detail = str(probe.get("detail") or "实测失败")
            say(f"  实测未过：{detail[:200]}")
            history.append({"round": rnd, "stage": "build", "ok": False,
                            "detail": detail, "provider": gen.get("provider", "")})
            last = detail
            continue

        say("  实测通过，提升为常驻流水线（先备份旧版）")
        promoted = promote(
            code, header=(
                "// AI 自愈闭环生成并实测通过的流水线\n"
                f"// 生成端点: {gen.get('provider','?')} / {gen.get('model','?')}\n"
                f"// 提升时间: {datetime.now().isoformat(timespec='seconds')}\n"
                f"// 可通过 python -m pincontract.cli autopilot-rollback 回滚\n"
            ),
        )
        passed = True
        result = {
            "ok": True, "rounds": rnd, "history": history,
            "promoted": promoted, "draft": str(draft_path),
            "provider": gen.get("provider", ""), "model": gen.get("model", ""),
            "probe": probe, "syntax": syn["status"],
        }
        break

    if not passed:
        result = {"ok": False, "rounds": len(history), "history": history,
                  "draft": str(draft_path), "promoted": None}
    say("闭环完成：" + ("通过并已提升" if passed else "未通过，常驻脚本未改动"))
    return result
