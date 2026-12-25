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
    int close_asked;
    uint16_t port;
    int window;
    int chunk;
    httpd_req_t req;
    event_t link;
    const httpd_ws_frame_t *rx;     /* кадр, который сейчас читает обработчик */
    uint8_t *wire;
    size_t wire_len;
};

static struct web_server servers[GW_IFACE_LAST + 1];
static net_client_t *clients[NET_CLIENTS_MAX];
static size_t client_count;
static uint16_t next_port = 40000;

/* ── Замки и время (platform.h) ─────────────────────────────────────────── */

/* Транспорт создаёт замки один раз на весь процесс и не удаляет, поэтому они
 * остаются в списке до конца прогона. */
typedef struct net_mutex {
    struct net_mutex *next;
} net_mutex_t;

static net_mutex_t *mutexes;
static int locks_held;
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
    (void)m;
    (void)timeout_ms;
    locks_held++;
    return 1;
}

void platform_mutex_give(platform_mutex_t m)
{
    (void)m;
    locks_held--;
}

uint32_t platform_tick(void) { return now_ms; }
uint32_t platform_ms_to_ticks(uint32_t ms) { return ms; }

int  net_locks_held(void) { return locks_held; }
void net_advance(uint32_t ms) { now_ms += ms; }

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
    c->port = next_port++;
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

void net_frame(net_client_t *c, httpd_ws_type_t type, const void *data, size_t len, int final)
{
    httpd_ws_frame_t f = {
        .final = final != 0,
        .type = type,
        .payload = (uint8_t *)data,
        .len = len,
    };

    if (!c->open)
        return;
    c->req.method = 0;              /* кадр, а не рукопожатие */
    c->rx = &f;
    esp_err_t err = c->srv->cb.handler(&c->req);
    c->rx = NULL;
    if ((err != ESP_OK) || (type == HTTPD_WS_TYPE_CLOSE))
        c->close_asked = 1;
    sessions_close_asked();
}

void net_drop(net_client_t *c)
{
    if (c->open)
        session_end(c);
}

void net_link_down(net_client_t *c)
{
    event_raise(&c->link, c, NULL);
    sessions_close_asked();
}

void net_window(net_client_t *c, int bytes) { c->window = bytes; }
void net_chunk(net_client_t *c, int bytes) { c->chunk = bytes; }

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
        free(clients[i]);
    }
    client_count = 0;
    memset(servers, 0, sizeof(servers));
}

/* ── То, что зовёт транспорт ────────────────────────────────────────────── */

int httpd_req_to_sockfd(httpd_req_t *req)
{
    return ((net_client_t *)req->aux)->fd;
}

esp_err_t httpd_ws_recv_frame(httpd_req_t *req, httpd_ws_frame_t *frame, size_t max_len)
{
    const httpd_ws_frame_t *rx = ((net_client_t *)req->aux)->rx;

    if (rx == NULL)
        return ESP_FAIL;
    if (max_len == 0) {
        frame->final = rx->final;
        frame->type = rx->type;
        frame->len = rx->len;
        return ESP_OK;
    }
    if (max_len < rx->len)
        return ESP_FAIL;
    memcpy(frame->payload, rx->payload, rx->len);
    return ESP_OK;
}

int net_stub_getpeername(int fd, struct sockaddr *addr, socklen_t *len)
{
    const net_client_t *c = client_by_fd(fd);
    struct sockaddr_in *sa = (struct sockaddr_in *)addr;

    if ((c == NULL) || (*len < sizeof(*sa)))
        return -1;
    sa->sin_family = AF_INET;
    sa->sin_addr.s_addr = htonl(0xC0A80402);    /* 192.168.4.2 */
    sa->sin_port = htons(c->port);
    return 0;
}

uint8_t net_link_subscribe(int sock, delegate_t *delegate)
{
    net_client_t *c = client_by_fd(sock);

    if (c == NULL)
        return 0;
    event_subscribe(&c->link, delegate);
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

    if ((c == NULL) || (c->srv != srv))
        return 0;
    c->close_asked = 1;
    return 1;
}

int web_server_write(web_server_t *srv, int fd, const char *buf, size_t len, uint32_t stall_ms)
{
    net_client_t *c = client_by_fd(fd);

    (void)stall_ms;
    if ((c == NULL) || (c->srv != srv))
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
