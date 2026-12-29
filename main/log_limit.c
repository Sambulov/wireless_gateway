#include "log_limit.h"

uint8_t log_limit_pass(log_limit_t *limit, uint32_t now_ms, uint32_t *skipped) {
    if (limit->reported && now_ms - limit->reported_at_ms < LOG_LIMIT_PERIOD_MS) {
        limit->skipped++;
        return 0;
    }
    *skipped = limit->skipped;
    limit->skipped = 0;
    limit->reported = 1;
    limit->reported_at_ms = now_ms;
    return 1;
}
