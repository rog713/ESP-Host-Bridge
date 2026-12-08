// The snapshot the UI draws from: what the host has told the display. Filled from HB1 frames by hk_state_on_line.
// Plain C with no ESP-IDF calls (tests run it on the Mac). Times are milliseconds since boot, as uint64_t so they
// never wrap. The rules follow docs/acceptance/behaviour.md sections 2, 4 and 5; deviations are marked "Changed:".
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define HK_HIST_LEN 48          // one sample a second, so graphs span 48 s
#define HK_WORK_MAX 32          // items parsed per list; the UI shows the first 10
#define HK_CAPTIONS_MAX 10      // newest Keystone captions kept

#define HK_METRIC_STALE_MS 15000ULL
#define HK_WORK_STALE_MS 30000ULL
#define HK_HB1_RX_TIMEOUT_MS 18000ULL

// SYS MODE. GENERIC is any host the display has no wording for (and what older Host Bridges send for Linux and macOS).
typedef enum { HK_HOST_GENERIC = 0, HK_HOST_UNRAID, HK_HOST_HOMEASSISTANT, HK_HOST_LINUX, HK_HOST_MACOS } hk_host_mode_t;

typedef struct {
    float value;
    uint64_t at_ms;   // when it arrived
    bool has;         // a value has arrived (and, for temperatures, the host says the sensor exists)
    bool unknown;     // a version 2 host sent the value empty: it could not read it (has is then false)
} hk_metric_t;

typedef struct {
    uint32_t v[HK_HIST_LEN];  // oldest first; percent and degrees in tenths, network in kbit/s
    bool started;             // shifting once a second since the first value
} hk_hist_t;

// Names hold 127 bytes; a longer one is cut at a character boundary and marked, and the UI sends no command for it
// (the host could not match a cut name).
#define HK_NAME_MAX 128

typedef struct {
    char name[HK_NAME_MAX];
    char status[48];
    bool running;
    bool name_cut;
} hk_docker_item_t;

typedef enum { HK_VM_RUNNING = 0, HK_VM_PAUSED = 1, HK_VM_STOPPED = 2, HK_VM_OTHER = 3 } hk_vm_kind_t;

typedef struct {
    char name[HK_NAME_MAX];
    bool name_cut;
    char state[24];     // the host's state key, "stopped" when empty
    char label[32];     // the host's label, or one derived from the state
    hk_vm_kind_t kind;
    int32_t vcpus;      // -1 unknown
    int32_t mem_mib;    // -1 unknown
} hk_vm_item_t;

typedef struct {
    bool enabled;       // the host polls this list
    bool has;           // a payload has arrived since it was enabled
    uint64_t at_ms;     // last frame carrying the payload, changed or not
    uint32_t hash;      // of the last payload; generation only moves when it changes
    uint32_t generation;
    int count;
} hk_work_meta_t;

// The host's last answer to a command (T=ACK, HB1 version 2). Which command it answers, and whether anything is shown
// for it, is hk_cmd's business: this is only the frame as it arrived.
#define HK_ACK_MSG_MAX 96

typedef struct {
    bool has;
    uint32_t id;               // the command's ID
    bool ok;                   // OK=1: done; anything else: refused or failed
    char msg[HK_ACK_MSG_MAX];  // what happened, in a few words (cut at a character boundary)
    uint64_t at_ms;            // when it arrived
    uint32_t generation;       // moves on every ACK
} hk_ack_t;

// Keystone status (T=AI). Flags are -1 unknown, 0, 1; numbers are -1 unknown.
typedef struct {
    bool has;
    uint64_t at_ms;
    int8_t adopted, protect, vision_ok, index_ready;
    char console[96];
    char version[24];
    char vision_model[96];
    char processors[192];
    int64_t uptime_s, captions_ok, captions_failed, caption_avg_ms, caption_last_ms, queue, searches;
} hk_ai_t;

typedef struct {
    char id[65];
    uint32_t ts;              // Unix seconds, 0 unknown
    int32_t ms;               // caption time, -1 unknown
    char camera[64 * 4 + 1];  // UTF-8, up to 64 characters
    char desc[280 * 4 + 1];   // up to 280 characters
    char tags[200 * 4 + 1];   // up to 200 characters
} hk_caption_t;

