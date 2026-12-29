#include "log_buffer.h"

#include "platform.h"

static platform_mutex_t lock;
static char ring[LOG_BUFFER_SIZE];
static uint32_t written_total;

static uint32_t oldest_position(void) {
    return (written_total > LOG_BUFFER_SIZE) ? written_total - LOG_BUFFER_SIZE : 0;
}

void log_buffer_init(void) {
    lock = platform_mutex_create();
    written_total = 0;
}

uint32_t log_buffer_write(const char *text, uint32_t len) {
    uint32_t end;
    uint32_t i;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    for (i = 0; i < len; i++)
        ring[(written_total + i) % LOG_BUFFER_SIZE] = text[i];
    written_total += len;
    end = written_total;
    platform_mutex_give(lock);
    return end;
}

uint32_t log_buffer_end(void) {
    uint32_t end;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    end = written_total;
    platform_mutex_give(lock);
    return end;
}

uint32_t log_buffer_read(uint32_t *position, char *out, uint32_t max) {
    uint32_t count;
    uint32_t i;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    if (*position < oldest_position())
        *position = oldest_position();
    count = written_total - *position;
    if (count > max)
        count = max;
    for (i = 0; i < count; i++)
        out[i] = ring[(*position + i) % LOG_BUFFER_SIZE];
    *position += count;
    platform_mutex_give(lock);
    return count;
}
