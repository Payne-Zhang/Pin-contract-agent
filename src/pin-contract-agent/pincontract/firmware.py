"""从契约生成板级自检固件 + 期望结果表。

设计决策：**表驱动，不生成一堆 #ifdef。**
  - 契约被编译成一张常量表（board_pin_probes[]）
  - 一个通用解释器遍历这张表执行
  - 改板只改表，不改代码逻辑

这样做的另一个好处：生成的 C 代码极短，评审能读完，不会觉得是黑盒。

产物：
  firmware/generated/board_pins.h    测试表（数据）
  firmware/generated/board_pins.c    解释器（逻辑，几乎不变）
  firmware/generated/pin_hal.h       平台适配层声明
  firmware/generated/main_selftest.c 入口
  firmware/generated/expected.json   期望结果表 —— 验收依据
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# 角色 -> 测试动作。决定固件要做什么。
ROLE_TO_ACTION = {
    "gpio_out": "ACT_GPIO_TOGGLE",
    "indicator": "ACT_GPIO_TOGGLE",
    "spi_cs": "ACT_GPIO_TOGGLE",
    "gpio_in": "ACT_GPIO_READ",
    "i2c_scl": "ACT_I2C_BUS",
    "i2c_sda": "ACT_I2C_BUS",
    "spi_sck": "ACT_SPI_BUS",
    "spi_mosi": "ACT_SPI_BUS",
    "spi_miso": "ACT_SPI_BUS",
    "analog_in": "ACT_ADC_READ",
}

# 电源/地网络不做信号测试
POWER_NET_PREFIX = ("VDD", "VSS", "GND", "VCC", "VBAT", "VBUS", "3V3", "5V")

# 绝不纳入自检的引脚：占用了就再也下载不进程序（自锁）
DEBUG_PIN_NAMES = ("PA13", "PA14", "SWDIO", "SWCLK", "JTMS", "JTCK", "NRST")

HEADER = """/* 自动生成，请勿手改。改契约后重跑 pca firmware。
 * 生成器: pincontract.firmware
 * 契约哈希: {sha}
 */
#ifndef BOARD_PINS_H
#define BOARD_PINS_H

#include <stdint.h>

typedef enum {{
    ACT_SKIP = 0,
    ACT_GPIO_TOGGLE,
    ACT_GPIO_READ,
    ACT_I2C_BUS,
    ACT_SPI_BUS,
    ACT_ADC_READ
}} pin_action_t;

typedef struct {{
    const char   *ref;
    uint16_t      pin;        /* 物理脚号 */
    const char   *pin_name;   /* 引脚名, 如 PA9 */
    const char   *net;
    const char   *role;
    pin_action_t  action;
    const char   *expect;     /* 期望读数, 见 expected.json */
}} pin_probe_t;

extern const pin_probe_t board_pin_probes[];
extern const uint16_t    board_pin_probe_count;

