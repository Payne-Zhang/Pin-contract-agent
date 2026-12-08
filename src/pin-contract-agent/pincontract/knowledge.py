"""器件知识库 —— 这是整套系统的真值来源，必须人工填写，AI 不得代笔。

包含三张表（可合并进 device_library.json）：
  1. 电源网络电压表 power_nets
  2. 封装脚数表     packages
  3. 器件电气属性 + 接口角色表 devices（每颗料：vdd、绝对最大额定、5V容忍、引脚角色）
另加一张 MCU 复用功能表 mcu_af_table.json。

角色（role）到「所需功能族」的映射也在这里定义，改映射只改这一处。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# 角色 -> (功能族, 信号)。None 表示不限定（GPIO/ADC 之类的宽泛角色）。
ROLE_TO_FAMILY: dict[str, tuple[str | None, str | None]] = {
    "i2c_scl": ("I2C", "SCL"),
    "i2c_sda": ("I2C", "SDA"),
    "uart_tx": ("UART", "TX"),
    "uart_rx": ("UART", "RX"),
    "spi_sck": ("SPI", "SCK"),
    "spi_mosi": ("SPI", "MOSI"),
    "spi_miso": ("SPI", "MISO"),
    "spi_cs": (None, None),
    "pwm_in": ("TIM", "PWM"),
    "gpio_in": (None, None),
    "gpio_out": (None, None),
    "analog_in": (None, None),
    "analog_out": (None, None),
    "indicator": (None, None),
    "resistor": (None, None),
    "capacitor": (None, None),
    "crystal": (None, None),
    "power": (None, None),
    "ground": (None, None),
    "nc": (None, None),
    # 两线制电流环 / SENT 等专用角色，本版不强制校验功能族
    "sent": (None, None),
    "bus_a": (None, None),
    "bus_b": (None, None),
}

# 开漏/双向角色：这些网络必须有上拉
OPEN_DRAIN_ROLES = {"i2c_scl", "i2c_sda", "onewire", "analog_out"}

# 需要确定默认电平、不允许悬空的角色
NEEDS_DEFAULT_LEVEL_ROLES = {"i2c_scl", "i2c_sda", "spi_cs", "pwm_in"}


def family_of_function(func: str) -> tuple[str | None, str | None]:
    """把 'USART1_TX' / 'I2C2_SCL' / 'TIM1_CH1' 这类 AF 名拆成 (族, 信号)。"""
    u = func.upper()
    if u.startswith("I2C"):
        return ("I2C", u.rsplit("_", 1)[-1])
    if u.startswith(("USART", "UART", "LPUART")):
        return ("UART", u.rsplit("_", 1)[-1])
    if u.startswith("SPI"):
        return ("SPI", u.rsplit("_", 1)[-1])
    if u.startswith("TIM"):
        # TIM1_CH1 / TIM1_CH1N / TIM1_ETR 都归入 PWM 族
        return ("TIM", "PWM")
    if u.startswith("ADC"):
        return ("ADC", "IN")
    if u.startswith(("SWD", "JTAG")):
        return ("DEBUG", u)
    if u == "GPIO":
        return ("GPIO", None)
    return (u.split("_")[0] or None, None)


@dataclass
class DeviceInfo:
    part: str
    vdd: float
    vdd_nets: list[str]
    abs_max: float
    power_pins: list[int]
    pin_roles: dict[int, str]
    pin_5v_tolerant: list[int]
    # 单个引脚的绝对最大额定（如 ESP-12F 的 ADC 只有 1V）。
    # 缺省回落到器件级 abs_max。
    pin_abs_max: dict[int, float] | None = None
    is_mcu: bool = False
    kind: str = ""
    notes: str = ""

    def role_of(self, pin: int) -> str | None:
        """未知返回 None —— 「未知」和「明确标为 NC」必须区分开。

        把未登记当成 NC，会让校验器对整块板子喷出几十条假告警，
        真问题就被淹没了。
        """
        return self.pin_roles.get(pin) or self.pin_roles.get(str(pin))

    def tolerant(self, pin: int) -> bool:
        return pin in self.pin_5v_tolerant or str(pin) in [str(x) for x in self.pin_5v_tolerant]

    def is_power_pin(self, pin: int) -> bool:
        return pin in self.power_pins or self.role_of(pin) in ("power", "ground")


class KnowledgeBase:
    """device_library.json + mcu_af_table.json 的组合视图。"""

    def __init__(self, lib: dict[str, Any], af: dict[str, Any]):
        self._lib = lib
        self._af = af
        self.power_nets: dict[str, float] = lib.get("power_nets", {})
        self.packages: dict[str, int] = lib.get("packages", {})
        self._devices: dict[str, DeviceInfo] = {}
        for part, d in (lib.get("devices") or {}).items():
            self._devices[part] = DeviceInfo(
                part=part,
                vdd=float(d.get("vdd", 3.3)),
                vdd_nets=list(d.get("vdd_nets", [])),
                abs_max=float(d.get("abs_max", 3.6)),
                power_pins=list(d.get("power_pins", [])),
                pin_roles={int(k): str(v) for k, v in (d.get("pin_roles") or {}).items()},
                pin_5v_tolerant=list(d.get("pin_5v_tolerant", [])),
                pin_abs_max={
                    int(k): float(v) for k, v in (d.get("pin_abs_max") or {}).items()
                },
                is_mcu=bool(d.get("is_mcu", False)),
                kind=str(d.get("kind", "")),
                notes=str(d.get("notes", "")),
            )

    # ---- 加载 ----
    @classmethod
    def load(cls, lib_path: Path, af_path: Path) -> "KnowledgeBase":
        lib = json.loads(Path(lib_path).read_text(encoding="utf-8"))
        af = json.loads(Path(af_path).read_text(encoding="utf-8"))
        return cls(lib, af)

    # ---- 查询 ----
    def device(self, part: str) -> DeviceInfo | None:
        return self._devices.get(part)

    def require_device(self, part: str) -> DeviceInfo:
        d = self._devices.get(part)
        if d is None:
            raise KeyError(f"器件知识库缺少 '{part}'，请先人工补录电气属性与引脚角色")
        return d

    def net_voltage(self, net: str) -> float | None:
        return self.power_nets.get(net)

    def is_power_net(self, net: str) -> bool:
        return net in self.power_nets

    def package_pin_count(self, package: str) -> int | None:
        return self.packages.get(package)

    def mcu_table(self, part: str) -> dict[str, Any] | None:
        return (self._af.get("mcus") or {}).get(part)

    def mcu_pin_functions(self, part: str, pin_name: str) -> list[str]:
        t = self.mcu_table(part) or {}
        p = (t.get("pins") or {}).get(pin_name) or {}
        return list(p.get("functions") or [])

    def mcu_pin_special(self, part: str, pin_name: str) -> str | None:
        t = self.mcu_table(part) or {}
        p = (t.get("pins") or {}).get(pin_name) or {}
        return p.get("special")