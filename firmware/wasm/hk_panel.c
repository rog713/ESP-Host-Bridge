// The display panel's engine for the Host Bridge web page: the display's own ui/ and state/ code, compiled to
// WebAssembly by firmware/wasm/build.py, fed the HB1 lines Host Bridge sends the display, and drawing what the
// display would draw. Never part of a display image.
//
// The API is a model and a picture, nothing about the page around it: lines and times go in (hkp_feed, hkp_advance),
// a page is chosen by its VIEW name (hkp_show), and out come the pixels (hkp_render, hkp_frame565) and what was drawn
// where (hkp_hits), so a page editor can later sit on top and hit-test what it draws. Times are the caller's clock in
// milliseconds (any origin, never going back). All strings are UTF-8.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hb1.h"
#include "hk_ctl.h"
#include "hk_layout.h"
#include "hk_settings.h"
#include "hk_state.h"
#include "lvgl.h"
#include "ui.h"

#define TICK_MS 100ULL                   // the display's control task runs every 100 ms
#define CATCH_UP_MAX_MS (15ULL * 60 * 1000)  // a longer gap is skipped in one step, not replayed tick by tick

static uint16_t s_draw[UI_W * UI_H];     // LVGL's draw buffer: the whole screen at once
static uint16_t s_fb[UI_W * UI_H];       // the last picture, RGB565 as the display draws it
static uint8_t s_rgba[UI_W * UI_H * 4];  // the same as RGBA for a canvas
static ui_model_t s_model;
static hk_wifi_status_t s_wifi;
static uint64_t s_ctl_ms;                // the control ticks have run up to here
static uint32_t s_lv_tick;
static uint64_t s_lv_last_ms;
static bool s_ready;
static char s_text[256];
static char *s_hits;
static size_t s_hits_len, s_hits_cap;

static uint32_t tick_cb(void) {
    return s_lv_tick;
}

static void flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px) {
    const int w = lv_area_get_width(area);
    const uint16_t *src = (const uint16_t *)px;
    for (int y = area->y1; y <= area->y2; y++) {
        memcpy(&s_fb[y * UI_W + area->x1], src, (size_t)w * 2);
        src += w;
    }
    lv_display_flush_ready(disp);
}

// The panel takes no touches and sends nothing: every UI callback does nothing.
static void env_command(const char *verb, const char *target) { (void)verb; (void)target; }
static void env_view(const char *view) { (void)view; }
static void env_bright(uint8_t level) { (void)level; }
static void env_noop(void) {}

static const ui_env_t ENV = {
    .command = env_command,
    .set_view = env_view,
    .set_brightness = env_bright,
    .wake_host = env_noop,
    .dismiss_offline = env_noop,
    .hide_boot_screen = env_noop,
    .start_screensaver = env_noop,
};

// The panel shows the page, never the screensaver or sleep: the display's own idle timers are its business.
static void keep_awake(uint64_t now) {
    s_model.ctl.disp = HK_DISP_AWAKE;
    s_model.ctl.last_touch_ms = now;
    s_model.ctl.hints_dismissed = true;
}

// Starts again with a display that has heard nothing, at time now_ms.
void hkp_reset(double now_ms) {
    const uint64_t now = (uint64_t)now_ms;
    memset(&s_model, 0, sizeof(s_model));
    memset(&s_wifi, 0, sizeof(s_wifi));
    s_wifi.last_reason = -1;
    hk_state_init(&s_model.state);
    hk_settings_defaults(&s_model.settings);
    hk_ctl_init(&s_model.ctl, now);
    keep_awake(now);
    s_model.now_ms = now;
    s_model.update_percent = -1;
    s_ctl_ms = now;
    if (s_ready) {
        ui_update(&s_model);
        ui_show_view("HOME");
    }
}

// Once, before anything else. Returns 1.
int hkp_init(double now_ms) {
    if (s_ready) return 1;
    lv_init();
    lv_tick_set_cb(tick_cb);
    lv_display_t *disp = lv_display_create(UI_W, UI_H);
    lv_display_set_color_format(disp, LV_COLOR_FORMAT_RGB565);
    lv_display_set_buffers(disp, s_draw, NULL, sizeof(s_draw), LV_DISPLAY_RENDER_MODE_FULL);
    lv_display_set_flush_cb(disp, flush_cb);
    hkp_reset(now_ms);
    ui_init(&ENV, &s_model);
    s_ready = true;
    return 1;
}

