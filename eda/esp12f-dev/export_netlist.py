#!/usr/bin/env python3
"""把嘉立创 EDA 官方网表导出成 pin-contract-agent 的中间格式。

来源：easyeda-eprj3-skill 的 netlist.js 读取真实 .eprj3 得到，
不是手写的假网表。同时生成一份缺陷版用于验证规则确实能抓错。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent.parent / "tools" / "easyeda-eprj3-skill"
PROJECT = HERE / "PCA-ESP12F-DEV.eprj3"

# 位号前缀 -> (知识库型号, 封装名)
PART_MAP = {
    "U": ("ESP-12F", "ESP12F_22P"),
    "R": ("RES_0603", "R0603"),
    "C": ("CAP_0402", "C0603"),
    "D": ("LED_0603", "LED0603"),
    "SW": ("SW_PUSH", "SW_PUSH"),
    "J": ("HDR4", "HDR4"),
}


def part_of(ref: str) -> tuple[str, str]:
    if ref.startswith("SW"):
        return PART_MAP["SW"]
    if ref.startswith("J"):
        if ref == "J2":
            return "HDR7", "HDR7"
        return PART_MAP["J"]
    return PART_MAP[ref[0]]


def main() -> int:
    out = subprocess.run(
        ["node", str(SKILL / "scripts" / "netlist.js"), "--dir", str(PROJECT), "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if out.returncode != 0:
        raise RuntimeError(f"netlist.js failed:\n{out.stdout}\n{out.stderr}")
    sheets = json.loads(out.stdout)
    net_of: dict[tuple[str, str], str] = {}
    name_of: dict[tuple[str, str], str] = {}
    for sheet in sheets:
        for net in sheet["nets"]:
            for p in net["pins"]:
                net_of[(p["ref"], p["num"])] = net["name"]
                name_of[(p["ref"], p["num"])] = p["name"]

    design = json.loads((HERE / "design.json").read_text(encoding="utf-8"))
    devices, pins = [], []
    for part in design["parts"]:
        ref = part["id"]
        model, package = part_of(ref)
        devices.append({"ref": ref, "part": model, "package": package})
        for num in part["pins"]:
            pins.append({
                "ref": ref,
                "package": package,
                "number": int(num),
                "name": name_of.get((ref, str(num)), str(num)),
                "net": net_of.get((ref, str(num))),
            })

    good = {
        "schema": "pincontract.netlist/1",
        "_source": "PCA-ESP12F-DEV.eprj3 / Schematic1 官方 netlist.js 导出",
        "devices": devices,
        "pins": pins,
    }
    (HERE / "netlist.json").write_text(
        json.dumps(good, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # 缺陷版：只改一处 —— 官方手册写明 ADC 满量程 1V，这里误接 3.3V。
    defect = json.loads(json.dumps(good))
    defect["_note"] = "缺陷版：相对修复版只改 U1.2，ADC(0~1V) 误接 VDD_3V3；DRC 不会报，规则应命中 R1.abs_max"
    for p in defect["pins"]:
        if p["ref"] == "U1" and p["number"] == 2:
            p["net"] = "VDD_3V3"
    (HERE / "netlist_defect.json").write_text(
        json.dumps(defect, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"exported {len(devices)} devices / {len(pins)} pins")
    return 0


if __name__ == "__main__":
    sys.exit(main())
