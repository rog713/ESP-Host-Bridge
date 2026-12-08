// The full-screen overlays on LVGL's top layer, bottom to top: the HOST OFFLINE screen (host-key-base.yaml 409-535),
// the screensaver's particle field (the keypad project's) and the boot screen with its infinity-loop animation
// (boot-animation.yaml). ui_overlays_update shows each from the model; their animations run only while visible.
// The animations draw from LV_EVENT_DRAW_MAIN callbacks on one object each, instead of the YAML's canvases, so no
// pixel buffer is kept and LVGL redraws only the area that changed.
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "ui_internal.h"
#include "ui_particles_core.h"

#define TWO_PI 6.2831853f

static lv_obj_t *s_offline;
static lv_obj_t *s_saver;
static lv_obj_t *s_boot;

// ---- Small helpers --------------------------------------------------------------------------------------------------

// A full-screen black cover on the top layer that takes every touch, so nothing reaches the page underneath.
static lv_obj_t *cover_create(void) {
    lv_obj_t *obj = ui_box(lv_layer_top(), 0, 0, UI_W, UI_H);
    lv_obj_set_style_bg_color(obj, ui_color(UI_C_BG), 0);
    lv_obj_set_style_bg_opa(obj, LV_OPA_COVER, 0);
    lv_obj_add_flag(obj, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(obj, LV_OBJ_FLAG_HIDDEN);
    return obj;
}

// Shows or hides an overlay and starts or stops its timer with it. Returns true when it just became visible.
static bool overlay_show(lv_obj_t *obj, lv_timer_t *timer, bool visible) {
    const bool was = !lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN);
    if (visible == was) return false;
    ui_set_visible(obj, visible);
    if (timer != NULL) {
        if (visible) lv_timer_resume(timer);
        else lv_timer_pause(timer);
    }
    return visible;
}

// ---- HOST OFFLINE ---------------------------------------------------------------------------------------------------

static lv_obj_t *s_off_title;
static lv_obj_t *s_off_subtitle;
static lv_obj_t *s_off_wake;
static lv_obj_t *s_off_detail;

static void wake_tapped(void *user) {
    (void)user;
    if (ui_env()->wake_host != NULL) ui_env()->wake_host();
}

static void dismiss_tapped(void *user) {
    (void)user;
    if (ui_env()->dismiss_offline != NULL) ui_env()->dismiss_offline();
}

// A full-width centred label at y from the top.
static lv_obj_t *offline_label(ui_font_id_t font, uint32_t color, int y, const char *text) {
    lv_obj_t *l = ui_label(s_offline, font, color, text);
    lv_obj_set_width(l, UI_W);
    lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(l, LV_ALIGN_TOP_MID, 0, y);
    return l;
}

// A 320 x 52 button acting on a tap. Changed: a tap, not a long press (the ESPHome firmware's guard against a swipe's
// release pressing it; here a swipe never taps, see ui_internal.h "Touch"), and the blue glass look from the start,
// not only after Settings_2 had been opened once.
static lv_obj_t *offline_button(int y, const char *text, ui_action_cb_t on_tap) {
    lv_obj_t *btn = ui_box(s_offline, 0, 0, 320, 52);
    lv_obj_align(btn, LV_ALIGN_TOP_MID, 0, y);
    lv_obj_add_style(btn, &ui_style_glass_button, 0);
    lv_obj_t *label = ui_label(btn, UI_FONT_25, UI_C_TEXT, text);
    lv_obj_center(label);
    ui_add_press_style(btn);
    ui_on_tap(btn, on_tap, NULL);
    return btn;
}

static void offline_create(void) {
    s_offline = cover_create();
    s_off_title = offline_label(UI_FONT_34, UI_C_TEXT, 22, "HOST OFFLINE");
    s_off_subtitle = offline_label(UI_FONT_25, UI_C_TEXT_SOFT, 74, "No connection to host.");
    s_off_detail = offline_label(UI_FONT_16, UI_C_TEXT_MUTED, 104, "");
    lv_obj_add_flag(s_off_detail, LV_OBJ_FLAG_HIDDEN);
    s_off_wake = offline_button(128, "WAKE", wake_tapped);
    offline_button(220, "DISMISS", dismiss_tapped);
}

