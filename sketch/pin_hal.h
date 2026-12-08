/* 平台适配层声明。换 MCU 只改这个文件的实现。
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
