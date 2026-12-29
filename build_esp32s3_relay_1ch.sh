#!/usr/bin/env bash
# Waveshare ESP32-S3-Relay-1CH. Без аргументов — сборка, иначе аргументы уходят
# в idf.py: ./build_esp32s3_relay_1ch.sh -p /dev/ttyACM0 flash monitor
set -e

cd "$(dirname "$0")"
BUILD_DIR=build_esp32s3_relay_1ch

# sdkconfig собирается из defaults заново, как в build_esp.sh, но лежит в своём
# каталоге: корневой принадлежит сборке для ESP32.
rm -f "$BUILD_DIR/sdkconfig"
idf.py -B "$BUILD_DIR" \
    -D IDF_TARGET=esp32s3 \
    -D SDKCONFIG="$BUILD_DIR/sdkconfig" \
    -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.esp32s3_relay_1ch" \
    "${@:-build}"