// Title and message follow the host's state (hk_link_t); seconds count up while waiting for it to come back.
// Changed: the ESPHome firmware showed "HOST OFFLINE" for every case and never said what the host was doing.
static void offline_update(const ui_model_t *m) {
    const hk_ctl_t *c = &m->ctl;
    const unsigned waited = (unsigned)(hk_since(m->now_ms, c->link_since_ms) / 1000ULL);
    char subtitle[64];
    const char *title = "HOST OFFLINE";
    bool wake = true;
    switch (c->link) {
        case HK_LINK_WAKING:
            title = "WAKING HOST";
            snprintf(subtitle, sizeof(subtitle), "Waiting for the host... %u s", waited);
            break;
        case HK_LINK_RESTARTING:
            title = "HOST RESTARTING";
            snprintf(subtitle, sizeof(subtitle), "Waiting for the host... %u s", waited);
            wake = false;   // it is coming back by itself
            break;
        case HK_LINK_SHUTTING_DOWN:
            title = "HOST SHUTTING DOWN";
            snprintf(subtitle, sizeof(subtitle), "It can be woken once it is off.");
            wake = false;
            break;
        default: {
            static const char *const NOTES[] = {
                [HK_WAKE_NOTE_NONE] = "No connection to host.",
                [HK_WAKE_NOTE_NO_ANSWER] = "No answer to the wake.",
                [HK_WAKE_NOTE_NO_TARGET] = "No wake address from the host yet.",
                [HK_WAKE_NOTE_NO_WIFI_SETUP] = "Wi-Fi is not set up for wake.",
                [HK_WAKE_NOTE_NO_WIFI] = "Wi-Fi is not connected.",
            };
            snprintf(subtitle, sizeof(subtitle), "%s", NOTES[c->wake_note]);
            break;
        }
    }
    ui_set_text(s_off_title, title);
    ui_set_text(s_off_subtitle, subtitle);
    ui_set_visible(s_off_wake, wake);

    // The wake target: interface and MAC, the MAC alone, or nothing when the host has not sent one.
    const char *mac = m->state.wol_mac;
    const char *iface = m->state.iface;
    char detail[64];
    detail[0] = '\0';
    if (mac[0] != '\0' && iface[0] != '\0') snprintf(detail, sizeof(detail), "Wake via %s \xE2\x80\xA2 %s", iface, mac);
    else if (mac[0] != '\0') snprintf(detail, sizeof(detail), "Wake target %s", mac);
    ui_set_text(s_off_detail, detail);
    ui_set_visible(s_off_detail, detail[0] != '\0');
}

// ---- Screensaver ----------------------------------------------------------------------------------------------------
// The keypad project's particle screensaver (owner, 4 Dec 2026: "we need to use the screensaver from our keypad
// project here"), in place of the port of screensaver.yaml: ui_particles_core.h moves the discs in the keypad's look;
// this draws them on the black cover and keeps the panel's work small, as the keypad does:
// - 20 updates a second (the keypad's 50 ms, not the YAML's 33 ms), each moving the field by the time that passed (a
//   late update moves at most a step and a half, so a busy LVGL task never makes the field jump).
// - Each update invalidates only the boxes the discs left and entered, gathered into an 8 x 3 grid of areas (24, under
//   LVGL's 32-area list, past which it would redraw the whole screen), not the whole cover every frame.
// - The draw skips every disc outside the strip being drawn; each disc is one opaque round fill in its pulsed colour.
// - The state is one block in LVGL's heap (PSRAM on the display), made on the first start; the timer runs only while
//   the screensaver shows; each start scatters a fresh field.
// The count is the PARTICLES setting (10-500, 90 by default). Changed: the keypad fixes its count at 120 on its
// 480 x 800 panel; here it stays a setting, as in the ESPHome firmware.
// How the display enters and leaves the screensaver is hk_ctl's (the touch that wakes it is swallowed there); the cover
// takes every touch so nothing reaches the page underneath.

#define SS_MAX 500             // PARTICLES' upper bound (contracts/hb1/README.md)
#define SS_PERIOD_MS 50        // 20 updates a second, as on the keypad
#define SS_MAX_STEP_MS 75      // the longest step one update moves
#define SS_CELLS_X 8           // the update's dirty areas: an 8 x 3 grid of the landscape panel
#define SS_CELLS_Y 3

// A disc's box, cover-local pixels, inclusive.
typedef struct {
    int16_t x1, y1, x2, y2;
} ss_box_t;

