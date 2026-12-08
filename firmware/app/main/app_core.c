#include "app_core.h"

#include <stdio.h>
#include <string.h>
#include <strings.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_lvgl_port.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "board/board.h"
#include "hb1.h"
#include "hk_b64.h"
#include "hk_cmd.h"
#include "link/dev_info.h"
#include "link/core_tx.h"
#include "link/layout_rx.h"
#include "link/link.h"
#include "link/shot_tx.h"
#include "hk_shot.h"
#include "link/update_rx.h"
#include "net/wifi.h"
#include "settings/settings_store.h"
#include "wol_packet.h"

static const char *TAG = "core";

#define TICK_MS 100
// A brightness change made on screen is saved (and reported to the host) once the slider has rested this long.
#define SAVE_DELAY_MS 2000ULL

// Internal action: apply the saved brightness unless the screensaver or sleep owns the panel.
#define ACT_APPLY_BRIGHTNESS (1u << 31)
#define PATTERN_BRIGHT 204

static SemaphoreHandle_t s_lock;
static hk_state_t *s_state;
static hk_ctl_t s_ctl;
static hk_settings_t s_set;
static hk_cmd_t s_cmd;              // command IDs and the answers awaited for commands given on screen
static uint32_t s_pending;          // actions from the touch path, carried out by the control task
// The host has repeated this boot's id back (HELLO DEVBOOT): it hears the display, so both directions work.
static bool s_host_echoed_boot;
static uint64_t s_save_at_ms;       // 0 when nothing waits to be saved
static bool s_save_report;          // the change came from the screen: send CFG once it is saved
static char s_saved_wol_mac[18];
static char s_saved_wol_iface[32];
// The wake target last heard, waiting to be saved once it has held this long.
#define WOL_SAVE_AFTER_MS 60000ULL
static char s_wol_pending_mac[18];
static char s_wol_pending_iface[32];
static uint64_t s_wol_pending_since;
static bool s_wol_pending;

static uint64_t now_ms(void) {
    return (uint64_t)(esp_timer_get_time() / 1000);
}

static void lock(void) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
}

static void unlock(void) {
    xSemaphoreGive(s_lock);
}

static void send_cfg(void) {
    char ssid[SETTINGS_SSID_MAX + 1];
    char pass[SETTINGS_PASS_MAX + 1];
    const bool has_network = settings_store_get_wifi(ssid, pass);
    const bool has_pass = has_network && pass[0] != '\0';
    memset(pass, 0, sizeof(pass));
    lock();
    const hk_settings_t set = s_set;
    unlock();
    char line[192];
    hk_settings_format_cfg(&set, has_network ? ssid : "", has_pass, line, sizeof(line));
    link_send("%s", line);
}

static void send_boot_line(void) {
    const dev_info_t *dev = dev_info_get();
    link_send("ESP=BOOT,ID=%08lX,REASON=%s", (unsigned long)dev->boot_id, dev->reset);
}

// Sends a command in the form the host speaks (hk_cmd.h): a T=CMD frame to a version 2 host, else the CMD= line.
// from_user: given on screen, so its answer is shown. Never called with the core lock held.
static void send_command(const char *verb, const char *target, bool from_user) {
    char line[HK_CMD_LINE_MAX];
    lock();
    const size_t n = hk_cmd_build(&s_cmd, s_state->host_proto, verb, target, from_user, now_ms(), line, sizeof(line));
    unlock();
    if (n > 0) link_send("%s", line);
    else ESP_LOGW(TAG, "command %s not sent (unknown verb, or a name missing or too long)", verb != NULL ? verb : "?");
}

// The panel level wanted and the one last applied. Setting it needs the LVGL lock; when that is busy (a layout being
// rebuilt, a heavy redraw) the control task tries again every tick until it takes, so the display never reads awake
// with its panel dark.
// Lit from dark (a wake from sleep), the level is held until the UI pass has drawn the page (app_core_panel_release):
// the glass keeps what it showed as it went dark, and lighting it at once showed that, then the page in strips.
// Written with the LVGL lock held.
static int s_panel_want = -1;
static int s_panel_applied = -1;
static bool s_panel_held;
static TaskHandle_t s_ui_task;

