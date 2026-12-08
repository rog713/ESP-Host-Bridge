// The seven info pages, in swipe order: Network (INFO_1), System (INFO_2), CPU temperature (INFO_3), disk temperature
// (INFO_4), disk usage (INFO_5), Host (INFO_8) and Uptime (INFO_7). Layout and behaviour follow
// esphome/packages/ui/pages.yaml (the Info pages) and the redraw scripts in esphome/packages/core/scripts.yaml; the
// acceptance list is docs/acceptance/pages.md "Info_1" to "Info_7" and behaviour.md section 4.
//
// The five chart pages share one template: header with the seven ring dots, hint, an info card with one or two metric
// blocks, and a chart box holding the plot, the status badge (top right) and, on Network, the scale badge (top left).
//
// Changed: the ESPHome firmware drew each chart on a 334 x 106 lv_canvas (about 70 KB of pixels per page). Here the
// plot is a plain object that draws itself in an LV_EVENT_DRAW_MAIN callback from 48 precomputed pixel rows per
// series, so a chart page costs a few hundred bytes. Only the primitives that touch the area being redrawn are queued.
#include <stdio.h>
#include <string.h>

#include "ui_internal.h"

// ---- Geometry (host-key-base.yaml substitutions; pages.yaml Info pages) ---------------------------------------------

#define CARD_W 386        // INFO_CARD_W
#define CARD_H 206        // INFO_CARD_H_COMPACT
#define CARD_Y 72         // INFO_CARD_Y_COMPACT
#define HINT_Y 66
#define STATS_Y 12        // the stats row inside the card
#define BOX_X 20
#define BOX_Y 88
#define BOX_W 347         // INFO_CHART_BOX_W
#define BOX_H 110         // INFO_CHART_BOX_H
#define PLOT_W 334        // INFO_CHART_CANVAS_W
#define PLOT_H 106        // INFO_CHART_CANVAS_H
#define PLOT_BASE (PLOT_H - 1)
#define NOW_X (PLOT_W - 5)  // the "now" dot sits 5 px in from the right edge, as in the YAML

#define NO_COLOR 0xFFFFFFFFu  // colour cache sentinel: never a real 24-bit colour

// Percent and degrees are stored in tenths: the fixed 0..100 scale.
#define TENTHS_FULL 1000u

// Network chart full-scale steps in kbit/s (scripts.yaml:1521-1524); the scale starts at 8000 (1 MB/s).
static const uint32_t NET_BUCKETS[] = {2000u,   4000u,   8000u,   20000u,   40000u,   80000u,  200000u,
                                       400000u, 800000u, 1000000u, 2000000u, 2500000u, 5000000u};
#define NET_BUCKET_COUNT (sizeof(NET_BUCKETS) / sizeof(NET_BUCKETS[0]))
#define NET_SCALE_START 8000u
#define NET_SHRINK_HOLD_MS 30000u   // the scale steps down only this long after its last change ...
#define NET_SHRINK_PERCENT 45u      // ... and only while the peak is at most this share of it

// ---- Small helpers ---------------------------------------------------------------------------------------------------

// Sets a label's text colour only when it changes: setting a style property invalidates the object even when the
// value is the same, and update() runs a few times a second.
static void set_color(lv_obj_t *obj, uint32_t *cache, uint32_t hex) {
    if (*cache == hex) return;
    *cache = hex;
    lv_obj_set_style_text_color(obj, ui_color(hex), 0);
}

// The same for a badge's state (ui_badge_set also sets a colour).
static void set_badge(lv_obj_t *badge, int *cache, ui_badge_t state) {
    if (*cache == (int)state) return;
    *cache = (int)state;
    ui_badge_set(badge, state);
}

// The info card: panel style, centred under the header, not clickable so swipes reach the screen.
static lv_obj_t *card_create(lv_obj_t *screen) {
    lv_obj_t *card = ui_box(screen, 0, 0, CARD_W, CARD_H);
    lv_obj_add_style(card, &ui_style_info_card, 0);
    lv_obj_align(card, LV_ALIGN_TOP_MID, 0, CARD_Y);
    return card;
}

static void swipe(ui_page_id_t page, lv_dir_t dir) {
    // Left is forward round the ring, right is back (scripts.yaml navigate_info_page). Up is ui_core's.
    if (dir == LV_DIR_LEFT) ui_show_page(ui_ring_neighbour(page, 1));
    else if (dir == LV_DIR_RIGHT) ui_show_page(ui_ring_neighbour(page, -1));
}

