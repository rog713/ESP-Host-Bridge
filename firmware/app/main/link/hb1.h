// HB1 line protocol: field access and frame building. The contract is contracts/hb1/README.md.
// Plain C with no ESP-IDF calls, so the same file runs in the host tests and the WebAssembly build.
#pragma once

#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

// The longest line the display accepts, without its newline. Reported to the host as RXMAX.
#define HB1_RX_LINE_MAX 4096

// True when the line starts with "HB1|".
bool hb1_is_frame(const char *line);

// Finds KEY in an HB1 line. On success *value points into the line (not terminated) and *len is its
// length, which may be 0: a present-but-empty field is different from a missing one.
bool hb1_find(const char *line, const char *key, const char **value, size_t *len);

// Copies KEY's value into out, cut to fit and always terminated. Returns false when the key is missing
// (out is then the empty string).
bool hb1_get(const char *line, const char *key, char *out, size_t out_size);

// Reads KEY as an unsigned decimal number. Returns false when missing, empty or not all digits.
bool hb1_get_u32(const char *line, const char *key, unsigned long *out);

// Makes text safe as a field value, in place: '|' becomes '/', CR and LF become spaces.
void hb1_sanitize(char *text);

#ifdef __cplusplus
}
#endif
