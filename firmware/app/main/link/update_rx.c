#include "update_rx.h"

#include <stdio.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_app_format.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_partition.h"
#include "esp_system.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "mbedtls/base64.h"
#include "mbedtls/sha256.h"

#include "hb1.h"
#include "hk_layout.h"
#include "link.h"

static const char *TAG = "update";

// DATA frames the host may have in flight (READY's WIN): what the USB receive buffer holds whole, less one for the
// line being read. More would overflow it, and the bytes lost would splice two lines into one.
#define UPDATE_WINDOW ((LINK_RX_BUFFER / HB1_RX_LINE_MAX) - 1)

// A transfer with no frame for this long is dropped, so a host that went away cannot hold the slot open.
#define STALL_TIMEOUT_US (15LL * 1000 * 1000)
// After DONE the reply gets this long to reach the host before the restart.
#define RESTART_DELAY_US (500LL * 1000)
// The app description sits right after the image header and the first segment header.
#define APP_DESC_OFFSET (sizeof(esp_image_header_t) + sizeof(esp_image_segment_header_t))

static struct {
    bool active;
    esp_ota_handle_t handle;
    const esp_partition_t *part;
    uint32_t size;
    uint32_t off;
    uint8_t sha_want[32];
    mbedtls_sha256_context sha;
    int64_t last_frame_us;
    int64_t restart_at_us;
    uint8_t buf[UPDATE_RX_CHUNK_MAX + 4];
} s;

static void reply_err(const char *code) {
    ESP_LOGW(TAG, "update refused: %s (at %lu of %lu)", code, (unsigned long)s.off, (unsigned long)s.size);
    link_send("HB1|T=UPD|OP=ERR|CODE=%s|OFF=%lu", code, (unsigned long)s.off);
}

static void drop_transfer(void) {
    if (!s.active) return;
    esp_ota_abort(s.handle);
    mbedtls_sha256_free(&s.sha);
    s.active = false;
}

