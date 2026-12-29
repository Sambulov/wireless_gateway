#pragma once

#include <stdint.h>

/* Какие выводы кристалла годятся под UART. Реализация своя у каждого кристалла
 * (uart_pins_<IDF_TARGET>.c), нужную выбирает сборка — см. main/CMakeLists.txt. */

#define GW_UART_PIN_NONE   (-1)

/* output: 1 — вывод нужен на передачу (TX, RTS), 0 — на приём.
 * GW_UART_PIN_NONE годится всегда. */
uint8_t uart_pin_ok(int pin, uint8_t output);

/* 1 — у вывода есть внутренняя подтяжка. */
uint8_t uart_pin_has_pullup(int pin);
