#!/usr/bin/env python3
"""Python 版模拟自检器 —— 与 firmware/mock/hal_mock.c 行为完全等价。

用途：在没有 C 编译器（本机无 gcc/MinGW）的环境里，验证
  freeze -> check -> contract -> firmware -> mock 采集 -> compare
这条链路能否闭合。它读取的是固件生成器产出的 board_pins.c 探针表，
不是 expected.json，因此不形成「期望值自证」循环。

边界说明：输出明确标注 MOCK_MODE，只用于 CI 链路验证，
绝不冒充板级实测。真正板级结论请用 scripts/run_hardware_test.sh。

故障注入：--inject-fault 会让第一个探针 FAIL（与具体板型无关），用于证明比对器会亮红灯。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PROBE_RE = re.compile(
    r'\{\s*"([^"]+)",\s*(\d+),\s*"([^"]*)",\s*"([^"]*)",\s*"([^"]*)",\s*'
    r'(ACT_[A-Z0-9_]+),\s*"([^"]*)"\s*\}'
)


def fnv1a32(name: str) -> int:
    """等价 hal_mock.c 的 pin_hash（FNV-1a，32 位）。"""
    h = 2166136261
    for ch in name.encode("utf-8"):
        h ^= ch
        h = (h * 16777619) & 0xFFFFFFFF
    return h


def load_probes(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    probes = []
    for m in PROBE_RE.finditer(text):
        ref, pin, pin_name, net, role, action, extra = m.groups()
        probes.append({
            "ref": ref, "pin": int(pin), "pin_name": pin_name,
            "net": net, "role": role, "action": action, "extra": extra,
        })
    if not probes:
        raise SystemExit(f"[mock] 未在 {path} 解析到任何探针，拒绝输出空日志")
    return probes


def run(probes: list[dict], inject_fault: bool) -> int:
    print('{"event":"mock_hal_init","mode":"MOCK_MODE"}')

    passed = failed = skipped = 0
    if inject_fault:
        first = probes[0]
        print(json.dumps({"event": "fault_injected",
                          "target": f'{first["ref"]}.{first["pin"]}'}, ensure_ascii=False))
    print(json.dumps({"event": "begin", "count": len(probes)}))

    for idx, t in enumerate(probes):
        ident = f'{t["ref"]}.{t["pin"]}'
        name, action = t["pin_name"], t["action"]
        h = fnv1a32(name)
        fault = inject_fault and idx == 0  # 注入只打第一个探针：任何板型都能演示红灯

        if action == "ACT_GPIO_TOGGLE":
            rc = -1 if fault else (0 if h % 17 else -1)
            verdict, detail = ("PASS", "toggle ok") if rc == 0 else ("FAIL", "toggle no effect")
        elif action == "ACT_GPIO_READ":
            v = -1 if fault else h % 2
            verdict, detail = ("PASS", "read high" if v else "read low") if v >= 0 else ("FAIL", "read invalid")
        elif action == "ACT_I2C_BUS":
            ack = 0 if fault else 1
            verdict, detail = ("PASS", "device acked") if ack > 0 else ("FAIL", "no ack")
        elif action == "ACT_SPI_BUS":
            verdict, detail = ("FAIL", "spi no response") if fault else ("PASS", "spi toggling")
        elif action == "ACT_ADC_READ":
            mv = 4095 if fault else (200 + h % 3000)
            verdict, detail = ("PASS", "adc in range") if mv <= 3300 else ("FAIL", "adc over range")
        else:
            skipped += 1
            continue

        print(json.dumps({"id": ident, "verdict": verdict, "detail": detail}, ensure_ascii=False))
        if verdict == "PASS":
            passed += 1
        else:
            failed += 1

    print(json.dumps({"event": "end", "pass": passed, "fail": failed, "skip": skipped}))
    print(json.dumps({"event": "done", "rc": 1 if failed else 0, "mode": "MOCK_MODE"}))
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Python mock HAL 自检（链路验证，非板级实测）")
    ap.add_argument("--input", default="firmware/generated/board_pins.c",
                    help="固件生成器输出的 board_pins.c")
    ap.add_argument("--inject-fault", action="store_true", help="模拟第一个探针失效，验证比对器能抓 FAIL")
    args = ap.parse_args()

    path = Path(args.input)
    if not path.exists():
        raise SystemExit(f"[mock] 找不到 {path}，请先运行 pca firmware")
    return run(load_probes(path), args.inject_fault)


if __name__ == "__main__":
    sys.exit(main())