static bool parse_sha(const char *line, uint8_t out[32]) {
    const char *hex = NULL;
    size_t len = 0;
    if (!hb1_find(line, "SHA", &hex, &len) || len != 64) return false;
    for (int i = 0; i < 32; i++) {
        unsigned int byte = 0;
        for (int j = 0; j < 2; j++) {
            const char c = hex[i * 2 + j];
            unsigned int nibble;
            if (c >= '0' && c <= '9') nibble = (unsigned int)(c - '0');
            else if (c >= 'a' && c <= 'f') nibble = (unsigned int)(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') nibble = (unsigned int)(c - 'A' + 10);
            else return false;
            byte = (byte << 4) | nibble;
        }
        out[i] = (uint8_t)byte;
    }
    return true;
}

static void sha_hex(const uint8_t sha[32], char out[65]) {
    for (int i = 0; i < 32; i++) snprintf(out + i * 2, 3, "%02x", sha[i]);
}

// Eight hex digits, nothing else (strtoul would take "0x", spaces and trailing junk).
static bool parse_crc(const char *line, uint32_t *out) {
    const char *hex = NULL;
    size_t len = 0;
    if (!hb1_find(line, "CRC", &hex, &len) || len != 8) return false;
    uint32_t v = 0;
    for (size_t i = 0; i < 8; i++) {
        const char c = hex[i];
        uint32_t nibble;
        if (c >= '0' && c <= '9') nibble = (uint32_t)(c - '0');
        else if (c >= 'a' && c <= 'f') nibble = (uint32_t)(c - 'a' + 10);
        else if (c >= 'A' && c <= 'F') nibble = (uint32_t)(c - 'A' + 10);
        else return false;
        v = (v << 4) | nibble;
    }
    *out = v;
    return true;
}

static void handle_begin(const char *line) {
    // An update just finished and the display restarts into it: BEGIN would rewrite the slot just made the boot image.
    if (s.restart_at_us != 0) {
        reply_err("BUSY");
        return;
    }
    drop_transfer();
    s.off = 0;
    s.size = 0;
    unsigned long size = 0;
    if (!hb1_get_u32(line, "SIZE", &size) || !parse_sha(line, s.sha_want)) {
        reply_err("ARGS");
        return;
    }
    s.part = esp_ota_get_next_update_partition(NULL);
    if (s.part == NULL) {
        reply_err("NOSLOT");
        return;
    }
    if (size < APP_DESC_OFFSET + sizeof(esp_app_desc_t) || size > s.part->size) {
        reply_err("SIZE");
        return;
    }
    // Sequential writes erase each flash block as the data reaches it, so BEGIN answers at once.
    const esp_err_t err = esp_ota_begin(s.part, OTA_WITH_SEQUENTIAL_WRITES, &s.handle);
    if (err == ESP_ERR_OTA_ROLLBACK_INVALID_STATE) {
        // The running image is still on trial: it must confirm itself (or roll back) before taking another.
        reply_err("PENDING");
        return;
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_ota_begin: %s", esp_err_to_name(err));
        reply_err("FLASH");
        return;
    }
    s.size = (uint32_t)size;
    mbedtls_sha256_init(&s.sha);
    mbedtls_sha256_starts(&s.sha, 0);
    s.active = true;
    s.last_frame_us = esp_timer_get_time();
    ESP_LOGI(TAG, "update begins: %lu bytes into %s", size, s.part->label);
    link_send("HB1|T=UPD|OP=READY|SLOT=%s|CHUNK=%d|OFF=0|WIN=%d", s.part->label, UPDATE_RX_CHUNK_MAX,
              UPDATE_WINDOW > 1 ? UPDATE_WINDOW : 1);
}

// The image must be this firmware (same project name), not just any app built for this chip.
static bool first_chunk_is_ours(const uint8_t *data, size_t len) {
    if (len < APP_DESC_OFFSET + sizeof(esp_app_desc_t)) return false;
    esp_app_desc_t desc;
    memcpy(&desc, data + APP_DESC_OFFSET, sizeof(desc));
    if (desc.magic_word != ESP_APP_DESC_MAGIC_WORD) return false;
    const esp_app_desc_t *mine = esp_app_get_description();
    return strncmp(desc.project_name, mine->project_name, sizeof(desc.project_name)) == 0;
}

// The answer to a DATA frame: the next offset wanted, and (FOR) the offset of the frame it answers, so a host with
// several frames in flight knows which one each answer is for. A frame whose OFF does not read is answered without FOR.
static void ack(const char *line) {
    unsigned long off = 0;
    if (hb1_get_u32(line, "OFF", &off)) {
        link_send("HB1|T=UPD|OP=ACK|OFF=%lu|FOR=%lu", (unsigned long)s.off, off);
    } else {
        link_send("HB1|T=UPD|OP=ACK|OFF=%lu", (unsigned long)s.off);
    }
}

static void handle_data(const char *line) {
    if (s.restart_at_us != 0) {
        reply_err("BUSY");
        return;
    }
    if (!s.active) {
        reply_err("IDLE");
        return;
    }
    s.last_frame_us = esp_timer_get_time();
    unsigned long off = 0;
    const char *b64 = NULL;
    size_t b64_len = 0;
    size_t n = 0;
    // A frame that is damaged, repeated or out of order is answered with the offset still wanted,
    // and the host sends from there again.
    // Every chunk but the last is exactly CHUNK bytes and carries the CRC of its bytes: a chunk that does not match
    // (a line damaged or spliced on the way, possibly losing its CRC field) is refused like any other bad frame.
    const uint32_t want = s.size - s.off < UPDATE_RX_CHUNK_MAX ? s.size - s.off : UPDATE_RX_CHUNK_MAX;
    uint32_t crc = 0;
    if (!hb1_get_u32(line, "OFF", &off) || off != s.off || !hb1_find(line, "D", &b64, &b64_len) ||
        mbedtls_base64_decode(s.buf, sizeof(s.buf), &n, (const unsigned char *)b64, b64_len) != 0 || n != want ||
        !parse_crc(line, &crc) || crc != hk_layout_crc(0, s.buf, n)) {
        // Past the end of the image is not a damaged line: say so, so the host stops rather than retries.
        if (s.off >= s.size && off >= s.size) {
            drop_transfer();
            reply_err("RANGE");
            return;
        }
        ack(line);
        return;
    }
    if (s.off == 0 && !first_chunk_is_ours(s.buf, n)) {
        drop_transfer();
        reply_err("PROJECT");
        return;
    }
    const esp_err_t err = esp_ota_write(s.handle, s.buf, n);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_ota_write: %s", esp_err_to_name(err));
        drop_transfer();
        reply_err("FLASH");
        return;
    }
    mbedtls_sha256_update(&s.sha, s.buf, n);
    s.off += (uint32_t)n;
    ack(line);
}

