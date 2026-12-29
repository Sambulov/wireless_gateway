#pragma once

#include <stdint.h>

#include "CodeLib.h"
#include "log_limit.h"

#define MODBUS_LOG_SUMMARY_MS 60000
#define MODBUS_LOG_HEAD_SIZE  12
#define MODBUS_LOG_DEVICES    8

typedef enum {
    MODBUS_FAULT_NOT_SENT,
    MODBUS_FAULT_SILENCE,
    MODBUS_FAULT_BROKEN_REPLY,
    MODBUS_FAULT_FOREIGN_REPLY,
    MODBUS_FAULT_DEVICE_REFUSAL,
    MODBUS_FAULT_COUNT,
} modbus_fault_t;

typedef struct {
    uint8_t used;
    uint8_t address;
    uint32_t failures_in_row;
    log_limit_t limits[MODBUS_FAULT_COUNT];
    log_limit_t recovery_limit;
} modbus_log_device_t;

typedef struct {
    int port;
    uint8_t active;
    uint8_t address;
    uint8_t function;
    uint16_t register_address;
    uint16_t register_count;
    uint16_t timeout_ms;
    uint8_t head[MODBUS_LOG_HEAD_SIZE];
    uint32_t received;
    uint32_t parts;
    uint32_t period_started_ms;
    uint32_t period_requests;
    uint32_t period_failures;
    log_limit_t rejected_limit;
    log_limit_t crowded_limit;
    uint8_t is_crowded;
    modbus_log_device_t *device;
    modbus_log_device_t devices[MODBUS_LOG_DEVICES];
} modbus_log_t;

void modbus_log_init(modbus_log_t *log, int port);
void modbus_log_request(modbus_log_t *log, const modbus_frame_t *request, uint16_t timeout_ms);
void modbus_log_received(modbus_log_t *log, const uint8_t *data, uint32_t len, uint8_t end);
void modbus_log_result(modbus_log_t *log, const modbus_frame_t *reply);
void modbus_log_rejected(modbus_log_t *log, const char *reason);
