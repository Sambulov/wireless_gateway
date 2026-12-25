# Транспорт WebSocket без шлюза

    make run
    make run_few_conns    # соединений у транспорта меньше, чем сокетов у порта

Настоящие `main/ws_transport.c`, `ws_out.c` и `ws_msg.c`. Снизу вместо httpd,
сокетов и FreeRTOS — `stubs/net_stub.c`, сверху вместо API_core — эхо из теста.
Исходники `api/` в сборку не входят.

Тест играет роль клиента: `net_connect`, `net_frame`, `net_window` (сколько байт
примет сокет), `net_chunk` (сколько за одну запись), `net_drop`. Такт транспорта — `net_tick`.

Чего здесь нет: гонок между задачами (всё идёт в одном потоке), настоящего
httpd и Wi-Fi. Это проверяют на приборе — `tests/integrational/`.
