// Settings and the Wake Host network, kept in NVS so they survive a restart and an update.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "hk_settings.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SETTINGS_SSID_MAX 32
#define SETTINGS_PASS_MAX 64

// Opens NVS (formatting it when it is empty or from another firmware) and loads the settings, or the defaults.
void settings_store_init(hk_settings_t *out);

// Saves the settings. Writes only when something changed.
void settings_store_save(const hk_settings_t *s);

// The saved Wake Host network. Returns false when none is saved.
bool settings_store_get_wifi(char ssid[SETTINGS_SSID_MAX + 1], char pass[SETTINGS_PASS_MAX + 1]);

// Saves the network; an empty ssid forgets it.
void settings_store_set_wifi(const char *ssid, const char *pass);

// The host's last wake target (WOLMAC and IFACE), kept so Wake Host works after a restart before the host speaks.
// Changed: the ESPHome firmware kept it only in RAM.
void settings_store_get_wake_target(char mac[18], char iface[32]);
void settings_store_set_wake_target(const char *mac, const char *iface);

// The layout the display draws (contracts/hb1/README.md, "Layouts"): its text and number. get: false when none is
// saved; *len is the buffer's size in and the text's length out. set: false when it could not be saved.
bool settings_store_get_layout(char *text, size_t *len, uint32_t *number);
bool settings_store_set_layout(const char *text, size_t len, uint32_t number);

#ifdef __cplusplus
}
#endif
