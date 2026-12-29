/* Транспорт WebSocket без шлюза. Снизу поддельная сеть (stubs/net_stub.h), сверху
 * вместо API_core — эхо: подписчик, который возвращает каждое сообщение тому, кто
 * его прислал. Если здесь теряются данные, виноват транспорт. */
extern "C" {
#include "platform.h"
#include "ws_transport.h"
}
#include "net_stub.h"

/* До TestHarness.h: CppUTest подменяет new макросом. */
#include <list>
#include <map>
#include <string>
#include <vector>

#include "CppUTest/TestHarness.h"

static const size_t SEND_MAX = 8192;        /* WS_OUT_MAX */
static const size_t MESSAGE_MAX = 16384;    /* TRANSPORT_MESSAGE_MAX_LEN */
static const uint32_t DEAD_MS = 20000;      /* WS_OUT_DEAD_MS */
static const uint32_t CLOSE_WAIT_MS = 100;  /* WS_CLOSE_WAIT_MS */
static const uint32_t CLOSE_GRACE_MS = 1000; /* WS_CLOSE_GRACE_MS */
static const int CLIENTS_MAX = CONFIG_WS_TRANSPORT_MAX_CONNS;
static const size_t CONTROL_MAX = 125;      /* WS_CONTROL_PAYLOAD_MAX_LEN */
static const int QUEUE_MAX = 16;            /* WS_RECV_QUEUE_MAX */
static const size_t QUEUE_BYTES = 32768;    /* WS_RECV_QUEUE_BYTES */

/* Кадр сервера: с FIN, без маски. */
static std::string frame(uint8_t opcode, const std::string &body)
{
    std::string f(1, (char)(0x80 | opcode));

    if (body.size() < 126) {
        f += (char)body.size();
    } else {
        f += (char)126;
        f += (char)(body.size() >> 8);
        f += (char)(body.size() & 0xff);
    }
    return f + body;
}

static std::string text(const std::string &body) { return frame(0x1, body); }

/* Тело, которое на проводе само выглядит кадрами: n пустых PONG по 6 байт. */
static std::string hidden_pongs(size_t n)
{
    std::string body;

    for (size_t i = 0; i < n; i++)
        body += std::string("\x8a\x80\0\0\0\0", 6);
    for (size_t i = 0; i < body.size(); i++)
        body[i] ^= (char)net_mask[i % 4];
    return body;
}

struct Echo {
    transport_t *tr = nullptr;
    delegate_t delegate = {};
    bool reply = true;
    const void *last_conn = nullptr;
    std::vector<std::string> got;
    std::vector<const void *> got_from;
    /* Проверка внутри события увела бы тест из-под замков транспорта, поэтому
     * ошибка запоминается, а сверяется в teardown. */
    const char *fault = "";
    int established = 0;
    int closed = 0;
    int completed = 0;
    int errors = 0;
    /* Блок живёт до TRANSFER_COMPLETE; на соединение в работе один кадр. */
    std::map<const void *, std::list<std::string>> queue;

    void start(uint32_t iface)
    {
        tr = ws_transport_create(net_server(iface));
        CHECK(tr != nullptr);
        delegate.handler = on_event;
        delegate.context = this;
        LONGS_EQUAL(TRANSPORT_OK, transport_subscribe(tr, &delegate));
        LONGS_EQUAL(TRANSPORT_OK, transport_open(tr, "/api"));
    }

    void stop()
    {
        if (tr == nullptr)
            return;
        event_unsubscribe(&delegate);
        ws_transport_destroy(tr);
        tr = nullptr;
    }

    transport_result_t send(const void *conn, const std::string &data)
    {
        transport_t to = { tr->iface, (void *)conn };
        return transport_begin_send(&to, data.data(), (uint32_t)data.size());
    }

    void send_head(const void *conn)
    {
        std::list<std::string> &q = queue[conn];
        if (!q.empty() && (send(conn, q.front()) != TRANSPORT_OK))
            fault = "транспорт не принял ответ";
    }

    void on(const void *conn, const transport_event_trigger_t *ev)
    {
        switch (ev->event) {
        case TRANSPORT_ESTABLISHED:
            established++;
            last_conn = conn;
            break;
        case TRANSPORT_RECEIVED:
            got_from.push_back(conn);
            got.push_back(std::string((const char *)ev->data.ptr, ev->data.length));
            if (reply) {
                queue[conn].push_back(got.back());
                if (queue[conn].size() == 1)
                    send_head(conn);
            }
            break;
        case TRANSPORT_TRANSFER_COMPLETE:
        case TRANSPORT_TRANSFER_ERR:
            (ev->event == TRANSPORT_TRANSFER_COMPLETE ? completed : errors)++;
            if (queue[conn].empty() || (ev->data.ptr != queue[conn].front().data())) {
                fault = "вернулся не тот блок, что отдан в begin_send";
                break;
            }
            queue[conn].pop_front();
            send_head(conn);
            break;
        case TRANSPORT_CLOSED:
            closed++;
            queue.erase(conn);
            break;
        default:
            fault = "неожиданное событие транспорта";
        }
    }

