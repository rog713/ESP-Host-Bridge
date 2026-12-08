// Settings_1 (screen brightness, the bezel test) and Settings_2 (host Shutdown and Restart, held to confirm).
// Layout from esphome/packages/ui/pages.yaml (Settings_1 about 520-670, Settings_2 about 670-980).
#include <stdio.h>

#include "ui_internal.h"

// Changed: the command goes out when the bar is full, after this long held (the ESPHome firmware sent it on LVGL's
// 400 ms long press while its bar took 900 ms to fill, so the command went at 44 %).
#define HOLD_MS 900
#define HOLD_TICK_MS 30
#define BUTTON_W 320
#define BUTTON_H 52
#define FILL_INSET 12
// Changed: the "Shutting down..." / "Rebooting..." line clears after this long (the ESPHome firmware left it up
// until the next restart).
#define STATUS_SHOW_MS 10000

// ---- Settings_1: brightness ----------------------------------------------------------------------------------------

// After the slider is let go, the model the UI draws from can still be one refresh behind the last value sent; until it
// catches up (or a second passes) the slider keeps its own value instead of jumping back.
#define SLIDER_SETTLE_MS 1000

static struct {
    lv_obj_t *slider;
    lv_obj_t *value;
    bool held;
    int32_t sent;              // the last value sent, or -1
    uint32_t released_at;
} s1 = {.sent = -1};

#define SETTINGS_PAGES 2   // Settings 1 and 2, swiped between

#define UI_BRIGHT_MIN_ON_SCREEN 10

static void slider_event(lv_event_t *e) {
    const lv_event_code_t code = lv_event_get_code(e);
    if (code == LV_EVENT_PRESSED) {
        s1.held = true;
        ui_set_gesture_capture(true);
    } else if (code == LV_EVENT_RELEASED || code == LV_EVENT_PRESS_LOST) {
        s1.held = false;
        s1.released_at = lv_tick_get();
        ui_set_gesture_capture(false);
    } else if (code == LV_EVENT_VALUE_CHANGED) {
        const int32_t v = lv_slider_get_value(s1.slider);
        s1.sent = v;
        char text[8];
        snprintf(text, sizeof(text), "%d", (int)v);
        ui_set_text(s1.value, text);
        if (ui_env()->set_brightness != NULL) ui_env()->set_brightness((uint8_t)v);
    }
}

static void bezel_clicked(lv_event_t *e) {
    (void)e;
    ui_bezel_show();
}

