// The workload pages and their detail overlays: WORKLOADS (Docker containers, "Apps" in Home Assistant mode) and
// WORKLOAD_VMS (virtual machines, "Integrations" in Home Assistant mode), three row cards per deck page, and the Docker
// and VM control cards on LVGL's top layer.
// Layout from esphome/packages/ui/pages.yaml (WORKLOADS about 184-520, WORKLOAD_VMS about 2552-2873) and
// esphome/host-key-base.yaml (docker_name_modal 536-759, vms_name_modal 761-1031); behaviour from
// esphome/packages/core/scripts.yaml (paging 186-291, labels 157-178, overlays 513-734, list redraws 880-1489).
// The lists come from the model already parsed and sorted (Docker running first; VMs running, paused, the rest).
#include <stdio.h>
#include <string.h>

#include "ui_internal.h"

#define ROWS 3              // row cards per deck page
#define SHOWN_MAX 10        // items shown at most: 4 deck pages of 3, 3, 3, 1
#define DECK_MAX ((SHOWN_MAX + ROWS - 1) / ROWS)
// A layout's workload list names at most 16 items, so it shows them all: up to 6 deck pages.
#define CUSTOM_SHOWN_MAX HK_LAYOUT_NAMES
#define CUSTOM_DECK_MAX ((CUSTOM_SHOWN_MAX + ROWS - 1) / ROWS)

// The page content sits in a 392 px frame centred on the 456 px screen (INFO_FRAME_W); the row container is 375 px
// wide, centred in it at y 88 with 8 px top padding, and each card sits 8 px in and 4 px down from there.
#define FRAME_X ((UI_W - 392) / 2)
#define ROW_X (FRAME_X + (392 - 375) / 2 + 8)
#define ROW_Y0 (88 + 8 + 4)
#define ROW_PITCH 62
#define ROW_W 359
#define ROW_H 52

// Row and overlay colours the YAML hard-coded (scripts.yaml 1070-1109, 1409-1454, 602-734).
#define C_ROW_TEXT 0xFFFFFF
#define C_EMPTY_TITLE 0xE6F0FF
#define C_CYAN 0x67E8F9      // Docker running icon, VM "other" icon, "none reported" empty state
#define C_LAVENDER 0xC08AFF  // stopped icon
#define C_GREEN 0x86EFAC     // VM running icon
#define C_AMBER 0xFCD34D     // VM paused icon

typedef struct {
    uint32_t text, bg, border;
} pill_colors_t;

static const pill_colors_t PILL_RUNNING = {0xDCF7E8, 0x0F3A26, 0x86EFAC};
static const pill_colors_t PILL_PAUSED = {0xFEF3C7, 0x4A3812, 0xFCD34D};
static const pill_colors_t PILL_STOPPED = {0xFFE7D1, 0x4A2710, 0xFDBA74};
static const pill_colors_t PILL_OTHER = {0xD1D5DB, 0x1F293A, 0x54657A};

typedef enum { WL_DOCKER = 0, WL_VMS } wl_kind_t;

// What the list area shows, in the ESPHome order: disabled first, then (with no data or stale data) offline, loading
// or stale, else the rows (or "none reported").
typedef enum { VIEW_UNSET = 0, VIEW_DISABLED, VIEW_OFFLINE, VIEW_LOADING, VIEW_STALE, VIEW_LIST } wl_view_t;

typedef struct {
    wl_kind_t kind;
    lv_obj_t *card, *icon, *name, *detail, *chip;
    bool used;
    // Changed (bug fix): the row keeps a copy of the item it shows, and its tap opens the overlay from that
    // copy, never from a label's text (the ESPHome VM row handed its two-line label to the overlay and the commands).
    union {
        hk_docker_item_t docker;
        hk_vm_item_t vm;
    } item;
} wl_row_t;

typedef struct {
    wl_kind_t kind;
    int slot;               // the layout page (0-7) for a layout's list, -1 for the built-in Docker and VM pages
    const char *title;      // a layout list's own title (the layout copy in ui_core), else NULL
    ui_header_t header;
    lv_obj_t *badge, *empty_icon, *empty_title, *empty_sub;
    wl_row_t rows[ROWS];
    int deck;               // current deck page, 0-based
    int deck_count;         // deck pages, at least 1
    // What is on screen now, to redraw only when something it depends on changed.
    bool force;
    wl_view_t view;
    uint32_t generation;
    hk_host_mode_t mode;
    int drawn_deck;
    ui_badge_t badge_state;
    bool badge_drawn;
} wl_page_t;

static wl_page_t s_docker = {.kind = WL_DOCKER, .slot = -1};
static wl_page_t s_vms = {.kind = WL_VMS, .slot = -1};
static wl_page_t s_custom[HK_LAYOUT_PAGES];

// ---- Overlays ----------------------------------------------------------------------------------------------------

typedef struct {
    lv_obj_t *label;
    lv_obj_t *button;
} action_t;

