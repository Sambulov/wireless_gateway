extern "C" {
#include "apih_sys_internal.h"
#include "log_buffer.h"
}
#include "system_stub.h"
#include "transport_stub.h"

#include "CppUTest/TestHarness.h"

#include <string.h>
#include <string>

#define FRAME(body) "{\"FID\":\"sys.log\",\"SID\":\"0x00000007\"," body "}"
#define LOG_FRAME(lost, b64) FRAME("\"ARG\":{\"LOST\":" lost ",\"LOG\":\"" b64 "\"}")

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
        log_buffer_init();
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
    std::string sent_after(uint32_t ms) {
        system_stub_advance_time(ms);
        api_worker(api);
        const char *last = ws_transport_stub_last_sent(conn);
        return last ? last : "";
    }
};

TEST(ApihLog, HistoryThenNewLinesAfterQuiet) {
    log_buffer_write("old\n", 4);
    subscribe();
    CHECK(sent_after(0) == FRAME("\"STA\":\"0x00000001\""));
    CHECK(sent_after(LOG_BUFFER_FLUSH_QUIET_MS) == LOG_FRAME("0", "b2xkCg=="));

    log_buffer_write("new", 3);
    CHECK(sent_after(API_PULSE_INTERVAL_MS) == LOG_FRAME("0", "b2xkCg=="));
    CHECK(sent_after(LOG_BUFFER_FLUSH_QUIET_MS) == LOG_FRAME("0", "bmV3"));
}

TEST(ApihLog, ThresholdSendsWithoutWaiting) {
    subscribe();
    const std::string text(LOG_BUFFER_FLUSH_THRESHOLD, 'A');
    std::string b64;
    for (size_t i = 0; i < text.size() / 3; i++) b64 += "QUFB";
    log_buffer_write(text.data(), text.size());
    CHECK(sent_after(API_PULSE_INTERVAL_MS)
          == "{\"FID\":\"sys.log\",\"SID\":\"0x00000007\",\"ARG\":{\"LOST\":0,\"LOG\":\"" + b64 + "\"}}");
}

TEST(ApihLog, UnsubscribeStopsFrames) {
    subscribe();
    client_sends("{\"FID\":\"sys.log\",\"SID\":7}");
    const std::string done = FRAME("\"STA\":\"0x00000000\"");
    CHECK(sent_after(0) == done);
    log_buffer_write("x", 1);
    CHECK(sent_after(LOG_BUFFER_FLUSH_QUIET_MS) == done);
}
