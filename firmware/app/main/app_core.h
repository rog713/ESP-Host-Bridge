// The display's core: owns the state, the behaviour controller and the settings behind one lock, takes lines from
// the link, touches from the panel and actions from the UI, and carries out what the controller asks for.
//
// Lock order: the LVGL lock may be held while taking the core lock (touch and UI callbacks run in the LVGL task);
// the core lock is never held while taking the LVGL lock.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "hk_ctl.h"
#include "hk_settings.h"
#include "hk_state.h"
#include "ui/ui.h"

#ifdef __cplusplus
extern "C" {
#endif

void app_core_init(void);

// Starts the 100 ms control task.
void app_core_start(void);

// One received line from the host (no newline). Called by the link's receive task.
void app_core_on_line(const char *line);

// A touch report from the panel. Returns true when the page must not see this touch (it woke the display).
bool app_core_on_touch(bool pressed);

// Copies the current state for drawing (ui_model_t is the UI's model, ui/ui.h).
void app_core_snapshot(ui_model_t *out);

// The display has drawn its first frame and heard a valid host frame: what a new image must show to be kept.
bool app_core_link_proven(void);

// A command from the UI: a verb and, for the workload verbs, the target's name (NULL for none). Sent as a version 2
// T=CMD frame to a host whose HELLO had PROTO=2, else as the version 1 CMD= line; a version 2 host's answer shows in
// the snapshot's answer.
void app_core_command(const char *verb, const char *target);

// The panel lit from dark: the level is held back until the UI task has drawn the page. The UI task registers itself
// (it is notified when a level is held), and with the LVGL lock held reads app_core_panel_held, draws the frame
// (lv_refr_now) and calls app_core_panel_release to light the panel.
void app_core_set_ui_task(TaskHandle_t task);
bool app_core_panel_held(void);
void app_core_panel_release(void);

// UI actions.
void app_core_set_brightness(uint8_t level);
void app_core_hide_boot_screen(void);
void app_core_dismiss_offline(void);
void app_core_start_screensaver(void);
void app_core_set_pattern(bool on);
void app_core_set_view(const char *view);
// Sends a wake packet to the host's WOLMAC. The outcome is in the next snapshot's wake_message.
void app_core_wake_host(void);

#ifdef __cplusplus
}
#endif
