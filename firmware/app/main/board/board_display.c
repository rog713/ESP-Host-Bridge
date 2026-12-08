#include "board.h"

#include <string.h>

#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_lcd_co5300.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_panel_ops.h"
#include "esp_log.h"
#include "esp_memory_utils.h"
#include "esp_lvgl_port.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "hk_shot.h"
#include "lvgl.h"

static const char *TAG = "board_display";

#define LCD_SPI_HOST SPI2_HOST
// LVGL renders the UI in strips of this many lines; each strip is turned and sent before the next.
// 40 lines: two 36 KB buffers. Each must be one contiguous internal block, and internal RAM is shared with Wi-Fi and
// the USB driver, so the strips are kept well under the largest free block (70 lines failed to allocate in 0.4.0).
#define DRAW_LINES 40
#define DRAW_BUF_PIXELS (BOARD_UI_W * DRAW_LINES)
// The most one SPI transaction carries; the panel IO layer splits a strip into transactions of this size.
#define SPI_MAX_TRANSFER_BYTES 32768
// CO5300 "write display brightness", sent as a QSPI command write (opcode 0x02, then a 24-bit address).
#define CO5300_CMD_BRIGHTNESS 0x51
#define QSPI_WRITE_CMD(cmd) ((0x02 << 24) | ((cmd) << 8))

// The init sequence ESPHome's board model sends, in the form the CO5300 component takes. The component
// itself sends the pixel format (16-bit) and the scan direction first.
static const co5300_lcd_init_cmd_t s_init_cmds[] = {
    {0xFE, (uint8_t[]){0x00}, 1, 0},    // command page 0
    {0xC4, (uint8_t[]){0x80}, 1, 0},    // QSPI pixel writes
    {0x53, (uint8_t[]){0x20}, 1, 0},    // brightness control on
    {0x58, (uint8_t[]){0x00}, 1, 0},    // contrast enhancement off
    {0x20, NULL, 0, 0},                 // colours not inverted
    {0x51, (uint8_t[]){0x00}, 1, 0},    // dark until the first frame has been drawn
    {0x11, NULL, 0, 120},               // sleep out
    // Display on is sent after the panel memory has been cleared (clear_glass): at power-up it holds noise.
};

static esp_lcd_panel_io_handle_t s_io;
static esp_lcd_panel_handle_t s_panel;
static lv_display_t *s_display;
static uint16_t *s_turned;              // one strip, turned for the glass, in DMA-capable memory
static SemaphoreHandle_t s_sent;        // given by the SPI interrupt when a strip has gone out
static board_display_stats_t s_stats;
static int64_t s_flush_start_us;
static int64_t s_render_start_us;
static uint16_t *s_capture;             // a screenshot's copy, while one is being taken (board_display_set_capture)
static uint32_t s_capture_px;

// Times each render (LVGL's RENDER_START to RENDER_READY) and the gap between render starts.
static void render_event_cb(lv_event_t *event) {
    const int64_t now = esp_timer_get_time();
    if (lv_event_get_code(event) == LV_EVENT_RENDER_START) {
        if (s_render_start_us != 0) {
            const uint32_t gap = (uint32_t)(now - s_render_start_us);
            if (gap > s_stats.gap_max_us) s_stats.gap_max_us = gap;
        }
        s_render_start_us = now;
        return;
    }
    const uint32_t took = (uint32_t)(now - s_render_start_us);
    s_stats.renders++;
    s_stats.render_us += took;
    if (took > s_stats.render_max_us) s_stats.render_max_us = took;
}

static bool on_strip_sent(esp_lcd_panel_io_handle_t io, esp_lcd_panel_io_event_data_t *event, void *ctx) {
    (void)io;
    (void)event;
    (void)ctx;
    BaseType_t woken = pdFALSE;
    xSemaphoreGiveFromISR(s_sent, &woken);
    return woken == pdTRUE;
}

// LVGL waits here, asleep, until the strip handed over by flush_cb has been sent.
static void flush_wait_cb(lv_display_t *display) {
    (void)display;
    if (xSemaphoreTake(s_sent, pdMS_TO_TICKS(500)) != pdTRUE) {
        ESP_LOGW(TAG, "panel did not finish a strip within 500 ms");
    }
    const uint32_t took = (uint32_t)(esp_timer_get_time() - s_flush_start_us);
    s_stats.last_flush_us = took;
    s_stats.flush_us += took;
    if (took > s_stats.max_flush_us) s_stats.max_flush_us = took;
}