static void apply_panel(uint32_t wait_ms) {
    if (s_panel_want < 0 || s_panel_want == s_panel_applied || s_panel_held) return;
    if (!lvgl_port_lock(wait_ms)) return;
    const int want = s_panel_want;
    const bool hold = want > 0 && s_panel_applied == 0;
    if (hold) {
        s_panel_held = true;
    } else {
        board_set_brightness((uint8_t)want);
        s_panel_applied = want;
    }
    lvgl_port_unlock();
    if (hold && s_ui_task != NULL) xTaskNotifyGive(s_ui_task);
}

static void set_panel(uint8_t level) {
    if (lvgl_port_lock(500)) {
        s_panel_want = level;
        if (level == 0) s_panel_held = false;
        lvgl_port_unlock();
    } else {
        s_panel_want = level;
    }
    apply_panel(500);
}

void app_core_set_ui_task(TaskHandle_t task) {
    s_ui_task = task;
}

bool app_core_panel_held(void) {
    return s_panel_held;
}

void app_core_panel_release(void) {
    if (!s_panel_held) return;
    s_panel_held = false;
    if (s_panel_want > 0) {
        board_set_brightness((uint8_t)s_panel_want);
        s_panel_applied = s_panel_want;
    }
}

// Carries out actions. Never called with the core lock held.
static void execute(uint32_t acts) {
    if (acts & HK_ACT_SEND_ANNOUNCE) {
        send_boot_line();
        link_send_dev();
        send_command("display_wake", NULL, false);
    }
    if (acts & HK_ACT_SEND_HELLO_BACK) {
        send_boot_line();
        link_send_dev();
        send_cfg();
    }
    if (acts & HK_ACT_SEND_DEV) {
        link_send_dev();
        send_cfg();
    }
    if (acts & HK_ACT_SEND_SLEEP) send_command("display_sleep", NULL, false);
    if (acts & HK_ACT_SEND_WAKE) send_command("display_wake", NULL, false);
    if (acts & HK_ACT_SEND_VIEW) {
        char view[sizeof(s_ctl.view)];
        lock();
        memcpy(view, s_ctl.view, sizeof(view));
        unlock();
        link_send("HB1|T=VIEW|PAGE=%s", view);
    }
    if (acts & HK_ACT_SEND_WOL) {
        char mac[sizeof(s_state->wol_mac)];
        lock();
        memcpy(mac, s_state->wol_mac, sizeof(mac));
        unlock();
        uint8_t packet[HK_WOL_PACKET_LEN];
        const bool sent = hk_wol_build(mac, packet) && wifi_send_wol(packet);
        ESP_LOGI(TAG, "Wake Host: packet %s", sent ? "sent" : "NOT sent (Wi-Fi down?)");
    }
    if (acts & HK_ACT_SEND_WIFI) {
        hk_wifi_status_t w;
        wifi_get_status(&w);
        wifi_read_rssi(&w);
        lock();
        const bool v2 = s_state->host_proto >= 2;
        unlock();
        // T=NET to a version 2 host, the ESP=WIFI line to any other.
        char line[HK_NET_LINE_MAX];
        if (v2) hk_format_net_line(&w, line, sizeof(line));
        else hk_format_wifi_line(&w, line, sizeof(line));
        if (line[0] != '\0') link_send("%s", line);
    }
    if (acts & (HK_ACT_PANEL_ON | HK_ACT_PANEL_OFF | ACT_APPLY_BRIGHTNESS)) {
        lock();
        const uint8_t bright = s_ctl.pattern ? PATTERN_BRIGHT : (uint8_t)s_set.bright;
        const hk_disp_t disp = s_ctl.disp;
        unlock();
        if (acts & HK_ACT_PANEL_OFF) {
            if (disp == HK_DISP_ASLEEP) set_panel(0);
        } else if ((acts & HK_ACT_PANEL_ON) || (disp != HK_DISP_ASLEEP && disp != HK_DISP_SCREENSAVER)) {
            set_panel(bright);
        }
    }
}

