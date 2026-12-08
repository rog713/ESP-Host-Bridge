// The page layout (state/hk_layout.c) against the contract vectors (contracts/hb1/vectors/layout.json): good layouts
// read as Host Bridge reads them, bad ones refused with the same code, and the T=LAYOUT frames received and answered.
#include <stdlib.h>

#include "hk_layout.h"
#include "hk_test.h"
#include "hk_vectors.h"

static hk_layout_t s_l;
static hk_layout_rx_t s_rx;

// The same summary run_host_tests.py writes from the vector's expectation.
static void summary(const hk_layout_t *l, char *out, size_t size) {
    size_t at = (size_t)snprintf(out, size, "homes=");
    for (int h = 0; h < l->home_count; h++) {
        at += (size_t)snprintf(out + at, size - at, "%s%d:%d", h ? "," : "", l->homes[h].grid, l->homes[h].tile_count);
    }
    at += (size_t)snprintf(out + at, size - at, " ring=");
    for (int i = 0; i < l->ring_count; i++) at += (size_t)snprintf(out + at, size - at, "%s%s", i ? "," : "", hk_layout_ref_name(l->ring[i]));
    at += (size_t)snprintf(out + at, size - at, " pages=");
    bool first = true;
    for (int s = 0; s < HK_LAYOUT_PAGES; s++) {
        const hk_lpage_t *pg = &l->pages[s];
        if (pg->kind == HK_PAGE_UNUSED) continue;
        static const char *const KIND[] = {"", "METRICS", "DOCKER", "VMS"};
        at += (size_t)snprintf(out + at, size - at, "%sP%d:%s:%s:", first ? "" : ";", s + 1, KIND[pg->kind], pg->title);
        first = false;
        for (int i = 0; i < pg->count; i++) {
            const char *item = pg->kind == HK_PAGE_METRICS ? hk_layout_metric_name(pg->metrics[i]) : hk_layout_page_name(l, s, i);
            at += (size_t)snprintf(out + at, size - at, "%s%s", i ? "," : "", item);
        }
    }
}

static void test_good(void) {
    for (int i = 0; i < HK_VEC_LAYOUT_GOOD_COUNT; i++) {
        const hk_vec_layout_good_t *v = &HK_VEC_LAYOUT_GOOD[i];
        char msg[96];
        const hk_layout_code_t code = hk_layout_parse(v->text, strlen(v->text), &s_l, msg, sizeof(msg));
        if (code != HK_LAYOUT_OK) fprintf(stderr, "  good case %s: %s\n", v->name, msg);
        CHECK_INT(code, HK_LAYOUT_OK);
        char got[4096];
        summary(&s_l, got, sizeof(got));
        CHECK_STR(got, v->expect);
    }
}

static void test_bad(void) {
    for (int i = 0; i < HK_VEC_LAYOUT_BAD_COUNT; i++) {
        const hk_vec_layout_bad_t *v = &HK_VEC_LAYOUT_BAD[i];
        char msg[96];
        const hk_layout_code_t code = hk_layout_parse(v->text, strlen(v->text), &s_l, msg, sizeof(msg));
        if (strcmp(hk_layout_code_name(code), v->code) != 0) fprintf(stderr, "  bad case %s: got %s (%s)\n", v->name, hk_layout_code_name(code), msg);
        CHECK_STR(hk_layout_code_name(code), v->code);
        CHECK(msg[0] != '\0');
    }
}

static void test_default(void) {
    CHECK_STR(HK_LAYOUT_DEFAULT_TEXT, HK_VEC_LAYOUT_DEFAULT);
    hk_layout_default(&s_l);
    CHECK_INT(s_l.number, 0);
    CHECK_INT(s_l.home_count, 1);
    CHECK_INT(s_l.homes[0].grid, 4);
    int icon = -1;
    CHECK_INT(hk_layout_tile_at(&s_l, 0, HK_PLACE_BL, &icon), HK_REF_RING);
    CHECK_INT(icon, HK_ICON_INFO);
    CHECK_INT(hk_layout_tile_at(&s_l, 0, HK_PLACE_BR, &icon), HK_REF_SETTINGS);
    CHECK_INT(hk_layout_tile_at(&s_l, 0, HK_PLACE_TM, NULL), HK_REF_NONE);
    CHECK_INT(hk_layout_tile_at(&s_l, 1, HK_PLACE_BR, NULL), HK_REF_NONE);
    CHECK_INT(s_l.ring_count, 7);
    CHECK_INT(s_l.ring[5], HK_REF_INFO_8);
}

static hk_lrx_result_t feed(const char *line, uint64_t now, char *answer, size_t size) {
    return hk_layout_rx_line(&s_rx, line, now, &s_l, answer, size);
}

