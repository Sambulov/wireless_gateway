#pragma once
/* Тень esp_http_server.h: только то, что видят web_server.h и ws_transport.c.
 * Значения и смысл полей — как в ESP-IDF v6. */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum { HTTP_GET = 1 } httpd_method_t;

typedef void (*httpd_free_ctx_fn_t)(void *ctx);

typedef struct httpd_req {
    int method;
    void *aux;                      /* здесь: клиент поддельной сети */
    void *user_ctx;
    void *sess_ctx;
    httpd_free_ctx_fn_t free_ctx;
} httpd_req_t;

typedef struct httpd_uri httpd_uri_t;

typedef enum {
    HTTPD_WS_TYPE_CONTINUE = 0x0,
    HTTPD_WS_TYPE_TEXT     = 0x1,
    HTTPD_WS_TYPE_BINARY   = 0x2,
    HTTPD_WS_TYPE_CLOSE    = 0x8,
    HTTPD_WS_TYPE_PING     = 0x9,
    HTTPD_WS_TYPE_PONG     = 0xA,
} httpd_ws_type_t;

typedef struct httpd_ws_frame {
    bool final;
    bool fragmented;
    httpd_ws_type_t type;
    uint8_t *payload;
    size_t len;
    size_t left_len;
} httpd_ws_frame_t;

typedef void (*transfer_complete_cb)(esp_err_t err, int socket, void *arg);

int       httpd_req_to_sockfd(httpd_req_t *req);
/* max_len == 0 — только заголовок (длина в frame->len), иначе тело в payload. */
esp_err_t httpd_ws_recv_frame(httpd_req_t *req, httpd_ws_frame_t *frame, size_t max_len);

#ifdef __cplusplus
}
#endif
