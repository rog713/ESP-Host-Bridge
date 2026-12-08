// Receives a firmware image over the host link into the spare app slot (HB1 T=UPD frames).
// The image is hashed as it arrives and again as read back from flash; only then is it made the boot image.
#pragma once

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

// The most image bytes one DATA frame may carry (before base64). Reported to the host in READY.
#define UPDATE_RX_CHUNK_MAX 2880

// Handles one T=UPD frame and sends the reply.
void update_rx_handle(const char *line);

// Called about ten times a second: drops a stalled transfer and restarts into a finished one.
void update_rx_tick(void);

// Percent received, or -1 when no update is in progress.
int update_rx_progress(void);

#ifdef __cplusplus
}
#endif
