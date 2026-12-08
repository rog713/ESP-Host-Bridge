#pragma once

#include "esp_event.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "soc/rtc_cntl_reg.h"
#include "soc/soc.h"

static volatile int32_t host_key_wifi_disconnect_reason = -1;
static volatile uint8_t host_key_wifi_disconnect_ssid_len = 0;

static inline void host_key_wifi_event_handler(void *, esp_event_base_t event_base,
                                               int32_t event_id, void *event_data) {
  if (event_base != WIFI_EVENT || event_id != WIFI_EVENT_STA_DISCONNECTED || event_data == nullptr) return;
  const auto *event = static_cast<const wifi_event_sta_disconnected_t *>(event_data);
  host_key_wifi_disconnect_reason = event->reason;
  host_key_wifi_disconnect_ssid_len = event->ssid_len;
}

static inline void host_key_register_wifi_diagnostics() {
  static bool registered = false;
  if (registered) return;
  if (esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED,
                                 &host_key_wifi_event_handler, nullptr) == ESP_OK) {
    registered = true;
  }
}

#if defined(LVGL_VERSION_MAJOR) && LVGL_VERSION_MAJOR >= 9
static inline void lv_canvas_draw_line(lv_obj_t *canvas, const lv_point_t points[],
                                       uint32_t point_count,
                                       const lv_draw_line_dsc_t *dsc) {
  if (canvas == nullptr || points == nullptr || dsc == nullptr || point_count < 2) return;
  lv_layer_t layer;
  lv_canvas_init_layer(canvas, &layer);
  for (uint32_t i = 1; i < point_count; i++) {
    lv_draw_line_dsc_t line = *dsc;
    line.p1.x = points[i - 1].x;
    line.p1.y = points[i - 1].y;
    line.p2.x = points[i].x;
    line.p2.y = points[i].y;
    line.points = nullptr;
    line.point_cnt = 0;
    lv_draw_line(&layer, &line);
  }
  lv_canvas_finish_layer(canvas, &layer);
}

static inline void lv_canvas_draw_rect(lv_obj_t *canvas, int32_t x, int32_t y,
                                       int32_t width, int32_t height,
                                       const lv_draw_rect_dsc_t *dsc) {
  if (canvas == nullptr || dsc == nullptr || width <= 0 || height <= 0) return;
  lv_layer_t layer;
  lv_canvas_init_layer(canvas, &layer);
  lv_area_t area;
  area.x1 = x;
  area.y1 = y;
  area.x2 = x + width - 1;
  area.y2 = y + height - 1;
  lv_draw_rect(&layer, dsc, &area);
  lv_canvas_finish_layer(canvas, &layer);
}
#endif

static inline void host_key_enter_bootloader_mode() {
  REG_WRITE(RTC_CNTL_OPTION1_REG, RTC_CNTL_FORCE_DOWNLOAD_BOOT);
  esp_restart();
}
