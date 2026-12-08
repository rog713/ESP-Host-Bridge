// The page layout and its receiver (hk_layout.h). The checks follow esp_host_bridge/layout.py step for step, in the
// same order, so both halves give the same code for the same text (contracts/hb1/vectors/layout.json).
#include "hk_layout.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hb1.h"
#include "hk_b64.h"

const char HK_LAYOUT_DEFAULT_TEXT[] =
    "HKL 1\n"
    "HOME 4 TL:vms:VMS TR:docker:DOCKER BL:info:RING BR:settings:SETTINGS_1\n"
    "RING INFO_1 INFO_2 INFO_3 INFO_4 INFO_5 INFO_8 INFO_7\n";

static const char *const ICONS[HK_ICON_COUNT] = {
    "play", "docker", "vms", "info", "settings", "gauge", "chart", "thermometer", "disk", "network", "server", "cpu",
    "memory", "clock", "tv", "database", "shield", "router", "web", "camera", "robot", "download", "puzzle", "games",
};
static const char *const REFS[HK_REF_COUNT] = {
    [HK_REF_NONE] = "", [HK_REF_INFO_1] = "INFO_1", [HK_REF_INFO_2] = "INFO_2", [HK_REF_INFO_3] = "INFO_3",
    [HK_REF_INFO_4] = "INFO_4", [HK_REF_INFO_5] = "INFO_5", [HK_REF_INFO_8] = "INFO_8", [HK_REF_INFO_7] = "INFO_7",
    [HK_REF_DOCKER] = "DOCKER", [HK_REF_VMS] = "VMS", [HK_REF_SETTINGS] = "SETTINGS_1", [HK_REF_RING] = "RING",
    [HK_REF_P1] = "P1", [HK_REF_P1 + 1] = "P2", [HK_REF_P1 + 2] = "P3", [HK_REF_P1 + 3] = "P4", [HK_REF_P1 + 4] = "P5",
    [HK_REF_P1 + 5] = "P6", [HK_REF_P1 + 6] = "P7", [HK_REF_P8] = "P8",
};
static const char *const METRICS[HK_LM_COUNT] = {"CPU", "MEM", "TEMP", "DISKT", "DISKPCT", "RX", "TX", "UP"};
static const char *const PLACES[HK_PLACE_COUNT] = {"TL", "TM", "TR", "BL", "BM", "BR"};
static const char *const CODES[] = {"", "VERSION", "FORMAT", "LIMIT", "REF", "RULE", "SIZE", "CRC", "ORDER", "STORE"};

const char *hk_layout_code_name(hk_layout_code_t code) {
    return (unsigned)code < sizeof(CODES) / sizeof(CODES[0]) ? CODES[code] : "FORMAT";
}
const char *hk_layout_icon_name(int icon) {
    return icon >= 0 && icon < HK_ICON_COUNT ? ICONS[icon] : "";
}
const char *hk_layout_ref_name(int ref) {
    return ref >= 0 && ref < HK_REF_COUNT ? REFS[ref] : "";
}
const char *hk_layout_metric_name(int metric) {
    return metric >= 0 && metric < HK_LM_COUNT ? METRICS[metric] : "";
}

// A token: a pointer and a length into the text (tokens are never terminated in place).
typedef struct {
    const char *s;
    size_t n;
} tok_t;

static bool tok_is(tok_t t, const char *word) {
    return strlen(word) == t.n && memcmp(t.s, word, t.n) == 0;
}

static int find(tok_t t, const char *const *names, int count) {
    for (int i = 0; i < count; i++) {
        if (names[i] != NULL && names[i][0] != '\0' && tok_is(t, names[i])) return i;
    }
    return -1;
}

