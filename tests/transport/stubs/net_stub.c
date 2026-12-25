#include "net_stub.h"

#include <setjmp.h>
#include <stdlib.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "CodeLib.h"
#include "connection.h"
#include "net_iface.h"
#include "platform.h"

#define NET_CLIENTS_MAX 64
#define NET_FD_BASE     50
#define NET_TASKS_MAX   4

struct web_server {
    uint32_t iface;
    web_ws_callbacks_t cb;
    void *cb_ctx;
};

struct net_client {
    web_server_t *srv;
    int fd;
    int open;
    int close_asked;                /* сколько просьб принято */
    uint8_t ip[16];
    uint16_t port;
    int window;
    int chunk;
    int broken;
    int rate;                       /* 0 — окном управляет тест */
    int ws_close;                   /* CLOSE получен: httpd кадры больше не разбирает */
    httpd_req_t req;
    event_t link;
    uint8_t *rx;                    /* поток от клиента и сколько из него прочитано */
    size_t rx_len;
    size_t rx_off;
    uint8_t rx_first;               /* первый байт кадра: его читает сам httpd */
    uint8_t rx_mask[4];
    uint8_t *wire;
    size_t wire_len;
};

static struct web_server servers[GW_IFACE_LAST + 1];
static net_client_t *clients[NET_CLIENTS_MAX];
static size_t client_count;
static uint16_t next_port = 40000;
static int close_refused;
static int close_held;
static int link_down_on_subscribe;
static void (*peer_check_hook)(void *ctx);
static void *peer_check_ctx;
static int alloc_fail_in;

/* ── Замки и время (platform.h) ─────────────────────────────────────────── */

/* Удалять замки платформа не умеет, поэтому они остаются в списке до конца
 * прогона. */
typedef struct net_mutex {
    struct net_mutex *next;
    int depth;                      /* рекурсивный, как на приборе */
} net_mutex_t;

static net_mutex_t *mutexes;
static uint32_t now_ms;

platform_mutex_t platform_mutex_create(void)
{
    net_mutex_t *m = calloc(1, sizeof(*m));

    if (m == NULL)
        return NULL;
    m->next = mutexes;
    mutexes = m;
    return m;
}

int platform_mutex_take(platform_mutex_t m, uint32_t timeout_ms)
{
    (void)timeout_ms;
    ((net_mutex_t *)m)->depth++;
    return 1;
}

void platform_mutex_give(platform_mutex_t m)
{
    ((net_mutex_t *)m)->depth--;
}

uint32_t platform_tick(void) { return now_ms; }
uint32_t platform_ms_to_ticks(uint32_t ms) { return ms; }

int net_locks_held(void)
{
    int n = 0;

    for (net_mutex_t *m = mutexes; m != NULL; m = m->next)
        n += (m->depth != 0);
    return n;
}

void net_advance(uint32_t ms) { now_ms += ms; }

/* ── Память транспорта (подмена malloc и realloc — в Makefile) ──────────── */

void net_fail_alloc(int nth) { alloc_fail_in = nth; }

static int alloc_fails(void) { return (alloc_fail_in > 0) && (--alloc_fail_in == 0); }

void *net_malloc(size_t size) { return alloc_fails() ? NULL : malloc(size); }
void *net_realloc(void *p, size_t size) { return alloc_fails() ? NULL : realloc(p, size); }

/* ── Задачи (FreeRTOS) ──────────────────────────────────────────────────── */

/* Задача транспорта — вечный цикл «работа, vTaskDelay». Один проход: функция
 * зовётся с начала, а vTaskDelay возвращает управление сюда через longjmp.
 * Годится, пока задача не держит состояния в локальных переменных. */
typedef struct {
    TaskFunction_t fn;
    void *arg;
} net_task_t;

static net_task_t tasks[NET_TASKS_MAX];
static net_task_t *running;
static jmp_buf task_exit;

static void task_run_once(net_task_t *t)
{
    if (t->fn == NULL)
        return;
    running = t;
    if (setjmp(task_exit) == 0)
        t->fn(t->arg);
    running = NULL;
}