// Turns one UI strip a quarter turn clockwise and sends it. UI pixel (x, y) lands on glass pixel
// (PANEL_W - 1 - y, x); the bytes of each pixel are swapped because the panel wants the high byte first.
static void flush_cb(lv_display_t *display, const lv_area_t *area, uint8_t *px_map) {
    (void)display;
    const int w = lv_area_get_width(area);
    const int h = lv_area_get_height(area);
    const uint16_t *src = (const uint16_t *)px_map;
    s_flush_start_us = esp_timer_get_time();
    if (s_capture != NULL) {
        s_capture_px += hk_shot_copy_area(s_capture, BOARD_UI_W, BOARD_UI_H, area->x1, area->y1, area->x2, area->y2, src);
    }
    for (int row = 0; row < h; row++) {
        const uint16_t *in = src + row * w;
        uint16_t *out = s_turned + (h - 1 - row);
        for (int col = 0; col < w; col++) {
            out[col * h] = __builtin_bswap16(in[col]);
        }
    }
    const int glass_x = BOARD_PANEL_W - 1 - area->y2;
    const int glass_y = area->x1;
    xSemaphoreTake(s_sent, 0);
    s_stats.flushes++;
    s_stats.sent_px += (uint64_t)(w * h);
    const int64_t turned = esp_timer_get_time();
    s_stats.turn_us += (uint64_t)(turned - s_flush_start_us);
    esp_lcd_panel_draw_bitmap(s_panel, glass_x, glass_y, glass_x + h, glass_y + w, s_turned);
    s_stats.call_us += (uint64_t)(esp_timer_get_time() - turned);
}

// Grows every redrawn area to even edges, as the controller requires.
static void round_area_cb(lv_event_t *event) {
    lv_area_t *area = lv_event_get_param(event);
    area->x1 &= ~(BOARD_PANEL_ROUND - 1);
    area->y1 &= ~(BOARD_PANEL_ROUND - 1);
    area->x2 |= BOARD_PANEL_ROUND - 1;
    area->y2 |= BOARD_PANEL_ROUND - 1;
}

static esp_err_t panel_start(void) {
    // The enable pin powers the AMOLED; it must be high before the panel is reset.
    const gpio_config_t enable = {
        .pin_bit_mask = 1ULL << BOARD_LCD_PIN_ENABLE,
        .mode = GPIO_MODE_OUTPUT,
    };
    ESP_RETURN_ON_ERROR(gpio_config(&enable), TAG, "enable pin");
    gpio_set_level(BOARD_LCD_PIN_ENABLE, 1);

    const spi_bus_config_t bus = CO5300_PANEL_BUS_QSPI_CONFIG(BOARD_LCD_PIN_CLK, BOARD_LCD_PIN_D0, BOARD_LCD_PIN_D1,
                                                              BOARD_LCD_PIN_D2, BOARD_LCD_PIN_D3,
                                                              SPI_MAX_TRANSFER_BYTES);
    ESP_RETURN_ON_ERROR(spi_bus_initialize(LCD_SPI_HOST, &bus, SPI_DMA_CH_AUTO), TAG, "spi bus");

    esp_lcd_panel_io_spi_config_t io_config = CO5300_PANEL_IO_QSPI_CONFIG(BOARD_LCD_PIN_CS, on_strip_sent, NULL);
    io_config.pclk_hz = BOARD_LCD_CLOCK_HZ;
    ESP_RETURN_ON_ERROR(esp_lcd_new_panel_io_spi((esp_lcd_spi_bus_handle_t)LCD_SPI_HOST, &io_config, &s_io), TAG,
                        "panel io");

    co5300_vendor_config_t vendor = {
        .init_cmds = s_init_cmds,
        .init_cmds_size = sizeof(s_init_cmds) / sizeof(s_init_cmds[0]),
        .flags = {.use_qspi_interface = 1},
    };
    const esp_lcd_panel_dev_config_t panel_config = {
        .reset_gpio_num = BOARD_LCD_PIN_RESET,
        .rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB,
        .bits_per_pixel = 16,
        .vendor_config = &vendor,
    };
    ESP_RETURN_ON_ERROR(esp_lcd_new_panel_co5300(s_io, &panel_config, &s_panel), TAG, "panel");
    ESP_RETURN_ON_ERROR(esp_lcd_panel_reset(s_panel), TAG, "panel reset");
    ESP_RETURN_ON_ERROR(esp_lcd_panel_init(s_panel), TAG, "panel init");
    ESP_RETURN_ON_ERROR(esp_lcd_panel_set_gap(s_panel, BOARD_PANEL_X_GAP, 0), TAG, "panel gap");
    return ESP_OK;
}

