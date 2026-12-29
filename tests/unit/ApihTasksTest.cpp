extern "C" {
#include "apih_sys_internal.h"
#include "cpu_load.h"
}
#include "system_stub.h"
#include "transport_stub.h"

#include "CppUTest/TestHarness.h"

#include <string.h>
#include <string>

TEST_GROUP(ApihTasks) {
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
        cpu_load_init();
        LONGS_EQUAL(ESP_OK, apih_tasks_run(&app));
    }
    void teardown() {
        ws_transport_stub_reset();
        api_deinit(api);
        system_stub_reset();
    }

    std::string call() {
        const char *frame = "{\"FID\":\"sys.tasks\",\"SID\":7,\"ARG\":{}}";
        ws_transport_stub_frame(conn, WS_STUB_FRAME_TEXT, frame, strlen(frame), 1);
        api_worker(api);
        return ws_transport_stub_last_sent(conn);
    }
};

#define RESPONSE(arg) "{\"FID\":\"sys.tasks\",\"SID\":\"0x00000007\",\"ARG\":" arg "}"

TEST(ApihTasks, EmptyListBeforeFirstSample) {
    STRCMP_EQUAL(RESPONSE("{\"STA\":\"0x00000000\",\"AGE_MS\":0,\"TASKS\":[]}"), call().c_str());
}

TEST(ApihTasks, ReportsEveryTask) {
    platform_task_info_t tasks[] = {
        {1, "IDLE0", 0, 950, 700},
        {2, "a\"b", 7, 50, 4294967295u},
    };
    system_stub_set_tasks(tasks, 2, 1000);
    cpu_load_sample();
    system_stub_advance_time(1500);

    STRCMP_EQUAL(RESPONSE("{\"STA\":\"0x00000000\",\"AGE_MS\":1500,\"TASKS\":["
                          "{\"NAME\":\"IDLE0\",\"PRIO\":0,\"LOAD\":950,\"STACK\":700},"
                          "{\"NAME\":\"a\\\"b\",\"PRIO\":7,\"LOAD\":50,\"STACK\":4294967295}]}"),
                 call().c_str());
}

TEST(ApihTasks, LargestListFitsResponse) {
    platform_task_info_t tasks[PLATFORM_TASKS_MAX];
    for (uint32_t i = 0; i < PLATFORM_TASKS_MAX; i++)
        tasks[i] = {i + 1, "\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01",
                    4294967295u, 1000, 4294967295u};
    system_stub_set_tasks(tasks, PLATFORM_TASKS_MAX, 1000);
    cpu_load_sample();
    STRCMP_CONTAINS("\"STA\":\"0x00000000\"", call().c_str());
}
