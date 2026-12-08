// Page dots: a row of up to max dots, one of them lit, made once and then only restyled.
#pragma once

#include <stdint.h>

#include "lvgl.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct ui_dots ui_dots_t;

// The dot styles; ui_theme_init calls it once.
void ui_dots_init(void);

// Makes max dots (all hidden) in a row on parent. The row is freed with its object.
ui_dots_t *ui_dots_create(lv_obj_t *parent, uint8_t max);

// Shows the first count dots (at most max) with dot active lit; count 0 or 1 hides the row. Nothing changes, and
// nothing is redrawn, when count and active are what they were. A NULL row is ignored.
void ui_dots_set(ui_dots_t *dots, int count, int active);

// The row object (its width follows the count); for placement by the owner and for tests.
lv_obj_t *ui_dots_obj(ui_dots_t *dots);

// Fixed geometry: one dot every UI_DOTS_PITCH px; the lit dot UI_DOTS_ON px, the others UI_DOTS_OFF px, centred in a
// row UI_DOTS_ON px high. A row of n dots is UI_DOTS_PITCH * (n - 1) + UI_DOTS_ON px wide.
#define UI_DOTS_PITCH 12
#define UI_DOTS_ON 8
#define UI_DOTS_OFF 6
#define UI_DOTS_WIDTH(n) ((n) > 0 ? UI_DOTS_PITCH * ((n) - 1) + UI_DOTS_ON : 0)

#ifdef __cplusplus
}
#endif
