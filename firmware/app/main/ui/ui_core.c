// The page manager: builds every page on its own screen, switches between them, routes swipes, tells the host which
// page is on screen, keeps the overlays in step with the model, and shows the host's answers to commands.
#include <stdio.h>
#include <string.h>

#include "ui_internal.h"

static const ui_page_t *const PAGES[UI_PAGE_COUNT] = {
    [UI_PAGE_HOME] = &ui_page_home,
    [UI_PAGE_INFO_NETWORK] = &ui_page_info_network,
    [UI_PAGE_INFO_SYSTEM] = &ui_page_info_system,
    [UI_PAGE_INFO_CPU_TEMP] = &ui_page_info_cpu_temp,
    [UI_PAGE_INFO_DISK_TEMP] = &ui_page_info_disk_temp,
    [UI_PAGE_INFO_DISK_USAGE] = &ui_page_info_disk_usage,
    [UI_PAGE_INFO_HOST] = &ui_page_info_host,
    [UI_PAGE_INFO_UPTIME] = &ui_page_info_uptime,
    [UI_PAGE_DOCKER] = &ui_page_docker,
    [UI_PAGE_VMS] = &ui_page_vms,
    [UI_PAGE_SETTINGS_1] = &ui_page_settings_1,
    [UI_PAGE_SETTINGS_2] = &ui_page_settings_2,
    [UI_PAGE_HOME_2] = &ui_page_home_2,
    [UI_PAGE_HOME_3] = &ui_page_home_3,
    [UI_PAGE_HOME_4] = &ui_page_home_4,
    [UI_PAGE_CUSTOM_0] = &ui_page_custom[0],
    [UI_PAGE_CUSTOM_0 + 1] = &ui_page_custom[1],
    [UI_PAGE_CUSTOM_0 + 2] = &ui_page_custom[2],
    [UI_PAGE_CUSTOM_0 + 3] = &ui_page_custom[3],
    [UI_PAGE_CUSTOM_0 + 4] = &ui_page_custom[4],
    [UI_PAGE_CUSTOM_0 + 5] = &ui_page_custom[5],
    [UI_PAGE_CUSTOM_0 + 6] = &ui_page_custom[6],
    [UI_PAGE_CUSTOM_0 + 7] = &ui_page_custom[7],
};
_Static_assert(UI_PAGE_COUNT == UI_PAGE_CUSTOM_0 + 8, "one entry per layout page");

static ui_env_t s_env;
static const ui_model_t *s_model;
static lv_obj_t *s_screens[UI_PAGE_COUNT];
// An empty black screen, active while the screensaver shows (ui_update).
static lv_obj_t *s_blank;
static ui_page_id_t s_current = UI_PAGE_HOME;
static ui_page_id_t s_last_home = UI_PAGE_HOME;   // the HOME page last shown
static bool s_gesture_capture;
static hk_disp_t s_last_disp = HK_DISP_BOOT;
// The layout drawn from (a copy; the built-in default until ui_set_layout), and each ring page's header dots.
static hk_layout_t s_layout;
static ui_dots_t *s_ring_dots[UI_PAGE_COUNT];

// The current touch: where it went down, how far it has wandered, and whether a swipe has ended it.
static lv_point_t s_touch_start;
static int32_t s_touch_travel;
static bool s_touch_cancelled;
static lv_obj_t *s_update_notice;   // "Updating 42 %" over everything while an image arrives over USB
static lv_obj_t *s_toast;           // the host's answer to a command, for a few seconds
static int s_toast_ok = -1;         // the look the toast has: 1 done, 0 not, -1 not drawn yet

// How long an answer stays up.
#define TOAST_MS 4000ULL

const ui_env_t *ui_env(void) {
    return &s_env;
}

const ui_model_t *ui_model(void) {
    return s_model;
}

ui_page_id_t ui_current_page(void) {
    return s_current;
}

void ui_set_gesture_capture(bool held) {
    s_gesture_capture = held;
}

void ui_command(const char *verb, const char *target) {
    if (s_env.command != NULL && verb != NULL && verb[0] != '\0') s_env.command(verb, target);
}

const hk_layout_t *ui_layout(void) {
    return &s_layout;
}

ui_page_id_t ui_page_of_ref(int ref) {
    if (HK_REF_IS_INFO(ref)) return (ui_page_id_t)(UI_PAGE_INFO_NETWORK + (ref - HK_REF_INFO_1));
    if (HK_REF_IS_CUSTOM(ref)) return (ui_page_id_t)(UI_PAGE_CUSTOM_0 + (ref - HK_REF_P1));
    switch (ref) {
        case HK_REF_DOCKER: return UI_PAGE_DOCKER;
        case HK_REF_VMS: return UI_PAGE_VMS;
        case HK_REF_SETTINGS: return UI_PAGE_SETTINGS_1;
        case HK_REF_RING: return s_layout.ring_count > 0 ? ui_page_of_ref(s_layout.ring[0]) : UI_PAGE_COUNT;
        default: return UI_PAGE_COUNT;
    }
}