#endif /* BOARD_PINS_H */
"""


def _action_of(role: str) -> str:
    return ROLE_TO_ACTION.get(role, "ACT_SKIP")


def _is_power_net(net: str | None) -> bool:
    if not net:
        return False
    u = net.upper()
    return any(u.startswith(p) for p in POWER_NET_PREFIX)


def _must_skip(row: dict[str, Any]) -> bool:
    """这些项绝不能进自检表，否则板子会自锁或测试无意义。"""
    if row.get("special"):
        return True
    if (row.get("pin_name") or "").upper() in DEBUG_PIN_NAMES:
        return True
    if _is_power_net(row.get("net")):
        return True
    # 空网络：没有连接，测不出任何东西，只会产生噪音
    if not row.get("net"):
        return True
    if row.get("role") in ("nc", "power", "ground"):
        return True
    return False


def build_expected(contract: dict[str, Any]) -> dict[str, Any]:
    """期望结果表 —— Jenkins 比对的依据，也是「目标验收表」。

    期望值来自契约（真值），不来自 AI。板子实测值与之比对。
    """
    cases: list[dict[str, Any]] = []
    for r in contract["pins"]:
        action = _action_of(r["role"])
        if action == "ACT_SKIP":
            continue
        if _must_skip(r):
            continue
        cases.append(
            {
                "id": f"{r['ref']}.{r['number']}",
                "ref": r["ref"],
                "pin": r["number"],
                "pin_name": r["name"],
                "net": r["net"],
                "role": r["role"],
                "action": action,
                "level": r["test_level"],
                "expect": _expect_of(r, action),
                "required": True,
            }
        )

    buses = sorted({c["net"] for c in cases if c["action"] == "ACT_I2C_BUS" and c["net"]})

    return {
        "schema": "pincontract.expected/1",
        "source_sha256": contract["source_sha256"],
        "signed_by": contract["signed_by"],
        "cases": cases,
        "buses": buses,
        "levels": contract["test_levels"],
    }


def _expect_of(row: dict[str, Any], action: str) -> dict[str, Any]:
    """按动作类型给出可判定的期望。"""
    if action == "ACT_GPIO_TOGGLE":
        return {"drive_high": True, "drive_low": True}
    if action == "ACT_GPIO_READ":
        return {"readable": True}
    if action == "ACT_I2C_BUS":
        return {"ack_required": True, "probe": "scan", "net": row.get("net") or ""}
    if action == "ACT_SPI_BUS":
        return {"toggling": True}
    if action == "ACT_ADC_READ":
        return {"min_mv": 0, "max_mv": 3300}
    return {}


def gen_board_pins_h(contract: dict[str, Any]) -> str:
    """只生成声明。表数据放在 .c 里 ——
    放进 .h 会让每个 include 它的翻译单元重复定义一次，链接期直接报错。
    """
    return HEADER.format(sha=contract["source_sha256"][:16])


def gen_board_pins_c(contract: dict[str, Any], expected: dict[str, Any]) -> str:
    """生成表数据。这是唯一一份定义。"""
    exp_by_id = {c["id"]: c for c in expected["cases"]}
    rows: list[str] = []
    n = 0
    for r in contract["pins"]:
        action = _action_of(r["role"])
        if action == "ACT_SKIP" or _must_skip(r):
            continue
        e = exp_by_id.get(f"{r['ref']}.{r['number']}", {})
        expect = _expect_str(e.get("expect", {}))
        rows.append(
            '    {{"{ref}", {pin}, "{name}", "{net}", "{role}", {act}, "{exp}"}},'.format(
                ref=r["ref"],
                pin=r["number"],
                name=r["name"],
                net=r["net"] or "",
                role=r["role"] or "",
                act=action,
                exp=expect,
            )
        )
        n += 1

    body = "\n".join(rows) if rows else "    /* 无可用测试项 */"
    return (
        "/* 自动生成，请勿手改。契约哈希: "
        + contract["source_sha256"][:16]
        + " */\n"
        + '#include "board_pins.h"\n\n'
        + "const pin_probe_t board_pin_probes[] = {\n"
        + body
        + "\n};\n\nconst uint16_t board_pin_probe_count = "
        + str(n)
        + ";\n"
    )


def _expect_str(d: dict[str, Any]) -> str:
    if not d:
        return ""
    return " ".join(f"{k}={v}" for k, v in d.items() if k != "net")


INTERPRETER_C = r"""/* 自动生成，请勿手改。
 * 表驱动解释器：遍历 board_pin_probes[] 执行，输出 JSON 到串口。
 * 平台适配只需实现 pin_hal.h 里声明的 5 个函数。
 */
#include <stdio.h>
#include "board_pins.h"
#include "pin_hal.h"

static void emit(const char *id, const char *verdict, const char *detail)
{
    printf("{\"id\":\"%s\",\"verdict\":\"%s\",\"detail\":\"%s\"}\n", id, verdict, detail);
}

