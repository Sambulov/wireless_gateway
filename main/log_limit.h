#pragma once

#include <stdint.h>

#define LOG_LIMIT_PERIOD_MS 5000

typedef struct {
    uint32_t reported_at_ms;
    uint32_t skipped;
    uint8_t reported;
} log_limit_t;

uint8_t log_limit_pass(log_limit_t *limit, uint32_t now_ms, uint32_t *skipped);
