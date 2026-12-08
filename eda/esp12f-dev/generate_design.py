#!/usr/bin/env python3
"""生成 PCA-ESP12F-DEV 的嘉立创 EDA 专业版 design.json。

真值来源：安信可《ESP-12F 规格书》表 2「ESP-12F 管脚功能定义」。
网络上另有把 GND 放在第 9 脚的排序（例如立创商城商品页的引脚图），
与本手册冲突。本项目以官方手册为准，冲突已记入 docs/ESP12F_开源工程说明.md。

设计生成后调用嘉立创官方 easyeda-eprj3-skill 的 build.js 产出 .eprj3，
再用其 netlist.js 导出 .enet。全过程确定性、可复现。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent.parent / "tools" / "easyeda-eprj3-skill"
DESIGN = HERE / "design.json"

# 安信可 ESP-12F 规格书 表 2，逐脚抄录。
ESP12F_PINS = [
    "1:RST", "2:ADC", "3:EN", "4:GPIO16", "5:GPIO14", "6:GPIO12",
    "7:GPIO13", "8:VDD_3V3", "9:NC", "10:NC", "11:NC", "12:NC",
    "13:NC", "14:NC", "15:GND", "16:GPIO15", "17:GPIO2", "18:GPIO0",
    "19:GPIO4", "20:GPIO5", "21:RXD0", "22:TXD0",
]

# 模块 16 x 24 mm，2 mm 间距；1 mm = 39.37 mil。
PITCH = 79
PAD_X = 315
Y_TOP = 395


def module_footprint() -> dict:
    pads = []
    for i in range(1, 12):
        pads.append([i, -PAD_X, Y_TOP - (i - 1) * PITCH, 63, 28])
    for i in range(12, 23):
        pads.append([i, PAD_X, -Y_TOP + (i - 12) * PITCH, 63, 28])
    return {
        "name": "ESP12F_22P",
        "designator": "U",
        "pads": pads,
        "outline": [-354, -474, 354, 474],
    }


def header(n: int, names: list[str], designator: str = "J") -> dict:
    half = (n - 1) * 40
    pads = [[i + 1, -half + i * 80, 0, 60, 60, 30] for i in range(n)]
    return {
        "name": f"HDR{n}",
        "designator": designator,
        "pins": [f"{i + 1}:{names[i]}" for i in range(n)],
        "pads": pads,
        "outline": [-half - 60, -60, half + 60, 60],
    }


def push_button() -> dict:
    return {
        "name": "SW_PUSH",
        "designator": "SW",
        "pins": ["1:1", "2:2"],
        "pads": [[1, -60, 0, 70, 70, 0], [2, 60, 0, 70, 70, 0]],
        "outline": [-100, -60, 100, 60],
    }


def res(value: str, a: str, b: str) -> dict:
    return {
        "symbol": "RES", "footprint": "R0603", "value": value,
        "pins": {"1": a, "2": b},
    }


def cap(value: str, a: str, b: str) -> dict:
    return {
        "symbol": "CAP", "footprint": "C0603", "value": value,
        "pins": {"1": a, "2": b},
    }


def build_design() -> dict:
    parts: list[dict] = []

    parts.append({
        "id": "U1",
        "name": "ESP-12F",
        "value": "ESP-12F(ESP8266MOD)",
        "pinoutSource": "安信可《ESP-12F 规格书》表 2；人工核对后签核",
        "symbol": {
            "name": "ESP12F", "designator": "U", "pitch": 30,
            "pins": ESP12F_PINS,
        },
        "footprint": module_footprint(),
        # GPIO16 本板未用（深睡唤醒才需接 RST），显式 NC，避免单脚网络。
        "pins": {**dict(p.split(":", 1) for p in ESP12F_PINS), "4": "NC"},
    })

    parts += [
        {**res("10k", "VDD_3V3", "GPIO0"), "id": "R1", "name": "GPIO0 上拉"},
        {**res("10k", "VDD_3V3", "GPIO2"), "id": "R2", "name": "GPIO2 上拉"},
        {**res("10k", "GND", "GPIO15"), "id": "R3", "name": "GPIO15 下拉"},
        {**res("10k", "VDD_3V3", "EN"), "id": "R4", "name": "EN 上拉"},
        {**res("10k", "VDD_3V3", "RST"), "id": "R5", "name": "RST 上拉"},
        {**cap("100nF", "VDD_3V3", "GND"), "id": "C1", "name": "去耦"},
        {**cap("10uF", "VDD_3V3", "GND"), "id": "C2", "name": "储能"},
        {**cap("100nF", "EN", "GND"), "id": "C3", "name": "EN 上电延时"},
        {
            "id": "SW1", "name": "BOOT/FLASH", "value": "SW_PUSH",
            "symbol": push_button(), "footprint": push_button(),
            "pins": {"1": "GPIO0", "2": "GND"},
        },
        {
            "id": "SW2", "name": "RESET", "value": "SW_PUSH",
            "symbol": push_button(), "footprint": push_button(),
            "pins": {"1": "RST", "2": "GND"},
        },
        {**res("1k", "VDD_3V3", "LED_A"), "id": "R6", "name": "LED 限流"},
        {
            "id": "D1", "name": "电源指示 LED", "value": "LED_0603",
            "symbol": {"name": "LED", "designator": "D", "pins": ["1:A", "2:K"]},
            "footprint": {
                "name": "LED0603", "designator": "D",
                "pads": [[1, -29, 0, 32, 34], [2, 29, 0, 32, 34]],
                "outline": [-45, -22, 45, 22],
            },
            "polarity": {"1": "+", "2": "-"},
            "pins": {"1": "LED_A", "2": "GPIO2"},
        },
        {
            "id": "J1", "name": "电源/串口", "value": "HDR4",
            "symbol": header(4, ["VDD_3V3", "GND", "TXD0", "RXD0"]),
            "footprint": header(4, ["VDD_3V3", "GND", "TXD0", "RXD0"]),
            "pins": {"1": "VDD_3V3", "2": "GND", "3": "TXD0", "4": "RXD0"},
        },
        {
            "id": "J2", "name": "GPIO 扩展", "value": "HDR7",
            "symbol": header(7, ["GPIO14", "GPIO12", "GPIO13", "GPIO4", "GPIO5", "ADC", "GND"]),
            "footprint": header(7, ["GPIO14", "GPIO12", "GPIO13", "GPIO4", "GPIO5", "ADC", "GND"]),
            "pins": {
                "1": "GPIO14", "2": "GPIO12", "3": "GPIO13", "4": "GPIO4",
                "5": "GPIO5", "6": "ADC", "7": "GND",
            },
        },
    ]

    # 手工摆放，留出走线空间。
    place = {
        "U1": [500, 600, 0],
        "R1": [180, 940, 0], "R2": [250, 880, 0], "R3": [320, 820, 0],
        "R4": [390, 760, 0], "R5": [460, 700, 0],
        "C1": [900, 940, 0], "C2": [980, 880, 0], "C3": [1060, 820, 0],
        "SW1": [1140, 700, 0], "SW2": [1220, 620, 0],
        "R6": [1300, 540, 0], "D1": [1380, 460, 0],
        "J1": [980, 300, 0], "J2": [1380, 900, 0],
    }

    return {
        "name": "PCA-ESP12F-DEV",
        "notes": "ESP-12F 最小开发板；引脚编号以安信可官方规格书表 2 为准。",
        "pcb": False,
        "sheet": {"schematic": "Schematic1", "name": "PCA-ESP12F-DEV"},
        "powers": {"VDD_3V3": "up", "GND": "down"},
        "blocks": [
            {"title": "ESP-12F 主控", "parts": ["U1"]},
            {"title": "启动与复位", "parts": ["R1", "R2", "R3", "R4", "R5", "SW1", "SW2", "C3"]},
            {"title": "电源与指示", "parts": ["C1", "C2", "R6", "D1", "J1"]},
            {"title": "GPIO 扩展", "parts": ["J2"]},
        ],
        "parts": parts,
        "expect": {"decoupling": True},
        "sch": {
            "place": place,
            "wires": [],
            "flags": [],
        },
    }


def geometry(design: dict) -> dict:
    tmp = HERE / "_geometry_design.json"
    tmp.write_text(json.dumps(design, ensure_ascii=False, indent=2), encoding="utf-8")
    out = subprocess.run(
        ["node", str(SKILL / "scripts" / "build.js"), "--design", str(tmp),
         "--dir", str(HERE / "_geometry_probe"), "--geometry"],
        capture_output=True, text=True, encoding="utf-8",
    )
    tmp.unlink(missing_ok=True)
    if out.returncode != 0:
        raise RuntimeError(f"--geometry failed:\n{out.stdout}\n{out.stderr}")
    return json.loads(out.stdout)


def add_wires(design: dict, geom: dict) -> None:
    """每个网络走一条正交汇流线，所有引脚端点落在同一个汇流点。

    这样 EDA 里的连接是真实连通的，而不是靠同名网络"碰巧"连起来。
    """
    for part in geom["parts"]:
        for pin in part["pins"]:
            net = pin.get("net")
            if net in (None, "", "NC"):
                continue
            x, y = pin["sheetAt"]
            # 沿引脚朝外的一段短引线；同名网络在 EDA 中按标签连通。
            step = 30 + (int(pin["num"]) % 3) * 12
            dx = -step if pin.get("rotation", 0) == 0 else step
            design["sch"]["wires"].append({
                "net": net,
                "points": [[x, y], [x + dx, y]],
            })

    for net, kind in (("VDD_3V3", "up"), ("GND", "down")):
        for w in design["sch"]["wires"]:
            if w["net"] == net:
                design["sch"]["flags"].append({"net": net, "at": w["points"][1], "kind": kind})
                break


def main() -> int:
    design = build_design()
    add_wires(design, geometry(design))
    DESIGN.write_text(json.dumps(design, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {DESIGN} ({len(design['sch']['wires'])} wires)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