// Splits t at sep into at most max parts. Returns the number of parts, or max + 1 when there are more.
static int split(tok_t t, char sep, tok_t *parts, int max) {
    int n = 0;
    size_t start = 0;
    for (size_t i = 0; i <= t.n; i++) {
        if (i == t.n || t.s[i] == sep) {
            if (n == max) return max + 1;
            parts[n].s = t.s + start;
            parts[n].n = i - start;
            n++;
            start = i + 1;
        }
    }
    return n;
}

static bool utf8_valid(const unsigned char *s, size_t n) {
    size_t i = 0;
    while (i < n) {
        const unsigned char c = s[i];
        int more;
        uint32_t cp;
        if (c < 0x80) {
            i++;
            continue;
        } else if ((c & 0xE0) == 0xC0) {
            more = 1;
            cp = c & 0x1F;
        } else if ((c & 0xF0) == 0xE0) {
            more = 2;
            cp = c & 0x0F;
        } else if ((c & 0xF8) == 0xF0) {
            more = 3;
            cp = c & 0x07;
        } else {
            return false;
        }
        if (i + (size_t)more >= n) return false;
        for (int k = 1; k <= more; k++) {
            if ((s[i + (size_t)k] & 0xC0) != 0x80) return false;
            cp = (cp << 6) | (s[i + (size_t)k] & 0x3F);
        }
        // Overlong forms, surrogates and values past U+10FFFF are not UTF-8.
        if ((more == 1 && cp < 0x80) || (more == 2 && cp < 0x800) || (more == 3 && cp < 0x10000) || cp > 0x10FFFF ||
            (cp >= 0xD800 && cp <= 0xDFFF))
            return false;
        i += (size_t)more + 1;
    }
    return true;
}

typedef struct {
    hk_layout_t *l;
    char *msg;
    size_t msg_size;
    int line;
    size_t name_bytes;   // all workload names, counted even past the pool's room
} parse_t;

static hk_layout_code_t fail(parse_t *p, hk_layout_code_t code, const char *what) {
    if (p->msg != NULL && p->msg_size > 0) {
        if (p->line > 0) snprintf(p->msg, p->msg_size, "line %d: %s", p->line, what);
        else snprintf(p->msg, p->msg_size, "%s", what);
    }
    return code;
}

static hk_layout_code_t fail_tok(parse_t *p, hk_layout_code_t code, const char *what, tok_t t) {
    char buf[64];
    snprintf(buf, sizeof(buf), "%s \"%.*s\"", what, (int)(t.n > 16 ? 16 : t.n), t.s);
    return fail(p, code, buf);
}

// Decodes a base64 token into out (out_size bytes) and checks it as text of at most max bytes: valid base64 and
// UTF-8, not empty, no control characters (the contract's FORMAT and LIMIT, in layout.py's order).
static hk_layout_code_t decode_text(parse_t *p, tok_t t, char *out, size_t out_size, size_t max, const char *what) {
    char buf[64];
    // Every 4 base64 characters are 3 bytes, less the padding.
    const size_t pad = t.n >= 2 && t.s[t.n - 1] == '=' ? (t.s[t.n - 2] == '=' ? 2 : 1) : 0;
    const size_t raw_len = t.n % 4 == 0 ? t.n / 4 * 3 - pad : 0;
    if (t.n == 0 || t.n % 4 != 0 || !hk_b64_decode_text(t.s, t.n, out, out_size)) {
        snprintf(buf, sizeof(buf), "%s: not base64 UTF-8", what);
        return fail(p, HK_LAYOUT_ERR_FORMAT, buf);
    }
    const size_t n = strlen(out);
    const bool cut = raw_len + 1 > out_size;
    if (!utf8_valid((const unsigned char *)out, n)) {
        snprintf(buf, sizeof(buf), "%s: not base64 UTF-8", what);
        return fail(p, HK_LAYOUT_ERR_FORMAT, buf);
    }
    if (raw_len == 0) {
        snprintf(buf, sizeof(buf), "%s: empty", what);
        return fail(p, HK_LAYOUT_ERR_FORMAT, buf);
    }
    if (raw_len > max) {
        snprintf(buf, sizeof(buf), "%s: over %u bytes", what, (unsigned)max);
        return fail(p, HK_LAYOUT_ERR_LIMIT, buf);
    }
    // Shorter than the bytes it encodes: a NUL inside (unless the text was cut for room).
    for (size_t i = 0; i <= n; i++) {
        const unsigned char c = (unsigned char)out[i];
        if (i == n ? (!cut && n != raw_len) : (c < 32 || c == 127)) {
            snprintf(buf, sizeof(buf), "%s: control character", what);
            return fail(p, HK_LAYOUT_ERR_FORMAT, buf);
        }
    }
    return HK_LAYOUT_OK;
}