typedef struct {
    lv_obj_t *backdrop, *title, *subtitle, *name, *pill, *details;
    action_t start, stop, restart;   // restart only on the VM card
} modal_t;

static modal_t s_dm, s_vm;
static hk_docker_item_t s_dm_item;   // the container the Docker card is for, copied when it opens
static hk_vm_item_t s_vm_item;       // the VM the VM card is for, copied when it opens

static bool ha_mode(const ui_model_t *m) {
    return m != NULL && m->state.mode == HK_HOST_HOMEASSISTANT;
}

static void set_pill(lv_obj_t *label, const pill_colors_t *c) {
    lv_obj_set_style_text_color(label, ui_color(c->text), 0);
    lv_obj_set_style_bg_color(label, ui_color(c->bg), 0);
    lv_obj_set_style_border_color(label, ui_color(c->border), 0);
}

static lv_obj_t *plain_obj(lv_obj_t *parent) {
    lv_obj_t *obj = lv_obj_create(parent);
    lv_obj_remove_style_all(obj);
    lv_obj_remove_flag(obj, LV_OBJ_FLAG_SCROLLABLE);
    return obj;
}

static void modal_hide(modal_t *mo) {
    if (mo->backdrop != NULL) lv_obj_add_flag(mo->backdrop, LV_OBJ_FLAG_HIDDEN);
}

static void close_tapped(void *user) {
    modal_hide(user);
}

