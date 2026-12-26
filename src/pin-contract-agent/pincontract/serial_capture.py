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


# 常见 USB 转串口桥接芯片（VID, PID）→ 名称。
# 只用于把更像开发板的口排在前面，多口时仍然让用户自己选，不替用户猜。
KNOWN_BRIDGES: dict[tuple[int, int], str] = {
    (0x1A86, 0x7523): "CH340",
    (0x1A86, 0x55D4): "CH9102",
    (0x10C4, 0xEA60): "CP210x",
    (0x0403, 0x6001): "FT232",
    (0x067B, 0x2303): "PL2303",
}


def _port_info(p: Any) -> dict[str, Any]:
    """把 pyserial 的端口对象（或同字段的假对象）归一成可排序的字典。"""
    vid = getattr(p, "vid", None)
    pid = getattr(p, "pid", None)
    bridge = KNOWN_BRIDGES.get((vid, pid), "") if vid is not None else ""
    return {
        "device": str(getattr(p, "device", "")),
        "description": str(getattr(p, "description", "") or ""),
        "vid": vid,
        "pid": pid,
        "usb": vid is not None,
        "bridge": bridge,
    }


def rank_serial_ports(ports: Any) -> list[dict[str, Any]]:
    """把串口按「可能是目标板」排序：已知桥接芯片 > 其他 USB 串口 > 主板/虚拟串口。

    只排序不删减，同级保持枚举原顺序（sorted 稳定）。CLI 提示与网页下拉共用。
    """
    infos = [_port_info(p) for p in ports]

    def rank(i: dict[str, Any]) -> int:
        if i["bridge"]:
            return 0
        return 1 if i["usb"] else 2

    return sorted(infos, key=rank)


def list_serial_ports() -> list[dict[str, Any]]:
    """枚举本机串口并按 rank_serial_ports 排序；pyserial 不可用/枚举失败时返回空列表。"""
    try:
        from serial.tools import list_ports

        return rank_serial_ports(list(list_ports.comports()))
    except Exception:  # noqa: BLE001 - 枚举失败按「没有可用串口」处理
        return []


def pick_serial_port(ports: Any = None, prefer_bridge: str | None = None) -> tuple[str | None, str]:
    """自动挑出唯一的 USB 串口。返回 (端口, 说明)；无法确定时端口为 None。

    主板自带的 COM1 等（vid 为空）不参与自动选择；多个 USB 串口时按
    rank_serial_ports 排序列出候选（已知桥接芯片在前并标「优先」），
    但不替用户猜——桌面上同时插着调试器和板子时选错口的代价更大。
    给定 prefer_bridge（如 CH340）时，只在该桥接芯片恰好对应一个 USB 口时
    自动选中；0 个或多个仍返回可操作提示，不会猜。
    ports 参数仅供测试注入假串口列表。
    """
    if ports is None:
        try:
            from serial.tools import list_ports
        except ImportError:
            return None, "未安装 pyserial。安装：python -m pip install pyserial"
        try:
            ports = list(list_ports.comports())
        except Exception as exc:  # noqa: BLE001 - 枚举失败按可操作提示返回
            return None, f"枚举串口失败：{type(exc).__name__}: {exc}"
    ranked = rank_serial_ports(ports)
    usb = [i for i in ranked if i["usb"]]
    listing = "、".join(f"{i['device']}（{i['description']}）" for i in ranked) or "无"
    want = (prefer_bridge or "").strip().lower()
    if want:
        matched = [i for i in usb if want in (i["bridge"] or "").lower()]
        if len(matched) == 1:
            p = matched[0]
            return p["device"], f"{p['device']}（{p['description']}，按 {p['bridge']} 筛选）"
        cand = "、".join(f"{i['device']}（{i['description']}）" for i in usb) or "无"
        if not matched:
            return None, f"未发现 {prefer_bridge} 串口；当前 USB 串口：{cand}，请用 --port 指定"
        return None, f"发现 {len(matched)} 个 {prefer_bridge} 串口：{cand}，请用 --port 指定其中一个"
    if len(usb) == 1:
        p = usb[0]
        tag = f"，{p['bridge']}" if p["bridge"] else ""
        return p["device"], f"{p['device']}（{p['description']}{tag}）"
    if not usb:
        return None, f"未发现 USB 串口；当前系统串口：{listing}。请插好板子后用 --port 指定"
    cand = "、".join(
        f"{i['device']}（{i['description']}{'·优先' if i['bridge'] else ''}）" for i in usb
    )
    return None, (
        f"发现 {len(usb)} 个 USB 串口：{cand}，请用 --port 指定其中一个"
        "（知道桥接芯片也可加 --prefer CH340 之类自动消歧）"
    )