// The header with the ring's dots and the hint, common to every info page.
// Changed: the dots follow the layout's ring (contracts/hb1/README.md, "Layouts"): as many as the ring holds, this
// page's place lit, none when the page is not in the ring (ui_show_page sets them). The YAML declared nine dots on
// some pages and rearranged them at runtime (scripts.yaml sync_info_header_dots).
static void page_frame(lv_obj_t *screen, ui_page_id_t page, const char *title) {
    ui_header_t h = ui_header_create(screen, title, UI_RING_MAX);
    const int index = ui_ring_index(page);
    ui_dots_set(h.dots, index >= 0 ? ui_ring_count() : 0, index >= 0 ? index : 0);
    ui_register_ring_dots(page, h.dots);
}

// ---- Chart pages -----------------------------------------------------------------------------------------------------

typedef enum { KIND_NET, KIND_SYS, KIND_CPU_TEMP, KIND_DISK_TEMP, KIND_DISK_PCT } chart_kind_t;

// What the plot draws: nothing (plain box), the grid alone, or the grid with the series.
typedef enum { CHART_EMPTY = 0, CHART_GRID, CHART_FULL } chart_mode_t;

// One metric block in the card's stats row (pages.yaml x positions, card-relative, y below STATS_Y).
typedef struct {
    const char *title;
    const char *unit;
    uint32_t series;      // marker, area and line colour
    uint32_t light;       // the value's colour when live, and the "now" dot's border
    bool alt;             // theme_metric_value_alt instead of _primary
    bool small_unit;      // theme_metric_unit_small (Network) instead of theme_metric_label
    lv_opa_t fill_opa;    // the filled area under the line
    int16_t x_dot, x_title, x_value, w_value, x_unit;
} metric_cfg_t;

typedef struct {
    ui_page_id_t page;
    const char *header;
    chart_kind_t kind;
    int count;            // metric blocks and series: 1 or 2
    metric_cfg_t m[2];
} chart_cfg_t;

// The plot's input: pixel rows (0 top .. PLOT_BASE) for the 48 history samples of each series. Compared whole to
// decide whether the plot needs redrawing, so it is always built zeroed.
typedef struct {
    uint8_t mode;
    uint8_t count;
    uint8_t y[2][HK_HIST_LEN];
} chart_view_t;

typedef struct {
    const chart_cfg_t *cfg;
    lv_obj_t *value[2];
    lv_obj_t *badge;
    lv_obj_t *scale;      // Network only
    lv_obj_t *plot;
    uint32_t value_color[2];
    int badge_state;
    bool scale_shown;
    chart_view_t view;    // what the plot draws now
    uint64_t computed_ms; // when the view was last rebuilt
    bool force;           // rebuild on the next update (page shown)
    uint32_t net_scale;   // Network: full scale in kbit/s
    uint64_t net_scale_ms;// Network: when the scale last changed (0: never)
} chart_page_t;

// What a chart page reads from the model.
typedef struct {
    bool available;             // false: the host says this temperature sensor does not exist
    hk_metric_t combined;       // has: every series has a value; at_ms: the oldest of them (staleness)
    const hk_metric_t *metric[2];
    const hk_hist_t *hist[2];
} chart_data_t;

static void chart_data(const chart_cfg_t *cfg, const ui_model_t *m, chart_data_t *d) {
    const hk_state_t *s = &m->state;
    memset(d, 0, sizeof(*d));
    d->available = true;
    switch (cfg->kind) {
        case KIND_NET:
            d->metric[0] = &s->rx_kbps, d->hist[0] = &s->h_rx;
            d->metric[1] = &s->tx_kbps, d->hist[1] = &s->h_tx;
            break;
        case KIND_SYS:
            d->metric[0] = &s->cpu, d->hist[0] = &s->h_cpu;
            d->metric[1] = &s->mem, d->hist[1] = &s->h_mem;
            break;
        case KIND_CPU_TEMP:
            d->metric[0] = &s->temp, d->hist[0] = &s->h_temp;
            d->available = s->temp_available;
            break;
        case KIND_DISK_TEMP:
            d->metric[0] = &s->disk_temp, d->hist[0] = &s->h_disk_temp;
            d->available = s->disk_temp_available;
            break;
        case KIND_DISK_PCT:
            d->metric[0] = &s->disk_pct, d->hist[0] = &s->h_disk_pct;
            break;
    }
    // Two-series pages count as having data when both have arrived, and go stale with the older one (as the YAML).
    d->combined = *d->metric[0];
    if (cfg->count > 1) {
        const hk_metric_t *b = d->metric[1];
        d->combined.has = d->combined.has && b->has;
        if (b->at_ms < d->combined.at_ms) d->combined.at_ms = b->at_ms;
    }
}

