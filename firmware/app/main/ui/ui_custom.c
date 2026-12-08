// The layout's own pages P1-P8 (contracts/hb1/README.md, "Layouts"), built when a layout arrives: a metrics page (a
// title and up to four of the host's values, in the info pages' look and wording) or a workload list (the Docker or VM
// page's own code showing only the named items, ui_workloads.c). VIEW names are PAGE_1 to PAGE_8.
#include <stdio.h>
#include <string.h>

#include "ui_internal.h"

#define CARD_W 386        // the info pages' card (INFO_CARD_W, INFO_CARD_H_COMPACT, INFO_CARD_Y_COMPACT)
#define CARD_H 206
#define CARD_Y 72
#define CELL_GAP 10

typedef struct {
    ui_header_t header;
    lv_obj_t *badge;
    int badge_state;
    uint8_t count;
    uint8_t metric[HK_LAYOUT_METRICS];
    lv_obj_t *value[HK_LAYOUT_METRICS];
    uint32_t color[HK_LAYOUT_METRICS];
} metrics_page_t;

static metrics_page_t s_metrics[HK_LAYOUT_PAGES];
static uint8_t s_kind[HK_LAYOUT_PAGES];

// Each value's label, unit and series colour (the info pages' words and colours).
static const struct {
    const char *title, *unit;
    uint32_t dot;
} METRIC[HK_LM_COUNT] = {
    [HK_LM_CPU] = {"CPU", "%", UI_C_SERIES_1},
    [HK_LM_MEM] = {"MEMORY", "%", UI_C_SERIES_2},
    [HK_LM_TEMP] = {"CPU TEMP", "\xC2\xB0" "C", UI_C_SERIES_1},
    [HK_LM_DISKT] = {"DISK TEMP", "\xC2\xB0" "C", UI_C_SERIES_2},
    [HK_LM_DISKPCT] = {"DISK USAGE", "%", UI_C_SERIES_2},
    [HK_LM_RX] = {"RX", "MB/s", UI_C_SERIES_1},
    [HK_LM_TX] = {"TX", "MB/s", UI_C_SERIES_2},
    [HK_LM_UP] = {"UPTIME", "", UI_C_SERIES_1},
};

static int current_slot(void) {
    return (int)ui_current_page() - (int)UI_PAGE_CUSTOM_0;
}

static void metrics_build(metrics_page_t *p, ui_page_id_t page, lv_obj_t *screen, const hk_lpage_t *pg) {
    memset(p, 0, sizeof(*p));
    p->header = ui_header_create(screen, pg->title, UI_RING_MAX);
    const int index = ui_ring_index(page);
    ui_dots_set(p->header.dots, index >= 0 ? ui_ring_count() : 0, index >= 0 ? index : 0);
    ui_register_ring_dots(page, p->header.dots);

    lv_obj_t *card = ui_box(screen, 0, 0, CARD_W, CARD_H);
    lv_obj_add_style(card, &ui_style_info_card, 0);
    lv_obj_align(card, LV_ALIGN_TOP_MID, 0, CARD_Y);
    p->badge = ui_badge_create(card);
    lv_obj_align(p->badge, LV_ALIGN_TOP_RIGHT, -14, 8);
    p->badge_state = -1;

    // One value fills the card's width; two sit side by side, tall; three or four in two rows of two.
    p->count = pg->count;
    const bool tall = pg->count <= 2;
    const int cw = pg->count == 1 ? CARD_W - 24 : (CARD_W - 24 - CELL_GAP) / 2;
    const int ch = tall ? 120 : 76;
    for (int i = 0; i < pg->count; i++) {
        const int m = pg->metrics[i];
        p->metric[i] = (uint8_t)m;
        const int x = 12 + (i % 2) * (cw + CELL_GAP);
        const int y = tall ? 52 : 34 + (i / 2) * (ch + 8);
        lv_obj_t *cell = ui_box(card, x, y, cw, ch);
        lv_obj_add_style(cell, &ui_style_row_card, 0);
        lv_obj_t *dot = ui_box(cell, 12, 12, 10, 10);
        lv_obj_set_style_bg_color(dot, ui_color(METRIC[m].dot), 0);
        lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);
        lv_obj_t *title = lv_label_create(cell);
        lv_obj_add_style(title, &ui_style_metric_label, 0);
        lv_label_set_text(title, METRIC[m].title);
        lv_obj_set_pos(title, 28, 8);
        // Uptime ("12d 5h 3m") is longer than a number, so it uses the smaller value font.
        lv_obj_t *value = lv_label_create(cell);
        lv_obj_add_style(value, &ui_style_value_primary, 0);
        if (m == HK_LM_UP) lv_obj_set_style_text_font(value, ui_font(UI_FONT_25), 0);
        lv_label_set_long_mode(value, LV_LABEL_LONG_MODE_CLIP);
        lv_obj_set_style_text_align(value, LV_TEXT_ALIGN_LEFT, 0);
        lv_obj_set_pos(value, 12, tall ? 50 : 30);
        lv_label_set_text(value, "--");
        p->value[i] = value;
        p->color[i] = UI_C_TEXT_HIGHLIGHT;
        lv_obj_t *unit = lv_label_create(cell);
        lv_obj_add_style(unit, &ui_style_metric_unit, 0);
        lv_label_set_text(unit, METRIC[m].unit);
        lv_obj_align_to(unit, value, LV_ALIGN_OUT_RIGHT_BOTTOM, 4, -6);
        // The unit follows the value's width as it changes.
        lv_obj_set_user_data(value, unit);
    }
}

