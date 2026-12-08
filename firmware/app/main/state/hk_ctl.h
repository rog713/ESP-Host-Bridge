// The display's behaviour over time: boot screen, boot announce, the VIEW handshake, host offline, screensaver,
// sleep and wake, and when to report Wi-Fi. Plain C: the caller feeds events and a clock, and carries out the
// actions this returns. Rules from docs/acceptance/behaviour.md sections 1-3 and 6; deviations are marked "Changed:".
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "hk_settings.h"
#include "hk_state.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    HK_DISP_BOOT = 0,      // boot screen showing (display awake)
    HK_DISP_AWAKE,
    HK_DISP_SCREENSAVER,
    HK_DISP_ASLEEP,        // panel dark
} hk_disp_t;

// Things for the caller to do, as bits.
enum {
    HK_ACT_SEND_ANNOUNCE = 1 << 0,   // ESP=BOOT, DEV and the display_wake command (boot rounds)
    HK_ACT_SEND_HELLO_BACK = 1 << 1, // ESP=BOOT, DEV and CFG (once, on the first host line)
    HK_ACT_SEND_WAKE = 1 << 2,       // the display_wake command (CMD=display_wake, or T=CMD to a version 2 host)
    HK_ACT_SEND_SLEEP = 1 << 3,      // the display_sleep command
    HK_ACT_SEND_WIFI = 1 << 4,       // the network report (the ESP=WIFI line, or T=NET to a version 2 host)
    HK_ACT_SEND_VIEW = 1 << 5,       // HB1|T=VIEW|PAGE=<view>
    HK_ACT_PANEL_ON = 1 << 6,        // light the panel at the saved brightness
    HK_ACT_PANEL_OFF = 1 << 7,       // brightness 0
    HK_ACT_SEND_DEV = 1 << 9,        // DEV and CFG (the host agent restarted)
    HK_ACT_SEND_WOL = 1 << 10,       // one wake-on-LAN packet to the host's WOLMAC
};

// What the display knows about the host, one state for the HOST OFFLINE screen and the page badges alike.
// Changed: the ESPHome firmware had a plain "offline after N s" check, three grace and dismiss timers, and a power
// state it never set; here the host's own word (PWR in HELLO) and the wake attempt are states of their own.
typedef enum {
    HK_LINK_UNKNOWN = 0,     // not heard since boot (and the offline timeout has not passed)
    HK_LINK_ONLINE,          // lines arriving, PWR running
    HK_LINK_SHUTTING_DOWN,   // the host said PWR=SHUTTING_DOWN; offline once it goes quiet
    HK_LINK_RESTARTING,      // the host said PWR=RESTARTING; offline if not back within HK_RESTART_WAIT_MS
    HK_LINK_OFFLINE,         // quiet for the Host Offline Timeout
    HK_LINK_WAKING,          // a wake was sent; offline (no answer) after HK_WAKE_WAIT_MS
} hk_link_t;

// Why the last Wake Host did not go out, or how it ended (shown on the HOST OFFLINE screen).
typedef enum {
    HK_WAKE_NOTE_NONE = 0,
    HK_WAKE_NOTE_NO_ANSWER,   // sent, but the host did not come back within HK_WAKE_WAIT_MS
    HK_WAKE_NOTE_NO_TARGET,   // the host never sent a valid WOLMAC
    HK_WAKE_NOTE_NO_WIFI_SETUP,
    HK_WAKE_NOTE_NO_WIFI,     // a network is saved but not connected
} hk_wake_note_t;

typedef struct {
    bool configured;     // a network is saved
    bool connected;      // associated and has an address
    char ip[16];
    char ssid[33];
    int rssi;
    bool rssi_valid;
    int last_reason;     // last disconnect reason, -1 none yet
} hk_wifi_status_t;

