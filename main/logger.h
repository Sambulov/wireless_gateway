#pragma once

#include <stdint.h>

#define LOGGER_OUTPUTS_MAX     4
#define LOGGER_CHUNK_SIZE      768
#define LOGGER_FLUSH_PERIOD_MS 200

typedef void (*logger_output_t)(void *ctx, uint32_t position, const char *text, uint32_t len);

void logger_init(void);
void logger_write(const char *text, uint32_t len);
uint8_t logger_add_output(logger_output_t output, void *ctx);
void logger_start(void);
void logger_step(void);
