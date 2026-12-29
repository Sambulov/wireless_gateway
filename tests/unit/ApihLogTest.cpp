extern "C" {
#include "apih_sys_internal.h"
#include "log_buffer.h"
#include "logger.h"
}
#include "system_stub.h"
#include "transport_stub.h"

#include "CppUTest/TestHarness.h"

#include <string.h>
#include <string>

#define STATUS(sta) "{\"FID\":\"sys.log\",\"SID\":\"0x00000007\",\"STA\":\"" sta "\"}"
#define ARG(pos, b64) "{\"ARG\":{\"POS\":" pos ",\"LOG\":\"" b64 "\"}"
#define HISTORY(pos, b64) ARG(pos, b64) ",\"FID\":\"sys.log\",\"SID\":\"0x00000007\"}"
#define NEW_LINES(pos, b64) ARG(pos, b64) ",\"FID\":\"sys.log\"}"

TEST_GROUP(ApihLog) {
    app_context_t app;
    api_t *api;
    ws_transport_stub_conn_t *conn;

    void setup() {
        memset(&app, 0, sizeof(app));
        system_stub_reset();
        ws_transport_stub_reset();
        api = ws_transport_stub_init();
        conn = ws_transport_stub_connect(1);
        app.api_ap = api;
        apih_sys_common_init(&app);
        logger_init();
        LONGS_EQUAL(ESP_OK, apih_log_run(&app));
    }
    void teardown() {
        ws_transport_stub_reset();
        api_deinit(api);
        system_stub_reset();
    }

    void client_sends(const char *frame) {
        ws_transport_stub_frame(conn, WS_STUB_FRAME_TEXT, frame, strlen(frame), 1);
        api_worker(api);
    }
    void subscribe() { client_sends("{\"FID\":\"sys.log\",\"SID\":7,\"ARG\":{}}"); }
    std::string last_sent() {
        const char *last = ws_transport_stub_last_sent(conn);
        return last ? last : "";
    }
    void log(const std::string &text) { logger_write(text.data(), (uint32_t)text.size()); }
};

TEST(ApihLog, HistoryThenNewLines) {
    log("old\n");
    logger_step();
    subscribe();
    CHECK(last_sent() == HISTORY("0", "b2xkCg=="));
    log("new");
    logger_step();
    CHECK(last_sent() == NEW_LINES("4", "bmV3"));
}

TEST(ApihLog, EmptyHistory) {
    subscribe();
    CHECK(last_sent() == HISTORY("0", ""));
}

TEST(ApihLog, FullHistoryInParts) {
    const uint32_t part = 4096;
    std::string b64;
    log("lost!");
    log(std::string(LOG_BUFFER_SIZE, 'A'));
    ws_transport_stub_set_deferred(conn, 1);
    subscribe();
    for (uint32_t i = 0; i < part / 3; i++) b64 += "QUFB";
    for (uint32_t i = 0; i < LOG_BUFFER_SIZE / part; i++) {
        const char *more = (i + 1 < LOG_BUFFER_SIZE / part) ? ",\"MORE\":1" : "";
        if (i) {
            system_stub_advance_time(1000);
            api_worker(api);
        }
        ws_transport_stub_complete_pending(conn, TRANSPORT_OK);
        CHECK(last_sent()
              == "{\"ARG\":{\"POS\":" + std::to_string(5 + i * part) + ",\"LOG\":\"" + b64
              + "QQ==\"" + more + "},\"FID\":\"sys.log\",\"SID\":\"0x00000007\"}");
    }
    ws_transport_stub_complete_pending(conn, TRANSPORT_OK);
    LONGS_EQUAL(0, ws_transport_stub_pending_count(conn));
}

TEST(ApihLog, HistoryWaitsForRoomInQueue) {
    log("old\n");
    ws_transport_stub_set_deferred(conn, 1);
    for (int i = 0; i < 8; i++) client_sends("{\"FID\":\"no.such\",\"SID\":1,\"ARG\":{}}");
    subscribe();
    for (int i = 0; i < 8; i++) ws_transport_stub_complete_pending(conn, TRANSPORT_OK);
    LONGS_EQUAL(0, ws_transport_stub_pending_count(conn));
    system_stub_advance_time(1000);
    api_worker(api);
    CHECK(last_sent() == HISTORY("0", "b2xkCg=="));
    ws_transport_stub_complete_pending(conn, TRANSPORT_OK);
    system_stub_advance_time(1000);
    api_worker(api);
    LONGS_EQUAL(0, ws_transport_stub_pending_count(conn));
}

TEST(ApihLog, UnsubscribeStopsFrames) {
    subscribe();
    client_sends("{\"FID\":\"sys.log\",\"SID\":7}");
    CHECK(last_sent() == STATUS("0x00000000"));
    log("x");
    logger_step();
    CHECK(last_sent() == STATUS("0x00000000"));
}
