// Page dots. Every dot is made once; a change of count or page only hides, shows and restyles them, so a page that
// redraws often allocates nothing. Dot i sits in its own UI_DOTS_PITCH slot with its left edge inside the row (the lit
// dot at 12 i, an unlit one 1 px in), so no dot ever reaches outside the row and none is clipped.
#include "ui_dots.h"

#include "ui_internal.h"

struct ui_dots {
    lv_obj_t *row;
    uint8_t max;
    int count;   // -1 until the first ui_dots_set
    int active;
    lv_obj_t *dot[];
};

static lv_style_t s_on;
static lv_style_t s_off;

void ui_dots_init(void) {
    lv_style_init(&s_on);
    lv_style_set_bg_color(&s_on, ui_color(UI_C_DOT_ACTIVE));
    lv_style_set_bg_opa(&s_on, LV_OPA_COVER);
    lv_style_set_border_width(&s_on, 1);
    lv_style_set_border_color(&s_on, ui_color(UI_C_DOT_BORDER));
    lv_style_set_border_opa(&s_on, (lv_opa_t)(255 * 60 / 100));
    lv_style_set_radius(&s_on, LV_RADIUS_CIRCLE);
    lv_style_init(&s_off);
    lv_style_set_bg_color(&s_off, ui_color(UI_C_DOT_INACTIVE));
    lv_style_set_bg_opa(&s_off, (lv_opa_t)(255 * 40 / 100));
    lv_style_set_border_width(&s_off, 0);
    lv_style_set_radius(&s_off, LV_RADIUS_CIRCLE);
}

static void row_deleted(lv_event_t *e) {
    lv_free(lv_event_get_user_data(e));
}

static void dot_style(lv_obj_t *dot, int index, bool on) {
    lv_obj_remove_style(dot, on ? &s_off : &s_on, 0);
    lv_obj_add_style(dot, on ? &s_on : &s_off, 0);
    const int size = on ? UI_DOTS_ON : UI_DOTS_OFF;
    const int inset = (UI_DOTS_ON - size) / 2;
    lv_obj_set_size(dot, size, size);
    lv_obj_set_pos(dot, index * UI_DOTS_PITCH + inset, inset);
}

ui_dots_t *ui_dots_create(lv_obj_t *parent, uint8_t max) {
    ui_dots_t *d = lv_malloc(sizeof(ui_dots_t) + (size_t)max * sizeof(lv_obj_t *));
    LV_ASSERT_MALLOC(d);
    if (d == NULL) return NULL;
    d->max = max;
    d->count = -1;
    d->active = -1;
    d->row = ui_box(parent, 0, 0, 0, UI_DOTS_ON);
    lv_obj_add_event_cb(d->row, row_deleted, LV_EVENT_DELETE, d);
    for (uint8_t i = 0; i < max; i++) {
        lv_obj_t *dot = lv_obj_create(d->row);
        lv_obj_remove_style_all(dot);
        lv_obj_remove_flag(dot, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
        dot_style(dot, i, false);
        lv_obj_add_flag(dot, LV_OBJ_FLAG_HIDDEN);
        d->dot[i] = dot;
    }
    lv_obj_add_flag(d->row, LV_OBJ_FLAG_HIDDEN);
    return d;
}

void ui_dots_set(ui_dots_t *d, int count, int active) {
    if (d == NULL) return;
    if (count < 0) count = 0;
    if (count > d->max) count = d->max;
    if (active < 0 || active >= count) active = count > 0 ? 0 : -1;
    if (count == d->count && active == d->active) return;
    for (int i = 0; i < d->max; i++) {
        ui_set_visible(d->dot[i], i < count);
        if (i == d->active || i == active) dot_style(d->dot[i], i, i == active);
    }
    d->count = count;
    d->active = active;
    lv_obj_set_width(d->row, UI_DOTS_WIDTH(count));
    ui_set_visible(d->row, count > 1);
}

lv_obj_t *ui_dots_obj(ui_dots_t *d) {
    return d != NULL ? d->row : NULL;
}