static const hk_metric_t *metric_of(const hk_state_t *s, int m, bool *available) {
    *available = true;
    switch (m) {
        case HK_LM_CPU: return &s->cpu;
        case HK_LM_MEM: return &s->mem;
        case HK_LM_TEMP: *available = s->temp_available; return &s->temp;
        case HK_LM_DISKT: *available = s->disk_temp_available; return &s->disk_temp;
        case HK_LM_DISKPCT: return &s->disk_pct;
        case HK_LM_RX: return &s->rx_kbps;
        case HK_LM_TX: return &s->tx_kbps;
        default: return &s->uptime;
    }
}

// The info pages' formats: MB/s from kbit/s with 2, 1 or no decimals; whole percent and degrees clamped to 0..100;
// uptime as days, hours and minutes.
static void format_value(int m, float v, char *buf, size_t size) {
    if (m == HK_LM_RX || m == HK_LM_TX) {
        const float mbps = (v > 0.0f ? v : 0.0f) / 8000.0f;
        if (mbps < 10.0f) snprintf(buf, size, "%.2f", (double)mbps);
        else if (mbps < 100.0f) snprintf(buf, size, "%.1f", (double)mbps);
        else snprintf(buf, size, "%.0f", (double)mbps);
    } else if (m == HK_LM_UP) {
        const uint32_t s = v > 0.0f ? (v >= 4294967040.0f ? 4294967040u : (uint32_t)v) : 0u;
        snprintf(buf, size, "%ud %uh %um", (unsigned)(s / 86400u), (unsigned)((s % 86400u) / 3600u),
                 (unsigned)((s % 3600u) / 60u));
    } else {
        if (!(v > 0.0f)) v = 0.0f;
        if (v > 100.0f) v = 100.0f;
        snprintf(buf, size, "%.0f", (double)v);
    }
}

