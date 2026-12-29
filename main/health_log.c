#include "health_log.h"

#include <stdio.h>
#include <string.h>

#include "cpu_load.h"
#include "platform.h"

#define LOG_TAG "health"

static cpu_load_task_t reported[PLATFORM_TASKS_MAX];
static uint32_t reported_count;

uint8_t health_restart_text(char *out, uint32_t size) {
    platform_restart_t restart;

    platform_restart_info(&restart);
    if (restart.overflowed_task[0]) {
        snprintf(out, size, "переполнен стек задачи %s", restart.overflowed_task);
        return 1;
    }
    snprintf(out, size, "%s", restart.reason);
    return restart.is_failure;
}

void health_log_restart_reason(void) {
    char text[HEALTH_RESTART_TEXT_SIZE];

    reported_count = 0;
    if (health_restart_text(text, sizeof(text)))
        platform_log_w(LOG_TAG, "перезапуск после сбоя: %s", text);
    else
        platform_log_i(LOG_TAG, "запуск: %s", text);
}

static uint8_t is_news(const cpu_load_task_t *task) {
    uint32_t i;

    for (i = 0; i < reported_count; i++) {
        if (strcmp(reported[i].name, task->name) != 0)
            continue;
        if (reported[i].min_free_stack <= task->min_free_stack)
            return 0;
        reported[i] = *task;
        return 1;
    }
    if (reported_count < PLATFORM_TASKS_MAX)
        reported[reported_count++] = *task;
    return 1;
}

void health_log_low_stacks(void) {
    static cpu_load_task_t tasks[PLATFORM_TASKS_MAX];
    uint32_t age_ms;
    uint32_t count = cpu_load_get(tasks, PLATFORM_TASKS_MAX, &age_ms);
    uint32_t i;

    for (i = 0; i < count; i++) {
        if (tasks[i].min_free_stack < HEALTH_LOG_MIN_STACK && is_news(&tasks[i]))
            platform_log_w(LOG_TAG, "у задачи %s почти кончился стек: оставалось %lu Б",
                           tasks[i].name, (unsigned long)tasks[i].min_free_stack);
    }
}
