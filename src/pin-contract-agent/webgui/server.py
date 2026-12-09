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
import urllib.error
import urllib.request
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
INDEX = Path(__file__).resolve().parent / "index.html"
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


def _rel(p: Any) -> str:
    """把绝对路径转成相对项目根的路径，便于在网页上直接显示。"""
    try:
        return str(Path(str(p)).resolve().relative_to(ROOT))
    except (ValueError, OSError):
        return str(p)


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
    out = generate_tests(contract_path=contract, out_dir=AI_REPORTS / "tests")
    return {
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


def test_all_providers(timeout: float = 12.0) -> dict[str, Any]:
    """逐个端点单独测试，返回每个的实际结果。

    与 /api/llm-test 的区别：那个走 auto 路由（成功一个就停），
    这个不 fallback，用来确认「我填的这两个到底哪一个能用」。
    """
    cfg = load_config()
    req = {**(cfg.get("request") or {}), "timeout": timeout, "max_tokens": 24}
    rows: list[dict[str, Any]] = []
    for p in cfg.get("providers", []):
        name = str(p.get("name", "?"))
        row: dict[str, Any] = {"provider": name, "model": str(p.get("model", "")),
                               "has_key": bool(resolve_key(p)), "enabled": bool(p.get("enabled", True))}
        if not row["enabled"]:
            row.update(status="skip", detail="未启用")
        elif not row["has_key"]:
            row.update(status="no_key", detail="未填密钥")
        else:
            try:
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
        rows.append(row)
    ok = sum(1 for r in rows if r["status"] == "ok")
    return {"rows": rows, "ok": ok, "total": len(rows)}


class Handler(BaseHTTPRequestHandler):
    server_version = "PinContractWeb/0.4"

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
            elif path == "/api/status":
                self._json({
                    "version": __version__,
                    "samples": [{"key": k, "label": v["label"]} for k, v in SAMPLES.items()],
                    "review_targets": [{"key": k, "label": v["label"]} for k, v in REVIEW_TARGETS.items()],
                    "config": public_config(load_config()),
                })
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
                out = generate_advice(
                    Path(str(body.get("build_dir") or "")),
                    REPORTS_ROOT,
                )
                self._json(out)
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
