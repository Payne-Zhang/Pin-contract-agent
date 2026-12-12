"""文件变动自动触发测试：监控本地源码/真值文件，变化即跑一次校验链路。

设计要点：
  · 只监控「输入侧」真值与源码，不监控 reports/、build/、logs（否则自己写产物会自触发）；
  · mtime 快照 + 去抖：一次 commit 改多文件只触发一次；
  · 触发动作是确定性校验流水线（freeze/check/contract/firmware + mock 比对），
    不调 AI、不改真值，和 Jenkins pollSCM 走同一套语义；
  · 状态写 reports/autopilot/watch_state.json，GUI 轮询显示。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "reports" / "autopilot"
STATE = STATE_DIR / "watch_state.json"

# 监控的输入侧目录/文件（相对包根）。产物目录刻意不在其中。
WATCH_PATHS = [
    "data/device_library.json",
    "data/mcu_af_table.json",
    "data/samples",
    "pincontract",
    "sketch",
    "jenkins",
    "webgui",
    "tests",
    "firmware",
]
WATCH_ROOT = ROOT.parent.parent / "sketch"  # ESP8266 sketch 在项目上层，可能与上面重复，去重即可


def _collect() -> dict[str, float]:
    """收集被监控文件的 mtime 快照。"""
    snap: dict[str, float] = {}
    roots: list[Path] = []
    for rel in WATCH_PATHS:
        p = ROOT / rel
        if p.exists():
            roots.append(p)
    for p in roots:
        if p.is_file():
            try:
                snap[str(p)] = p.stat().st_mtime
            except OSError:
                pass
        else:
            for f in p.rglob("*"):
                if f.is_file() and "__pycache__" not in f.parts and f.suffix not in (".pyc", ".log"):
                    try:
                        snap[str(f)] = f.stat().st_mtime
                    except OSError:
                        pass
    return snap


def _write_state(state: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def read_state() -> dict[str, Any]:
    if STATE.is_file():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {"running": False, "runs": 0, "last_trigger": "", "last_result": "", "files": 0}


class Watcher:
    def __init__(self, trigger: Callable[[], dict[str, Any]], interval: float = 5.0, debounce: float = 3.0):
        self.trigger = trigger
        self.interval = interval
        self.debounce = debounce
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._baseline: dict[str, float] = {}

    def start(self) -> dict[str, Any]:
        if self._thread and self._thread.is_alive():
            return read_state()
        self._baseline = _collect()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="file-watch")
        self._thread.start()
        st = read_state()
        st.update(running=True, files=len(self._baseline))
        st["started_at"] = datetime.now().strftime("%m-%d %H:%M:%S")
        _write_state(st)
        return st

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        st = read_state()
        st.update(running=False, stopped_at=datetime.now().strftime("%m-%d %H:%M:%S"))
        _write_state(st)
        return st

    def _loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(self.interval)
            now = _collect()
            changed = set(now) ^ set(self._baseline)
            changed |= {k for k in now if k in self._baseline and now[k] != self._baseline[k]}
            if not changed:
                continue
            # 去抖：等文件写完再拍一次快照
            time.sleep(self.debounce)
            now = _collect()
            changed = set(now) ^ set(self._baseline)
            changed |= {k for k in now if k in self._baseline and now[k] != self._baseline[k]}
            if not changed:
                continue
            self._baseline = now
            st = read_state()
            st.update(last_trigger=datetime.now().strftime("%m-%d %H:%M:%S"),
                      trigger_files=[Path(f).name for f in sorted(changed)][:20],
                      runs=int(st.get("runs", 0)) + 1)
            _write_state(st)
            try:
                result = self.trigger()
                detail = f"PASS {result.get('total', 0) - result.get('bad', 0)}/{result.get('total', 0)}" \
                    if result.get("total") is not None else str(result)[:160]
            except Exception as exc:  # noqa: BLE001
                detail = f"触发失败：{type(exc).__name__}: {exc}"
            st = read_state()
            st.update(last_result=detail, files=len(now))
            _write_state(st)
