// Lines from the display to the host that depend on which HB1 version the host speaks: commands (shutdown, Docker and
// VM actions, display_sleep / display_wake) and the network report. To a host whose last HELLO had PROTO=2 they go as
// version 2 frames (T=CMD with an ID the host answers with T=ACK, and T=NET); to any other host as the version 1 lines
// (CMD=..., ESP=WIFI,...). contracts/hb1/README.md, "Version 2".
//
// Also tracks the commands the user gave on screen until the host answers them, so the UI can show the answer, or
// say that none came. Plain C with no ESP-IDF calls.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "hk_ctl.h"
#include "hk_state.h"

#ifdef __cplusplus
extern "C" {
#endif

// Room for the longest command line: a version 2 frame with the longest name (127 bytes, 172 as base64).
#define HK_CMD_LINE_MAX 256
// Room for the longest network report (an SSID of 32 bytes is 44 as base64).
#define HK_NET_LINE_MAX 160

// The host answers a version 2 command within this long (contract); after it the UI says no answer came.
#define HK_CMD_ANSWER_WAIT_MS 15000ULL
// User commands waiting for an answer at once; a further one pushes out the oldest.
#define HK_CMD_WAIT_MAX 4

// What the UI shows for the last user command answered (or not): see ui_core.c's toast.
typedef struct {
    bool has;
    bool ok;                   // the host said OK=1
    bool no_answer;            // nothing came within HK_CMD_ANSWER_WAIT_MS (msg is then empty)
    char msg[HK_ACK_MSG_MAX];  // the host's words
    uint64_t at_ms;            // when the answer arrived, or the wait ran out
    uint32_t generation;       // moves with every new answer
} hk_answer_t;

typedef struct {
    uint32_t last_id;          // the last version 2 command ID used (IDs count from 1 per boot)
    struct {
        uint32_t id;           // 0: free
        uint64_t sent_ms;
    } waiting[HK_CMD_WAIT_MAX];
    hk_answer_t answer;
} hk_cmd_t;

void hk_cmd_init(hk_cmd_t *c);

// The command verbs of the contract. Workload verbs need a target name; the others take none.
bool hk_cmd_verb_known(const char *verb);
bool hk_cmd_verb_takes_name(const char *verb);

// Formats one command line for a host speaking proto: version 2 "HB1|T=CMD|ID=<id>|DO=<verb>[|NAME=<b64>]", else
// version 1 "CMD=<verb>[:<target>]". target may be NULL or "" for none. Returns the length, or 0 when out is too small
// (out is then "").
size_t hk_cmd_format(char *out, size_t size, uint8_t proto, uint32_t id, const char *verb, const char *target);

// A command to send now: checks the verb and target, takes the next ID for a version 2 host, and formats the line.
// With from_user (the command came from the screen) and a version 2 host, the ID waits for its answer. Returns the
// length of the line in out, or 0 when there is nothing to send (unknown verb, a workload verb without a name, a name
// on a verb that takes none, or no room).
size_t hk_cmd_build(hk_cmd_t *c, uint8_t host_proto, const char *verb, const char *target, bool from_user,
                    uint64_t now_ms, char *out, size_t size);

// After hk_state_on_line reported HK_CH_ACK: an answer to a waiting user command becomes c->answer. Answers to other
// commands (display_sleep from the controller, or one whose wait ran out) are dropped. Returns true when c->answer
// changed.
bool hk_cmd_on_ack(hk_cmd_t *c, const hk_ack_t *ack, uint64_t now_ms);

// Call often (the control task's tick): a user command unanswered for HK_CMD_ANSWER_WAIT_MS becomes a "no answer".
// Returns true when c->answer changed.
bool hk_cmd_tick(hk_cmd_t *c, uint64_t now_ms);

// The version 2 network report (no newline): "HB1|T=NET|STATE=CONNECTED|RSSI=<dBm>|IP=<ip>|SSID=<b64>",
// "HB1|T=NET|STATE=DISCONNECTED|REASON=<n>|SSID=<b64 saved name>" or "HB1|T=NET|STATE=OFF" (no network saved).
// RSSI is left out when not known; REASON is empty before the first disconnect. Returns the length, 0 when out is too
// small.
size_t hk_format_net_line(const hk_wifi_status_t *w, char *out, size_t size);

#ifdef __cplusplus
}
#endif
