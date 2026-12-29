#pragma once

#ifndef APIH_HOST_TEST
#include "esp_log.h"
#endif
#include "platform.h"

/* LOGI и LOGD идут только в logger (страница log.html): консоль синхронная и
 * тормозит пишущую задачу. Предупреждения и ошибки (ESP_LOGW/ESP_LOGE) видны и
 * в консоли, и в журнале. */
#define LOGI(tag, fmt, ...) platform_log_only_to_sink('I', tag, fmt, ##__VA_ARGS__)
#define LOGD(tag, fmt, ...) platform_log_only_to_sink('D', tag, fmt, ##__VA_ARGS__)

#ifndef GW_LOG_HTTP_DATA
#define GW_LOG_HTTP_DATA 0
#endif
