extern "C" {
#include "log_buffer.h"
}
#include "system_stub.h"

#include "CppUTest/TestHarness.h"

#include <string>

static uint32_t write(const std::string &text) { return log_buffer_write(text.data(), (uint32_t)text.size()); }

TEST_GROUP(LogBuffer) {
    uint32_t position;

    void setup() {
        system_stub_reset();
        log_buffer_init();
        position = 0;
    }
    void teardown() { system_stub_reset(); }

    std::string read(uint32_t max = LOG_BUFFER_SIZE) {
        std::string out(max, '?');
        out.resize(log_buffer_read(&position, &out[0], max));
        return out;
    }
};

TEST(LogBuffer, EmptyReadsNothing) {
    LONGS_EQUAL(0, log_buffer_end());
    CHECK(read() == "");
    LONGS_EQUAL(0, position);
}

TEST(LogBuffer, ReadsInPartsWithoutRepeats) {
    LONGS_EQUAL(12, write("first second"));
    CHECK(read(5) == "first");
    CHECK(read(100) == " second");
    CHECK(read(100) == "");
    LONGS_EQUAL(12, position);
    LONGS_EQUAL(12, log_buffer_end());
}

TEST(LogBuffer, ReadersAreIndependent) {
    uint32_t other = 0;
    char out[8];
    write("abc");
    CHECK(read() == "abc");
    LONGS_EQUAL(3, log_buffer_read(&other, out, sizeof(out)));
}

TEST(LogBuffer, FullRingKeepsEverything) {
    const std::string full = "<" + std::string(LOG_BUFFER_SIZE - 2, 'x') + ">";
    write(full);
    CHECK(read() == full);
    LONGS_EQUAL(LOG_BUFFER_SIZE, position);
}

TEST(LogBuffer, SlowReaderSkipsToOldestKept) {
    const std::string kept = std::string(LOG_BUFFER_SIZE - 1, 'x') + "!";
    write("old");
    write(kept);
    CHECK(read() == kept);
    LONGS_EQUAL(LOG_BUFFER_SIZE + 3, position);
}

TEST(LogBuffer, WriteLongerThanRingKeepsItsEnd) {
    write(std::string(100, 'a') + std::string(LOG_BUFFER_SIZE, 'b'));
    CHECK(read() == std::string(LOG_BUFFER_SIZE, 'b'));
    LONGS_EQUAL(LOG_BUFFER_SIZE + 100, position);
}
