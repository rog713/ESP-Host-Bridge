// Renders the display's pages on the Mac: the real ui/ and state/ code against LVGL, one image per scene, written as
// binary PPM (tests/render/run_render.py turns them into PNG). The model is built the way the display builds it, by
// feeding HB1 frames to hk_state, so a scene shows what those frames would put on the glass.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hk_cmd.h"
#include "hk_ctl.h"
#include "hk_settings.h"
#include "hk_shot.h"
#include "hk_state.h"
#include "lvgl.h"
#include "ui.h"
#include "ui_internal.h"

#ifdef __APPLE__
#include <malloc/malloc.h>
// Bytes the C library's heap holds (LVGL allocates from it here): for the layout rebuild's leak check.
static size_t heap_used(void) {
    return mstats().bytes_used;
}
#else
static size_t heap_used(void) {
    return 0;   // not measured off the Mac
}
#endif

static uint16_t s_fb[UI_W * UI_H];
static uint16_t s_draw[UI_W * UI_H];   // LVGL's draw buffer: the whole screen
static uint32_t s_flushed_px;          // pixels sent by the direct-mode flush
static uint32_t s_tick_ms;
static ui_model_t s_model;
static const char *s_out_dir = ".";
static const char *s_only;

static uint32_t tick_cb(void) {
    return s_tick_ms;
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

// Direct mode, as the panel behaves: only the areas LVGL redrew are copied, everything else keeps what was there.
static void flush_direct_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px) {
    (void)px;
    const int w = lv_area_get_width(area);
    for (int y = area->y1; y <= area->y2; y++) memcpy(&s_fb[y * UI_W + area->x1], &s_draw[y * UI_W + area->x1], (size_t)w * 2);
    s_flushed_px += (uint32_t)(w * lv_area_get_height(area));
    lv_display_flush_ready(disp);
}

// The display's flush with a screenshot being taken: the strip goes to the "panel" (s_fb) and into the copy.
static uint16_t *s_capture;
static uint32_t s_capture_px;
static void flush_capture_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px) {
    s_capture_px += hk_shot_copy_area(s_capture, UI_W, UI_H, area->x1, area->y1, area->x2, area->y2, (const uint16_t *)px);
    flush_cb(disp, area, px);
}

static void write_ppm(const char *name) {
    char path[512];
    snprintf(path, sizeof(path), "%s/%s.ppm", s_out_dir, name);
    FILE *f = fopen(path, "wb");
    if (f == NULL) {
        perror(path);
        exit(1);
    }
    fprintf(f, "P6\n%d %d\n255\n", UI_W, UI_H);
    for (int i = 0; i < UI_W * UI_H; i++) {
        const uint16_t c = s_fb[i];
        const uint8_t rgb[3] = {(uint8_t)(((c >> 11) & 0x1F) * 255 / 31), (uint8_t)(((c >> 5) & 0x3F) * 255 / 63),
                                (uint8_t)((c & 0x1F) * 255 / 31)};
        fwrite(rgb, 1, 3, f);
    }
    fclose(f);
}

// Runs LVGL's timers for ms of simulated time (animations, then a full redraw).
static void advance(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 10) {
        s_tick_ms += 10;
        lv_timer_handler();
    }
    lv_obj_invalidate(lv_screen_active());
    lv_refr_now(NULL);
}

// ---- Models --------------------------------------------------------------------------------------------------------

static uint64_t s_now;
// "lines" mode: the lines and ticks a scene's model is made of, for the WebAssembly panel's check (firmware/wasm).
static FILE *s_record;

static void feed(const char *line) {
    if (s_record != NULL) fprintf(s_record, "F\t%llu\t%s\n", (unsigned long long)s_now, line);
    hk_ctl_on_line(&s_model.ctl, &s_model.state, hk_state_on_line(&s_model.state, line, s_now), s_now);
}

static void model_fresh(void) {
    memset(&s_model, 0, sizeof(s_model));
    s_now = 100000;
    hk_state_init(&s_model.state);
    hk_settings_defaults(&s_model.settings);
    hk_ctl_init(&s_model.ctl, 0);
    s_model.ctl.disp = HK_DISP_AWAKE;
    s_model.ctl.hints_dismissed = false;
    s_model.ctl.last_touch_ms = s_now;
    s_model.now_ms = s_now;
    s_model.update_percent = -1;
}

// A host that has been talking for a minute: 60 SYS frames a second apart, with gently varying numbers.
static void model_live(const char *mode) {
    model_fresh();
    char line[512];
    snprintf(line, sizeof(line), "HB1|T=HELLO|SEQ=1|SESSION=R1|HOSTNAME=host-a|PWR=RUNNING|HOSTIP=192.168.1.20");
    feed(line);
    for (int i = 0; i < 60; i++) {
        s_now += 1000;
        const int w = (i * 37) % 23;
        snprintf(line, sizeof(line),
                 "HB1|T=SYS|SEQ=%d|MODE=%s|CPU=%d.%d|MEM=%d.0|TEMP=%d.0|TEMPAV=1|UP=%d|RX=%d|TX=%d|IFACE=eth0|"
                 "WOLMAC=02:00:00:00:00:01|DISK=%d.0|DISKTAV=1|DISKPCT=%d.4",
                 i + 2, mode, 8 + w, i % 10, 41 + (w % 7), 47 + (w % 5), 273600 + 4320 + i, 3200 + w * 900 + (i % 9) * 400,
                 900 + (w % 11) * 250, 38 + (w % 3), 63);
        feed(line);
        if (s_record != NULL) fprintf(s_record, "T\t%llu\n", (unsigned long long)s_now);
        hk_state_tick_1s(&s_model.state, s_now);
    }
    feed("HB1|T=WORK|SEQ=70|DOCKEN=1|DOCKTXT=nginx/Up 3 days;postgres/Up 3 days (healthy);redis/Exited (0) 2 hours ago;"
         "grafana/Up 5 hours;prometheus/Up 5 hours;backup-runner/Exited (1) 1 day ago;home-assistant/Up 12 days;"
         "mosquitto/Up 12 days;a-container-with-a-really-long-name-indeed/Up 2 minutes;unifi/Created|VMSEN=1|"
         "VMSTXT=win11/running/4/8192/Running;ubuntu-dev/paused/2/4096/Paused;truenas/shut off/2/16384/Shut off;"
         "pfsense/running/2/2048/Running;old-test-vm/stopped//1024/");
    s_model.now_ms = s_now;
    s_model.ctl.last_touch_ms = s_now;
    s_model.ctl.hints_dismissed = true;
}

// ---- Scenes --------------------------------------------------------------------------------------------------------

