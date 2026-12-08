#include "dev_info.h"

#include <stdio.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_system.h"

static dev_info_t s_info;
static const esp_partition_t *s_running;

static const char *reset_reason_text(esp_reset_reason_t reason) {
    switch (reason) {
        case ESP_RST_POWERON: return "POWERON";
        case ESP_RST_EXT: return "EXT";
        case ESP_RST_SW: return "SW";
        case ESP_RST_PANIC: return "PANIC";
        case ESP_RST_INT_WDT: return "INT_WDT";
        case ESP_RST_TASK_WDT: return "TASK_WDT";
        case ESP_RST_WDT: return "WDT";
        case ESP_RST_DEEPSLEEP: return "DEEPSLEEP";
        case ESP_RST_BROWNOUT: return "BROWNOUT";
        case ESP_RST_SDIO: return "SDIO";
        case ESP_RST_USB: return "USB";
        case ESP_RST_JTAG: return "JTAG";
        case ESP_RST_EFUSE: return "EFUSE";
        case ESP_RST_PWR_GLITCH: return "PWR_GLITCH";
        case ESP_RST_CPU_LOCKUP: return "CPU_LOCKUP";
        default: return "UNKNOWN";
    }
}

void dev_info_init(void) {
    const esp_app_desc_t *app = esp_app_get_description();
    snprintf(s_info.fw, sizeof(s_info.fw), "%s", app->version);
    esp_app_get_elf_sha256(s_info.build, sizeof(s_info.build));
    s_running = esp_ota_get_running_partition();
    snprintf(s_info.slot, sizeof(s_info.slot), "%s", s_running != NULL ? s_running->label : "unknown");
    snprintf(s_info.reset, sizeof(s_info.reset), "%s", reset_reason_text(esp_reset_reason()));
    s_info.boot_id = esp_random();
}

const dev_info_t *dev_info_get(void) {
    return &s_info;
}

static bool image_state(esp_ota_img_states_t *state) {
    return s_running != NULL && esp_ota_get_state_partition(s_running, state) == ESP_OK;
}

bool dev_info_image_pending(void) {
    esp_ota_img_states_t state;
    return image_state(&state) && state == ESP_OTA_IMG_PENDING_VERIFY;
}

const char *dev_info_image_state(void) {
    esp_ota_img_states_t state;
    if (!image_state(&state)) return "flashed";
    if (state == ESP_OTA_IMG_PENDING_VERIFY || state == ESP_OTA_IMG_NEW) return "pending";
    if (state == ESP_OTA_IMG_VALID) return "valid";
    return "flashed";
}

bool dev_info_confirm_image(void) {
    return esp_ota_mark_app_valid_cancel_rollback() == ESP_OK;
}