static hk_layout_code_t parse_home(parse_t *p, const tok_t *t, int n) {
    hk_home_t *l = &p->l->homes[p->l->home_count++];
    // Four places round the hub on every HOME page (a six-place grid was dropped: too small on this display).
    if (n < 2 || !tok_is(t[0], "4")) return fail(p, HK_LAYOUT_ERR_FORMAT, "HOME needs a grid of 4 and tiles");
    l->grid = 4;
    if (n - 1 > 4) return fail(p, HK_LAYOUT_ERR_LIMIT, "more than 4 tiles");
    bool used[HK_PLACE_COUNT] = {false};
    for (int i = 1; i < n; i++) {
        tok_t parts[3];
        if (split(t[i], ':', parts, 3) != 3) return fail_tok(p, HK_LAYOUT_ERR_FORMAT, "tile is not place:icon:page", t[i]);
        const int place = find(parts[0], PLACES, HK_PLACE_COUNT);
        if (place < 0 || place == HK_PLACE_TM || place == HK_PLACE_BM)
            return fail_tok(p, HK_LAYOUT_ERR_REF, "no such place", parts[0]);
        if (used[place]) return fail_tok(p, HK_LAYOUT_ERR_FORMAT, "place used twice", parts[0]);
        used[place] = true;
        const int icon = find(parts[1], ICONS, HK_ICON_COUNT);
        if (icon < 0) return fail_tok(p, HK_LAYOUT_ERR_REF, "unknown icon", parts[1]);
        const int page = find(parts[2], REFS, HK_REF_COUNT);
        if (page <= HK_REF_NONE) return fail_tok(p, HK_LAYOUT_ERR_REF, "unknown page", parts[2]);
        l->tiles[l->tile_count++] = (hk_tile_t){(uint8_t)place, (uint8_t)icon, (uint8_t)page};
    }
    // In place order, as layout.py keeps them.
    for (int i = 1; i < l->tile_count; i++) {
        for (int j = i; j > 0 && l->tiles[j - 1].place > l->tiles[j].place; j--) {
            const hk_tile_t tmp = l->tiles[j];
            l->tiles[j] = l->tiles[j - 1];
            l->tiles[j - 1] = tmp;
        }
    }
    return HK_LAYOUT_OK;
}

static hk_layout_code_t parse_ring(parse_t *p, const tok_t *t, int n) {
    hk_layout_t *l = p->l;
    if (n == 0) return fail(p, HK_LAYOUT_ERR_FORMAT, "RING is empty");
    if (n > HK_LAYOUT_RING) return fail(p, HK_LAYOUT_ERR_LIMIT, "more than 10 ring pages");
    for (int i = 0; i < n; i++) {
        const int ref = find(t[i], REFS, HK_REF_COUNT);
        if (!HK_REF_IS_INFO(ref) && !HK_REF_IS_CUSTOM(ref)) return fail_tok(p, HK_LAYOUT_ERR_REF, "cannot be in the ring", t[i]);
        for (int k = 0; k < l->ring_count; k++) {
            if (l->ring[k] == ref) return fail_tok(p, HK_LAYOUT_ERR_FORMAT, "twice in the ring", t[i]);
        }
        l->ring[l->ring_count++] = (uint8_t)ref;
    }
    return HK_LAYOUT_OK;
}