// Decodes a base64 field into out, refusing text longer than max bytes (decoding into a roomier buffer first, as
// the decoder would otherwise cut it quietly). A missing field is empty.
static bool get_b64_field(const char *line, const char *key, char *out, size_t max) {
    char wide[SETTINGS_PASS_MAX * 2];
    const char *v = NULL;
    size_t len = 0;
    out[0] = '\0';
    if (!hb1_find(line, key, &v, &len)) return true;
    if (!hk_b64_decode_text(v, len, wide, sizeof(wide)) || strlen(wide) > max) return false;
    memcpy(out, wide, strlen(wide) + 1);
    memset(wide, 0, sizeof(wide));
    return true;
}

static void handle_wifi_frame(const char *line) {
    char ssid[SETTINGS_SSID_MAX + 1] = "";
    char pass[SETTINGS_PASS_MAX + 1] = "";
    // A frame without SSID is not "forget the network": in HB1 a missing field means no news. SSID= (present,
    // empty) forgets it.
    if (!hb1_find(line, "SSID", NULL, NULL)) {
        ESP_LOGW(TAG, "Wi-Fi details refused: no SSID field");
    } else if (!get_b64_field(line, "SSID", ssid, SETTINGS_SSID_MAX) ||
               !get_b64_field(line, "PASS", pass, SETTINGS_PASS_MAX)) {
        ESP_LOGW(TAG, "Wi-Fi details refused: not base64 or too long");
    } else if (ssid[0] != '\0' && !wifi_details_valid(ssid, pass)) {
        ESP_LOGW(TAG, "Wi-Fi details refused: a password must be 8-63 characters or 64 hex digits");
    } else if (wifi_use_network(ssid, pass) == ESP_OK) {
        // Saved only once the driver has taken them, so details it rejects are never tried again at every boot.
        settings_store_set_wifi(ssid, pass);
    } else {
        // The driver refused them: go back to the saved network, if any.
        char saved_ssid[SETTINGS_SSID_MAX + 1];
        char saved_pass[SETTINGS_PASS_MAX + 1];
        if (settings_store_get_wifi(saved_ssid, saved_pass)) wifi_use_network(saved_ssid, saved_pass);
        else wifi_use_network("", "");
        memset(saved_pass, 0, sizeof(saved_pass));
    }
    memset(pass, 0, sizeof(pass));
    send_cfg();
}

void app_core_on_line(const char *line) {
    if (s_lock == NULL) return;  // not started yet
    const uint64_t now = now_ms();
    char type[12] = "";
    if (hb1_is_frame(line)) hb1_get(line, "T", type, sizeof(type));

    lock();
    const uint32_t changes = hk_state_on_line(s_state, line, now);
    uint32_t acts = hk_ctl_on_line(&s_ctl, s_state, changes, now);
    // An answer to a command given on screen is shown (ui_model_t.answer); others are only logged.
    hk_ack_t ack = {0};
    bool answer_shown = false;
    if (changes & HK_CH_ACK) {
        ack = s_state->ack;
        answer_shown = hk_cmd_on_ack(&s_cmd, &ack, now);
    }
    // A new wake target is saved (by the control task, once it has held for WOL_SAVE_AFTER_MS), so Wake Host still
    // works after a restart. Changed: a target that flips between two values (two network cards) no longer writes
    // flash on every SYS frame.
    if ((changes & HK_CH_HOST) && s_state->wol_mac[0] != '\0' &&
        (strcmp(s_state->wol_mac, s_wol_pending_mac) != 0 || strcmp(s_state->iface, s_wol_pending_iface) != 0)) {
        memcpy(s_wol_pending_mac, s_state->wol_mac, sizeof(s_wol_pending_mac));
        memcpy(s_wol_pending_iface, s_state->iface, sizeof(s_wol_pending_iface));
        s_wol_pending_since = now;
        s_wol_pending = true;
    }
    if (!s_host_echoed_boot && strcmp(type, "HELLO") == 0) {
        char echoed[12] = "";
        char mine[12];
        snprintf(mine, sizeof(mine), "%08lX", (unsigned long)dev_info_get()->boot_id);
        if (hb1_get(line, "DEVBOOT", echoed, sizeof(echoed)) && strcasecmp(echoed, mine) == 0) s_host_echoed_boot = true;
    }
    uint32_t set_changed = 0;
    if (strcmp(type, "SET") == 0) {
        set_changed = hk_settings_apply_set(&s_set, line);
        // Saved by the control task, the only task that writes settings, so two saves never race.
        if (set_changed != 0) s_save_at_ms = now;
    } else if (strcmp(type, "WAKE") == 0) {
        acts |= hk_ctl_wake(&s_ctl, now);
    }
    unlock();

    if (changes & HK_CH_ACK) {
        ESP_LOGI(TAG, "host answered command %lu: %s \"%s\"%s", (unsigned long)ack.id, ack.ok ? "done" : "refused or failed",
                 ack.msg, answer_shown ? "" : " (not shown)");
    }
    if (strcmp(type, "SET") == 0) {
        if (set_changed & HK_SET_BRIGHT) acts |= ACT_APPLY_BRIGHTNESS;
        send_cfg();
    } else if (strcmp(type, "WIFI") == 0) {
        handle_wifi_frame(line);
    } else if (strcmp(type, "GET") == 0) {
        char what[8];
        hb1_get(line, "WHAT", what, sizeof(what));
        if (strcmp(what, "DEV") == 0) link_send_dev();
        else if (strcmp(what, "CFG") == 0) send_cfg();
    } else if (strcmp(type, "UPD") == 0) {
        update_rx_handle(line);
    } else if (strcmp(type, "SHOT") == 0) {
        if (hk_shot_is_request(line)) shot_tx_request();
    } else if (strcmp(type, "LAYOUT") == 0) {
        layout_rx_handle(line);
    } else if (strcmp(type, "CORE") == 0) {
        core_tx_handle(line);
    }
    execute(acts);
}

