// Shared by the page modules: the page table, navigation, the theme and the common widgets.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "lvgl.h"
#include "ui.h"
#include "ui_dots.h"

#ifdef __cplusplus
extern "C" {
#endif

// ---- Pages ----------------------------------------------------------------------------------------------------------

typedef enum {
    UI_PAGE_HOME = 0,
    UI_PAGE_INFO_NETWORK,     // Info_1
    UI_PAGE_INFO_SYSTEM,      // Info_2
    UI_PAGE_INFO_CPU_TEMP,    // Info_3
    UI_PAGE_INFO_DISK_TEMP,   // Info_4
    UI_PAGE_INFO_DISK_USAGE,  // Info_5
    UI_PAGE_INFO_HOST,        // Info_8 in the YAML, sixth in the ring
    UI_PAGE_INFO_UPTIME,      // Info_7 in the YAML, seventh in the ring
    UI_PAGE_DOCKER,           // WORKLOADS
    UI_PAGE_VMS,              // WORKLOAD_VMS
    UI_PAGE_SETTINGS_1,
    UI_PAGE_SETTINGS_2,
    UI_PAGE_HOME_2,           // the layout's second to fourth HOME pages (VIEW HOME_2 .. HOME_4)
    UI_PAGE_HOME_3,
    UI_PAGE_HOME_4,
    UI_PAGE_CUSTOM_0,         // the layout's own pages P1 .. P8 (VIEW PAGE_1 .. PAGE_8), built from the layout
    UI_PAGE_COUNT = UI_PAGE_CUSTOM_0 + HK_LAYOUT_PAGES,
} ui_page_id_t;

#define UI_INFO_FIRST UI_PAGE_INFO_NETWORK
#define UI_INFO_COUNT 7           // the built-in info pages (the default ring)
#define UI_RING_MAX HK_LAYOUT_RING

typedef struct {
    const char *view;                              // VIEW name for the host ("HOME", "DOCKER", "INFO_1", ...)
    void (*create)(lv_obj_t *screen);              // builds the page's widgets once, on its own screen
    void (*on_show)(const ui_model_t *m);          // the page became current (may be NULL)
    void (*update)(const ui_model_t *m);           // refresh while current, a few times a second (may be NULL)
    void (*on_gesture)(lv_dir_t dir);              // a swipe; NULL means only "up goes HOME"
} ui_page_t;

// Each page module defines its entry; ui_core.c lists them in ui_page_id_t order.
extern const ui_page_t ui_page_home, ui_page_home_2, ui_page_home_3, ui_page_home_4;
extern const ui_page_t ui_page_info_network, ui_page_info_system, ui_page_info_cpu_temp, ui_page_info_disk_temp,
    ui_page_info_disk_usage, ui_page_info_host, ui_page_info_uptime;
extern const ui_page_t ui_page_docker, ui_page_vms;
extern const ui_page_t ui_page_settings_1, ui_page_settings_2;

extern const ui_page_t ui_page_custom[HK_LAYOUT_PAGES];

// Shows a page (no animation). Pages call it for their own navigation. A layout page the layout does not have is
// not shown.
void ui_show_page(ui_page_id_t id);
ui_page_id_t ui_current_page(void);

// ---- The layout (contracts/hb1/README.md, "Layouts") ----------------------------------------------------------------
// HOME's tiles, the info ring and the layout's own pages come from the layout the app hands to ui_set_layout (the
// built-in default until then).
const hk_layout_t *ui_layout(void);
// The page a layout reference names (HK_REF_RING: the first page of the ring); UI_PAGE_COUNT for none.
ui_page_id_t ui_page_of_ref(int ref);
// The ring: the page after (dir 1) or before (dir -1) a ring page; the page itself when it is not in the ring.
ui_page_id_t ui_ring_neighbour(ui_page_id_t page, int dir);
// Where a page sits in the ring (0-based), -1 when it is not in it; and how many pages the ring holds.
int ui_ring_index(ui_page_id_t page);
int ui_ring_count(void);
// A ring-capable page's header dots: ui_show_page lights the page's place in the ring, or hides them out of it.
void ui_register_ring_dots(ui_page_id_t page, ui_dots_t *dots);

// The HOME pages: the page of HOME page index (0-based), the index of a page (-1 when it is not a HOME page), and the
// HOME page last shown (where swipe up and a header tap go).
ui_page_id_t ui_home_page(int index);
int ui_home_index(ui_page_id_t page);
void ui_show_home(void);

// Built by ui_set_layout: the HOME pages' tiles (ui_home.c), a layout page (ui_custom.c) on its screen.
void ui_home_build(const hk_layout_t *layout);
void ui_custom_build(int slot, lv_obj_t *screen, const hk_layout_t *layout);
// A workload list page of the layout (ui_workloads.c): only the named items, under the page's own title.
void ui_workloads_custom_build(int slot, lv_obj_t *screen, bool docker, const char *title, const hk_layout_t *layout);
void ui_workloads_custom_show(int slot);
void ui_workloads_custom_update(int slot, const ui_model_t *m);
void ui_workloads_custom_gesture(int slot, lv_dir_t dir);

// The app's callbacks and the latest model (never NULL after ui_init).
const ui_env_t *ui_env(void);
const ui_model_t *ui_model(void);

// While a slider is held, swipes are ignored on every page.
void ui_set_gesture_capture(bool held);

// The bezel alignment pattern, over everything until tapped (ui_bezel.c).
void ui_bezel_show(void);
void ui_bezel_hide(void);
bool ui_bezel_showing(void);

// ---- Touch ----------------------------------------------------------------------------------------------------------
// LVGL still sends CLICKED when a swipe is let go, and LONG_PRESSED after 400 ms however far the finger has moved
// (under its 50 px swipe threshold). The ESPHome firmware worked round that with long presses and a tap guard on
// HOME. Here a recognised swipe ends the touch for every widget (lv_indev_wait_release), and taps and holds count only
// while the finger has stayed within UI_TOUCH_SLOP of where it went down. Pages register them with these helpers,
// never with LV_EVENT_CLICKED / LV_EVENT_LONG_PRESSED directly.

#define UI_TOUCH_SLOP 16   // px a finger may wander and still tap or hold

typedef void (*ui_action_cb_t)(void *user);

// A tap: finger down and up in place, any duration. For widgets that also have a hold, use ui_on_short_tap.
void ui_on_tap(lv_obj_t *obj, ui_action_cb_t cb, void *user);
// A tap released before the hold time (LVGL's 400 ms), so a hold on the same widget does not also tap.
void ui_on_short_tap(lv_obj_t *obj, ui_action_cb_t cb, void *user);
// A hold: 400 ms in place.
void ui_on_hold(lv_obj_t *obj, ui_action_cb_t cb, void *user);

// The current touch is still a candidate for a tap or a hold: no swipe and no wandering. For widgets that time a hold
// themselves (Shutdown and Restart).
bool ui_touch_still(void);

// Sends a command to the host through the app: a verb and, for the workload verbs, the target's name (else NULL).
void ui_command(const char *verb, const char *target);

// ---- Overlays (ui_overlays.c, ui_workloads.c) -----------------------------------------------------------------------

// Built on LVGL's top layer by ui_init; shown and hidden by ui_update from the model.
void ui_overlays_create(void);
void ui_overlays_update(const ui_model_t *m);
// A detail overlay (Docker or VM) is open: ui_core closes it when the screensaver or sleep takes over.
void ui_workloads_close_modals(void);
// Opens the detail overlay for an item of the sorted list (index into state.docker / state.vms); false when there is
// no such item. Row long presses call these; the Mac renders call them directly.
bool ui_workloads_open_docker_modal(int index);
bool ui_workloads_open_vm_modal(int index);
// Puts the boot screen back above everything else on the top layer (after ui_core adds its answer toast there).
void ui_overlays_boot_to_front(void);
// A Docker or VM detail overlay is open (for the touch tests).
bool ui_workloads_modal_open(void);
// Moves a workload list to a deck page (0-based, 3 rows a page), for the renders.
void ui_workloads_set_deck_page(ui_page_id_t page, int deck_page);

// ---- Theme (ui_theme.c) ---------------------------------------------------------------------------------------------

// Palette tokens (theme.yaml) and the colours the YAML hard-coded (pages.md "Theme and fonts").
#define UI_C_BG 0x000000
#define UI_C_PANEL_BG 0x0B1E4A
#define UI_C_PANEL_BORDER 0x2D58BC
#define UI_C_SERVICE_BG 0x08111E
#define UI_C_SERVICE_BG_ALT 0x0B1628
#define UI_C_SERVICE_BORDER 0x335A9F
#define UI_C_TEXT_MUTED 0x9CA3AF
#define UI_C_TEXT_SOFT 0xD1D5DB
#define UI_C_TEXT_HIGHLIGHT 0xE0F2FE
#define UI_C_TEXT_ALT 0xF3E8FF
#define UI_C_CHART_BG 0x2D58BC
#define UI_C_CHART_BORDER 0x60A5FA
#define UI_C_TEXT 0xFFFFFF
#define UI_C_DOT_ACTIVE 0xBFE9FF
#define UI_C_DOT_BORDER 0xE0F2FE
#define UI_C_DOT_INACTIVE 0x7FC4FF
#define UI_C_LAUNCHER_ICON 0xE7ECF7
#define UI_C_SERIES_1 0x38BDF8   // RX, CPU, temperatures
#define UI_C_SERIES_2 0xA855F7   // TX, memory
#define UI_C_GRID 0x001544
#define UI_C_LIVE 0x86EFAC
#define UI_C_LOADING 0xFCD34D
#define UI_C_STALE 0xFDBA74
#define UI_C_OFFLINE 0xF9A8D4
#define UI_C_GREY 0x9CA3AF       // DISABLED, UNAVAILABLE, stale digits
#define UI_C_EMPTY_SUBTITLE 0x93C5FD
#define UI_C_HOLD_FILL 0x60A5FA

static inline lv_color_t ui_color(uint32_t hex) {
    return lv_color_hex(hex);
}

typedef enum {
    UI_FONT_14 = 0,   // Arimo, the ESPHome firmware's arimo_14 ...
    UI_FONT_16,
    UI_FONT_20,
    UI_FONT_25,
    UI_FONT_34,
    UI_ICON_22,       // Material Design Icons at the sizes the YAML used
    UI_ICON_24,
    UI_ICON_32,
    UI_ICON_60,
    UI_MI_60,         // Material Icons 60 (HOME's centre "storage" glyph)
    UI_FONT_COUNT,
} ui_font_id_t;

const lv_font_t *ui_font(ui_font_id_t id);

// Icon code points, as UTF-8 strings for labels.
#define UI_ICON_SETTINGS "\xF3\xB0\xA2\xBB"   // U+F08BB
#define UI_ICON_DOCKER "\xF3\xB0\xA1\xA8"     // U+F0868
#define UI_ICON_VMS "\xF3\xB0\x8D\xBA"        // U+F037A
#define UI_ICON_INFO "\xF3\xB1\xB1\xAA"       // U+F1C6A
#define UI_ICON_HA_CENTRE "\xF3\xB0\x9F\x90"  // U+F07D0
#define UI_ICON_HA_APPS "\xF3\xB0\xA9\xA6"    // U+F0A66
#define UI_ICON_HA_INTEGRATIONS "\xF3\xB0\xBE\xB0"  // U+F0FB0
#define UI_MI_STORAGE "\xEE\x87\x9B"          // U+E1DB

void ui_theme_init(void);

// ---- Common widgets (ui_theme.c) ------------------------------------------------------------------------------------

// A page screen: black, not scrollable, gestures on. Each page gets one from ui_core before create() runs.
lv_obj_t *ui_screen_create(void);

// The 60 px page header: black, blue bottom rule, centred title; a tap goes HOME. With dots_max > 0 it has a row of
// page dots at the right (hidden until ui_dots_set gives it two or more). Callers keep the struct; nothing reaches into
// the header's children.
#define UI_HEADER_H 60
typedef struct {
    lv_obj_t *root;
    lv_obj_t *title;
    ui_dots_t *dots;   // NULL when made with dots_max 0
} ui_header_t;
ui_header_t ui_header_create(lv_obj_t *screen, const char *title, uint8_t dots_max);

// A hint ("Swipe left/right") at y, centred; hidden for good after the first touch since boot.
lv_obj_t *ui_hint_create(lv_obj_t *parent, const char *text, int y);
// Hides every hint once the model says the first touch has happened (ui_core calls it).
void ui_theme_sync_hints(bool dismissed);
// How many hints are kept for that (for the tests: deleted pages' hints must leave the list).
int ui_theme_hint_count(void);

// Status badges.
typedef enum {
    UI_BADGE_NONE = 0,   // "NO DATA" (before the first refresh)
    UI_BADGE_LIVE,
    UI_BADGE_LOADING,
    UI_BADGE_STALE,
    UI_BADGE_OFFLINE,
    UI_BADGE_DISABLED,
    UI_BADGE_UNAVAILABLE,
} ui_badge_t;

lv_obj_t *ui_badge_create(lv_obj_t *parent);
void ui_badge_set(lv_obj_t *badge, ui_badge_t state);
uint32_t ui_badge_color(ui_badge_t state);

// The badge for one metric, in the ESPHome order: UNAVAILABLE (when !available), OFFLINE, LOADING (no value yet;
// UNAVAILABLE when a version 2 host said it could not read it), STALE, LIVE. Changed: OFFLINE is the controller's host state (hk_ctl_host_away), not a fixed 5 s.
ui_badge_t ui_metric_badge(const ui_model_t *m, const hk_metric_t *metric, bool available);
// The host counts as offline for badges and empty states.
bool ui_host_offline(const ui_model_t *m);

// The shared pressed look (darker blue fill, brighter border, nudged down 2 px, pale-blue text) for any button.
void ui_add_press_style(lv_obj_t *obj);

// A plain container: no background, border, padding or scrolling, not clickable.
lv_obj_t *ui_box(lv_obj_t *parent, int x, int y, int w, int h);

// A label with a font and colour.
lv_obj_t *ui_label(lv_obj_t *parent, ui_font_id_t font, uint32_t color, const char *text);

// Sets a label's text only when it changed (avoids redraws).
void ui_set_text(lv_obj_t *label, const char *text);
void ui_set_visible(lv_obj_t *obj, bool visible);

// Styles from theme.yaml, ready to add to objects.
extern lv_style_t ui_style_info_card;       // theme_info_card
extern lv_style_t ui_style_chart_box;       // theme_chart_box
extern lv_style_t ui_style_row_card;        // theme_service_row_card
extern lv_style_t ui_style_state_chip;      // theme_service_state_chip
extern lv_style_t ui_style_metric_label;    // theme_metric_label
extern lv_style_t ui_style_metric_unit;     // theme_metric_unit_small
extern lv_style_t ui_style_value_primary;   // theme_metric_value_primary
extern lv_style_t ui_style_value_alt;       // theme_metric_value_alt
extern lv_style_t ui_style_glass_button;    // the power buttons' blue glass

#ifdef __cplusplus
}
#endif