// Megabytes per second from kbit/s: 2 decimals under 10, 1 under 100, none above (scripts.yaml:1613-1618).
static void format_mbps(char *buf, size_t size, float kbps) {
    const float mbps = (kbps > 0.0f ? kbps : 0.0f) / 8000.0f;
    if (mbps < 10.0f) snprintf(buf, size, "%.2f", (double)mbps);
    else if (mbps < 100.0f) snprintf(buf, size, "%.1f", (double)mbps);
    else snprintf(buf, size, "%.0f", (double)mbps);
}

// Whole percent or degrees, clamped to 0..100.
static void format_whole(char *buf, size_t size, float v) {
    if (!(v > 0.0f)) v = 0.0f;  // also catches NaN
    if (v > 100.0f) v = 100.0f;
    snprintf(buf, size, "%.0f", (double)v);
}

// The scale badge text (scripts.yaml:1530-1543 format_scale).
static void format_scale(char *buf, size_t size, uint32_t kbps) {
    const float mbps = (float)kbps / 8000.0f;
    if (mbps >= 1000.0f) {
        const float gbps = mbps / 1000.0f;
        const float whole = (float)(uint32_t)(gbps + 0.5f);
        if (gbps - whole < 0.05f && whole - gbps < 0.05f) snprintf(buf, size, "%.0f GB/s", (double)whole);
        else snprintf(buf, size, "%.1f GB/s", (double)gbps);
    } else {
        const float whole = (float)(uint32_t)(mbps + 0.5f);
        if (mbps >= 100.0f || (mbps - whole < 0.05f && whole - mbps < 0.05f)) {
            snprintf(buf, size, "%.0f MB/s", (double)whole);
        } else if (mbps >= 10.0f) {
            snprintf(buf, size, "%.1f MB/s", (double)mbps);
        } else {
            snprintf(buf, size, "%.2f MB/s", (double)mbps);
        }
    }
}

static uint32_t net_bucket_for(uint32_t kbps) {
    for (size_t i = 0; i < NET_BUCKET_COUNT; i++) {
        if (kbps <= NET_BUCKETS[i]) return NET_BUCKETS[i];
    }
    return NET_BUCKETS[NET_BUCKET_COUNT - 1];
}

// Moves the Network scale (scripts.yaml:1545-1576): up at once when the peak of the history and the current values
// needs a bigger bucket; down only when the peak is at most 45 % of the scale and 30 s have passed since the last move.
static void net_update_scale(chart_page_t *p, const chart_data_t *d, uint64_t now) {
    uint32_t peak = 0;
    for (int s = 0; s < 2; s++) {
        for (int i = 0; i < HK_HIST_LEN; i++) {
            if (d->hist[s]->v[i] > peak) peak = d->hist[s]->v[i];
        }
        const float v = d->metric[s]->value;
        const uint32_t now_v = v > 0.0f ? (v >= 4294967040.0f ? 4294967040u : (uint32_t)(v + 0.5f)) : 0u;
        if (now_v > peak) peak = now_v;
    }
    const uint32_t target = net_bucket_for(peak == 0 ? 1u : peak);
    if (target > p->net_scale) {
        p->net_scale = target;
        p->net_scale_ms = now;
    } else if (target < p->net_scale) {
        const bool low = (uint64_t)peak * 100u <= (uint64_t)p->net_scale * NET_SHRINK_PERCENT;
        const bool held = p->net_scale_ms == 0 || hk_since(now, p->net_scale_ms) > NET_SHRINK_HOLD_MS;
        if (low && held) {
            p->net_scale = target;
            p->net_scale_ms = now;
        }
    }
}

// The plot mode for the current data.
static chart_mode_t chart_mode(const chart_cfg_t *cfg, const chart_data_t *d, const ui_model_t *m) {
    const bool started = d->hist[0]->started && (cfg->count < 2 || d->hist[1]->started);
    if (cfg->kind == KIND_NET) {
        // Network: a plain box until data arrives; when stale the history is still drawn (scripts.yaml:1640-1643).
        return d->combined.has && started ? CHART_FULL : CHART_EMPTY;
    }
    // The others: the grid alone when the sensor is unavailable, data is missing or stale (pages.md Info_2..Info_5).
    if (!d->available || !d->combined.has || !started || !hk_metric_live(&d->combined, m->now_ms)) return CHART_GRID;
    return CHART_FULL;
}

