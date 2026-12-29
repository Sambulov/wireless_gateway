extern "C" {
#include "log_buffer.h"
}
#include "system_stub.h"

#include "CppUTest/TestHarness.h"

#include <string>

static void write(const std::string &text) { log_buffer_write(text.data(), (uint32_t)text.size()); }

TEST_GROUP(LogBuffer) {
    uint32_t position;
    uint32_t lost;

    void setup() {
        system_stub_reset();
        log_buffer_init();
        position = 0;
        lost = 77;
    }
    void teardown() { system_stub_reset(); }

    std::string read(uint32_t max = LOG_BUFFER_SIZE) {
        std::string out(max, '?');
        out.resize(log_buffer_read(&position, &out[0], max, &lost));
        return out;
    }
};

TEST(LogBuffer, EmptyHasNothingToFlush) {
    system_stub_advance_time(1000);
    CHECK_FALSE(log_buffer_should_flush(0));
    CHECK(read() == "");
    LONGS_EQUAL(0, lost);
}

TEST(LogBuffer, FlushWaitsForThreshold) {
    write(std::string(LOG_BUFFER_FLUSH_THRESHOLD - 1, 'a'));
    CHECK_FALSE(log_buffer_should_flush(0));
    write("b");
    CHECK_TRUE(log_buffer_should_flush(0));
    CHECK_FALSE(log_buffer_should_flush(1));
}

TEST(LogBuffer, ShortTailFlushedAfterQuiet) {
    write("tail");
    system_stub_advance_time(LOG_BUFFER_FLUSH_QUIET_MS - 1);
    CHECK_FALSE(log_buffer_should_flush(0));
    system_stub_advance_time(1);
    CHECK_TRUE(log_buffer_should_flush(0));
    CHECK_FALSE(log_buffer_should_flush(4));
}

TEST(LogBuffer, ReadsInPartsWithoutRepeats) {
    write("first second");
    CHECK(read(5) == "first");
    CHECK(read(100) == " second");
    CHECK(read(100) == "");
    LONGS_EQUAL(12, position);
}

TEST(LogBuffer, ReadersAreIndependent) {
    uint32_t other = 0;
    char out[8];
    write("abc");
    CHECK(read() == "abc");
    LONGS_EQUAL(3, log_buffer_read(&other, out, sizeof(out), &lost));
}

TEST(LogBuffer, FullRingKeepsEverything) {
    const std::string full = "<" + std::string(LOG_BUFFER_SIZE - 2, 'x') + ">";
    write(full);
    LONGS_EQUAL(0, log_buffer_oldest_position());
    CHECK(read() == full);
    LONGS_EQUAL(0, lost);
}

TEST(LogBuffer, SlowReaderLearnsHowMuchIsLost) {
    write("old");
    write(std::string(LOG_BUFFER_SIZE - 1, 'x') + "!");
    LONGS_EQUAL(3, log_buffer_oldest_position());
    CHECK(read() == std::string(LOG_BUFFER_SIZE - 1, 'x') + "!");
    LONGS_EQUAL(3, lost);
    LONGS_EQUAL(LOG_BUFFER_SIZE + 3, position);
}

TEST(LogBuffer, WriteLongerThanRingKeepsItsEnd) {
    write(std::string(100, 'a') + std::string(LOG_BUFFER_SIZE, 'b'));
    CHECK(read() == std::string(LOG_BUFFER_SIZE, 'b'));
    LONGS_EQUAL(100, lost);
}
