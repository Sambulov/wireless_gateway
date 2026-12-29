#pragma once

#include <stdint.h>

#define LOG_BUFFER_SIZE            4096
#define LOG_BUFFER_FLUSH_THRESHOLD 768
#define LOG_BUFFER_FLUSH_QUIET_MS  200

void log_buffer_init(void);
void log_buffer_write(const char *text, uint32_t len);

uint32_t log_buffer_oldest_position(void);
uint8_t log_buffer_should_flush(uint32_t position);
uint32_t log_buffer_read(uint32_t *position, char *out, uint32_t max, uint32_t *lost);