static uint8_t sample_y(uint32_t v, uint32_t full) {
    if (v > full) v = full;
    int32_t y = PLOT_BASE - (int32_t)(((uint64_t)v * (uint64_t)(PLOT_H - 2)) / full);
    if (y < 0) y = 0;
    if (y > PLOT_BASE) y = PLOT_BASE;
    return (uint8_t)y;
}

static void chart_build_view(chart_page_t *p, const chart_data_t *d, chart_mode_t mode, chart_view_t *v) {
    memset(v, 0, sizeof(*v));
    v->mode = (uint8_t)mode;
    if (mode != CHART_FULL) return;
    v->count = (uint8_t)p->cfg->count;
    const uint32_t full = p->cfg->kind == KIND_NET ? p->net_scale : TENTHS_FULL;
    for (int s = 0; s < v->count; s++) {
        for (int i = 0; i < HK_HIST_LEN; i++) v->y[s][i] = sample_y(d->hist[s]->v[i], full);
    }
}

// ---- The plot's drawing --------------------------------------------------------------------------------------------

// Sample i's column: the 48 samples spread over the full width, first at 0, last at PLOT_W - 1.
static int32_t sample_x(int i) {
    return (i * (PLOT_W - 1) + (HK_HIST_LEN - 1) / 2) / (HK_HIST_LEN - 1);
}

// The series' row at column x, interpolated between samples as the YAML's interp_at_x did.
static int32_t row_at(const uint8_t *ys, int32_t x) {
    const int32_t denom = PLOT_W - 1;
    const int32_t n = x * (HK_HIST_LEN - 1);
    const int32_t i0 = n / denom;
    const int32_t frac = n - i0 * denom;
    const int32_t i1 = i0 < HK_HIST_LEN - 1 ? i0 + 1 : i0;
    return ys[i0] + (((int32_t)ys[i1] - (int32_t)ys[i0]) * frac) / denom;
}

static bool touches(const lv_area_t *clip, int32_t x1, int32_t y1, int32_t x2, int32_t y2) {
    return x2 >= clip->x1 && x1 <= clip->x2 && y2 >= clip->y1 && y1 <= clip->y2;
}

// Queues a line only when it reaches the area being redrawn: LVGL allocates a task for every primitive.
static void plot_line(lv_layer_t *layer, lv_draw_line_dsc_t *dsc, int32_t x1, int32_t y1, int32_t x2, int32_t y2) {
    const int32_t w = dsc->width;
    if (!touches(&layer->_clip_area, LV_MIN(x1, x2) - w, LV_MIN(y1, y2) - w, LV_MAX(x1, x2) + w, LV_MAX(y1, y2) + w)) {
        return;
    }
    dsc->p1.x = x1;
    dsc->p1.y = y1;
    dsc->p2.x = x2;
    dsc->p2.y = y2;
    lv_draw_line(layer, dsc);
}

