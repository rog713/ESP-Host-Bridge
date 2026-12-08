// Theme, fonts and the widgets every page shares. Values from esphome/packages/theme-lab/theme.yaml and the page YAML.
#include <string.h>

#include "fonts/ui_font_data.h"
#include "ui_internal.h"

static lv_font_t *s_fonts[UI_FONT_COUNT];

lv_style_t ui_style_info_card;
lv_style_t ui_style_chart_box;
lv_style_t ui_style_row_card;
lv_style_t ui_style_state_chip;
lv_style_t ui_style_metric_label;
lv_style_t ui_style_metric_unit;
lv_style_t ui_style_value_primary;
lv_style_t ui_style_value_alt;
lv_style_t ui_style_glass_button;
static lv_style_t s_style_header;
static lv_style_t s_style_badge;
static lv_style_t s_style_pressed;
static lv_style_t s_style_pressed_text;

// Hints: every one created, hidden together after the first touch.
#define MAX_HINTS 32   // the built-in pages' 11 and one for each of the layout's 8 pages, with room
static lv_obj_t *s_hints[MAX_HINTS];
static int s_hint_count;
static bool s_hints_hidden;

const lv_font_t *ui_font(ui_font_id_t id) {
    return id < UI_FONT_COUNT && s_fonts[id] != NULL ? s_fonts[id] : LV_FONT_DEFAULT;
}

static lv_font_t *ttf(const uint8_t *data, size_t size, int px) {
    return lv_tiny_ttf_create_data(data, size, px);
}

