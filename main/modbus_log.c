#include "modbus_log.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "platform.h"

#define LOG_TAG             "modbus"
#define EXCEPTION_FRAME_LEN 5
#define WRITE_REPLY_LEN     8
#define READ_REPLY_OVERHEAD 5

static uint32_t now_ms(void) {
    return platform_ticks_to_ms(platform_tick());
}

static modbus_log_device_t *device_of(modbus_log_t *log, uint8_t address) {
    modbus_log_device_t *free_place = NULL;
    uint32_t i;

    log->is_crowded = 0;
    for (i = 0; i < MODBUS_LOG_DEVICES; i++) {
        if (log->devices[i].used && log->devices[i].address == address)
            return &log->devices[i];
        if (!free_place && !log->devices[i].used)
            free_place = &log->devices[i];
    }
    for (i = 0; !free_place && i < MODBUS_LOG_DEVICES; i++) {
        if (!log->devices[i].failures_in_row)
            free_place = &log->devices[i];
    }
    if (!free_place) {
        free_place = &log->devices[address % MODBUS_LOG_DEVICES];
        log->is_crowded = 1;
    }
    memset(free_place, 0, sizeof(*free_place));
    free_place->used = 1;
    free_place->address = address;
    return free_place;
}

static void report(modbus_log_t *log, modbus_fault_t fault, const char *fmt, ...) {
    char text[200];
    char repeats[80] = "";
    uint32_t skipped_others = 0;
    uint32_t skipped;
    va_list args;

    if (log->is_crowded && !log_limit_pass(&log->crowded_limit, now_ms(), &skipped_others))
        return;
    if (!log_limit_pass(&log->device->limits[fault], now_ms(), &skipped))
        return;
    va_start(args, fmt);
    vsnprintf(text, sizeof(text), fmt, args);
    va_end(args);
    if (skipped_others)
        snprintf(repeats, sizeof(repeats), " (и ещё %lu раз у других приборов)",
                 (unsigned long)skipped_others);
    if (skipped)
        snprintf(repeats, sizeof(repeats), " (и ещё %lu раз)", (unsigned long)skipped);
    platform_log_w(LOG_TAG, "uart%d: %s%s", log->port, text, repeats);
}

static uint32_t expected_reply_len(const modbus_log_t *log) {
    if (log->received < 3)
        return 0;
    if (log->head[1] & MODBUS_ERROR_FLAG)
        return EXCEPTION_FRAME_LEN;
    switch (log->head[1]) {
    case 0x01: case 0x02: case 0x03: case 0x04:
        return READ_REPLY_OVERHEAD + log->head[2];
    case 0x05: case 0x06: case 0x0F: case 0x10:
        return WRITE_REPLY_LEN;
    default:
        return 0;
    }
}

static void head_text(const modbus_log_t *log, char *out, size_t size) {
    uint32_t shown = (log->received < MODBUS_LOG_HEAD_SIZE) ? log->received : MODBUS_LOG_HEAD_SIZE;
    size_t used = 0;
    uint32_t i;

    out[0] = '\0';
    for (i = 0; i < shown; i++)
        used += (size_t)snprintf(out + used, size - used, i ? " %02X" : "%02X", log->head[i]);
}

static const char *exception_text(uint8_t code) {
    switch (code) {
    case 1:  return "нет такой функции";
    case 2:  return "нет такого регистра";
    case 3:  return "недопустимое значение";
    case 4:  return "сбой прибора";
    case 5:  return "прибор ещё выполняет";
    case 6:  return "прибор занят";
    default: return "код прибора";
    }
}

static uint32_t expected_data_len(const modbus_log_t *log) {
    if (log->function == 0x01 || log->function == 0x02)
        return ((uint32_t)log->register_count + 7) / 8;
    if (log->function == 0x03 || log->function == 0x04)
        return (uint32_t)log->register_count * 2;
    return 0;
}

static uint8_t is_reply_to_request(const modbus_log_t *log, const modbus_frame_t *reply) {
    return reply->ucAddr == log->address
           && (reply->ucFunc & ~MODBUS_ERROR_FLAG) == log->function
           && ((reply->ucFunc & MODBUS_ERROR_FLAG)
               || !expected_data_len(log)
               || reply->ucLengthCode == expected_data_len(log));
}

static uint8_t is_sent_by_device(const modbus_log_t *log, const modbus_frame_t *reply) {
    if (reply->ucLengthCode != ModbusGatewayPathUnavailable
        && reply->ucLengthCode != ModbusGatewayTargetDeviceFailedtoRespond)
        return 1;
    return log->received >= EXCEPTION_FRAME_LEN
           && (log->head[1] & MODBUS_ERROR_FLAG)
           && log->head[2] == reply->ucLengthCode;
}