    static void on_event(void *trigger, void *sender, void *context)
    {
        ((Echo *)context)->on(sender, (const transport_event_trigger_t *)trigger);
    }
};

TEST_GROUP(WsTransport) {
    Echo echo;
    Echo sta;                   /* второй экземпляр; поднимает его сам тест */
    std::vector<net_client_t *> opened;

    void setup() { echo.start(GW_IFACE_AP); }

    void teardown()
    {
        for (net_client_t *c : opened)
            net_drop(c);
        net_tick();                 /* очередь приёма отпускает слоты */
        net_tick();
        echo.stop();
        sta.stop();
        int locks = net_locks_held();
        net_reset();
        LONGS_EQUAL(0, locks);
        STRCMP_EQUAL("", echo.fault);
        STRCMP_EQUAL("", sta.fault);
    }

    net_client_t *connect(uint32_t iface = GW_IFACE_AP)
    {
        opened.push_back(net_connect(net_server(iface)));
        return opened.back();
    }

    void say(net_client_t *c, const std::string &s, httpd_ws_type_t type = HTTPD_WS_TYPE_TEXT,
             bool final = true)
    {
        net_frame(c, type, s.data(), s.size(), final);
    }

    void ticks(int n) { while (n--) net_tick(); }

    void wire_is(net_client_t *c, const std::string &want)
    {
        size_t len;
        const uint8_t *p = net_wire(c, &len);
        LONGS_EQUAL(want.size(), len);
        if (len != 0)
            MEMCMP_EQUAL(want.data(), p, len);
    }
};

/* ── Обмен ──────────────────────────────────────────────────────────────── */

TEST(WsTransport, EchoReturnsMessage)
{
    net_client_t *c = connect();

    LONGS_EQUAL(1, echo.established);
    say(c, "hello");
    ticks(2);

    wire_is(c, text("hello"));
    LONGS_EQUAL(1, echo.completed);
    LONGS_EQUAL(0, echo.errors);
}

TEST(WsTransport, FragmentsArriveAsOneMessage)
{
    net_client_t *c = connect();

    say(c, "ab", HTTPD_WS_TYPE_TEXT, false);
    say(c, "cd", HTTPD_WS_TYPE_CONTINUE, false);
    ticks(2);
    LONGS_EQUAL(0, echo.got.size());

    say(c, "ef", HTTPD_WS_TYPE_CONTINUE, true);
    ticks(2);
    LONGS_EQUAL(1, echo.got.size());
    wire_is(c, text("abcdef"));
}

TEST(WsTransport, RepliesGoOnlyToTheirClient)
{
    net_client_t *a = connect();
    net_client_t *b = connect();

    say(a, "from a");
    say(b, "from b");
    ticks(2);

    wire_is(a, text("from a"));
    wire_is(b, text("from b"));
}

TEST(WsTransport, InterfacesDoNotMix)
{
    sta.start(GW_IFACE_STA);
    net_client_t *a = connect(GW_IFACE_AP);
    net_client_t *b = connect(GW_IFACE_STA);

    say(a, "ap");
    say(b, "sta");
    ticks(2);

    LONGS_EQUAL(1, echo.got.size());
    STRCMP_EQUAL("ap", echo.got[0].c_str());
    LONGS_EQUAL(1, sta.got.size());
    STRCMP_EQUAL("sta", sta.got[0].c_str());
    wire_is(a, text("ap"));
    wire_is(b, text("sta"));

    net_drop(b);
    LONGS_EQUAL(0, echo.closed);
    LONGS_EQUAL(1, sta.closed);
}

TEST(WsTransport, EmptyMessageIsNotDelivered)
{
    net_client_t *c = connect();

    say(c, "");
    say(c, "next");
    ticks(2);

    LONGS_EQUAL(1, echo.got.size());
    wire_is(c, text("next"));
}

TEST(WsTransport, EmptyLastFragmentEndsMessage)
{
    net_client_t *c = connect();

    say(c, "ab", HTTPD_WS_TYPE_TEXT, false);
    say(c, "", HTTPD_WS_TYPE_CONTINUE, true);
    say(c, "next");
    ticks(3);

    wire_is(c, text("ab") + text("next"));
}