void ui_theme_init(void) {
    s_fonts[UI_FONT_14] = ttf(ui_font_arimo_ttf, UI_FONT_ARIMO_TTF_SIZE, 14);
    s_fonts[UI_FONT_16] = ttf(ui_font_arimo_ttf, UI_FONT_ARIMO_TTF_SIZE, 16);
    s_fonts[UI_FONT_20] = ttf(ui_font_arimo_ttf, UI_FONT_ARIMO_TTF_SIZE, 20);
    s_fonts[UI_FONT_25] = ttf(ui_font_arimo_ttf, UI_FONT_ARIMO_TTF_SIZE, 25);
    s_fonts[UI_FONT_34] = ttf(ui_font_arimo_ttf, UI_FONT_ARIMO_TTF_SIZE, 34);
    s_fonts[UI_ICON_22] = ttf(ui_font_mdi_ttf, UI_FONT_MDI_TTF_SIZE, 22);
    s_fonts[UI_ICON_24] = ttf(ui_font_mdi_ttf, UI_FONT_MDI_TTF_SIZE, 24);
    s_fonts[UI_ICON_32] = ttf(ui_font_mdi_ttf, UI_FONT_MDI_TTF_SIZE, 32);
    s_fonts[UI_ICON_60] = ttf(ui_font_mdi_ttf, UI_FONT_MDI_TTF_SIZE, 60);
    s_fonts[UI_MI_60] = ttf(ui_font_mi_ttf, UI_FONT_MI_TTF_SIZE, 60);

    lv_style_init(&s_style_header);
    lv_style_set_bg_color(&s_style_header, ui_color(UI_C_BG));
    lv_style_set_bg_opa(&s_style_header, LV_OPA_COVER);
    lv_style_set_border_side(&s_style_header, LV_BORDER_SIDE_BOTTOM);
    lv_style_set_border_width(&s_style_header, 2);
    lv_style_set_border_color(&s_style_header, ui_color(UI_C_PANEL_BORDER));
    lv_style_set_border_opa(&s_style_header, (lv_opa_t)(255 * 85 / 100));
    lv_style_set_radius(&s_style_header, 0);
    lv_style_set_pad_all(&s_style_header, 0);

    lv_style_init(&ui_style_info_card);
    lv_style_set_bg_color(&ui_style_info_card, ui_color(UI_C_PANEL_BG));
    lv_style_set_bg_opa(&ui_style_info_card, (lv_opa_t)(255 * 72 / 100));
    lv_style_set_radius(&ui_style_info_card, 16);
    lv_style_set_border_width(&ui_style_info_card, 1);
    lv_style_set_border_color(&ui_style_info_card, ui_color(UI_C_PANEL_BORDER));
    lv_style_set_border_opa(&ui_style_info_card, (lv_opa_t)(255 * 45 / 100));
    lv_style_set_pad_all(&ui_style_info_card, 0);

    lv_style_init(&ui_style_chart_box);
    lv_style_set_bg_color(&ui_style_chart_box, ui_color(UI_C_CHART_BG));
    lv_style_set_bg_opa(&ui_style_chart_box, (lv_opa_t)(255 * 92 / 100));
    lv_style_set_radius(&ui_style_chart_box, 10);
    lv_style_set_border_width(&ui_style_chart_box, 1);
    lv_style_set_border_color(&ui_style_chart_box, ui_color(UI_C_CHART_BORDER));
    lv_style_set_border_opa(&ui_style_chart_box, (lv_opa_t)(255 * 60 / 100));
    lv_style_set_pad_all(&ui_style_chart_box, 0);

    lv_style_init(&ui_style_row_card);
    lv_style_set_bg_color(&ui_style_row_card, ui_color(UI_C_PANEL_BG));
    lv_style_set_bg_opa(&ui_style_row_card, (lv_opa_t)(255 * 78 / 100));
    lv_style_set_radius(&ui_style_row_card, 14);
    lv_style_set_border_width(&ui_style_row_card, 1);
    lv_style_set_border_color(&ui_style_row_card, ui_color(UI_C_PANEL_BORDER));
    lv_style_set_border_opa(&ui_style_row_card, (lv_opa_t)(255 * 55 / 100));
    lv_style_set_pad_all(&ui_style_row_card, 0);

    lv_style_init(&ui_style_state_chip);
    lv_style_set_text_color(&ui_style_state_chip, ui_color(UI_C_TEXT_HIGHLIGHT));
    lv_style_set_text_font(&ui_style_state_chip, ui_font(UI_FONT_14));
    lv_style_set_bg_color(&ui_style_state_chip, ui_color(0x09173C));
    lv_style_set_bg_opa(&ui_style_state_chip, (lv_opa_t)(255 * 78 / 100));
    lv_style_set_radius(&ui_style_state_chip, 12);
    lv_style_set_pad_hor(&ui_style_state_chip, 10);
    lv_style_set_pad_ver(&ui_style_state_chip, 4);
    lv_style_set_border_width(&ui_style_state_chip, 1);

    lv_style_init(&ui_style_metric_label);
    lv_style_set_text_color(&ui_style_metric_label, ui_color(UI_C_TEXT_SOFT));
    lv_style_set_text_font(&ui_style_metric_label, ui_font(UI_FONT_16));
    lv_style_init(&ui_style_metric_unit);
    lv_style_set_text_color(&ui_style_metric_unit, ui_color(UI_C_TEXT_SOFT));
    lv_style_set_text_font(&ui_style_metric_unit, ui_font(UI_FONT_14));
    lv_style_init(&ui_style_value_primary);
    lv_style_set_text_color(&ui_style_value_primary, ui_color(UI_C_TEXT_HIGHLIGHT));
    lv_style_set_text_font(&ui_style_value_primary, ui_font(UI_FONT_34));
    lv_style_set_text_align(&ui_style_value_primary, LV_TEXT_ALIGN_RIGHT);
    lv_style_init(&ui_style_value_alt);
    lv_style_set_text_color(&ui_style_value_alt, ui_color(UI_C_TEXT_ALT));
    lv_style_set_text_font(&ui_style_value_alt, ui_font(UI_FONT_34));
    lv_style_set_text_align(&ui_style_value_alt, LV_TEXT_ALIGN_RIGHT);

    ui_dots_init();

    lv_style_init(&s_style_badge);
    lv_style_set_text_font(&s_style_badge, ui_font(UI_FONT_14));
    lv_style_set_text_color(&s_style_badge, ui_color(UI_C_TEXT_MUTED));
    lv_style_set_bg_color(&s_style_badge, ui_color(UI_C_PANEL_BG));
    lv_style_set_bg_opa(&s_style_badge, (lv_opa_t)(255 * 80 / 100));
    lv_style_set_radius(&s_style_badge, 8);
    lv_style_set_pad_hor(&s_style_badge, 8);
    lv_style_set_pad_ver(&s_style_badge, 3);

    // The ESPHome firmware's runtime pressed look (scripts.yaml apply_uniform_press_style).
    lv_style_init(&s_style_pressed);
    lv_style_set_bg_color(&s_style_pressed, ui_color(0x1E3A8A));
    lv_style_set_bg_opa(&s_style_pressed, (lv_opa_t)(255 * 60 / 100));
    lv_style_set_border_width(&s_style_pressed, 2);
    lv_style_set_border_color(&s_style_pressed, ui_color(0x60A5FA));
    lv_style_set_border_opa(&s_style_pressed, (lv_opa_t)(255 * 90 / 100));
    lv_style_set_translate_y(&s_style_pressed, 2);
    lv_style_set_shadow_width(&s_style_pressed, 10);
    lv_style_set_shadow_color(&s_style_pressed, ui_color(0x1E3A8A));
    lv_style_init(&s_style_pressed_text);
    lv_style_set_text_color(&s_style_pressed_text, ui_color(0xDBEAFE));

    // The power buttons' blue glass (pages.yaml 908-977). Changed: the host offline buttons get it from the start.
    lv_style_init(&ui_style_glass_button);
    lv_style_set_bg_color(&ui_style_glass_button, ui_color(0x102D6C));
    lv_style_set_bg_grad_color(&ui_style_glass_button, ui_color(0x0A1F4E));
    lv_style_set_bg_grad_dir(&ui_style_glass_button, LV_GRAD_DIR_VER);
    lv_style_set_bg_opa(&ui_style_glass_button, (lv_opa_t)(255 * 80 / 100));
    lv_style_set_radius(&ui_style_glass_button, 18);
    lv_style_set_border_width(&ui_style_glass_button, 1);
    lv_style_set_border_color(&ui_style_glass_button, ui_color(0x6B9DF2));
    lv_style_set_border_opa(&ui_style_glass_button, (lv_opa_t)(255 * 70 / 100));
    lv_style_set_outline_width(&ui_style_glass_button, 1);
    lv_style_set_outline_color(&ui_style_glass_button, ui_color(0xC7DFFF));
    lv_style_set_outline_opa(&ui_style_glass_button, (lv_opa_t)(255 * 20 / 100));
    lv_style_set_shadow_width(&ui_style_glass_button, 16);
    lv_style_set_shadow_offset_y(&ui_style_glass_button, 6);
    lv_style_set_shadow_color(&ui_style_glass_button, ui_color(0x000000));
    lv_style_set_shadow_opa(&ui_style_glass_button, LV_OPA_50);
    lv_style_set_text_color(&ui_style_glass_button, ui_color(UI_C_TEXT));
    lv_style_set_text_font(&ui_style_glass_button, ui_font(UI_FONT_25));
}

