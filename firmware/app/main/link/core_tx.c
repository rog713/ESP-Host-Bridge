#include "core_tx.h"

#include <stdio.h>
#include <string.h>
#include <strings.h>

#include "esp_core_dump.h"
#include "esp_flash.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_task_wdt.h"
#include "mbedtls/base64.h"
#include "mbedtls/sha256.h"

#include "hb1.h"
#include "link.h"
#include "update_rx.h"

static const char *TAG = "core";

#define CHUNK 2700   // bytes a DATA line carries at most, before base64
#define ERASE_BLOCK (64 * 1024)

static bool s_present;
#define LINE_HEAD "HB1|T=CORE|OP=DATA|OFF=%u|D="

static uint8_t s_buf[CHUNK];
// A whole DATA line: link_send cuts lines at about 500 bytes, so these go out through link_send_line.
static char s_line[64 + ((CHUNK + 2) / 3) * 4 + 2];

void core_tx_init(void) {
    s_present = esp_core_dump_image_check() == ESP_OK;
    if (s_present) ESP_LOGW(TAG, "a crash record from an earlier run is kept; the host can read it (T=CORE)");
}

bool core_tx_present(void) {
    return s_present;
}

// Reads the record twice from flash: once for its SHA-256 (sent first, in BEGIN), once to send it. Runs on the link's
// receive task, so the watchdog is fed between pieces; a record of a few tens of KB takes well under a second a pass.
// The kept record: where it is and its SHA-256 as hex. Returns false (and says why on the link) when there is none.
// A record that is there but does not check out is DAMAGED, not NONE, so the host does not take it for "no crash".
static bool record_sha(size_t *addr, size_t *size, char hex[65]) {
    if (esp_core_dump_image_get(addr, size) != ESP_OK || *size == 0) {
        s_present = false;
        link_send("HB1|T=CORE|OP=NONE");
        return false;
    }
    if (esp_core_dump_image_check() != ESP_OK) {
        link_send("HB1|T=CORE|OP=ERR|CODE=DAMAGED");
        return false;
    }
    mbedtls_sha256_context sha;
    mbedtls_sha256_init(&sha);
    mbedtls_sha256_starts(&sha, 0);
    for (size_t off = 0; off < *size;) {
        const size_t n = *size - off < CHUNK ? *size - off : CHUNK;
        if (esp_flash_read(NULL, s_buf, *addr + off, n) != ESP_OK) {
            mbedtls_sha256_free(&sha);
            link_send("HB1|T=CORE|OP=ERR|CODE=READ");
            return false;
        }
        mbedtls_sha256_update(&sha, s_buf, n);
        off += n;
        esp_task_wdt_reset();
    }
    uint8_t digest[32];
    mbedtls_sha256_finish(&sha, digest);
    mbedtls_sha256_free(&sha);
    static const char HEX[] = "0123456789abcdef";
    for (int i = 0; i < 32; i++) {
        hex[i * 2] = HEX[digest[i] >> 4];
        hex[i * 2 + 1] = HEX[digest[i] & 15];
    }
    hex[64] = '\0';
    return true;
}

static void send_record(void) {
    size_t addr = 0, size = 0;
    char hex[65];
    if (!record_sha(&addr, &size, hex)) return;
    ESP_LOGI(TAG, "sending the crash record: %u bytes", (unsigned)size);
    link_send("HB1|T=CORE|OP=BEGIN|SIZE=%u|SHA=%s", (unsigned)size, hex);
    for (size_t off = 0; off < size;) {
        const size_t n = size - off < CHUNK ? size - off : CHUNK;
        size_t out = 0;
        const int head = snprintf(s_line, sizeof(s_line), LINE_HEAD, (unsigned)off);
        if (esp_flash_read(NULL, s_buf, addr + off, n) != ESP_OK ||
            mbedtls_base64_encode((unsigned char *)s_line + head, sizeof(s_line) - (size_t)head - 1, &out, s_buf, n) != 0) {
            link_send("HB1|T=CORE|OP=ERR|CODE=READ");
            return;
        }
        s_line[head + out] = '\n';
        if (!link_send_line(s_line, (size_t)head + out + 1)) {
            link_send("HB1|T=CORE|OP=ERR|CODE=READ");
            return;
        }
        off += n;
        esp_task_wdt_reset();
    }
    link_send("HB1|T=CORE|OP=END");
}

void core_tx_handle(const char *line) {
    char op[8] = "";
    hb1_get(line, "OP", op, sizeof(op));
    // Not while an update is arriving: both use the same link and the flash.
    if (update_rx_progress() >= 0) {
        link_send("HB1|T=CORE|OP=ERR|CODE=BUSY");
        return;
    }
    if (strcmp(op, "GET") == 0) {
        send_record();
    } else if (strcmp(op, "ERASE") == 0) {
        // With SHA, only the record the host read: one written since (a crash between reading and erasing) stays.
        char want[72] = "";
        if (hb1_get(line, "SHA", want, sizeof(want))) {
            size_t addr = 0, size = 0;
            char hex[65];
            if (!record_sha(&addr, &size, hex)) return;
            if (strcasecmp(want, hex) != 0) {
                link_send("HB1|T=CORE|OP=ERR|CODE=CHANGED");
                return;
            }
        }
        // Block by block with the watchdog fed between: the whole partition at once can take seconds on the receive
        // task. A blank partition reads as no record (esp_core_dump_image_check fails).
        const esp_partition_t *part =
            esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_DATA_COREDUMP, NULL);
        bool ok = part != NULL;
        for (size_t off = 0; ok && off < part->size; off += ERASE_BLOCK) {
            const size_t n = part->size - off < ERASE_BLOCK ? part->size - off : ERASE_BLOCK;
            ok = esp_partition_erase_range(part, off, n) == ESP_OK;
            esp_task_wdt_reset();
        }
        if (ok) {
            s_present = false;
            ESP_LOGI(TAG, "crash record erased");
            link_send("HB1|T=CORE|OP=ERASED");
        } else {
            link_send("HB1|T=CORE|OP=ERR|CODE=ERASE");
        }
    } else {
        link_send("HB1|T=CORE|OP=ERR|CODE=OP");
    }
}
