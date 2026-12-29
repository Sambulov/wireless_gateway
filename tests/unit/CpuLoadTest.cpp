extern "C" {
#include "cpu_load.h"
}
#include "system_stub.h"

#include "CppUTest/TestHarness.h"

#include <stdio.h>
#include <string.h>

static platform_task_info_t task(uint32_t id, const char *name, uint32_t run_time_us,
                                 uint32_t priority = 5, uint32_t min_free_stack = 1000)
{
    platform_task_info_t t = {};
    t.unique_id = id;
    snprintf(t.name, sizeof(t.name), "%s", name);
    t.run_time_us = run_time_us;
    t.priority = priority;
    t.min_free_stack = min_free_stack;
    return t;
}

TEST_GROUP(CpuLoad) {
    cpu_load_task_t out[PLATFORM_TASKS_MAX + 1];
    uint32_t age;

    void setup() {
        system_stub_reset();
        cpu_load_init();
        memset(out, 0xAA, sizeof(out));
        age = 77;
    }
    void teardown() { system_stub_reset(); }

    template <uint32_t N>
    void sample(uint32_t time_us, const platform_task_info_t (&tasks)[N]) {
        system_stub_set_tasks(tasks, N, time_us);
        cpu_load_sample();
    }
    uint32_t get(uint32_t max = PLATFORM_TASKS_MAX) { return cpu_load_get(out, max, &age); }
};

TEST(CpuLoad, NothingBeforeFirstSample) {
    system_stub_set_time(500);
    LONGS_EQUAL(0, get());
    LONGS_EQUAL(0, age);
}

TEST(CpuLoad, LoadIsShareOfIntervalNotOfUptime) {
    sample(1000000, {task(1, "IDLE0", 900000, 0, 700), task(2, "api_work", 100000)});
    sample(6000000, {task(1, "IDLE0", 5650000, 0, 700), task(2, "api_work", 350000)});

    LONGS_EQUAL(2, get());
    STRCMP_EQUAL("IDLE0", out[0].name);
    LONGS_EQUAL(0, out[0].priority);
    LONGS_EQUAL(700, out[0].min_free_stack);
    LONGS_EQUAL(950, out[0].core_load_permille);
    STRCMP_EQUAL("api_work", out[1].name);
    LONGS_EQUAL(5, out[1].priority);
    LONGS_EQUAL(1000, out[1].min_free_stack);
    LONGS_EQUAL(50, out[1].core_load_permille);
}

TEST(CpuLoad, FirstSampleCoversTimeSinceBoot) {
    sample(2000000, {task(1, "a", 500000)});
    LONGS_EQUAL(1, get());
    LONGS_EQUAL(250, out[0].core_load_permille);
}

TEST(CpuLoad, CountersWrapAround) {
    sample(0xFFFFFF00u, {task(1, "a", 0xFFFFFFF0u)});
    sample(0xFFFFFF00u + 1000, {task(1, "a", 0xFFFFFFF0u + 250)});
    get();
    LONGS_EQUAL(250, out[0].core_load_permille);
}

TEST(CpuLoad, TasksMatchedByIdNotByPlaceOrName) {
    sample(1000, {task(1, "x", 100), task(2, "x", 800)});
    sample(2000, {task(2, "x", 900), task(1, "x", 400)});
    get();
    LONGS_EQUAL(100, out[0].core_load_permille);
    LONGS_EQUAL(300, out[1].core_load_permille);
}

TEST(CpuLoad, NewTaskCountedFromItsStartAndDeletedOneGone) {
    sample(1000, {task(1, "old", 500), task(2, "keep", 100)});
    sample(2000, {task(2, "keep", 200), task(3, "new", 400)});
    LONGS_EQUAL(2, get());
    STRCMP_EQUAL("keep", out[0].name);
    LONGS_EQUAL(100, out[0].core_load_permille);
    STRCMP_EQUAL("new", out[1].name);
    LONGS_EQUAL(400, out[1].core_load_permille);
}

TEST(CpuLoad, LoadIsLimitedToWholeCore) {
    sample(1000, {task(1, "full", 0), task(2, "over", 0), task(3, "none", 5)});
    sample(2000, {task(1, "full", 1000), task(2, "over", 1007), task(3, "none", 5)});
    get();
    LONGS_EQUAL(1000, out[0].core_load_permille);
    LONGS_EQUAL(1000, out[1].core_load_permille);
    LONGS_EQUAL(0, out[2].core_load_permille);
}

TEST(CpuLoad, LongestIntervalDoesNotOverflow) {
    sample(0xFFFFFFFFu, {task(1, "a", 0xFFFFFFFFu)});
    get();
    LONGS_EQUAL(1000, out[0].core_load_permille);
}

TEST(CpuLoad, FailedSnapshotKeepsPreviousResult) {
    platform_task_info_t none[1];
    sample(1000, {task(1, "a", 500)});
    system_stub_set_tasks(none, 0, 2000);
    cpu_load_sample();
    LONGS_EQUAL(1, get());
    LONGS_EQUAL(500, out[0].core_load_permille);
}

TEST(CpuLoad, ZeroIntervalKeepsPreviousResult) {
    sample(1000, {task(1, "a", 500)});
    sample(1000, {task(1, "a", 500)});
    get();
    LONGS_EQUAL(500, out[0].core_load_permille);
}

TEST(CpuLoad, AgeGrowsUntilNextSample) {
    system_stub_set_time(100);
    sample(1000, {task(1, "a", 1)});
    system_stub_advance_time(4200);
    get();
    LONGS_EQUAL(4200, age);
    sample(2000, {task(1, "a", 1)});
    get();
    LONGS_EQUAL(0, age);
}

TEST(CpuLoad, OutputLimitedToMax) {
    platform_task_info_t all[PLATFORM_TASKS_MAX];
    for (uint32_t i = 0; i < PLATFORM_TASKS_MAX; i++) all[i] = task(i + 1, "t", i);
    system_stub_set_tasks(all, PLATFORM_TASKS_MAX, 1000);
    cpu_load_sample();
    LONGS_EQUAL(PLATFORM_TASKS_MAX, get());
    LONGS_EQUAL(PLATFORM_TASKS_MAX - 1, out[PLATFORM_TASKS_MAX - 1].core_load_permille);

    memset(out, 0xAA, sizeof(out));
    LONGS_EQUAL(1, get(1));
    LONGS_EQUAL(0xAAAAAAAAu, out[1].priority);
    LONGS_EQUAL(0, get(0));
}
