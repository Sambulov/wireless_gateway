/* Исходящий поток соединения WebSocket (main/ws_out.c): частичная запись,
 * управляющий кадр на границе кадров данных, детектор «клиент не принимает».
 * Сокет — поддельная функция записи: принимает не больше cap байт, пока тест
 * не пополнит бюджет (0 — «сокет полон», -1 — «сломан»), и копит всё, что
 * «ушло». Модуль зовёт запись несколько раз за проход, поэтому бюджет — на
 * все вызовы сразу, а не на один. */
extern "C" {
#include "ws_out.h"
}
#include "CppUTest/TestHarness.h"

#include <string.h>
#include <string>

struct fake_sock {
    std::string wire;     /* всё, что ушло в «сокет» */
    int cap = 1 << 20;    /* сколько байт ещё примет «сокет» */
    int calls = 0;
};

static int fake_write(void *ctx, const uint8_t *data, uint32_t len) {
    fake_sock *s = (fake_sock *)ctx;
    s->calls++;
    if (s->cap < 0) return -1;
    uint32_t n = len < (uint32_t)s->cap ? len : (uint32_t)s->cap;
    s->cap -= (int)n;
    s->wire.append((const char *)data, n);
    return (int)n;
}

static std::string text_frame(const std::string &body) {
    std::string f;
    f += (char)0x81;
    f += (char)body.size();            /* тела в тестах короче 126 */
    return f + body;
}

static std::string ctrl_frame(uint8_t opcode, const std::string &body) {
    std::string f;
    f += (char)(0x80 | opcode);
    f += (char)body.size();
    return f + body;
}

static const uint32_t DEAD = 100;

TEST_GROUP(WsOut) {
    ws_out_t o;
    fake_sock s;
    void setup() { ws_out_reset(&o); }
};

/* ── заголовок ──────────────────────────────────────────────────────────── */

TEST(WsOut, HeaderLengthEncodings) {
    uint8_t h[10];
    LONGS_EQUAL(2, ws_out_header(h, 125, 0x1));
    LONGS_EQUAL(125, h[1]);
    LONGS_EQUAL(4, ws_out_header(h, 126, 0x1));
    LONGS_EQUAL(126, h[1]); LONGS_EQUAL(0, h[2]); LONGS_EQUAL(126, h[3]);
    LONGS_EQUAL(4, ws_out_header(h, 65535, 0x1));
    LONGS_EQUAL(10, ws_out_header(h, 65536, 0x1));
    LONGS_EQUAL(127, h[1]); LONGS_EQUAL(1, h[7]); LONGS_EQUAL(0, h[9]);
    LONGS_EQUAL(0x81, h[0]);
}

/* ── кадр данных ────────────────────────────────────────────────────────── */

TEST(WsOut, TextFrameGoesOutWhole) {
    const char body[] = "{\"a\":1}";
    CHECK(ws_out_start_text(&o, (const uint8_t *)body, 7, 0));
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    STRCMP_EQUAL(text_frame(body).c_str(), s.wire.c_str());
    CHECK_FALSE(ws_out_busy(&o));
    LONGS_EQUAL(WS_OUT_IDLE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
}

TEST(WsOut, SecondFrameWaitsForTheFirst) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"ab", 2, 0));
    CHECK_FALSE(ws_out_start_text(&o, (const uint8_t *)"cd", 2, 0));
}

/* Запись по байту: кадр собирается из кусков ровно в своём порядке —
 * заголовок, потом тело, ни байта дважды и ни байта мимо. */
TEST(WsOut, PartialWritesResumeWhereTheyStopped) {
    const char body[] = "hello world";
    CHECK(ws_out_start_text(&o, (const uint8_t *)body, 11, 0));
    s.cap = 1;
    int rounds = 0;
    ws_out_result_t r;
    while ((r = ws_out_flush(&o, fake_write, &s, 0, DEAD)) == WS_OUT_PENDING && rounds < 100) {
        LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 0, DEAD));  /* полон */
        s.cap = 1;
        rounds++;
    }
    LONGS_EQUAL(WS_OUT_DONE, r);
    LONGS_EQUAL(2 + 11 - 1, rounds);                  /* по байту за проход */
    STRCMP_EQUAL(text_frame(body).c_str(), s.wire.c_str());
}

TEST(WsOut, NoProgressLongerThanDeadTicksMeansDead) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"abc", 3, 1000));
    s.cap = 0;
    LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 1000 + DEAD, DEAD));
    LONGS_EQUAL(WS_OUT_DEAD, ws_out_flush(&o, fake_write, &s, 1000 + DEAD + 1, DEAD));
}

TEST(WsOut, ProgressRestartsTheDeadCountdown) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"abcdef", 6, 0));
    s.cap = 1;
    LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 90, DEAD));  /* 1 байт */
    s.cap = 0;
    LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 180, DEAD)); /* 90 < 100 */
}

TEST(WsOut, WriteErrorMeansDead) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"abc", 3, 0));
    s.cap = -1;
    LONGS_EQUAL(WS_OUT_DEAD, ws_out_flush(&o, fake_write, &s, 0, DEAD));
}

TEST(WsOut, RawFrameIsWrittenAsIs) {
    const uint8_t frame[] = { 0x81, 0x02, 'o', 'k' };
    CHECK(ws_out_start_raw(&o, frame, sizeof(frame), 0));
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    MEMCMP_EQUAL(frame, s.wire.data(), sizeof(frame));
}

TEST(WsOut, DropForgetsTheFrame) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"abc", 3, 0));
    ws_out_drop(&o);
    CHECK_FALSE(ws_out_busy(&o));
    CHECK(ws_out_at_boundary(&o));
}

