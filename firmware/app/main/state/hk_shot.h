// Screenshots (contracts/hb1/README.md, "Screenshots"): the copy of a drawn screen and the SHOT lines that carry it to
// the host. Plain C with no ESP-IDF calls, so the Mac tests check it against the contract vectors; the display's
// link/shot_tx.c takes the copy and sends the lines.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HK_SHOT_CHUNK_MAX 2700   // coded bytes per DATA line, before base64
// The longest SHOT line, with room for its newline and terminator: the DATA head and 3600 base64 characters.
#define HK_SHOT_LINE_MAX 3700
// One row's worst coding: a header byte for every 128 pixels, and every pixel as it is.
#define HK_SHOT_ROW_MAX(w) ((size_t)(w) * 2 + ((size_t)(w) + 127) / 128)

// Copies one drawn area (x1..x2, y1..y2 inclusive, its pixels row after row) into a whole-screen copy frame_w wide.
// Parts outside the frame are left out. Returns the number of pixels copied.
uint32_t hk_shot_copy_area(uint16_t *frame, int frame_w, int frame_h, int x1, int y1, int x2, int y2,
                           const uint16_t *src);

// One row in RLE16, coded greedily as the contract says. Returns the bytes written, 0 when out is too small
// (HK_SHOT_ROW_MAX(w) is always enough).
size_t hk_shot_encode_row(const uint16_t *px, int w, uint8_t *out, size_t out_size);

// CRC-32 as zlib computes it, over the pixels as 2 bytes each, little-endian. crc is 0 to start, or the CRC so far.
uint32_t hk_shot_crc(uint32_t crc, const uint16_t *px, size_t count);

// The lines, without newline, into out (terminated). Each returns the length, 0 when out is too small.
size_t hk_shot_begin_line(uint32_t id, int w, int h, const char *page, const char *layers, char *out, size_t out_size);
size_t hk_shot_end_line(uint32_t id, uint32_t crc, uint32_t ms, char *out, size_t out_size);
size_t hk_shot_err_line(uint32_t id, const char *code, char *out, size_t out_size);

// The next DATA line: whole rows from *y on, as many as fit in chunk_max coded bytes (at least one). Advances *y past
// them. scratch holds chunk_max bytes (and at least one row's worst coding). Returns the line's length, 0 when *y is
// already past the last row or a buffer is too small.
size_t hk_shot_data_line(const uint16_t *frame, int w, int h, int *y, uint32_t id, size_t chunk_max, uint8_t *scratch,
                         size_t scratch_size, char *out, size_t out_size);

// The request: T=SHOT with OP=GET.
bool hk_shot_is_request(const char *line);

#ifdef __cplusplus
}
#endif
