#include "hk_cmd.h"

#include <stdio.h>
#include <string.h>

#include "hb1.h"
#include "hk_b64.h"

typedef struct {
    const char *verb;
    bool takes_name;
} verb_t;

static const verb_t VERBS[] = {
    {"display_sleep", false}, {"display_wake", false}, {"shutdown", false},    {"restart", false},
    {"docker_start", true},   {"docker_stop", true},   {"vm_start", true},     {"vm_stop", true},
    {"vm_force_stop", true},  {"vm_restart", true},
};

static const verb_t *find_verb(const char *verb) {
    if (verb == NULL) return NULL;
    for (size_t i = 0; i < sizeof(VERBS) / sizeof(VERBS[0]); i++) {
        if (strcmp(VERBS[i].verb, verb) == 0) return &VERBS[i];
    }
    return NULL;
}

bool hk_cmd_verb_known(const char *verb) {
    return find_verb(verb) != NULL;
}

bool hk_cmd_verb_takes_name(const char *verb) {
    const verb_t *v = find_verb(verb);
    return v != NULL && v->takes_name;
}

void hk_cmd_init(hk_cmd_t *c) {
    memset(c, 0, sizeof(*c));
}

// snprintf's result as a length: 0 when it failed or did not fit (and out is then "").
static size_t fitted(int n, char *out, size_t size) {
    if (n < 0 || (size_t)n >= size) {
        if (size > 0) out[0] = '\0';
        return 0;
    }
    return (size_t)n;
}

size_t hk_cmd_format(char *out, size_t size, uint8_t proto, uint32_t id, const char *verb, const char *target) {
    if (out == NULL || size == 0) return 0;
    out[0] = '\0';
    if (verb == NULL || verb[0] == '\0') return 0;
    const bool named = target != NULL && target[0] != '\0';
    if (proto < 2) {
        // Version 1, as the ESPHome firmware sent them: the name follows a ':' as it is.
        return named ? fitted(snprintf(out, size, "CMD=%s:%s", verb, target), out, size)
                     : fitted(snprintf(out, size, "CMD=%s", verb), out, size);
    }
    const int head = snprintf(out, size, "HB1|T=CMD|ID=%lu|DO=%s", (unsigned long)id, verb);
    if (fitted(head, out, size) == 0) return 0;
    if (!named) return (size_t)head;
    const size_t name_len = strlen(target);
    const size_t need = (size_t)head + strlen("|NAME=") + HK_B64_LEN(name_len);
    if (need >= size) {
        out[0] = '\0';
        return 0;
    }
    memcpy(out + head, "|NAME=", 6);
    hk_b64_encode(target, name_len, out + head + 6, size - (size_t)head - 6);
    return need;
}

size_t hk_cmd_build(hk_cmd_t *c, uint8_t host_proto, const char *verb, const char *target, bool from_user,
                    uint64_t now_ms, char *out, size_t size) {
    if (out != NULL && size > 0) out[0] = '\0';
    const verb_t *v = find_verb(verb);
    const bool named = target != NULL && target[0] != '\0';
    if (v == NULL || v->takes_name != named) return 0;
    if (host_proto < 2) return hk_cmd_format(out, size, host_proto, 0, verb, target);

    uint32_t id = c->last_id + 1;
    if (id == 0) id = 1;  // after four billion commands: 0 marks a free wait slot
    const size_t n = hk_cmd_format(out, size, host_proto, id, verb, target);
    if (n == 0) return 0;
    c->last_id = id;
    if (from_user) {
        // A free slot, else the oldest wait gives way (it will never show its answer).
        int slot = 0;
        for (int i = 0; i < HK_CMD_WAIT_MAX; i++) {
            if (c->waiting[i].id == 0) {
                slot = i;
                break;
            }
            if (c->waiting[i].sent_ms < c->waiting[slot].sent_ms) slot = i;
        }
        c->waiting[slot].id = id;
        c->waiting[slot].sent_ms = now_ms;
    }
    return n;
}

static void set_answer(hk_cmd_t *c, bool ok, bool no_answer, const char *msg, uint64_t now_ms) {
    hk_answer_t *a = &c->answer;
    a->has = true;
    a->ok = ok;
    a->no_answer = no_answer;
    snprintf(a->msg, sizeof(a->msg), "%s", msg);
    a->at_ms = now_ms;
    a->generation++;
}

bool hk_cmd_on_ack(hk_cmd_t *c, const hk_ack_t *ack, uint64_t now_ms) {
    if (ack == NULL || !ack->has || ack->id == 0) return false;
    for (int i = 0; i < HK_CMD_WAIT_MAX; i++) {
        if (c->waiting[i].id != ack->id) continue;
        const bool in_time = hk_since(now_ms, c->waiting[i].sent_ms) < HK_CMD_ANSWER_WAIT_MS;
        c->waiting[i].id = 0;
        if (!in_time) return false;  // hk_cmd_tick has said (or is about to say) that no answer came
        set_answer(c, ack->ok, false, ack->msg, now_ms);
        return true;
    }
    return false;
}

bool hk_cmd_tick(hk_cmd_t *c, uint64_t now_ms) {
    bool changed = false;
    for (int i = 0; i < HK_CMD_WAIT_MAX; i++) {
        if (c->waiting[i].id == 0 || hk_since(now_ms, c->waiting[i].sent_ms) < HK_CMD_ANSWER_WAIT_MS) continue;
        c->waiting[i].id = 0;
        set_answer(c, false, true, "", now_ms);
        changed = true;
    }
    return changed;
}

size_t hk_format_net_line(const hk_wifi_status_t *w, char *out, size_t size) {
    if (out == NULL || size == 0) return 0;
    out[0] = '\0';
    if (w == NULL || !w->configured) return fitted(snprintf(out, size, "HB1|T=NET|STATE=OFF"), out, size);
    // The SSID is at most 32 bytes; base64 keeps commas, '|' and anything else in it intact.
    char ssid[HK_B64_LEN(sizeof(w->ssid)) + 1];
    hk_b64_encode(w->ssid, strnlen(w->ssid, sizeof(w->ssid)), ssid, sizeof(ssid));
    if (!w->connected) {
        if (w->last_reason < 0) {
            return fitted(snprintf(out, size, "HB1|T=NET|STATE=DISCONNECTED|REASON=|SSID=%s", ssid), out, size);
        }
        return fitted(snprintf(out, size, "HB1|T=NET|STATE=DISCONNECTED|REASON=%d|SSID=%s", w->last_reason, ssid), out,
                      size);
    }
    char ip[sizeof(w->ip)];
    snprintf(ip, sizeof(ip), "%s", w->ip);
    hb1_sanitize(ip);
    if (w->rssi_valid && w->rssi > -200 && w->rssi < 1) {
        return fitted(snprintf(out, size, "HB1|T=NET|STATE=CONNECTED|RSSI=%d|IP=%s|SSID=%s", w->rssi, ip, ssid), out,
                      size);
    }
    return fitted(snprintf(out, size, "HB1|T=NET|STATE=CONNECTED|IP=%s|SSID=%s", ip, ssid), out, size);
}