/* ── управляющий кадр ───────────────────────────────────────────────────── */

TEST(WsOut, PongGoesBeforeAStagedButUnstartedDataFrame) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"data", 4, 0));
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"p", 1, 0));
    LONGS_EQUAL(WS_OUT_CTRL_IDLE, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    STRCMP_EQUAL((ctrl_frame(0xA, "p") + text_frame("data")).c_str(), s.wire.c_str());
}

/* Регрессия «invalid opcode»: управляющий кадр не начинается посреди кадра
 * данных — ждёт его конца. */
TEST(WsOut, PongWaitsWhileADataFrameIsHalfWritten) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"0123456789", 10, 0));
    s.cap = 3;
    LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    CHECK_FALSE(ws_out_at_boundary(&o));
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"p", 1, 0));
    LONGS_EQUAL(WS_OUT_CTRL_IDLE, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    s.cap = 1000;
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    LONGS_EQUAL(WS_OUT_CTRL_IDLE, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    STRCMP_EQUAL((text_frame("0123456789") + ctrl_frame(0xA, "p")).c_str(), s.wire.c_str());
    CHECK_FALSE(ws_out_ctrl_pending(&o));
}

/* Регрессия: частично записанный PONG дописывается со смещения, а данные до
 * его конца не стартуют. */
TEST(WsOut, HalfWrittenPongBlocksDataUntilItIsDone) {
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"ping", 4, 0));
    s.cap = 2;
    LONGS_EQUAL(WS_OUT_CTRL_BLOCKS, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    CHECK(ws_out_start_text(&o, (const uint8_t *)"data", 4, 0));
    s.cap = 2;
    LONGS_EQUAL(WS_OUT_CTRL_BLOCKS, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    s.cap = 2;
    LONGS_EQUAL(WS_OUT_CTRL_IDLE, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    s.cap = 1000;
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    STRCMP_EQUAL((ctrl_frame(0xA, "ping") + text_frame("data")).c_str(), s.wire.c_str());
}

TEST(WsOut, StartedControlFrameIsNotOverwrittenAndCloseFollowsIt) {
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"one", 3, 0));
    s.cap = 1;
    ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD);          /* начат */
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"two", 3, 0));   /* игнор */
    CHECK(ws_out_ctrl_stage(&o, 0x8, NULL, 0, 0));           /* CLOSE — после */
    s.cap = 1000;
    for (int i = 0; i < 4 && ws_out_ctrl_pending(&o); i++)
        ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD);
    STRCMP_EQUAL((ctrl_frame(0xA, "one") + ctrl_frame(0x8, "")).c_str(), s.wire.c_str());
}

TEST(WsOut, UnstartedControlFrameIsReplacedByTheNewer) {
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"old", 3, 0));
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"new", 3, 0));
    ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD);
    STRCMP_EQUAL(ctrl_frame(0xA, "new").c_str(), s.wire.c_str());
}

/* Регрессия: пока управляющий кадр держит данные, детектор «не принимает»
 * обязан работать и для него — иначе такое соединение висело бы вечно. */
TEST(WsOut, StuckControlFrameIsDetectedAsDead) {
    CHECK(ws_out_ctrl_stage(&o, 0xA, (const uint8_t *)"p", 1, 500));
    s.cap = 0;
    LONGS_EQUAL(WS_OUT_CTRL_BLOCKS, ws_out_ctrl_flush(&o, fake_write, &s, 500 + DEAD, DEAD));
    LONGS_EQUAL(WS_OUT_CTRL_DEAD, ws_out_ctrl_flush(&o, fake_write, &s, 500 + DEAD + 1, DEAD));
}

TEST(WsOut, ControlWriteErrorMeansDead) {
    CHECK(ws_out_ctrl_stage(&o, 0x8, NULL, 0, 0));
    s.cap = -1;
    LONGS_EQUAL(WS_OUT_CTRL_DEAD, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
}

TEST(WsOut, ControlPayloadOverTheLimitIsRefused) {
    uint8_t big[WS_OUT_CTRL_PAYLOAD_MAX + 1] = {0};
    CHECK_FALSE(ws_out_ctrl_stage(&o, 0xA, big, sizeof(big), 0));
    CHECK(ws_out_ctrl_stage(&o, 0xA, big, WS_OUT_CTRL_PAYLOAD_MAX, 0));
}

TEST(WsOut, StagedCloseLetsOnlyTheStartedFrameFinish) {
    CHECK(ws_out_start_text(&o, (const uint8_t *)"first", 5, 0));
    s.cap = 3;
    ws_out_flush(&o, fake_write, &s, 0, DEAD);
    CHECK(ws_out_ctrl_stage(&o, 0x8, NULL, 0, 0));
    s.cap = 1000;
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    CHECK(ws_out_start_text(&o, (const uint8_t *)"second", 6, 0));
    LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    LONGS_EQUAL(WS_OUT_CTRL_IDLE, ws_out_ctrl_flush(&o, fake_write, &s, 0, DEAD));
    LONGS_EQUAL(WS_OUT_PENDING, ws_out_flush(&o, fake_write, &s, 0, DEAD));
    STRCMP_EQUAL((text_frame("first") + ctrl_frame(0x8, "")).c_str(), s.wire.c_str());
}

TEST(WsOut, ResetForgetsClose) {
    CHECK(ws_out_ctrl_stage(&o, 0x8, NULL, 0, 0));
    ws_out_reset(&o);
    CHECK(ws_out_start_text(&o, (const uint8_t *)"data", 4, 0));
    LONGS_EQUAL(WS_OUT_DONE, ws_out_flush(&o, fake_write, &s, 0, DEAD));
}
