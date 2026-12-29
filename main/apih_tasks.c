#include "apih_sys_internal.h"
#include "cpu_load.h"

static uint8_t sys_tasks_handler(void *call, void **context, uint8_t *data, uint32_t data_len)
{
    static cpu_load_task_t tasks[PLATFORM_TASKS_MAX];
    uint32_t age_ms;
    uint32_t count;
    uint32_t i;

    (void)context;
    (void)data;
    (void)data_len;
    if (!call)
        return HDL_FALSE;

    count = cpu_load_get(tasks, PLATFORM_TASKS_MAX, &age_ms);
    resp_begin();
    resp_ok();
    gw_jsonw_uint(&sys_w, "AGE_MS", age_ms);
    gw_jsonw_arr(&sys_w, "TASKS");
    for (i = 0; i < count; i++) {
        gw_jsonw_obj(&sys_w, NULL);
        gw_jsonw_str(&sys_w, "NAME", tasks[i].name);
        gw_jsonw_uint(&sys_w, "PRIO", tasks[i].priority);
        gw_jsonw_uint(&sys_w, "LOAD", tasks[i].core_load_permille);
        gw_jsonw_uint(&sys_w, "STACK", tasks[i].min_free_stack);
        gw_jsonw_end(&sys_w);
    }
    gw_jsonw_end(&sys_w);
    send_response(call);
    return HDL_FALSE;
}

esp_err_t apih_tasks_run(app_context_t *app)
{
    uint8_t ok;

    ok = register_service(app->api_ap, sys_tasks_handler, ESP_WS_API_SYS_TASKS, NULL);
    if (app->api_sta != NULL)
        ok &= register_service(app->api_sta, sys_tasks_handler, ESP_WS_API_SYS_TASKS, NULL);
    return ok ? ESP_OK : ESP_FAIL;
}
