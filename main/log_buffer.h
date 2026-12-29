#pragma once

#include <stdint.h>

#define LOG_BUFFER_SIZE 16384

void log_buffer_init(void);
uint32_t log_buffer_write(const char *text, uint32_t len);
uint32_t log_buffer_end(void);
uint32_t log_buffer_read(uint32_t *position, char *out, uint32_t max);
