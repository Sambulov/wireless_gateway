#pragma once
/* Поддельная сеть под настоящим ws_transport.c: веб-сервер, httpd, сокеты и
 * задачи. Тест играет роль клиента: подключается, шлёт кадры, решает, сколько
 * байт примет его сокет, и рвёт связь.
 *
 * Всё идёт в одном потоке и в заданном порядке, поэтому прогон повторяем. Гонки
 * между задачами такой тест не ловит. */

#include <stddef.h>
#include <stdint.h>

#include "esp_http_server.h"
#include "web_server.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct net_client net_client_t;

/* Веб-сервер интерфейса GW_IFACE_AP или GW_IFACE_STA. */
web_server_t *net_server(uint32_t iface);

/* Подключиться и пройти рукопожатие. Отказал ли транспорт, видно по net_open. */
net_client_t *net_connect(web_server_t *srv);
int           net_open(const net_client_t *c);
int           net_fd(const net_client_t *c);

/* То же с заданного адреса (порядок байт узла) и порта клиента. */
net_client_t *net_connect_from(web_server_t *srv, uint32_t ip, uint16_t port);

/* То же с адреса IPv6. */
net_client_t *net_connect_from6(web_server_t *srv, const uint8_t ip[16], uint16_t port);

/* Прислать один кадр WebSocket: байты встают в поток сокета, httpd разбирает его,
 * пока в нём что-то есть. Непрочитанное тело станет началом следующего кадра. */
void net_frame(net_client_t *c, httpd_ws_type_t type, const void *data, size_t len, int final);
/* Маска, которой клиент закрывает тело каждого кадра. */
extern const uint8_t net_mask[4];
/* Обрыв: httpd узнал, что сокета больше нет. */
void net_drop(net_client_t *c);
/* Первая половина обрыва: сокет закрыт и номер свободен, а free_ctx ещё не зван.
 * Вторая — net_drop. */
void net_close_socket(net_client_t *c);
/* Пропал линк: сообщает учёт соединений (net_link). */
void net_link_down(net_client_t *c);
/* У следующего клиента линк пропадёт сразу после того, как транспорт на него подпишется. */
void net_link_down_on_subscribe(void);

/* Сколько ещё байт примет сокет клиента (по умолчанию — без предела). */
#define NET_WINDOW_UNLIMITED (-1)
void net_window(net_client_t *c, int bytes);
/* Сколько байт сокет берёт за одну запись: место в нём освобождается между
 * двумя записями одного такта. */
void net_chunk(net_client_t *c, int bytes);
/* Медленный канал: перед каждым проходом задач в сокете освобождается столько байт. */
void net_rate(net_client_t *c, int bytes);
/* Запись клиенту возвращает ошибку сокета (клиент прислал RST). */
void net_break_writes(net_client_t *c);

/* Всё, что транспорт записал клиенту. */
const uint8_t *net_wire(const net_client_t *c, size_t *len);

/* Один проход задач транспорта и 2 мс времени. */
void net_tick(void);
void net_advance(uint32_t ms);

/* httpd не принимает просьбы закрыть сессию (его очередь работ полна). */
void net_refuse_close_requests(int on);
/* httpd просьбы принимает, но пока занят и не исполняет. */
void net_hold_close_requests(int on);
/* Сколько просьб закрыть этого клиента httpd принял. */
int  net_close_requests(const net_client_t *c);

/* Один раз вызвать fn посреди следующей сверки адреса клиента: на приборе getpeername
 * отдаёт процессор, и другая задача успевает поработать с тем же соединением. */
void net_during_peer_check(void (*fn)(void *ctx), void *ctx);

/* Транспорту не хватит памяти: nth-е выделение, считая с единицы, вернёт NULL. */
void net_fail_alloc(int nth);

/* Сколько замков сейчас не в порядке — взято или отдано лишний раз. Между
 * вызовами транспорта должно быть ноль. */
int  net_locks_held(void);

/* Забыть клиентов и серверы. Транспорты к этому моменту уже погашены. */
void net_reset(void);

#ifdef __cplusplus
}
#endif
