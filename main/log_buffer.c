#include "log_buffer.h"

#include "platform.h"

static platform_mutex_t lock;
static char ring[LOG_BUFFER_SIZE];
static uint32_t written_total;
static uint32_t last_write_ms;

static uint32_t now_ms(void) {
    return platform_ticks_to_ms(platform_tick());
}

static uint32_t oldest_position(void) {
    return (written_total > LOG_BUFFER_SIZE) ? written_total - LOG_BUFFER_SIZE : 0;
}

void log_buffer_init(void) {
    lock = platform_mutex_create();
    written_total = 0;
    last_write_ms = 0;
}

void log_buffer_write(const char *text, uint32_t len) {
    uint32_t i;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    for (i = 0; i < len; i++)
        ring[(written_total + i) % LOG_BUFFER_SIZE] = text[i];
    written_total += len;
    last_write_ms = now_ms();
    platform_mutex_give(lock);
}

uint32_t log_buffer_oldest_position(void) {
    uint32_t position;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    position = oldest_position();
    platform_mutex_give(lock);
    return position;
}

uint8_t log_buffer_should_flush(uint32_t position) {
    uint32_t unread;
    uint32_t quiet_ms;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    unread = written_total - position;
    quiet_ms = now_ms() - last_write_ms;
    platform_mutex_give(lock);
    return unread >= LOG_BUFFER_FLUSH_THRESHOLD
           || (unread > 0 && quiet_ms >= LOG_BUFFER_FLUSH_QUIET_MS);
}

uint32_t log_buffer_read(uint32_t *position, char *out, uint32_t max, uint32_t *lost) {
    uint32_t count;
    uint32_t i;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    *lost = 0;
    if (*position < oldest_position()) {
        *lost = oldest_position() - *position;
        *position = oldest_position();
    }
    count = written_total - *position;
    if (count > max)
        count = max;
    for (i = 0; i < count; i++)
        out[i] = ring[(*position + i) % LOG_BUFFER_SIZE];
    *position += count;
    platform_mutex_give(lock);
    return count;
}