typedef struct {
    hk_disp_t disp;
    uint64_t last_touch_ms;
    bool hints_dismissed;        // the first touch since boot hides the swipe hints

    // The host
    hk_link_t link;
    uint64_t link_since_ms;      // when the link entered its state
    hk_wake_note_t wake_note;
    bool dismissed;              // DISMISS: the screen stays down until the link changes state
    int wake_packets_left;       // a wake goes out as a few packets a second apart (UDP broadcasts get lost)
    uint64_t wake_next_ms;
    bool offline_shown;          // the HOST OFFLINE screen is up (worked out each tick from the above)

    // Boot announce
    int announce_left;
    uint64_t announce_next_ms;

    // Sleep sequence: the second display_sleep and the panel going dark follow the first by 150 and 225 ms
    uint64_t sleep_second_ms;
    uint64_t sleep_dark_ms;
    uint64_t sleep_resend_ms;

    // VIEW handshake
    char view[16];
    bool view_dirty;
    bool view_sent_once;
    uint64_t view_sent_ms;

    // Once a second: histories and the HB1 receive timeout
    uint64_t next_second_ms;

    // Wi-Fi report
    bool wifi_was_connected;
    bool wifi_was_configured;
    uint32_t wifi_sig;           // hash of the connected network name and address
    uint64_t wifi_next_ms;
    bool wifi_known;
    bool wifi_change;            // the next report tells of a change (sent even in the screensaver and in sleep)

    // Touch swallowing: a touch that wakes the display is not passed on to the page underneath
    bool swallowing;

    bool pattern;                // the bezel test pattern is up: no screensaver or sleep
} hk_ctl_t;

#define HK_ANNOUNCE_ROUNDS 30
#define HK_ANNOUNCE_FIRST_MS 750ULL
#define HK_ANNOUNCE_PERIOD_MS 1000ULL
#define HK_VIEW_MIN_GAP_MS 3000ULL
#define HK_RESTART_WAIT_MS 300000ULL    // a restarting host gets 5 minutes before it counts as offline
#define HK_WAKE_WAIT_MS 180000ULL       // a woken host gets 3 minutes to answer
#define HK_WAKE_PACKETS 3
#define HK_WAKE_PACKET_GAP_MS 1000ULL
#define HK_SLEEP_SECOND_MS 150ULL
#define HK_SLEEP_DARK_MS 225ULL
#define HK_SLEEP_RESEND_MS 60000ULL
#define HK_WIFI_CONNECT_DELAY_MS 750ULL
#define HK_WIFI_CONNECTED_PERIOD_MS 60000ULL
#define HK_WIFI_DOWN_PERIOD_MS 10000ULL

void hk_ctl_init(hk_ctl_t *c, uint64_t now_ms);

// After hk_state_on_line, with the bits it returned (s gives the host's PWR).
uint32_t hk_ctl_on_line(hk_ctl_t *c, const hk_state_t *s, uint32_t changes, uint64_t now_ms);

// A touch report from the panel. Returns actions; *swallow tells the caller to hide this touch from the page.
uint32_t hk_ctl_on_touch(hk_ctl_t *c, bool pressed, uint64_t now_ms, bool *swallow);

// The page the host should hear about ("HOME", "DOCKER", ...). Changing it sends VIEW within 3 s.
void hk_ctl_set_view(hk_ctl_t *c, const char *view);

// User actions from the screen.
void hk_ctl_hide_boot_screen(hk_ctl_t *c);
// The host's T=WAKE (Wake Display): as a touch, without a touch to hide. Returns actions.
uint32_t hk_ctl_wake(hk_ctl_t *c, uint64_t now_ms);
void hk_ctl_dismiss_offline(hk_ctl_t *c);
// WAKE on the HOST OFFLINE screen: starts the wake (HK_ACT_SEND_WOL from the next ticks), or records why it cannot.
void hk_ctl_wake_host(hk_ctl_t *c, const hk_state_t *s, const hk_wifi_status_t *wifi, uint64_t now_ms);
uint32_t hk_ctl_start_screensaver(hk_ctl_t *c, uint64_t now_ms);
// The bezel test pattern opened or closed. Closing it starts the idle time again.
void hk_ctl_set_pattern(hk_ctl_t *c, bool on, uint64_t now_ms);

// Call about ten times a second. s may be changed (the HB1 receive timeout). Returns actions.
uint32_t hk_ctl_tick(hk_ctl_t *c, hk_state_t *s, const hk_settings_t *set, const hk_wifi_status_t *wifi,
                     uint64_t now_ms);

// The host is away (offline, waking, restarting or shutting down): the page badges read OFFLINE.
bool hk_ctl_host_away(const hk_ctl_t *c);

// The ESP=WIFI line (no newline), for version 1 hosts; version 2 hosts get hk_format_net_line (hk_cmd.h).
int hk_format_wifi_line(const hk_wifi_status_t *w, char *out, size_t size);

#ifdef __cplusplus
}
#endif
