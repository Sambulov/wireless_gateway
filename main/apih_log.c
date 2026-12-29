#include "apih_sys_internal.h"
#include "log_buffer.h"

#include "Converters/Base64Encoding.h"

#define LOG_CHUNK      LOG_BUFFER_FLUSH_THRESHOLD
#define LOG_CHUNK_B64  (LOG_CHUNK * 4 / 3 + 4)

static uint8_t send_log_chunk(void *call, uint32_t *position) {
    static char chunk[LOG_CHUNK];
    static char chunk_b64[LOG_CHUNK_B64 + 1];
    uint32_t next = *position;
    uint32_t lost;
    uint32_t len;
    int32_t b64_len;

    len = log_buffer_read(&next, chunk, sizeof(chunk), &lost);
    b64_len = base64_encode((uint8_t *)chunk_b64, LOG_CHUNK_B64, (const uint8_t *)chunk, len);
    if (b64_len < 0)
        return HDL_FALSE;
    chunk_b64[b64_len] = '\0';

    resp_begin();
    gw_jsonw_uint(&sys_w, "LOST", lost);
    gw_jsonw_str(&sys_w, "LOG", chunk_b64);
    len = (uint32_t)gw_jsonw_finish(&sys_w);
    if (!len || !api_call_send_arg(call, sys_w.buf, len))
        return HDL_FALSE;
    *position = next;
    return HDL_TRUE;
}

static uint8_t sys_log_handler(void *call, void **context, uint8_t *data, uint32_t data_len) {
    uint32_t position = (uint32_t)(uintptr_t)*context;

    if (!call)
        return HDL_FALSE;
    if (data && !data_len) {
        api_call_send_status(call, API_CALL_STATUS_COMPLETE);
        return HDL_FALSE;
    }
    if (data) {
        api_call_send_status(call, API_CALL_STATUS_EXECUTING);
        position = log_buffer_oldest_position();
    } else if (log_buffer_should_flush(position)) {
        send_log_chunk(call, &position);
    }
    *context = (void *)(uintptr_t)position;
    return HDL_TRUE;
}

esp_err_t apih_log_run(app_context_t *app) {
    uint8_t ok;

    ok = register_service(app->api_ap, sys_log_handler, ESP_WS_API_SYS_LOG, NULL);
    if (app->api_sta != NULL)
        ok &= register_service(app->api_sta, sys_log_handler, ESP_WS_API_SYS_LOG, NULL);
    return ok ? ESP_OK : ESP_FAIL;
}