typedef struct {
    const char *name;
    void (*model)(void);
    ui_page_id_t page;
    void (*after)(void);   // optional: open an overlay, move the deck, change the display state
    const char *layout;    // optional: the layout drawn from (contracts/hb1/README.md, "Layouts"), applied before page
} scene_t;

static void m_live(void) { model_live("GENERIC"); }
static void m_live_ha(void) { model_live("HOMEASSISTANT"); }
static void m_fresh(void) { model_fresh(); }
static void m_connected_no_data(void) {
    model_fresh();
    feed("HB1|T=HELLO|SEQ=1|SESSION=R1|HOSTNAME=host-a|PWR=RUNNING");
}
static void m_stale(void) {
    model_live("GENERIC");
    s_now += 20000;  // 20 s with no frames: past the 15 s stale mark, under the host offline timeout
    s_model.state.host_line_ms = s_now - 2000;
    s_model.now_ms = s_now;
}
static void set_link(hk_link_t link, uint64_t ago_ms, hk_wake_note_t note) {
    s_model.ctl.link = link;
    s_model.ctl.link_since_ms = s_now - ago_ms;
    s_model.ctl.wake_note = note;
    s_model.ctl.offline_shown = false;
}
static void m_offline(void) {
    model_live("GENERIC");
    s_now += 40000;
    s_model.now_ms = s_now;
    set_link(HK_LINK_OFFLINE, 25000, HK_WAKE_NOTE_NONE);
}
static void m_temps_unavailable(void) {
    model_live("GENERIC");
    feed("HB1|T=SYS|SEQ=99|TEMPAV=0|DISKTAV=0");
}
static void m_work_disabled(void) {
    model_live("GENERIC");
    feed("HB1|T=WORK|SEQ=99|DOCKEN=0|VMSEN=0");
}
static void m_work_empty(void) {
    model_live("GENERIC");
    feed("HB1|T=WORK|SEQ=99|DOCKEN=1|DOCKTXT=|VMSEN=1|VMSTXT=");
}
static void m_work_empty_macos(void) {
    model_live("MACOS");
    feed("HB1|T=WORK|SEQ=99|DOCKEN=1|DOCKTXT=|VMSEN=1|VMSTXT=");
}
static void m_boot(void) {
    model_fresh();
    s_model.ctl.disp = HK_DISP_BOOT;
}
static void m_saver(void) {
    model_live("GENERIC");
    s_model.ctl.disp = HK_DISP_SCREENSAVER;
}
static void m_offline_screen(void) {
    m_offline();
    s_model.ctl.offline_shown = true;
}
static void screen_in(hk_link_t link, uint64_t ago_ms, hk_wake_note_t note) {
    m_offline();
    set_link(link, ago_ms, note);
    s_model.ctl.offline_shown = true;
}
static void m_waking(void) { screen_in(HK_LINK_WAKING, 42000, HK_WAKE_NOTE_NONE); }
static void m_no_answer(void) { screen_in(HK_LINK_OFFLINE, 1000, HK_WAKE_NOTE_NO_ANSWER); }
static void m_no_target(void) {
    screen_in(HK_LINK_OFFLINE, 1000, HK_WAKE_NOTE_NO_TARGET);
    s_model.state.wol_mac[0] = '\0';
}
static void m_no_wifi(void) { screen_in(HK_LINK_OFFLINE, 1000, HK_WAKE_NOTE_NO_WIFI_SETUP); }
static void m_restarting(void) { screen_in(HK_LINK_RESTARTING, 23000, HK_WAKE_NOTE_NONE); }
static void m_shutting_down(void) { screen_in(HK_LINK_SHUTTING_DOWN, 2000, HK_WAKE_NOTE_NONE); }

// The host's answer to a command given on screen, through the real path: a version 2 HELLO, the command (hk_cmd), the
// host's ACK (hk_state), the match (hk_cmd_on_ack); shown a second later.
static void answer_from_host(const char *verb, const char *target, const char *ack_line) {
    feed("HB1|T=HELLO|SEQ=80|SESSION=R1|HOSTNAME=host-a|PWR=RUNNING|PROTO=2|TIME=1796400000|TZ=-360");
    hk_cmd_t cmd;
    hk_cmd_init(&cmd);
    char line[HK_CMD_LINE_MAX];
    for (int i = 0; i < 6; i++) hk_cmd_build(&cmd, s_model.state.host_proto, "display_wake", NULL, false, s_now, line, sizeof(line));
    hk_cmd_build(&cmd, s_model.state.host_proto, verb, target, true, s_now, line, sizeof(line));  // ID 7
    s_now += 1200;
    if (ack_line != NULL) {
        if (hk_state_on_line(&s_model.state, ack_line, s_now) & HK_CH_ACK) hk_cmd_on_ack(&cmd, &s_model.state.ack, s_now);
    } else {
        s_now += HK_CMD_ANSWER_WAIT_MS;
        hk_cmd_tick(&cmd, s_now);
    }
    s_now += 1000;
    s_model.now_ms = s_now;
    s_model.answer = cmd.answer;
}
static void m_answer_ok(void) {
    model_live("GENERIC");
    answer_from_host("docker_stop", "db/primary", "HB1|T=ACK|ID=7|OK=1|MSG=U3RvcHBlZCBkYi9wcmltYXJ5");
}
static void m_answer_failed(void) {
    model_live("GENERIC");
    answer_from_host("shutdown", NULL, "HB1|T=ACK|ID=7|OK=0|MSG=SG9zdCBjb21tYW5kcyBhcmUgdHVybmVkIG9mZg==");
}
static void m_answer_none(void) {
    model_live("GENERIC");
    answer_from_host("vm_start", "win11", NULL);
}
static void m_answer_offline(void) {
    m_answer_failed();
    set_link(HK_LINK_OFFLINE, 1000, HK_WAKE_NOTE_NONE);
    s_model.ctl.offline_shown = true;
}

// A version 2 host that could not read CPU, memory or the CPU temperature: sent empty, shown as "--" at once.
static void m_v2_unreadable(void) {
    model_live("GENERIC");
    feed("HB1|T=HELLO|SEQ=81|SESSION=R1|HOSTNAME=host-a|PWR=RUNNING|PROTO=2|TIME=1796400000|TZ=-360");
    feed("HB1|T=SYS|SEQ=82|CPU=|MEM=|TEMP=|TEMPAV=1");
}

static void m_updating(void) {
    model_live("GENERIC");
    s_model.update_percent = 42;
}

