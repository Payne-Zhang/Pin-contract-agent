/* 自动生成，请勿手改。改契约后重跑 pca firmware。
 * 生成器: pincontract.firmware
 * 契约哈希: b9f8a5e783c01e3e
 */
#ifndef BOARD_PINS_H
#define BOARD_PINS_H

#include <stdint.h>

typedef enum {
    ACT_SKIP = 0,
    ACT_GPIO_TOGGLE,
    ACT_GPIO_READ,
    ACT_I2C_BUS,
    ACT_SPI_BUS,
    ACT_ADC_READ
} pin_action_t;

typedef struct {
    const char   *ref;
    uint16_t      pin;        /* 物理脚号 */
    const char   *pin_name;   /* 引脚名, 如 PA9 */
    const char   *net;
    const char   *role;
    pin_action_t  action;
    const char   *expect;     /* 期望读数, 见 expected.json */
} pin_probe_t;

extern const pin_probe_t board_pin_probes[];
extern const uint16_t    board_pin_probe_count;

#endif /* BOARD_PINS_H */