static void plot_draw(lv_event_t *e) {
    const chart_page_t *p = lv_event_get_user_data(e);
    const chart_view_t *v = &p->view;
    if (v->mode == CHART_EMPTY) return;
    lv_layer_t *layer = lv_event_get_layer(e);
    lv_area_t a;
    lv_obj_get_coords(lv_event_get_current_target_obj(e), &a);
    const lv_area_t *clip = &layer->_clip_area;
    const int32_t ox = a.x1, oy = a.y1;

    // Two faint guides at a third and two thirds, and a firmer baseline (scripts.yaml:1689-1710).
    lv_draw_line_dsc_t grid;
    lv_draw_line_dsc_init(&grid);
    grid.width = 1;
    grid.color = ui_color(UI_C_GRID);
    grid.opa = LV_OPA_60;
    for (int k = 1; k <= 2; k++) {
        const int32_t y = oy + PLOT_H * k / 3;
        plot_line(layer, &grid, ox, y, ox + PLOT_W - 1, y);
    }
    grid.opa = LV_OPA_90;
    plot_line(layer, &grid, ox, oy + PLOT_BASE, ox + PLOT_W - 1, oy + PLOT_BASE);
    if (v->mode != CHART_FULL) return;

    // Filled areas first: one column per pixel from the line down to the baseline, as the YAML drew them, with runs
    // of equal height merged into one rectangle. Only the columns inside the redrawn area.
    const int32_t col_from = LV_MAX(clip->x1 - ox, 0);
    const int32_t col_to = LV_MIN(clip->x2 - ox, PLOT_W - 1);
    for (int s = 0; s < v->count; s++) {
        lv_draw_fill_dsc_t fill;
        lv_draw_fill_dsc_init(&fill);
        fill.color = ui_color(p->cfg->m[s].series);
        fill.opa = p->cfg->m[s].fill_opa;
        int32_t x = col_from;
        while (x <= col_to) {
            const int32_t y = row_at(v->y[s], x);
            int32_t end = x;
            while (end + 1 <= col_to && row_at(v->y[s], end + 1) == y) end++;
            if (y < PLOT_BASE) {
                const lv_area_t r = {ox + x, oy + y, ox + end, oy + PLOT_BASE};
                if (touches(clip, r.x1, r.y1, r.x2, r.y2)) lv_draw_fill(layer, &fill, &r);
            }
            x = end + 1;
        }
    }

    // Then a 2 px line per series through the samples (the YAML's 2 px steps traced the same straight segments).
    for (int s = 0; s < v->count; s++) {
        lv_draw_line_dsc_t line;
        lv_draw_line_dsc_init(&line);
        line.width = 2;
        line.color = ui_color(p->cfg->m[s].series);
        line.opa = LV_OPA_COVER;
        line.round_start = 1;
        line.round_end = 1;
        for (int i = 0; i + 1 < HK_HIST_LEN; i++) {
            plot_line(layer, &line, ox + sample_x(i), oy + v->y[s][i], ox + sample_x(i + 1), oy + v->y[s][i + 1]);
        }
    }

    // A round "now" dot per series near the right edge (scripts.yaml:1767-1787).
    for (int s = 0; s < v->count; s++) {
        const int32_t y = oy + row_at(v->y[s], NOW_X);
        const lv_area_t r = {ox + NOW_X - 4, y - 4, ox + NOW_X + 4, y + 4};
        if (!touches(clip, r.x1, r.y1, r.x2, r.y2)) continue;
        lv_draw_rect_dsc_t dot;
        lv_draw_rect_dsc_init(&dot);
        dot.radius = 6;
        dot.bg_color = ui_color(p->cfg->m[s].series);
        dot.bg_opa = LV_OPA_COVER;
        dot.border_width = 2;
        dot.border_color = ui_color(p->cfg->m[s].light);
        dot.border_opa = LV_OPA_COVER;
        lv_draw_rect(layer, &dot, &r);
    }
}

// ---- Chart page template ---------------------------------------------------------------------------------------------

static void chart_create(chart_page_t *p, lv_obj_t *screen) {
    const chart_cfg_t *cfg = p->cfg;
    page_frame(screen, cfg->page, cfg->header);
    ui_hint_create(screen, "Swipe left/right", HINT_Y);
    lv_obj_t *card = card_create(screen);

    for (int i = 0; i < cfg->count; i++) {
        const metric_cfg_t *mc = &cfg->m[i];
        lv_obj_t *dot = ui_box(card, mc->x_dot, STATS_Y + 10, 10, 10);
        lv_obj_set_style_bg_color(dot, ui_color(mc->series), 0);
        lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);

        lv_obj_t *title = lv_label_create(card);
        lv_obj_add_style(title, &ui_style_metric_label, 0);
        lv_label_set_text(title, mc->title);
        lv_obj_set_pos(title, mc->x_title, STATS_Y + 6);

        lv_obj_t *value = lv_label_create(card);
        lv_obj_add_style(value, mc->alt ? &ui_style_value_alt : &ui_style_value_primary, 0);
        lv_label_set_long_mode(value, LV_LABEL_LONG_MODE_CLIP);
        lv_obj_set_width(value, mc->w_value);
        lv_obj_set_pos(value, mc->x_value, STATS_Y + 26);
        lv_label_set_text(value, "--");
        p->value[i] = value;
        p->value_color[i] = mc->light;

        lv_obj_t *unit = lv_label_create(card);
        lv_obj_add_style(unit, mc->small_unit ? &ui_style_metric_unit : &ui_style_metric_label, 0);
        lv_label_set_text(unit, mc->unit);
        lv_obj_set_pos(unit, mc->x_unit, STATS_Y + 40);
    }

    lv_obj_t *box = ui_box(card, BOX_X, BOX_Y, BOX_W, BOX_H);
    lv_obj_add_style(box, &ui_style_chart_box, 0);

    // The plot: an opaque chart-blue rectangle where the YAML's canvas was, drawn by plot_draw.
    p->plot = ui_box(box, 0, 0, PLOT_W, PLOT_H);
    lv_obj_align(p->plot, LV_ALIGN_CENTER, 0, 0);
    lv_obj_set_style_bg_color(p->plot, ui_color(UI_C_CHART_BG), 0);
    lv_obj_set_style_bg_opa(p->plot, LV_OPA_COVER, 0);
    lv_obj_add_event_cb(p->plot, plot_draw, LV_EVENT_DRAW_MAIN, p);

    p->badge = ui_badge_create(box);
    lv_obj_align(p->badge, LV_ALIGN_TOP_RIGHT, -8, 8);
    p->badge_state = -1;  // "NO DATA" until the first update

    if (cfg->kind == KIND_NET) {
        // theme_scale_badge: the neutral badge with soft text; hidden until there is data.
        p->scale = ui_badge_create(box);
        lv_obj_set_style_text_color(p->scale, ui_color(UI_C_TEXT_SOFT), 0);
        lv_obj_align(p->scale, LV_ALIGN_TOP_LEFT, 8, 8);
        lv_obj_add_flag(p->scale, LV_OBJ_FLAG_HIDDEN);
        p->net_scale = NET_SCALE_START;
    }
    p->force = true;
}

