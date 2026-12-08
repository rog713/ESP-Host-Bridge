// HOME, the launcher (pages.yaml 1-183): tiles around a centre hub on a dark background with blue dividing lines.
// The layout (contracts/hb1/README.md, "Layouts") gives up to four HOME pages, swiped left and right with dots at the
// bottom, and each page's tiles in the four quadrants as the ESPHome firmware drew them (a six-place grid was
// dropped: too small on this display). A tap on a tile opens its page; an empty place does nothing; a long press on
// the hub starts the screensaver. With one HOME page there are no swipes, as before; swipe up does
// nothing on a HOME page.
#include <stdint.h>

#include "ui_internal.h"

// Geometry and colours from host-key-base.yaml (HOME_TILE_W/H) and scripts.yaml draw_home_bg.
#define TILE_W 226
#define TILE_H 138
#define HUB_R 54                 // hub circle radius
#define MASK_D 96                // black disc behind the centre button
#define CENTRE_D 100             // centre button
#define TILE_RADIUS 10           // rounding of the pressed highlight
#define C_HOME_BG 0x05070B
#define C_HOME_ACCENT 0x4A7AD8   // dividing lines and hub ring
#define C_HUB_FILL 0x090E16

// The layout's icons, in the contract's order (hk_layout.h; the glyphs are in tools/make_ui_fonts.py).
static const char *const ICON_GLYPHS[HK_ICON_COUNT] = {
    "\xF3\xB0\x90\x8C",  // play U+F040C
    "\xF3\xB0\xA1\xA8",  // docker U+F0868
    "\xF3\xB0\x8D\xBA",  // vms U+F037A
    "\xF3\xB1\xB1\xAA",  // info U+F1C6A
    "\xF3\xB0\xA2\xBB",  // settings U+F08BB
    "\xF3\xB0\x8A\x9A",  // gauge U+F029A
    "\xF3\xB0\x84\xAA",  // chart U+F012A
    "\xF3\xB0\x94\x8F",  // thermometer U+F050F
    "\xF3\xB0\x8B\x8A",  // disk U+F02CA
    "\xF3\xB0\x8C\x97",  // network U+F0317
    "\xF3\xB0\x92\x8B",  // server U+F048B
    "\xF3\xB0\xBB\xA0",  // cpu U+F0EE0
    "\xF3\xB0\x8D\x9B",  // memory U+F035B
    "\xF3\xB0\x85\x90",  // clock U+F0150
    "\xF3\xB0\x94\x82",  // tv U+F0502
    "\xF3\xB0\x86\xBC",  // database U+F01BC
    "\xF3\xB0\x95\xA5",  // shield U+F0565
    "\xF3\xB0\x91\xA9",  // router U+F0469
    "\xF3\xB0\x96\x9F",  // web U+F059F
    "\xF3\xB0\x9E\xAE",  // camera U+F07AE
    "\xF3\xB0\x9A\xA9",  // robot U+F06A9
    "\xF3\xB0\x87\x9A",  // download U+F01DA
    "\xF3\xB0\x90\xB1",  // puzzle U+F0431
    "\xF3\xB0\x8A\x97",  // games U+F0297
};

// Each place: its box, and how far its icon sits from the box's centre, towards the hub.
typedef struct {
    int16_t x, y, w, h, dx, dy;
} place_box_t;

static const place_box_t GRID4[HK_PLACE_COUNT] = {
    [HK_PLACE_TL] = {0, 0, TILE_W, TILE_H, -8, -8},
    [HK_PLACE_TR] = {UI_W - TILE_W, 0, TILE_W, TILE_H, 8, -8},
    [HK_PLACE_BL] = {0, UI_H - TILE_H, TILE_W, TILE_H, -8, 8},
    [HK_PLACE_BR] = {UI_W - TILE_W, UI_H - TILE_H, TILE_W, TILE_H, 8, 8},
};

// One HOME page's screen and what update() keeps in step on it.
typedef struct {
    lv_obj_t *screen;
    int count;
    lv_obj_t *tiles[HK_LAYOUT_TILES];
    lv_obj_t *icons[HK_LAYOUT_TILES];
    uint8_t icon_of[HK_LAYOUT_TILES];     // the tile's icon (hk_layout icon index)
    uint8_t list_of[HK_LAYOUT_TILES];     // HK_PAGE_DOCKER / HK_PAGE_VMS when the tile opens a workload list
    lv_obj_t *centre_icon;
    ui_dots_t *dots;                      // which HOME page this is, when there are several
    // What update() last applied; -1 forces the next update to apply everything.
    int8_t shown_ha, shown_docker, shown_vms;
} home_t;

static home_t s_homes[HK_LAYOUT_HOMES];

// The dots sit in a small black pill at the bottom centre, over the dividing line.
#define DOTS_PILL_H 16
#define DOTS_Y (UI_H - DOTS_PILL_H - 4)