static hk_layout_code_t parse_page(parse_t *p, const tok_t *t, int n, bool *seen) {
    hk_layout_t *l = p->l;
    if (n != 4) return fail(p, HK_LAYOUT_ERR_FORMAT, "PAGE needs id, kind, title and items");
    const int ref = find(t[0], REFS, HK_REF_COUNT);
    if (!HK_REF_IS_CUSTOM(ref)) return fail_tok(p, HK_LAYOUT_ERR_REF, "page id is not P1-P8", t[0]);
    const int kind = tok_is(t[1], "METRICS") ? HK_PAGE_METRICS
                     : tok_is(t[1], "DOCKER") ? HK_PAGE_DOCKER
                     : tok_is(t[1], "VMS")    ? HK_PAGE_VMS
                                              : -1;
    if (kind < 0) return fail_tok(p, HK_LAYOUT_ERR_REF, "unknown kind", t[1]);
    // The page is filled into a scratch copy, so a page given twice (refused after reading it, as layout.py does)
    // never overwrites the first.
    hk_lpage_t pg;
    memset(&pg, 0, sizeof(pg));
    pg.kind = (uint8_t)kind;
    char title[HK_LAYOUT_TITLE_MAX * 2 + 8];
    hk_layout_code_t code = decode_text(p, t[2], title, sizeof(title), HK_LAYOUT_TITLE_MAX, "title");
    if (code != HK_LAYOUT_OK) return code;
    memcpy(pg.title, title, strlen(title) + 1);

    tok_t items[HK_LAYOUT_NAMES + 1];
    const int count = split(t[3], ',', items, HK_LAYOUT_NAMES + 1);
    // An empty item anywhere in the list (counted only up to what split kept).
    for (int i = 0; i < count && i <= HK_LAYOUT_NAMES; i++) {
        if (items[i].n == 0) return fail(p, HK_LAYOUT_ERR_FORMAT, "an empty item");
    }
    if (count > HK_LAYOUT_NAMES) {
        // More items than any page holds; split stopped early, so look for an empty one in the rest.
        const char *rest = items[HK_LAYOUT_NAMES].s + items[HK_LAYOUT_NAMES].n;
        const char *end = t[3].s + t[3].n;
        for (const char *c = rest; c < end; c++) {
            if (*c == ',' && (c + 1 == end || c[1] == ',')) return fail(p, HK_LAYOUT_ERR_FORMAT, "an empty item");
        }
    }
    if (kind == HK_PAGE_METRICS) {
        if (count > HK_LAYOUT_METRICS) return fail(p, HK_LAYOUT_ERR_LIMIT, "more than 4 values");
        for (int i = 0; i < count; i++) {
            const int m = find(items[i], METRICS, HK_LM_COUNT);
            if (m < 0) return fail_tok(p, HK_LAYOUT_ERR_REF, "unknown value", items[i]);
            pg.metrics[i] = (uint8_t)m;
        }
        for (int i = 0; i < count; i++) {
            for (int k = 0; k < i; k++) {
                if (pg.metrics[k] == pg.metrics[i]) return fail(p, HK_LAYOUT_ERR_FORMAT, "a value given twice");
            }
        }
        pg.count = (uint8_t)count;
    } else {
        if (count > HK_LAYOUT_NAMES) return fail(p, HK_LAYOUT_ERR_LIMIT, "more than 16 names");
        char name[HK_LAYOUT_NAME_MAX * 2 + 8];
        for (int i = 0; i < count; i++) {
            code = decode_text(p, items[i], name, sizeof(name), HK_LAYOUT_NAME_MAX, "name");
            if (code != HK_LAYOUT_OK) return code;
            for (int k = 0; k < i; k++) {
                if (strcmp(&l->pool[pg.name_at[k]], name) == 0) return fail(p, HK_LAYOUT_ERR_FORMAT, "a name given twice");
            }
            const size_t len = strlen(name);
            p->name_bytes += len;
            if (l->pool_used + len + 1 > sizeof(l->pool)) {
                // No room: the layout is over the names limit, which the end of the parse reports.
                pg.name_at[i] = (uint16_t)(sizeof(l->pool) - 1);
            } else {
                memcpy(&l->pool[l->pool_used], name, len + 1);
                pg.name_at[i] = l->pool_used;
                l->pool_used = (uint16_t)(l->pool_used + len + 1);
            }
        }
        pg.count = (uint8_t)count;
    }
    const int slot = ref - HK_REF_P1;
    if (seen[slot]) return fail_tok(p, HK_LAYOUT_ERR_FORMAT, "page given twice", t[0]);
    seen[slot] = true;
    l->pages[slot] = pg;
    return HK_LAYOUT_OK;
}