// The card shared by both overlays: a dimmed full-screen backdrop that swallows touches without closing, a 432 x 256
// card, a header strip (icon, title, subtitle) that closes on tap, a "×" close button, the body (name, state pill,
// details) and the action footer.
static lv_obj_t *modal_create(modal_t *mo, const char *icon, uint32_t details_color) {
    mo->backdrop = plain_obj(lv_layer_top());
    lv_obj_set_size(mo->backdrop, UI_W, UI_H);
    lv_obj_set_style_bg_color(mo->backdrop, ui_color(0x01050F), 0);
    lv_obj_set_style_bg_opa(mo->backdrop, (lv_opa_t)(255 * 92 / 100), 0);
    lv_obj_add_flag(mo->backdrop, LV_OBJ_FLAG_CLICKABLE);   // touches outside the card stop here and do nothing
    lv_obj_add_flag(mo->backdrop, LV_OBJ_FLAG_HIDDEN);

    lv_obj_t *card = plain_obj(mo->backdrop);
    lv_obj_set_size(card, 432, 256);
    lv_obj_center(card);
    lv_obj_set_style_bg_color(card, ui_color(0x071227), 0);
    lv_obj_set_style_bg_opa(card, (lv_opa_t)(255 * 96 / 100), 0);
    lv_obj_set_style_radius(card, 22, 0);
    lv_obj_set_style_border_width(card, 1, 0);
    lv_obj_set_style_border_color(card, ui_color(0x284D9E), 0);
    lv_obj_set_style_border_opa(card, (lv_opa_t)(255 * 55 / 100), 0);
    lv_obj_add_flag(card, LV_OBJ_FLAG_CLICKABLE);

    lv_obj_t *header = plain_obj(card);
    lv_obj_set_pos(header, 0, 0);
    lv_obj_set_size(header, LV_PCT(100), 60);
    lv_obj_set_style_bg_color(header, ui_color(0x09173C), 0);
    lv_obj_set_style_bg_opa(header, (lv_opa_t)(255 * 92 / 100), 0);
    lv_obj_set_style_border_side(header, LV_BORDER_SIDE_BOTTOM, 0);
    lv_obj_set_style_border_width(header, 1, 0);
    lv_obj_set_style_border_color(header, ui_color(UI_C_PANEL_BORDER), 0);
    lv_obj_set_style_border_opa(header, (lv_opa_t)(255 * 45 / 100), 0);
    lv_obj_set_style_radius(header, 22, 0);
    lv_obj_add_flag(header, LV_OBJ_FLAG_CLICKABLE);
    ui_on_tap(header, close_tapped, mo);
    lv_obj_t *l = ui_label(header, UI_ICON_32, C_CYAN, icon);
    lv_obj_set_pos(l, 20, 14);
    mo->title = ui_label(header, UI_FONT_25, UI_C_TEXT, "");
    lv_obj_set_pos(mo->title, 64, 10);
    mo->subtitle = ui_label(header, UI_FONT_14, UI_C_EMPTY_SUBTITLE, "");
    lv_obj_set_pos(mo->subtitle, 64, 34);

    lv_obj_t *close = plain_obj(card);
    lv_obj_set_size(close, 48, 48);
    lv_obj_align(close, LV_ALIGN_TOP_RIGHT, -12, 10);
    lv_obj_set_style_radius(close, 14, 0);
    lv_obj_set_style_bg_color(close, ui_color(0x08122B), 0);
    lv_obj_set_style_bg_opa(close, (lv_opa_t)(255 * 90 / 100), 0);
    lv_obj_set_style_border_width(close, 1, 0);
    lv_obj_set_style_border_color(close, ui_color(0x4267BF), 0);
    lv_obj_set_style_border_opa(close, (lv_opa_t)(255 * 55 / 100), 0);
    l = ui_label(close, UI_FONT_25, C_EMPTY_TITLE, "\xC3\x97");   // "×"
    lv_obj_center(l);
    ui_add_press_style(close);
    ui_on_tap(close, close_tapped, mo);

    lv_obj_t *body = plain_obj(card);
    lv_obj_set_size(body, LV_PCT(100), 96);
    lv_obj_align(body, LV_ALIGN_TOP_MID, 0, 76);
    // One line, cut with "..." (a fixed height keeps a long name from wrapping).
    mo->name = ui_label(body, UI_FONT_25, UI_C_TEXT, "--");
    lv_obj_set_size(mo->name, 340, lv_font_get_line_height(ui_font(UI_FONT_25)));
    lv_label_set_long_mode(mo->name, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_set_style_text_align(mo->name, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(mo->name, LV_ALIGN_TOP_MID, 0, 2);
    mo->pill = ui_label(body, UI_FONT_16, PILL_STOPPED.text, "Stopped");
    lv_obj_set_style_bg_opa(mo->pill, LV_OPA_90, 0);
    lv_obj_set_style_border_width(mo->pill, 1, 0);
    lv_obj_set_style_border_opa(mo->pill, LV_OPA_70, 0);
    lv_obj_set_style_radius(mo->pill, 12, 0);
    lv_obj_set_style_pad_hor(mo->pill, 12, 0);
    lv_obj_set_style_pad_ver(mo->pill, 5, 0);
    lv_obj_align(mo->pill, LV_ALIGN_TOP_MID, 0, 42);
    mo->details = ui_label(body, UI_FONT_14, details_color, "");
    lv_obj_set_size(mo->details, 340, lv_font_get_line_height(ui_font(UI_FONT_14)));
    lv_label_set_long_mode(mo->details, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_set_style_text_align(mo->details, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(mo->details, LV_ALIGN_TOP_MID, 0, 76);

    lv_obj_t *footer = plain_obj(card);
    lv_obj_set_size(footer, LV_PCT(100), 72);
    lv_obj_align(footer, LV_ALIGN_BOTTOM_MID, 0, 0);
    lv_obj_set_style_bg_color(footer, ui_color(0x050D20), 0);
    lv_obj_set_style_bg_opa(footer, (lv_opa_t)(255 * 86 / 100), 0);
    lv_obj_set_style_border_side(footer, LV_BORDER_SIDE_TOP, 0);
    lv_obj_set_style_border_width(footer, 1, 0);
    lv_obj_set_style_border_color(footer, ui_color(0x223E7A), 0);
    lv_obj_set_style_border_opa(footer, (lv_opa_t)(255 * 55 / 100), 0);
    lv_obj_set_style_radius(footer, 22, 0);
    return footer;
}

// An action button in the footer; its colours are set by style_action() when the card opens.
static void action_create(action_t *a, lv_obj_t *footer, const char *text, lv_align_t align, int x, int w) {
    a->button = plain_obj(footer);
    lv_obj_set_size(a->button, w, 44);
    lv_obj_align(a->button, align, x, 0);
    lv_obj_set_style_radius(a->button, 16, 0);
    lv_obj_set_style_border_width(a->button, 1, 0);
    a->label = ui_label(a->button, UI_FONT_16, UI_C_TEXT_HIGHLIGHT, text);
    lv_obj_center(a->label);
    ui_add_press_style(a->button);
}

// The highlighted / dimmed look of an action (scripts.yaml style_action). A dimmed button still works.
static void style_action(const action_t *a, bool active, uint32_t bg, uint32_t border, uint32_t text) {
    lv_obj_set_style_bg_color(a->button, ui_color(active ? bg : 0x0B142A), 0);
    lv_obj_set_style_bg_opa(a->button, active ? LV_OPA_90 : LV_OPA_80, 0);
    lv_obj_set_style_border_color(a->button, ui_color(active ? border : 0x223E7A), 0);
    lv_obj_set_style_border_opa(a->button, active ? LV_OPA_70 : LV_OPA_40, 0);
    lv_obj_set_style_text_color(a->label, ui_color(active ? text : 0x7D8BA8), 0);
}

// Sends the verb for the item the card was opened for, then closes the card. Nothing is sent for an empty name (the
// rows never open the card for one, so this is only a guard).
static void send_and_close(modal_t *mo, const char *verb, const char *name) {
    if (name[0] != '\0') ui_command(verb, name);
    modal_hide(mo);
}

// An item whose name had to be cut (over 127 bytes) gets no command: the host could not match the cut name.
static void docker_action(void *verb) {
    send_and_close(&s_dm, verb, s_dm_item.name_cut ? "" : s_dm_item.name);
}

static void vm_action(void *verb) {
    send_and_close(&s_vm, verb, s_vm_item.name_cut ? "" : s_vm_item.name);
}

static void docker_modal_create(void) {
    lv_obj_t *footer = modal_create(&s_dm, UI_ICON_DOCKER, UI_C_EMPTY_SUBTITLE);
    action_create(&s_dm.start, footer, "Start", LV_ALIGN_LEFT_MID, 20, 176);
    action_create(&s_dm.stop, footer, "Stop", LV_ALIGN_RIGHT_MID, -20, 176);
    ui_on_tap(s_dm.start.button, docker_action, (void *)"docker_start");
    ui_on_tap(s_dm.stop.button, docker_action, (void *)"docker_stop");
}

static void vm_modal_create(void) {
    lv_obj_t *footer = modal_create(&s_vm, UI_ICON_VMS, UI_C_GREY);
    action_create(&s_vm.start, footer, "Start", LV_ALIGN_LEFT_MID, 18, 118);
    action_create(&s_vm.stop, footer, "Stop", LV_ALIGN_CENTER, 0, 118);
    action_create(&s_vm.restart, footer, "Restart", LV_ALIGN_RIGHT_MID, -18, 118);
    ui_on_tap(s_vm.start.button, vm_action, (void *)"vm_start");
    // A tap on Stop asks the guest to shut down; holding it forces it off. LVGL sends no short click after a long
    // press, so a hold sends only the force stop.
    ui_on_short_tap(s_vm.stop.button, vm_action, (void *)"vm_stop");
    ui_on_hold(s_vm.stop.button, vm_action, (void *)"vm_force_stop");
    ui_on_tap(s_vm.restart.button, vm_action, (void *)"vm_restart");
}

// The cards are built with the pages, before ui_overlays_create, so the boot, host offline and screensaver screens
// sit above them on the top layer and still cover an open card; it is not moved to the front.
static void modal_show(modal_t *mo) {
    lv_obj_remove_flag(mo->backdrop, LV_OBJ_FLAG_HIDDEN);
}

// "<n> vCPU / <m> MiB", or only the one that is known; NULL when neither is.
static const char *vm_resources(const hk_vm_item_t *vm, char *buf, size_t size) {
    if (vm->vcpus > 0 && vm->mem_mib > 0) snprintf(buf, size, "%d vCPU / %d MiB", (int)vm->vcpus, (int)vm->mem_mib);
    else if (vm->vcpus > 0) snprintf(buf, size, "%d vCPU", (int)vm->vcpus);
    else if (vm->mem_mib > 0) snprintf(buf, size, "%d MiB", (int)vm->mem_mib);
    else return NULL;
    return buf;
}

// Changed (bug fix): the card shows, and its buttons send, the item copied here from the model, so the name is exactly
// the item's name (never a cut "..." label or a second detail line) and the state is the item's own.
static void open_docker(const hk_docker_item_t *item) {
    if (s_dm.backdrop == NULL || item->name[0] == '\0') return;
    ui_workloads_close_modals();
    s_dm_item = *item;
    const bool ha = ha_mode(ui_model());
    ui_set_text(s_dm.title, ha ? "Apps" : "Docker");
    ui_set_text(s_dm.subtitle, ha ? "Home Assistant add-on control" : "Container control");
    ui_set_text(s_dm.name, s_dm_item.name);
    const bool running = s_dm_item.running;
    ui_set_text(s_dm.pill, running ? "Running" : "Stopped");
    set_pill(s_dm.pill, running ? &PILL_RUNNING : &PILL_STOPPED);
    ui_set_text(s_dm.details, "");   // the Docker card has no detail line
    style_action(&s_dm.start, !running, 0x12352B, 0x34D399, 0xE0F2FE);
    style_action(&s_dm.stop, running, 0x3C1624, 0xF87171, 0xFEE2E2);
    modal_show(&s_dm);
}

static void open_vm(const hk_vm_item_t *item) {
    if (s_vm.backdrop == NULL || item->name[0] == '\0') return;
    ui_workloads_close_modals();
    s_vm_item = *item;
    const bool ha = ha_mode(ui_model());
    ui_set_text(s_vm.title, ha ? "Integrations" : "Virtual Machines");
    ui_set_text(s_vm.subtitle, ha ? "Home Assistant integration control" : "Virtual machine control");
    ui_set_text(s_vm.name, s_vm_item.name);
    ui_set_text(s_vm.pill, s_vm_item.label);
    const bool running = s_vm_item.kind == HK_VM_RUNNING;
    const bool paused = s_vm_item.kind == HK_VM_PAUSED;
    // The card's pill is green, amber, or orange for anything else (scripts.yaml sync_vms_modal).
    set_pill(s_vm.pill, running ? &PILL_RUNNING : paused ? &PILL_PAUSED : &PILL_STOPPED);
    char buf[48];
    const char *res = vm_resources(&s_vm_item, buf, sizeof(buf));
    ui_set_text(s_vm.details, res != NULL ? res : "Details unavailable");
    style_action(&s_vm.start, !running, 0x12352B, 0x34D399, 0xE0F2FE);
    style_action(&s_vm.stop, running || paused, 0x3C1624, 0xF87171, 0xFEE2E2);
    style_action(&s_vm.restart, running || paused, 0x122F3B, 0x67E8F9, 0xECFEFF);
    modal_show(&s_vm);
}

void ui_workloads_close_modals(void) {
    modal_hide(&s_dm);
    modal_hide(&s_vm);
}

bool ui_workloads_open_docker_modal(int index) {
    const ui_model_t *m = ui_model();
    if (m == NULL || index < 0 || index >= m->state.docker_meta.count || index >= SHOWN_MAX) return false;
    if (m->state.docker[index].name[0] == '\0') return false;
    open_docker(&m->state.docker[index]);
    return true;
}

bool ui_workloads_open_vm_modal(int index) {
    const ui_model_t *m = ui_model();
    if (m == NULL || index < 0 || index >= m->state.vm_meta.count || index >= SHOWN_MAX) return false;
    if (m->state.vms[index].name[0] == '\0') return false;
    open_vm(&m->state.vms[index]);
    return true;
}

// ---- List pages --------------------------------------------------------------------------------------------------

// Changed: a tap opens the card (the ESPHome firmware needed a long press, so a swipe paging the list did not open
// one; here a swipe never taps, see ui_internal.h "Touch").
static void row_tapped(void *user) {
    const wl_row_t *row = user;
    if (!row->used) return;
    if (row->kind == WL_DOCKER) open_docker(&row->item.docker);
    else open_vm(&row->item.vm);
}

static void row_create(lv_obj_t *screen, wl_row_t *row, wl_kind_t kind, int i) {
    row->kind = kind;
    row->card = plain_obj(screen);
    lv_obj_add_style(row->card, &ui_style_row_card, 0);
    lv_obj_set_pos(row->card, ROW_X, ROW_Y0 + i * ROW_PITCH);
    lv_obj_set_size(row->card, ROW_W, ROW_H);

    row->icon = ui_label(row->card, kind == WL_DOCKER ? UI_ICON_22 : UI_ICON_24, C_CYAN,
                         kind == WL_DOCKER ? UI_ICON_DOCKER : UI_ICON_VMS);
    lv_obj_align(row->icon, LV_ALIGN_LEFT_MID, 16, 0);

    // Changed: the name and the detail are two one-line labels, each cut with "..." on its own (the ESPHome row was
    // one label holding "name\ndetail", so a long name wrapped and pushed the detail line out of the card).
    const int32_t lh = lv_font_get_line_height(ui_font(UI_FONT_16));
    row->name = ui_label(row->card, UI_FONT_16, C_ROW_TEXT, "--");
    row->detail = ui_label(row->card, UI_FONT_16, C_ROW_TEXT, "");
    lv_obj_t *lines[2] = {row->name, row->detail};
    for (int k = 0; k < 2; k++) {
        lv_obj_set_size(lines[k], 194, lh);
        lv_label_set_long_mode(lines[k], LV_LABEL_LONG_MODE_DOTS);
        lv_obj_align(lines[k], LV_ALIGN_LEFT_MID, 48, k == 0 ? -lh / 2 : lh - lh / 2);
    }

    // The state chip: one line, cut with "..." if the host's label is long.
    row->chip = lv_label_create(row->card);
    lv_obj_add_style(row->chip, &ui_style_state_chip, 0);
    lv_obj_set_size(row->chip, kind == WL_DOCKER ? 90 : 92, lv_font_get_line_height(ui_font(UI_FONT_14)) + 8 + 2);
    lv_label_set_long_mode(row->chip, LV_LABEL_LONG_MODE_DOTS);
    lv_obj_set_style_text_align(row->chip, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_text(row->chip, "--");
    lv_obj_align(row->chip, LV_ALIGN_RIGHT_MID, -16, 0);

    ui_add_press_style(row->card);
    ui_on_tap(row->card, row_tapped, row);
    lv_obj_add_flag(row->card, LV_OBJ_FLAG_HIDDEN);
}

static void page_create(wl_page_t *p, lv_obj_t *screen) {
    const bool docker = p->kind == WL_DOCKER;
    p->header = ui_header_create(screen, p->title != NULL ? p->title : docker ? "Docker" : "Virtual Machines",
                                 p->slot >= 0 ? CUSTOM_DECK_MAX : DECK_MAX);
    ui_hint_create(screen, docker ? "Swipe up to HOME" : "Tap an item for actions", docker ? 68 : 66);

    for (int i = 0; i < ROWS; i++) row_create(screen, &p->rows[i], p->kind, i);

    // The status top-right of the frame (TOP_RIGHT, x -18, y 68 in the 392 px frame).
    p->badge = ui_badge_create(screen);
    lv_obj_align(p->badge, LV_ALIGN_TOP_RIGHT, -(FRAME_X + 18), 68);

    p->empty_icon = ui_label(screen, UI_ICON_60, C_CYAN, docker ? UI_ICON_DOCKER : UI_ICON_VMS);
    lv_obj_align(p->empty_icon, LV_ALIGN_CENTER, 0, -2);
    p->empty_title = ui_label(screen, UI_FONT_20, C_EMPTY_TITLE, "");
    lv_obj_align(p->empty_title, LV_ALIGN_CENTER, 0, 44);
    p->empty_sub = ui_label(screen, UI_FONT_14, UI_C_EMPTY_SUBTITLE, "");
    lv_obj_set_width(p->empty_sub, 300);
    lv_obj_set_style_text_align(p->empty_sub, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_align(p->empty_sub, LV_ALIGN_CENTER, 0, 72);
    ui_set_visible(p->empty_icon, false);
    ui_set_visible(p->empty_title, false);
    ui_set_visible(p->empty_sub, false);

    p->deck_count = 1;
    p->force = true;
}

static void page_set_empty(wl_page_t *p, bool show, const char *title, const char *sub, uint32_t color) {
    ui_set_visible(p->empty_icon, show);
    ui_set_visible(p->empty_title, show);
    ui_set_visible(p->empty_sub, show);
    if (!show) return;
    ui_set_text(p->empty_title, title);
    ui_set_text(p->empty_sub, sub);
    lv_obj_set_style_text_color(p->empty_icon, ui_color(color), 0);
}

static void row_set_docker(wl_row_t *row, const hk_docker_item_t *it) {
    row->used = true;
    row->item.docker = *it;
    const bool running = it->running;
    ui_set_text(row->name, it->name);
    ui_set_text(row->detail, it->status[0] != '\0' ? it->status : running ? "Running" : "Stopped");
    lv_obj_set_style_text_color(row->icon, ui_color(running ? C_CYAN : C_LAVENDER), 0);
    ui_set_text(row->chip, running ? "Running" : "Stopped");
    set_pill(row->chip, running ? &PILL_RUNNING : &PILL_STOPPED);
    ui_set_visible(row->card, true);
}

static void row_set_vm(wl_row_t *row, const hk_vm_item_t *it) {
    row->used = true;
    row->item.vm = *it;
    char buf[48];
    const char *res = vm_resources(it, buf, sizeof(buf));
    ui_set_text(row->name, it->name);
    ui_set_text(row->detail, res != NULL ? res : it->label);
    static const uint32_t icon_color[] = {[HK_VM_RUNNING] = C_GREEN, [HK_VM_PAUSED] = C_AMBER,
                                          [HK_VM_STOPPED] = C_LAVENDER, [HK_VM_OTHER] = C_CYAN};
    static const pill_colors_t *const pill[] = {[HK_VM_RUNNING] = &PILL_RUNNING, [HK_VM_PAUSED] = &PILL_PAUSED,
                                                [HK_VM_STOPPED] = &PILL_STOPPED, [HK_VM_OTHER] = &PILL_OTHER};
    const hk_vm_kind_t kind = it->kind <= HK_VM_OTHER ? it->kind : HK_VM_OTHER;
    lv_obj_set_style_text_color(row->icon, ui_color(icon_color[kind]), 0);
    ui_set_text(row->chip, it->label);
    set_pill(row->chip, pill[kind]);
    ui_set_visible(row->card, true);
}

// The items the page lists, as indexes into the model's sorted list: the first SHOWN_MAX for the built-in pages; for a
// layout's list, those it names, in the host's order. Returns how many.
static int collect(const wl_page_t *p, const ui_model_t *m, int *idx, int max) {
    const bool docker = p->kind == WL_DOCKER;
    const int count = docker ? m->state.docker_meta.count : m->state.vm_meta.count;
    int n = 0;
    if (p->slot < 0) {
        for (int i = 0; i < count && n < max && n < SHOWN_MAX; i++) idx[n++] = i;
        return n;
    }
    const hk_layout_t *l = ui_layout();
    for (int i = 0; i < count && n < max; i++) {
        const char *name = docker ? m->state.docker[i].name : m->state.vms[i].name;
        for (int k = 0; k < HK_LAYOUT_NAMES; k++) {
            const char *want = hk_layout_page_name(l, p->slot, k);
            if (want == NULL) break;
            if (strcmp(want, name) == 0) {
                idx[n++] = i;
                break;
            }
        }
    }
    return n;
}

// Redraws the rows, the empty state and the dots for the current view and deck page.
static void page_redraw(wl_page_t *p, const ui_model_t *m, wl_view_t view) {
    const bool docker = p->kind == WL_DOCKER;
    const bool ha = ha_mode(m);
    for (int i = 0; i < ROWS; i++) {
        p->rows[i].used = false;
        ui_set_visible(p->rows[i].card, false);
    }

    if (view != VIEW_LIST) {
        // Every empty state goes back to one deck page with no dots.
        p->deck = 0;
        p->deck_count = 1;
        if (view == VIEW_DISABLED) {
            page_set_empty(p, true,
                           docker ? (ha ? "Apps disabled" : "Docker disabled")
                                  : (ha ? "Integrations disabled" : "VM polling disabled"),
                           docker ? (ha ? "Enable app polling in host metrics" : "Enable Docker polling in host metrics")
                                  : (ha ? "Enable integration polling in host metrics"
                                        : "Enable VM polling in host metrics"),
                           UI_C_GREY);
        } else if (view == VIEW_OFFLINE) {
            page_set_empty(p, true, "Host offline",
                           docker ? (ha ? "App telemetry is unavailable" : "Container telemetry is unavailable")
                                  : (ha ? "Integration telemetry is unavailable"
                                        : "Virtual machine telemetry is unavailable"),
                           UI_C_OFFLINE);
        } else if (view == VIEW_LOADING) {
            page_set_empty(p, true,
                           docker ? (ha ? "Loading apps" : "Loading containers")
                                  : (ha ? "Loading integrations" : "Loading virtual machines"),
                           "Waiting for host metrics", UI_C_LOADING);
        } else {
            page_set_empty(p, true,
                           docker ? (ha ? "Stale app data" : "Stale container data")
                                  : (ha ? "Stale integration data" : "Stale VM data"),
                           "Last host update is too old", UI_C_STALE);
        }
        ui_dots_set(p->header.dots, 1, 0);
        return;
    }

    int idx[CUSTOM_SHOWN_MAX > SHOWN_MAX ? CUSTOM_SHOWN_MAX : SHOWN_MAX];
    const int shown = collect(p, m, idx, (int)(sizeof(idx) / sizeof(idx[0])));
    p->deck_count = shown > 0 ? (shown + ROWS - 1) / ROWS : 1;
    if (p->deck >= p->deck_count) p->deck = p->deck_count - 1;
    if (p->deck < 0) p->deck = 0;
    for (int i = 0; i < ROWS; i++) {
        const int at = p->deck * ROWS + i;
        if (at >= shown) break;
        if (docker) row_set_docker(&p->rows[i], &m->state.docker[idx[at]]);
        else row_set_vm(&p->rows[i], &m->state.vms[idx[at]]);
    }
    if (shown == 0 && p->slot >= 0) {
        // A layout's list whose chosen items the host does not have (or not now).
        page_set_empty(p, true, docker ? "None of the chosen containers" : "None of the chosen VMs",
                       "Not on this host right now", C_CYAN);
    } else if (shown == 0) {
        page_set_empty(p, true,
                       docker ? (ha ? "No apps found" : "No containers found")
                              : (ha ? "No integrations" : "No virtual machines"),
                       docker ? (ha ? "Host reported zero apps" : "Host reported zero containers")
                              : (ha ? "Home Assistant reported zero integrations"
                                    : m->state.mode == HK_HOST_MACOS ? "VMs are not read on macOS"  // no libvirt
                                                                     : "Libvirt reported zero guests"),
                       C_CYAN);
    } else {
        page_set_empty(p, false, NULL, NULL, 0);
    }
    ui_dots_set(p->header.dots, p->deck_count, p->deck);
}

static void page_update(wl_page_t *p, const ui_model_t *m) {
    const bool docker = p->kind == WL_DOCKER;
    const hk_work_meta_t *meta = docker ? &m->state.docker_meta : &m->state.vm_meta;
    const bool ha = ha_mode(m);
    const bool offline = ui_host_offline(m);
    const bool stale = hk_work_stale(meta, m->now_ms);

    // The status, in the ESPHome order: DISABLED, OFFLINE, LOADING (nothing yet), STALE (30 s), LIVE.
    ui_badge_t badge = UI_BADGE_LIVE;
    if (!meta->enabled) badge = UI_BADGE_DISABLED;
    else if (offline) badge = UI_BADGE_OFFLINE;
    else if (!meta->has) badge = UI_BADGE_LOADING;
    else if (stale) badge = UI_BADGE_STALE;
    if (!p->badge_drawn || badge != p->badge_state) {
        ui_badge_set(p->badge, badge);
        p->badge_state = badge;
        p->badge_drawn = true;
    }

    // What the list shows: with no data or stale data, an empty state (offline first); otherwise the rows, even while
    // the host counts as offline (the ESPHome page kept fresh rows under an OFFLINE status).
    wl_view_t view = VIEW_LIST;
    if (!meta->enabled) view = VIEW_DISABLED;
    else if (!meta->has || stale) view = offline ? VIEW_OFFLINE : !meta->has ? VIEW_LOADING : VIEW_STALE;

    if ((p->mode != m->state.mode || p->force) && p->title == NULL) {
        ui_set_text(p->header.title,
                    docker ? (ha ? "Apps" : "Docker") : (ha ? "Integrations" : "Virtual Machines"));
        if (docker) ui_set_text(p->empty_icon, ha ? UI_ICON_HA_APPS : UI_ICON_DOCKER);
    }

    // Redraw only when the list, the deck page, the mode or the view changed.
    if (!p->force && view == p->view && meta->generation == p->generation && m->state.mode == p->mode &&
        p->deck == p->drawn_deck)
        return;
    page_redraw(p, m, view);
    p->force = false;
    p->view = view;
    p->generation = meta->generation;
    p->mode = m->state.mode;
    p->drawn_deck = p->deck;
}

// Changed: entering a list starts at its first deck page (the ESPHome firmware kept the deck page it was left on).
static void page_show(wl_page_t *p) {
    p->deck = 0;
    p->force = true;
}

// Swipe left: next deck page; swipe right: previous; both wrap. The framework has already dropped swipes while a
// slider holds the gesture capture, and handles swipe up (HOME).
static void page_gesture(wl_page_t *p, lv_dir_t dir) {
    const int count = p->deck_count > 0 ? p->deck_count : 1;
    if (dir == LV_DIR_LEFT) p->deck = (p->deck + 1) % count;
    else if (dir == LV_DIR_RIGHT) p->deck = (p->deck + count - 1) % count;
    else return;
    p->force = true;
    const ui_model_t *m = ui_model();
    if (m != NULL) page_update(p, m);
}

void ui_workloads_set_deck_page(ui_page_id_t page, int deck_page) {
    wl_page_t *p = page == UI_PAGE_DOCKER ? &s_docker : page == UI_PAGE_VMS ? &s_vms : NULL;
    if (p == NULL) return;
    p->deck = deck_page < 0 ? 0 : deck_page;   // clamped to the deck when it is drawn
    p->force = true;
    const ui_model_t *m = ui_model();
    if (m != NULL && ui_current_page() == page) page_update(p, m);
}

// ---- Page entries ------------------------------------------------------------------------------------------------

static void docker_create(lv_obj_t *screen) {
    page_create(&s_docker, screen);
    docker_modal_create();
}
static void docker_show(const ui_model_t *m) {
    (void)m;
    page_show(&s_docker);
}
static void docker_update(const ui_model_t *m) {
    page_update(&s_docker, m);
}
static void docker_gesture(lv_dir_t dir) {
    page_gesture(&s_docker, dir);
}

static void vms_create(lv_obj_t *screen) {
    page_create(&s_vms, screen);
    vm_modal_create();
}
static void vms_show(const ui_model_t *m) {
    (void)m;
    page_show(&s_vms);
}
static void vms_update(const ui_model_t *m) {
    page_update(&s_vms, m);
}
// Changed: the VM page's swipes go through the framework like every other page's, so they too are ignored while a
// slider holds the gesture capture (the ESPHome VM page did not check it).
static void vms_gesture(lv_dir_t dir) {
    page_gesture(&s_vms, dir);
}

const ui_page_t ui_page_docker = {
    .view = "DOCKER",
    .create = docker_create,
    .on_show = docker_show,
    .update = docker_update,
    .on_gesture = docker_gesture,
};

const ui_page_t ui_page_vms = {
    .view = "VMS",
    .create = vms_create,
    .on_show = vms_show,
    .update = vms_update,
    .on_gesture = vms_gesture,
};

// ---- The layout's workload lists ---------------------------------------------------------------------------------

void ui_workloads_custom_build(int slot, lv_obj_t *screen, bool docker, const char *title, const hk_layout_t *layout) {
    (void)layout;   // the names are read from ui_layout() as the list is drawn
    if (slot < 0 || slot >= HK_LAYOUT_PAGES) return;
    wl_page_t *p = &s_custom[slot];
    memset(p, 0, sizeof(*p));
    p->kind = docker ? WL_DOCKER : WL_VMS;
    p->slot = slot;
    p->title = title;
    page_create(p, screen);
    if (docker) ui_set_text(p->empty_icon, UI_ICON_DOCKER);
}

void ui_workloads_custom_show(int slot) {
    if (slot >= 0 && slot < HK_LAYOUT_PAGES) page_show(&s_custom[slot]);
}

void ui_workloads_custom_update(int slot, const ui_model_t *m) {
    if (slot >= 0 && slot < HK_LAYOUT_PAGES && s_custom[slot].header.root != NULL) page_update(&s_custom[slot], m);
}

void ui_workloads_custom_gesture(int slot, lv_dir_t dir) {
    if (slot >= 0 && slot < HK_LAYOUT_PAGES && s_custom[slot].header.root != NULL) page_gesture(&s_custom[slot], dir);
}

bool ui_workloads_modal_open(void) {
    const bool dm = s_dm.backdrop != NULL && !lv_obj_has_flag(s_dm.backdrop, LV_OBJ_FLAG_HIDDEN);
    const bool vm = s_vm.backdrop != NULL && !lv_obj_has_flag(s_vm.backdrop, LV_OBJ_FLAG_HIDDEN);
    return dm || vm;
}