// Layouts (contracts/hb1/README.md, "Layouts"): tiles opening every kind of layout page, and three tiles with an
// empty place.
static const char LAYOUT_PAGES[] =
    "HKL 1\n"
    "HOME 4 TL:play:P2 TR:gauge:P1 BL:info:RING BR:settings:SETTINGS_1\n"
    "RING INFO_1 P1 INFO_2 INFO_3 INFO_5 INFO_8 INFO_7\n"
    "PAGE P1 METRICS T1ZFUlZJRVc= CPU,MEM,TEMP,DISKPCT\n"
    "PAGE P2 DOCKER V2Vi bmdpbng=,cmVkaXM=,dW5pZmk=,cGxleA==\n"
    "PAGE P3 METRICS VFJBRkZJQw== RX,TX\n"
    "PAGE P4 METRICS VVBUSU1F UP\n"
    "PAGE P5 VMS TGFi d2luMTE=,dHJ1ZW5hcw==\n"
    "PAGE P6 DOCKER TWVkaWE= cGxleA==,c29uYXJy\n";
static const char LAYOUT_THREE[] =
    "HKL 1\n"
    "HOME 4 TR:docker:DOCKER BL:info:RING BR:settings:SETTINGS_1\n"
    "RING INFO_1 INFO_2 INFO_3 INFO_4 INFO_5 INFO_8 INFO_7\n";

// Three HOME pages: today's, four tiles opening info and layout pages, and two tiles.
static const char LAYOUT_HOMES[] =
    "HKL 1\n"
    "HOME 4 TL:vms:VMS TR:docker:DOCKER BL:info:RING BR:settings:SETTINGS_1\n"
    "HOME 4 TL:play:P1 TR:network:INFO_1 BL:cpu:INFO_2 BR:gauge:P2\n"
    "HOME 4 TL:clock:INFO_7 BR:server:INFO_8\n"
    "RING INFO_1 INFO_2 INFO_3 INFO_4 INFO_5 INFO_8 INFO_7\n"
    "PAGE P1 DOCKER V2Vi bmdpbng=,cmVkaXM=\n"
    "PAGE P2 METRICS T1ZFUlZJRVc= CPU,MEM,TEMP,DISKPCT\n";

static void use_layout(const char *text) {
    static hk_layout_t l;
    char msg[96];
    if (hk_layout_parse(text, strlen(text), &l, msg, sizeof(msg)) != HK_LAYOUT_OK) {
        fprintf(stderr, "layout refused: %s\n", msg);
        exit(1);
    }
    ui_set_layout(&l);
}

static void a_docker_modal(void) { ui_workloads_open_docker_modal(0); }
static void a_docker_modal_stopped(void) { ui_workloads_open_docker_modal(7); }
static void a_vm_modal(void) { ui_workloads_open_vm_modal(0); }
static void a_vm_modal_paused(void) { ui_workloads_open_vm_modal(2); }
static void a_deck_2(void) { ui_workloads_set_deck_page(ui_current_page(), 1); }
static void a_deck_4(void) { ui_workloads_set_deck_page(ui_current_page(), 3); }
static void a_bezel(void) { ui_bezel_show(); }

static const scene_t SCENES[] = {
    {"boot", m_boot, UI_PAGE_HOME, NULL},
    {"home", m_live, UI_PAGE_HOME, NULL},
    {"home_ha", m_live_ha, UI_PAGE_HOME, NULL},
    {"home_workloads_off", m_work_disabled, UI_PAGE_HOME, NULL},
    {"info_network", m_live, UI_PAGE_INFO_NETWORK, NULL},
    {"info_network_first_boot", m_fresh, UI_PAGE_INFO_NETWORK, NULL},
    {"info_network_stale", m_stale, UI_PAGE_INFO_NETWORK, NULL},
    {"info_system", m_live, UI_PAGE_INFO_SYSTEM, NULL},
    {"info_system_no_data", m_connected_no_data, UI_PAGE_INFO_SYSTEM, NULL},
    {"info_system_offline", m_offline, UI_PAGE_INFO_SYSTEM, NULL},
    {"info_cpu_temp", m_live, UI_PAGE_INFO_CPU_TEMP, NULL},
    {"info_cpu_temp_unavailable", m_temps_unavailable, UI_PAGE_INFO_CPU_TEMP, NULL},
    {"info_disk_temp", m_live, UI_PAGE_INFO_DISK_TEMP, NULL},
    {"info_disk_usage", m_live, UI_PAGE_INFO_DISK_USAGE, NULL},
    {"info_host", m_live, UI_PAGE_INFO_HOST, NULL},
    {"info_host_waiting", m_fresh, UI_PAGE_INFO_HOST, NULL},
    {"info_uptime", m_live, UI_PAGE_INFO_UPTIME, NULL},
    {"docker", m_live, UI_PAGE_DOCKER, NULL},
    {"docker_deck_2", m_live, UI_PAGE_DOCKER, a_deck_2},
    {"docker_deck_4", m_live, UI_PAGE_DOCKER, a_deck_4},
    {"docker_ha", m_live_ha, UI_PAGE_DOCKER, NULL},
    {"docker_disabled", m_work_disabled, UI_PAGE_DOCKER, NULL},
    {"docker_loading", m_connected_no_data, UI_PAGE_DOCKER, NULL},
    {"docker_offline", m_offline, UI_PAGE_DOCKER, NULL},
    {"docker_empty", m_work_empty, UI_PAGE_DOCKER, NULL},
    {"docker_modal_running", m_live, UI_PAGE_DOCKER, a_docker_modal},
    {"docker_modal_stopped", m_live, UI_PAGE_DOCKER, a_docker_modal_stopped},
    {"vms", m_live, UI_PAGE_VMS, NULL},
    {"vms_deck_2", m_live, UI_PAGE_VMS, a_deck_2},
    {"vms_ha", m_live_ha, UI_PAGE_VMS, NULL},
    {"vms_disabled", m_work_disabled, UI_PAGE_VMS, NULL},
    {"vms_empty", m_work_empty, UI_PAGE_VMS, NULL},
    {"vms_empty_macos", m_work_empty_macos, UI_PAGE_VMS, NULL},
    {"vms_modal_running", m_live, UI_PAGE_VMS, a_vm_modal},
    {"vms_modal_paused", m_live, UI_PAGE_VMS, a_vm_modal_paused},
    {"settings_1", m_live, UI_PAGE_SETTINGS_1, NULL},
    {"settings_2", m_live, UI_PAGE_SETTINGS_2, NULL},
    {"bezel_test", m_live, UI_PAGE_SETTINGS_1, a_bezel},
    {"host_offline", m_offline_screen, UI_PAGE_HOME, NULL},
    {"host_waking", m_waking, UI_PAGE_HOME, NULL},
    {"host_no_answer", m_no_answer, UI_PAGE_HOME, NULL},
    {"host_no_wake_address", m_no_target, UI_PAGE_HOME, NULL},
    {"host_no_wifi", m_no_wifi, UI_PAGE_HOME, NULL},
    {"host_restarting", m_restarting, UI_PAGE_HOME, NULL},
    {"host_shutting_down", m_shutting_down, UI_PAGE_HOME, NULL},
    {"screensaver", m_saver, UI_PAGE_HOME, NULL},
    {"updating", m_updating, UI_PAGE_INFO_SYSTEM, NULL},
    {"info_system_v2_unreadable", m_v2_unreadable, UI_PAGE_INFO_SYSTEM, NULL},
    {"info_cpu_temp_v2_unreadable", m_v2_unreadable, UI_PAGE_INFO_CPU_TEMP, NULL},
    {"answer_ok", m_answer_ok, UI_PAGE_DOCKER, NULL},
    {"answer_failed", m_answer_failed, UI_PAGE_SETTINGS_2, NULL},
    {"answer_no_answer", m_answer_none, UI_PAGE_VMS, NULL},
    {"answer_over_modal", m_answer_ok, UI_PAGE_DOCKER, a_docker_modal},
    {"answer_over_offline", m_answer_offline, UI_PAGE_HOME, NULL},
    {"layout_home_pages", m_live, UI_PAGE_HOME, NULL, LAYOUT_PAGES},
    {"layout_home_pages_workloads_off", m_work_disabled, UI_PAGE_HOME, NULL, LAYOUT_PAGES},
    {"layout_homes_1_ha", m_live_ha, UI_PAGE_HOME, NULL, LAYOUT_HOMES},
    {"layout_home_three", m_live, UI_PAGE_HOME, NULL, LAYOUT_THREE},
    {"layout_overview", m_live, UI_PAGE_CUSTOM_0, NULL, LAYOUT_PAGES},
    {"layout_overview_offline", m_offline, UI_PAGE_CUSTOM_0, NULL, LAYOUT_PAGES},
    {"layout_overview_temps_unavailable", m_temps_unavailable, UI_PAGE_CUSTOM_0, NULL, LAYOUT_PAGES},
    {"layout_traffic", m_live, UI_PAGE_CUSTOM_0 + 2, NULL, LAYOUT_PAGES},
    {"layout_uptime", m_live, UI_PAGE_CUSTOM_0 + 3, NULL, LAYOUT_PAGES},
    {"layout_web_list", m_live, UI_PAGE_CUSTOM_0 + 1, NULL, LAYOUT_PAGES},
    {"layout_lab_vms", m_live, UI_PAGE_CUSTOM_0 + 4, NULL, LAYOUT_PAGES},
    {"layout_media_none", m_live, UI_PAGE_CUSTOM_0 + 5, NULL, LAYOUT_PAGES},
    {"layout_network_ring", m_live, UI_PAGE_INFO_NETWORK, NULL, LAYOUT_PAGES},
    {"layout_disk_temp_out_of_ring", m_live, UI_PAGE_INFO_DISK_TEMP, NULL, LAYOUT_PAGES},
    {"layout_homes_1", m_live, UI_PAGE_HOME, NULL, LAYOUT_HOMES},
    {"layout_homes_2", m_live, UI_PAGE_HOME_2, NULL, LAYOUT_HOMES},
    {"layout_homes_3", m_live, UI_PAGE_HOME_3, NULL, LAYOUT_HOMES},
};

