#include "wifi.h"

#include <ctype.h>
#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "lwip/sockets.h"

#include "settings_store.h"

static const char *TAG = "wifi";

// The ESPHome firmware ran the radio at 8.5 dBm with power saving off; the driver takes quarter-dBm steps.
#define TX_POWER_QUARTER_DBM 34
// Reconnect after 5 s, doubling to at most a minute while the network stays away.
#define RETRY_FIRST_US (5LL * 1000 * 1000)
#define RETRY_MAX_US (60LL * 1000 * 1000)

static SemaphoreHandle_t s_lock;      // the status below (event task, link task, control task)
static SemaphoreHandle_t s_op_lock;   // starting the driver and switching networks, one at a time
static bool s_started;                // the driver is initialised
static bool s_driver_running;         // esp_wifi_start has been called since the last esp_wifi_stop
static volatile bool s_configured;    // a network is in use
static bool s_connected;              // associated and has an address
static char s_ssid[SETTINGS_SSID_MAX + 1];
static char s_ip[16];
static int s_last_reason = -1;
static int64_t s_retry_us = RETRY_FIRST_US;
static esp_timer_handle_t s_retry_timer;

static void retry_cb(void *arg) {
    (void)arg;
    if (!s_configured) return;
    // A connect that fails at once sends no event, so nothing else would try again: arm the next try here.
    // (One that starts sends DISCONNECTED or GOT_IP as usual.)
    if (esp_wifi_connect() != ESP_OK) {
        esp_timer_stop(s_retry_timer);
        esp_timer_start_once(s_retry_timer, (uint64_t)s_retry_us);
        s_retry_us = s_retry_us * 2 > RETRY_MAX_US ? RETRY_MAX_US : s_retry_us * 2;
    }
}

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    (void)arg;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        if (s_configured) esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        const wifi_event_sta_disconnected_t *ev = data;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_connected = false;
        s_ip[0] = '\0';
        s_last_reason = ev->reason;
        xSemaphoreGive(s_lock);
        if (s_configured) {
            ESP_LOGW(TAG, "disconnected (reason %d); retrying in %lld s", ev->reason, s_retry_us / 1000000);
            esp_timer_stop(s_retry_timer);
            esp_timer_start_once(s_retry_timer, (uint64_t)s_retry_us);
            s_retry_us = s_retry_us * 2 > RETRY_MAX_US ? RETRY_MAX_US : s_retry_us * 2;
        }
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *ev = data;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_connected = true;
        snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&ev->ip_info.ip));
        xSemaphoreGive(s_lock);
        s_retry_us = RETRY_FIRST_US;
        ESP_LOGI(TAG, "connected, address %s", s_ip);
    } else if (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP) {
        // Still associated but without an address (the router's DHCP went away): not connected for Wake Host, and a
        // fresh association asks for an address again (DISCONNECTED starts the retries).
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_connected = false;
        s_ip[0] = '\0';
        xSemaphoreGive(s_lock);
        ESP_LOGW(TAG, "lost the address; reconnecting");
        if (s_configured) esp_wifi_disconnect();
    }
}

// Brings the driver up once. Errors are returned, never fatal: a display without Wi-Fi still does everything but
// Wake Host.
static esp_err_t driver_start(void) {
    if (s_started) return ESP_OK;
    esp_err_t err = esp_netif_init();
    if (err != ESP_OK) return err;
    err = esp_event_loop_create_default();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return err;
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    if (netif == NULL) return ESP_FAIL;
    esp_netif_set_hostname(netif, "host-key");
    const wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    if ((err = esp_wifi_init(&init)) != ESP_OK) return err;
    esp_wifi_set_storage(WIFI_STORAGE_RAM);  // the network lives in our own NVS keys
    if ((err = esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL)) != ESP_OK) return err;
    if ((err = esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL)) != ESP_OK) return err;
    if ((err = esp_event_handler_register(IP_EVENT, IP_EVENT_STA_LOST_IP, on_event, NULL)) != ESP_OK) return err;
    const esp_timer_create_args_t timer = {.callback = retry_cb, .name = "wifi_retry"};
    if ((err = esp_timer_create(&timer, &s_retry_timer)) != ESP_OK) return err;
    if ((err = esp_wifi_set_mode(WIFI_MODE_STA)) != ESP_OK) return err;
    s_started = true;
    return ESP_OK;
}

