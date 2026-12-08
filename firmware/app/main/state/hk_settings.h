// The display's settings: defaults, ranges, the SET frame and the CFG frame. Plain C; storage is in settings/.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint16_t bright;       // 0-255
    uint16_t ssaver_s;     // screensaver after this long without a touch, 10-3600
    uint16_t sleep_s;      // display off after this long without a touch, 30-7200
    uint16_t offline_s;    // host offline after this long without a line, 3-120
    uint16_t bootscr_s;    // boot screen at most this long, 5-300
    uint16_t particles;    // screensaver particles, 10-500
} hk_settings_t;

// Which settings a SET frame changed.
enum {
    HK_SET_BRIGHT = 1 << 0,
    HK_SET_SSAVER = 1 << 1,
    HK_SET_SLEEP = 1 << 2,
    HK_SET_OFFLINE = 1 << 3,
    HK_SET_BOOTSCR = 1 << 4,
    HK_SET_PARTICLES = 1 << 5,
};

void hk_settings_defaults(hk_settings_t *s);

// Brings every value into its range.
void hk_settings_clamp(hk_settings_t *s);

// The sleep timeout in use: never at or before the screensaver, as the ESPHome firmware did.
uint32_t hk_settings_sleep_effective_s(const hk_settings_t *s);

// Applies a T=SET line. Returns HK_SET_* bits for the values that changed.
uint32_t hk_settings_apply_set(hk_settings_t *s, const char *line);

// Writes the T=CFG line (no newline). wifi_ssid is the saved network name ("" for none).
int hk_settings_format_cfg(const hk_settings_t *s, const char *wifi_ssid, bool wifi_has_password, char *out,
                           size_t size);

#ifdef __cplusplus
}
#endif