// Scenes made only of host lines and once-a-second ticks, with nothing set by hand: the panel can replay them.
static bool replayable(const scene_t *sc) {
    return sc->after == NULL && (sc->model == m_live || sc->model == m_live_ha || sc->model == m_temps_unavailable ||
                                 sc->model == m_work_disabled || sc->model == m_work_empty ||
                                 sc->model == m_work_empty_macos ||
                                 sc->model == m_v2_unreadable);
}

static char s_sent[2048];

// Commands from the UI, recorded as "verb;" or "verb:target;".
static void env_command(const char *verb, const char *target) {
    char entry[256];
    snprintf(entry, sizeof(entry), "%s%s%s;", verb, target != NULL && target[0] != '\0' ? ":" : "",
             target != NULL ? target : "");
    if (strlen(s_sent) + strlen(entry) + 1 < sizeof(s_sent)) strcat(s_sent, entry);
}
static int s_woke, s_dismissed;
static void env_wake(void) {
    s_woke++;
}
static void env_dismiss(void) {
    s_dismissed++;
}
static void env_view(const char *view) {
    (void)view;
}
static void env_noop(void) {}
static void env_bright(uint8_t level) {
    (void)level;
}

static const ui_env_t s_env_for_tests = {
    .command = env_command,
    .set_view = env_view,
    .set_brightness = env_bright,
    .wake_host = env_wake,
    .dismiss_offline = env_dismiss,
    .hide_boot_screen = env_noop,
    .start_screensaver = env_noop,
};

// ---- Touch tests ---------------------------------------------------------------------------------------------------
// A virtual finger with real timing (10 ms steps): checks that swipes never tap, that taps and holds need a finger kept
// in place, and that a swipe can never send Shutdown. Run with "touch" as the only argument.

static bool s_finger_down;
static lv_point_t s_finger;
static int s_touch_failures;

static void finger_read(lv_indev_t *indev, lv_indev_data_t *data) {
    (void)indev;
    data->point = s_finger;
    data->state = s_finger_down ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
}

static void step(uint32_t ms) {
    for (uint32_t t = 0; t < ms; t += 10) {
        s_tick_ms += 10;
        lv_timer_handler();
    }
}

// Down at (x0, y0), move in a straight line to (x1, y1) over ms, then up.
static void drag(int x0, int y0, int x1, int y1, uint32_t ms) {
    s_finger.x = x0;
    s_finger.y = y0;
    s_finger_down = true;
    step(30);
    const uint32_t steps = ms / 10 > 0 ? ms / 10 : 1;
    for (uint32_t i = 1; i <= steps; i++) {
        s_finger.x = x0 + (int)((x1 - x0) * (int)i / (int)steps);
        s_finger.y = y0 + (int)((y1 - y0) * (int)i / (int)steps);
        step(10);
    }
    s_finger_down = false;
    step(60);
}

static void hold(int x, int y, uint32_t ms) {
    drag(x, y, x, y, ms);
}

static void expect(bool ok, const char *what) {
    printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    if (!ok) s_touch_failures++;
}

// The screen area of a visible label with exactly this text under root, searched depth first.
static bool find_label_area(lv_obj_t *root, const char *text, lv_area_t *out) {
    if (lv_obj_has_flag(root, LV_OBJ_FLAG_HIDDEN)) return false;
    if (lv_obj_check_type(root, &lv_label_class) && strcmp(lv_label_get_text(root), text) == 0) {
        lv_obj_get_coords(root, out);
        return true;
    }
    for (uint32_t i = 0; i < lv_obj_get_child_count(root); i++) {
        if (find_label_area(lv_obj_get_child(root, (int32_t)i), text, out)) return true;
    }
    return false;
}

