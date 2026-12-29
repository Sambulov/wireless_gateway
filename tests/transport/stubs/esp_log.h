#pragma once
/* Логи в тестах молчат, но формат и аргументы компилятор проверяет. */

#include <stdio.h>

#define ESP_LOG_STUB(tag, fmt, ...) \
    do { if (0) printf("%s " fmt, (tag), ##__VA_ARGS__); } while (0)

#define ESP_LOGE ESP_LOG_STUB
#define ESP_LOGW ESP_LOG_STUB
#define ESP_LOGI ESP_LOG_STUB
#define ESP_LOGD ESP_LOG_STUB
