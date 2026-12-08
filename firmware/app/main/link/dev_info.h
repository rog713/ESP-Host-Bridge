// What this display is: version, build, slot, image state, why it last reset. Read once at boot.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    char fw[32];          // public version, from version.txt
    char build[17];       // build id: first 16 hex digits of the image's ELF SHA-256
    char slot[17];        // running app partition: ota_0 or ota_1
    char reset[16];       // reset reason, spelled as the ESPHome firmware spelled it (POWERON, SW, PANIC, ...)
    uint32_t boot_id;     // random per boot; lets the host tell a restart from a reconnect
} dev_info_t;

void dev_info_init(void);
const dev_info_t *dev_info_get(void);

// The running image's state: "pending" (a new image that has not confirmed itself yet; a reset now rolls
// back), "valid" (confirmed), or "flashed" (written by esptool, so there is nothing to roll back to).
const char *dev_info_image_state(void);
bool dev_info_image_pending(void);

// Confirms a pending image, cancelling the rollback. Returns true when the image is now valid.
bool dev_info_confirm_image(void);

#ifdef __cplusplus
}
#endif