// The page dots in the header (round objects 6 or 8 px across in the top 60 px), visible ones only.
typedef struct {
    int count, lit;
    lv_area_t span;     // from the first dot's left edge to the last one's right edge
    bool inside_parent; // every dot within its row, so nothing is clipped
} dots_seen_t;

static void find_dots(lv_obj_t *obj, dots_seen_t *d) {
    if (lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN)) return;
    lv_area_t a;
    lv_obj_get_coords(obj, &a);
    const int32_t w = lv_area_get_width(&a), h = lv_area_get_height(&a);
    if (a.y2 < UI_HEADER_H && w == h && (w == UI_DOTS_ON || w == UI_DOTS_OFF) && lv_obj_get_child_count(obj) == 0 &&
        lv_obj_get_style_radius(obj, 0) == LV_RADIUS_CIRCLE) {
        lv_area_t parent;
        lv_obj_get_coords(lv_obj_get_parent(obj), &parent);
        if (a.x1 < parent.x1 || a.x2 > parent.x2 || a.y1 < parent.y1 || a.y2 > parent.y2) d->inside_parent = false;
        if (d->count == 0 || a.x1 < d->span.x1) d->span.x1 = a.x1;
        if (d->count == 0 || a.x2 > d->span.x2) d->span.x2 = a.x2;
        d->count++;
        if (w == UI_DOTS_ON) d->lit++;
        return;
    }
    for (uint32_t i = 0; i < lv_obj_get_child_count(obj); i++) find_dots(lv_obj_get_child(obj, (int32_t)i), d);
}

static void expect_dots(const char *page, int count) {
    lv_refr_now(NULL);
    dots_seen_t d = {.inside_parent = true};
    find_dots(lv_screen_active(), &d);
    char what[160];
    snprintf(what, sizeof(what), "%s: %d dots, one lit, inside their row, row ending 16 px from the right edge", page,
             count);
    const bool ok = count <= 1 ? d.count == 0
                               : d.count == count && d.lit == 1 && d.inside_parent && d.span.x2 <= UI_W - 17 &&
                                     d.span.x2 >= UI_W - 18 && d.span.x1 >= UI_W - 16 - UI_DOTS_WIDTH(count);
    expect(ok, what);
}

// The visible dots at the bottom of the screen (HOME's page dots), counted.
static int count_bottom_dots(lv_obj_t *obj) {
    if (lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN)) return 0;
    lv_area_t a;
    lv_obj_get_coords(obj, &a);
    const int32_t w = lv_area_get_width(&a), h = lv_area_get_height(&a);
    if (a.y1 > UI_H - 30 && w == h && (w == UI_DOTS_ON || w == UI_DOTS_OFF) && lv_obj_get_child_count(obj) == 0) return 1;
    int n = 0;
    for (uint32_t i = 0; i < lv_obj_get_child_count(obj); i++) n += count_bottom_dots(lv_obj_get_child(obj, (int32_t)i));
    return n;
}
static int home_dots(void) {
    lv_refr_now(NULL);
    return count_bottom_dots(lv_screen_active());
}

static void touch_case(ui_page_id_t page, void (*model)(void)) {
    model();
    ui_update(&s_model);
    ui_workloads_close_modals();
    ui_show_page(page);
    ui_update(&s_model);
    s_sent[0] = '\0';
    step(100);
}