static void settings_1_create(lv_obj_t *screen) {
    ui_header_t header = ui_header_create(screen, "Settings", SETTINGS_PAGES);
    ui_dots_set(header.dots, SETTINGS_PAGES, 0);
    ui_hint_create(screen, "Swipe left/right", 70);

    lv_obj_t *label = ui_label(screen, UI_FONT_20, UI_C_TEXT_SOFT, "Screen Brightness");
    lv_obj_align(label, LV_ALIGN_TOP_MID, 0, 124);

    s1.slider = lv_slider_create(screen);
    lv_obj_set_size(s1.slider, 236, 10);
    lv_obj_align(s1.slider, LV_ALIGN_TOP_MID, 0, 162);
    // Changed: the slider stops at 10, so a finger at its left end cannot leave the panel dark for good (0 would be
    // saved and applied at every boot). The host can still set 0 (SET BRIGHT).
    lv_slider_set_range(s1.slider, UI_BRIGHT_MIN_ON_SCREEN, 255);
    lv_obj_set_style_bg_color(s1.slider, ui_color(UI_C_PANEL_BG), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(s1.slider, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_bg_color(s1.slider, ui_color(UI_C_SERIES_1), LV_PART_INDICATOR);
    lv_obj_set_style_bg_color(s1.slider, ui_color(UI_C_TEXT_HIGHLIGHT), LV_PART_KNOB);
    lv_obj_set_style_pad_all(s1.slider, 6, LV_PART_KNOB);
    // A finger is wider than a 10 px track: the touch area reaches 20 px above and below it.
    lv_obj_set_ext_click_area(s1.slider, 20);
    lv_obj_add_event_cb(s1.slider, slider_event, LV_EVENT_ALL, NULL);

    s1.value = ui_label(screen, UI_FONT_16, UI_C_TEXT_MUTED, "");
    lv_obj_align(s1.value, LV_ALIGN_TOP_MID, 0, 186);

    lv_obj_t *bezel = lv_obj_create(screen);
    lv_obj_remove_style_all(bezel);
    lv_obj_add_style(bezel, &ui_style_glass_button, 0);
    lv_obj_set_size(bezel, 180, 40);
    lv_obj_align(bezel, LV_ALIGN_TOP_MID, 0, 222);
    lv_obj_remove_flag(bezel, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_center(ui_label(bezel, UI_FONT_16, UI_C_TEXT, "Bezel Test"));
    ui_add_press_style(bezel);
    lv_obj_add_event_cb(bezel, bezel_clicked, LV_EVENT_CLICKED, NULL);
}

static void settings_1_update(const ui_model_t *m) {
    // The slider follows the saved value (changed from the host page too), except while a finger is on it.
    if (s1.held) return;
    const int32_t v = m->settings.bright;
    if (s1.sent >= 0) {
        if (v != s1.sent && lv_tick_elaps(s1.released_at) < SLIDER_SETTLE_MS) return;
        s1.sent = -1;
    }
    if (lv_slider_get_value(s1.slider) != v) lv_slider_set_value(s1.slider, v, LV_ANIM_OFF);
    char text[8];
    snprintf(text, sizeof(text), "%d", (int)v);
    ui_set_text(s1.value, text);
}

static void settings_1_gesture(lv_dir_t dir) {
    if (dir == LV_DIR_LEFT || dir == LV_DIR_RIGHT) ui_show_page(UI_PAGE_SETTINGS_2);
}

const ui_page_t ui_page_settings_1 = {
    .view = "SETTINGS_1",
    .create = settings_1_create,
    .on_show = settings_1_update,
    .update = settings_1_update,
    .on_gesture = settings_1_gesture,
};

// ---- Settings_2: host power ----------------------------------------------------------------------------------------

typedef struct {
    lv_obj_t *button;
    lv_obj_t *fill;
    const char *verb;      // "shutdown" (ui_command)
    const char *status;    // "Shutting down..."
} hold_button_t;

static struct {
    hold_button_t shutdown, restart;
    hold_button_t *holding;   // the button being held, or NULL
    uint32_t hold_start;
    lv_timer_t *timer;
    lv_obj_t *status;
    uint32_t status_since;
    bool status_up;
} s2;

static void hold_stop(void) {
    if (s2.holding != NULL) lv_obj_set_width(s2.holding->fill, 0);
    s2.holding = NULL;
    lv_timer_pause(s2.timer);
}

static void hold_tick(lv_timer_t *t) {
    (void)t;
    if (s2.holding == NULL) return;
    // A hold is a finger kept in place on this page: a swipe, a wandering finger or a page change ends it, so a slow
    // swipe that starts on Shutdown can never send it.
    if (!ui_touch_still() || ui_current_page() != UI_PAGE_SETTINGS_2) {
        hold_stop();
        return;
    }
    const uint32_t held = lv_tick_elaps(s2.hold_start);
    const int32_t full = BUTTON_W - 2 * FILL_INSET;
    if (held < HOLD_MS) {
        lv_obj_set_width(s2.holding->fill, (int32_t)((int64_t)full * held / HOLD_MS));
        return;
    }
    // Held to the end: the bar is full, the command goes once.
    hold_button_t *b = s2.holding;
    lv_obj_set_width(b->fill, full);
    ui_command(b->verb, NULL);
    ui_set_text(s2.status, b->status);
    ui_set_visible(s2.status, true);
    s2.status_up = true;
    s2.status_since = lv_tick_get();
    s2.holding = NULL;
    lv_timer_pause(s2.timer);
}

static void hold_event(lv_event_t *e) {
    hold_button_t *b = lv_event_get_user_data(e);
    const lv_event_code_t code = lv_event_get_code(e);
    if (code == LV_EVENT_PRESSED) {
        // Pressing one button empties the other's bar.
        lv_obj_set_width(s2.shutdown.fill, 0);
        lv_obj_set_width(s2.restart.fill, 0);
        s2.holding = b;
        s2.hold_start = lv_tick_get();
        lv_timer_resume(s2.timer);
    } else if (code == LV_EVENT_RELEASED || code == LV_EVENT_PRESS_LOST) {
        // Let go: before the end nothing is sent; after it, the full bar empties.
        lv_obj_set_width(b->fill, 0);
        if (s2.holding == b) hold_stop();
    }
}

static void hold_button_create(lv_obj_t *screen, hold_button_t *b, const char *text, int y) {
    b->button = lv_obj_create(screen);
    lv_obj_remove_style_all(b->button);
    lv_obj_add_style(b->button, &ui_style_glass_button, 0);
    lv_obj_set_size(b->button, BUTTON_W, BUTTON_H);
    lv_obj_align(b->button, LV_ALIGN_TOP_MID, 0, y);
    lv_obj_remove_flag(b->button, LV_OBJ_FLAG_SCROLLABLE);

    lv_obj_t *label = ui_label(b->button, UI_FONT_25, UI_C_TEXT, text);
    lv_obj_center(label);

    // The progress bar along the button's bottom (pages.yaml: BOTTOM_MID, y -6, 4 px, 0x60A5FA, radius 3).
    // Changed: it fills the button's inner width, not a fixed 368 px wider than the 320 px button.
    b->fill = ui_box(b->button, FILL_INSET, BUTTON_H - 6 - 4, 0, 4);
    lv_obj_set_style_bg_color(b->fill, ui_color(UI_C_HOLD_FILL), 0);
    lv_obj_set_style_bg_opa(b->fill, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(b->fill, 3, 0);

    ui_add_press_style(b->button);
    lv_obj_add_event_cb(b->button, hold_event, LV_EVENT_PRESSED, b);
    lv_obj_add_event_cb(b->button, hold_event, LV_EVENT_RELEASED, b);
    lv_obj_add_event_cb(b->button, hold_event, LV_EVENT_PRESS_LOST, b);
}

static void settings_2_create(lv_obj_t *screen) {
    ui_header_t header = ui_header_create(screen, "Settings", SETTINGS_PAGES);
    ui_dots_set(header.dots, SETTINGS_PAGES, 1);
    ui_hint_create(screen, "Swipe left/right", 66);

    s2.status = ui_label(screen, UI_FONT_16, UI_C_TEXT_SOFT, "");
    lv_obj_align(s2.status, LV_ALIGN_TOP_MID, 0, 70);
    ui_set_visible(s2.status, false);

    s2.shutdown.verb = "shutdown";
    s2.shutdown.status = "Shutting down...";
    s2.restart.verb = "restart";
    s2.restart.status = "Rebooting...";
    hold_button_create(screen, &s2.shutdown, "Shutdown", 104);
    hold_button_create(screen, &s2.restart, "Restart", 192);

    s2.timer = lv_timer_create(hold_tick, HOLD_TICK_MS, NULL);
    lv_timer_pause(s2.timer);
}

static void settings_2_update(const ui_model_t *m) {
    (void)m;
    if (s2.status_up && lv_tick_elaps(s2.status_since) >= STATUS_SHOW_MS) {
        s2.status_up = false;
        ui_set_visible(s2.status, false);
    }
}

static void settings_2_gesture(lv_dir_t dir) {
    if (dir == LV_DIR_LEFT || dir == LV_DIR_RIGHT) ui_show_page(UI_PAGE_SETTINGS_1);
}

const ui_page_t ui_page_settings_2 = {
    .view = "SETTINGS_2",
    .create = settings_2_create,
    .update = settings_2_update,
    .on_gesture = settings_2_gesture,
};
