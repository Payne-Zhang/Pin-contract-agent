/* ESP8266 Arduino 入口。
 *
 * 编译时**不要**包含生成的 main_selftest.c（它带 main()，会和 Arduino core 冲突）。
 * 只编译：board_pins.c + 本文件 + esp8266_hal.cpp。
 */
#include <Arduino.h>

extern "C" {
void hal_board_init(void);
int pin_selftest_run(void);
}

void setup()
{
    hal_board_init();
    Serial.println(F("{\"event\":\"boot\",\"platform\":\"esp8266\"}"));
}

void loop()
{
    static bool done = false;
    if (!done) {
        done = true;
        pin_selftest_run();
        Serial.println(F("{\"event\":\"done\"}"));
    }
    delay(1000);
}
