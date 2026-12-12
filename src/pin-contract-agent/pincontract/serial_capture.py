"""串口自动采集：从板子读取固件打印的 JSON 行，直接送进契约比对。

手动粘贴日志只是输入方式之一，不是链路的必需环节。本模块把
「打开串口 → 读 N 秒 → 提取 JSON 行」做成可复用的函数，并把串口
读写抽象成 reader_factory，便于在没有板子的机器上用假串口测试。

真值边界不变：这里只负责「观测值」的采集，期望值仍来自冻结契约。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable


def _default_reader(port: str, baud: int):
    """默认用 pyserial 打开串口；返回一个上下文管理器。"""
    import serial  # type: ignore

    return serial.Serial(port, baud, timeout=0.3)


def _try_reset(ser: Any) -> None:
    """尝试用 DTR/RTS 复位 ESP8266（NodeMCU 自动复位电路）。

    不保证所有板子都吃这一套，失败也无所谓——采集循环仍会读。
    复位后清掉缓冲区里上电前的乱码。
    """
    try:
        # NodeMCU/CH340 自动复位真值表（pyserial 布尔值）：
        #   DTR=1,RTS=1 正常运行 / DTR=0,RTS=1 拉低 EN 复位 /
        #   DTR=1,RTS=0 拉低 GPIO0 进下载模式 ← 千万别停在这里
        # 所以复位后必须回到 DTR=0,RTS=0（正常启动），否则采不到固件输出。
        ser.dtr = False
        ser.rts = True
        time.sleep(0.15)
        ser.rts = False
        ser.dtr = False
        time.sleep(0.05)
    except Exception:  # noqa: BLE001 - 复位是尽力而为
        pass
    try:
        ser.reset_input_buffer()
    except Exception:  # noqa: BLE001
        pass


def _is_observation(obj: Any) -> bool:
    return isinstance(obj, dict) and "id" in obj and "verdict" in obj


def capture_serial(
    port: str,
    baud: int = 115200,
    seconds: float = 12.0,
    *,
    reader_factory: Callable[[str, int], Any] | None = None,
    reset: bool = True,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """采集串口，返回原始行、有效 JSON 行与合并后的日志文本。

    返回字段：
      raw_lines   - 所有非空文本行（含 boot/done 等事件行）
      json_lines  - 含 id/verdict 的 JSON 行（观测值）
      log_text    - 可直接喂给 compare 的日志（事件行 + JSON 行）
      observations- 提取到的观测条数
      truncated   - 是否因超时提前结束（正常采集完为 False）
    """
    factory = reader_factory or _default_reader
    raw_lines: list[str] = []
    deadline = now_fn() + seconds
    truncated = False
    try:
        ser = factory(port, baud)
        # 支持上下文管理器（pyserial）与普通对象（测试假串口）
        cm = ser if hasattr(ser, "__enter__") else None
        opened = cm.__enter__() if cm is not None else ser
        try:
            if reset:
                _try_reset(opened)
            while now_fn() < deadline:
                chunk = opened.readline()
                if not chunk:
                    sleep_fn(0.02)
                    continue
                line = chunk.decode("utf-8", "replace").strip() if isinstance(chunk, bytes) else str(chunk).strip()
                if line:
                    raw_lines.append(line)
        finally:
            if cm is not None:
                cm.__exit__(None, None, None)
    except Exception as exc:  # noqa: BLE001 - 串口错误转成结构化结果
        # 把 pyserial 的英文异常翻成能照着做的中文提示，原始错误保留在末尾便于排查
        hint = ""
        detail = f"{type(exc).__name__}: {exc}"
        if type(exc).__name__ == "SerialException":
            if "PermissionError" in detail or "拒绝访问" in detail or "Access is denied" in detail:
                hint = ("端口打不开：可能被别的程序占用（串口助手 / Arduino IDE）、端口号已变，"
                        "或缺少 CH340 / CP210x 驱动")
            elif "could not open port" in detail:
                hint = "端口打不开：端口名不对，或板子没插上"
        msg = f"串口采集失败（{port}）：{hint}；原始错误 {detail}" if hint else f"串口采集失败（{port}）：{detail}"
        return {
            "error": msg,
            "raw_lines": raw_lines,
            "json_lines": [],
            "log_text": "",
            "observations": 0,
            "truncated": truncated,
        }

    json_lines: list[str] = []
    for line in raw_lines:
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if _is_observation(obj):
            json_lines.append(line)

    # 保留事件行 + JSON 行，compare 只认含 id/verdict 的行，事件行会被忽略
    log_text = "\n".join(raw_lines) + "\n" if raw_lines else ""
    return {
        "raw_lines": raw_lines,
        "json_lines": json_lines,
        "log_text": log_text,
        "observations": len(json_lines),
        "truncated": truncated,
    }


def save_log(log_text: str, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(log_text, encoding="utf-8")
    return path