// Changed: the panel's memory holds noise at power-up, and the ESPHome firmware switched the display on over it.
// Every pixel is written black (one turned strip of zeros, sent across the glass) before display on.
static esp_err_t clear_glass(void) {
    memset(s_turned, 0, DRAW_BUF_PIXELS * sizeof(uint16_t));
    for (int x = 0; x < BOARD_PANEL_W; x += DRAW_LINES) {
        const int x2 = x + DRAW_LINES < BOARD_PANEL_W ? x + DRAW_LINES : BOARD_PANEL_W;
        xSemaphoreTake(s_sent, 0);
        ESP_RETURN_ON_ERROR(esp_lcd_panel_draw_bitmap(s_panel, x, 0, x2, BOARD_PANEL_H, s_turned), TAG, "clear");
        if (xSemaphoreTake(s_sent, pdMS_TO_TICKS(500)) != pdTRUE) return ESP_ERR_TIMEOUT;
    }
    return esp_lcd_panel_disp_on_off(s_panel, true);
}

esp_err_t board_display_start(void) {
    s_sent = xSemaphoreCreateBinary();
    ESP_RETURN_ON_FALSE(s_sent != NULL, ESP_ERR_NO_MEM, TAG, "semaphore");
    ESP_RETURN_ON_ERROR(panel_start(), TAG, "panel did not start");

    const size_t strip_bytes = DRAW_BUF_PIXELS * sizeof(uint16_t);
    // The turned strip goes to the panel by DMA, so it must be internal; it is taken first, while the heap is least cut
    // up. LVGL draws into the other one, which may fall back to PSRAM (slower drawing, but a working display).
    s_turned = heap_caps_malloc(strip_bytes, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    void *draw = heap_caps_aligned_alloc(LV_DRAW_BUF_ALIGN, strip_bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (draw == NULL) {
        ESP_LOGW(TAG, "draw strip in PSRAM: largest internal block %u bytes",
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
        draw = heap_caps_aligned_alloc(LV_DRAW_BUF_ALIGN, strip_bytes, MALLOC_CAP_SPIRAM);
    }
    if (s_turned == NULL || draw == NULL) {
        ESP_LOGE(TAG, "strip buffers: %u bytes each; largest internal DMA block %u", (unsigned)strip_bytes,
                 (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL));
    }
    ESP_RETURN_ON_FALSE(draw != NULL && s_turned != NULL, ESP_ERR_NO_MEM, TAG, "strip buffers");
    ESP_RETURN_ON_ERROR(clear_glass(), TAG, "panel did not clear");

    const lvgl_port_cfg_t port = ESP_LVGL_PORT_INIT_CONFIG();
    ESP_RETURN_ON_ERROR(lvgl_port_init(&port), TAG, "lvgl task");

    ESP_RETURN_ON_FALSE(lvgl_port_lock(1000), ESP_ERR_TIMEOUT, TAG, "lvgl lock");
    s_display = lv_display_create(BOARD_UI_W, BOARD_UI_H);
    lv_display_set_color_format(s_display, LV_COLOR_FORMAT_RGB565);
    s_stats.draw_in_psram = esp_ptr_external_ram(draw);
    lv_display_set_buffers(s_display, draw, NULL, strip_bytes, LV_DISPLAY_RENDER_MODE_PARTIAL);
    lv_display_set_flush_cb(s_display, flush_cb);
    lv_display_set_flush_wait_cb(s_display, flush_wait_cb);
    lv_display_add_event_cb(s_display, round_area_cb, LV_EVENT_INVALIDATE_AREA, NULL);
    lv_display_add_event_cb(s_display, render_event_cb, LV_EVENT_RENDER_START, NULL);
    lv_display_add_event_cb(s_display, render_event_cb, LV_EVENT_RENDER_READY, NULL);
    lvgl_port_unlock();

    ESP_LOGI(TAG, "CO5300 %dx%d up; UI %dx%d in strips of %d lines", BOARD_PANEL_W, BOARD_PANEL_H, BOARD_UI_W,
             BOARD_UI_H, DRAW_LINES);
    return ESP_OK;
}

uint32_t board_display_set_capture(uint16_t *frame) {
    const uint32_t copied = s_capture_px;
    s_capture = frame;
    s_capture_px = 0;
    return copied;
}

uint32_t board_display_capture_count(void) {
    return s_capture_px;
}

void board_set_brightness(uint8_t level) {
    if (s_io == NULL) return;
    esp_lcd_panel_io_tx_param(s_io, QSPI_WRITE_CMD(CO5300_CMD_BRIGHTNESS), &level, 1);
}

void board_display_get_stats(board_display_stats_t *out) {
    if (out != NULL) *out = s_stats;
}

void board_display_take_stats(board_display_stats_t *out) {
    if (out != NULL) *out = s_stats;
    s_stats.render_max_us = 0;
    s_stats.gap_max_us = 0;
}
