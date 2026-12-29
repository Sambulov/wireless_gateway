#include "uart_pins.h"

uint8_t uart_pin_ok(int pin, uint8_t output)
{
    (void)output;                        /* выводов «только вход» у S3 нет */
    if (pin == GW_UART_PIN_NONE)
        return 1;
    if (pin < 0 || pin > 48)
        return 0;
    if (pin == 19 || pin == 20)
        return 0;                        /* USB: прошивка и журнал */
    if (pin >= 22 && pin <= 25)
        return 0;                        /* таких выводов у кристалла нет */
    if (pin >= 26 && pin <= 37)
        return 0;                        /* SPI-flash и восьмибитная PSRAM */
    return 1;
}

uint8_t uart_pin_has_pullup(int pin)
{
    return pin >= 0;
}
