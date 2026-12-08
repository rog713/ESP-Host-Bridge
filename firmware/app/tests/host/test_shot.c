// Screenshots (state/hk_shot.c) against the contract vectors (contracts/hb1/vectors/shot.json): the RLE16 coding of
// rows, whole pictures as SHOT lines, the CRC, the area copy the display's flush uses, and the line length limit.
#include <stdlib.h>

#include "hk_shot.h"
#include "hk_test.h"
#include "hk_vectors.h"

static void test_rle_rows(void) {
    for (int i = 0; i < HK_VEC_SHOT_RLE_COUNT; i++) {
        const hk_vec_shot_rle_t *v = &HK_VEC_SHOT_RLE[i];
        uint8_t out[1024];
        const size_t n = hk_shot_encode_row(v->px, v->n, out, sizeof(out));
        CHECK_INT(n, v->ncoded);
        if (n != (size_t)v->ncoded || memcmp(out, v->coded, n) != 0) fprintf(stderr, "  rle case %s\n", v->name);
        CHECK(n == (size_t)v->ncoded && memcmp(out, v->coded, n) == 0);
        // Too small an output: refused, never cut.
        CHECK_INT(hk_shot_encode_row(v->px, v->n, out, (size_t)v->ncoded - 1), 0);
        CHECK(HK_SHOT_ROW_MAX(v->n) >= (size_t)v->ncoded);
    }
}

static void test_images(void) {
    for (int i = 0; i < HK_VEC_SHOT_IMG_COUNT; i++) {
        const hk_vec_shot_img_t *v = &HK_VEC_SHOT_IMG[i];
        char line[HK_SHOT_LINE_MAX];
        uint8_t scratch[HK_SHOT_CHUNK_MAX];
        int at = 0;
        CHECK(hk_shot_begin_line(v->id, v->w, v->h, v->page, v->layers, line, sizeof(line)) > 0);
        CHECK_STR(line, v->lines[at++]);
        int y = 0;
        while (y < v->h) {
            const int before = y;
            const size_t n = hk_shot_data_line(v->px, v->w, v->h, &y, v->id, (size_t)v->chunk_max, scratch,
                                               sizeof(scratch), line, sizeof(line));
            CHECK(n > 0 && y > before);
            if (n == 0 || y <= before || at >= v->nlines - 1) break;
            CHECK_INT(n, strlen(line));
            CHECK_STR(line, v->lines[at++]);
        }
        const uint32_t crc = hk_shot_crc(0, v->px, (size_t)v->w * v->h);
        CHECK_INT(crc, v->crc);
        CHECK(hk_shot_end_line(v->id, crc, v->ms, line, sizeof(line)) > 0);
        CHECK_STR(line, v->lines[at++]);
        CHECK_INT(at, v->nlines);
        // Past the last row there is no line.
        CHECK_INT(hk_shot_data_line(v->px, v->w, v->h, &y, v->id, 2700, scratch, sizeof(scratch), line, sizeof(line)), 0);
    }
}

static void test_crc_in_parts(void) {
    // A CRC carried across two calls equals one call; "12345678" as four little-endian pixels gives zlib's CRC-32.
    const uint16_t px[] = {1, 2, 3, 0xFFFF, 0x8000, 7};
    CHECK_INT(hk_shot_crc(hk_shot_crc(0, px, 2), px + 2, 4), hk_shot_crc(0, px, 6));
    const uint16_t text[] = {0x3231, 0x3433, 0x3635, 0x3837};   // "12345678"
    CHECK_INT(hk_shot_crc(0, text, 4), 0x9ae0daafu);
}

static void test_copy_area(void) {
    uint16_t frame[8 * 4];
    memset(frame, 0, sizeof(frame));
    const uint16_t strip[] = {1, 2, 3, 4, 5, 6};   // 3 wide, 2 tall
    CHECK_INT(hk_shot_copy_area(frame, 8, 4, 2, 1, 4, 2, strip), 6);
    CHECK_INT(frame[1 * 8 + 2], 1);
    CHECK_INT(frame[1 * 8 + 4], 3);
    CHECK_INT(frame[2 * 8 + 3], 5);
    CHECK_INT(frame[0], 0);
    // Partly outside: only the inside is copied.
    CHECK_INT(hk_shot_copy_area(frame, 8, 4, 6, 3, 8, 4, strip), 2);
    CHECK_INT(frame[3 * 8 + 7], 2);
}

static void test_full_screen_limits(void) {
    // The worst picture for the coder (no two neighbours equal) still fits every line under HK_SHOT_LINE_MAX.
    const int w = 456, h = 280;
    uint16_t *frame = malloc((size_t)w * h * 2);
    for (int y = 0; y < h; y++)
        for (int x = 0; x < w; x++) frame[y * w + x] = (uint16_t)(x * 7 + y * 13 + (x * y) % 5);
    uint8_t scratch[HK_SHOT_CHUNK_MAX];
    char line[HK_SHOT_LINE_MAX];
    int y = 0, lines = 0;
    size_t longest = 0;
    while (y < h) {
        const size_t n = hk_shot_data_line(frame, w, h, &y, 4294967295u, HK_SHOT_CHUNK_MAX, scratch, sizeof(scratch),
                                           line, sizeof(line));
        CHECK(n > 0);
        if (n == 0) break;
        if (n > longest) longest = n;
        lines++;
    }
    CHECK(longest + 2 <= HK_SHOT_LINE_MAX);
    CHECK(longest < 3700);
    CHECK(lines > 50);
    char begin[160];
    CHECK(hk_shot_begin_line(4294967295u, w, h, "SETTINGS_2", "BOOT,SAVER,DARK,OFFLINE,CARD,TOAST,UPDATE", begin,
                             sizeof(begin)) > 0);
    free(frame);
}

static void test_request(void) {
    CHECK(hk_shot_is_request(HK_VEC_SHOT_GET));
    CHECK(!hk_shot_is_request("HB1|T=SHOT|OP=BEGIN|ID=1"));
    CHECK(!hk_shot_is_request("HB1|T=SHOTX|OP=GET"));
    CHECK(!hk_shot_is_request("T=SHOT|OP=GET"));
}

int main(void) {
    RUN(test_rle_rows);
    RUN(test_images);
    RUN(test_crc_in_parts);
    RUN(test_copy_area);
    RUN(test_full_screen_limits);
    RUN(test_request);
    return hk_test_finish("test_shot");
}