typedef struct {
    ui_pcore_t core;
    ui_pcore_particle_t particles[SS_MAX];
    ss_box_t drawn[SS_MAX];    // where each disc was last laid out: what the draw paints
} ss_field_t;

// One update's dirty areas, one per grid cell: each box joins the cell its centre is in, and a cell's area is the
// bounding box of its boxes.
typedef struct {
    ss_box_t area[SS_CELLS_X * SS_CELLS_Y];
    bool used[SS_CELLS_X * SS_CELLS_Y];
} ss_cells_t;

static ss_field_t *s_field;
static lv_timer_t *s_saver_timer;
static uint32_t s_saver_last_tick;
static uint32_t s_saver_starts;      // mixed into each start's seed
static uint16_t s_saver_count = 90;  // from the setting

static ss_box_t saver_box(uint16_t i) {
    int32_t x1, y1;
    ui_pcore_box(&s_field->core, i, &x1, &y1);
    const int32_t d = s_field->core.p[i].diameter;
    // A centre stays within half a diameter of the panel, so the box fits int16.
    const ss_box_t box = {(int16_t)x1, (int16_t)y1, (int16_t)(x1 + d - 1), (int16_t)(y1 + d - 1)};
    return box;
}

static void saver_cells_add(ss_cells_t *cells, const ss_box_t *box) {
    if (box->x2 < 0 || box->y2 < 0 || box->x1 >= UI_W || box->y1 >= UI_H) return;   // wholly off the panel
    int32_t cx = ((int32_t)box->x1 + box->x2) / 2;
    int32_t cy = ((int32_t)box->y1 + box->y2) / 2;
    cx = LV_CLAMP(0, cx, UI_W - 1);
    cy = LV_CLAMP(0, cy, UI_H - 1);
    const int k = (int)(cy * SS_CELLS_Y / UI_H) * SS_CELLS_X + (int)(cx * SS_CELLS_X / UI_W);
    ss_box_t *a = &cells->area[k];
    if (!cells->used[k]) {
        *a = *box;
        cells->used[k] = true;
        return;
    }
    if (box->x1 < a->x1) a->x1 = box->x1;
    if (box->y1 < a->y1) a->y1 = box->y1;
    if (box->x2 > a->x2) a->x2 = box->x2;
    if (box->y2 > a->y2) a->y2 = box->y2;
}

// Lays every disc out afresh and redraws the whole cover.
static void saver_relayout_all(void) {
    for (uint16_t i = 0U; i < s_field->core.count; i++) s_field->drawn[i] = saver_box(i);
    lv_obj_invalidate(s_saver);
}

// Moves the field by ms and invalidates what changed: every disc's old and new box (its brightness pulses even when it
// hardly moves), as one box when the step was short, as two when it wrapped to the far side.
static void saver_advance(uint32_t ms) {
    ui_pcore_step(&s_field->core, (float)ms * 0.001f);
    ss_cells_t cells;
    memset(cells.used, 0, sizeof(cells.used));
    for (uint16_t i = 0U; i < s_field->core.count; i++) {
        const ss_box_t was = s_field->drawn[i];
        const ss_box_t now = saver_box(i);
        s_field->drawn[i] = now;
        const int32_t dx = (int32_t)now.x1 - was.x1;
        const int32_t dy = (int32_t)now.y1 - was.y1;
        const int32_t reach = 2 * (int32_t)s_field->core.p[i].diameter + 8;
        if (dx > -reach && dx < reach && dy > -reach && dy < reach) {
            const ss_box_t both = {LV_MIN(was.x1, now.x1), LV_MIN(was.y1, now.y1), LV_MAX(was.x2, now.x2),
                                   LV_MAX(was.y2, now.y2)};
            saver_cells_add(&cells, &both);
        } else {
            saver_cells_add(&cells, &was);
            saver_cells_add(&cells, &now);
        }
    }
    lv_area_t coords;
    lv_obj_get_coords(s_saver, &coords);
    for (int k = 0; k < SS_CELLS_X * SS_CELLS_Y; k++) {
        if (!cells.used[k]) continue;
        const ss_box_t *a = &cells.area[k];
        lv_area_t area;
        // lv_obj_invalidate_area clips to the object, so a box half off an edge is fine.
        lv_area_set(&area, coords.x1 + a->x1, coords.y1 + a->y1, coords.x1 + a->x2, coords.y1 + a->y2);
        lv_obj_invalidate_area(s_saver, &area);
    }
}

