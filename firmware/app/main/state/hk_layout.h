// The display's page layout (contracts/hb1/README.md, "Layouts"): HOME's tiles, the info ring and up to eight pages of
// the owner's own, read and checked from the layout text, and the receiver for the T=LAYOUT frames that carry it.
// Plain C: the same code runs on the display, in the Mac tests and in the browser panel. Host Bridge's half is
// esp_host_bridge/layout.py; both run contracts/hb1/vectors/layout.json.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HK_LAYOUT_TEXT_MAX 8192
#define HK_LAYOUT_HOMES 4          // HOME pages
#define HK_LAYOUT_TILES 4          // tiles on one HOME page: the four places round the hub
#define HK_LAYOUT_RING 10
#define HK_LAYOUT_PAGES 8
#define HK_LAYOUT_METRICS 4
#define HK_LAYOUT_NAMES 16
#define HK_LAYOUT_NAME_MAX 127      // bytes
#define HK_LAYOUT_NAMES_BYTES 2048  // all workload names together, without terminators
#define HK_LAYOUT_TITLE_MAX 32      // bytes
#define HK_LAYOUT_DATA_CHUNK 2400   // bytes of text a DATA line carries at most
#define HK_LAYOUT_RX_TIMEOUT_MS 15000ULL

// Pages a layout names. INFO_* are in the default ring order; P1-P8 are the layout's own pages; RING is a tile's
// "first page of the ring".
typedef enum {
    HK_REF_NONE = 0,
    HK_REF_INFO_1,   // Network
    HK_REF_INFO_2,   // System
    HK_REF_INFO_3,   // CPU temperature
    HK_REF_INFO_4,   // disk temperature
    HK_REF_INFO_5,   // disk usage
    HK_REF_INFO_8,   // Host
    HK_REF_INFO_7,   // Uptime
    HK_REF_DOCKER,
    HK_REF_VMS,
    HK_REF_SETTINGS,
    HK_REF_RING,
    HK_REF_P1,
    HK_REF_P8 = HK_REF_P1 + HK_LAYOUT_PAGES - 1,
    HK_REF_COUNT,
} hk_ref_t;

#define HK_REF_IS_INFO(r) ((r) >= HK_REF_INFO_1 && (r) <= HK_REF_INFO_7)
#define HK_REF_IS_CUSTOM(r) ((r) >= HK_REF_P1 && (r) <= HK_REF_P8)

// Places on HOME: TL, TR, BL, BR. TM and BM (the dropped six-place grid's) are refused.
typedef enum { HK_PLACE_TL = 0, HK_PLACE_TM, HK_PLACE_TR, HK_PLACE_BL, HK_PLACE_BM, HK_PLACE_BR, HK_PLACE_COUNT } hk_place_t;

// Icons, in the contract's order (index into hk_layout_icon_name).
#define HK_ICON_COUNT 24
typedef enum { HK_ICON_PLAY = 0, HK_ICON_DOCKER, HK_ICON_VMS, HK_ICON_INFO, HK_ICON_SETTINGS } hk_icon_first_t;

typedef enum {
    HK_LM_CPU = 0, HK_LM_MEM, HK_LM_TEMP, HK_LM_DISKT, HK_LM_DISKPCT, HK_LM_RX, HK_LM_TX, HK_LM_UP, HK_LM_COUNT,
} hk_lmetric_t;

typedef enum { HK_PAGE_UNUSED = 0, HK_PAGE_METRICS, HK_PAGE_DOCKER, HK_PAGE_VMS } hk_page_kind_t;

typedef struct {
    uint8_t place;   // hk_place_t
    uint8_t icon;    // 0 .. HK_ICON_COUNT-1
    uint8_t page;    // hk_ref_t
} hk_tile_t;

typedef struct {
    uint8_t kind;                          // hk_page_kind_t; UNUSED when the layout has no such page
    char title[HK_LAYOUT_TITLE_MAX + 1];
    uint8_t count;                         // metrics or names
    uint8_t metrics[HK_LAYOUT_METRICS];    // hk_lmetric_t, in order
    uint16_t name_at[HK_LAYOUT_NAMES];     // offsets of the names in the layout's pool
} hk_lpage_t;

// One HOME page.
typedef struct {
    uint8_t grid;                          // always 4
    uint8_t tile_count;
    hk_tile_t tiles[HK_LAYOUT_TILES];      // in place order
} hk_home_t;