// Hashes what is now in the slot, so the check covers the flash itself and not only what arrived.
static bool slot_matches(const esp_partition_t *part, uint32_t size, const uint8_t want[32]) {
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    mbedtls_sha256_starts(&ctx, 0);
    bool ok = true;
    for (uint32_t off = 0; off < size && ok;) {
        const size_t n = size - off < sizeof(s.buf) ? size - off : sizeof(s.buf);
        ok = esp_partition_read(part, off, s.buf, n) == ESP_OK;
        if (ok) mbedtls_sha256_update(&ctx, s.buf, n);
        off += (uint32_t)n;
        // Runs on the link's receive task, which the task watchdog watches: fed between blocks so even a full slot
        // read back can never reach the timeout.
        esp_task_wdt_reset();
    }
    uint8_t got[32];
    mbedtls_sha256_finish(&ctx, got);
    mbedtls_sha256_free(&ctx);
    return ok && memcmp(got, want, sizeof(got)) == 0;
}

static void handle_end(void) {
    if (s.restart_at_us != 0) {
        reply_err("BUSY");
        return;
    }
    if (!s.active) {
        reply_err("IDLE");
        return;
    }
    if (s.off != s.size) {
        drop_transfer();
        reply_err("SHORT");
        return;
    }
    const int64_t started = esp_timer_get_time();
    uint8_t got[32];
    mbedtls_sha256_finish(&s.sha, got);
    mbedtls_sha256_free(&s.sha);
    s.active = false;
    if (memcmp(got, s.sha_want, sizeof(got)) != 0) {
        esp_ota_abort(s.handle);
        reply_err("SHA");
        return;
    }
    // esp_ota_end checks the image itself: header, chip and the image's own checksum and hash.
    esp_err_t err = esp_ota_end(s.handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_ota_end: %s", esp_err_to_name(err));
        reply_err("IMAGE");
        return;
    }
    esp_task_wdt_reset();
    if (!slot_matches(s.part, s.size, s.sha_want)) {
        reply_err("VERIFY");
        return;
    }
    err = esp_ota_set_boot_partition(s.part);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_ota_set_boot_partition: %s", esp_err_to_name(err));
        reply_err("BOOT");
        return;
    }
    char hex[65];
    sha_hex(got, hex);
    // The check's time goes to the log, so the bench shows how far it stays from the task watchdog's 10 s.
    ESP_LOGI(TAG, "update written and verified in %s (checks took %lld ms); restarting into it", s.part->label,
             (long long)((esp_timer_get_time() - started) / 1000));
    link_send("HB1|T=UPD|OP=DONE|SLOT=%s|SHA=%s", s.part->label, hex);
    s.restart_at_us = esp_timer_get_time() + RESTART_DELAY_US;
}

void update_rx_handle(const char *line) {
    char op[12];
    hb1_get(line, "OP", op, sizeof(op));
    if (strcmp(op, "BEGIN") == 0) {
        handle_begin(line);
    } else if (strcmp(op, "DATA") == 0) {
        handle_data(line);
    } else if (strcmp(op, "END") == 0) {
        handle_end();
    } else if (strcmp(op, "ABORT") == 0) {
        drop_transfer();
        link_send("HB1|T=UPD|OP=ABORTED");
    } else {
        reply_err("OP");
    }
}

void update_rx_tick(void) {
    const int64_t now = esp_timer_get_time();
    if (s.active && now - s.last_frame_us > STALL_TIMEOUT_US) {
        drop_transfer();
        reply_err("TIMEOUT");
    }
    if (s.restart_at_us != 0 && now >= s.restart_at_us) {
        esp_restart();
    }
}

int update_rx_progress(void) {
    if (s.restart_at_us != 0) return 100;
    if (!s.active || s.size == 0) return -1;
    return (int)(((uint64_t)s.off * 100U) / s.size);
}
