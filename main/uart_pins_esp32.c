#include "uart_pins.h"

uint8_t uart_pin_ok(int pin, uint8_t output)
{
    if (pin == GW_UART_PIN_NONE)
        return 1;
    if (pin < 0 || pin > 39)
        return 0;
    if (pin >= 6 && pin <= 11)
        return 0;                        /* SPI-flash */
    if (output && pin >= 34)
        return 0;                        /* только вход */
    return 1;
}

uint8_t uart_pin_has_pullup(int pin)
{
    return pin >= 0 && pin < 34;
}
