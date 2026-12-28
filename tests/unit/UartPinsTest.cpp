/* Выводы, годные под UART (main/uart_pins_<кристалл>.c). Обе реализации
 * собраны в один прогон: Makefile даёт им суффиксы _esp32 и _esp32s3. */
#include <limits.h>
#include <stdint.h>
#include <set>

#include "CppUTest/TestHarness.h"

extern "C" {
uint8_t uart_pin_ok_esp32(int pin, uint8_t output);
uint8_t uart_pin_has_pullup_esp32(int pin);
uint8_t uart_pin_ok_esp32s3(int pin, uint8_t output);
uint8_t uart_pin_has_pullup_esp32s3(int pin);
}

typedef uint8_t (*pin_ok_t)(int pin, uint8_t output);

static void check_all(pin_ok_t ok, uint8_t output, const std::set<int> &bad, int last)
{
    for (int pin = -3; pin <= 64; pin++) {
        int want = pin == -1 || (pin >= 0 && pin <= last && bad.count(pin) == 0);
        if (want != ok(pin, output))
            FAIL(StringFromFormat("pin %d output %d: want %d", pin, output, want).asCharString());
    }
    LONGS_EQUAL(0, ok(INT_MIN, output));
    LONGS_EQUAL(0, ok(INT_MAX, output));
    LONGS_EQUAL(0, ok(256 + 17, output));   /* не обрезается до байта */
}

TEST_GROUP(UartPins) {};

TEST(UartPins, Esp32)
{
    check_all(uart_pin_ok_esp32, 0, {6, 7, 8, 9, 10, 11}, 39);
    check_all(uart_pin_ok_esp32, 1, {6, 7, 8, 9, 10, 11, 34, 35, 36, 37, 38, 39}, 39);
}

TEST(UartPins, Esp32s3)
{
    const std::set<int> bad = {19, 20, 22, 23, 24, 25, 26, 27, 28, 29, 30,
                               31, 32, 33, 34, 35, 36, 37};
    check_all(uart_pin_ok_esp32s3, 0, bad, 48);
    check_all(uart_pin_ok_esp32s3, 1, bad, 48);
}

TEST(UartPins, Pullup)
{
    LONGS_EQUAL(0, uart_pin_has_pullup_esp32(-1));
    LONGS_EQUAL(1, uart_pin_has_pullup_esp32(0));
    LONGS_EQUAL(1, uart_pin_has_pullup_esp32(33));
    LONGS_EQUAL(0, uart_pin_has_pullup_esp32(34));
    LONGS_EQUAL(0, uart_pin_has_pullup_esp32(39));
    LONGS_EQUAL(0, uart_pin_has_pullup_esp32s3(-1));
    LONGS_EQUAL(1, uart_pin_has_pullup_esp32s3(0));
    LONGS_EQUAL(1, uart_pin_has_pullup_esp32s3(48));
}