typedef struct {
    // The link
    bool host_seen;              // any line has arrived since boot
    uint64_t host_line_ms;       // the last line of any kind
    bool hb1_seen;               // an HB1 frame arrived and the 18 s receive timeout has not passed
    uint64_t hb1_rx_ms;
    char session[40];
    uint32_t seq;
    // The HB1 version the host speaks: PROTO in its last HELLO, 1 when that HELLO had none. The display sends version 2
    // commands and network reports only while this is 2 or more (contracts/hb1/README.md, "Version 2").
    uint8_t host_proto;
    // The host's clock (version 2 HELLO: TIME, TZ). The display has no clock of its own, so it keeps the difference
    // between the host's Unix time and its own uptime: valid between HELLOs, and across a host that goes quiet.
    bool host_time_known;
    int64_t host_time_offset_ms;   // host Unix time in ms minus the display's uptime in ms, when TIME arrived
    bool host_tz_known;
    int16_t host_tz_minutes;       // the host's local offset from UTC, minutes east

    // The host
    char host_name[64];
    char host_ip[48];
    hk_host_mode_t mode;
    char wol_mac[18];
    char iface[32];
    char power[24];

    // Metrics
    bool temp_available, disk_temp_available;   // both start false, as the ESPHome firmware's did
    hk_metric_t cpu, mem, temp, disk_temp, disk_pct, uptime, rx_kbps, tx_kbps;
    hk_hist_t h_cpu, h_mem, h_temp, h_disk_temp, h_disk_pct, h_rx, h_tx;
    uint32_t metrics_generation;

    // Workloads, sorted for display: Docker running first; VMs running, paused, then the rest. Version 1 (DOCKTXT,
    // VMSTXT) and version 2 (DOCK, VMS) payloads fill the same lists.
    hk_work_meta_t docker_meta, vm_meta;
    hk_docker_item_t docker[HK_WORK_MAX];
    hk_vm_item_t vms[HK_WORK_MAX];

    // Keystone
    hk_ai_t ai;
    hk_caption_t captions[HK_CAPTIONS_MAX];   // newest first
    int caption_count;
    uint32_t captions_generation;

    // Commands (version 2)
    hk_ack_t ack;
} hk_state_t;

// What a line changed, for the caller.
enum {
    HK_CH_ACTIVITY = 1 << 0,     // any line (host activity)
    HK_CH_FIRST_LINE = 1 << 1,   // the first line since boot
    HK_CH_HB1 = 1 << 2,          // an HB1 frame
    HK_CH_SESSION = 1 << 3,      // HELLO with a new SESSION (the host agent restarted)
    HK_CH_REQ_VIEW = 1 << 4,     // HELLO asked for the current page
    HK_CH_HOST = 1 << 5,         // host name, address, mode, wake target or power
    HK_CH_METRICS = 1 << 6,
    HK_CH_DOCKER = 1 << 7,
    HK_CH_VMS = 1 << 8,
    HK_CH_AI = 1 << 9,
    HK_CH_CAPTIONS = 1 << 10,
    HK_CH_ACK = 1 << 11,         // an ACK arrived (s->ack)
};

void hk_state_init(hk_state_t *s);

// Time from then to now, 0 when then is later: events from other tasks may carry a timestamp taken a moment after
// the caller's clock reading, and an unsigned subtraction would wrap to a huge age.
static inline uint64_t hk_since(uint64_t now_ms, uint64_t then_ms) {
    return now_ms > then_ms ? now_ms - then_ms : 0;
}

// The host's clock now, in Unix seconds (UTC); 0 when no version 2 HELLO has said.
uint32_t hk_host_time_now(const hk_state_t *s, uint64_t now_ms);

// A broken-down time, in the host's local time.
typedef struct {
    int year, month, day;          // month 1-12, day 1-31
    int hour, minute, second;
    int weekday;                   // 0 Sunday ... 6 Saturday
} hk_local_time_t;

// The host's local time now (its clock plus its TZ; UTC when it sent no TZ). False when the host's time is unknown.
bool hk_host_local_time(const hk_state_t *s, uint64_t now_ms, hk_local_time_t *out);

// Unix seconds plus an offset in minutes, broken down (proleptic Gregorian calendar; no time zone database).
void hk_time_breakdown(int64_t unix_s, int offset_minutes, hk_local_time_t *out);

// One received line (no newline). Returns HK_CH_* bits.
uint32_t hk_state_on_line(hk_state_t *s, const char *line, uint64_t now_ms);

// Once a second: moves the histories along. Returns true when HB1 just timed out (no frame for 18 s).
bool hk_state_tick_1s(hk_state_t *s, uint64_t now_ms);

// A metric is live when it has a value younger than HK_METRIC_STALE_MS.
bool hk_metric_live(const hk_metric_t *m, uint64_t now_ms);

// A workload list is stale when its last payload is older than HK_WORK_STALE_MS.
bool hk_work_stale(const hk_work_meta_t *m, uint64_t now_ms);

// The text forms of the flags the host sends: "0", "false", "off", "disabled", "no" (any case) are false.
bool hk_parse_enabled(const char *text);

// Workload payload parsers, exposed for tests. Return the number of items written (at most max), sorted.
int hk_parse_docker(const char *payload, hk_docker_item_t *out, int max);
int hk_parse_vms(const char *payload, hk_vm_item_t *out, int max);
// The version 2 forms (WORK's DOCK and VMS): items joined by ';', fields by ','; names and texts base64. An item whose
// name is empty or not valid base64 is skipped.
int hk_parse_docker_v2(const char *payload, hk_docker_item_t *out, int max);
int hk_parse_vms_v2(const char *payload, hk_vm_item_t *out, int max);

#ifdef __cplusplus
}
#endif