static void chart_show(chart_page_t *p) {
    p->force = true;  // the YAML redrew on every page load
}

static void chart_update(chart_page_t *p, const ui_model_t *m) {
    const chart_cfg_t *cfg = p->cfg;
    chart_data_t d;
    chart_data(cfg, m, &d);
    const bool has = d.combined.has;
    const bool stale = has && !hk_metric_live(&d.combined, m->now_ms);

    // Values. Changed (bug fix): with no data every value reads "--"; the ESPHome firmware showed "0" for CPU,
    // memory and disk usage. Stale values keep the last number in grey. An unavailable temperature reads "--" in grey.
    for (int i = 0; i < cfg->count; i++) {
        char buf[16];
        uint32_t color = cfg->m[i].light;
        if (!d.available) {
            snprintf(buf, sizeof(buf), "--");
            color = UI_C_GREY;
        } else if (!has) {
            snprintf(buf, sizeof(buf), "--");
        } else {
            if (cfg->kind == KIND_NET) format_mbps(buf, sizeof(buf), d.metric[i]->value);
            else format_whole(buf, sizeof(buf), d.metric[i]->value);
            if (stale) color = UI_C_GREY;
        }
        ui_set_text(p->value[i], buf);
        set_color(p->value[i], &p->value_color[i], color);
    }

    set_badge(p->badge, &p->badge_state, ui_metric_badge(m, &d.combined, d.available));

    // The plot: rebuilt at most once a second (the history moves once a second), at once when the page is shown or
    // the mode changes (live -> stale, data arriving); redrawn only when what it shows has changed.
    const chart_mode_t mode = chart_mode(cfg, &d, m);
    const bool due = p->force || mode != (chart_mode_t)p->view.mode || hk_since(m->now_ms, p->computed_ms) >= 1000;
    if (!due) return;
    p->force = false;
    p->computed_ms = m->now_ms;

    if (cfg->kind == KIND_NET) {
        const bool show_scale = has;
        if (has) {
            net_update_scale(p, &d, m->now_ms);
            char buf[24];
            format_scale(buf, sizeof(buf), p->net_scale);
            ui_set_text(p->scale, buf);
        }
        if (show_scale != p->scale_shown) {
            p->scale_shown = show_scale;
            ui_set_visible(p->scale, show_scale);
        }
    }

    chart_view_t view;
    chart_build_view(p, &d, mode, &view);
    if (memcmp(&view, &p->view, sizeof(view)) != 0) {
        p->view = view;
        lv_obj_invalidate(p->plot);
    }
}

// The five chart pages: config, state and the page entry points.
#define S1 UI_C_SERIES_1
#define S2 UI_C_SERIES_2
#define LIGHT_1 UI_C_TEXT_HIGHLIGHT
#define LIGHT_2 UI_C_TEXT_ALT

