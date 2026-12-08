#include "link.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_log.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include "dev_info.h"
#include "hb1.h"
#include "core_tx.h"
#include "layout_rx.h"
#include "update_rx.h"

static const char *TAG = "link";

// The driver's receive buffer holds several full lines, so a burst from the host is not lost while a
// flash write is in progress. The transmit buffer must hold at least one full line.
#define USB_RX_BUFFER LINK_RX_BUFFER
#define USB_TX_BUFFER 16384

static SemaphoreHandle_t s_tx_lock;
static SemaphoreHandle_t s_stats_lock;
static link_stats_t s_stats;
static bool s_tx_stalled;

// Writes whole lines under the writer lock. When nothing reads the port the first line waits briefly and
// the following ones are dropped at once, so a closed port never slows the display down.
static bool send_raw(const char *data, size_t len, TickType_t lock_wait) {
    if (s_tx_lock == NULL || xSemaphoreTake(s_tx_lock, lock_wait) != pdTRUE) return false;
    bool ok = false;
    if (usb_serial_jtag_is_connected()) {
        const TickType_t wait = s_tx_stalled ? 0 : pdMS_TO_TICKS(100);
        ok = usb_serial_jtag_write_bytes(data, len, wait) == (int)len;
        s_tx_stalled = !ok;
    }
    if (ok) s_stats.tx_lines++;
    else s_stats.tx_dropped++;
    xSemaphoreGive(s_tx_lock);
    return ok;
}

bool link_send(const char *fmt, ...) {
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf) - 1, fmt, ap);
    va_end(ap);
    if (n < 0) return false;
    if (n > (int)sizeof(buf) - 2) n = (int)sizeof(buf) - 2;
    buf[n++] = '\n';
    return send_raw(buf, (size_t)n, pdMS_TO_TICKS(200));
}

bool link_send_line(const char *line, size_t len) {
    if (line == NULL || len == 0 || line[len - 1] != '\n') return false;
    return send_raw(line, len, pdMS_TO_TICKS(200));
}

// Log lines leave through the same writer as frames. A host tells them apart by their start: a frame begins "HB1|",
// "CMD=" or "ESP="; a log line begins with its level letter and a timestamp. Some callers (the Wi-Fi driver) write
// one line in several pieces, so pieces are collected until the line ends and sent whole.
static SemaphoreHandle_t s_log_lock;
static char s_log_line[256];
static size_t s_log_len;

static int log_vprintf(const char *fmt, va_list ap) {
    char piece[256];
    const int n = vsnprintf(piece, sizeof(piece), fmt, ap);
    if (n <= 0) return n;
    const size_t len = (size_t)n < sizeof(piece) ? (size_t)n : sizeof(piece) - 1;
    if (s_log_lock == NULL || xSemaphoreTake(s_log_lock, pdMS_TO_TICKS(20)) != pdTRUE) return n;
    for (size_t i = 0; i < len; i++) {
        const char c = piece[i];
        if (c == '\r') continue;
        if (c != '\n' && s_log_len < sizeof(s_log_line) - 2) {
            s_log_line[s_log_len++] = c;
            continue;
        }
        if (c == '\n' || s_log_len >= sizeof(s_log_line) - 2) {
            if (s_log_len > 0) {
                s_log_line[s_log_len++] = '\n';
                send_raw(s_log_line, s_log_len, pdMS_TO_TICKS(20));
            }
            s_log_len = 0;
            if (c != '\n') s_log_line[s_log_len++] = c;
        }
    }
    xSemaphoreGive(s_log_lock);
    return n;
}

void link_send_dev(void) {
    const dev_info_t *dev = dev_info_get();
    link_send("HB1|T=DEV|PROTO=2|FW=%s|BUILD=%s|HW=ws-amoled-164|SLOT=%s|IMG=%s|RESET=%s|BOOT=%08lX|RXMAX=%d|"
              "CAPS=update,settings,wifi,screenshot,layout,homes,coredump|LAYOUT=%lu|CORE=%d",
              dev->fw, dev->build, dev->slot, dev_info_image_state(), dev->reset, (unsigned long)dev->boot_id,
              HB1_RX_LINE_MAX, (unsigned long)layout_rx_number(), core_tx_present() ? 1 : 0);
}

static link_line_cb_t s_on_line;

static void rx_task(void *arg) {
    (void)arg;
    static char line[HB1_RX_LINE_MAX + 1];
    static uint8_t chunk[1024];
    size_t len = 0;
    bool oversize = false;

    // Watched by the task watchdog (CONFIG_ESP_TASK_WDT_TIMEOUT_S, 10 s, panics and writes a core dump): fed once per
    // read, at least every 50 ms when idle. The slowest work on this task is an update's END (image check and slot
    // read-back of a 1.2 MB image, expected around a second and logged with its time; update_rx feeds between blocks)
    // and a WIFI frame (driver stop and start and an NVS write, expected under a second): far from the timeout.
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));
    for (;;) {
        esp_task_wdt_reset();
        const int n = usb_serial_jtag_read_bytes(chunk, sizeof(chunk), pdMS_TO_TICKS(50));
        for (int i = 0; i < n; i++) {
            const char c = (char)chunk[i];
            if (c == '\r') continue;
            if (c != '\n') {
                if (len < HB1_RX_LINE_MAX) line[len++] = c;
                else oversize = true;
                continue;
            }
            // A line longer than the limit is dropped whole, up to its newline.
            if (oversize) {
                s_stats.rx_oversize++;
            } else if (len > 0) {
                line[len] = '\0';
                s_stats.rx_lines++;
                if (hb1_is_frame(line)) {
                    s_stats.rx_frames++;
                    s_stats.host_seen = true;
                }
                if (s_on_line != NULL) s_on_line(line);
            }
            len = 0;
            oversize = false;
        }
        update_rx_tick();
    }
}

void link_start(link_line_cb_t on_line) {
    s_on_line = on_line;
    s_tx_lock = xSemaphoreCreateMutex();
    s_stats_lock = xSemaphoreCreateMutex();
    s_log_lock = xSemaphoreCreateMutex();
    usb_serial_jtag_driver_config_t config = {
        .rx_buffer_size = USB_RX_BUFFER,
        .tx_buffer_size = USB_TX_BUFFER,
    };
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&config));
    // Anything still printed through stdio goes through the driver too, not around it.
    usb_serial_jtag_vfs_use_driver();
    esp_log_set_vprintf(log_vprintf);
    xTaskCreate(rx_task, "link_rx", 8192, NULL, 5, NULL);
    ESP_LOGI(TAG, "host link up on USB-Serial-JTAG");
}

void link_get_stats(link_stats_t *out) {
    if (out == NULL) return;
    xSemaphoreTake(s_stats_lock, portMAX_DELAY);
    *out = s_stats;
    xSemaphoreGive(s_stats_lock);
}
