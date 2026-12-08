// Layouts from the host (contracts/hb1/README.md, "Layouts"): T=LAYOUT frames received and checked (state/hk_layout.c),
// the layout saved in NVS, handed to the UI to draw, and answered once it is drawn. At boot the saved layout is read
// back; with none, or one that does not read, the display draws the built-in default and reports layout 0.
#pragma once

#include <stdint.h>

#include "hk_layout.h"

#ifdef __cplusplus
extern "C" {
#endif

// Reads the saved layout. Call once, before the link starts.
void layout_rx_init(void);

// A T=LAYOUT line from the host (the link's receive task).
void layout_rx_handle(const char *line);

// A layout for the UI to draw, or NULL: the saved one at boot, then each one accepted. The caller draws it
// (ui_set_layout), then calls layout_rx_drawn with it, which answers the host if it came from one and frees it.
hk_layout_t *layout_rx_take(void);
void layout_rx_drawn(hk_layout_t *layout);

// The number of the layout drawn (or about to be), 0 for the built-in default: DEV's LAYOUT.
uint32_t layout_rx_number(void);

#ifdef __cplusplus
}
#endif
