#include "settings_store.h"

#include <string.h>

#include "esp_log.h"
#include "nvs.h"
#include "nvs_flash.h"

static const char *TAG = "settings";
#define NVS_NAMESPACE "hk"
#define KEY_SETTINGS "settings"
#define KEY_SSID "wifi_ssid"
#define KEY_PASS "wifi_pass"
#define KEY_WOL_MAC "wol_mac"
#define KEY_WOL_IFACE "wol_iface"
#define KEY_LAYOUT "layout"
#define KEY_LAYOUT_N "layout_n"
// The stored layout's version: a different one is ignored and the defaults are used.
#define SETTINGS_LAYOUT 1

typedef struct {
    uint16_t layout;
    hk_settings_t settings;
} stored_t;

static hk_settings_t s_saved;

void settings_store_init(hk_settings_t *out) {
    esp_err_t err = nvs_flash_init();
    if (err != ESP_OK) {
        // Changed: any failure, not only "full" or "newer format", is met by formatting NVS. Stopping here instead
        // would restart the display before its USB link starts, again and again, with no way to update it over USB.
        ESP_LOGW(TAG, "NVS did not start (%s): formatting it", esp_err_to_name(err));
        if (nvs_flash_erase() == ESP_OK) err = nvs_flash_init();
    }
    if (err != ESP_OK) {
        // Still not: run on the defaults; saving fails quietly (each save checks nvs_open) and says so in the log.
        ESP_LOGE(TAG, "NVS unusable (%s): running on default settings", esp_err_to_name(err));
    }

    hk_settings_defaults(out);
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) == ESP_OK) {
        stored_t stored;
        size_t len = sizeof(stored);
        if (nvs_get_blob(h, KEY_SETTINGS, &stored, &len) == ESP_OK && len == sizeof(stored) &&
            stored.layout == SETTINGS_LAYOUT) {
            *out = stored.settings;
            hk_settings_clamp(out);
        }
        nvs_close(h);
    }
    s_saved = *out;
    ESP_LOGI(TAG, "brightness %u, screensaver %u s, sleep %u s, host offline %u s, boot screen %u s", out->bright,
             out->ssaver_s, out->sleep_s, out->offline_s, out->bootscr_s);
}

void settings_store_save(const hk_settings_t *s) {
    if (memcmp(s, &s_saved, sizeof(*s)) == 0) return;
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) return;
    const stored_t stored = {.layout = SETTINGS_LAYOUT, .settings = *s};
    if (nvs_set_blob(h, KEY_SETTINGS, &stored, sizeof(stored)) == ESP_OK && nvs_commit(h) == ESP_OK) {
        s_saved = *s;
    } else {
        ESP_LOGE(TAG, "could not save the settings");
    }
    nvs_close(h);
}

bool settings_store_get_wifi(char ssid[SETTINGS_SSID_MAX + 1], char pass[SETTINGS_PASS_MAX + 1]) {
    ssid[0] = '\0';
    pass[0] = '\0';
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) != ESP_OK) return false;
    size_t len = SETTINGS_SSID_MAX + 1;
    if (nvs_get_str(h, KEY_SSID, ssid, &len) != ESP_OK) ssid[0] = '\0';
    len = SETTINGS_PASS_MAX + 1;
    if (nvs_get_str(h, KEY_PASS, pass, &len) != ESP_OK) pass[0] = '\0';
    nvs_close(h);
    return ssid[0] != '\0';
}

void settings_store_set_wifi(const char *ssid, const char *pass) {
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) return;
    if (ssid == NULL || ssid[0] == '\0') {
        nvs_erase_key(h, KEY_SSID);
        nvs_erase_key(h, KEY_PASS);
    } else {
        nvs_set_str(h, KEY_SSID, ssid);
        nvs_set_str(h, KEY_PASS, pass != NULL ? pass : "");
    }
    if (nvs_commit(h) != ESP_OK) ESP_LOGE(TAG, "could not save the network");
    nvs_close(h);
}

void settings_store_get_wake_target(char mac[18], char iface[32]) {
    mac[0] = '\0';
    iface[0] = '\0';
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) != ESP_OK) return;
    size_t len = 18;
    if (nvs_get_str(h, KEY_WOL_MAC, mac, &len) != ESP_OK) mac[0] = '\0';
    len = 32;
    if (nvs_get_str(h, KEY_WOL_IFACE, iface, &len) != ESP_OK) iface[0] = '\0';
    nvs_close(h);
}

void settings_store_set_wake_target(const char *mac, const char *iface) {
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) return;
    nvs_set_str(h, KEY_WOL_MAC, mac);
    nvs_set_str(h, KEY_WOL_IFACE, iface);
    if (nvs_commit(h) != ESP_OK) ESP_LOGE(TAG, "could not save the wake target");
    nvs_close(h);
}

bool settings_store_get_layout(char *text, size_t *len, uint32_t *number) {
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READONLY, &h) != ESP_OK) return false;
    const bool ok = nvs_get_u32(h, KEY_LAYOUT_N, number) == ESP_OK && nvs_get_blob(h, KEY_LAYOUT, text, len) == ESP_OK;
    nvs_close(h);
    return ok;
}

bool settings_store_set_layout(const char *text, size_t len, uint32_t number) {
    nvs_handle_t h;
    if (nvs_open(NVS_NAMESPACE, NVS_READWRITE, &h) != ESP_OK) return false;
    // The text first, then its number: a layout cut off by a restart between the two reads back with the old number
    // and is checked again at boot like any saved layout.
    const bool ok = nvs_set_blob(h, KEY_LAYOUT, text, len) == ESP_OK && nvs_set_u32(h, KEY_LAYOUT_N, number) == ESP_OK &&
                    nvs_commit(h) == ESP_OK;
    if (!ok) ESP_LOGE(TAG, "could not save the layout");
    nvs_close(h);
    return ok;
}
