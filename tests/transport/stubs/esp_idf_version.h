#pragma once
/* Прошивка собирается с v6.0: рукопожатие приходит через post_handshake. */

#define ESP_IDF_VERSION_VAL(major, minor, patch) (((major) << 16) | ((minor) << 8) | (patch))
#define ESP_IDF_VERSION ESP_IDF_VERSION_VAL(6, 0, 0)
