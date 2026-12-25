#pragma once
/* Тень FreeRTOS: 1 тик = 1 мс. */

#include <stdint.h>

typedef uint32_t TickType_t;
typedef int      BaseType_t;
typedef unsigned UBaseType_t;

#define pdPASS 1
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
