/* 自动生成，请勿手改。契约哈希: b9f8a5e783c01e3e */
#include "board_pins.h"

const pin_probe_t board_pin_probes[] = {
    {"D1", 1, "A", "LED_STATUS", "indicator", ACT_GPIO_TOGGLE, "drive_high=True drive_low=True"},
    {"U1", 6, "TOUT", "ADC_A0", "analog_in", ACT_ADC_READ, "min_mv=0 max_mv=3300"},
    {"U1", 16, "GPIO4", "LED_STATUS", "gpio_out", ACT_GPIO_TOGGLE, "drive_high=True drive_low=True"},
};

const uint16_t board_pin_probe_count = 3;

/* 自动生成，请勿手改。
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
