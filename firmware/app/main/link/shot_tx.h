// Screenshots over the link (contracts/hb1/README.md, "Screenshots"): on the host's T=SHOT OP=GET, the screen is
// redrawn once into a copy in PSRAM (board_display_set_capture) and sent as SHOT lines from a task of its own, a line
// at a time, so the link's other frames and the drawing carry on between them.
#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

// Starts the screenshot task. display_ok false: every request is answered ERR CODE=DISPLAY.
void shot_tx_start(bool display_ok);

// The host asked for a screenshot. Called on the link's receive task; returns at once.
void shot_tx_request(void);

#ifdef __cplusplus
}
#endif
