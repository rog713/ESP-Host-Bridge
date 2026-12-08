#include "hk_shot.h"

#include <stdio.h>
#include <string.h>

#include "hb1.h"
#include "hk_b64.h"

uint32_t hk_shot_copy_area(uint16_t *frame, int frame_w, int frame_h, int x1, int y1, int x2, int y2,
                           const uint16_t *src) {
    if (frame == NULL || src == NULL || x2 < x1 || y2 < y1) return 0;
    const int w = x2 - x1 + 1;
    const int cx1 = x1 < 0 ? 0 : x1;
    const int cx2 = x2 >= frame_w ? frame_w - 1 : x2;
    uint32_t copied = 0;
    if (cx2 < cx1) return 0;
    for (int y = y1 < 0 ? 0 : y1; y <= y2 && y < frame_h; y++) {
        memcpy(&frame[(size_t)y * frame_w + cx1], &src[(size_t)(y - y1) * w + (cx1 - x1)], (size_t)(cx2 - cx1 + 1) * 2);
        copied += (uint32_t)(cx2 - cx1 + 1);
    }
    return copied;
}

static size_t put_px(uint8_t *out, size_t at, uint16_t px) {
    out[at] = (uint8_t)(px & 0xFF);
    out[at + 1] = (uint8_t)(px >> 8);
    return at + 2;
}

size_t hk_shot_encode_row(const uint16_t *px, int w, uint8_t *out, size_t out_size) {
    size_t n = 0;
    int lit_start = 0, lit_len = 0;   // pixels gathered as they are, not yet written
    int i = 0;
    // Writes the gathered pixels as packets of at most 128.
#define FLUSH_LITERAL()                                                                 \
    do {                                                                                \
        while (lit_len > 0) {                                                           \
            const int part = lit_len > 128 ? 128 : lit_len;                             \
            if (n + 1 + (size_t)part * 2 > out_size) return 0;                          \
            out[n++] = (uint8_t)(part - 1);                                             \
            for (int k = 0; k < part; k++) n = put_px(out, n, px[lit_start + k]);       \
            lit_start += part;                                                          \
            lit_len -= part;                                                            \
        }                                                                               \
    } while (0)
    while (i < w) {
        int run = 1;
        while (i + run < w && run < 129 && px[i + run] == px[i]) run++;
        if (run >= 2) {
            FLUSH_LITERAL();
            if (n + 3 > out_size) return 0;
            out[n++] = (uint8_t)(run + 126);
            n = put_px(out, n, px[i]);
            i += run;
            lit_start = i;
        } else {
            if (lit_len == 0) lit_start = i;
            lit_len++;
            i++;
            if (lit_len == 128) FLUSH_LITERAL();
        }
    }
    FLUSH_LITERAL();
#undef FLUSH_LITERAL
    return n;
}

uint32_t hk_shot_crc(uint32_t crc, const uint16_t *px, size_t count) {
    crc = ~crc;
    for (size_t i = 0; i < count; i++) {
        const uint8_t bytes[2] = {(uint8_t)(px[i] & 0xFF), (uint8_t)(px[i] >> 8)};
        for (int b = 0; b < 2; b++) {
            crc ^= bytes[b];
            for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
        }
    }
    return ~crc;
}

static size_t fit(int n, size_t out_size) {
    return n > 0 && (size_t)n < out_size ? (size_t)n : 0;
}

size_t hk_shot_begin_line(uint32_t id, int w, int h, const char *page, const char *layers, char *out, size_t out_size) {
    return fit(snprintf(out, out_size, "HB1|T=SHOT|OP=BEGIN|ID=%lu|W=%d|H=%d|FMT=RGB565LE|ENC=RLE16|PAGE=%s|LAYERS=%s",
                        (unsigned long)id, w, h, page != NULL ? page : "", layers != NULL ? layers : ""),
               out_size);
}

size_t hk_shot_end_line(uint32_t id, uint32_t crc, uint32_t ms, char *out, size_t out_size) {
    return fit(snprintf(out, out_size, "HB1|T=SHOT|OP=END|ID=%lu|CRC=%08lx|MS=%lu", (unsigned long)id,
                        (unsigned long)crc, (unsigned long)ms),
               out_size);
}

size_t hk_shot_err_line(uint32_t id, const char *code, char *out, size_t out_size) {
    return fit(snprintf(out, out_size, "HB1|T=SHOT|OP=ERR|ID=%lu|CODE=%s", (unsigned long)id, code), out_size);
}

size_t hk_shot_data_line(const uint16_t *frame, int w, int h, int *y, uint32_t id, size_t chunk_max, uint8_t *scratch,
                         size_t scratch_size, char *out, size_t out_size) {
    if (frame == NULL || y == NULL || *y < 0 || *y >= h || w <= 0) return 0;
    if (chunk_max > scratch_size) chunk_max = scratch_size;
    const int first = *y;
    size_t used = 0;
    int row = first;
    while (row < h) {
        // Each row is coded into the free part of scratch; it is kept only if it fits within chunk_max.
        const size_t n = hk_shot_encode_row(&frame[(size_t)row * w], w, scratch + used, scratch_size - used);
        if (n == 0 || used + n > chunk_max) {
            if (row == first) return 0;   // not even one row fits
            break;
        }
        used += n;
        row++;
    }
    const int head = snprintf(out, out_size, "HB1|T=SHOT|OP=DATA|ID=%lu|Y=%d|N=%d|D=", (unsigned long)id, first,
                              row - first);
    if (head <= 0 || (size_t)head >= out_size) return 0;
    if (!hk_b64_encode(scratch, used, out + head, out_size - (size_t)head)) return 0;
    *y = row;
    return (size_t)head + HK_B64_LEN(used);
}

bool hk_shot_is_request(const char *line) {
    char type[8], op[8];
    if (line == NULL || !hb1_is_frame(line)) return false;
    hb1_get(line, "T", type, sizeof(type));
    hb1_get(line, "OP", op, sizeof(op));
    return strcmp(type, "SHOT") == 0 && strcmp(op, "GET") == 0;
}
