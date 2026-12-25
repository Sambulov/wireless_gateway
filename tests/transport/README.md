# Транспорт WebSocket без шлюза

    make run
    make run_few_conns    # соединений у транспорта меньше, чем сокетов у порта

Настоящие `main/ws_transport.c`, `ws_out.c` и `ws_msg.c`. Снизу вместо httpd,
сокетов и FreeRTOS — `stubs/net_stub.c`, сверху вместо API_core — эхо из теста.
Исходники `api/` в сборку не входят.

Тест играет роль клиента: подключается, шлёт кадры, решает, сколько байт примет
сокет, рвёт связь (`stubs/net_stub.h`). Такт транспорта — `net_tick`.

Чего здесь нет:

- гонок между задачами и порядка взятия замков: всё идёт в одном потоке. Известную
  гонку можно разыграть по шагам: `net_during_peer_check`;
- режимов `begin_send` с выдачей буфера и `break_sending`: ими никто не пользуется;
- настоящего httpd и Wi-Fi: их проверяют на приборе, `tests/integrational/`.

Нужны submodule `CodeLibrary/CL` и собранный CppUTest
(`tests/cpputest/build_host/install`), как и для `tests/unit`.