// One line as the display would receive it at now_ms: a frame Host Bridge sent (HELLO, SYS, WORK, ...), or a frame
// the display sent that tells its own settings (CFG). Returns the state's change bits.
unsigned hkp_feed(const char *line, double now_ms) {
    const uint64_t now = (uint64_t)now_ms;
    if (line == NULL) return 0;
    char type[12] = "";
    if (hb1_is_frame(line)) hb1_get(line, "T", type, sizeof(type));
    if (strcmp(type, "CFG") == 0) {
        hk_settings_apply_set(&s_model.settings, line);
        return 0;
    }
    if (strcmp(type, "VIEW") == 0 || strcmp(type, "DEV") == 0 || strcmp(type, "NET") == 0 ||
        strcmp(type, "SHOT") == 0 || strcmp(type, "CMD") == 0) {
        return 0;   // the display's own frames: nothing the display itself would read
    }
    if (strcmp(type, "LAYOUT") == 0) {
        // A layout Host Bridge sends: received and checked as the display does, and drawn when it is whole and good
        // (a refused one changes nothing here either). The answer is the display's to send, so it is dropped.
        static hk_layout_rx_t rx;
        static hk_layout_t layout;
        static bool rx_ready;
        char answer[200];
        if (!rx_ready) {
            hk_layout_rx_init(&rx);
            rx_ready = true;
        }
        if (hk_layout_rx_line(&rx, line, now, &layout, answer, sizeof(answer)) == HK_LRX_LAYOUT) ui_set_layout(&layout);
        return 0;
    }
    const uint32_t changes = hk_state_on_line(&s_model.state, line, now);
    hk_ctl_on_line(&s_model.ctl, &s_model.state, changes, now);
    keep_awake(now);
    return changes;
}

// Runs the display's control ticks (every 100 ms: histories once a second, the host offline timing) up to now_ms.
void hkp_advance(double now_ms) {
    const uint64_t now = (uint64_t)now_ms;
    if (now <= s_ctl_ms) return;
    if (now - s_ctl_ms > CATCH_UP_MAX_MS) s_ctl_ms = now - CATCH_UP_MAX_MS;
    while (s_ctl_ms + TICK_MS <= now) {
        s_ctl_ms += TICK_MS;
        keep_awake(s_ctl_ms);
        hk_ctl_tick(&s_model.ctl, &s_model.state, &s_model.settings, &s_wifi, s_ctl_ms);
    }
    keep_awake(now);
}

// One history step, exactly as hk_state_tick_1s (for replaying the Mac renders' scenes, which tick by hand).
void hkp_tick_1s(double now_ms) {
    hk_state_tick_1s(&s_model.state, (uint64_t)now_ms);
}

// Draws from a layout (contracts/hb1/README.md, "Layouts"): the text exactly as Host Bridge would send it, checked as
// the display checks it. "" puts the built-in default back. Returns "" when it is drawn from, else "CODE\tmessage"
// (the contract's code) and nothing changes. The page on screen stays if the layout has it, else HOME.
const char *hkp_layout(const char *text) {
    static hk_layout_t layout;
    if (text == NULL || text[0] == '\0') {
        ui_set_layout(NULL);
        s_text[0] = '\0';
        return s_text;
    }
    char msg[96];
    const hk_layout_code_t code = hk_layout_parse(text, strlen(text), &layout, msg, sizeof(msg));
    if (code != HK_LAYOUT_OK) {
        snprintf(s_text, sizeof(s_text), "%s\t%s", hk_layout_code_name(code), msg);
        return s_text;
    }
    ui_set_layout(&layout);
    s_text[0] = '\0';
    return s_text;
}

// Shows a page by its VIEW name ("HOME", "DOCKER", "INFO_2", ...). Returns 0 for a name no page has.
int hkp_show(const char *view) {
    return ui_show_view(view) ? 1 : 0;
}

const char *hkp_view(void) {
    return ui_current_view();
}

// "PAGE\tLAYERS" as a screenshot from the display would report them (contracts/hb1/README.md, "Screenshots").
const char *hkp_describe(void) {
    char page[24], layers[96];
    ui_describe(page, sizeof(page), layers, sizeof(layers));
    snprintf(s_text, sizeof(s_text), "%s\t%s", page, layers);
    return s_text;
}

// Draws the model as it stands at now_ms. Returns the picture as RGBA, UI_W x UI_H, the same colours as the firmware's
// Mac renders (each RGB565 channel scaled to 8 bits).
uint8_t *hkp_render(double now_ms) {
    const uint64_t now = (uint64_t)now_ms;
    s_model.now_ms = now;
    // LVGL's own clock follows the caller's, at most a few seconds a step.
    const uint64_t step = s_lv_last_ms == 0 || now < s_lv_last_ms ? 0 : now - s_lv_last_ms;
    s_lv_tick += (uint32_t)(step > 5000 ? 5000 : step);
    s_lv_last_ms = now;
    ui_update(&s_model);
    lv_timer_handler();
    lv_obj_invalidate(lv_screen_active());
    lv_refr_now(NULL);
    for (int i = 0; i < UI_W * UI_H; i++) {
        const uint16_t c = s_fb[i];
        s_rgba[i * 4 + 0] = (uint8_t)(((c >> 11) & 0x1F) * 255 / 31);
        s_rgba[i * 4 + 1] = (uint8_t)(((c >> 5) & 0x3F) * 255 / 63);
        s_rgba[i * 4 + 2] = (uint8_t)((c & 0x1F) * 255 / 31);
        s_rgba[i * 4 + 3] = 255;
    }
    return s_rgba;
}