static const chart_cfg_t CFG_NET = {
    UI_PAGE_INFO_NETWORK, "NETWORK", KIND_NET, 2,
    {{"RX", "MB/s", S1, LIGHT_1, false, true, LV_OPA_50, 25, 42, 42, 68, 114},
     {"TX", "MB/s", S2, LIGHT_2, true, true, LV_OPA_40, 208, 226, 218, 68, 290}},
};
static const chart_cfg_t CFG_SYS = {
    UI_PAGE_INFO_SYSTEM, "SYSTEM", KIND_SYS, 2,
    {{"CPU", "%", S1, LIGHT_1, false, false, LV_OPA_50, 25, 42, 42, 62, 108},
     {"MEMORY", "%", S2, LIGHT_2, true, false, LV_OPA_40, 208, 226, 226, 52, 282}},
};
static const chart_cfg_t CFG_CPU_TEMP = {
    UI_PAGE_INFO_CPU_TEMP, "CPU TEMP", KIND_CPU_TEMP, 1,
    {{"CPU TEMP", "\xC2\xB0" "C", S1, LIGHT_1, false, false, LV_OPA_50, 25, 42, 42, 62, 108}},
};
static const chart_cfg_t CFG_DISK_TEMP = {
    UI_PAGE_INFO_DISK_TEMP, "DISK TEMP", KIND_DISK_TEMP, 1,
    {{"DISK TEMP", "\xC2\xB0" "C", S2, LIGHT_2, true, false, LV_OPA_50, 25, 42, 42, 62, 108}},
};
static const chart_cfg_t CFG_DISK_PCT = {
    UI_PAGE_INFO_DISK_USAGE, "DISK USAGE", KIND_DISK_PCT, 1,
    {{"DISK USAGE", "%", S1, LIGHT_1, false, false, LV_OPA_50, 25, 42, 42, 62, 108}},
};

#define CHART_PAGE(name, config, view_name)                                     \
    static chart_page_t s_##name = {.cfg = &config};                         \
    static void name##_create(lv_obj_t *screen) {                            \
        chart_create(&s_##name, screen);                                     \
    }                                                                        \
    static void name##_show(const ui_model_t *m) {                           \
        (void)m;                                                             \
        chart_show(&s_##name);                                               \
    }                                                                        \
    static void name##_update(const ui_model_t *m) {                         \
        chart_update(&s_##name, m);                                          \
    }                                                                        \
    static void name##_gesture(lv_dir_t dir) {                               \
        swipe(config.page, dir);                                             \
    }                                                                        \
    const ui_page_t ui_page_info_##name = {                                  \
        .view = view_name,                                                   \
        .create = name##_create,                                             \
        .on_show = name##_show,                                              \
        .update = name##_update,                                             \
        .on_gesture = name##_gesture,                                        \
    };

CHART_PAGE(network, CFG_NET, "INFO_1")
CHART_PAGE(system, CFG_SYS, "INFO_2")
CHART_PAGE(cpu_temp, CFG_CPU_TEMP, "INFO_3")
CHART_PAGE(disk_temp, CFG_DISK_TEMP, "INFO_4")
CHART_PAGE(disk_usage, CFG_DISK_PCT, "INFO_5")

// ---- Host (INFO_8) ---------------------------------------------------------------------------------------------------

static struct {
    lv_obj_t *name, *ip;
    uint32_t name_color, ip_color;
} s_host;

// A row label and its right-aligned value (pages.yaml:2237-2279, positions inside the box).
static lv_obj_t *host_row(lv_obj_t *box, const char *label, int y, lv_label_long_mode_t mode) {
    lv_obj_t *title = lv_label_create(box);
    lv_obj_add_style(title, &ui_style_metric_label, 0);
    lv_obj_set_width(title, 100);
    lv_obj_set_pos(title, 14, y + 6);
    lv_label_set_text(title, label);

    lv_obj_t *value = ui_label(box, UI_FONT_25, UI_C_TEXT_HIGHLIGHT, "--");
    lv_obj_set_style_text_align(value, LV_TEXT_ALIGN_RIGHT, 0);
    lv_label_set_long_mode(value, mode);
    lv_obj_set_width(value, 212);
    lv_obj_set_pos(value, 120, y);
    return value;
}

