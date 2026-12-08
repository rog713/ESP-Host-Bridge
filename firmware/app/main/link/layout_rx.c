#include "layout_rx.h"

#include <stdlib.h>
#include <string.h>

#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

#include "link.h"
#include "settings/settings_store.h"

static const char *TAG = "layout";

// A layout waiting for the UI, with whether the host waits for an answer. The receiver's 8 KB buffer and the layouts
// live in PSRAM.
typedef struct {
    hk_layout_t layout;
    bool answer;
} pending_t;

static SemaphoreHandle_t s_lock;
static hk_layout_rx_t *s_rx;
static pending_t *s_pending;
static uint32_t s_number;

static void *psram(size_t size) {
    return heap_caps_calloc(1, size, MALLOC_CAP_SPIRAM);
}

void layout_rx_init(void) {
    s_lock = xSemaphoreCreateMutex();
    s_rx = psram(sizeof(*s_rx));
    configASSERT(s_lock != NULL && s_rx != NULL);
    hk_layout_rx_init(s_rx);
    size_t len = HK_LAYOUT_TEXT_MAX;
    uint32_t number = 0;
    if (!settings_store_get_layout(s_rx->text, &len, &number)) {
        ESP_LOGI(TAG, "no saved layout: the built-in default");
        return;
    }
    pending_t *p = psram(sizeof(*p));
    if (p == NULL) return;
    char msg[96];
    const hk_layout_code_t code = hk_layout_parse(s_rx->text, len, &p->layout, msg, sizeof(msg));
    if (code != HK_LAYOUT_OK) {
        // Saved by an older firmware, or damaged: the default is drawn and DEV says layout 0.
        ESP_LOGW(TAG, "saved layout %lu not used (%s: %s): the built-in default", (unsigned long)number,
                 hk_layout_code_name(code), msg);
        free(p);
        return;
    }
    p->layout.number = number;
    p->answer = false;
    s_pending = p;
    s_number = number;
    ESP_LOGI(TAG, "saved layout %lu: %d HOME pages, %d ring pages", (unsigned long)number, p->layout.home_count,
             p->layout.ring_count);
}

void layout_rx_handle(const char *line) {
    if (s_rx == NULL) return;
    pending_t *p = psram(sizeof(*p));
    if (p == NULL) {
        ESP_LOGE(TAG, "no memory for a layout");
        return;
    }
    char answer[200];
    const uint64_t now = (uint64_t)(esp_timer_get_time() / 1000);
    const hk_lrx_result_t r = hk_layout_rx_line(s_rx, line, now, &p->layout, answer, sizeof(answer));
    if (r == HK_LRX_ANSWER) {
        ESP_LOGW(TAG, "layout refused: %s", answer);
        link_send("%s", answer);
    } else if (r == HK_LRX_LAYOUT) {
        if (!settings_store_set_layout(s_rx->text, s_rx->size, p->layout.number)) {
            hk_layout_answer(p->layout.number, HK_LAYOUT_ERR_STORE, "could not be saved", answer, sizeof(answer));
            link_send("%s", answer);
        } else {
            ESP_LOGI(TAG, "layout %lu saved (%u bytes)", (unsigned long)p->layout.number, (unsigned)s_rx->size);
            p->answer = true;
            xSemaphoreTake(s_lock, portMAX_DELAY);
            free(s_pending);   // one not drawn yet is replaced by the newer one
            s_pending = p;
            s_number = p->layout.number;
            xSemaphoreGive(s_lock);
            return;
        }
    }
    free(p);
}

hk_layout_t *layout_rx_take(void) {
    if (s_lock == NULL || s_pending == NULL) return NULL;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    pending_t *p = s_pending;
    s_pending = NULL;
    xSemaphoreGive(s_lock);
    return p != NULL ? &p->layout : NULL;
}

void layout_rx_drawn(hk_layout_t *layout) {
    if (layout == NULL) return;
    pending_t *p = (pending_t *)layout;   // layout is the first member
    if (p->answer) {
        char answer[64];
        hk_layout_answer(layout->number, HK_LAYOUT_OK, NULL, answer, sizeof(answer));
        link_send("%s", answer);
    }
    free(p);
}

uint32_t layout_rx_number(void) {
    return s_number;
}
