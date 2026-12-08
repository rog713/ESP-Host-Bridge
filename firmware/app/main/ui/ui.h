// The display's UI: the ESPHome firmware's pages, overlays, boot animation and screensaver, in plain C + LVGL.
// Nothing under ui/ calls ESP-IDF: the app hands in a model to draw (ui_update) and an environment of callbacks for
// what the UI asks for (ui_env_t), so the same code runs on the display, in the Mac renders and in the browser.
// The acceptance list is docs/acceptance/pages.md; departures from the ESPHome firmware are marked "Changed:".
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "hk_cmd.h"
#include "hk_ctl.h"
#include "hk_layout.h"
#include "hk_settings.h"
#include "hk_state.h"

#ifdef __cplusplus
extern "C" {
#endif

#define UI_W 456
#define UI_H 280

// Everything the UI draws from, copied by the app under its lock.
typedef struct {
    hk_state_t state;
    hk_ctl_t ctl;
    hk_settings_t settings;
    hk_wifi_status_t wifi;
    uint64_t now_ms;
    int update_percent;      // a firmware update arriving over USB: 0-100, or -1 when none
    hk_answer_t answer;      // the host's answer to the last command given on screen (version 2 hosts only)
} ui_model_t;

// What the UI asks the app to do. Every callback is called from the LVGL task with the LVGL lock held.
typedef struct {
    // A command for the host: a verb of the contract ("docker_stop", "shutdown", ...) and, for the workload verbs, the
    // target's name (NULL or "" for none). The app picks the wire format for the host's HB1 version.
    // Changed: the UI no longer writes "CMD=..." lines itself; a version 2 host gets them as T=CMD frames.
    void (*command)(const char *verb, const char *target);
    void (*set_view)(const char *view);        // the page the host should hear about ("HOME", "DOCKER", ...)
    void (*set_brightness)(uint8_t level);     // the brightness slider moved
    void (*wake_host)(void);                   // WAKE on the host offline screen
    void (*dismiss_offline)(void);             // DISMISS on the host offline screen
    void (*hide_boot_screen)(void);            // long press on the boot screen
    void (*start_screensaver)(void);           // long press on HOME's centre button
    void (*set_pattern)(bool on);              // the bezel test pattern opened or closed
} ui_env_t;

// Builds every page and overlay and shows HOME under the boot screen. Call once, with the LVGL lock held.
void ui_init(const ui_env_t *env, const ui_model_t *model);

// Draws the model: the current page, the overlays (boot, host offline, screensaver), the hints. Call a few times a
// second with the LVGL lock held. Cheap when nothing changed.
void ui_update(const ui_model_t *model);

// Draws from a new layout (contracts/hb1/README.md, "Layouts"): HOME's tiles, the info ring and the layout's own pages
// are rebuilt; the page on screen stays if the layout still has it, else HOME. The layout is copied. NULL puts the
// built-in default back. Call with the LVGL lock held, after ui_init.
void ui_set_layout(const hk_layout_t *layout);

// The page on screen, by its VIEW name ("HOME", "DOCKER", "INFO_2", ...).
const char *ui_current_view(void);

// Shows a page by its VIEW name, as a tap would (the host hears about it). False for a name no page has.
bool ui_show_view(const char *view);

// What is on screen, for a screenshot (contracts/hb1/README.md, "Screenshots"): the page under everything, and what is
// drawn over it as the contract's LAYERS list ("BOOT", "SAVER", "DARK", "OFFLINE", "CARD", "TOAST", "UPDATE", comma
// separated, empty for none). Call with the LVGL lock held, after ui_update.
void ui_describe(char *page, size_t page_size, char *layers, size_t layers_size);

#ifdef __cplusplus
}
#endif