static void saver_step(lv_timer_t *t) {
    (void)t;
    if (s_field == NULL) return;
    const uint32_t now = lv_tick_get();
    const uint32_t ms = lv_tick_diff(now, s_saver_last_tick);
    s_saver_last_tick = now;
    if (ms == 0U) return;
    saver_advance(ms > SS_MAX_STEP_MS ? SS_MAX_STEP_MS : ms);
}

// Draws each disc that touches the area being drawn (LVGL calls this once per strip of the screen).
static void saver_draw(lv_event_t *e) {
    if (s_field == NULL) return;
    lv_layer_t *layer = lv_event_get_layer(e);
    if (layer == NULL) return;
    lv_area_t coords;
    lv_obj_get_coords(s_saver, &coords);
    const lv_area_t clip = layer->_clip_area;
    lv_draw_fill_dsc_t dsc;
    lv_draw_fill_dsc_init(&dsc);
    dsc.radius = LV_RADIUS_CIRCLE;
    dsc.opa = LV_OPA_COVER;
    for (uint16_t i = 0U; i < s_field->core.count; i++) {
        const ss_box_t *b = &s_field->drawn[i];
        lv_area_t a;
        lv_area_set(&a, coords.x1 + b->x1, coords.y1 + b->y1, coords.x1 + b->x2, coords.y1 + b->y2);
        if (a.x2 < clip.x1 || a.x1 > clip.x2 || a.y2 < clip.y1 || a.y1 > clip.y2) continue;
        uint8_t r, g, bl;
        ui_pcore_colour(&s_field->core, i, &r, &g, &bl);
        dsc.color = lv_color_make(r, g, bl);
        lv_draw_fill(layer, &dsc, &a);
    }
}

static void saver_create(void) {
    s_saver = cover_create();
    lv_obj_add_event_cb(s_saver, saver_draw, LV_EVENT_DRAW_MAIN, NULL);
    s_saver_timer = lv_timer_create(saver_step, SS_PERIOD_MS, NULL);
    lv_timer_pause(s_saver_timer);
}

// The count from the setting, live: new discs appear at once, scattered; the others keep their places.
static void saver_set_count(int n) {
    n = LV_CLAMP(1, n, SS_MAX);
    if (n == s_saver_count) return;
    s_saver_count = (uint16_t)n;
    if (s_field != NULL && s_field->core.count != s_saver_count) {
        ui_pcore_set_count(&s_field->core, s_saver_count);
        saver_relayout_all();
    }
}

// Each time the screensaver starts: a fresh field, every disc already scattered over the panel.
static void saver_start(void) {
    if (s_field == NULL) {
        s_field = lv_malloc(sizeof(*s_field));
        if (s_field == NULL) return;   // the cover stays black
    }
    s_saver_starts++;
    const uint32_t seed = lv_tick_get() * 2654435761u ^ s_saver_starts * 0x85EBCA6Bu;
    ui_pcore_init(&s_field->core, s_field->particles, SS_MAX, &ui_pcore_recipe_keypad, (float)UI_W, (float)UI_H, seed);
    ui_pcore_set_count(&s_field->core, s_saver_count);
    s_saver_last_tick = lv_tick_get();
    saver_relayout_all();
}

// ---- Boot screen ----------------------------------------------------------------------------------------------------

#define BOOT_W 240                 // the animation area (boot_anim_canvas)
#define BOOT_H 180
#define BOOT_PERIOD_MS 33
#define BOOT_STEP 0.07f            // rad per frame: one lap in about 3 s
#define BOOT_SEG 60                // track segments
#define BOOT_TAIL 10               // trail dots behind the head (11 with it)
#define BOOT_TAIL_GAP 0.09f        // rad between trail dots
#define BOOT_HALO_R 10
#define BOOT_HEAD_R 4

static lv_obj_t *s_boot_anim;
static lv_timer_t *s_boot_timer;
static float s_boot_phase;
static float s_boot_a, s_boot_b;                  // the loop's half-width and lobe height
static lv_point_t s_boot_path[BOOT_SEG + 1];      // the track, relative to the animation area
static lv_area_t s_boot_dirty;                    // what the comet covers now, relative to the animation area