static void report_broken_reply(modbus_log_t *log) {
    char head[MODBUS_LOG_HEAD_SIZE * 3 + 1];
    char problem[72];
    uint32_t expected = expected_reply_len(log);

    if (log->parts > 1)
        snprintf(problem, sizeof(problem), "разорван паузой, частей %lu", (unsigned long)log->parts);
    else if (expected && log->received < expected)
        snprintf(problem, sizeof(problem), "оборван, ждали %lu Б", (unsigned long)expected);
    else if (expected && log->received > expected)
        snprintf(problem, sizeof(problem), "лишние байты, ждали %lu Б", (unsigned long)expected);
    else
        snprintf(problem, sizeof(problem), "%s", expected ? "не сошлась CRC" : "не разобран");
    head_text(log, head, sizeof(head));
    report(log, MODBUS_FAULT_BROKEN_REPLY, "ответ прибора %u %s, FN%u, принято %lu Б: %s",
           log->address, problem, log->function, (unsigned long)log->received, head);
}

static uint8_t report_fault(modbus_log_t *log, const modbus_frame_t *reply) {
    uint8_t failed = !reply || (reply->ucFunc & MODBUS_ERROR_FLAG);

    if (failed && !(reply && is_sent_by_device(log, reply))) {
        if (reply && reply->ucLengthCode == ModbusGatewayPathUnavailable)
            report(log, MODBUS_FAULT_NOT_SENT, "запрос прибору %u не ушёл в линию, FN%u",
                   log->address, log->function);
        else if (log->received)
            report_broken_reply(log);
        else
            report(log, MODBUS_FAULT_SILENCE, "прибор %u молчит %u мс, FN%u, регистр %u",
                   log->address, log->timeout_ms, log->function, log->register_address);
        return 1;
    }
    if (!is_reply_to_request(log, reply)) {
        report(log, MODBUS_FAULT_FOREIGN_REPLY,
               "чужой ответ: ждали прибор %u FN%u %lu Б, пришёл %u FN%u %u Б",
               log->address, log->function, (unsigned long)expected_data_len(log),
               reply->ucAddr, reply->ucFunc & ~MODBUS_ERROR_FLAG, reply->ucLengthCode);
        return 1;
    }
    if (failed) {
        report(log, MODBUS_FAULT_DEVICE_REFUSAL,
               "прибор %u отказал, FN%u, регистр %u, количество %u: код %u, %s",
               log->address, log->function, log->register_address, log->register_count,
               reply->ucLengthCode, exception_text(reply->ucLengthCode));
        return 1;
    }
    return 0;
}

static void start_period_if_due(modbus_log_t *log) {
    uint32_t now = now_ms();

    if (log->period_requests && now - log->period_started_ms < MODBUS_LOG_SUMMARY_MS)
        return;
    if (log->period_requests)
        platform_log_i(LOG_TAG, "uart%d: за %lu с запросов %lu, ошибок %lu", log->port,
                       (unsigned long)((now - log->period_started_ms) / 1000),
                       (unsigned long)log->period_requests, (unsigned long)log->period_failures);
    log->period_started_ms = now;
    log->period_requests = 0;
    log->period_failures = 0;
}

void modbus_log_init(modbus_log_t *log, int port) {
    memset(log, 0, sizeof(*log));
    log->port = port;
}

void modbus_log_request(modbus_log_t *log, const modbus_frame_t *request, uint16_t timeout_ms) {
    start_period_if_due(log);
    log->period_requests++;
    log->address = request->ucAddr;
    log->device = device_of(log, request->ucAddr);
    log->function = request->ucFunc;
    log->register_address = request->usRegAddr;
    log->register_count = request->usRegValueCount;
    log->timeout_ms = timeout_ms;
    log->received = 0;
    log->parts = 0;
    log->active = 1;
}

void modbus_log_received(modbus_log_t *log, const uint8_t *data, uint32_t len, uint8_t end) {
    uint32_t i;

    if (!log->active)
        return;
    for (i = 0; i < len && log->received + i < MODBUS_LOG_HEAD_SIZE; i++)
        log->head[log->received + i] = data[i];
    log->received += len;
    if (end)
        log->parts++;
}

void modbus_log_result(modbus_log_t *log, const modbus_frame_t *reply) {
    uint32_t skipped;

    log->active = 0;
    if (!log->device)
        return;
    if (report_fault(log, reply)) {
        log->period_failures++;
        log->device->failures_in_row++;
        return;
    }
    if (log->device->failures_in_row
        && log_limit_pass(&log->device->recovery_limit, now_ms(), &skipped))
        platform_log_i(LOG_TAG, "uart%d: прибор %u снова отвечает, перед этим ошибок подряд %lu",
                       log->port, log->address, (unsigned long)log->device->failures_in_row);
    log->device->failures_in_row = 0;
}

void modbus_log_rejected(modbus_log_t *log, const char *reason) {
    uint32_t skipped;

    if (log_limit_pass(&log->rejected_limit, now_ms(), &skipped))
        platform_log_w(LOG_TAG, "uart%d: запрос отклонён: %s, до этого пропущено %lu", log->port,
                       reason, (unsigned long)skipped);
}
