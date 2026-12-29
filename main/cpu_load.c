#include "cpu_load.h"

#include <string.h>

typedef struct {
    uint32_t id;
    uint32_t run_time_us;
} run_time_mark_t;

static platform_mutex_t lock;
static cpu_load_task_t loads[PLATFORM_TASKS_MAX];
static uint32_t loads_count;
static uint32_t sampled_at_ms;

static run_time_mark_t marks[PLATFORM_TASKS_MAX];
static uint32_t marks_count;
static uint32_t marked_at_us;

static uint32_t now_ms(void) {
    return platform_ticks_to_ms(platform_tick());
}

static uint32_t run_time_at_previous_sample(uint32_t id) {
    uint32_t i;

    for (i = 0; i < marks_count; i++) {
        if (marks[i].id == id)
            return marks[i].run_time_us;
    }
    return 0;
}

static uint32_t permille(uint32_t part_us, uint32_t whole_us) {
    uint64_t value = (uint64_t)part_us * CPU_LOAD_FULL_PERMILLE / whole_us;

    return (value > CPU_LOAD_FULL_PERMILLE) ? CPU_LOAD_FULL_PERMILLE
                                            : (uint32_t)value;
}

void cpu_load_init(void) {
    lock = platform_mutex_create();
    loads_count = 0;
    marks_count = 0;
    marked_at_us = 0;
}

void cpu_load_sample(void) {
    static platform_task_info_t tasks[PLATFORM_TASKS_MAX];
    uint32_t time_us;
    uint32_t elapsed_us;
    uint32_t count;
    uint32_t i;

    count = platform_task_list(tasks, PLATFORM_TASKS_MAX, &time_us);
    elapsed_us = time_us - marked_at_us;
    if (count == 0 || elapsed_us == 0)
        return;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    for (i = 0; i < count; i++) {
        memcpy(loads[i].name, tasks[i].name, sizeof(loads[i].name));
        loads[i].priority = tasks[i].priority;
        loads[i].min_free_stack = tasks[i].min_free_stack;
        loads[i].core_load_permille = permille(
            tasks[i].run_time_us - run_time_at_previous_sample(tasks[i].unique_id), elapsed_us);
    }
    loads_count = count;
    sampled_at_ms = now_ms();
    platform_mutex_give(lock);

    for (i = 0; i < count; i++) {
        marks[i].id = tasks[i].unique_id;
        marks[i].run_time_us = tasks[i].run_time_us;
    }
    marks_count = count;
    marked_at_us = time_us;
}

uint32_t cpu_load_get(cpu_load_task_t *out, uint32_t max, uint32_t *age_ms) {
    uint32_t count;

    platform_mutex_take(lock, PLATFORM_WAIT_FOREVER);
    count = (loads_count < max) ? loads_count : max;
    memcpy(out, loads, count * sizeof(*out));
    *age_ms = (loads_count > 0) ? now_ms() - sampled_at_ms : 0;
    platform_mutex_give(lock);
    return count;
}
