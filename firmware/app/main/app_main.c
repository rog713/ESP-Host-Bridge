// Start-up: the core and the host link first (so every later message reaches the host), then the panel, touch and
// the UI. After that this task hands the UI a fresh model four times a second and decides whether a new image is good.
#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_lvgl_port.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#include "app_core.h"
#include "board/board.h"
#include "link/dev_info.h"
#include "link/core_tx.h"
#include "link/layout_rx.h"
#include "link/link.h"
#include "link/shot_tx.h"
#include "ui/ui.h"

static const char *TAG = "app";

#define UI_REFRESH_MS 250
// A new image that has not confirmed itself within this time of starting gives the slot back to the old image.
#define CONFIRM_DEADLINE_US (90LL * 1000 * 1000)
// ... and it confirms no sooner than this, so one that crashes in its first half minute still goes back.
#define CONFIRM_AFTER_US (30LL * 1000 * 1000)

// The rollback deadline runs on its own timer from the first lines of app_main, so a new image that hangs while
// starting (the panel, touch, the UI) still goes back. esp_ota_mark_app_invalid_rollback_and_reboot returns without
// restarting when no other entry of otadata is valid (the first update after a serial flash or a recovery), so the
// restart is made here too: the bootloader then marks the pending image aborted and boots the other slot.
static esp_timer_handle_t s_rollback_timer;

static void rollback_now(void *arg) {
    (void)arg;
    ESP_LOGE(TAG, "new image not confirmed in time: rolling back");
    const esp_err_t err = esp_ota_mark_app_invalid_rollback_and_reboot();
    ESP_LOGE(TAG, "rollback call returned (%s); restarting into the other slot", esp_err_to_name(err));
    vTaskDelay(pdMS_TO_TICKS(100));
    esp_restart();
}
// The deliberately bad test image restarts after this long without confirming, which rolls it back.
#define BAD_IMAGE_RESTART_US (20LL * 1000 * 1000)

// The UI's environment: every call arrives from the LVGL task.
// While the screensaver shows, a line every 10 s on how the panel keeps up: renders a second, their average and
// longest time, the longest gap between two, and the share of the screen sent per render. Quiet otherwise.
#define FRAME_SUMMARY_US (10LL * 1000 * 1000)

static void frame_summary(bool saver, int64_t now) {
    static bool counting;
    static int64_t since;
    static board_display_stats_t at;
    board_display_stats_t s;
    if (!saver) {
        counting = false;
        return;
    }
    if (!counting || now - since < FRAME_SUMMARY_US) {
        if (!counting) {
            board_display_take_stats(&at);
            since = now;
            counting = true;
        }
        return;
    }
    board_display_take_stats(&s);
    const uint32_t renders = s.renders - at.renders;
    if (renders > 0) {
        const uint64_t screen = (uint64_t)BOARD_UI_W * BOARD_UI_H;
        ESP_LOGI(TAG,
                 "screensaver frames: %.1f/s, render avg %.1f ms (sending %.1f ms: turn %.1f, call %.1f; %.1f areas; "
                 "strip in %s) max %.1f ms, gap max %.1f ms, %u %% of the screen each",
                 renders * 1e6 / (double)(now - since), (s.render_us - at.render_us) / 1000.0 / renders,
                 (s.flush_us - at.flush_us) / 1000.0 / renders, (s.turn_us - at.turn_us) / 1000.0 / renders,
                 (s.call_us - at.call_us) / 1000.0 / renders, (double)(s.flushes - at.flushes) / renders,
                 s.draw_in_psram ? "PSRAM" : "internal RAM",
                 s.render_max_us / 1000.0, s.gap_max_us / 1000.0,
                 (unsigned)((s.sent_px - at.sent_px) * 100 / (screen * renders)));
    }
    at = s;
    since = now;
}

static const ui_env_t UI_ENV = {
    .command = app_core_command,
    .set_view = app_core_set_view,
    .set_brightness = app_core_set_brightness,
    .wake_host = app_core_wake_host,
    .dismiss_offline = app_core_dismiss_offline,
    .hide_boot_screen = app_core_hide_boot_screen,
    .start_screensaver = app_core_start_screensaver,
    .set_pattern = app_core_set_pattern,
};

