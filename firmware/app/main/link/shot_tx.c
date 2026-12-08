#include "shot_tx.h"

#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_lvgl_port.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "board/board.h"
#include "hk_shot.h"
#include "link.h"
#include "ui/ui.h"

static const char *TAG = "shot";

#define FRAME_PX (BOARD_UI_W * BOARD_UI_H)
// A pause after each DATA line, so frames from the host and the core go out between them.
#define LINE_GAP_MS 2
// The longest wait for the full redraw (normally one render, tens of milliseconds).
#define DRAW_WAIT_US (2LL * 1000 * 1000)

static TaskHandle_t s_task;
static bool s_display_ok;
static volatile bool s_busy;
static volatile uint32_t s_id;   // the picture being taken or sent

static void send_text(char *line, size_t len) {
    line[len] = '\n';
    link_send_line(line, len + 1);
}

static void send_error(uint32_t id, const char *code) {
    char line[64];
    const size_t n = hk_shot_err_line(id, code, line, sizeof(line) - 1);
    if (n > 0) send_text(line, n);
    ESP_LOGW(TAG, "screenshot %lu not sent: %s", (unsigned long)id, code);
}

static void take_and_send(uint32_t id) {
    if (!s_display_ok) {
        send_error(id, "DISPLAY");
        return;
    }
    // One PSRAM block: the copy, the line being built and the coder's scratch. Freed after, so nothing stays taken.
    uint8_t *block = heap_caps_malloc(FRAME_PX * 2 + HK_SHOT_LINE_MAX + HK_SHOT_CHUNK_MAX, MALLOC_CAP_SPIRAM);
    if (block == NULL) {
        send_error(id, "MEM");
        return;
    }
    uint16_t *frame = (uint16_t *)block;
    char *line = (char *)block + FRAME_PX * 2;
    uint8_t *scratch = block + FRAME_PX * 2 + HK_SHOT_LINE_MAX;
    char page[24] = "";
    char layers[64] = "";
    if (!lvgl_port_lock(1000)) {
        heap_caps_free(block);
        send_error(id, "DISPLAY");
        return;
    }
    // The whole screen is redrawn once, as on a page change, by the LVGL task as usual (drawing needs its larger
    // stack); each strip is copied on its way to the panel. With the whole screen invalid, LVGL's next render is
    // that full redraw, so the copy is complete once a whole screen of pixels has passed. The render holds the LVGL
    // lock throughout, so a count read under the lock is never of a render half done.
    const int64_t start = esp_timer_get_time();
    board_display_set_capture(frame);
    lv_obj_invalidate(lv_screen_active());
    lvgl_port_unlock();
    uint32_t copied = 0;
    bool locked = false;
    while (esp_timer_get_time() - start < DRAW_WAIT_US) {
        vTaskDelay(pdMS_TO_TICKS(5));
        if (!lvgl_port_lock(100)) continue;
        locked = true;
        if (board_display_capture_count() >= FRAME_PX) break;
        lvgl_port_unlock();
        locked = false;
    }
    if (!locked && !lvgl_port_lock(1000)) {
        // The copy is still armed and the frame must not be freed under LVGL: keep it (a leak of one frame, after a
        // display that stopped drawing for seconds, which the watchdog deals with anyway).
        send_error(id, "DISPLAY");
        return;
    }
    copied = board_display_set_capture(NULL);
    ui_describe(page, sizeof(page), layers, sizeof(layers));
    lvgl_port_unlock();
    const uint32_t draw_ms = (uint32_t)((esp_timer_get_time() - start) / 1000);
    if (copied < FRAME_PX) {
        heap_caps_free(block);
        ESP_LOGW(TAG, "only %lu of %d pixels drawn", (unsigned long)copied, FRAME_PX);
        send_error(id, "DISPLAY");
        return;
    }

    const uint32_t crc = hk_shot_crc(0, frame, FRAME_PX);
    size_t n = hk_shot_begin_line(id, BOARD_UI_W, BOARD_UI_H, page, layers, line, HK_SHOT_LINE_MAX - 1);
    send_text(line, n);
    int y = 0, lines = 0;
    size_t bytes = 0;
    bool ok = true;
    while (y < BOARD_UI_H) {
        n = hk_shot_data_line(frame, BOARD_UI_W, BOARD_UI_H, &y, id, HK_SHOT_CHUNK_MAX, scratch, HK_SHOT_CHUNK_MAX, line,
                              HK_SHOT_LINE_MAX - 1);
        if (n == 0) {
            ok = false;
            break;
        }
        line[n] = '\n';
        if (!link_send_line(line, n + 1)) {
            ok = false;   // nothing reads the port: the host drops the picture after 5 s
            break;
        }
        lines++;
        bytes += n + 1;
        vTaskDelay(pdMS_TO_TICKS(LINE_GAP_MS));
    }
    if (ok) {
        n = hk_shot_end_line(id, crc, draw_ms, line, HK_SHOT_LINE_MAX - 1);
        send_text(line, n);
        ESP_LOGI(TAG, "screenshot %lu: %s [%s], drawn in %lu ms, %d lines, %u bytes", (unsigned long)id, page, layers,
                 (unsigned long)draw_ms, lines, (unsigned)bytes);
    } else {
        ESP_LOGW(TAG, "screenshot %lu stopped at row %d", (unsigned long)id, y);
    }
    heap_caps_free(block);
}

static void shot_task(void *arg) {
    (void)arg;
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        take_and_send(s_id);
        s_busy = false;
    }
}

void shot_tx_start(bool display_ok) {
    s_display_ok = display_ok;
    // Below the link (5) and the core (4): sending a picture never holds up either.
    xTaskCreate(shot_task, "shot", 4096, NULL, 2, &s_task);
}

void shot_tx_request(void) {
    static uint32_t next_id = 1;
    if (s_task == NULL) return;
    if (s_busy) {
        send_error(s_id, "BUSY");
        return;
    }
    s_busy = true;
    s_id = next_id++;
    xTaskNotifyGive(s_task);
}
