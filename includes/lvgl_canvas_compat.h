#pragma once

#include "lvgl.h"

static inline void lv_canvas_draw_line(lv_obj_t *canvas, const lv_point_t points[], uint32_t point_cnt,
                                       const lv_draw_line_dsc_t *src_dsc) {
  if (canvas == nullptr || points == nullptr || point_cnt < 2 || src_dsc == nullptr) return;

  lv_layer_t layer;
  lv_canvas_init_layer(canvas, &layer);

  lv_draw_line_dsc_t dsc = *src_dsc;
  dsc.points = reinterpret_cast<lv_point_precise_t *>(const_cast<lv_point_t *>(points));
  dsc.point_cnt = static_cast<int32_t>(point_cnt);
  dsc.p1.x = points[0].x;
  dsc.p1.y = points[0].y;
  dsc.p2.x = points[point_cnt - 1].x;
  dsc.p2.y = points[point_cnt - 1].y;

  lv_draw_line(&layer, &dsc);
  lv_canvas_finish_layer(canvas, &layer);
}

static inline void lv_canvas_draw_rect(lv_obj_t *canvas, int32_t x, int32_t y, int32_t w, int32_t h,
                                       const lv_draw_rect_dsc_t *src_dsc) {
  if (canvas == nullptr || src_dsc == nullptr || w <= 0 || h <= 0) return;

  lv_layer_t layer;
  lv_canvas_init_layer(canvas, &layer);

  lv_area_t area;
  area.x1 = x;
  area.y1 = y;
  area.x2 = x + w - 1;
  area.y2 = y + h - 1;

  lv_draw_rect_dsc_t dsc = *src_dsc;
  lv_draw_rect(&layer, &dsc, &area);
  lv_canvas_finish_layer(canvas, &layer);
}
