/* ESP8266 平台适配层（Arduino core 风格）。
 *
 * 这一层是「人写的」，生成器不代笔 —— 它负责把契约里的引脚名翻译成
 * 你手上这块板子的实际 GPIO。下表是 NodeMCU 1.0 / ESP-12E 的默认值，
 * 换板子时**只改这张表**，不要改生成的 board_pins.c / expected.json。
 *
 * 注意：本文件未在真机上跑过（开发环境没有 ESP8266）。
 *       真机第一次使用前请人工核对引脚映射与 ADC 分压系数。
 */
#include <Arduino.h>
#include <Wire.h>

extern "C" {
#include "pin_hal.h"
}

/* ---- 引脚名 -> GPIO 编号 ----------------------------------------------
 * 契约里的 pin_name 来自原理图符号（GPIO4 / TOUT / A ...），
 * HAL 需要把它落到板子的 GPIO 号。按你的接线改这里。
 */
struct PinAlias {
    const char *name;
    int gpio;
};

static const PinAlias kAliases[] = {
    /* ESP8266 原生名 */
    {"GPIO0", 0},   {"GPIO2", 2},   {"GPIO4", 4},   {"GPIO5", 5},
    {"GPIO12", 12}, {"GPIO13", 13}, {"GPIO14", 14}, {"GPIO15", 15},
    {"GPIO16", 16}, {"U0RXD", 3},   {"U0TXD", 1},
    /* NodeMCU 丝印名 */
    {"D0", 16}, {"D1", 5},  {"D2", 4},  {"D3", 0},  {"D4", 2},
    {"D5", 14}, {"D6", 12}, {"D7", 13}, {"D8", 15}, {"D9", 3},  {"D10", 1},
    /* 教学样例里的 LED 阳极 D1.1，按实板改 */
    {"A", 4},
    /* ADC 脚：Arduino 下 A0 的编号是 17 */
    {"TOUT", 17}, {"A0", 17},
};

static int resolve_gpio(const char *pin_name)
{
    if (!pin_name) return -1;
    for (const auto &a : kAliases) {
        if (strcmp(a.name, pin_name) == 0) return a.gpio;
    }
    /* 直接写数字的情况 */
    char *end = nullptr;
    long v = strtol(pin_name, &end, 10);
    if (end && *end == '\0' && v >= 0 && v <= 16) return (int)v;
    return -1;
}

/* NodeMCU 板载分压：芯片 ADC 满量程 1V -> 板上 A0 满量程 3.3V。
 * 裸 ESP-12 模块没有分压，把系数改成 1000。 */
static const int ADC_FULL_SCALE_MV = 3300;

/* 把 printf 重定向到串口，让自动生成的解释器直接吐 JSON 行 */
extern "C" int _write(int /*fd*/, char *ptr, int len)
{
    for (int i = 0; i < len; ++i) Serial.write((uint8_t)ptr[i]);
    return len;
}

extern "C" void hal_board_init(void)
{
    Serial.begin(115200);
    delay(200);
}

extern "C" int hal_gpio_toggle(const char *pin_name)
{
    int g = resolve_gpio(pin_name);
    if (g < 0) return -1;
    pinMode(g, OUTPUT);
    digitalWrite(g, HIGH);
    delay(30);
    digitalWrite(g, LOW);
    delay(30);
    pinMode(g, INPUT);
    return 0;
}

extern "C" int hal_gpio_read(const char *pin_name)
{
    int g = resolve_gpio(pin_name);
    if (g < 0) return -1;
    pinMode(g, INPUT_PULLUP);
    delay(5);
    int v = digitalRead(g);
    pinMode(g, INPUT);
    return v;
}

extern "C" int hal_i2c_probe(const char * /*net*/)
{
    /* 样例默认用 D1=GPIO5(SCL) / D2=GPIO4(SDA)，按实板改 */
    Wire.begin(4, 5);
    int found = 0;
    for (int addr = 1; addr < 127; ++addr) {
        Wire.beginTransmission(addr);
        if (Wire.endTransmission() == 0) ++found;
        yield();
    }
    return found;
}

extern "C" int hal_spi_selftest(const char * /*net*/)
{
    pinMode(14, OUTPUT); /* HSPI_CLK */
    digitalWrite(14, HIGH);
    delay(5);
    digitalWrite(14, LOW);
    pinMode(14, INPUT);
    return 0;
}

extern "C" int hal_adc_read_mv(const char *pin_name)
{
    int g = resolve_gpio(pin_name);
    if (g != 17) return -1;
    long raw = analogRead(A0);
    return (int)(raw * ADC_FULL_SCALE_MV / 1023);
}