int ui_ring_count(void) {
    return s_layout.ring_count;
}

int ui_ring_index(ui_page_id_t page) {
    for (int i = 0; i < s_layout.ring_count; i++) {
        if (ui_page_of_ref(s_layout.ring[i]) == page) return i;
    }
    return -1;
}

ui_page_id_t ui_ring_neighbour(ui_page_id_t page, int dir) {
    const int index = ui_ring_index(page);
    const int n = s_layout.ring_count;
    if (index < 0 || n == 0) return page;
    return ui_page_of_ref(s_layout.ring[(index + n + (dir > 0 ? 1 : -1)) % n]);
}

void ui_register_ring_dots(ui_page_id_t page, ui_dots_t *dots) {
    if (page < UI_PAGE_COUNT) s_ring_dots[page] = dots;
}

ui_page_id_t ui_home_page(int index) {
    return index <= 0 ? UI_PAGE_HOME : (ui_page_id_t)(UI_PAGE_HOME_2 + (index - 1));
}

int ui_home_index(ui_page_id_t page) {
    if (page == UI_PAGE_HOME) return 0;
    if (page >= UI_PAGE_HOME_2 && page <= UI_PAGE_HOME_4) return 1 + (int)(page - UI_PAGE_HOME_2);
    return -1;
}

void ui_show_home(void) {
    ui_show_page(s_last_home);
}

// A layout page or HOME page the layout does not have has no screen content and cannot be shown.
static bool page_in_layout(ui_page_id_t id) {
    const int home = ui_home_index(id);
    if (home >= 0) return home < s_layout.home_count;
    if (id < UI_PAGE_CUSTOM_0) return true;
    return id < UI_PAGE_COUNT && s_layout.pages[id - UI_PAGE_CUSTOM_0].kind != HK_PAGE_UNUSED;
}

void ui_show_page(ui_page_id_t id) {
    if (id >= UI_PAGE_COUNT || s_screens[id] == NULL || !page_in_layout(id)) return;
    s_current = id;
    if (ui_home_index(id) >= 0) s_last_home = id;
    // A ring page lights its place among the ring's dots; out of the ring it has none.
    if (s_ring_dots[id] != NULL) {
        const int index = ui_ring_index(id);
        ui_dots_set(s_ring_dots[id], index >= 0 ? ui_ring_count() : 0, index >= 0 ? index : 0);
    }
    lv_screen_load(s_screens[id]);
    const ui_page_t *page = PAGES[id];
    if (s_env.set_view != NULL && page->view != NULL) s_env.set_view(page->view);
    if (s_model != NULL) {
        if (page->on_show != NULL) page->on_show(s_model);
        if (page->update != NULL) page->update(s_model);
    }
}

// Where each touch went down (LVGL sends input devices their own PRESSED event). How far it has wandered is sampled
// whenever a tap, a hold or a timed hold asks (LVGL does not pass PRESSING to input-device callbacks).
static lv_indev_t *s_pointer;

static void on_touch_down(lv_event_t *e) {
    lv_indev_t *indev = lv_event_get_target(e);
    s_pointer = indev;
    lv_indev_get_point(indev, &s_touch_start);
    s_touch_travel = 0;
    s_touch_cancelled = false;
}

bool ui_touch_still(void) {
    if (s_pointer != NULL) {
        lv_point_t p;
        lv_indev_get_point(s_pointer, &p);
        const int32_t d = LV_MAX(LV_ABS(p.x - s_touch_start.x), LV_ABS(p.y - s_touch_start.y));
        if (d > s_touch_travel) s_touch_travel = d;
    }
    return !s_touch_cancelled && s_touch_travel <= UI_TOUCH_SLOP;
}

typedef struct {
    ui_action_cb_t cb;
    void *user;
} action_t;

static void action_event(lv_event_t *e) {
    const action_t *a = lv_event_get_user_data(e);
    if (a != NULL && ui_touch_still()) a->cb(a->user);
}

// Pages rebuilt for a new layout delete their widgets; each action goes with its widget.
static void action_free(lv_event_t *e) {
    lv_free(lv_event_get_user_data(e));
}

