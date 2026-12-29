#include "platform.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include <esp_ipc.h>
#include <esp_system.h>
#include <esp_attr.h>
#include <esp_log.h>

platform_mutex_t platform_mutex_create(void) {
    return xSemaphoreCreateRecursiveMutex();
}

int platform_mutex_take(platform_mutex_t m, uint32_t timeout_ms) {
    TickType_t ticks = (timeout_ms == PLATFORM_WAIT_FOREVER)
                       ? portMAX_DELAY
                       : pdMS_TO_TICKS(timeout_ms);
    return (xSemaphoreTakeRecursive((SemaphoreHandle_t)m, ticks) == pdTRUE) ? 1 : 0;
}

void platform_mutex_give(platform_mutex_t m) {
    xSemaphoreGiveRecursive((SemaphoreHandle_t)m);
}

platform_queue_t platform_queue_create(uint32_t depth, uint32_t item_size) {
    return xQueueCreate(depth, item_size);
}

int platform_queue_send(platform_queue_t q, const void *item, uint32_t timeout_ms) {
    TickType_t ticks = (timeout_ms == PLATFORM_WAIT_FOREVER)
                       ? portMAX_DELAY
                       : pdMS_TO_TICKS(timeout_ms);
    return (xQueueSend((QueueHandle_t)q, item, ticks) == pdPASS) ? 1 : 0;
}

int platform_queue_receive(platform_queue_t q, void *item, uint32_t timeout_ms) {
    TickType_t ticks = (timeout_ms == PLATFORM_WAIT_FOREVER)
                       ? portMAX_DELAY
                       : pdMS_TO_TICKS(timeout_ms);
    return (xQueueReceive((QueueHandle_t)q, item, ticks) == pdPASS) ? 1 : 0;
}

uint32_t platform_tick(void) {
    return (uint32_t)xTaskGetTickCount();
}

uint32_t platform_ms_to_ticks(uint32_t ms) {
    return (uint32_t)pdMS_TO_TICKS(ms);
}

uint32_t platform_ticks_to_ms(uint32_t ticks) {
    return (uint32_t)(ticks * portTICK_PERIOD_MS);
}

void platform_delay_ms(uint32_t ms) {
    vTaskDelay(pdMS_TO_TICKS(ms));
}

void platform_task_create(void (*fn)(void *), const char *name,
                        uint32_t stack_words, void *arg, int priority) {
    xTaskCreate(fn, name, stack_words, arg, priority, NULL);
}

void platform_task_self_delete(void) {
    vTaskDelete(NULL);
}

static void ipc_nop(void *arg) {
    (void)arg;
}

static void switch_context_to_update_run_times(void) {
    for (uint32_t core = 0; core < portNUM_PROCESSORS; core++)
        esp_ipc_call_blocking(core, ipc_nop, NULL);
}

uint32_t platform_task_list(platform_task_info_t *out, uint32_t max, uint32_t *time_us) {
    static TaskStatus_t status[PLATFORM_TASKS_MAX];
    if (max > PLATFORM_TASKS_MAX) max = PLATFORM_TASKS_MAX;

    switch_context_to_update_run_times();
    uint32_t count = uxTaskGetSystemState(status, max, time_us);
    for (uint32_t i = 0; i < count; i++) {
        out[i].unique_id = status[i].xTaskNumber;
        snprintf(out[i].name, sizeof(out[i].name), "%s", status[i].pcTaskName);
        out[i].priority = status[i].uxBasePriority;
        out[i].run_time_us = status[i].ulRunTimeCounter;
        out[i].min_free_stack = status[i].usStackHighWaterMark;
    }
    return count;
}

static void platform_log_write(esp_log_level_t level, const char *tag, const char *fmt, va_list args) {
    char buf[240];
    int len = vsnprintf(buf, sizeof(buf), fmt, args);
    if(len < 0) return;
    if((size_t)len >= sizeof(buf)) len = sizeof(buf) - 1;
    while((len > 0) && (buf[len - 1] == '\n')) buf[--len] = '\0';
    ESP_LOG_LEVEL(level, tag, "%s", buf);
}

void platform_log_d(const char *tag, const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    platform_log_write(ESP_LOG_DEBUG, tag, fmt, args);
    va_end(args);
}

void platform_log_w(const char *tag, const char *fmt, ...) {
    va_list args;
    va_start(args, fmt);
    platform_log_write(ESP_LOG_WARN, tag, fmt, args);
    va_end(args);
}

const void *platform_task_current(void) {
    return xTaskGetCurrentTaskHandle();
}

static vprintf_like_t log_console;
static platform_log_sink_t log_sink;
static SemaphoreHandle_t log_line_mutex;

static char log_line[256];

static uint8_t can_write_to_sink(void) {
    return log_sink != NULL && !xPortInIsrContext()
           && xTaskGetSchedulerState() == taskSCHEDULER_RUNNING;
}

