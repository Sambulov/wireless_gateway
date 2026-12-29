#include "logger.h"

#include <stddef.h>

#include "log_buffer.h"
#include "platform.h"

#define LOGGER_TASK_STACK 4096
#define LOGGER_TASK_PRIO  2

static struct {
    logger_output_t output;
    void *ctx;
} outputs[LOGGER_OUTPUTS_MAX];

static volatile uint32_t output_count;
static volatile uint32_t sent_position;
static const void *volatile sending_task;
static platform_queue_t wake_queue;

void logger_init(void) {
    log_buffer_init();
    wake_queue = platform_queue_create(1, sizeof(uint8_t));
    output_count = 0;
    sent_position = 0;
    sending_task = NULL;
}

void logger_write(const char *text, uint32_t len) {
    const uint8_t wake = 1;

    if (sending_task && sending_task == platform_task_current())
        return;
    if (log_buffer_write(text, len) - sent_position >= LOGGER_CHUNK_SIZE)
        platform_queue_send(wake_queue, &wake, PLATFORM_WAIT_NONE);
}

uint8_t logger_add_output(logger_output_t output, void *ctx) {
    if (output_count >= LOGGER_OUTPUTS_MAX)
        return 0;
    outputs[output_count].output = output;
    outputs[output_count].ctx = ctx;
    output_count++;
    return 1;
}

void logger_step(void) {
    static char chunk[LOGGER_CHUNK_SIZE];
    uint32_t position = sent_position;
    uint32_t end;
    uint32_t len;
    uint32_t i;
    uint8_t wake;

    platform_queue_receive(wake_queue, &wake, LOGGER_FLUSH_PERIOD_MS);
    end = log_buffer_end();
    sending_task = platform_task_current();
    while (position < end) {
        len = log_buffer_read(&position, chunk, sizeof(chunk));
        sent_position = position;
        for (i = 0; i < output_count; i++)
            outputs[i].output(outputs[i].ctx, position - len, chunk, len);
    }
    sending_task = NULL;
}

static void logger_task(void *param) {
    (void)param;
    for (;;)
        logger_step();
}

void logger_start(void) {
    platform_task_create(logger_task, "logger", LOGGER_TASK_STACK, NULL, LOGGER_TASK_PRIO);
}
