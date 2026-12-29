#pragma once

#include <stdint.h>

#define HEALTH_LOG_MIN_STACK 400
#define HEALTH_RESTART_TEXT_SIZE 96

uint8_t health_restart_text(char *out, uint32_t size);
void health_log_restart_reason(void);
void health_log_low_stacks(void);
