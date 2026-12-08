// Wi-Fi, used only for Wake Host (plan decision 3). Started only when a network is saved.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"

#include "hk_ctl.h"
#include "wol_packet.h"

#ifdef __cplusplus
extern "C" {
#endif

// Creates the locks. Call before the link starts: a WIFI frame can arrive from the first moment.
void wifi_init(void);

// Connects to the saved network, if there is one. Errors are logged, never fatal.
void wifi_start(void);

// The details Wi-Fi would accept: a 1-32 byte name, and no password, an 8-63 character passphrase, or a
// 64-hex-digit key.
bool wifi_details_valid(const char *ssid, const char *pass);

// Switches to a new network (or none, with an empty ssid). Safe to call from any task. Returns the driver's error
// when it refused the network.
esp_err_t wifi_use_network(const char *ssid, const char *pass);

// Connection state for the ESP=WIFI line, without the signal (cheap; call often).
void wifi_get_status(hk_wifi_status_t *out);

// Fills in the signal strength of the current connection.
void wifi_read_rssi(hk_wifi_status_t *status);

// Sends one wake-on-LAN packet as a UDP broadcast to port 9, as the ESPHome firmware did.
// Returns false when Wi-Fi is not connected or the send fails.
bool wifi_send_wol(const uint8_t packet[HK_WOL_PACKET_LEN]);

#ifdef __cplusplus
}
#endif
