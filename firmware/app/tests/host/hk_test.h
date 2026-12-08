// A minimal test harness for the host tests: CHECK records a failure and carries on, the runner prints a summary.
#pragma once

#include <stdio.h>
#include <string.h>

static int hk_failures;
static int hk_checks;

#define CHECK(cond)                                                                  \
    do {                                                                             \
        hk_checks++;                                                                 \
        if (!(cond)) {                                                               \
            hk_failures++;                                                           \
            fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
        }                                                                            \
    } while (0)

#define CHECK_STR(a, b)                                                                                    \
    do {                                                                                                   \
        hk_checks++;                                                                                       \
        if (strcmp((a), (b)) != 0) {                                                                       \
            hk_failures++;                                                                                 \
            fprintf(stderr, "%s:%d: CHECK_STR failed: %s is \"%s\", want \"%s\"\n", __FILE__, __LINE__, #a, \
                    (a), (b));                                                                             \
        }                                                                                                  \
    } while (0)

#define CHECK_INT(a, b)                                                                                       \
    do {                                                                                                      \
        hk_checks++;                                                                                          \
        const long long _a = (long long)(a), _b = (long long)(b);                                             \
        if (_a != _b) {                                                                                       \
            hk_failures++;                                                                                    \
            fprintf(stderr, "%s:%d: CHECK_INT failed: %s is %lld, want %lld\n", __FILE__, __LINE__, #a, _a, _b); \
        }                                                                                                     \
    } while (0)

#define CHECK_NEAR(a, b) CHECK(((a) - (b)) < 0.001 && ((b) - (a)) < 0.001)

#define RUN(test)              \
    do {                       \
        test();                \
    } while (0)

static int hk_test_finish(const char *name) {
    printf("%s: %d checks, %d failed\n", name, hk_checks, hk_failures);
    return hk_failures == 0 ? 0 : 1;
}