static esp_err_t connect_to(const char *ssid, const char *pass) {
    wifi_config_t config = {0};
    // The driver's fields hold a full 32-byte name and 64-character key with no terminator, so the bytes are copied
    // rather than printed (snprintf would drop the last character).
    memcpy(config.sta.ssid, ssid, strnlen(ssid, sizeof(config.sta.ssid)));
    memcpy(config.sta.password, pass, strnlen(pass, sizeof(config.sta.password)));
    config.sta.threshold.authmode = pass[0] != '\0' ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    config.sta.pmf_cfg.capable = true;
    esp_err_t err = esp_wifi_set_config(WIFI_IF_STA, &config);
    memset(&config, 0, sizeof(config));
    if (err != ESP_OK) return err;
    s_configured = true;
    s_retry_us = RETRY_FIRST_US;
    if (!s_driver_running) {
        // A fresh start connects from its WIFI_EVENT_STA_START.
        if ((err = esp_wifi_start()) != ESP_OK) {
            s_configured = false;
            return err;
        }
        s_driver_running = true;
    } else {
        esp_wifi_connect();
    }
    esp_wifi_set_ps(WIFI_PS_NONE);
    esp_wifi_set_max_tx_power(TX_POWER_QUARTER_DBM);
    ESP_LOGI(TAG, "connecting to the saved network");
    return ESP_OK;
}

void wifi_init(void) {
    s_lock = xSemaphoreCreateMutex();
    s_op_lock = xSemaphoreCreateMutex();
}

bool wifi_details_valid(const char *ssid, const char *pass) {
    const size_t ssid_len = strlen(ssid);
    const size_t pass_len = strlen(pass);
    if (ssid_len == 0 || ssid_len > SETTINGS_SSID_MAX) return false;
    if (pass_len == 0) return true;                         // an open network
    if (pass_len >= 8 && pass_len <= 63) return true;       // a WPA passphrase
    if (pass_len != 64) return false;
    for (size_t i = 0; i < 64; i++) {                       // or the 64-hex-digit key itself
        if (!isxdigit((unsigned char)pass[i])) return false;
    }
    return true;
}

void wifi_start(void) {
    char ssid[SETTINGS_SSID_MAX + 1];
    char pass[SETTINGS_PASS_MAX + 1];
    if (!settings_store_get_wifi(ssid, pass)) {
        ESP_LOGI(TAG, "no network saved; Wi-Fi stays off");
        return;
    }
    xSemaphoreTake(s_op_lock, portMAX_DELAY);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    snprintf(s_ssid, sizeof(s_ssid), "%s", ssid);
    xSemaphoreGive(s_lock);
    esp_err_t err = driver_start();
    if (err == ESP_OK) err = connect_to(ssid, pass);
    if (err != ESP_OK) ESP_LOGE(TAG, "Wi-Fi did not start (%s); Wake Host is unavailable", esp_err_to_name(err));
    xSemaphoreGive(s_op_lock);
    memset(pass, 0, sizeof(pass));
}

esp_err_t wifi_use_network(const char *ssid, const char *pass) {
    xSemaphoreTake(s_op_lock, portMAX_DELAY);
    if (s_driver_running) {
        s_configured = false;  // stop the retry timer reconnecting to the old network
        esp_timer_stop(s_retry_timer);
        esp_wifi_disconnect();
        esp_wifi_stop();
        s_driver_running = false;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_connected = false;
    s_ip[0] = '\0';
    s_last_reason = -1;
    snprintf(s_ssid, sizeof(s_ssid), "%s", ssid != NULL ? ssid : "");
    xSemaphoreGive(s_lock);
    esp_err_t err = ESP_OK;
    if (ssid == NULL || ssid[0] == '\0') {
        ESP_LOGI(TAG, "network forgotten; Wi-Fi off");
    } else {
        err = driver_start();
        if (err == ESP_OK) err = connect_to(ssid, pass != NULL ? pass : "");
        if (err != ESP_OK) ESP_LOGE(TAG, "could not use the new network (%s)", esp_err_to_name(err));
    }
    xSemaphoreGive(s_op_lock);
    return err;
}

void wifi_get_status(hk_wifi_status_t *out) {
    memset(out, 0, sizeof(*out));
    if (s_lock == NULL) return;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    out->configured = s_configured;
    out->connected = s_connected;
    snprintf(out->ip, sizeof(out->ip), "%s", s_ip);
    snprintf(out->ssid, sizeof(out->ssid), "%s", s_ssid);
    out->last_reason = s_last_reason;
    xSemaphoreGive(s_lock);
}

void wifi_read_rssi(hk_wifi_status_t *status) {
    wifi_ap_record_t ap;
    status->rssi_valid = status->connected && esp_wifi_sta_get_ap_info(&ap) == ESP_OK;
    status->rssi = status->rssi_valid ? ap.rssi : 0;
}

bool wifi_send_wol(const uint8_t packet[HK_WOL_PACKET_LEN]) {
    hk_wifi_status_t st;
    wifi_get_status(&st);
    if (!st.connected) return false;
    const int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) return false;
    const int on = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &on, sizeof(on));
    struct sockaddr_in to = {
        .sin_family = AF_INET,
        .sin_port = htons(HK_WOL_PORT),
        .sin_addr.s_addr = htonl(INADDR_BROADCAST),
    };
    const int sent = sendto(sock, packet, HK_WOL_PACKET_LEN, 0, (struct sockaddr *)&to, sizeof(to));
    close(sock);
    return sent == HK_WOL_PACKET_LEN;
}