int pin_selftest_run(void)
{
    int pass = 0, fail = 0, skip = 0;
    char id[32];

    printf("{\"event\":\"begin\",\"count\":%u}\n", (unsigned)board_pin_probe_count);

    for (uint16_t i = 0; i < board_pin_probe_count; i++) {
        const pin_probe_t *t = &board_pin_probes[i];
        snprintf(id, sizeof(id), "%s.%u", t->ref, (unsigned)t->pin);

        switch (t->action) {
        case ACT_GPIO_TOGGLE: {
            int rc = hal_gpio_toggle(t->pin_name);
            if (rc == 0) { emit(id, "PASS", "toggle ok"); pass++; }
            else         { emit(id, "FAIL", "toggle no effect"); fail++; }
            break;
        }
        case ACT_GPIO_READ: {
            int v = hal_gpio_read(t->pin_name);
            if (v >= 0) { emit(id, "PASS", v ? "read high" : "read low"); pass++; }
            else        { emit(id, "FAIL", "read invalid"); fail++; }
            break;
        }
        case ACT_I2C_BUS: {
            int ack = hal_i2c_probe(t->net);
            if (ack > 0) { emit(id, "PASS", "device acked"); pass++; }
            else         { emit(id, "FAIL", ack == 0 ? "no ack" : "bus error"); fail++; }
            break;
        }
        case ACT_SPI_BUS: {
            int rc = hal_spi_selftest(t->net);
            if (rc == 0) { emit(id, "PASS", "spi toggling"); pass++; }
            else         { emit(id, "FAIL", "spi silent"); fail++; }
            break;
        }
        case ACT_ADC_READ: {
            int mv = hal_adc_read_mv(t->pin_name);
            if (mv < 0)        { emit(id, "FAIL", "adc invalid"); fail++; }
            else if (mv > 3300){ emit(id, "FAIL", "adc over range"); fail++; }
            else               { emit(id, "PASS", "adc in range"); pass++; }
            break;
        }
        default:
            skip++;
            break;
        }
    }

    printf("{\"event\":\"end\",\"pass\":%d,\"fail\":%d,\"skip\":%d}\n",
           pass, fail, skip);
    return fail == 0 ? 0 : 1;
}
"""

PIN_HAL_H = r"""/* 平台适配层声明。换 MCU 只改这个文件的实现。
 * 生成器不代写寄存器操作 —— 这部分必须人来写，因为它是平台相关的。
 */
#ifndef PIN_HAL_H
#define PIN_HAL_H

int hal_gpio_toggle(const char *pin_name);
int hal_gpio_read(const char *pin_name);
int hal_i2c_probe(const char *net);
int hal_spi_selftest(const char *net);
int hal_adc_read_mv(const char *pin_name);

#endif
"""

MAIN_TEMPLATE = r"""/* 板级自检入口（模板，按平台补 hal 实现后编译）。
 * 契约哈希: {sha}
 */
#include <stdio.h>
#include "board_pins.h"

void hal_board_init(void);
int pin_selftest_run(void);

int main(void)
{{
    hal_board_init();
    int rc = pin_selftest_run();
    printf("{{\"event\":\"done\",\"rc\":%d}}\n", rc);
    return rc;
}}
"""


def save_firmware(contract: dict[str, Any], out_dir: Path) -> dict[str, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    expected = build_expected(contract)

    paths = {
        "board_pins_h": out_dir / "board_pins.h",
        "board_pins_c": out_dir / "board_pins.c",
        "pin_hal_h": out_dir / "pin_hal.h",
        "main_c": out_dir / "main_selftest.c",
        "expected": out_dir / "expected.json",
    }
    paths["board_pins_h"].write_text(gen_board_pins_h(contract), encoding="utf-8")
    paths["board_pins_c"].write_text(
        gen_board_pins_c(contract, expected) + "\n" + INTERPRETER_C, encoding="utf-8"
    )
    paths["pin_hal_h"].write_text(PIN_HAL_H, encoding="utf-8")
    paths["main_c"].write_text(
        MAIN_TEMPLATE.format(sha=contract["source_sha256"][:16]), encoding="utf-8"
    )
    paths["expected"].write_text(
        json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return paths