"""生成示例板网表：一块「故意埋了 4 个典型缺陷」的 STM32 板。

设计目的：证明这个 Agent 能抓住错，而不是只会生成绿灯。
4 个缺陷都是真实现场高频错误，且 PCB DRC 全部看不见：

  D1  5V 差分驱动 AM26C31 的输出 (5V 电平) 接到 3.3V MCU 的 PA1
      → 电平域冲突，ESD 二极管灌流抬高 3.3V 轨（烧板级）
  D2  PA13 / PA14 (SWDIO / SWCLK) 被接成普通 GPIO
      → 板子焊完烧不进去、调不了
  D3  I2C1 总线 (PB6/PB7 ↔ AT24C02) 上没有上拉电阻
      → 通信必失败或偶发失败
  D4  PB14 被当成 I2C1_SCL 用，但 PB14 根本没有 I2C 功能
      → 复用功能不支持（这是 AI 画板最容易犯的错）

另有一处「正确设计」作为对照：SPI2 的 CS 上有上拉，不会被误报。
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "data" / "samples"
HERE.mkdir(parents=True, exist_ok=True)

DEVICES = [
    {"ref": "U1", "part": "STM32F103C8T6", "package": "LQFP48"},
    {"ref": "U2", "part": "AT24C02", "package": "SOP8"},
    {"ref": "U3", "part": "AM26C31", "package": "SOP16"},
    {"ref": "U4", "part": "AMS1117_3V3", "package": "SOT223"},
    {"ref": "D1", "part": "LED_0402", "package": "0402"},
    {"ref": "R1", "part": "RES_0603", "package": "0603"},
    {"ref": "R2", "part": "RES_0603", "package": "0603"},
    {"ref": "R3", "part": "RES_0603", "package": "0603"},
    {"ref": "C1", "part": "CAP_0402", "package": "0402"},
    {"ref": "Y1", "part": "XTAL_8M", "package": "0402"},
]

PINS: list[tuple[str, int, str, str | None]] = []


def add(ref: str, num: int, name: str, net: str | None) -> None:
    PINS.append((ref, num, name, net))


# ---- U1 STM32F103C8T6 (LQFP48) ----
add("U1", 1, "VBAT", "VDD_3V3")
add("U1", 2, "PC13", "LED_STAT")
add("U1", 3, "PC14", "OSC32_IN")
add("U1", 4, "PC15", "OSC32_OUT")
add("U1", 5, "PD0", "OSC_IN")
add("U1", 6, "PD1", "OSC_OUT")
add("U1", 7, "NRST", "NRST")
add("U1", 8, "VSSA", "GND")
add("U1", 9, "VDDA", "VDD_3V3")
add("U1", 10, "PA0", None)
add("U1", 11, "PA1", "LINE_RX")            # D1: 5V 驱动输出灌进 3.3V 脚
add("U1", 12, "PA2", "USART2_TX")
add("U1", 13, "PA3", "USART2_RX")
add("U1", 14, "PA4", None)
add("U1", 15, "PA5", None)
add("U1", 16, "PA6", None)
add("U1", 17, "PA7", None)
add("U1", 18, "PB0", None)
add("U1", 19, "PB1", None)
add("U1", 20, "PB2", "BOOT1")
add("U1", 21, "PB10", None)
add("U1", 22, "PB11", None)
add("U1", 23, "VSS_1", "GND")
add("U1", 24, "VDD_1", "VDD_3V3")
add("U1", 25, "PB12", "SPI2_CS")
add("U1", 26, "PB13", "SPI2_SCK")
add("U1", 27, "PB14", "I2C1_SCL")          # D4: PB14 无 I2C 功能
add("U1", 28, "PB15", "I2C1_SDA")
add("U1", 29, "PA8", None)
add("U1", 30, "PA9", "UART1_TX")
add("U1", 31, "PA10", "UART1_RX")
add("U1", 32, "PA11", None)
add("U1", 33, "PA12", None)
add("U1", 34, "PA13", "SPARE_IO1")         # D2: SWDIO 被当普通 IO
add("U1", 35, "VSS_2", "GND")
add("U1", 36, "VDD_2", "VDD_3V3")
add("U1", 37, "PA14", "SPARE_IO2")         # D2: SWCLK 被当普通 IO
add("U1", 38, "PA15", None)
add("U1", 39, "PB3", None)
add("U1", 40, "PB4", None)
add("U1", 41, "PB5", None)
add("U1", 42, "PB6", "I2C1_SCL")           # 正确的 I2C1 引脚（但缺上拉 → D3）
add("U1", 43, "PB7", "I2C1_SDA")
add("U1", 44, "BOOT0", "BOOT0")
add("U1", 45, "PB8", None)
add("U1", 46, "PB9", None)
add("U1", 47, "VSS_3", "GND")
add("U1", 48, "VDD_3", "VDD_3V3")

# ---- U2 AT24C02 (SOP8) ----
add("U2", 1, "A0", "GND")
add("U2", 2, "A1", "GND")
add("U2", 3, "A2", "GND")
add("U2", 4, "GND", "GND")
add("U2", 5, "SDA", "I2C1_SDA")
add("U2", 6, "SCL", "I2C1_SCL")
add("U2", 7, "WP", "GND")
add("U2", 8, "VCC", "VDD_3V3")

# ---- U3 AM26C31 (SOP16) 5V 差分驱动 ----
add("U3", 1, "1A", "LINE_TX")
add("U3", 2, "1B", "LINE_TX_N")
add("U3", 3, "1Y", "RS485_A")
add("U3", 4, "G", "GND")
add("U3", 5, "2Y", "RS485_B")
add("U3", 6, "2B", "LINE_RX_N")
add("U3", 7, "2A", "LINE_RX")              # 5V 输出 → 接到 MCU PA1 (D1)
add("U3", 8, "GND", "GND")
add("U3", 9, "3A", "PWM_IN1")
add("U3", 10, "3B", "PWM_IN2")
add("U3", 11, "3Y", "ENC_A")
add("U3", 12, "VCC_1", "VCC_5V")
add("U3", 13, "4Y", "ENC_B")
add("U3", 14, "4B", "ENC_B_N")
add("U3", 15, "4A", "ENC_B_IN")
add("U3", 16, "VCC_2", "VCC_5V")

# ---- U4 AMS1117-3.3 (SOT223) ----
add("U4", 1, "GND", "GND")
add("U4", 2, "VOUT", "VDD_3V3")
add("U4", 3, "VIN", "VCC_5V")
add("U4", 4, "TAB", "VDD_3V3")

# ---- LED ----
add("D1", 1, "A", "LED_STAT")
add("D1", 2, "K", "GND")

# ---- 电阻 ----
# R1: SPI2_CS 上拉到 3.3V —— 这是「正确设计」，不应被误报缺上拉
add("R1", 1, "1", "SPI2_CS")
add("R1", 2, "2", "VDD_3V3")
# R2: UART TX 串阻，不接电源，不构成上拉
add("R2", 1, "1", "UART1_TX")
add("R2", 2, "2", "U3_3A_IN")
# R3: LED 限流
add("R3", 1, "1", "LED_STAT")
add("R3", 2, "2", "GND")

# ---- 去耦电容 ----
add("C1", 1, "1", "VDD_3V3")
add("C1", 2, "2", "GND")

# ---- 晶振 ----
add("Y1", 1, "1", "OSC_IN")
add("Y1", 2, "2", "OSC_OUT")


EXPECTED_DEFECTS = [
    ("R1.vdd_domain", "U1.11", "PA1 被 5V 器件驱动，电平域冲突"),
    ("R2.debug_pin", "U1.34", "PA13 (SWDIO) 被当普通 IO"),
    ("R2.debug_pin", "U1.37", "PA14 (SWCLK) 被当普通 IO"),
    ("R3.missing_pullup", "U1.42", "I2C1_SCL 无上拉"),
    ("R3.missing_pullup", "U1.43", "I2C1_SDA 无上拉"),
    ("R2.af_unsupported", "U1.27", "PB14 无 I2C 功能"),
]


def main() -> None:
    raw = {
        "schema": "pincontract.netlist/1",
        "_note": "示例板 —— 故意埋入 4 类缺陷（D1 电平域 / D2 调试口占用 / "
        "D3 缺上拉 / D4 复用不支持），用于验证校验器的有效性",
        "devices": DEVICES,
        "pins": [
            {
                "ref": r,
                "package": next(d["package"] for d in DEVICES if d["ref"] == r),
                "number": n,
                "name": nm,
                "net": nt,
            }
            for r, n, nm, nt in PINS
        ],
    }
    out = HERE / "sample_board_netlist.json"
    out.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成: {out}  ({len(raw['pins'])} pins / {len(DEVICES)} devices)")
    print(f"埋入缺陷 {len(EXPECTED_DEFECTS)} 条，见 EXPECTED_DEFECTS")


if __name__ == "__main__":
    main()