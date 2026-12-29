#include "apih_sys_internal.h"
#include "log_buffer.h"
#include "logger.h"

#include <stdio.h>
#include <stdlib.h>

#include "Converters/Base64Encoding.h"

#define LOG_ARG_OVERHEAD 48
#define HISTORY_CHUNK_SIZE 4096
#define BASE64_SIZE(len) (((len) + 2) / 3 * 4 + 1)

static char *build_log_response(uint32_t position, const char *text, uint32_t len,
                                uint8_t has_more, uint32_t *arg_len) {
    uint32_t b64_size = BASE64_SIZE(len);
    char *arg = api_call_begin_response(LOG_ARG_OVERHEAD + b64_size);
    int32_t b64_len = 0;
    int n;

    if (!arg)
        return NULL;
    n = sprintf(arg, "{\"POS\":%lu,\"LOG\":\"", (unsigned long)position);
    if (len)
        b64_len = base64_encode((uint8_t *)arg + n, b64_size, (const uint8_t *)text, len);
    if (b64_len < 0) {
        api_call_cancel_response(arg);
        return NULL;
    }
    n += b64_len;
    n += sprintf(arg + n, has_more ? "\",\"MORE\":1}" : "\"}");
    *arg_len = (uint32_t)n;
    return arg;
}

static void send_to_subscribers(void *ctx, uint32_t position, const char *text, uint32_t len) {
    uint32_t arg_len;
    char *arg = build_log_response(position, text, len, 0, &arg_len);

    if (arg)
        api_call_group_response(ctx, ESP_WS_API_SYS_LOG, arg, arg_len);
}

static void *history_from(uint32_t position) {
    return (void *)((uintptr_t)position + 1);
}

static void send_history_part(void *call, void **context) {
    uint32_t position = (uint32_t)((uintptr_t)*context - 1);
    uint32_t end = log_buffer_end();
    char *text = malloc(HISTORY_CHUNK_SIZE);
    uint32_t arg_len;
    uint32_t len;
    char *arg;

    if (!text)
        return;
    len = log_buffer_read(&position, text, HISTORY_CHUNK_SIZE);
    arg = build_log_response(position - len, text, len, position < end, &arg_len);
    free(text);
    if (arg && api_call_send_response(call, arg, arg_len))
        *context = position < end ? history_from(position) : NULL;
}

static uint8_t sys_log_handler(void *call, void **context, uint8_t *data, uint32_t data_len) {
    if (!call)
        return HDL_FALSE;
    if (data && !data_len) {
        api_call_send_status(call, API_CALL_STATUS_COMPLETE);
        return HDL_FALSE;
    }
    if (data) {
        api_call_send_status(call, API_CALL_STATUS_EXECUTING);
        *context = history_from(0);
    }
    if (*context)
        send_history_part(call, context);
    return HDL_TRUE;
}

static uint8_t register_log(api_t *api) {
    return register_service(api, sys_log_handler, ESP_WS_API_SYS_LOG, NULL)
           && logger_add_output(send_to_subscribers, api);
}

esp_err_t apih_log_run(app_context_t *app) {
    uint8_t ok;

    ok = register_log(app->api_ap);
    if (app->api_sta != NULL)
        ok &= register_log(app->api_sta);
    return ok ? ESP_OK : ESP_FAIL;
}