static void test_frames(void) {
    hk_layout_rx_init(&s_rx);
    char answer[256];
    for (int i = 0; i < HK_VEC_LAYOUT_FRAMES_COUNT - 1; i++) CHECK_INT(feed(HK_VEC_LAYOUT_FRAMES[i], 1000 + i, answer, sizeof(answer)), HK_LRX_NONE);
    CHECK_INT(feed(HK_VEC_LAYOUT_FRAMES[HK_VEC_LAYOUT_FRAMES_COUNT - 1], 2000, answer, sizeof(answer)), HK_LRX_LAYOUT);
    CHECK_INT(s_l.number, HK_VEC_LAYOUT_FRAME_N);
    CHECK_INT(s_rx.size, strlen(HK_VEC_LAYOUT_FRAME_TEXT));
    CHECK(memcmp(s_rx.text, HK_VEC_LAYOUT_FRAME_TEXT, s_rx.size) == 0);
    // The answers the vectors hold, built by the display.
    CHECK(hk_layout_answer(7, HK_LAYOUT_OK, NULL, answer, sizeof(answer)) > 0);
    CHECK_STR(answer, HK_VEC_LAYOUT_ANSWERS[0]);
    CHECK(hk_layout_answer(8, HK_LAYOUT_ERR_REF, "line 2: unknown icon \"plex\"", answer, sizeof(answer)) > 0);
    CHECK_STR(answer, HK_VEC_LAYOUT_ANSWERS[1]);
    // Other frames are not the receiver's.
    CHECK_INT(feed("HB1|T=SYS|CPU=1", 3000, answer, sizeof(answer)), HK_LRX_NONE);
    CHECK_INT(feed("CMD=display_wake", 3000, answer, sizeof(answer)), HK_LRX_NONE);
}

static void test_refused_transfers(void) {
    for (int i = 0; i < HK_VEC_LAYOUT_TRANSPORT_COUNT; i++) {
        const hk_vec_layout_transport_t *v = &HK_VEC_LAYOUT_TRANSPORT[i];
        hk_layout_rx_init(&s_rx);
        char answer[256] = "";
        hk_lrx_result_t r = HK_LRX_NONE;
        for (int k = 0; k < v->nlines && r == HK_LRX_NONE; k++) r = feed(v->lines[k], 100 + k, answer, sizeof(answer));
        if (r != HK_LRX_ANSWER) fprintf(stderr, "  transport case %s: result %d\n", v->name, r);
        CHECK_INT(r, HK_LRX_ANSWER);
        char want[64];
        snprintf(want, sizeof(want), "HB1|T=LAYOUT|OP=ERR|N=%u|CODE=%s|", v->n, v->code);
        if (strncmp(answer, want, strlen(want)) != 0) fprintf(stderr, "  transport case %s: %s\n", v->name, answer);
        CHECK(strncmp(answer, want, strlen(want)) == 0);
    }
}

static void test_timeout_and_restart(void) {
    // No line for 15 s drops an unfinished layout: its END then says ORDER.
    hk_layout_rx_init(&s_rx);
    char answer[256];
    feed(HK_VEC_LAYOUT_FRAMES[0], 1000, answer, sizeof(answer));
    feed(HK_VEC_LAYOUT_FRAMES[1], 2000, answer, sizeof(answer));
    feed(HK_VEC_LAYOUT_FRAMES[2], 2000 + HK_LAYOUT_RX_TIMEOUT_MS + 1, answer, sizeof(answer));
    CHECK_INT(feed(HK_VEC_LAYOUT_FRAMES[HK_VEC_LAYOUT_FRAMES_COUNT - 1], 40000, answer, sizeof(answer)), HK_LRX_ANSWER);
    CHECK(strstr(answer, "CODE=ORDER") != NULL);
    // A new BEGIN in the middle starts over, and that layout goes through.
    feed(HK_VEC_LAYOUT_FRAMES[0], 50000, answer, sizeof(answer));
    feed(HK_VEC_LAYOUT_FRAMES[1], 50001, answer, sizeof(answer));
    for (int i = 0; i < HK_VEC_LAYOUT_FRAMES_COUNT - 1; i++) feed(HK_VEC_LAYOUT_FRAMES[i], 50002 + i, answer, sizeof(answer));
    CHECK_INT(feed(HK_VEC_LAYOUT_FRAMES[HK_VEC_LAYOUT_FRAMES_COUNT - 1], 50010, answer, sizeof(answer)), HK_LRX_LAYOUT);
}

int main(void) {
    RUN(test_default);
    RUN(test_good);
    RUN(test_bad);
    RUN(test_frames);
    RUN(test_refused_transfers);
    RUN(test_timeout_and_restart);
    return hk_test_finish("test_layout");
}