typedef struct {
    uint32_t number;                       // Host Bridge's number for it; 0 for the built-in default
    uint8_t home_count;                    // 1 .. HK_LAYOUT_HOMES
    hk_home_t homes[HK_LAYOUT_HOMES];      // in swipe order; the first is the one the display starts on
    uint8_t ring_count;
    uint8_t ring[HK_LAYOUT_RING];          // hk_ref_t, in swipe order
    hk_lpage_t pages[HK_LAYOUT_PAGES];     // P1 .. P8
    uint16_t pool_used;
    char pool[HK_LAYOUT_NAMES_BYTES + HK_LAYOUT_NAMES * HK_LAYOUT_PAGES];
} hk_layout_t;

typedef enum {
    HK_LAYOUT_OK = 0,
    HK_LAYOUT_ERR_VERSION,
    HK_LAYOUT_ERR_FORMAT,
    HK_LAYOUT_ERR_LIMIT,
    HK_LAYOUT_ERR_REF,
    HK_LAYOUT_ERR_RULE,
    HK_LAYOUT_ERR_SIZE,
    HK_LAYOUT_ERR_CRC,
    HK_LAYOUT_ERR_ORDER,
    HK_LAYOUT_ERR_STORE,
} hk_layout_code_t;

extern const char HK_LAYOUT_DEFAULT_TEXT[];

// Reads and checks a layout (len bytes, no terminator needed). On HK_LAYOUT_OK *out holds it (number 0); otherwise
// msg says where ("line 2: unknown icon"), and *out is undefined.
hk_layout_code_t hk_layout_parse(const char *text, size_t len, hk_layout_t *out, char *msg, size_t msg_size);

// The built-in default (today's pages).
void hk_layout_default(hk_layout_t *out);

// The contract's name for a code ("REF"), "" for OK.
const char *hk_layout_code_name(hk_layout_code_t code);
// The contract's name of an icon ("play"), a page ("INFO_1", "P3", "RING") or a metric key ("CPU").
const char *hk_layout_icon_name(int icon);
const char *hk_layout_ref_name(int ref);
const char *hk_layout_metric_name(int metric);

// The i-th name of a workload list page (0-based slot of P1-P8), or NULL.
const char *hk_layout_page_name(const hk_layout_t *l, int slot, int i);

// The page a tile at place on HOME page home (0-based) opens, HK_REF_NONE for an empty place.
hk_ref_t hk_layout_tile_at(const hk_layout_t *l, int home, hk_place_t place, int *icon);

// CRC-32 as zlib's crc32, carried across calls (start with 0).
uint32_t hk_layout_crc(uint32_t crc, const void *data, size_t len);

// ---- Receiving T=LAYOUT ----------------------------------------------------------------------------------------------

typedef struct {
    bool active;              // a BEGIN arrived and the layout is not finished
    uint32_t number;          // N of the layout being received, or of the last one answered
    size_t size, got;
    uint32_t crc;
    uint64_t last_ms;
    uint8_t fault;            // why the last layout stopped early (an hk_layout_code_t), answered at its END
    char text[HK_LAYOUT_TEXT_MAX + 1];
} hk_layout_rx_t;

typedef enum {
    HK_LRX_NONE = 0,   // nothing to say (a BEGIN or DATA taken, or not a LAYOUT frame)
    HK_LRX_ANSWER,     // send answer: the layout was refused
    HK_LRX_LAYOUT,     // a good layout is in *out (number set) and its text in rx->text (rx->size bytes): save it,
                       // draw it, then answer with hk_layout_answer(OK) or STORE
} hk_lrx_result_t;

void hk_layout_rx_init(hk_layout_rx_t *rx);

// Takes one HB1 line. Lines that are not T=LAYOUT from the host return HK_LRX_NONE.
hk_lrx_result_t hk_layout_rx_line(hk_layout_rx_t *rx, const char *line, uint64_t now_ms, hk_layout_t *out,
                                  char *answer, size_t answer_size);

// The display's answer: OP=OK|N=n for HK_LAYOUT_OK, else OP=ERR|N|CODE|MSG (msg may be NULL).
size_t hk_layout_answer(uint32_t number, hk_layout_code_t code, const char *msg, char *out, size_t out_size);

#ifdef __cplusplus
}
#endif