static int run_touch_tests(void) {
    lv_indev_t *indev = lv_indev_create();
    lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(indev, finger_read);
    // ui_init follows the pointer devices that exist when it runs, so the finger is made first.
    model_fresh();
    ui_init(&s_env_for_tests, &s_model);
    // Hints made by the layout's pages and deleted by the next layout, all before the first touch since boot: hiding
    // the hints at that first touch must reach only live labels (it once reached freed ones and crashed).
    s_model.ctl.hints_dismissed = false;
    ui_update(&s_model);
    {
        const int builtin = ui_theme_hint_count();
        for (int i = 0; i < 3; i++) use_layout(i % 2 ? LAYOUT_THREE : LAYOUT_PAGES);
        ui_set_layout(NULL);
        char what[160];
        snprintf(what, sizeof(what), "Layouts before the first touch: deleted pages' hints leave the list (%d kept, %d built in)",
                 ui_theme_hint_count(), builtin);
        expect(ui_theme_hint_count() == builtin, what);
    }
    s_model.ctl.hints_dismissed = true;
    ui_update(&s_model);
    step(50);

    // HOME: a tap on the Docker tile opens Docker; a swipe up that starts on it does not.
    touch_case(UI_PAGE_HOME, m_live);
    hold(340, 70, 80);
    expect(ui_current_page() == UI_PAGE_DOCKER, "HOME: tap on the Docker tile opens Docker");
    touch_case(UI_PAGE_HOME, m_live);
    drag(340, 120, 340, 20, 150);
    expect(ui_current_page() == UI_PAGE_HOME, "HOME: swipe up starting on the Docker tile opens nothing");
    touch_case(UI_PAGE_HOME, m_live);
    drag(100, 200, 300, 200, 200);
    expect(ui_current_page() == UI_PAGE_HOME, "HOME: swipe right starting on the info tile opens nothing");

    // Docker list: a tap on a row opens its card; a swipe across rows pages the deck and opens nothing, fast or slow.
    touch_case(UI_PAGE_DOCKER, m_live);
    hold(200, 115, 80);
    expect(ui_workloads_modal_open(), "Docker: tap on a row opens its card");
    ui_workloads_close_modals();
    touch_case(UI_PAGE_DOCKER, m_live);
    drag(380, 115, 120, 115, 150);
    expect(!ui_workloads_modal_open() && ui_current_page() == UI_PAGE_DOCKER, "Docker: fast swipe left over a row opens no card");
    touch_case(UI_PAGE_DOCKER, m_live);
    drag(380, 115, 120, 115, 700);
    expect(!ui_workloads_modal_open(), "Docker: slow swipe (0.7 s) over a row opens no card");
    touch_case(UI_PAGE_DOCKER, m_live);
    drag(200, 115, 230, 115, 600);
    expect(!ui_workloads_modal_open(), "Docker: a 30 px wander on a row is neither tap nor hold");

    // Header: a tap goes HOME.
    touch_case(UI_PAGE_INFO_SYSTEM, m_live);
    hold(228, 30, 80);
    expect(ui_current_page() == UI_PAGE_HOME, "Info: tap on the header goes HOME");
    touch_case(UI_PAGE_INFO_SYSTEM, m_live);
    drag(400, 150, 100, 150, 200);
    expect(ui_current_page() == UI_PAGE_INFO_CPU_TEMP, "Info: swipe left goes to the next info page");

    // Settings_2: holding Shutdown in place sends it; a slow swipe that starts on it never does.
    touch_case(UI_PAGE_SETTINGS_2, m_live);
    hold(228, 130, 1100);
    expect(strcmp(s_sent, "shutdown;") == 0, "Settings: Shutdown held 1.1 s in place sends shutdown");
    touch_case(UI_PAGE_SETTINGS_2, m_live);
    hold(228, 130, 500);
    expect(s_sent[0] == '\0', "Settings: Shutdown let go at 0.5 s sends nothing");
    touch_case(UI_PAGE_SETTINGS_2, m_live);
    drag(300, 130, 60, 130, 1300);
    expect(s_sent[0] == '\0', "Settings: slow swipe (1.3 s) starting on Shutdown sends nothing");
    touch_case(UI_PAGE_SETTINGS_2, m_live);
    drag(228, 218, 228, 250, 1200);
    expect(s_sent[0] == '\0', "Settings: Restart held 1.2 s but drifting 32 px sends nothing");

    // Docker card: Stop sends docker_stop with the item's exact name (the card's copy, not a label).
    touch_case(UI_PAGE_DOCKER, m_live);
    ui_workloads_open_docker_modal(0);
    step(100);
    lv_area_t stop;
    expect(find_label_area(lv_layer_top(), "Stop", &stop), "Docker card: has a Stop button");
    hold((stop.x1 + stop.x2) / 2, (stop.y1 + stop.y2) / 2, 80);
    expect(strcmp(s_sent, "docker_stop:nginx;") == 0, "Docker card: tap on Stop sends docker_stop for nginx");
    expect(!ui_workloads_modal_open(), "Docker card: closes after Stop");

    // The answer toast takes no touches: a tap on the row under it still opens that row's card.
    touch_case(UI_PAGE_DOCKER, m_answer_ok);
    step(100);
    lv_area_t toast;
    expect(find_label_area(lv_layer_top(), "Stopped db/primary", &toast), "Answer: the toast shows the host's words");
    hold((toast.x1 + toast.x2) / 2, (toast.y1 + toast.y2) / 2, 80);
    expect(ui_workloads_modal_open(), "Answer: a tap on the toast reaches the row underneath");
    ui_workloads_close_modals();
    s_model.now_ms += 4000;  // about 4 s after it arrived, it goes
    ui_update(&s_model);
    expect(!find_label_area(lv_layer_top(), "Stopped db/primary", &toast), "Answer: the toast is gone after 4 s");

    // Host offline: WAKE and DISMISS act on a tap.
    m_offline_screen();
    ui_update(&s_model);
    s_sent[0] = '\0';
    s_woke = 0;
    s_dismissed = 0;
    step(100);
    hold(228, 154, 80);
    expect(s_woke == 1, "Host offline: tap on WAKE wakes the host");
    hold(228, 246, 80);
    expect(s_dismissed == 1, "Host offline: tap on DISMISS dismisses");


    // Screensaver: the cover takes the touch, so a tap over the Docker tile opens nothing underneath.
    touch_case(UI_PAGE_HOME, m_live);
    m_saver();   // the screensaver comes on over HOME, as on the display: through ui_update alone
    ui_update(&s_model);
    step(200);
    hold(340, 70, 80);
    expect(ui_current_page() == UI_PAGE_HOME, "Screensaver: a tap on it does not reach the page underneath");
    m_live();   // awake again: HOME is back on the glass and takes taps
    ui_update(&s_model);
    step(100);
    hold(340, 70, 80);
    expect(ui_current_page() == UI_PAGE_DOCKER, "Screensaver: after it, HOME is back and a tile opens on a tap");

    // Screensaver: with only the changed areas redrawn (the panel keeps the rest), 10 s of particles leave the glass
    // exactly as a whole-screen redraw draws it (no trails), and each update redraws only part of the screen.
    lv_display_t *disp = lv_display_get_default();
    lv_display_set_buffers(disp, s_draw, NULL, sizeof(s_draw), LV_DISPLAY_RENDER_MODE_DIRECT);
    lv_display_set_flush_cb(disp, flush_direct_cb);
    for (int density = 0; density < 2; density++) {
        m_saver();
        s_model.settings.particles = density == 0 ? 40 : 90;
        ui_update(&s_model);
        lv_obj_invalidate(lv_screen_active());
        step(100);
        s_flushed_px = 0;
        step(10000);
        static uint16_t partial[UI_W * UI_H];
        memcpy(partial, s_fb, sizeof(partial));
        const uint32_t share = (uint32_t)((uint64_t)s_flushed_px * 100 / ((uint64_t)UI_W * UI_H * 200));
        lv_obj_invalidate(lv_layer_top());
        lv_refr_now(disp);
        char what[160];
        snprintf(what, sizeof(what), "Screensaver (%u particles): no trails after 10 s of partial redraws",
                 (unsigned)s_model.settings.particles);
        expect(memcmp(partial, s_fb, sizeof(partial)) == 0, what);
        snprintf(what, sizeof(what), "Screensaver (%u particles): an update redraws %u %% of the screen on average",
                 (unsigned)s_model.settings.particles, (unsigned)share);
        expect(share < 100, what);
    }

    // Screenshots: the display draws in 40-line strips and copies each one on its way to the panel
    // (board_display.c, hk_shot_copy_area). The copy must be exactly the screen, and say what is drawn over the page.
    static uint16_t strips[UI_W * 40];
    static uint16_t shot[UI_W * UI_H];
    static const struct { const char *what; void (*model)(void); ui_page_id_t page; bool card; const char *layers; } SHOTS[] = {
        {"HOME", m_live, UI_PAGE_HOME, false, ""},
        {"a Docker card", m_live, UI_PAGE_DOCKER, true, "CARD"},
        {"the host offline screen", m_offline_screen, UI_PAGE_HOME, false, "OFFLINE"},
        {"an answer over a card", m_answer_ok, UI_PAGE_DOCKER, true, "CARD,TOAST"},
    };
    for (size_t i = 0; i < sizeof(SHOTS) / sizeof(SHOTS[0]); i++) {
        lv_display_set_buffers(disp, s_draw, NULL, sizeof(s_draw), LV_DISPLAY_RENDER_MODE_FULL);
        lv_display_set_flush_cb(disp, flush_cb);
        SHOTS[i].model();
        ui_update(&s_model);
        ui_workloads_close_modals();
        ui_show_page(SHOTS[i].page);
        if (SHOTS[i].card) ui_workloads_open_docker_modal(0);
        ui_update(&s_model);
        step(400);
        lv_obj_invalidate(lv_screen_active());
        lv_refr_now(disp);
        lv_display_set_buffers(disp, strips, NULL, sizeof(strips), LV_DISPLAY_RENDER_MODE_PARTIAL);
        lv_display_set_flush_cb(disp, flush_capture_cb);
        memset(shot, 0x5A, sizeof(shot));
        s_capture = shot;
        s_capture_px = 0;
        lv_obj_invalidate(lv_screen_active());
        lv_refr_now(disp);
        s_capture = NULL;
        char what[160], page[24], layers[64];
        snprintf(what, sizeof(what), "Screenshot of %s: the strips' copy is exactly the screen", SHOTS[i].what);
        expect(s_capture_px >= UI_W * UI_H && memcmp(shot, s_fb, sizeof(shot)) == 0, what);
        ui_describe(page, sizeof(page), layers, sizeof(layers));
        snprintf(what, sizeof(what), "Screenshot of %s: PAGE=%s LAYERS=%s", SHOTS[i].what, page, layers);
        expect(strcmp(page, ui_current_view()) == 0 && strcmp(layers, SHOTS[i].layers) == 0, what);
        ui_workloads_close_modals();
    }

    // Page dots: one placement on every page, the first dot not clipped, and made once (ui_dots).
    touch_case(UI_PAGE_INFO_NETWORK, m_live);
    expect_dots("Info Network (first dot lit)", UI_INFO_COUNT);
    touch_case(UI_PAGE_INFO_UPTIME, m_live);
    expect_dots("Info Uptime (last dot lit)", UI_INFO_COUNT);
    touch_case(UI_PAGE_SETTINGS_1, m_live);
    expect_dots("Settings 1", 2);
    touch_case(UI_PAGE_DOCKER, m_live);
    ui_workloads_set_deck_page(UI_PAGE_DOCKER, 3);
    ui_update(&s_model);
    expect_dots("Docker deck page 4", 4);
    touch_case(UI_PAGE_DOCKER, m_work_empty);
    expect_dots("Docker with no containers", 0);
    {
        lv_obj_t *scr = lv_obj_create(NULL);
        ui_dots_t *d = ui_dots_create(scr, 4);
        lv_obj_t *row = ui_dots_obj(d);
        ui_dots_set(d, 3, 1);
        lv_obj_t *first = lv_obj_get_child(row, 0);
        lv_obj_update_layout(row);
        const int32_t w3 = lv_obj_get_width(row);
        ui_dots_set(d, 4, 3);
        ui_dots_set(d, 9, 0);
        lv_obj_update_layout(row);
        expect(lv_obj_get_child_count(row) == 4 && lv_obj_get_child(row, 0) == first && w3 == UI_DOTS_WIDTH(3) &&
                   lv_obj_get_width(row) == UI_DOTS_WIDTH(4),
               "ui_dots: the dots are made once, the row follows the count and stops at its maximum");
        ui_dots_set(d, 1, 0);
        expect(lv_obj_has_flag(row, LV_OBJ_FLAG_HIDDEN), "ui_dots: one page hides the row");
        lv_obj_delete(scr);
    }

    // Layouts (contracts/hb1/README.md, "Layouts"): tiles open their pages, the ring swipes in the layout's order with
    // its dots, pages out of the ring do not swipe, an empty place does nothing, a page the layout lacks is not shown.
    touch_case(UI_PAGE_HOME, m_live);
    use_layout(LAYOUT_PAGES);
    ui_show_page(UI_PAGE_HOME);
    ui_update(&s_model);
    step(100);
    hold(110, 60, 80);
    expect(ui_current_page() == UI_PAGE_CUSTOM_0 + 1 && strcmp(ui_current_view(), "PAGE_2") == 0,
           "Layout tiles: the top left tile opens its workload list (VIEW PAGE_2)");
    ui_show_page(UI_PAGE_HOME);
    hold(340, 60, 80);
    expect(ui_current_page() == UI_PAGE_CUSTOM_0, "Layout tiles: the top right tile opens its metrics page");
    ui_show_page(UI_PAGE_HOME);
    hold(228, 140, 80);
    expect(ui_current_page() == UI_PAGE_HOME, "Layout tiles: a tap on the hub opens nothing");
    hold(110, 215, 80);
    expect(ui_current_page() == UI_PAGE_INFO_NETWORK, "Layout tiles: the Info tile opens the ring's first page");
    expect_dots("Network in a ring of 7 that holds a layout page", 7);
    drag(380, 170, 120, 170, 200);
    expect(ui_current_page() == UI_PAGE_CUSTOM_0, "Ring: swipe left from Network goes to the layout's second page");
    expect_dots("Overview, second in the ring", 7);
    drag(380, 170, 120, 170, 200);
    expect(ui_current_page() == UI_PAGE_INFO_SYSTEM, "Ring: and on to System");
    drag(120, 170, 380, 170, 200);
    drag(120, 170, 380, 170, 200);
    drag(120, 170, 380, 170, 200);
    expect(ui_current_page() == UI_PAGE_INFO_UPTIME, "Ring: swipe right from Network wraps to the last page (Uptime)");
    ui_show_page(UI_PAGE_INFO_DISK_TEMP);
    expect_dots("Disk temp, out of the ring", 0);
    drag(380, 170, 120, 170, 200);
    expect(ui_current_page() == UI_PAGE_INFO_DISK_TEMP, "Ring: a page out of the ring does not swipe sideways");
    drag(228, 250, 228, 30, 200);
    expect(ui_current_page() == UI_PAGE_HOME, "Ring: swipe up from a page out of the ring still goes HOME");
    ui_show_page(UI_PAGE_CUSTOM_0 + 1);
    ui_update(&s_model);
    {
        lv_area_t a;
        const bool shows = find_label_area(lv_screen_active(), "nginx", &a) && find_label_area(lv_screen_active(), "unifi", &a);
        const bool hides = !find_label_area(lv_screen_active(), "postgres", &a) && !find_label_area(lv_screen_active(), "grafana", &a);
        expect(shows && hides, "Workload list: only the chosen containers, the absent one (plex) left out");
        hold(300, 125, 80);
        expect(ui_workloads_modal_open(), "Workload list: a tap on a row opens its card");
        ui_workloads_close_modals();
    }
    expect(!ui_show_view("PAGE_7"), "A page the layout lacks (PAGE_7) is not shown");
    expect(ui_current_page() == UI_PAGE_CUSTOM_0 + 1, "... and the page on screen stays");
    use_layout(LAYOUT_THREE);
    expect(ui_current_page() == UI_PAGE_HOME, "A new layout without the page on screen goes HOME");
    hold(110, 60, 80);
    expect(ui_current_page() == UI_PAGE_HOME, "Three tiles: the empty place does nothing");
    ui_show_page(UI_PAGE_INFO_SYSTEM);
    use_layout(LAYOUT_PAGES);
    expect(ui_current_page() == UI_PAGE_INFO_SYSTEM, "A new layout that still has the page on screen keeps it");
    expect_dots("System, third in the new ring", 7);
    // Layouts again and again: the rebuilt pages free what they made.
    {
        // LVGL allocates from the C library here, so the Mac's heap statistics count what the pages hold.
        size_t before = 0;
        for (int i = 0; i < 40; i++) {
            use_layout(i % 2 ? LAYOUT_THREE : LAYOUT_PAGES);
            if (i == 9) before = heap_used();
        }
        const size_t after = heap_used();
        char what[128];
        snprintf(what, sizeof(what), "30 more layouts leave the heap as it was (%zu -> %zu bytes in use)", before, after);
        expect(before > 0 && after <= before + 512, what);
    }
    // Several HOME pages: left and right go round them, swipe up and a header tap go back to the one last shown.
    ui_set_layout(NULL);
    touch_case(UI_PAGE_HOME, m_live);
    drag(380, 140, 120, 140, 200);
    expect(ui_current_page() == UI_PAGE_HOME, "One HOME page: a swipe on HOME does nothing, as before");
    use_layout(LAYOUT_HOMES);
    ui_show_page(UI_PAGE_HOME);
    expect(home_dots() == 3, "Three HOME pages: three dots at the bottom of HOME");
    drag(380, 140, 120, 140, 200);
    expect(ui_current_page() == UI_PAGE_HOME_2 && strcmp(ui_current_view(), "HOME_2") == 0,
           "Swipe left on HOME goes to HOME 2 (VIEW HOME_2)");
    drag(120, 140, 380, 140, 200);
    drag(120, 140, 380, 140, 200);
    expect(ui_current_page() == UI_PAGE_HOME_3, "Swipe right from HOME goes round to the last HOME page");
    drag(228, 250, 228, 30, 200);
    expect(ui_current_page() == UI_PAGE_HOME_3, "Swipe up on a HOME page does nothing");
    ui_show_page(UI_PAGE_HOME_2);
    hold(110, 60, 80);
    expect(ui_current_page() == UI_PAGE_CUSTOM_0, "A tile on HOME 2 opens its page");
    drag(228, 250, 228, 30, 200);
    expect(ui_current_page() == UI_PAGE_HOME_2, "Swipe up goes back to the HOME page it came from (HOME 2)");
    hold(340, 215, 80);
    expect(ui_current_page() == UI_PAGE_CUSTOM_0 + 1, "HOME 2's bottom right tile opens its page");
    hold(228, 30, 80);
    expect(ui_current_page() == UI_PAGE_HOME_2, "A header tap goes back to HOME 2 too");
    hold(218, 268, 80);
    expect(ui_current_page() == UI_PAGE_HOME_2, "A tap on the dots opens nothing (not the tile under them)");
    ui_show_page(UI_PAGE_HOME_3);
    use_layout(LAYOUT_PAGES);
    expect(ui_current_page() == UI_PAGE_HOME && !ui_show_view("HOME_2") && home_dots() == 0,
           "A layout with one HOME page: from HOME 3 to HOME, no HOME_2, no dots");
    drag(228, 250, 228, 30, 200);
    ui_show_page(UI_PAGE_SETTINGS_1);
    drag(228, 250, 228, 30, 200);
    expect(ui_current_page() == UI_PAGE_HOME, "... and swipe up goes to HOME");
    ui_set_layout(NULL);
    ui_show_page(UI_PAGE_HOME);

    printf("%s: %d touch checks failed\n", s_touch_failures ? "FAIL" : "ok", s_touch_failures);
    return s_touch_failures ? 1 : 0;
}