TEST(WsTransport, NewMessageReplacesUnfinishedOne)
{
    net_client_t *c = connect();

    say(c, "old", HTTPD_WS_TYPE_TEXT, false);
    say(c, "new");
    ticks(2);

    LONGS_EQUAL(1, echo.got.size());
    wire_is(c, text("new"));
}

/* Тело такого кадра на проводе само выглядит кадром: останься оно в сокете, транспорт принял бы
 * его за сообщение. */
TEST(WsTransport, ContinuationWithoutStartClosesClient)
{
    net_client_t *c = connect();
    std::string hidden("\x81\x84\0\0\0\0evil", 10);
    for (size_t i = 0; i < hidden.size(); i++)
        hidden[i] ^= (char)net_mask[i % 4];

    say(c, hidden, HTTPD_WS_TYPE_CONTINUE, true);
    ticks(2);

    LONGS_EQUAL(0, echo.got.size());
    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

/* ── Управляющие кадры ──────────────────────────────────────────────────── */

TEST(WsTransport, PingBetweenFragmentsIsAnsweredByTransport)
{
    net_client_t *c = connect();

    say(c, "ab", HTTPD_WS_TYPE_TEXT, false);
    say(c, "p", HTTPD_WS_TYPE_PING);
    ticks(1);
    wire_is(c, frame(0xA, "p"));

    say(c, "cd", HTTPD_WS_TYPE_CONTINUE, true);
    ticks(2);
    wire_is(c, frame(0xA, "p") + text("abcd"));
    LONGS_EQUAL(1, echo.got.size());
}

TEST(WsTransport, PongDoesNotBreakStartedFrame)
{
    net_client_t *c = connect();

    say(c, "hello");
    net_window(c, 3);
    ticks(2);
    say(c, "p", HTTPD_WS_TYPE_PING);
    ticks(1);
    net_window(c, NET_WINDOW_UNLIMITED);
    ticks(2);

    wire_is(c, text("hello") + frame(0xA, "p"));
}

TEST(WsTransport, DataWaitsForStartedPong)
{
    net_client_t *c = connect();

    net_chunk(c, 1);
    say(c, "ping", HTTPD_WS_TYPE_PING);
    say(c, "hello");
    ticks(10);

    wire_is(c, frame(0xA, "ping") + text("hello"));
}

TEST(WsTransport, ControlFrameLengthLimit)
{
    net_client_t *c = connect();
    const std::string longest(CONTROL_MAX, 'p');

    say(c, "", HTTPD_WS_TYPE_PING);
    ticks(1);
    say(c, longest, HTTPD_WS_TYPE_PING);
    ticks(1);
    wire_is(c, frame(0xA, "") + frame(0xA, longest));

    say(c, longest + "p", HTTPD_WS_TYPE_PING);
    CHECK_FALSE(net_open(c));
}

TEST(WsTransport, ApplicationClosesConnection)
{
    net_client_t *c = connect();
    net_client_t *other = connect();
    transport_t conn = { echo.tr->iface, (void *)echo.last_conn };

    LONGS_EQUAL(TRANSPORT_OK, transport_close(&conn));
    ticks(1);

    CHECK_FALSE(net_open(other));
    CHECK_TRUE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

TEST(WsTransport, CloseIsAnsweredAndReported)
{
    net_client_t *c = connect();
    const std::string normal("\x03\xe8", 2);        /* код 1000 */

    say(c, normal, HTTPD_WS_TYPE_CLOSE);

    wire_is(c, frame(0x8, normal));
    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

/* httpd снимает сессию сразу после обработчика CLOSE, поэтому начатый кадр и ответ
 * должны уйти до его возврата. */
TEST(WsTransport, CloseIsAnsweredAfterStartedFrame)
{
    net_client_t *c = connect();
    const std::string normal("\x03\xe8", 2);

    net_window(c, 3);
    say(c, "hello");
    ticks(2);
    net_window(c, NET_WINDOW_UNLIMITED);
    say(c, normal, HTTPD_WS_TYPE_CLOSE);

    wire_is(c, text("hello") + frame(0x8, normal));
    CHECK_FALSE(net_open(c));
}

/* Клиент читает, но медленно: кадр дописывается десятки миллисекунд. */
TEST(WsTransport, CloseWaitsForSlowlyReadFrame)
{
    net_client_t *c = connect();
    const std::string body(SEND_MAX, 'x');

    net_rate(c, 160);
    say(c, body);
    ticks(2);
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    wire_is(c, text(body) + frame(0x8, ""));
}

/* После CLOSE данных быть не должно (RFC 6455 §5.5.1), и ждёт он только начатый
 * кадр, а не всю очередь. */
TEST(WsTransport, CloseGoesAheadOfQueuedFrames)
{
    net_client_t *c = connect();
    const std::string body(2700, 'x');

    net_rate(c, 160);
    for (int i = 0; i < 8; i++)
        say(c, body);
    ticks(2);
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    wire_is(c, text(body) + frame(0x8, ""));
}

TEST(WsTransport, NoDataAfterCloseThatWaitedForPong)
{
    net_client_t *c = connect();

    net_window(c, 1);
    say(c, "p", HTTPD_WS_TYPE_PING);
    say(c, "hello");
    ticks(2);
    net_window(c, NET_WINDOW_UNLIMITED);
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    wire_is(c, frame(0xA, "p") + frame(0x8, ""));
}

TEST(WsTransport, CloseWaitsForRoomInSocket)
{
    net_client_t *c = connect();

    net_window(c, 0);
    say(c, "hello");
    ticks(2);
    net_rate(c, 100);
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    wire_is(c, frame(0x8, ""));
}

/* PONG застрял задолго до CLOSE: срок ожидания считается от CLOSE. */
TEST(WsTransport, CloseWaitsForPongStuckLongAgo)
{
    net_client_t *c = connect();

    net_window(c, 1);
    say(c, "p", HTTPD_WS_TYPE_PING);
    ticks(1);
    net_advance(2 * CLOSE_WAIT_MS);
    net_rate(c, 100);
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    wire_is(c, frame(0xA, "p") + frame(0x8, ""));
}

/* Пока httpd сверяет адрес, такт миллисекундой позже дописывает часть CLOSE. */
TEST(WsTransport, CloseSurvivesCycleRunningDuringPeerCheck)
{
    net_client_t *c = connect();

    net_window(c, 0);
    net_rate(c, 1);
    net_during_peer_check([](void *) { net_advance(1); net_tick(); }, nullptr);
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    wire_is(c, frame(0x8, ""));
}

TEST(WsTransport, CloseIsAnsweredOnceEvenIfHttpdRefusesRequest)
{
    net_client_t *c = connect();

    net_refuse_close_requests(1);
    say(c, "", HTTPD_WS_TYPE_CLOSE);
    say(c, "ignored");
    ticks(2);
    CHECK_TRUE(net_open(c));
    net_drop(c);

    wire_is(c, frame(0x8, ""));
    LONGS_EQUAL(0, echo.got.size());
    LONGS_EQUAL(1, echo.closed);
}

/* Клиент ответ получил и ждёт, пока соединение закроет сервер (RFC 6455 §7.1.1): сам
 * он больше ничего не пришлёт, и httpd свою просьбу не повторит. */
TEST(WsTransport, ClosedClientIsDroppedAfterHttpdRefusedItsOwnRequest)
{
    net_client_t *c = connect();

    net_refuse_close_requests(1);
    say(c, "", HTTPD_WS_TYPE_CLOSE);
    net_refuse_close_requests(0);
    net_advance(CLOSE_GRACE_MS - 10);
    ticks(1);
    CHECK_TRUE(net_open(c));
    net_advance(10);
    ticks(1);

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

/* На CLOSE о закрытии просит сам httpd, вторая просьба лишняя. */
TEST(WsTransport, CloseIsRequestedOnce)
{
    net_client_t *c = connect();
    net_client_t *broken = connect();

    net_hold_close_requests(1);
    say(c, "", HTTPD_WS_TYPE_CLOSE);
    net_link_down(c);
    net_window(broken, 3);
    say(broken, "hello");
    ticks(2);
    net_break_writes(broken);
    say(broken, "", HTTPD_WS_TYPE_CLOSE);
    ticks(10);

    LONGS_EQUAL(1, net_close_requests(c));
    LONGS_EQUAL(1, net_close_requests(broken));
}

TEST(WsTransport, CloseDoesNotWaitForBrokenSocket)
{
    net_client_t *c = connect();

    net_window(c, 3);
    say(c, "hello");
    ticks(2);
    net_break_writes(c);
    uint32_t before = platform_tick();
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    CHECK_FALSE(net_open(c));
    CHECK_TRUE(platform_tick() - before < CLOSE_WAIT_MS / 10);
}

TEST(WsTransport, CloseDoesNotWaitForClientThatDoesNotRead)
{
    net_client_t *c = connect();

    net_window(c, 3);
    say(c, "hello");
    ticks(2);
    uint32_t before = platform_tick();
    say(c, "", HTTPD_WS_TYPE_CLOSE);

    CHECK_FALSE(net_open(c));
    CHECK_TRUE(platform_tick() - before <= CLOSE_WAIT_MS + 1);
}

/* ── Медленный и пропавший клиент ───────────────────────────────────────── */

TEST(WsTransport, PartialWritesKeepFrameIntact)
{
    net_client_t *c = connect();

    net_window(c, 0);
    say(c, "hello");
    for (size_t i = 0; i < text("hello").size(); i++) {
        ticks(2);
        LONGS_EQUAL(0, echo.completed);
        net_window(c, 1);
    }
    ticks(2);

    wire_is(c, text("hello"));
    LONGS_EQUAL(1, echo.completed);
}

TEST(WsTransport, ClientThatDoesNotReadIsClosed)
{
    net_client_t *slow = connect();
    net_client_t *live = connect();

    net_window(slow, 0);
    say(slow, "hello");
    ticks(2);
    net_advance(DEAD_MS - 100);
    ticks(1);
    CHECK_TRUE(net_open(slow));

    net_advance(200);
    ticks(2);
    CHECK_FALSE(net_open(slow));
    LONGS_EQUAL(1, echo.closed);

    say(live, "still here");
    ticks(2);
    wire_is(live, text("still here"));
}

TEST(WsTransport, ClientThatDoesNotReadPongIsClosed)
{
    net_client_t *c = connect();

    net_window(c, 0);
    say(c, "p", HTTPD_WS_TYPE_PING);
    ticks(1);
    net_advance(DEAD_MS - 100);
    ticks(1);
    CHECK_TRUE(net_open(c));

    net_advance(200);
    ticks(2);
    CHECK_FALSE(net_open(c));
}

/* PING приходит, пока такт сверяет адрес: PONG поставлен позже, чем такт взял время. */
TEST(WsTransport, PingDuringPeerCheckDoesNotLookLikeDeadClient)
{
    net_client_t *c = connect();

    net_window(c, 0);
    net_during_peer_check([](void *ctx) {
        net_advance(1);
        net_frame((net_client_t *)ctx, HTTPD_WS_TYPE_PING, "p", 1, 1);
    }, c);
    ticks(2);
    CHECK_TRUE(net_open(c));

    net_window(c, NET_WINDOW_UNLIMITED);
    ticks(1);
    wire_is(c, frame(0xA, "p"));
}

TEST(WsTransport, CloseRequestIsRepeatedUntilHttpdTakesIt)
{
    net_client_t *c = connect();

    net_refuse_close_requests(1);
    net_break_writes(c);
    say(c, "hello");
    ticks(3);
    CHECK_TRUE(net_open(c));

    net_refuse_close_requests(0);
    ticks(1);
    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

/* Счётчик тиков перевалил за половину диапазона: при тике в 1 мс это 25 суток. */
TEST(WsTransport, LostLinkClosesSessionAfterLongUptime)
{
    net_advance(0x80000000u);
    net_client_t *c = connect();
    net_link_down(c);
    ticks(1);
    net_advance(0x80000000u);

    CHECK_FALSE(net_open(c));
}

TEST(WsTransport, AcceptedCloseRequestIsNotRepeated)
{
    net_client_t *c = connect();

    net_hold_close_requests(1);
    net_link_down(c);
    ticks(10);
    LONGS_EQUAL(1, net_close_requests(c));

    net_hold_close_requests(0);
    ticks(1);
    CHECK_FALSE(net_open(c));
}

/* Слот уходит новому клиенту, пока такт сверяет адрес прежнего, и нового тоже надо
 * закрыть: такт не должен снять его просьбу вместо просьбы прежнего. */
TEST(WsTransport, CloseRequestOfNewClientSurvivesReuseOfSlot)
{
    static net_client_t *old, *fresh;
    old = connect();
    fresh = nullptr;

    net_refuse_close_requests(1);
    net_link_down(old);
    /* Первая сверка такта — перед записью, вторая — перед закрытием. */
    net_during_peer_check([](void *) {
        net_during_peer_check([](void *) {
            net_drop(old);
            fresh = net_connect(net_server(GW_IFACE_AP));
            net_link_down(fresh);
        }, nullptr);
    }, nullptr);
    ticks(1);
    CHECK_TRUE(fresh != nullptr);
    opened.push_back(fresh);
    net_refuse_close_requests(0);
    ticks(2);

    CHECK_FALSE(net_open(fresh));
}

TEST(WsTransport, LinkLostWhileConnectionOpensClosesSession)
{
    net_link_down_on_subscribe();
    net_during_peer_check([](void *) { net_tick(); }, nullptr);
    net_client_t *c = connect();
    ticks(1);

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

/* Отказ застал закрытие, а сокет тем временем достался другому клиенту. */
TEST(WsTransport, RepeatedCloseRequestSparesNewOwnerOfSocket)
{
    net_client_t *old = connect();

    net_refuse_close_requests(1);
    net_link_down(old);
    ticks(1);
    net_close_socket(old);
    net_client_t *fresh = connect();
    LONGS_EQUAL(net_fd(old), net_fd(fresh));
    net_refuse_close_requests(0);
    ticks(2);

    CHECK_TRUE(net_open(fresh));
}

TEST(WsTransport, WriteErrorClosesSession)
{
    net_client_t *c = connect();

    net_break_writes(c);
    say(c, "hello");
    ticks(2);

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

TEST(WsTransport, LostLinkClosesSession)
{
    net_client_t *c = connect();

    net_link_down(c);
    ticks(1);

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

TEST(WsTransport, UnfinishedMessageIsNotDeliveredAfterDrop)
{
    net_client_t *c = connect();

    say(c, "half", HTTPD_WS_TYPE_TEXT, false);
    net_drop(c);
    ticks(2);

    LONGS_EQUAL(0, echo.got.size());
    LONGS_EQUAL(1, echo.closed);
}

/* По CLOSED подписчик освобождает своё (transport.h), событий после него нет. */
TEST(WsTransport, NothingIsDeliveredAfterClosed)
{
    net_client_t *c = connect();

    say(c, "one");
    say(c, "two");
    net_drop(c);
    ticks(2);

    LONGS_EQUAL(1, echo.closed);
    LONGS_EQUAL(0, echo.got.size());
}

/* Сообщение ещё в очереди, поэтому API_core вправе держать дескриптор. */
TEST(WsTransport, SendAfterCloseIsRefused)
{
    const std::string late("late");
    net_client_t *c = connect();

    echo.reply = false;
    say(c, "last words");
    net_drop(c);

    LONGS_EQUAL(TRANSPORT_BAD_CALL, echo.send(echo.last_conn, late));
}

/* Новый клиент получает тот же номер сокета, пока сообщение прежнего ещё в
 * очереди и кадр прежнего не дописан. */
TEST(WsTransport, NewClientOnSameSocketGetsNothingFromOldOne)
{
    net_client_t *old = connect();

    net_window(old, 3);
    say(old, "first");
    ticks(2);
    say(old, "second");
    net_drop(old);
    net_client_t *fresh = connect();
    const void *fresh_conn = echo.last_conn;
    LONGS_EQUAL(net_fd(old), net_fd(fresh));
    echo.reply = false;
    ticks(3);
    wire_is(fresh, "");
    for (const void *from : echo.got_from)
        CHECK_TRUE(from != fresh_conn);

    echo.reply = true;
    say(fresh, "mine");
    ticks(2);
    wire_is(fresh, text("mine"));
}

/* httpd сначала закрывает сокет и лишь потом зовёт free_ctx: в промежутке номер
 * достаётся другому клиенту, а соединение прежнего ещё в работе. */
TEST(WsTransport, StartedFrameIsNotWrittenToNewOwnerOfSocket)
{
    net_client_t *old = connect();

    net_window(old, 3);
    say(old, "first");
    ticks(2);
    net_close_socket(old);
    net_client_t *fresh = connect();
    LONGS_EQUAL(net_fd(old), net_fd(fresh));
    ticks(2);

    wire_is(fresh, "");
    CHECK_TRUE(net_open(fresh));
    LONGS_EQUAL(1, echo.errors);
}

/* Порт у нового клиента тот же, отличается только адрес. */
TEST(WsTransport, NewOwnerOfSocketIsToldApartByAddress)
{
    const uint16_t port = 50000;
    net_client_t *old = net_connect_from(net_server(GW_IFACE_AP), 0xC0A80402, port);
    opened.push_back(old);

    net_window(old, 3);
    say(old, "first");
    ticks(2);
    net_close_socket(old);
    net_client_t *fresh = net_connect_from(net_server(GW_IFACE_AP), 0xC0A80403, port);
    opened.push_back(fresh);
    LONGS_EQUAL(net_fd(old), net_fd(fresh));
    ticks(2);

    wire_is(fresh, "");
    CHECK_TRUE(net_open(fresh));
}

TEST(WsTransport, NewOwnerOfSocketIsToldApartByWholeIpv6Address)
{
    const uint16_t port = 50000;
    const uint8_t old_ip[16] = { 0xfe, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1 };
    const uint8_t fresh_ip[16] = { 0xfd, 0x00, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1 };
    net_client_t *old = net_connect_from6(net_server(GW_IFACE_AP), old_ip, port);
    opened.push_back(old);

    net_window(old, 3);
    say(old, "first");
    ticks(2);
    net_close_socket(old);
    net_client_t *fresh = net_connect_from6(net_server(GW_IFACE_AP), fresh_ip, port);
    opened.push_back(fresh);
    ticks(2);

    wire_is(fresh, "");
}

TEST(WsTransport, ClosedConnectionsReturnTheirSlots)
{
    echo.reply = false;
    for (int i = 0; i < 3 * CLIENTS_MAX; i++) {
        net_client_t *c = connect();
        CHECK_TRUE(net_open(c));
        say(c, "m");
        net_drop(c);
        ticks(1);
    }
    LONGS_EQUAL(3 * CLIENTS_MAX, echo.closed);
}

/* ── Пределы ────────────────────────────────────────────────────────────── */

TEST(WsTransport, SendLimit)
{
    net_client_t *c = connect();
    const std::string fits(SEND_MAX, 'x');

    say(c, fits);
    ticks(2);
    wire_is(c, text(fits));

    const void *conn = echo.queue.begin()->first;
    LONGS_EQUAL(TRANSPORT_BAD_CALL, echo.send(conn, std::string(SEND_MAX + 1, 'x')));
    LONGS_EQUAL(TRANSPORT_BAD_CALL, echo.send(conn, ""));
}

TEST(WsTransport, ReceiveLimitForOneFrame)
{
    echo.reply = false;
    net_client_t *c = connect();

    say(c, std::string(MESSAGE_MAX, 'x'));
    ticks(1);
    LONGS_EQUAL(1, echo.got.size());
    LONGS_EQUAL(MESSAGE_MAX, echo.got[0].size());

    say(c, std::string(MESSAGE_MAX + 1, 'x'));
    ticks(1);
    LONGS_EQUAL(1, echo.got.size());
    CHECK_FALSE(net_open(c));
}

TEST(WsTransport, ReceiveLimitForFragments)
{
    echo.reply = false;
    net_client_t *c = connect();

    say(c, std::string(MESSAGE_MAX, 'x'), HTTPD_WS_TYPE_TEXT, false);
    say(c, "y", HTTPD_WS_TYPE_CONTINUE, true);
    ticks(1);

    LONGS_EQUAL(0, echo.got.size());
    CHECK_FALSE(net_open(c));
}

/* Тело слишком длинного кадра не прочитано, поэтому закрытие не может зависеть от
 * того, примет ли httpd просьбу о нём. */
TEST(WsTransport, UnreadBodyClosesClientEvenIfHttpdRefusesRequest)
{
    net_client_t *one_frame = connect();
    net_client_t *fragments = connect();
    net_client_t *control = connect();

    net_refuse_close_requests(1);
    say(one_frame, hidden_pongs(MESSAGE_MAX / 6 + 1));
    say(fragments, std::string(MESSAGE_MAX, 'x'), HTTPD_WS_TYPE_TEXT, false);
    say(fragments, hidden_pongs(1), HTTPD_WS_TYPE_CONTINUE, true);
    say(control, hidden_pongs(CONTROL_MAX / 6 + 1), HTTPD_WS_TYPE_PING);

    CHECK_FALSE(net_open(one_frame));
    CHECK_FALSE(net_open(fragments));
    CHECK_FALSE(net_open(control));
}

TEST(WsTransport, NoMemoryForFrameClosesClient)
{
    net_client_t *c = connect();

    net_refuse_close_requests(1);
    net_fail_alloc(1);
    say(c, hidden_pongs(1));
    ticks(2);

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(0, echo.got.size());
    LONGS_EQUAL(1, echo.closed);
}

/* Потерять сообщение молча нельзя: клиент ждёт ответа. */
TEST(WsTransport, NoMemoryForQueuedMessageClosesClient)
{
    net_client_t *c = connect();

    net_refuse_close_requests(1);
    net_fail_alloc(2);                  /* первое — сам кадр */
    say(c, "hello");
    ticks(2);

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(0, echo.got.size());
    LONGS_EQUAL(1, echo.closed);
}

/* Слотов в пуле вдвое больше, чем соединений у одного экземпляра. */
TEST(WsTransport, NoMemoryForQueuedMessageReturnsSlot)
{
    for (int i = 0; i < 2 * CLIENTS_MAX + 1; i++) {
        net_client_t *c = connect();
        CHECK_TRUE(net_open(c));
        net_fail_alloc(2);
        say(c, "m");
        CHECK_FALSE(net_open(c));
    }
}

TEST(WsTransport, FullReceiveQueueClosesClientEvenIfHttpdRefusesRequest)
{
    echo.reply = false;
    net_client_t *c = connect();
    net_client_t *fragments = connect();

    net_refuse_close_requests(1);
    for (int i = 0; i < QUEUE_MAX; i++) {
        say(c, "m");
        say(fragments, "m");
    }
    say(c, "one too many");
    say(fragments, "one too ", HTTPD_WS_TYPE_TEXT, false);
    say(fragments, "many", HTTPD_WS_TYPE_CONTINUE, true);

    CHECK_FALSE(net_open(c));
    CHECK_FALSE(net_open(fragments));
    ticks(4);                           /* разобрать обе очереди */
}

TEST(WsTransport, FullReceiveQueueClosesClient)
{
    echo.reply = false;
    net_client_t *c = connect();

    for (int i = 0; i < QUEUE_MAX; i++)
        say(c, "m");
    CHECK_TRUE(net_open(c));
    say(c, "one too many");

    CHECK_FALSE(net_open(c));
    LONGS_EQUAL(1, echo.closed);
}

/* Сообщение в очереди занимает на байт больше своей длины. */
TEST(WsTransport, ReceiveQueueByteLimit)
{
    echo.reply = false;
    net_client_t *c = connect();
    const std::string first(QUEUE_BYTES - MESSAGE_MAX - 1, 'a');
    const std::string second(MESSAGE_MAX, 'b');

    say(c, first);
    say(c, second);
    CHECK_TRUE(net_open(c));
    ticks(1);
    LONGS_EQUAL(2, echo.got.size());
    CHECK_TRUE(echo.got[0] == first);
    CHECK_TRUE(echo.got[1] == second);

    say(c, first + "a");
    CHECK_TRUE(net_open(c));
    say(c, second);
    CHECK_FALSE(net_open(c));
}

TEST(WsTransport, ExtraClientIsRefusedPolitely)
{
    for (int i = 0; i < CLIENTS_MAX; i++)
        CHECK_TRUE(net_open(connect()));

    net_client_t *extra = connect();

    CHECK_FALSE(net_open(extra));
    LONGS_EQUAL(CLIENTS_MAX, echo.established);
    wire_is(extra, frame(0x8, "\x03\xf5" "busy: too many WebSocket clients"));  /* 1013 */

    net_drop(opened[0]);
    CHECK_TRUE(net_open(connect()));
}

/* Отказов больше, чем дескрипторов в пуле (их вдвое больше, чем соединений). */
TEST(WsTransport, RefusedClientsDoNotUseUpSlots)
{
    for (int i = 0; i < CLIENTS_MAX; i++)
        connect();
    for (int i = 0; i < 3 * CLIENTS_MAX; i++)
        CHECK_FALSE(net_open(connect()));
    LONGS_EQUAL(CLIENTS_MAX, echo.established);

    net_drop(opened[0]);
    net_client_t *c = connect();
    say(c, "hello");
    ticks(2);
    wire_is(c, text("hello"));
}

/* ── Поток ──────────────────────────────────────────────────────────────── */

/* Сообщения разной длины, сокет принимает случайными порциями. Зерно постоянное,
 * поэтому падение повторяется. */
TEST(WsTransport, RandomTrafficComesBackInOrder)
{
    uint32_t seed = 1;
    auto rnd = [&seed](uint32_t n) {
        seed = seed * 1103515245u + 12345u;
        return (seed >> 16) % n;
    };
    net_client_t *c[3] = { connect(), connect(), connect() };
    std::string want[3];

    for (int step = 0; step < 2000; step++) {
        int i = (int)rnd(3);
        std::string body(1 + rnd(300), (char)('a' + rnd(26)));

        say(c[i], body);
        want[i] += text(body);
        net_window(c[rnd(3)], (int)rnd(400));
        ticks(1);
        if (step % 8 == 0) {
            for (net_client_t *one : c)
                net_window(one, NET_WINDOW_UNLIMITED);
            ticks(4);
        }
    }
    for (net_client_t *one : c)
        net_window(one, NET_WINDOW_UNLIMITED);
    ticks(20);

    for (int i = 0; i < 3; i++)
        wire_is(c[i], want[i]);
    LONGS_EQUAL(2000, echo.completed);
    LONGS_EQUAL(0, echo.errors);
}
