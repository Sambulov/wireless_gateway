extern "C" {
#include "cpu_load.h"
#include "health_log.h"
}
#include "system_stub.h"

#include "CppUTest/TestHarness.h"

#include <string.h>
#include <string>

TEST_GROUP(HealthLog) {
    uint32_t time_us = 0;

    void setup() {
        system_stub_reset();
        cpu_load_init();
        restarted("включение питания", 0, "");
        system_stub_log_clear();
    }
    void teardown() { system_stub_reset(); }

    void restarted(const char *reason, uint8_t is_failure, const char *task) {
        platform_restart_t restart = {};
        restart.reason = reason;
        restart.is_failure = is_failure;
        strcpy(restart.overflowed_task, task);
        system_stub_set_restart(&restart);
        health_log_restart_reason();
    }
    void check_stack(uint32_t free) {
        platform_task_info_t task = {};
        task.unique_id = 1;
        strcpy(task.name, "api_work");
        task.min_free_stack = free;
        system_stub_set_tasks(&task, 1, time_us += 1000);
        cpu_load_sample();
        health_log_low_stacks();
    }
};

TEST(HealthLog, NormalStart) {
    restarted("включение питания", 0, "");
    STRCMP_EQUAL("I запуск: включение питания\n", system_stub_log_text());
}

TEST(HealthLog, StartAfterFailure) {
    restarted("сторож задач", 1, "");
    STRCMP_EQUAL("W перезапуск после сбоя: сторож задач\n", system_stub_log_text());
}

TEST(HealthLog, StartAfterStackOverflowNamesTheTask) {
    restarted("авария программы (panic)", 1, "ws_cycle");
    STRCMP_EQUAL("W перезапуск после сбоя: переполнен стек задачи ws_cycle\n", system_stub_log_text());
}

TEST(HealthLog, LowStackLoggedOnlyWhenItGetsWorse) {
    check_stack(HEALTH_LOG_MIN_STACK);
    STRCMP_EQUAL("", system_stub_log_text());
    check_stack(HEALTH_LOG_MIN_STACK - 1);
    check_stack(HEALTH_LOG_MIN_STACK - 1);
    STRCMP_EQUAL("W у задачи api_work почти кончился стек: оставалось 399 Б\n", system_stub_log_text());
    system_stub_log_clear();
    check_stack(100);
    STRCMP_EQUAL("W у задачи api_work почти кончился стек: оставалось 100 Б\n", system_stub_log_text());
}

TEST(HealthLog, RestartTextForPage) {
    char text[HEALTH_RESTART_TEXT_SIZE];
    LONGS_EQUAL(0, health_restart_text(text, sizeof(text)));
    STRCMP_EQUAL("включение питания", text);
    restarted("сторож задач", 1, "");
    LONGS_EQUAL(1, health_restart_text(text, sizeof(text)));
    STRCMP_EQUAL("сторож задач", text);
}

TEST(HealthLog, LongestTaskNameFitsRestartText) {
    char text[HEALTH_RESTART_TEXT_SIZE];
    std::string task(PLATFORM_TASK_NAME_SIZE - 1, 'x');
    restarted("авария программы (panic)", 1, task.c_str());
    LONGS_EQUAL(1, health_restart_text(text, sizeof(text)));
    STRCMP_EQUAL(("переполнен стек задачи " + task).c_str(), text);
}