def _default_reader(port: str, baud: int):
    """默认用 pyserial 打开串口；返回一个上下文管理器。"""
    import serial  # type: ignore

    return serial.Serial(port, baud, timeout=0.3)


def _port_present(port: str) -> bool | None:
    """端口是否仍在系统枚举里；None 表示无法判断（pyserial 不可用/枚举失败）。"""
    try:
        from serial.tools import list_ports

        want = str(port).lower()
        return any(str(p.device).lower() == want for p in list_ports.comports())
    except Exception:  # noqa: BLE001 - 仅用于把报错说得更准，失败不升级
        return None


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
    stop_ids: set[str] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], float] = time.monotonic,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """采集串口，返回原始行、有效 JSON 行与合并后的日志文本。

    stop_ids: 期望表里的用例 id 集合。给了就边读边对：全部采到即提前结束，
    不用干等满 --seconds（缺项时仍会读满时长，MISSING 不会被悄悄漏掉）。

    progress: 可选进度回调，约每秒一次并在采齐结束时再报一次，字段为
      elapsed / lines / observations / seen / wanted。回调异常不影响采集。

    返回字段：
      raw_lines   - 所有非空文本行（含 boot/done 等事件行）
      json_lines  - 含 id/verdict 的 JSON 行（观测值）
      log_text    - 可直接喂给 compare 的日志（事件行 + JSON 行）
      observations- 提取到的观测条数
      truncated   - 是否因超时提前结束（正常采集完为 False）
      stopped_early - 是否因 stop_ids 全部采齐而提前结束
    """
    factory = reader_factory or _default_reader
    wanted = {str(x) for x in stop_ids} if stop_ids else set()
    seen: set[str] = set()
    raw_lines: list[str] = []
    started = now_fn()
    deadline = started + seconds
    truncated = False
    stopped_early = False
    opened_ok = False
    json_count = 0
    parse_json = bool(wanted) or (progress is not None)
    last_progress = started

    def report(at: float | None = None) -> None:
        if progress is None:
            return
        try:
            progress({
                "elapsed": round((at if at is not None else now_fn()) - started, 2),
                "lines": len(raw_lines),
                "observations": json_count,
                "seen": len(seen),
                "wanted": len(wanted),
            })
        except Exception:  # noqa: BLE001 - 进度显示不该中断采集
            pass

    try:
        ser = factory(port, baud)
        # 支持上下文管理器（pyserial）与普通对象（测试假串口）
        cm = ser if hasattr(ser, "__enter__") else None
        opened = cm.__enter__() if cm is not None else ser
        opened_ok = True
        try:
            if reset:
                _try_reset(opened)
            while now_fn() < deadline:
                chunk = opened.readline()
                if not chunk:
                    sleep_fn(0.02)
                else:
                    line = chunk.decode("utf-8", "replace").strip() if isinstance(chunk, bytes) else str(chunk).strip()
                    if line:
                        raw_lines.append(line)
                        if line.startswith("{") and parse_json:
                            try:
                                obj = json.loads(line)
                            except json.JSONDecodeError:
                                obj = None
                            if _is_observation(obj):
                                json_count += 1
                                if wanted and str(obj.get("id")) in wanted:
                                    seen.add(str(obj["id"]))
                                    if seen >= wanted:
                                        stopped_early = True
                                        report()
                                        break
                if progress is not None:
                    now = now_fn()
                    if now - last_progress >= 1.0:
                        report(now)
                        last_progress = now
        finally:
            if cm is not None:
                cm.__exit__(None, None, None)
    except Exception as exc:  # noqa: BLE001 - 串口错误转成结构化结果
        # 把 pyserial 的英文异常翻成能照着做的中文提示，原始错误保留在末尾便于排查
        hint = ""
        detail = f"{type(exc).__name__}: {exc}"
        if type(exc).__name__ == "SerialException":
            present = _port_present(port)
            if opened_ok and present is False:
                # 采集中途设备掉线（USB 松动/驱动重置）：此时再猜「被占用」会误导
                hint = "串口在采集过程中从系统消失：USB 线松动、板子掉电或驱动重置，重新插拔 USB 后重试"
            elif not opened_ok and present is False:
                hint = f"没有这个端口：{port} 未在系统中枚举到（端口号变了，或板子没插上）"
            elif "PermissionError" in detail or "拒绝访问" in detail or "Access is denied" in detail:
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
            "observations": json_count,
            "truncated": truncated,
            "stopped_early": stopped_early,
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
        "stopped_early": stopped_early,
    }


def save_log(log_text: str, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(log_text, encoding="utf-8")
    return path