static void metrics_update(metrics_page_t *p, const ui_model_t *m) {
    ui_badge_t first = UI_BADGE_NONE;
    bool any_live = false, same = true;
    for (int i = 0; i < p->count; i++) {
        bool available;
        const hk_metric_t *v = metric_of(&m->state, p->metric[i], &available);
        const ui_badge_t badge = ui_metric_badge(m, v, available);
        if (i == 0) first = badge;
        else if (badge != first) same = false;
        if (badge == UI_BADGE_LIVE) any_live = true;
        char buf[24];
        uint32_t color = UI_C_TEXT_HIGHLIGHT;
        // As on the info pages: "--" with no value, grey when unavailable or stale.
        if (!available || !v->has) {
            snprintf(buf, sizeof(buf), "--");
            if (!available || v->unknown) color = UI_C_GREY;
        } else {
            format_value(p->metric[i], v->value, buf, sizeof(buf));
            if (!hk_metric_live(v, m->now_ms)) color = UI_C_GREY;
        }
        if (strcmp(lv_label_get_text(p->value[i]), buf) != 0) {
            lv_label_set_text(p->value[i], buf);
            lv_obj_t *unit = lv_obj_get_user_data(p->value[i]);
            if (unit != NULL) lv_obj_align_to(unit, p->value[i], LV_ALIGN_OUT_RIGHT_BOTTOM, 4, -6);
        }
        if (color != p->color[i]) {
            p->color[i] = color;
            lv_obj_set_style_text_color(p->value[i], ui_color(color), 0);
        }
    }
    // One badge for the page: the values' own when they agree, LIVE while any value is live.
    const ui_badge_t badge = same || !any_live ? first : UI_BADGE_LIVE;
    if ((int)badge != p->badge_state) {
        p->badge_state = (int)badge;
        ui_badge_set(p->badge, badge);
    }
}

void ui_custom_build(int slot, lv_obj_t *screen, const hk_layout_t *layout) {
    if (slot < 0 || slot >= HK_LAYOUT_PAGES) return;
    const hk_lpage_t *pg = &layout->pages[slot];
    s_kind[slot] = pg->kind;
    const ui_page_id_t page = (ui_page_id_t)(UI_PAGE_CUSTOM_0 + slot);
    if (pg->kind == HK_PAGE_METRICS) {
        metrics_build(&s_metrics[slot], page, screen, pg);
        ui_hint_create(screen, ui_ring_index(page) >= 0 ? "Swipe left/right" : "Swipe up to HOME", 66);
    } else if (pg->kind == HK_PAGE_DOCKER || pg->kind == HK_PAGE_VMS) {
        ui_workloads_custom_build(slot, screen, pg->kind == HK_PAGE_DOCKER, pg->title, layout);
    }
}

static void custom_show(const ui_model_t *m) {
    (void)m;
    const int slot = current_slot();
    if (slot < 0 || slot >= HK_LAYOUT_PAGES) return;
    if (s_kind[slot] == HK_PAGE_METRICS) s_metrics[slot].badge_state = -1;
    else if (s_kind[slot] != HK_PAGE_UNUSED) ui_workloads_custom_show(slot);
}

static void custom_update(const ui_model_t *m) {
    const int slot = current_slot();
    if (slot < 0 || slot >= HK_LAYOUT_PAGES) return;
    if (s_kind[slot] == HK_PAGE_METRICS) metrics_update(&s_metrics[slot], m);
    else if (s_kind[slot] != HK_PAGE_UNUSED) ui_workloads_custom_update(slot, m);
}

// A metrics page in the ring swipes round it; a workload list pages through its deck.
static void custom_gesture(lv_dir_t dir) {
    const int slot = current_slot();
    if (slot < 0 || slot >= HK_LAYOUT_PAGES) return;
    if (s_kind[slot] == HK_PAGE_METRICS) {
        if (dir == LV_DIR_LEFT) ui_show_page(ui_ring_neighbour(ui_current_page(), 1));
        else if (dir == LV_DIR_RIGHT) ui_show_page(ui_ring_neighbour(ui_current_page(), -1));
    } else if (s_kind[slot] != HK_PAGE_UNUSED) {
        ui_workloads_custom_gesture(slot, dir);
    }
}

#define CUSTOM_PAGE(view_name)                                                                                   \
    {                                                                                                            \
        .view = view_name, .create = NULL, .on_show = custom_show, .update = custom_update,                     \
        .on_gesture = custom_gesture,                                                                            \
    }

const ui_page_t ui_page_custom[HK_LAYOUT_PAGES] = {
    CUSTOM_PAGE("PAGE_1"), CUSTOM_PAGE("PAGE_2"), CUSTOM_PAGE("PAGE_3"), CUSTOM_PAGE("PAGE_4"),
    CUSTOM_PAGE("PAGE_5"), CUSTOM_PAGE("PAGE_6"), CUSTOM_PAGE("PAGE_7"), CUSTOM_PAGE("PAGE_8"),
};