hk_layout_code_t hk_layout_parse(const char *text, size_t len, hk_layout_t *out, char *msg, size_t msg_size) {
    parse_t p = {.l = out, .msg = msg, .msg_size = msg_size};
    if (msg != NULL && msg_size > 0) msg[0] = '\0';
    memset(out, 0, sizeof(*out));
    out->pool[sizeof(out->pool) - 1] = '\0';
    if (len > HK_LAYOUT_TEXT_MAX) return fail(&p, HK_LAYOUT_ERR_LIMIT, "over 8192 bytes");
    if (!utf8_valid((const unsigned char *)text, len)) return fail(&p, HK_LAYOUT_ERR_FORMAT, "not UTF-8");

    bool version_seen = false, ring_seen = false;
    bool seen[HK_LAYOUT_PAGES] = {false};
    size_t at = 0;
    int number = 0;
    while (at < len) {
        size_t end = at;
        while (end < len && text[end] != '\n') end++;
        number++;
        tok_t line = {text + at, end - at};
        at = end + 1;
        if (line.n > 0 && line.s[line.n - 1] == '\r') line.n--;
        if (line.n == 0) continue;
        if (!version_seen) {
            if (!tok_is(line, "HKL 1")) return fail(&p, HK_LAYOUT_ERR_VERSION, "first line is not \"HKL 1\"");
            version_seen = true;
            continue;
        }
        p.line = number;
        // At most 1 + 6 tiles on HOME, 1 + 10 on RING, 5 on PAGE; one more shows "too many".
        tok_t t[HK_LAYOUT_RING + 2];
        const int n = split(line, ' ', t, HK_LAYOUT_RING + 1);
        const int kept = n > HK_LAYOUT_RING + 1 ? HK_LAYOUT_RING + 1 : n;
        for (int i = 0; i < kept; i++) {
            if (t[i].n == 0) return fail(&p, HK_LAYOUT_ERR_FORMAT, "extra spaces");
        }
        if (n > kept) {
            // Past what split kept: look for a doubled or trailing space in the rest.
            const char *rest = t[kept - 1].s + t[kept - 1].n;
            const char *lend = line.s + line.n;
            for (const char *c = rest; c < lend; c++) {
                if (*c == ' ' && (c + 1 == lend || c[1] == ' ')) return fail(&p, HK_LAYOUT_ERR_FORMAT, "extra spaces");
            }
        }
        hk_layout_code_t code;
        if (tok_is(t[0], "HOME")) {
            if (out->home_count == HK_LAYOUT_HOMES) return fail(&p, HK_LAYOUT_ERR_LIMIT, "more than 4 HOME pages");
            if (n > HK_LAYOUT_TILES + 2) {
                // More tokens than any grid holds: the grid word still decides FORMAT before LIMIT.
                if (!tok_is(t[1], "4")) return fail(&p, HK_LAYOUT_ERR_FORMAT, "HOME needs a grid of 4 and tiles");
                return fail(&p, HK_LAYOUT_ERR_LIMIT, "too many tiles");
            }
            code = parse_home(&p, t + 1, n - 1);
        } else if (tok_is(t[0], "RING")) {
            if (ring_seen) return fail(&p, HK_LAYOUT_ERR_FORMAT, "a second RING line");
            ring_seen = true;
            if (n > HK_LAYOUT_RING + 1) return fail(&p, HK_LAYOUT_ERR_LIMIT, "more than 10 ring pages");
            code = parse_ring(&p, t + 1, n - 1);
        } else if (tok_is(t[0], "PAGE")) {
            if (n > 5) return fail(&p, HK_LAYOUT_ERR_FORMAT, "PAGE needs id, kind, title and items");
            code = parse_page(&p, t + 1, n - 1, seen);
        } else {
            code = fail_tok(&p, HK_LAYOUT_ERR_FORMAT, "unknown line", t[0]);
        }
        if (code != HK_LAYOUT_OK) return code;
    }
    p.line = 0;
    if (!version_seen) return fail(&p, HK_LAYOUT_ERR_VERSION, "first line is not \"HKL 1\"");
    if (out->home_count == 0) return fail(&p, HK_LAYOUT_ERR_FORMAT, "no HOME line");
    if (!ring_seen) return fail(&p, HK_LAYOUT_ERR_FORMAT, "no RING line");
    if (p.name_bytes > HK_LAYOUT_NAMES_BYTES) return fail(&p, HK_LAYOUT_ERR_LIMIT, "over 2048 bytes of names");
    char buf[64];
    bool settings = false;
    for (int h = 0; h < out->home_count; h++) {
        const hk_home_t *home = &out->homes[h];
        for (int i = 0; i < home->tile_count; i++) {
            const int page = home->tiles[i].page;
            if (HK_REF_IS_CUSTOM(page) && out->pages[page - HK_REF_P1].kind == HK_PAGE_UNUSED) {
                snprintf(buf, sizeof(buf), "tile %s opens %s, which the layout lacks", PLACES[home->tiles[i].place],
                         REFS[page]);
                return fail(&p, HK_LAYOUT_ERR_REF, buf);
            }
            if (page == HK_REF_SETTINGS) settings = true;
        }
    }
    for (int i = 0; i < out->ring_count; i++) {
        const int ref = out->ring[i];
        if (HK_REF_IS_INFO(ref)) continue;
        const hk_lpage_t *pg = &out->pages[ref - HK_REF_P1];
        if (pg->kind == HK_PAGE_UNUSED) {
            snprintf(buf, sizeof(buf), "ring page %s is not in the layout", REFS[ref]);
            return fail(&p, HK_LAYOUT_ERR_REF, buf);
        }
        if (pg->kind != HK_PAGE_METRICS) {
            snprintf(buf, sizeof(buf), "ring page %s is a workload list", REFS[ref]);
            return fail(&p, HK_LAYOUT_ERR_REF, buf);
        }
    }
    if (!settings) return fail(&p, HK_LAYOUT_ERR_RULE, "no tile opens Settings");
    return HK_LAYOUT_OK;
}