// Changed: no 350 ms tap guard after HOME loads. The ESPHome firmware needed it because the release of the swipe or
// long press that brought you here could tap a tile; LVGL sends that release to the widget the touch started on, on
// the previous page, and a swipe never taps (ui_internal.h "Touch").
static void tile_tapped(void *user) {
    // The page is looked up at the tap, so a tile opening RING follows the ring's first page.
    ui_show_page(ui_page_of_ref((int)(intptr_t)user));
}

static void centre_held(void *user) {
    (void)user;
    const ui_env_t *env = ui_env();
    if (env->start_screensaver != NULL) env->start_screensaver();
}

static const char *glyph(int icon, bool ha) {
    // Home Assistant's own icons for its apps and integrations, as the ESPHome firmware drew them.
    if (ha && icon == HK_ICON_DOCKER) return UI_ICON_HA_APPS;
    if (ha && icon == HK_ICON_VMS) return UI_ICON_HA_INTEGRATIONS;
    return icon >= 0 && icon < HK_ICON_COUNT ? ICON_GLYPHS[icon] : "";
}

static lv_obj_t *line(lv_obj_t *screen, int x, int y, int w, int h) {
    lv_obj_t *o = ui_box(screen, x, y, w, h);
    lv_obj_set_style_bg_color(o, ui_color(C_HOME_ACCENT), 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    return o;
}

static uint8_t list_kind(const hk_layout_t *l, int ref) {
    if (ref == HK_REF_DOCKER) return HK_PAGE_DOCKER;
    if (ref == HK_REF_VMS) return HK_PAGE_VMS;
    if (HK_REF_IS_CUSTOM(ref)) {
        const uint8_t kind = l->pages[ref - HK_REF_P1].kind;
        if (kind == HK_PAGE_DOCKER || kind == HK_PAGE_VMS) return kind;
    }
    return HK_PAGE_UNUSED;
}

static void home_build(home_t *s, const hk_layout_t *layout, int index) {
    if (s->screen == NULL) return;
    lv_obj_clean(s->screen);
    s->count = 0;
    s->dots = NULL;
    s->centre_icon = NULL;
    s->shown_ha = s->shown_docker = s->shown_vms = -1;
    if (index >= layout->home_count) return;   // not in the layout: an empty screen nobody shows
    const hk_home_t *home = &layout->homes[index];
    lv_obj_t *screen = s->screen;
    const int cx = UI_W / 2;
    const int cy = UI_H / 2;
    const place_box_t *boxes = GRID4;
    const bool ha = ui_model() != NULL && ui_model()->state.mode == HK_HOST_HOMEASSISTANT;
    const bool several = layout->home_count > 1;

    // Background: near-black fill, 1 px blue lines between the places, and the hub circle over them (which hides
    // the lines' middle). Plain objects instead of the YAML's full-screen canvas: no 250 KB pixel buffer.
    lv_obj_set_style_bg_color(screen, ui_color(C_HOME_BG), 0);
    line(screen, cx, 0, 1, UI_H);
    line(screen, 0, cy, UI_W, 1);
    lv_obj_t *hub = ui_box(screen, cx - HUB_R, cy - HUB_R, HUB_R * 2, HUB_R * 2);
    lv_obj_set_style_radius(hub, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(hub, ui_color(C_HUB_FILL), 0);
    lv_obj_set_style_bg_opa(hub, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(hub, 2, 0);
    lv_obj_set_style_border_color(hub, ui_color(C_HOME_ACCENT), 0);
    lv_obj_set_style_border_opa(hub, LV_OPA_80, 0);

    // The tiles, transparent, each with its icon nudged towards the hub. An empty place gets nothing.
    for (int i = 0; i < home->tile_count && i < HK_LAYOUT_TILES; i++) {
        const hk_tile_t *t = &home->tiles[i];
        const place_box_t *b = &boxes[t->place];
        lv_obj_t *tile = ui_box(screen, b->x, b->y, b->w, b->h);
        lv_obj_set_style_radius(tile, TILE_RADIUS, 0);
        lv_obj_t *label = ui_label(tile, UI_ICON_60, UI_C_LAUNCHER_ICON, glyph(t->icon, ha));
        lv_obj_align(label, LV_ALIGN_CENTER, b->dx, b->dy);
        ui_add_press_style(tile);
        ui_on_tap(tile, tile_tapped, (void *)(intptr_t)t->page);
        s->tiles[s->count] = tile;
        s->icons[s->count] = label;
        s->icon_of[s->count] = t->icon;
        s->list_of[s->count] = list_kind(layout, t->page);
        s->count++;
    }

    // A black disc under the centre button, over the tiles, so the hub reads as a ring around the button.
    lv_obj_t *mask = ui_box(screen, cx - MASK_D / 2, cy - MASK_D / 2, MASK_D, MASK_D);
    lv_obj_set_style_radius(mask, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_color(mask, ui_color(UI_C_BG), 0);
    lv_obj_set_style_bg_opa(mask, LV_OPA_COVER, 0);

    // The centre button: a short tap does nothing; a long press starts the screensaver.
    lv_obj_t *centre = ui_box(screen, cx - CENTRE_D / 2, cy - CENTRE_D / 2, CENTRE_D, CENTRE_D);
    lv_obj_set_style_radius(centre, TILE_RADIUS, 0);
    s->centre_icon = ui_label(centre, UI_MI_60, UI_C_TEXT, UI_MI_STORAGE);
    lv_obj_align(s->centre_icon, LV_ALIGN_CENTER, 0, -1);
    ui_add_press_style(centre);
    ui_on_hold(centre, centre_held, NULL);

    // Several HOME pages: which one this is, in a black pill at the bottom centre over the dividing line. It takes a
    // tap itself, so one on the dots opens nothing; swipes still pass through.
    if (several) {
        const int w = UI_DOTS_WIDTH(layout->home_count) + 16;
        lv_obj_t *pill = ui_box(screen, cx - w / 2, DOTS_Y, w, DOTS_PILL_H);
        lv_obj_add_flag(pill, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_radius(pill, DOTS_PILL_H / 2, 0);
        lv_obj_set_style_bg_color(pill, ui_color(UI_C_BG), 0);
        lv_obj_set_style_bg_opa(pill, LV_OPA_COVER, 0);
        s->dots = ui_dots_create(pill, HK_LAYOUT_HOMES);
        lv_obj_center(ui_dots_obj(s->dots));
        ui_dots_set(s->dots, layout->home_count, index);
    }
}

void ui_home_build(const hk_layout_t *layout) {
    for (int i = 0; i < HK_LAYOUT_HOMES; i++) home_build(&s_homes[i], layout, i);
}

static home_t *current_home(void) {
    const int index = ui_home_index(ui_current_page());
    return index >= 0 && index < HK_LAYOUT_HOMES ? &s_homes[index] : NULL;
}

// Icons follow the host mode, tiles follow which workload lists the host polls (scripts.yaml sync_home_launchers).
// Widgets are touched only when the value they show changes.
static void home_update(const ui_model_t *m) {
    home_t *s = current_home();
    if (s == NULL || s->centre_icon == NULL) return;
    const int8_t ha = m->state.mode == HK_HOST_HOMEASSISTANT;
    if (ha != s->shown_ha) {
        s->shown_ha = ha;
        for (int i = 0; i < s->count; i++) {
            if (s->icon_of[i] == HK_ICON_DOCKER || s->icon_of[i] == HK_ICON_VMS) lv_label_set_text(s->icons[i], glyph(s->icon_of[i], ha));
        }
        lv_obj_set_style_text_font(s->centre_icon, ui_font(ha ? UI_ICON_60 : UI_MI_60), 0);
        lv_label_set_text(s->centre_icon, ha ? UI_ICON_HA_CENTRE : UI_MI_STORAGE);
    }

    // Changed (bug fix): each workload tile follows its own list. Once the host speaks HB1 a tile opening the VM list
    // (or a layout page listing VMs) hides when VM polling is off, and one opening Docker when Docker polling is off;
    // before that all show. (The ESPHome firmware hid the VM tile only when both lists were off and never hid the
    // Docker tile.)
    const bool known = m->state.hb1_seen;
    const int8_t vms = !known || m->state.vm_meta.enabled;
    const int8_t docker = !known || m->state.docker_meta.enabled;
    if (vms != s->shown_vms || docker != s->shown_docker) {
        s->shown_vms = vms;
        s->shown_docker = docker;
        for (int i = 0; i < s->count; i++) {
            if (s->list_of[i] == HK_PAGE_DOCKER) ui_set_visible(s->tiles[i], docker);
            else if (s->list_of[i] == HK_PAGE_VMS) ui_set_visible(s->tiles[i], vms);
        }
    }
}

// Left is the next HOME page, right the one before, round (ui_core passes only those, and only on a HOME page).
static void home_gesture(lv_dir_t dir) {
    const int n = ui_layout()->home_count;
    const int index = ui_home_index(ui_current_page());
    if (n < 2 || index < 0) return;
    ui_show_page(ui_home_page((index + n + (dir == LV_DIR_LEFT ? 1 : -1)) % n));
}

static void home_create(lv_obj_t *screen) {
    s_homes[0].screen = screen;
    home_build(&s_homes[0], ui_layout(), 0);
}
static void home_2_create(lv_obj_t *screen) {
    s_homes[1].screen = screen;
}
static void home_3_create(lv_obj_t *screen) {
    s_homes[2].screen = screen;
}
static void home_4_create(lv_obj_t *screen) {
    s_homes[3].screen = screen;
}

const ui_page_t ui_page_home = {
    .view = "HOME",
    .create = home_create,
    .on_show = NULL,
    .update = home_update,
    .on_gesture = home_gesture,
};
const ui_page_t ui_page_home_2 = {.view = "HOME_2", .create = home_2_create, .update = home_update, .on_gesture = home_gesture};
const ui_page_t ui_page_home_3 = {.view = "HOME_3", .create = home_3_create, .update = home_update, .on_gesture = home_gesture};
const ui_page_t ui_page_home_4 = {.view = "HOME_4", .create = home_4_create, .update = home_update, .on_gesture = home_gesture};