lv_obj_t *ui_box(lv_obj_t *parent, int x, int y, int w, int h) {
    lv_obj_t *obj = lv_obj_create(parent);
    lv_obj_remove_style_all(obj);
    lv_obj_set_pos(obj, x, y);
    lv_obj_set_size(obj, w, h);
    lv_obj_remove_flag(obj, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    return obj;
}

lv_obj_t *ui_label(lv_obj_t *parent, ui_font_id_t font, uint32_t color, const char *text) {
    lv_obj_t *label = lv_label_create(parent);
    lv_obj_set_style_text_font(label, ui_font(font), 0);
    lv_obj_set_style_text_color(label, ui_color(color), 0);
    lv_label_set_text(label, text != NULL ? text : "");
    return label;
}

void ui_set_text(lv_obj_t *label, const char *text) {
    const char *t = text != NULL ? text : "";
    if (label != NULL && strcmp(lv_label_get_text(label), t) != 0) lv_label_set_text(label, t);
}

void ui_set_visible(lv_obj_t *obj, bool visible) {
    if (obj == NULL) return;
    if (visible == lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN)) {
        if (visible) lv_obj_remove_flag(obj, LV_OBJ_FLAG_HIDDEN);
        else lv_obj_add_flag(obj, LV_OBJ_FLAG_HIDDEN);
    }
}