static void tasks_run_once(void)
{
    for (size_t i = 0; i < client_count; i++)
        if (clients[i]->rate != 0)
            clients[i]->window = clients[i]->rate;
    for (net_task_t *t = tasks; t < tasks + NET_TASKS_MAX; t++)
        task_run_once(t);
}

BaseType_t xTaskCreate(TaskFunction_t fn, const char *name, uint32_t stack, void *arg,
                       UBaseType_t prio, TaskHandle_t *handle)
{
    (void)name;
    (void)stack;
    (void)prio;
    for (net_task_t *t = tasks; t < tasks + NET_TASKS_MAX; t++) {
        if (t->fn != NULL)
            continue;
        t->fn = fn;
        t->arg = arg;
        *handle = t;
        return pdPASS;
    }
    return 0;
}

void vTaskDelay(TickType_t ticks)
{
    if (running != NULL)
        longjmp(task_exit, 1);
    /* Ждёт не задача, а тот, кто её останавливает: даём ей поработать. */
    now_ms += ticks;
    tasks_run_once();
}

void vTaskDelete(TaskHandle_t task)
{
    (void)task;                     /* транспорт удаляет только себя: NULL */
    running->fn = NULL;
    longjmp(task_exit, 1);
}

/* ── Сессии httpd ───────────────────────────────────────────────────────── */

static net_client_t *client_by_fd(int fd)
{
    for (size_t i = 0; i < client_count; i++)
        if (clients[i]->open && (clients[i]->fd == fd))
            return clients[i];
    return NULL;
}

static void session_end(net_client_t *c)
{
    c->open = 0;
    if (c->req.free_ctx != NULL)
        c->req.free_ctx(c->req.sess_ctx);
    c->req.free_ctx = NULL;
    c->req.sess_ctx = NULL;
}

/* httpd закрывает сессию не внутри запроса на закрытие, а позже, своей задачей. */
static void sessions_close_asked(void)
{
    if (close_held)
        return;
    for (size_t i = 0; i < client_count; i++)
        if (clients[i]->open && clients[i]->close_asked)
            session_end(clients[i]);
}

web_server_t *net_server(uint32_t iface)
{
    servers[iface].iface = iface;
    return &servers[iface];
}

net_client_t *net_connect(web_server_t *srv)
{
    return net_connect_from(srv, 0xC0A80402, next_port++);     /* 192.168.4.2 */
}

/* httpd слушает PF_INET6, и клиент IPv4 виден как ::ffff:a.b.c.d. */
net_client_t *net_connect_from(web_server_t *srv, uint32_t ip, uint16_t port)
{
    const uint8_t mapped[16] = {
        [10] = 0xff, 0xff,
        (uint8_t)(ip >> 24), (uint8_t)(ip >> 16), (uint8_t)(ip >> 8), (uint8_t)ip,
    };
    return net_connect_from6(srv, mapped, port);
}

net_client_t *net_connect_from6(web_server_t *srv, const uint8_t ip[16], uint16_t port)
{
    if (client_count == NET_CLIENTS_MAX)
        abort();

    net_client_t *c = calloc(1, sizeof(*c));

    if (c == NULL)
        abort();
    /* Наименьший свободный номер, как у настоящего стека: fd переиспользуется. */
    c->fd = NET_FD_BASE;
    while (client_by_fd(c->fd) != NULL)
        c->fd++;
    c->srv = srv;
    memcpy(c->ip, ip, sizeof(c->ip));
    c->port = port;
    c->window = NET_WINDOW_UNLIMITED;
    c->chunk = NET_WINDOW_UNLIMITED;
    c->open = 1;
    c->req.method = HTTP_GET;
    c->req.aux = c;
    c->req.user_ctx = srv->cb_ctx;
    clients[client_count++] = c;

    if ((srv->cb.post_handshake == NULL) || (srv->cb.post_handshake(&c->req) != ESP_OK))
        session_end(c);
    sessions_close_asked();
    return c;
}

int net_open(const net_client_t *c) { return c->open; }
int net_fd(const net_client_t *c) { return c->fd; }

static void rx_put(net_client_t *c, const uint8_t *data, size_t len, const uint8_t *mask)
{
    uint8_t *rx = realloc(c->rx, c->rx_len + len);

    if (rx == NULL)
        abort();
    for (size_t i = 0; i < len; i++)
        rx[c->rx_len + i] = data[i] ^ ((mask != NULL) ? mask[i % 4] : 0);
    c->rx = rx;
    c->rx_len += len;
}

