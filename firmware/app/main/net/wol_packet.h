// The wake-on-LAN magic packet: six 0xFF bytes, then the target MAC sixteen times. Plain C.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HK_WOL_PACKET_LEN 102
#define HK_WOL_PORT 9

// Parses "AA:BB:CC:DD:EE:FF" (either case). Rejects anything else, and the all-zero and broadcast addresses.
bool hk_wol_parse_mac(const char *text, uint8_t mac[6]);

// Builds the packet for the MAC in text. Returns false when the MAC is not valid.
bool hk_wol_build(const char *mac_text, uint8_t out[HK_WOL_PACKET_LEN]);

#ifdef __cplusplus
}
#endif
