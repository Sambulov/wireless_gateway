extern "C" {
#include "log_limit.h"
}

#include "CppUTest/TestHarness.h"

TEST_GROUP(LogLimit) {
    log_limit_t limit = {};
    uint32_t skipped = 77;
};

TEST(LogLimit, FirstPassesThenOnePerPeriodWithCount) {
    CHECK_TRUE(log_limit_pass(&limit, 0, &skipped));
    LONGS_EQUAL(0, skipped);
    CHECK_FALSE(log_limit_pass(&limit, 1, &skipped));
    CHECK_FALSE(log_limit_pass(&limit, LOG_LIMIT_PERIOD_MS - 1, &skipped));
    CHECK_TRUE(log_limit_pass(&limit, LOG_LIMIT_PERIOD_MS, &skipped));
    LONGS_EQUAL(2, skipped);
    CHECK_TRUE(log_limit_pass(&limit, 2 * LOG_LIMIT_PERIOD_MS, &skipped));
    LONGS_EQUAL(0, skipped);
}

TEST(LogLimit, ClockWrapDoesNotSilence) {
    CHECK_TRUE(log_limit_pass(&limit, UINT32_MAX, &skipped));
    CHECK_FALSE(log_limit_pass(&limit, LOG_LIMIT_PERIOD_MS - 2, &skipped));
    CHECK_TRUE(log_limit_pass(&limit, LOG_LIMIT_PERIOD_MS - 1, &skipped));
}
