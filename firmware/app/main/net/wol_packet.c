#include "wol_packet.h"

#include <string.h>

static int hex(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

bool hk_wol_parse_mac(const char *text, uint8_t mac[6]) {
    if (text == NULL || strlen(text) != 17) return false;
    bool all_zero = true;
    bool all_ff = true;
    for (int i = 0; i < 6; i++) {
        const int hi = hex(text[i * 3]);
        const int lo = hex(text[i * 3 + 1]);
        if (hi < 0 || lo < 0) return false;
        if (i < 5 && text[i * 3 + 2] != ':') return false;
        mac[i] = (uint8_t)((hi << 4) | lo);
        all_zero = all_zero && mac[i] == 0x00;
        all_ff = all_ff && mac[i] == 0xFF;
    }
    return !all_zero && !all_ff;
}

bool hk_wol_build(const char *mac_text, uint8_t out[HK_WOL_PACKET_LEN]) {
    uint8_t mac[6];
    if (!hk_wol_parse_mac(mac_text, mac)) return false;
    memset(out, 0xFF, 6);
    for (int i = 0; i < 16; i++) memcpy(out + 6 + i * 6, mac, 6);
    return true;
}
