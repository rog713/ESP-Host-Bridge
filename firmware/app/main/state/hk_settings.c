#include "hk_settings.h"

#include <stdio.h>
#include <string.h>

#include "hb1.h"

typedef struct {
    const char *key;
    size_t offset;
    uint16_t min, max, def;
    uint32_t bit;
} field_t;

// Defaults and ranges from the ESPHome firmware (docs/acceptance/behaviour.md section 7).
static const field_t FIELDS[] = {
    {"BRIGHT", offsetof(hk_settings_t, bright), 0, 255, 255, HK_SET_BRIGHT},
    {"SSAVER", offsetof(hk_settings_t, ssaver_s), 10, 3600, 300, HK_SET_SSAVER},
    {"SLEEP", offsetof(hk_settings_t, sleep_s), 30, 7200, 600, HK_SET_SLEEP},
    {"OFFLINE", offsetof(hk_settings_t, offline_s), 3, 120, 15, HK_SET_OFFLINE},
    {"BOOTSCR", offsetof(hk_settings_t, bootscr_s), 5, 300, 60, HK_SET_BOOTSCR},
    {"PARTICLES", offsetof(hk_settings_t, particles), 10, 500, 90, HK_SET_PARTICLES},
};
#define FIELD_COUNT (sizeof(FIELDS) / sizeof(FIELDS[0]))

static uint16_t *slot(hk_settings_t *s, const field_t *f) {
    return (uint16_t *)((uint8_t *)s + f->offset);
}

void hk_settings_defaults(hk_settings_t *s) {
    for (size_t i = 0; i < FIELD_COUNT; i++) *slot(s, &FIELDS[i]) = FIELDS[i].def;
}

void hk_settings_clamp(hk_settings_t *s) {
    for (size_t i = 0; i < FIELD_COUNT; i++) {
        uint16_t *v = slot(s, &FIELDS[i]);
        if (*v < FIELDS[i].min) *v = FIELDS[i].min;
        if (*v > FIELDS[i].max) *v = FIELDS[i].max;
    }
}

uint32_t hk_settings_sleep_effective_s(const hk_settings_t *s) {
    return s->sleep_s > s->ssaver_s ? s->sleep_s : (uint32_t)s->ssaver_s + 1U;
}

uint32_t hk_settings_apply_set(hk_settings_t *s, const char *line) {
    uint32_t changed = 0;
    for (size_t i = 0; i < FIELD_COUNT; i++) {
        unsigned long v = 0;
        if (!hb1_get_u32(line, FIELDS[i].key, &v)) continue;  // missing or not a number: ignored
        if (v < FIELDS[i].min) v = FIELDS[i].min;
        if (v > FIELDS[i].max) v = FIELDS[i].max;
        uint16_t *cur = slot(s, &FIELDS[i]);
        if (*cur != (uint16_t)v) {
            *cur = (uint16_t)v;
            changed |= FIELDS[i].bit;
        }
    }
    return changed;
}

static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

static int b64_encode(const char *text, char *out, size_t size) {
    const size_t len = strlen(text);
    const size_t need = (len + 2) / 3 * 4;
    if (need + 1 > size) return -1;
    size_t o = 0;
    for (size_t i = 0; i < len; i += 3) {
        const uint32_t b0 = (uint8_t)text[i];
        const uint32_t b1 = i + 1 < len ? (uint8_t)text[i + 1] : 0;
        const uint32_t b2 = i + 2 < len ? (uint8_t)text[i + 2] : 0;
        const uint32_t bits = (b0 << 16) | (b1 << 8) | b2;
        out[o++] = B64[(bits >> 18) & 63];
        out[o++] = B64[(bits >> 12) & 63];
        out[o++] = i + 1 < len ? B64[(bits >> 6) & 63] : '=';
        out[o++] = i + 2 < len ? B64[bits & 63] : '=';
    }
    out[o] = '\0';
    return (int)o;
}

int hk_settings_format_cfg(const hk_settings_t *s, const char *wifi_ssid, bool wifi_has_password, char *out,
                           size_t size) {
    char ssid_b64[48];
    if (b64_encode(wifi_ssid != NULL ? wifi_ssid : "", ssid_b64, sizeof(ssid_b64)) < 0) ssid_b64[0] = '\0';
    return snprintf(out, size, "HB1|T=CFG|BRIGHT=%u|SSAVER=%u|SLEEP=%lu|OFFLINE=%u|BOOTSCR=%u|PARTICLES=%u|WIFI=%s|WIFIPW=%d",
                    (unsigned)s->bright, (unsigned)s->ssaver_s, (unsigned long)hk_settings_sleep_effective_s(s),
                    (unsigned)s->offline_s, (unsigned)s->bootscr_s, (unsigned)s->particles, ssid_b64,
                    wifi_has_password ? 1 : 0);
}