static void host_create(lv_obj_t *screen) {
    page_frame(screen, UI_PAGE_INFO_HOST, "HOST");
    ui_hint_create(screen, "Swipe left/right", HINT_Y);
    lv_obj_t *card = card_create(screen);
    lv_obj_t *box = ui_box(card, BOX_X, 32, BOX_W, 142);
    lv_obj_add_style(box, &ui_style_chart_box, 0);

    s_host.name = host_row(box, "HOST NAME", 12, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_t *divider = ui_box(box, 14, 68, 318, 1);
    lv_obj_set_style_bg_color(divider, ui_color(0x1E293B), 0);
    lv_obj_set_style_bg_opa(divider, LV_OPA_COVER, 0);
    s_host.ip = host_row(box, "HOST IP", 86, LV_LABEL_LONG_MODE_CLIP);
    s_host.name_color = UI_C_TEXT_HIGHLIGHT;
    s_host.ip_color = UI_C_TEXT_HIGHLIGHT;
}

// Trims spaces and tabs; a blank or "--" value becomes "--" (scripts.yaml:492-497).
static void host_clean(char *out, size_t size, const char *in) {
    while (*in == ' ' || *in == '\t') in++;
    size_t n = strlen(in);
    while (n > 0 && (in[n - 1] == ' ' || in[n - 1] == '\t')) n--;
    if (n == 0 || (n == 2 && in[0] == '-' && in[1] == '-')) {
        snprintf(out, size, "--");
        return;
    }
    snprintf(out, size, "%.*s", (int)n, in);
}

static void host_update(const ui_model_t *m) {
    const hk_state_t *s = &m->state;
    char buf[64];
    // No badge and no staleness: "Waiting" in grey until a name arrives; the address reads "--" until one arrives.
    const bool have_name = s->host_name[0] != '\0';
    if (have_name) host_clean(buf, sizeof(buf), s->host_name);
    else snprintf(buf, sizeof(buf), "Waiting");
    ui_set_text(s_host.name, buf);
    host_clean(buf, sizeof(buf), s->host_ip);
    ui_set_text(s_host.ip, buf);
    // Both values share the colour, as the YAML: light once a name has arrived, grey before.
    const uint32_t color = have_name ? UI_C_TEXT_HIGHLIGHT : UI_C_GREY;
    set_color(s_host.name, &s_host.name_color, color);
    set_color(s_host.ip, &s_host.ip_color, color);
}

static void host_gesture(lv_dir_t dir) {
    swipe(UI_PAGE_INFO_HOST, dir);
}

const ui_page_t ui_page_info_host = {
    .view = "INFO_8",
    .create = host_create,
    .update = host_update,
    .on_gesture = host_gesture,
};

// ---- Uptime (INFO_7) -------------------------------------------------------------------------------------------------

static struct {
    lv_obj_t *value, *badge;
    uint32_t color;
    int badge_state;
} s_uptime;

static void uptime_create(lv_obj_t *screen) {
    page_frame(screen, UI_PAGE_INFO_UPTIME, "UPTIME");
    ui_hint_create(screen, "Swipe left/right", HINT_Y);
    lv_obj_t *card = card_create(screen);
    s_uptime.value = ui_label(card, UI_FONT_34, UI_C_TEXT_ALT, "--");
    lv_obj_set_style_text_align(s_uptime.value, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(s_uptime.value, LV_ALIGN_CENTER, 0, 0);
    s_uptime.color = UI_C_TEXT_ALT;
    s_uptime.badge = ui_badge_create(card);
    lv_obj_align(s_uptime.badge, LV_ALIGN_TOP_RIGHT, -8, 8);
    s_uptime.badge_state = -1;
}

static void uptime_update(const ui_model_t *m) {
    const hk_metric_t *up = &m->state.uptime;
    char buf[32];
    uint32_t color = UI_C_TEXT_ALT;
    if (up->has) {
        const float v = up->value;
        const uint32_t s = v > 0.0f ? (v >= 4294967040.0f ? 4294967040u : (uint32_t)v) : 0u;
        snprintf(buf, sizeof(buf), "%ud %uh %um", (unsigned)(s / 86400u), (unsigned)((s % 86400u) / 3600u),
                 (unsigned)((s % 3600u) / 60u));
        if (!hk_metric_live(up, m->now_ms)) color = UI_C_GREY;
    } else {
        // Changed: "--" before any uptime has arrived; the ESPHome firmware showed "0d 0h 0m".
        snprintf(buf, sizeof(buf), "--");
    }
    ui_set_text(s_uptime.value, buf);
    set_color(s_uptime.value, &s_uptime.color, color);
    set_badge(s_uptime.badge, &s_uptime.badge_state, ui_metric_badge(m, up, true));
}

static void uptime_gesture(lv_dir_t dir) {
    swipe(UI_PAGE_INFO_UPTIME, dir);
}

const ui_page_t ui_page_info_uptime = {
    .view = "INFO_7",
    .create = uptime_create,
    .update = uptime_update,
    .on_gesture = uptime_gesture,
};