void app_main(void) {
    dev_info_init();
#if !CONFIG_HK_BENCH_BAD_IMAGE
    if (dev_info_image_pending()) {
        const esp_timer_create_args_t args = {.callback = rollback_now, .name = "rollback"};
        if (esp_timer_create(&args, &s_rollback_timer) == ESP_OK) esp_timer_start_once(s_rollback_timer, CONFIRM_DEADLINE_US);
    }
#endif
    // The core first: the link hands it lines from the moment it starts, and a host may already be sending.
    app_core_init();
    layout_rx_init();
    core_tx_init();
    link_start(app_core_on_line);
    const dev_info_t *dev = dev_info_get();
    ESP_LOGI(TAG, "Host Key %s build %s, slot %s (%s), reset %s", dev->fw, dev->build, dev->slot,
             dev_info_image_state(), dev->reset);

    // Two models: the core fills the scratch copy without the LVGL lock; the UI's copy only changes under it, so
    // touch callbacks running in the LVGL task never see a half-written model.
    ui_model_t *scratch = heap_caps_calloc(1, sizeof(ui_model_t), MALLOC_CAP_SPIRAM);
    ui_model_t *model = heap_caps_calloc(1, sizeof(ui_model_t), MALLOC_CAP_SPIRAM);
    configASSERT(scratch != NULL && model != NULL);
    app_core_snapshot(model);

    const bool display_ok = board_display_start() == ESP_OK;
    const bool touch_ok = display_ok && board_touch_start() == ESP_OK;
    if (touch_ok) board_touch_set_filter(app_core_on_touch);
    if (display_ok && lvgl_port_lock(2000)) {
        ui_init(&UI_ENV, model);
        lvgl_port_unlock();
        // The panel starts dark; it is lit at the saved brightness once the first frame is on the glass (drawn here,
        // rather than after a fixed wait the first render might outlast).
        // Changed: the ESPHome firmware did not apply the saved brightness until the next wake or slider move.
        if (lvgl_port_lock(1000)) {
            lv_refr_now(NULL);
            board_set_brightness((uint8_t)model->settings.bright);
            lvgl_port_unlock();
        }
    }
    ESP_LOGI(TAG, "display %s, touch %s; free internal %u k, PSRAM %u k", display_ok ? "up" : "FAILED",
             touch_ok ? "up" : "FAILED", (unsigned)(heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024),
             (unsigned)(heap_caps_get_free_size(MALLOC_CAP_SPIRAM) / 1024));
    shot_tx_start(display_ok);
    app_core_start();

    bool pending = dev_info_image_pending();
    // This loop is watched by the task watchdog (10 s) and fed every 250 ms pass; it waits at most 200 ms for the LVGL
    // lock and skips the pass when it cannot get it, so a long render never holds it past the timeout.
    app_core_set_ui_task(xTaskGetCurrentTaskHandle());
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    for (;;) {
        // Woken early when the panel waits for a frame to light (app_core_panel_held).
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(UI_REFRESH_MS));
        esp_task_wdt_reset();
        const int64_t now = esp_timer_get_time();

        // A new image is good once it has drawn to the panel and the host has heard it: the host link is how the next
        // update would arrive, so it must work both ways before the old image is given up.
        if (pending) {
#if CONFIG_HK_BENCH_BAD_IMAGE
            if (now > BAD_IMAGE_RESTART_US) {
#if CONFIG_HK_BENCH_CRASH_IMAGE
                ESP_LOGW(TAG, "bad-image test: crashing without confirming");
                vTaskDelay(pdMS_TO_TICKS(200));
                abort();
#else
                ESP_LOGW(TAG, "bad-image test: restarting without confirming");
                vTaskDelay(pdMS_TO_TICKS(200));
                esp_restart();
#endif
            }
#else
            // Drawn to the panel, the host heard us (it echoed our boot id), and half a minute without a crash.
            if (display_ok && now >= CONFIRM_AFTER_US && app_core_link_proven()) {
                if (s_rollback_timer != NULL) esp_timer_stop(s_rollback_timer);
                if (dev_info_confirm_image()) {
                    pending = false;
                    ESP_LOGI(TAG, "new image confirmed");
                    link_send_dev();
                } else if (s_rollback_timer != NULL) {
                    esp_timer_start_once(s_rollback_timer, 5LL * 1000 * 1000);   // could not mark it: go back
                }
            }
#endif
        }

        if (!display_ok) continue;
        app_core_snapshot(scratch);
        if (!lvgl_port_lock(200)) continue;
        frame_summary(model->ctl.disp == HK_DISP_SCREENSAVER, now);   // the counters change only under the lock
        memcpy(model, scratch, sizeof(*model));
        // A new layout (the saved one on the first pass, then each one the host sends) is drawn before the update.
        hk_layout_t *layout = layout_rx_take();
        if (layout != NULL) {
            ui_set_layout(layout);
            layout_rx_drawn(layout);
        }
        ui_update(model);
        // A wake from sleep: the page goes onto the glass before the panel lights.
        if (model->ctl.disp != HK_DISP_ASLEEP && app_core_panel_held()) {
            lv_refr_now(NULL);
            app_core_panel_release();
        }
        lvgl_port_unlock();
    }
}