// The figure eight: x = a sin t, y = b sin t cos t, about the area's centre.
static void boot_point(float t, int *x, int *y) {
    *x = BOOT_W / 2 + (int)(s_boot_a * sinf(t));
    *y = BOOT_H / 2 + (int)(s_boot_b * sinf(t) * cosf(t));
}

static float boot_wrap(float t) {
    while (t < 0.0f) t += TWO_PI;
    while (t >= TWO_PI) t -= TWO_PI;
    return t;
}

// The loop's proportions as boot-animation.yaml set them: 22/24 px margins, about 2.15 wide to 1 high.
static void boot_path_init(void) {
    s_boot_a = ((float)BOOT_W - 2.0f * 22.0f) * 0.5f;
    float b = (2.0f * s_boot_a) / 2.15f;
    const float b_limit = (float)BOOT_H - 2.0f * 24.0f;
    if (b > b_limit) b = b_limit;
    if (b < 8.0f) b = 8.0f;
    s_boot_b = b;
    for (int i = 0; i <= BOOT_SEG; i++) {
        int x, y;
        boot_point(TWO_PI * (float)i / (float)BOOT_SEG, &x, &y);
        s_boot_path[i].x = x;
        s_boot_path[i].y = y;
    }
}

// The area the comet (trail and halo) covers at the current phase, relative to the animation area.
static lv_area_t boot_comet_area(void) {
    lv_area_t a = {BOOT_W, BOOT_H, 0, 0};
    for (int i = 0; i <= BOOT_TAIL; i++) {
        int x, y;
        boot_point(boot_wrap(s_boot_phase - BOOT_TAIL_GAP * (float)i), &x, &y);
        if (x < a.x1) a.x1 = x;
        if (y < a.y1) a.y1 = y;
        if (x > a.x2) a.x2 = x;
        if (y > a.y2) a.y2 = y;
    }
    lv_area_increase(&a, BOOT_HALO_R + 1, BOOT_HALO_R + 1);
    return a;
}

static void boot_invalidate(const lv_area_t *rel) {
    lv_area_t box;
    lv_obj_get_coords(s_boot_anim, &box);
    lv_area_t area = *rel;
    lv_area_move(&area, box.x1, box.y1);
    lv_obj_invalidate_area(s_boot_anim, &area);
}

// Advances the comet and redraws only where it was and where it is now.
static void boot_step(lv_timer_t *t) {
    (void)t;
    s_boot_phase += BOOT_STEP;
    if (s_boot_phase >= TWO_PI) s_boot_phase -= TWO_PI;
    const lv_area_t now = boot_comet_area();
    boot_invalidate(&s_boot_dirty);
    boot_invalidate(&now);
    s_boot_dirty = now;
}

static void boot_dot(lv_layer_t *layer, int x, int y, int r, lv_color_t color, lv_opa_t opa) {
    lv_draw_fill_dsc_t dsc;
    lv_draw_fill_dsc_init(&dsc);
    dsc.color = color;
    dsc.opa = opa;
    dsc.radius = r;
    const lv_area_t a = {x - r, y - r, x + r - 1, y + r - 1};
    lv_draw_fill(layer, &dsc, &a);
}

