// Base64 (RFC 4648, standard alphabet, with padding) for HB1's text fields. Plain C.
#pragma once

#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

// Decodes len characters of src into out as a terminated string. Text that does not fit is cut at a UTF-8
// character boundary. Returns false (and an empty string) when the input is not valid base64.
bool hk_b64_decode_text(const char *src, size_t len, char *out, size_t out_size);

// The encoded length of n bytes, without the terminator.
#define HK_B64_LEN(n) ((((n) + 2) / 3) * 4)

// Encodes len bytes of src into out as a terminated string. Returns false (and an empty string) when out is too small
// for HK_B64_LEN(len) + 1 bytes: a cut base64 value would decode to something else, so it is never cut.
bool hk_b64_encode(const void *src, size_t len, char *out, size_t out_size);

#ifdef __cplusplus
}
#endif
