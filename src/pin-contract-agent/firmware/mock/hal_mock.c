/* 主机侧模拟 HAL —— 用于在没有真实板子的情况下验证生成代码可编译、可运行。
 *
 * 这不是"伪造通过"：它明确标注为模拟环境，通过 MOCK_MODE 编译，
 * 用来验证固件生成器和比对链路的正确性，不冒充板级实测。
 * 参数 -DINJECT_FAULT 可注入故障，用于证明比对器真的能抓错。
 */
#include <stdio.h>
#include <string.h>
#include "pin_hal.h"
#include "board_pins.h"

#ifndef INJECT_FAULT
#define INJECT_FAULT 0
#endif

/* 每个引脚名 -> 一个稳定但可预测的假状态 */
static unsigned pin_hash(const char *name)
{
    unsigned h = 2166136261u;
    while (*name) { h ^= (unsigned char)*name++; h *= 16777619u; }
    return h;
}

void hal_board_init(void)
{
    printf("{\"event\":\"mock_hal_init\"}\n");
}

int hal_gpio_toggle(const char *pin_name)
{
    unsigned h = pin_hash(pin_name);
#if INJECT_FAULT
    /* 注入故障：模拟某个引脚被焊错/短路，翻转无效 */
    if (strcmp(pin_name, "PC13") == 0) return -1;
#endif
    return (h % 17 == 0) ? -1 : 0;
}

int hal_gpio_read(const char *pin_name)
{
    unsigned h = pin_hash(pin_name);
#if INJECT_FAULT
    if (strcmp(pin_name, "PB2") == 0) return -1;
#endif
    return (int)(h % 2);
}

int hal_i2c_probe(const char *net)
{
#if INJECT_FAULT
    if (strcmp(net, "I2C1_SDA") == 0) return 0;   /* 模拟无 ACK */
#endif
    return 1;
}

int hal_spi_selftest(const char *net)
{
    (void)net;
    return 0;
}

int hal_adc_read_mv(const char *pin_name)
{
    unsigned h = pin_hash(pin_name);
    return 200 + (int)(h % 3000);
}