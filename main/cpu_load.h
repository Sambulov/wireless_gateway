#pragma once

#include <stdint.h>

#include "platform.h"

#define CPU_LOAD_FULL_PERMILLE 1000

typedef struct {
    char name[PLATFORM_TASK_NAME_SIZE];
    uint32_t priority;
    uint32_t min_free_stack;
    uint32_t core_load_permille;
} cpu_load_task_t;

void cpu_load_init(void);

void cpu_load_sample(void);

uint32_t cpu_load_get(cpu_load_task_t *out, uint32_t max, uint32_t *age_ms);
