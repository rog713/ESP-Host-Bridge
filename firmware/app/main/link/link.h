// The host link: HB1 lines over the chip's built-in USB-Serial-JTAG port.
// One writer lock covers every line that leaves the display (frames and log lines), so lines never mix.
#pragma once

// The USB receive buffer (link_usb.c); the update exchange sizes its window from it.
#define LINK_RX_BUFFER 16384

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    uint32_t rx_lines;      // complete lines received
    uint32_t rx_frames;     // of those, HB1 frames
    uint32_t rx_oversize;   // lines dropped for being longer than HB1_RX_LINE_MAX
    uint32_t tx_lines;      // lines sent
    uint32_t tx_dropped;    // lines dropped because nothing was reading the port
    bool host_seen;         // an HB1 frame has arrived since boot
} link_stats_t;

// Called on the link's receive task for every complete line (no newline), HB1 or not.
typedef void (*link_line_cb_t)(const char *line);

// Installs the USB driver, routes log lines through the link and starts the receive task.
void link_start(link_line_cb_t on_line);

// Sends one line; the newline is added here. Returns false when the line was dropped.
bool link_send(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

// Sends a line already built, its newline as the last byte (for lines longer than link_send takes). Returns false
// when the line was dropped.
bool link_send_line(const char *line, size_t len);

// Sends the display's identity frame (T=DEV).
void link_send_dev(void);

void link_get_stats(link_stats_t *out);

#ifdef __cplusplus
}
#endif