bool app_core_on_touch(bool pressed) {
    bool swallow = false;
    if (s_lock == NULL) return false;
    lock();
    s_pending |= hk_ctl_on_touch(&s_ctl, pressed, now_ms(), &swallow);
    unlock();
    return swallow;
}

static const char *disp_text(hk_disp_t d) {
    return d == HK_DISP_BOOT ? "boot screen" : d == HK_DISP_AWAKE ? "awake" : d == HK_DISP_SCREENSAVER ? "screensaver" : "asleep";
}

static void control_task(void *arg) {
    (void)arg;
    TickType_t last = xTaskGetTickCount();
    hk_disp_t logged_disp = HK_DISP_BOOT;
    bool logged_offline = false;
    // Watched by the task watchdog (10 s), fed every 100 ms tick. Its slowest work is a settings save (NVS) and a few
    // link lines, each of which gives up within 300 ms when the host stops reading (link_usb.c send_raw).
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    for (;;) {
        vTaskDelayUntil(&last, pdMS_TO_TICKS(TICK_MS));
        esp_task_wdt_reset();
        hk_wifi_status_t wifi;
        wifi_get_status(&wifi);
        const uint64_t now = now_ms();
        lock();
        uint32_t acts = hk_ctl_tick(&s_ctl, s_state, &s_set, &wifi, now) | s_pending;
        s_pending = 0;
        const bool no_answer = hk_cmd_tick(&s_cmd, now);
        // State changes go to the log (and so over the link), which is how the bench checks the timings.
        const hk_disp_t disp = s_ctl.disp;
        const bool offline = s_ctl.offline_shown;
        bool save = false;
        hk_settings_t set_copy = s_set;
        char wol_mac[sizeof(s_wol_pending_mac)] = "";
        char wol_iface[sizeof(s_wol_pending_iface)] = "";
        bool save_wake_target = false;
        if (s_wol_pending && now - s_wol_pending_since >= WOL_SAVE_AFTER_MS) {
            s_wol_pending = false;
            if (strcmp(s_wol_pending_mac, s_saved_wol_mac) != 0 || strcmp(s_wol_pending_iface, s_saved_wol_iface) != 0) {
                memcpy(wol_mac, s_wol_pending_mac, sizeof(wol_mac));
                memcpy(wol_iface, s_wol_pending_iface, sizeof(wol_iface));
                memcpy(s_saved_wol_mac, wol_mac, sizeof(wol_mac));
                memcpy(s_saved_wol_iface, wol_iface, sizeof(wol_iface));
                save_wake_target = true;
            }
        }
        bool report = false;
        if (s_save_at_ms != 0 && now >= s_save_at_ms) {
            s_save_at_ms = 0;
            save = true;
            report = s_save_report;
            s_save_report = false;
        }
        unlock();
        if (disp != logged_disp) {
            ESP_LOGI(TAG, "display: %s -> %s", disp_text(logged_disp), disp_text(disp));
            logged_disp = disp;
        }
        if (no_answer) ESP_LOGW(TAG, "no answer from the host to a command within %u s",
                                (unsigned)(HK_CMD_ANSWER_WAIT_MS / 1000));
        if (offline != logged_offline) {
            ESP_LOGI(TAG, "host offline screen: %s", offline ? "shown" : "hidden");
            logged_offline = offline;
        }
        if (save_wake_target) settings_store_set_wake_target(wol_mac, wol_iface);
        apply_panel(50);
        if (save) {
            settings_store_save(&set_copy);
            // A change made on screen is reported to the host here; a SET was already answered with CFG.
            if (report) send_cfg();
        }
        execute(acts);
    }
}