// Draws the track (two dark strokes, segment by segment as the YAML did) and the comet: 11 trail dots ramping in
// size, blue and opacity towards a white head with a light-blue halo (boot-animation.yaml 139-195).
static void boot_draw(lv_event_t *e) {
    lv_layer_t *layer = lv_event_get_layer(e);
    const lv_area_t clip = layer->_clip_area;
    lv_area_t box;
    lv_obj_get_coords(s_boot_anim, &box);
    const int ox = box.x1;
    const int oy = box.y1;

    lv_draw_line_dsc_t outer, inner;
    lv_draw_line_dsc_init(&outer);
    outer.width = 10;
    outer.opa = LV_OPA_80;
    outer.color = lv_color_hex(0x2A2F38);
    outer.round_start = 1;
    outer.round_end = 1;
    lv_draw_line_dsc_init(&inner);
    inner.width = 6;
    inner.opa = LV_OPA_70;
    inner.color = lv_color_hex(0x1A1F27);
    inner.round_start = 1;
    inner.round_end = 1;
    for (int i = 1; i <= BOOT_SEG; i++) {
        const lv_point_t p0 = {ox + s_boot_path[i - 1].x, oy + s_boot_path[i - 1].y};
        const lv_point_t p1 = {ox + s_boot_path[i].x, oy + s_boot_path[i].y};
        // Segments away from the area being redrawn are skipped (the comet moves; the track does not).
        const int pad = outer.width / 2 + 1;
        if (LV_MAX(p0.x, p1.x) + pad < clip.x1 || LV_MIN(p0.x, p1.x) - pad > clip.x2 ||
            LV_MAX(p0.y, p1.y) + pad < clip.y1 || LV_MIN(p0.y, p1.y) - pad > clip.y2) {
            continue;
        }
        outer.p1 = lv_point_to_precise(&p0);
        outer.p2 = lv_point_to_precise(&p1);
        lv_draw_line(layer, &outer);
        inner.p1 = outer.p1;
        inner.p2 = outer.p2;
        lv_draw_line(layer, &inner);
    }

    for (int i = BOOT_TAIL; i >= 0; i--) {
        int x, y;
        boot_point(boot_wrap(s_boot_phase - BOOT_TAIL_GAP * (float)i), &x, &y);
        const int k = BOOT_TAIL - i;   // 0 at the tail's end, BOOT_TAIL at the head
        const int r = k >= BOOT_TAIL - 1 ? 7 : 2 + k / 4;
        const lv_color_t c = lv_color_make(0x2C, 0x7F, (uint8_t)(180 + (k * 75) / BOOT_TAIL));
        boot_dot(layer, ox + x, oy + y, r, c, (lv_opa_t)(15 + (k * 215) / BOOT_TAIL));
    }
    int hx, hy;
    boot_point(s_boot_phase, &hx, &hy);
    boot_dot(layer, ox + hx, oy + hy, BOOT_HALO_R, lv_color_hex(0x60A8FF), LV_OPA_70);
    boot_dot(layer, ox + hx, oy + hy, BOOT_HEAD_R, lv_color_white(), LV_OPA_COVER);
}

static void boot_tapped(void *user) {
    (void)user;
    if (ui_env()->hide_boot_screen != NULL) ui_env()->hide_boot_screen();
}

static void boot_create(void) {
    s_boot = cover_create();
    // Changed: a tap skips the boot screen (the ESPHome firmware needed a long press).
    ui_on_tap(s_boot, boot_tapped, NULL);

    // Drawn by its callback from the first frame, so no empty or half-drawn box ever shows.
    s_boot_anim = ui_box(s_boot, 0, 0, BOOT_W, BOOT_H);
    lv_obj_align(s_boot_anim, LV_ALIGN_CENTER, 0, -24);
    lv_obj_add_event_cb(s_boot_anim, boot_draw, LV_EVENT_DRAW_MAIN, NULL);
    boot_path_init();
    s_boot_dirty = boot_comet_area();

    lv_obj_t *caption = ui_label(s_boot, UI_FONT_25, UI_C_TEXT, "STARTING UP");
    lv_obj_set_width(caption, UI_W);
    lv_obj_set_style_text_align(caption, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(caption, LV_ALIGN_BOTTOM_MID, 0, -50);

    s_boot_timer = lv_timer_create(boot_step, BOOT_PERIOD_MS, NULL);
    lv_timer_pause(s_boot_timer);
}

// ---- Public ---------------------------------------------------------------------------------------------------------

void ui_overlays_create(void) {
    lv_obj_remove_flag(lv_layer_top(), LV_OBJ_FLAG_SCROLLABLE);
    // Creation order is drawing order: boot covers everything, the saver covers the offline screen.
    offline_create();
    saver_create();
    boot_create();
}

void ui_overlays_boot_to_front(void) {
    lv_obj_move_foreground(s_boot);
}

void ui_overlays_update(const ui_model_t *m) {
    const hk_disp_t disp = m->ctl.disp;

    overlay_show(s_boot, s_boot_timer, disp == HK_DISP_BOOT);

    saver_set_count(m->settings.particles);
    if (overlay_show(s_saver, s_saver_timer, disp == HK_DISP_SCREENSAVER)) saver_start();

    const bool offline = m->ctl.offline_shown && disp != HK_DISP_BOOT;
    if (offline) offline_update(m);
    overlay_show(s_offline, NULL, offline);
}