/* Не хватило байт — сокет молчит; httpd дождался бы таймаута и вернул ошибку. */
static int rx_get(net_client_t *c, void *out, size_t len)
{
    if (c->rx_len - c->rx_off < len)
        return 0;
    memcpy(out, c->rx + c->rx_off, len);
    c->rx_off += len;
    return 1;
}

const uint8_t net_mask[4] = { 0x12, 0x34, 0x56, 0x78 };

void net_frame(net_client_t *c, httpd_ws_type_t type, const void *data, size_t len, int final)
{
    uint8_t hdr[4] = { (uint8_t)((final ? 0x80 : 0) | type) };
    size_t hdr_len = 2;

    if (!c->open)
        return;
    if (len > UINT16_MAX)
        abort();                    /* 64-битная длина тестам не нужна */
    if (len < 126) {
        hdr[1] = (uint8_t)(0x80 | len);
    } else {
        hdr[1] = 0x80 | 126;
        hdr[2] = (uint8_t)(len >> 8);
        hdr[3] = (uint8_t)len;
        hdr_len = 4;
    }
    rx_put(c, hdr, hdr_len, NULL);
    rx_put(c, net_mask, sizeof(net_mask), NULL);
    rx_put(c, data, len, net_mask);

    c->req.method = 0;              /* кадр, а не рукопожатие */
    while (c->open && !c->ws_close && rx_get(c, &c->rx_first, 1)) {
        c->ws_close = ((c->rx_first & 0x0f) == HTTPD_WS_TYPE_CLOSE);
        if (c->srv->cb.handler(&c->req) != ESP_OK)
            session_end(c);
        sessions_close_asked();
    }
    /* После CLOSE httpd просит закрыть сессию сам себя — через ту же очередь работ. */
    if (c->open && c->ws_close)
        web_server_session_close(c->srv, c->fd);
    sessions_close_asked();
}

void net_close_socket(net_client_t *c) { c->open = 0; }
void net_drop(net_client_t *c) { session_end(c); }

void net_link_down(net_client_t *c)
{
    event_raise(&c->link, c, NULL);
    sessions_close_asked();
}

void net_window(net_client_t *c, int bytes) { c->window = bytes; }
void net_chunk(net_client_t *c, int bytes) { c->chunk = bytes; }
void net_break_writes(net_client_t *c) { c->broken = 1; }
void net_rate(net_client_t *c, int bytes) { c->rate = bytes; }
void net_refuse_close_requests(int on) { close_refused = on; }
void net_hold_close_requests(int on) { close_held = on; }
int net_close_requests(const net_client_t *c) { return c->close_asked; }
void net_link_down_on_subscribe(void) { link_down_on_subscribe = 1; }

void net_during_peer_check(void (*fn)(void *ctx), void *ctx)
{
    peer_check_hook = fn;
    peer_check_ctx = ctx;
}

const uint8_t *net_wire(const net_client_t *c, size_t *len)
{
    *len = c->wire_len;
    return c->wire;
}

void net_tick(void)
{
    tasks_run_once();
    sessions_close_asked();
    now_ms += 2;
}

void net_reset(void)
{
    for (size_t i = 0; i < client_count; i++) {
        free(clients[i]->wire);
        free(clients[i]->rx);
        free(clients[i]);
    }
    client_count = 0;
    close_refused = 0;
    close_held = 0;
    link_down_on_subscribe = 0;
    peer_check_hook = NULL;
    alloc_fail_in = 0;
    memset(servers, 0, sizeof(servers));
    /* Проваленный тест мог уйти из-под замка. */
    for (net_mutex_t *m = mutexes; m != NULL; m = m->next)
        m->depth = 0;
}

/* ── То, что зовёт транспорт ────────────────────────────────────────────── */

int httpd_req_to_sockfd(httpd_req_t *req)
{
    return ((net_client_t *)req->aux)->fd;
}

