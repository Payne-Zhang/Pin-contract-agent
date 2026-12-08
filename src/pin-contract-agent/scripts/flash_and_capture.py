#!/usr/bin/env python3
"""真机环节：烧录固件 + 采集串口日志。

刻意把「烧录」和「采集」分开，因为这两步的失败语义不同：
  · 烧录失败 → 板子可能连不上，或调试口被占（静态校验本该先拦住）
  · 采集失败 → 固件没起来，或串口配置错

本脚本只做流程编排，具体工具通过参数指定，避免绑死某一家 probe。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path


def run(cmd: list[str], timeout: int = 120) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, f"命令不存在: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"命令超时: {' '.join(cmd)}"


def main() -> int:
    ap = argparse.ArgumentParser(description="烧录 + 采集串口日志")
    ap.add_argument("--port", required=True, help="串口，如 COM3 或 /dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--out", default="reports/serial.log")
    ap.add_argument("--firmware", help="固件文件")
    ap.add_argument("--flash-cmd", help="烧录命令模板，用 {firmware} 占位")
    ap.add_argument("--collect-secs", type=int, default=15, help="采集时长")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    if args.dry_run:
        print("[dry-run] 跳过烧录与串口采集，写入占位日志")
        out.write_text(
            '{"event":"dry_run","note":"未连接真实板子"}\n', encoding="utf-8"
        )
        return 0

    # 1) 烧录
    if args.firmware and args.flash_cmd:
        cmd = args.flash_cmd.format(firmware=args.firmware).split()
        print(f"[烧录] {' '.join(cmd)}")
        rc, log = run(cmd)
        print(log[-2000:])
        if rc != 0:
            print(f"[错误] 烧录失败 rc={rc}", file=sys.stderr)
            print(
                "  提示：若板子完全连不上，先用静态校验确认 SWD 引脚没被占用。",
                file=sys.stderr,
            )
            return 1
    else:
        print("[烧录] 未提供 --firmware/--flash-cmd，假定固件已在板内")

    # 2) 采集
    try:
        import serial  # type: ignore
    except ImportError:
        print(
            "[错误] 缺少 pyserial。安装：pip install pyserial",
            file=sys.stderr,
        )
        return 2

    print(f"[采集] {args.port} @ {args.baud}，持续 {args.collect_secs}s")
    deadline = time.time() + args.collect_secs
    lines: list[str] = []
    try:
        with serial.Serial(args.port, args.baud, timeout=1) as ser:
            ser.reset_input_buffer()
            while time.time() < deadline:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    lines.append(line)
                    print(line)
    except Exception as e:  # noqa: BLE001
        print(f"[错误] 串口读取失败: {e}", file=sys.stderr)
        return 1

    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[完成] 采集 {len(lines)} 行 -> {out}")
    return 0 if lines else 1


if __name__ == "__main__":
    raise SystemExit(main())