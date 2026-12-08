#include "hk_b64.h"

#include <stdint.h>

static int value_of(char c) {
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

bool hk_b64_decode_text(const char *src, size_t len, char *out, size_t out_size) {
    if (out == NULL || out_size == 0) return false;
    out[0] = '\0';
    if (src == NULL || len % 4 != 0) return false;
    size_t n = 0;
    bool full = false;
    for (size_t i = 0; i < len; i += 4) {
        int v[4];
        int pad = 0;
        for (int j = 0; j < 4; j++) {
            const char c = src[i + j];
            if (c == '=') {
                // Padding only at the very end, and only in the last two places.
                if (i + 4 != len || j < 2) return false;
                v[j] = 0;
                pad++;
            } else {
                if (pad > 0) return false;
                v[j] = value_of(c);
                if (v[j] < 0) return false;
            }
        }
        const uint32_t bits = ((uint32_t)v[0] << 18) | ((uint32_t)v[1] << 12) | ((uint32_t)v[2] << 6) | (uint32_t)v[3];
        const uint8_t bytes[3] = {(uint8_t)(bits >> 16), (uint8_t)(bits >> 8), (uint8_t)bits};
        for (int k = 0; k < 3 - pad && !full; k++) {
            if (bytes[k] == 0) return (out[0] = '\0', false);  // text fields never hold NUL
            if (n + 1 >= out_size) {
                full = true;
                break;
            }
            out[n++] = (char)bytes[k];
        }
    }
    if (full) {
        // Step back over a cut multi-byte character: drop continuation bytes and the lead byte they belong to.
        size_t end = n;
        while (end > 0 && ((uint8_t)out[end - 1] & 0xC0) == 0x80) end--;
        if (end > 0 && ((uint8_t)out[end - 1] & 0x80) != 0) {
            const uint8_t lead = (uint8_t)out[end - 1];
            const size_t need = (lead & 0xE0) == 0xC0 ? 2 : (lead & 0xF0) == 0xE0 ? 3 : 4;
            if (n - (end - 1) < need) n = end - 1;
        }
    }
    out[n] = '\0';
    return true;
}

bool hk_b64_encode(const void *src, size_t len, char *out, size_t out_size) {
    static const char ALPHABET[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    if (out == NULL || out_size == 0) return false;
    out[0] = '\0';
    if (HK_B64_LEN(len) + 1 > out_size || (src == NULL && len > 0)) return false;
    const uint8_t *in = src;
    size_t n = 0;
    for (size_t i = 0; i < len; i += 3) {
        const size_t left = len - i;
        const uint32_t bits = ((uint32_t)in[i] << 16) | (left > 1 ? (uint32_t)in[i + 1] << 8 : 0) |
                              (left > 2 ? (uint32_t)in[i + 2] : 0);
        out[n++] = ALPHABET[(bits >> 18) & 0x3F];
        out[n++] = ALPHABET[(bits >> 12) & 0x3F];
        out[n++] = left > 1 ? ALPHABET[(bits >> 6) & 0x3F] : '=';
        out[n++] = left > 2 ? ALPHABET[bits & 0x3F] : '=';
    }
    out[n] = '\0';
    return true;
}