/* Как в httpd_ws.c: len == 0 — читать заголовок из сокета, иначе он уже прочитан. */
esp_err_t httpd_ws_recv_frame(httpd_req_t *req, httpd_ws_frame_t *frame, size_t max_len)
{
    net_client_t *c = req->aux;

    if (frame->len == 0) {
        uint8_t second;
        uint8_t ext[2];

        frame->final = (c->rx_first & 0x80) != 0;
        frame->type = (httpd_ws_type_t)(c->rx_first & 0x0f);
        if (!rx_get(c, &second, 1))
            return ESP_FAIL;
        frame->len = second & 0x7f;
        if (frame->len == 127)
            return ESP_FAIL;
        if (frame->len == 126) {
            if (!rx_get(c, ext, sizeof(ext)))
                return ESP_FAIL;
            frame->len = ((size_t)ext[0] << 8) | ext[1];
        }
        if (!(second & 0x80) || !rx_get(c, c->rx_mask, sizeof(c->rx_mask)))
            return ESP_FAIL;
    }
    if ((max_len == 0) || (frame->len == 0))
        return ESP_OK;
    if ((frame->len > max_len) || (frame->payload == NULL) ||
        !rx_get(c, frame->payload, frame->len))
        return ESP_FAIL;
    for (size_t i = 0; i < frame->len; i++)
        frame->payload[i] ^= c->rx_mask[i % 4];
    return ESP_OK;
}

int net_stub_getpeername(int fd, struct sockaddr *addr, socklen_t *len)
{
    const net_client_t *c = client_by_fd(fd);
    struct sockaddr_in6 sa = { .sin6_family = AF_INET6 };
    void (*hook)(void *ctx) = peer_check_hook;

    peer_check_hook = NULL;
    if (hook != NULL)
        hook(peer_check_ctx);
    if (c == NULL)
        return -1;
    memcpy(&sa.sin6_addr, c->ip, sizeof(c->ip));
    sa.sin6_port = htons(c->port);
    /* Не влезло — lwIP обрезает молча. */
    if (*len > sizeof(sa))
        *len = sizeof(sa);
    memcpy(addr, &sa, *len);
    return 0;
}

uint8_t net_link_subscribe(int sock, delegate_t *delegate)
{
    net_client_t *c = client_by_fd(sock);

    if (c == NULL)
        return 0;
    event_subscribe(&c->link, delegate);
    if (link_down_on_subscribe) {
        link_down_on_subscribe = 0;
        event_raise(&c->link, c, NULL);
    }
    return 1;
}

uint32_t web_server_iface(const web_server_t *srv) { return srv->iface; }

void web_server_transport_attach(web_server_t *srv, transport_t *transport)
{
    (void)srv;
    (void)transport;                /* гасит транспорт сам тест */
}

uint8_t web_server_claim_ws(web_server_t *srv, const char *uri)
{
    (void)srv;
    (void)uri;
    return 1;
}

uint8_t web_server_activate_ws(web_server_t *srv, const char *uri,
                               const web_ws_callbacks_t *callbacks, void *context)
{
    (void)uri;
    srv->cb = *callbacks;
    srv->cb_ctx = context;
    return 1;
}

uint8_t web_server_session_close(web_server_t *srv, int fd)
{
    net_client_t *c = client_by_fd(fd);

    if ((c == NULL) || (c->srv != srv) || close_refused)
        return 0;
    c->close_asked++;
    return 1;
}

int web_server_write(web_server_t *srv, int fd, const char *buf, size_t len, uint32_t stall_ms)
{
    net_client_t *c = client_by_fd(fd);

    (void)stall_ms;
    if ((c == NULL) || (c->srv != srv) || c->broken)
        return -1;
    if ((c->chunk != NET_WINDOW_UNLIMITED) && (len > (size_t)c->chunk))
        len = (size_t)c->chunk;
    if (c->window != NET_WINDOW_UNLIMITED) {
        if (len > (size_t)c->window)
            len = (size_t)c->window;
        c->window -= (int)len;
    }
    if (len == 0)
        return 0;

    uint8_t *wire = realloc(c->wire, c->wire_len + len);

    if (wire == NULL)
        abort();
    memcpy(wire + c->wire_len, buf, len);
    c->wire = wire;
    c->wire_len += len;
    return (int)len;
}
