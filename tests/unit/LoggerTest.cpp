extern "C" {
#include "log_buffer.h"
#include "logger.h"
#include "platform.h"
}
#include "system_stub.h"

#include "CppUTest/TestHarness.h"

#include <string>

struct Received {
    std::string text;
    uint32_t first_position = 0;
    uint32_t next_position = 0;
    int calls = 0;
    int echo_lines = 0;
    const void *echo_task = nullptr;
};

static void receive(void *ctx, uint32_t position, const char *text, uint32_t len) {
    Received *r = (Received *)ctx;
    if (!r->calls++) r->first_position = position;
    r->text.append(text, len);
    r->next_position = position + len;
    if (!r->echo_lines) return;
    const void *sender = platform_task_current();
    if (r->echo_task) system_stub_set_current_task(r->echo_task);
    logger_write("again", 5);
    system_stub_set_current_task(sender);
}

static void log(const std::string &text) { logger_write(text.data(), (uint32_t)text.size()); }

TEST_GROUP(Logger) {
    Received a, b;

    void setup() {
        system_stub_reset();
        logger_init();
    }
    void teardown() { system_stub_reset(); }
};

TEST(Logger, EveryOutputGetsTheSameText) {
    CHECK_TRUE(logger_add_output(receive, &a));
    CHECK_TRUE(logger_add_output(receive, &b));
    log("one\n");
    log("two\n");
    logger_step();
    logger_step();
    LONGS_EQUAL(1, a.calls);
    LONGS_EQUAL(1, b.calls);
    CHECK(a.text == "one\ntwo\n");
    CHECK(b.text == "one\ntwo\n");
}

TEST(Logger, LongTextGoesInChunks) {
    const std::string text(2 * LOGGER_CHUNK_SIZE + 1, 'x');
    logger_add_output(receive, &a);
    log(text);
    logger_step();
    LONGS_EQUAL(3, a.calls);
    CHECK(a.text == text);
    LONGS_EQUAL(text.size(), a.next_position);
}

TEST(Logger, OverwrittenTextSeenAsPositionJump) {
    logger_add_output(receive, &a);
    log("lost");
    log(std::string(LOG_BUFFER_SIZE, 'x'));
    logger_step();
    LONGS_EQUAL(4, a.first_position);
    CHECK(a.text == std::string(LOG_BUFFER_SIZE, 'x'));
}

TEST(Logger, LinesCausedBySendingAreNotSent) {
    logger_add_output(receive, &a);
    a.echo_lines = 1;
    log("x");
    logger_step();
    logger_step();
    LONGS_EQUAL(1, a.calls);
    CHECK(a.text == "x");
    log("y");
    logger_step();
    CHECK(a.text == "xy");
}

TEST(Logger, OtherTaskLogsDuringSending) {
    logger_add_output(receive, &a);
    a.echo_lines = 1;
    a.echo_task = "uart";
    log("x");
    logger_step();
    a.echo_lines = 0;
    logger_step();
    CHECK(a.text == "xagain");
}

TEST(Logger, TooManyOutputsRefused) {
    for (int i = 0; i < LOGGER_OUTPUTS_MAX; i++) CHECK_TRUE(logger_add_output(receive, &a));
    CHECK_FALSE(logger_add_output(receive, &b));
    log("x");
    logger_step();
    LONGS_EQUAL(LOGGER_OUTPUTS_MAX, a.calls);
    LONGS_EQUAL(0, b.calls);
}

TEST(Logger, StartCreatesTask) {
    int before = system_stub_task_created_count();
    logger_start();
    LONGS_EQUAL(before + 1, system_stub_task_created_count());
}