static void add_action(lv_obj_t *obj, lv_event_code_t code, ui_action_cb_t cb, void *user) {
    action_t *a = lv_malloc(sizeof(*a));
    LV_ASSERT_MALLOC(a);
    if (a == NULL) return;
    a->cb = cb;
    a->user = user;
    lv_obj_add_flag(obj, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(obj, action_event, code, a);
    lv_obj_add_event_cb(obj, action_free, LV_EVENT_DELETE, a);
}

void ui_on_tap(lv_obj_t *obj, ui_action_cb_t cb, void *user) {
    add_action(obj, LV_EVENT_CLICKED, cb, user);
}

void ui_on_short_tap(lv_obj_t *obj, ui_action_cb_t cb, void *user) {
    add_action(obj, LV_EVENT_SHORT_CLICKED, cb, user);
}

void ui_on_hold(lv_obj_t *obj, ui_action_cb_t cb, void *user) {
    add_action(obj, LV_EVENT_LONG_PRESSED, cb, user);
}

static void on_gesture(lv_event_t *e) {
    (void)e;
    if (s_gesture_capture) return;
    lv_indev_t *indev = lv_indev_active();
    if (indev == NULL) return;
    const lv_dir_t dir = lv_indev_get_gesture_dir(indev);
    const ui_page_t *page = PAGES[s_current];
    // A swipe ends the touch: the widget it started on gets PRESS_LOST on release, never a tap or a hold.
    s_touch_cancelled = true;
    lv_indev_wait_release(indev);
    // Every page but HOME: swipe up goes HOME (the HOME page last shown). On HOME only left and right do anything,
    // and only with several HOME pages (ui_home.c).
    if (ui_home_index(s_current) >= 0) {
        if (page->on_gesture != NULL && (dir == LV_DIR_LEFT || dir == LV_DIR_RIGHT)) page->on_gesture(dir);
        return;
    }
    if (dir == LV_DIR_TOP) {
        ui_show_home();
        return;
    }
    if (page->on_gesture != NULL) page->on_gesture(dir);
}

// The page to show after the screensaver or sleep: the same one, unless it is a workload list whose polling the host
// has since turned off; then the other list if that one is on, else HOME (scripts.yaml restore_last_page).
static ui_page_id_t restore_target(const ui_model_t *m) {
    const bool docker = m->state.docker_meta.enabled;
    const bool vms = m->state.vm_meta.enabled;
    if (s_current == UI_PAGE_DOCKER && !docker) return vms ? UI_PAGE_VMS : UI_PAGE_HOME;
    if (s_current == UI_PAGE_VMS && !vms) return docker ? UI_PAGE_DOCKER : UI_PAGE_HOME;
    if (s_current >= UI_PAGE_CUSTOM_0) {
        const uint8_t kind = s_layout.pages[s_current - UI_PAGE_CUSTOM_0].kind;
        if ((kind == HK_PAGE_DOCKER && !docker) || (kind == HK_PAGE_VMS && !vms)) return UI_PAGE_HOME;
    }
    return s_current;
}

// ---- The answer toast -----------------------------------------------------------------------------------------------
// Changed: the ESPHome firmware sent commands and never heard back. A version 2 host answers each one (T=ACK); the
// answer to a command given on screen shows for TOAST_MS at the bottom, green when done, orange when refused or failed,
// and "No answer from the host" when none came in time (hk_cmd). Version 1 hosts never answer, so nothing shows.
// It sits on the top layer above the pages, the workload cards and the overlays, below the boot screen, and takes no
// touches (a tap goes to whatever is underneath).

static void toast_create(void) {
    s_toast = ui_label(lv_layer_top(), UI_FONT_16, UI_C_TEXT, "");
    lv_obj_remove_flag(s_toast, LV_OBJ_FLAG_CLICKABLE);
    // Up to the screen width less a margin; a longer answer wraps (MSG is "a few words", at most 95 bytes).
    lv_obj_set_style_max_width(s_toast, UI_W - 56, 0);
    lv_obj_set_style_text_align(s_toast, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_bg_opa(s_toast, (lv_opa_t)(255 * 94 / 100), 0);
    lv_obj_set_style_border_width(s_toast, 1, 0);
    lv_obj_set_style_radius(s_toast, 16, 0);
    lv_obj_set_style_pad_hor(s_toast, 18, 0);
    lv_obj_set_style_pad_ver(s_toast, 9, 0);
    lv_obj_align(s_toast, LV_ALIGN_BOTTOM_MID, 0, -14);
    lv_obj_add_flag(s_toast, LV_OBJ_FLAG_HIDDEN);
    // Created after the overlays, so above them; the boot screen goes back on top.
    ui_overlays_boot_to_front();
}

static void toast_update(const ui_model_t *m) {
    const hk_answer_t *a = &m->answer;
    const bool show = a->has && m->ctl.disp != HK_DISP_ASLEEP && hk_since(m->now_ms, a->at_ms) < TOAST_MS;
    if (show) {
        const bool ok = a->ok && !a->no_answer;
        ui_set_text(s_toast, a->no_answer ? "No answer from the host" : a->msg[0] != '\0' ? a->msg : ok ? "Done" : "Failed");
    }
    if (show && s_toast_ok != (int)(a->ok && !a->no_answer)) {
        // The same colours as the workload pills: running green for done, stopped orange for anything else.
        const bool ok = a->ok && !a->no_answer;
        s_toast_ok = ok;
        lv_obj_set_style_bg_color(s_toast, ui_color(ok ? 0x0F3A26 : 0x4A2710), 0);
        lv_obj_set_style_border_color(s_toast, ui_color(ok ? 0x86EFAC : 0xFDBA74), 0);
        lv_obj_set_style_text_color(s_toast, ui_color(ok ? 0xDCF7E8 : 0xFFE7D1), 0);
    }
    ui_set_visible(s_toast, show);
}

void ui_init(const ui_env_t *env, const ui_model_t *model) {
    if (env != NULL) s_env = *env;
    s_model = model;
    ui_theme_init();
    // Follow every pointer device (the panel's touch; none in the Mac renders).
    for (lv_indev_t *indev = lv_indev_get_next(NULL); indev != NULL; indev = lv_indev_get_next(indev)) {
        if (lv_indev_get_type(indev) != LV_INDEV_TYPE_POINTER) continue;
        lv_indev_add_event_cb(indev, on_touch_down, LV_EVENT_PRESSED, NULL);
    }
    hk_layout_default(&s_layout);
    for (int i = 0; i < UI_PAGE_COUNT; i++) {
        s_screens[i] = ui_screen_create();
        lv_obj_add_event_cb(s_screens[i], on_gesture, LV_EVENT_GESTURE, NULL);
        if (PAGES[i]->create != NULL) PAGES[i]->create(s_screens[i]);
    }
    // No background of its own: the screensaver's cover paints every pixel, so each area is filled once, not twice.
    s_blank = ui_screen_create();
    lv_obj_set_style_bg_opa(s_blank, LV_OPA_TRANSP, 0);
    ui_overlays_create();
    toast_create();
    s_update_notice = ui_label(lv_layer_top(), UI_FONT_25, UI_C_TEXT, "");
    lv_obj_set_style_bg_color(s_update_notice, ui_color(0x003A8C), 0);
    lv_obj_set_style_bg_opa(s_update_notice, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(s_update_notice, 12, 0);
    lv_obj_set_style_pad_hor(s_update_notice, 18, 0);
    lv_obj_set_style_pad_ver(s_update_notice, 10, 0);
    lv_obj_align(s_update_notice, LV_ALIGN_CENTER, 0, 0);
    lv_obj_add_flag(s_update_notice, LV_OBJ_FLAG_HIDDEN);
    ui_show_page(UI_PAGE_HOME);
    if (model != NULL) ui_update(model);
}

void ui_update(const ui_model_t *m) {
    if (m == NULL) return;
    s_model = m;
    ui_theme_sync_hints(m->ctl.hints_dismissed);

    const hk_disp_t disp = m->ctl.disp;
    if (disp != s_last_disp) {
        if (disp == HK_DISP_SCREENSAVER || disp == HK_DISP_ASLEEP) ui_workloads_close_modals();
        if (disp == HK_DISP_AWAKE && (s_last_disp == HK_DISP_SCREENSAVER || s_last_disp == HK_DISP_ASLEEP)) {
            const ui_page_id_t target = restore_target(m);
            if (target != s_current) ui_show_page(target);
        }
        // LVGL draws the active screen in every area it redraws, under the top layer's overlays, even where an
        // opaque overlay covers it (lv_refr.c, refr_area_part). Under the screensaver that doubled each frame's work
        // (about 88 ms a frame on the bench, so the particles moved 10 times a second instead of 20, jerkily). While
        // it shows, an empty screen is active instead: each frame draws the cover and the discs only, and page
        // updates go to a screen that is not shown, so they redraw nothing.
        if (disp == HK_DISP_SCREENSAVER) lv_screen_load(s_blank);
        s_last_disp = disp;
    }
    // The empty screen has no background while the screensaver's cover paints every pixel. Without the cover (the
    // screensaver ending into sleep) it needs one: this display's format has no alpha, so LVGL does not clear its
    // strip before drawing (lv_refr.c, refr_area_part), and an area nothing paints keeps the last strip's pixels.
    // That garbage stayed on the glass while it was dark and showed as it lit on wake.
    const lv_opa_t blank_opa = disp == HK_DISP_SCREENSAVER ? LV_OPA_TRANSP : LV_OPA_COVER;
    if (lv_obj_get_style_bg_opa(s_blank, LV_PART_MAIN) != blank_opa) lv_obj_set_style_bg_opa(s_blank, blank_opa, 0);
    // Leaving the screensaver (now or after sleep), the page comes back as it was: no VIEW, no on_show.
    if (disp != HK_DISP_SCREENSAVER && disp != HK_DISP_ASLEEP && lv_screen_active() == s_blank) {
        lv_screen_load(s_screens[s_current]);
    }

    ui_overlays_update(m);
    toast_update(m);
    if (m->update_percent >= 0) {
        char text[32];
        lv_snprintf(text, sizeof(text), "Updating  %d %%", m->update_percent);
        ui_set_text(s_update_notice, text);
        ui_set_visible(s_update_notice, true);
        lv_obj_move_foreground(s_update_notice);
    } else {
        ui_set_visible(s_update_notice, false);
    }
    if (disp == HK_DISP_ASLEEP) return;  // the panel is dark: nothing to draw
    const ui_page_t *page = PAGES[s_current];
    if (page->update != NULL) page->update(m);
}

const char *ui_current_view(void) {
    return PAGES[s_current]->view;
}

bool ui_show_view(const char *view) {
    for (int i = 0; view != NULL && i < UI_PAGE_COUNT; i++) {
        if (PAGES[i]->view != NULL && strcmp(PAGES[i]->view, view) == 0) {
            if (!page_in_layout((ui_page_id_t)i)) return false;
            ui_show_page((ui_page_id_t)i);
            return true;
        }
    }
    return false;
}

void ui_set_layout(const hk_layout_t *layout) {
    if (layout != NULL) s_layout = *layout;
    else hk_layout_default(&s_layout);
    // A card over a list that may go away closes; the rebuilt pages start clean.
    ui_workloads_close_modals();
    for (int i = 0; i < HK_LAYOUT_PAGES; i++) {
        lv_obj_t *screen = s_screens[UI_PAGE_CUSTOM_0 + i];
        s_ring_dots[UI_PAGE_CUSTOM_0 + i] = NULL;
        lv_obj_clean(screen);
        ui_custom_build(i, screen, &s_layout);
    }
    ui_home_build(&s_layout);
    // The page on screen stays (redrawn, with its dots for the new ring) while the layout still has it.
    if (!page_in_layout(s_last_home)) s_last_home = UI_PAGE_HOME;
    const ui_page_id_t page = page_in_layout(s_current) ? s_current : UI_PAGE_HOME;
    if (lv_screen_active() == s_blank) {
        s_current = page;   // under the screensaver: shown as it ends, as usual
        if (s_ring_dots[page] != NULL) {
            const int index = ui_ring_index(page);
            ui_dots_set(s_ring_dots[page], index >= 0 ? ui_ring_count() : 0, index >= 0 ? index : 0);
        }
    } else {
        ui_show_page(page);
    }
}

static bool shown(lv_obj_t *obj) {
    return obj != NULL && !lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN);
}

void ui_describe(char *page, size_t page_size, char *layers, size_t layers_size) {
    if (page != NULL && page_size > 0) snprintf(page, page_size, "%s", ui_current_view());
    if (layers == NULL || layers_size == 0) return;
    layers[0] = '\0';
    const ui_model_t *m = s_model;
    const hk_disp_t disp = m != NULL ? m->ctl.disp : HK_DISP_AWAKE;
    const bool flags[] = {
        disp == HK_DISP_BOOT,
        disp == HK_DISP_SCREENSAVER,
        disp == HK_DISP_ASLEEP,
        m != NULL && m->ctl.offline_shown && disp != HK_DISP_BOOT,
        ui_workloads_modal_open(),
        shown(s_toast),
        shown(s_update_notice),
    };
    static const char *const NAMES[] = {"BOOT", "SAVER", "DARK", "OFFLINE", "CARD", "TOAST", "UPDATE"};
    size_t used = 0;
    for (size_t i = 0; i < sizeof(flags) / sizeof(flags[0]); i++) {
        if (!flags[i]) continue;
        const int n = snprintf(layers + used, layers_size - used, "%s%s", used > 0 ? "," : "", NAMES[i]);
        if (n < 0 || (size_t)n >= layers_size - used) break;
        used += (size_t)n;
    }
}