void hk_layout_default(hk_layout_t *out) {
    // The default text is checked by the host tests; parsing it cannot fail.
    if (hk_layout_parse(HK_LAYOUT_DEFAULT_TEXT, sizeof(HK_LAYOUT_DEFAULT_TEXT) - 1, out, NULL, 0) != HK_LAYOUT_OK) abort();
}

const char *hk_layout_page_name(const hk_layout_t *l, int slot, int i) {
    if (l == NULL || slot < 0 || slot >= HK_LAYOUT_PAGES) return NULL;
    const hk_lpage_t *pg = &l->pages[slot];
    if (pg->kind != HK_PAGE_DOCKER && pg->kind != HK_PAGE_VMS) return NULL;
    if (i < 0 || i >= pg->count) return NULL;
    return &l->pool[pg->name_at[i]];
}

hk_ref_t hk_layout_tile_at(const hk_layout_t *l, int home, hk_place_t place, int *icon) {
    if (l == NULL || home < 0 || home >= l->home_count) return HK_REF_NONE;
    const hk_home_t *h = &l->homes[home];
    for (int i = 0; i < h->tile_count; i++) {
        if (h->tiles[i].place == place) {
            if (icon != NULL) *icon = h->tiles[i].icon;
            return (hk_ref_t)h->tiles[i].page;
        }
    }
    return HK_REF_NONE;
}