static void send_line_to_sink(int len) {
    if (len >= (int)sizeof(log_line)) {
        len = sizeof(log_line) - 1;
        log_line[len - 1] = '\n';
    }
    if (len > 0) log_sink(log_line, (uint32_t)len);
}

static int log_to_console_and_sink(const char *fmt, va_list args) {
    if (can_write_to_sink()) {
        va_list copy;
        va_copy(copy, args);
        xSemaphoreTake(log_line_mutex, portMAX_DELAY);
        send_line_to_sink(vsnprintf(log_line, sizeof(log_line), fmt, copy));
        xSemaphoreGive(log_line_mutex);
        va_end(copy);
    }
    return log_console(fmt, args);
}

static void write_only_to_sink(char level, const char *tag, const char *fmt, va_list args) {
    int len;

    if (!can_write_to_sink()) return;
    xSemaphoreTake(log_line_mutex, portMAX_DELAY);
    len = snprintf(log_line, sizeof(log_line), "%c (%lu) %s: ", level,
                   (unsigned long)esp_log_timestamp(), tag);
    if (len > 0 && len < (int)sizeof(log_line)) {
        len += vsnprintf(log_line + len, sizeof(log_line) - len, fmt, args);
        if (len < (int)sizeof(log_line) && log_line[len - 1] != '\n') log_line[len++] = '\n';
    }
    send_line_to_sink(len);
    xSemaphoreGive(log_line_mutex);
}

void platform_log_only_to_console(const char *fmt, ...) {
    va_list args;

    va_start(args, fmt);
    (log_console ? log_console : vprintf)(fmt, args);
    va_end(args);
}

void platform_log_only_to_sink(char level, const char *tag, const char *fmt, ...) {
    va_list args;

    va_start(args, fmt);
    write_only_to_sink(level, tag, fmt, args);
    va_end(args);
}

void platform_log_i(const char *tag, const char *fmt, ...) {
    va_list args;

    va_start(args, fmt);
    write_only_to_sink('I', tag, fmt, args);
    va_end(args);
}

void platform_log_copy_to(platform_log_sink_t sink) {
    log_line_mutex = xSemaphoreCreateMutex();
    if (log_line_mutex == NULL) return;
    log_sink = sink;
    log_console = vprintf;
    log_console = esp_log_set_vprintf(log_to_console_and_sink);
}

#define OVERFLOW_MARK 0x57AC0F10u

static RTC_NOINIT_ATTR uint32_t overflow_mark;
static RTC_NOINIT_ATTR char overflow_task[PLATFORM_TASK_NAME_SIZE];
static uint8_t stack_overflowed;

void vApplicationStackOverflowHook(TaskHandle_t task, char *name) {
    char text[64] = "stack overflow in task ";

    (void)task;
    strlcpy(overflow_task, name, sizeof(overflow_task));
    overflow_mark = OVERFLOW_MARK;
    strlcat(text, name, sizeof(text));
    esp_system_abort(text);
}

void platform_restart_init(void) {
    stack_overflowed = esp_reset_reason() == ESP_RST_PANIC && overflow_mark == OVERFLOW_MARK;
    overflow_mark = 0;
}

void platform_restart_info(platform_restart_t *out) {
    static const struct {
        esp_reset_reason_t code;
        uint8_t is_failure;
        const char *text;
    } reasons[] = {
        { ESP_RST_POWERON,    0, "включение питания" },
        { ESP_RST_EXT,        0, "сброс кнопкой или выводом" },
        { ESP_RST_SW,         0, "программная перезагрузка" },
        { ESP_RST_USB,        0, "сброс по USB" },
        { ESP_RST_JTAG,       0, "сброс отладчиком" },
        { ESP_RST_DEEPSLEEP,  0, "выход из сна" },
        { ESP_RST_PANIC,      1, "авария программы (panic)" },
        { ESP_RST_INT_WDT,    1, "сторож прерываний" },
        { ESP_RST_TASK_WDT,   1, "сторож задач" },
        { ESP_RST_WDT,        1, "аппаратный сторож" },
        { ESP_RST_BROWNOUT,   1, "просадка питания" },
        { ESP_RST_PWR_GLITCH, 1, "помеха по питанию" },
        { ESP_RST_CPU_LOCKUP, 1, "двойная авария процессора" },
    };
    esp_reset_reason_t code = esp_reset_reason();

    memset(out, 0, sizeof(*out));
    out->reason = "причина неизвестна";
    for (size_t i = 0; i < sizeof(reasons) / sizeof(reasons[0]); i++) {
        if (reasons[i].code == code) {
            out->reason = reasons[i].text;
            out->is_failure = reasons[i].is_failure;
        }
    }
    if (stack_overflowed)
        strlcpy(out->overflowed_task, overflow_task, sizeof(out->overflowed_task));
}