lv_obj_t *ui_screen_create(void) {
    lv_obj_t *screen = lv_obj_create(NULL);
    lv_obj_remove_style_all(screen);
    lv_obj_set_size(screen, UI_W, UI_H);
    lv_obj_set_style_bg_color(screen, ui_color(UI_C_BG), 0);
    lv_obj_set_style_bg_opa(screen, LV_OPA_COVER, 0);
    lv_obj_remove_flag(screen, LV_OBJ_FLAG_SCROLLABLE);
    return screen;
}

// Changed: a tap on the header goes HOME (the ESPHome firmware needed a long press); swipe up still does too. With
// several HOME pages, to the one last shown.
static void header_tapped(void *user) {
    (void)user;
    ui_show_home();
}

ui_header_t ui_header_create(lv_obj_t *screen, const char *title, uint8_t dots_max) {
    ui_header_t h = {0};
    h.root = lv_obj_create(screen);
    lv_obj_remove_style_all(h.root);
    lv_obj_add_style(h.root, &s_style_header, 0);
    lv_obj_set_pos(h.root, 0, 0);
    lv_obj_set_size(h.root, UI_W, UI_HEADER_H);
    lv_obj_remove_flag(h.root, LV_OBJ_FLAG_SCROLLABLE);
    ui_on_tap(h.root, header_tapped, NULL);

    h.title = ui_label(h.root, UI_FONT_25, UI_C_TEXT, title);
    lv_obj_set_width(h.title, 244);
    lv_obj_set_style_text_align(h.title, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_long_mode(h.title, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_center(h.title);

    // Every page's dots in one place: the row's right edge 16 px from the screen's, centred on the 60 px header
    // (rule included). Aligned, so the row stays put on the right as its width follows the count.
    if (dots_max > 0) {
        h.dots = ui_dots_create(h.root, dots_max);
        lv_obj_align(ui_dots_obj(h.dots), LV_ALIGN_TOP_RIGHT, -16, (UI_HEADER_H - UI_DOTS_ON) / 2);
    }
    return h;
}

// A hint deleted with its page (a layout rebuilds the layout's pages) leaves the list, so hiding the hints at the first
// touch never reaches a freed label.
static void hint_deleted(lv_event_t *e) {
    lv_obj_t *label = lv_event_get_target(e);
    for (int i = 0; i < s_hint_count; i++) {
        if (s_hints[i] == label) {
            s_hints[i] = s_hints[--s_hint_count];
            s_hints[s_hint_count] = NULL;
            return;
        }
    }
}

lv_obj_t *ui_hint_create(lv_obj_t *parent, const char *text, int y) {
    lv_obj_t *label = ui_label(parent, UI_FONT_16, UI_C_TEXT_MUTED, text);
    lv_obj_align(label, LV_ALIGN_TOP_MID, 0, y);
    if (s_hints_hidden) {
        lv_obj_add_flag(label, LV_OBJ_FLAG_HIDDEN);   // dismissed for good: nothing to keep track of
    } else if (s_hint_count < MAX_HINTS) {
        s_hints[s_hint_count++] = label;
        lv_obj_add_event_cb(label, hint_deleted, LV_EVENT_DELETE, NULL);
    }
    return label;
}

int ui_theme_hint_count(void) {
    return s_hint_count;
}

// Called by ui_core on every update.
void ui_theme_sync_hints(bool dismissed) {
    if (!dismissed || s_hints_hidden) return;
    s_hints_hidden = true;
    for (int i = 0; i < s_hint_count; i++) lv_obj_add_flag(s_hints[i], LV_OBJ_FLAG_HIDDEN);
}

lv_obj_t *ui_badge_create(lv_obj_t *parent) {
    lv_obj_t *badge = lv_label_create(parent);
    lv_obj_add_style(badge, &s_style_badge, 0);
    lv_label_set_text(badge, "NO DATA");
    return badge;
}

uint32_t ui_badge_color(ui_badge_t state) {
    switch (state) {
        case UI_BADGE_LIVE: return UI_C_LIVE;
        case UI_BADGE_LOADING: return UI_C_LOADING;
        case UI_BADGE_STALE: return UI_C_STALE;
        case UI_BADGE_OFFLINE: return UI_C_OFFLINE;
        default: return UI_C_GREY;
    }
}

void ui_badge_set(lv_obj_t *badge, ui_badge_t state) {
    static const char *const text[] = {"NO DATA", "LIVE", "LOADING", "STALE", "OFFLINE", "DISABLED", "UNAVAILABLE"};
    // The badge keeps its state (+1, so a new badge's 0 means "never set"); an unchanged state redraws nothing.
    const uintptr_t stored = (uintptr_t)lv_obj_get_user_data(badge);
    if (stored == (uintptr_t)state + 1) return;
    lv_obj_set_user_data(badge, (void *)((uintptr_t)state + 1));
    ui_set_text(badge, text[state]);
    lv_obj_set_style_text_color(badge, ui_color(ui_badge_color(state)), 0);
}

bool ui_host_offline(const ui_model_t *m) {
    // The controller's one host state decides, for the badges as for the HOST OFFLINE screen.
    return m->ctl.disp != HK_DISP_ASLEEP && hk_ctl_host_away(&m->ctl);
}

ui_badge_t ui_metric_badge(const ui_model_t *m, const hk_metric_t *metric, bool available) {
    if (!available) return UI_BADGE_UNAVAILABLE;
    if (ui_host_offline(m)) return UI_BADGE_OFFLINE;
    // Changed: a version 2 host says when it could not read a value (sent empty); that reads UNAVAILABLE, not LOADING.
    if (!metric->has) return metric->unknown ? UI_BADGE_UNAVAILABLE : UI_BADGE_LOADING;
    if (!hk_metric_live(metric, m->now_ms)) return UI_BADGE_STALE;
    return UI_BADGE_LIVE;
}

// LVGL does not pass a parent's pressed state to its children, so the children's labels follow it by hand.
static void press_mirror(lv_event_t *e) {
    lv_obj_t *obj = lv_event_get_current_target(e);
    const bool pressed = lv_event_get_code(e) == LV_EVENT_PRESSED;
    const uint32_t n = lv_obj_get_child_count(obj);
    for (uint32_t i = 0; i < n; i++) {
        lv_obj_t *child = lv_obj_get_child(obj, (int32_t)i);
        if (pressed) lv_obj_add_state(child, LV_STATE_PRESSED);
        else lv_obj_remove_state(child, LV_STATE_PRESSED);
    }
}

void ui_add_press_style(lv_obj_t *obj) {
    lv_obj_add_flag(obj, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_style(obj, &s_style_pressed, LV_STATE_PRESSED);
    // Child labels (icons, button text) turn pale blue while pressed; they pass touches to the button.
    const uint32_t n = lv_obj_get_child_count(obj);
    for (uint32_t i = 0; i < n; i++) {
        lv_obj_t *child = lv_obj_get_child(obj, (int32_t)i);
        lv_obj_add_style(child, &s_style_pressed_text, LV_STATE_PRESSED);
        lv_obj_remove_flag(child, LV_OBJ_FLAG_CLICKABLE);
    }
    lv_obj_add_event_cb(obj, press_mirror, LV_EVENT_PRESSED, NULL);
    lv_obj_add_event_cb(obj, press_mirror, LV_EVENT_RELEASED, NULL);
    lv_obj_add_event_cb(obj, press_mirror, LV_EVENT_PRESS_LOST, NULL);
}