int main(int argc, char **argv) {
    if (argc > 1) s_out_dir = argv[1];
    if (argc > 2) s_only = argv[2];
    lv_init();
    lv_tick_set_cb(tick_cb);
    lv_display_t *disp = lv_display_create(UI_W, UI_H);
    lv_display_set_color_format(disp, LV_COLOR_FORMAT_RGB565);
    lv_display_set_buffers(disp, s_draw, NULL, sizeof(s_draw), LV_DISPLAY_RENDER_MODE_FULL);
    lv_display_set_flush_cb(disp, flush_cb);
    if (argc > 1 && strcmp(argv[1], "touch") == 0) return run_touch_tests();

    const ui_env_t env = {
        .command = env_command,
        .set_view = env_view,
        .set_brightness = env_bright,
        .wake_host = env_noop,
        .dismiss_offline = env_noop,
        .hide_boot_screen = env_noop,
        .start_screensaver = env_noop,
    };
    model_fresh();
    ui_init(&env, &s_model);
    advance(100);

    if (strcmp(s_out_dir, "lines") == 0) {
        // S name, then the scene's lines (F time line) and ticks (T time), then V view and E time (the model's now).
        for (size_t i = 0; i < sizeof(SCENES) / sizeof(SCENES[0]); i++) {
            const scene_t *sc = &SCENES[i];
            if (!replayable(sc)) continue;
            printf("S\t%s\n", sc->name);
            s_record = stdout;
            sc->model();
            s_record = NULL;
            // L: the layout, its lines joined by "|" (a layout never holds one).
            if (sc->layout != NULL) {
                printf("L\t");
                for (const char *c = sc->layout; *c != '\0'; c++) putchar(*c == '\n' ? '|' : *c);
                printf("\n");
                use_layout(sc->layout);
            }
            ui_show_page(sc->page);
            printf("V\t%s\nE\t%llu\n", ui_current_view(), (unsigned long long)s_model.now_ms);
            if (sc->layout != NULL) ui_set_layout(NULL);
        }
        return 0;
    }

    int rendered = 0;
    for (size_t i = 0; i < sizeof(SCENES) / sizeof(SCENES[0]); i++) {
        const scene_t *sc = &SCENES[i];
        if (s_only != NULL && strstr(sc->name, s_only) == NULL) continue;
        sc->model();
        ui_update(&s_model);
        if (sc->layout != NULL) use_layout(sc->layout);
        ui_show_page(sc->page);
        ui_update(&s_model);
        if (sc->after != NULL) sc->after();
        ui_update(&s_model);
        advance(400);
        write_ppm(sc->name);
        // Leave the display as the next scene expects it: awake, no overlay, the built-in layout.
        ui_workloads_close_modals();
        ui_bezel_hide();
        if (sc->layout != NULL) ui_set_layout(NULL);
        model_fresh();
        s_model.ctl.hints_dismissed = true;
        ui_update(&s_model);
        rendered++;
    }
    printf("rendered %d scenes\n", rendered);
    return 0;
}
