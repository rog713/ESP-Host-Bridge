// The board: Waveshare ESP32-S3-Touch-AMOLED-1.64. This directory holds the only hardware-specific code.
// Values match the ESPHome board model the display ran before (WAVESHARE-ESP32-S3-TOUCH-AMOLED-1.64).
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

// CO5300 AMOLED on a QSPI bus.
#define BOARD_LCD_PIN_CLK 10
#define BOARD_LCD_PIN_D0 11
#define BOARD_LCD_PIN_D1 12
#define BOARD_LCD_PIN_D2 13
#define BOARD_LCD_PIN_D3 14
#define BOARD_LCD_PIN_CS 9
#define BOARD_LCD_PIN_RESET 21
#define BOARD_LCD_PIN_ENABLE 1
#define BOARD_LCD_CLOCK_HZ (80 * 1000 * 1000)

// The glass is 280 wide and 456 tall, and its first column sits at controller column 20.
#define BOARD_PANEL_W 280
#define BOARD_PANEL_H 456
#define BOARD_PANEL_X_GAP 20
// The controller only accepts windows that start on an even pixel and have an even size.
#define BOARD_PANEL_ROUND 2

// The display is mounted on its side: the UI is 456 wide and 280 tall, turned a quarter turn clockwise
// onto the glass (ESPHome's "rotation: 90"). The controller cannot rotate, so the flush does it.
#define BOARD_UI_W 456
#define BOARD_UI_H 280

// FT3168 touch on I2C, polled (the board model wires no interrupt or reset pin).
#define BOARD_TOUCH_PIN_SDA 47
#define BOARD_TOUCH_PIN_SCL 48
#define BOARD_TOUCH_I2C_HZ 100000

typedef struct {
    uint32_t flushes;        // areas sent to the panel since boot
    uint32_t last_flush_us;  // rotate + send time of the last area
    uint32_t max_flush_us;   // the longest so far
    // Frame timing, from LVGL's render events: one render redraws every area invalidated since the last one.
    uint32_t renders;        // renders since boot
    uint64_t render_us;      // their total time (drawing, turning and sending every area)
    uint32_t render_max_us;  // the longest render since the counters were last read with reset
    uint32_t gap_max_us;     // the longest time between two render starts, same
    uint64_t sent_px;        // pixels sent to the panel since boot
    uint64_t flush_us;       // time spent turning and sending areas since boot (part of render_us)
    uint64_t turn_us;        // of which turning the strip for the glass
    uint64_t call_us;        // and handing it to the panel driver (the rest is waiting for the transfer)
    bool draw_in_psram;      // LVGL's draw strip fell back to PSRAM
} board_display_stats_t;

// Brings up the panel (dark), the LVGL task and a 456x280 LVGL display.
esp_err_t board_display_start(void);

// Brings up the touch controller and its LVGL input device. Needs board_display_start first.
esp_err_t board_touch_start(void);

// Panel brightness, 0 (off) to 255. Call from the LVGL task or with the LVGL lock held.
void board_set_brightness(uint8_t level);

void board_display_get_stats(board_display_stats_t *out);
// The same, then the two maximums start again (for a periodic summary).
void board_display_take_stats(board_display_stats_t *out);

// Screenshots: while a copy is set, every area LVGL draws is also copied into it (a 456x280 frame in the UI's
// orientation and LVGL's pixel order, before the panel's turn and byte swap); NULL stops copying. Call it with the
// LVGL lock held.
// board_display_set_capture returns the pixels copied into the previous copy since it was set.
uint32_t board_display_set_capture(uint16_t *frame);
// The pixels copied since the copy was set. Call with the LVGL lock held.
uint32_t board_display_capture_count(void);

// Sees every touch report before LVGL does; returning true hides it from LVGL (a touch that wakes the display).
typedef bool (*board_touch_filter_t)(bool pressed);
void board_touch_set_filter(board_touch_filter_t filter);

// Touch reads the controller refused since boot (it refuses a few; each counts as no touch).
uint32_t board_touch_read_errors(void);

#ifdef __cplusplus
}
#endif
