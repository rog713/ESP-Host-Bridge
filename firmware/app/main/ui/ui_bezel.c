// The bezel alignment pattern (Settings, Bezel Test): borders 0, 5, 10 and 15 px in from the glass's edge, ticks every
// 10 px, a crosshair. Every line is a 1 px rectangle at exact pixels. A tap closes it.
#include "ui_internal.h"

static lv_obj_t *s_pattern;

static void fill(int x, int y, int w, int h, uint32_t color) {
    lv_obj_t *o = ui_box(s_pattern, x, y, w, h);
    lv_obj_set_style_bg_color(o, lv_color_hex(color), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
}

static void frame(int inset, uint32_t color) {
    fill(inset, inset, UI_W - 2 * inset, 1, color);
    fill(inset, UI_H - 1 - inset, UI_W - 2 * inset, 1, color);
    fill(inset, inset, 1, UI_H - 2 * inset, color);
    fill(UI_W - 1 - inset, inset, 1, UI_H - 2 * inset, color);
}

static lv_obj_t *text(ui_font_id_t font, uint32_t color, const char *s) {
    lv_obj_t *l = lv_label_create(s_pattern);
    lv_obj_set_style_text_font(l, ui_font(font), 0);
    lv_obj_set_style_text_color(l, lv_color_hex(color), 0);
    lv_label_set_text(l, s);
    return l;
}

static void closed(lv_event_t *e) {
    (void)e;
    ui_bezel_hide();
}

void ui_bezel_show(void) {
    if (s_pattern != NULL) return;
    s_pattern = lv_obj_create(lv_layer_sys());
    lv_obj_remove_style_all(s_pattern);
    lv_obj_set_pos(s_pattern, 0, 0);
    lv_obj_set_size(s_pattern, UI_W, UI_H);
    lv_obj_remove_flag(s_pattern, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(s_pattern, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_color(s_pattern, lv_color_hex(0x0E1825), 0);
    lv_obj_set_style_bg_opa(s_pattern, LV_OPA_COVER, 0);
    lv_obj_add_event_cb(s_pattern, closed, LV_EVENT_CLICKED, NULL);

    for (int x = 10; x < UI_W; x += 10) {
        const int len = x % 50 == 0 ? 4 : 3;
        fill(x, 1, 1, len, 0xFFFFFF);
        fill(x, UI_H - 1 - len, 1, len, 0xFFFFFF);
    }
    for (int y = 10; y < UI_H; y += 10) {
        const int len = y % 50 == 0 ? 4 : 3;
        fill(1, y, len, 1, 0xFFFFFF);
        fill(UI_W - 1 - len, y, len, 1, 0xFFFFFF);
    }
    frame(0, 0xFFFFFF);
    frame(5, 0x21E8FF);
    frame(10, 0xFFBB44);
    frame(15, 0x22DD66);
    fill(UI_W / 2 - 20, UI_H / 2, 41, 1, 0xFFFFFF);
    fill(UI_W / 2, UI_H / 2 - 20, 1, 41, 0xFFFFFF);

    lv_obj_align(text(UI_FONT_14, 0xFFFFFF, "TOP"), LV_ALIGN_TOP_MID, 0, 20);
    lv_obj_align(text(UI_FONT_14, 0xFFFFFF, "BOTTOM"), LV_ALIGN_BOTTOM_MID, 0, -20);
    lv_obj_align(text(UI_FONT_14, 0xFFFFFF, "LEFT"), LV_ALIGN_LEFT_MID, 20, 0);
    lv_obj_align(text(UI_FONT_14, 0xFFFFFF, "RIGHT"), LV_ALIGN_RIGHT_MID, -20, 0);
    lv_obj_align(text(UI_FONT_14, 0xFFFFFF, "BEZEL ALIGNMENT TEST"), LV_ALIGN_CENTER, 0, -58);
    lv_obj_align(text(UI_FONT_20, 0xFFFFFF, "456 \xC3\x97 280"), LV_ALIGN_CENTER, 0, -36);

    static const struct {
        uint32_t color;
        const char *name;
    } legend[] = {
        {0xFFFFFF, "WHITE  0 px"}, {0x21E8FF, "CYAN  5 px"}, {0xFFBB44, "ORANGE  10 px"}, {0x22DD66, "GREEN  15 px"},
    };
    for (int i = 0; i < 4; i++) {
        lv_obj_align(text(UI_FONT_14, legend[i].color, legend[i].name), LV_ALIGN_CENTER, i % 2 == 0 ? -70 : 70,
                     42 + (i / 2) * 20);
    }
    if (ui_env()->set_pattern != NULL) ui_env()->set_pattern(true);
}

void ui_bezel_hide(void) {
    if (s_pattern == NULL) return;
    lv_obj_delete_async(s_pattern);
    s_pattern = NULL;
    if (ui_env()->set_pattern != NULL) ui_env()->set_pattern(false);
}

bool ui_bezel_showing(void) {
    return s_pattern != NULL;
}