uint32_t hk_layout_crc(uint32_t crc, const void *data, size_t len) {
    const uint8_t *b = data;
    crc = ~crc;
    for (size_t i = 0; i < len; i++) {
        crc ^= b[i];
        for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

// ---- Receiving T=LAYOUT ----------------------------------------------------------------------------------------------

void hk_layout_rx_init(hk_layout_rx_t *rx) {
    memset(rx, 0, sizeof(*rx));
}

size_t hk_layout_answer(uint32_t number, hk_layout_code_t code, const char *msg, char *out, size_t out_size) {
    int n;
    if (code == HK_LAYOUT_OK) {
        n = snprintf(out, out_size, "HB1|T=LAYOUT|OP=OK|N=%lu", (unsigned long)number);
    } else {
        char b64[HK_B64_LEN(96) + 1] = "";
        const size_t len = msg != NULL ? strnlen(msg, 96) : 0;
        if (len > 0) hk_b64_encode(msg, len, b64, sizeof(b64));
        n = snprintf(out, out_size, "HB1|T=LAYOUT|OP=ERR|N=%lu|CODE=%s|MSG=%s", (unsigned long)number,
                     hk_layout_code_name(code), b64);
    }
    return n > 0 && (size_t)n < out_size ? (size_t)n : 0;
}

static hk_lrx_result_t refuse(hk_layout_rx_t *rx, hk_layout_code_t code, const char *msg, char *answer, size_t size) {
    rx->active = false;
    hk_layout_answer(rx->number, code, msg, answer, size);
    return HK_LRX_ANSWER;
}

hk_lrx_result_t hk_layout_rx_line(hk_layout_rx_t *rx, const char *line, uint64_t now_ms, hk_layout_t *out,
                                  char *answer, size_t answer_size) {
    char type[12] = "";
    if (!hb1_is_frame(line) || !hb1_get(line, "T", type, sizeof(type)) || strcmp(type, "LAYOUT") != 0) return HK_LRX_NONE;
    char op[8] = "";
    hb1_get(line, "OP", op, sizeof(op));
    // An unfinished layout with no line for 15 s is dropped.
    if (rx->active && now_ms - rx->last_ms > HK_LAYOUT_RX_TIMEOUT_MS) rx->active = false;

    if (strcmp(op, "BEGIN") == 0) {
        unsigned long n = 0, size = 0;
        char crc_hex[12] = "";
        rx->active = false;
        rx->number = hb1_get_u32(line, "N", &n) ? (uint32_t)n : 0;
        if (!hb1_get_u32(line, "SIZE", &size) || !hb1_get(line, "CRC", crc_hex, sizeof(crc_hex)) || strlen(crc_hex) != 8 ||
            n == 0 || n > 2147483647UL)
            return refuse(rx, HK_LAYOUT_ERR_FORMAT, "BEGIN needs N, SIZE and CRC", answer, answer_size);
        if (size == 0 || size > HK_LAYOUT_TEXT_MAX) return refuse(rx, HK_LAYOUT_ERR_SIZE, "over 8192 bytes", answer, answer_size);
        rx->size = size;
        rx->crc = (uint32_t)strtoul(crc_hex, NULL, 16);
        rx->got = 0;
        rx->fault = HK_LAYOUT_OK;
        rx->last_ms = now_ms;
        rx->active = true;
        return HK_LRX_NONE;
    }
    if (strcmp(op, "DATA") == 0) {
        if (!rx->active) return HK_LRX_NONE;   // answered at END (ORDER)
        unsigned long off = 0;
        // D is up to 3200 characters: read it from the line in place rather than into a fixed buffer.
        const char *d = strstr(line, "|D=");
        if (!hb1_get_u32(line, "OFF", &off) || off != rx->got || d == NULL) {
            rx->active = false;
            rx->fault = HK_LAYOUT_ERR_ORDER;
            return HK_LRX_NONE;
        }
        d += 3;
        const size_t dn = strcspn(d, "|");
        // Decode into the text buffer directly: at most dn / 4 * 3 bytes.
        const size_t room = HK_LAYOUT_TEXT_MAX - rx->got;
        if (dn % 4 != 0 || dn / 4 * 3 > room + 2) {
            rx->active = false;
            rx->fault = HK_LAYOUT_ERR_SIZE;
            return HK_LRX_NONE;
        }
        char *tmp = &rx->text[rx->got];
        // hk_b64_decode_text writes a terminated string and cuts at a character boundary, which a chunk of raw bytes
        // must not be; decode by hand here.
        size_t w = 0;
        uint32_t acc = 0;
        int bits = 0;
        for (size_t i = 0; i < dn; i++) {
            const char c = d[i];
            int v;
            if (c >= 'A' && c <= 'Z') v = c - 'A';
            else if (c >= 'a' && c <= 'z') v = c - 'a' + 26;
            else if (c >= '0' && c <= '9') v = c - '0' + 52;
            else if (c == '+') v = 62;
            else if (c == '/') v = 63;
            else if (c == '=' && i >= dn - 2) break;
            else {
                rx->active = false;
                rx->fault = HK_LAYOUT_ERR_FORMAT;
                return HK_LRX_NONE;
            }
            acc = (acc << 6) | (uint32_t)v;
            bits += 6;
            if (bits >= 8) {
                bits -= 8;
                if (w >= room) {
                    rx->active = false;
                    rx->fault = HK_LAYOUT_ERR_SIZE;
                    return HK_LRX_NONE;
                }
                tmp[w++] = (char)((acc >> bits) & 0xFF);
            }
        }
        rx->got += w;
        rx->last_ms = now_ms;
        return HK_LRX_NONE;
    }
    if (strcmp(op, "END") == 0) {
        if (!rx->active) {
            const hk_layout_code_t fault = rx->fault != HK_LAYOUT_OK ? (hk_layout_code_t)rx->fault : HK_LAYOUT_ERR_ORDER;
            rx->fault = HK_LAYOUT_OK;
            return refuse(rx, fault,
                          fault == HK_LAYOUT_ERR_SIZE     ? "more bytes than SIZE"
                          : fault == HK_LAYOUT_ERR_FORMAT ? "DATA is not base64"
                                                          : "END without a whole layout",
                          answer, answer_size);
        }
        rx->active = false;
        if (rx->got != rx->size) return refuse(rx, HK_LAYOUT_ERR_SIZE, "a different number of bytes than SIZE", answer, answer_size);
        if (hk_layout_crc(0, rx->text, rx->got) != rx->crc) return refuse(rx, HK_LAYOUT_ERR_CRC, "CRC does not match", answer, answer_size);
        rx->text[rx->got] = '\0';
        char msg[96];
        const hk_layout_code_t code = hk_layout_parse(rx->text, rx->got, out, msg, sizeof(msg));
        if (code != HK_LAYOUT_OK) return refuse(rx, code, msg, answer, answer_size);
        out->number = rx->number;
        if (answer_size > 0) answer[0] = '\0';
        return HK_LRX_LAYOUT;
    }
    return HK_LRX_NONE;
}