// The last picture as RGB565, the display's own pixels (for exact comparison with a screenshot).
uint16_t *hkp_frame565(void) {
    return s_fb;
}

int hkp_width(void) {
    return UI_W;
}

int hkp_height(void) {
    return UI_H;
}

// ---- What was drawn where ------------------------------------------------------------------------------------------

static void out(const char *text, size_t len) {
    if (s_hits_len + len + 1 > s_hits_cap) {
        size_t cap = s_hits_cap ? s_hits_cap : 16384;
        while (cap < s_hits_len + len + 1) cap *= 2;
        char *grown = realloc(s_hits, cap);
        if (grown == NULL) return;
        s_hits = grown;
        s_hits_cap = cap;
    }
    memcpy(s_hits + s_hits_len, text, len);
    s_hits_len += len;
    s_hits[s_hits_len] = '\0';
}

static void out_str(const char *text) {
    out(text, strlen(text));
}

static void out_json_string(const char *text) {
    out("\"", 1);
    for (const unsigned char *p = (const unsigned char *)text; p != NULL && *p != '\0'; p++) {
        char esc[8];
        if (*p == '"' || *p == '\\') {
            esc[0] = '\\';
            esc[1] = (char)*p;
            out(esc, 2);
        } else if (*p < 0x20) {
            snprintf(esc, sizeof(esc), "\\u%04x", *p);
            out(esc, 6);
        } else {
            out((const char *)p, 1);
        }
    }
    out("\"", 1);
}

static int s_hit_count;

// Every visible object with a size, depth first: its box on screen, its kind, whether it takes taps, its text.
static void walk(lv_obj_t *obj, const char *layer, int depth) {
    if (obj == NULL || lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN) || s_hit_count >= 2000) return;
    lv_area_t a;
    lv_obj_get_coords(obj, &a);
    const bool on_screen = a.x2 >= 0 && a.y2 >= 0 && a.x1 < UI_W && a.y1 < UI_H && a.x2 >= a.x1 && a.y2 >= a.y1;
    if (on_screen && depth > 0) {
        const bool label = lv_obj_check_type(obj, &lv_label_class);
        const char *kind = label ? "label" : lv_obj_check_type(obj, &lv_slider_class) ? "slider"
                         : lv_obj_check_type(obj, &lv_chart_class) ? "chart" : lv_obj_check_type(obj, &lv_bar_class) ? "bar"
                         : "box";
        char head[200];
        snprintf(head, sizeof(head), "%s{\"layer\":\"%s\",\"depth\":%d,\"kind\":\"%s\",\"x\":%d,\"y\":%d,\"w\":%d,\"h\":%d,"
                 "\"tap\":%d", s_hit_count > 0 ? "," : "", layer, depth, kind, (int)a.x1, (int)a.y1,
                 (int)lv_area_get_width(&a), (int)lv_area_get_height(&a), lv_obj_has_flag(obj, LV_OBJ_FLAG_CLICKABLE) ? 1 : 0);
        out_str(head);
        if (label) {
            out_str(",\"text\":");
            out_json_string(lv_label_get_text(obj));
        }
        out_str("}");
        s_hit_count++;
    }
    const uint32_t n = lv_obj_get_child_count(obj);
    for (uint32_t i = 0; i < n; i++) walk(lv_obj_get_child(obj, (int32_t)i), layer, depth + 1);
}

// JSON: {"page": VIEW, "layers": LAYERS, "hits": [{layer, depth, kind, x, y, w, h, tap, text?}, ...]}, in drawing
// order (later entries are drawn over earlier ones), as of the last hkp_render.
const char *hkp_hits(void) {
    s_hits_len = 0;
    s_hit_count = 0;
    char page[24], layers[96];
    ui_describe(page, sizeof(page), layers, sizeof(layers));
    out_str("{\"page\":");
    out_json_string(page);
    out_str(",\"layers\":");
    out_json_string(layers);
    out_str(",\"hits\":[");
    walk(lv_screen_active(), "page", 0);
    walk(lv_layer_top(), "top", 0);
    out_str("]}");
    return s_hits != NULL ? s_hits : "{}";
}