void app_core_init(void) {
    s_lock = xSemaphoreCreateMutex();
    wifi_init();
    s_state = heap_caps_calloc(1, sizeof(hk_state_t), MALLOC_CAP_SPIRAM);
    if (s_state == NULL) s_state = heap_caps_calloc(1, sizeof(hk_state_t), MALLOC_CAP_DEFAULT);
    configASSERT(s_state != NULL);
    hk_state_init(s_state);
    hk_cmd_init(&s_cmd);
    settings_store_init(&s_set);
    settings_store_get_wake_target(s_saved_wol_mac, s_saved_wol_iface);
    memcpy(s_state->wol_mac, s_saved_wol_mac, sizeof(s_state->wol_mac));
    memcpy(s_state->iface, s_saved_wol_iface, sizeof(s_state->iface));
    hk_ctl_init(&s_ctl, now_ms());
}

void app_core_start(void) {
    wifi_start();
    xTaskCreate(control_task, "core", 6144, NULL, 4, NULL);
    ESP_LOGI(TAG, "core running");
}

void app_core_snapshot(ui_model_t *out) {
    const uint64_t now = now_ms();
    wifi_get_status(&out->wifi);
    lock();
    memcpy(&out->state, s_state, sizeof(out->state));
    out->ctl = s_ctl;
    out->settings = s_set;
    out->now_ms = now;
    out->update_percent = update_rx_progress();
    out->answer = s_cmd.answer;
    unlock();
}

bool app_core_link_proven(void) {
    board_display_stats_t display;
    board_display_get_stats(&display);
    lock();
    const bool echoed = s_host_echoed_boot;
    unlock();
    return display.flushes > 0 && echoed;
}

void app_core_command(const char *verb, const char *target) {
    send_command(verb, target, true);
}

void app_core_set_brightness(uint8_t level) {
    lock();
    s_set.bright = level;
    s_save_at_ms = now_ms() + SAVE_DELAY_MS;
    s_save_report = true;
    s_pending |= ACT_APPLY_BRIGHTNESS;
    unlock();
}

void app_core_hide_boot_screen(void) {
    lock();
    hk_ctl_hide_boot_screen(&s_ctl);
    unlock();
}

void app_core_dismiss_offline(void) {
    lock();
    hk_ctl_dismiss_offline(&s_ctl);
    unlock();
}

void app_core_start_screensaver(void) {
    lock();
    s_pending |= hk_ctl_start_screensaver(&s_ctl, now_ms());
    unlock();
}

void app_core_set_pattern(bool on) {
    lock();
    hk_ctl_set_pattern(&s_ctl, on, now_ms());
    s_pending |= ACT_APPLY_BRIGHTNESS;
    unlock();
}

void app_core_set_view(const char *view) {
    lock();
    hk_ctl_set_view(&s_ctl, view);
    unlock();
}

void app_core_wake_host(void) {
    hk_wifi_status_t wifi;
    wifi_get_status(&wifi);
    lock();
    hk_ctl_wake_host(&s_ctl, s_state, &wifi, now_ms());
    const hk_wake_note_t note = s_ctl.wake_note;
    unlock();
    ESP_LOGI(TAG, "Wake Host: %s", note == HK_WAKE_NOTE_NONE ? "waking" : note == HK_WAKE_NOTE_NO_TARGET ? "no wake address"
                                                                 : note == HK_WAKE_NOTE_NO_WIFI_SETUP ? "Wi-Fi not set up"
                                                                                                     : "Wi-Fi not connected");
}
