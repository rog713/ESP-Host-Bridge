#include "hk_state.h"

#include <ctype.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "hb1.h"
#include "hk_b64.h"

// The longest field value is the whole line; one scratch buffer serves every lookup. hk_state_on_line runs on one
// task at a time (the caller holds the state lock), so a static buffer is safe and keeps it off the stack.
static char s_val[HB1_RX_LINE_MAX + 1];

// Copies KEY's value into s_val. Returns false when the key is missing (s_val is then "").
static bool get(const char *line, const char *key) {
    return hb1_get(line, key, s_val, sizeof(s_val));
}

// Copies src into dst, cut to fit at a UTF-8 character boundary. Returns true when it had to cut.
static bool copy_text(char *dst, size_t size, const char *src) {
    if (size == 0) return true;
    size_t n = strlen(src);
    const bool cut = n >= size;
    if (cut) {
        n = size - 1;
        // Back off continuation bytes so no character is split.
        while (n > 0 && ((unsigned char)src[n] & 0xC0) == 0x80) n--;
    }
    memcpy(dst, src, n);
    dst[n] = '\0';
    return cut;
}

static uint32_t fnv1a(const char *text) {
    uint32_t h = 2166136261u;
    for (const unsigned char *p = (const unsigned char *)text; *p != '\0'; p++) {
        h ^= *p;
        h *= 16777619u;
    }
    return h;
}

bool hk_parse_enabled(const char *text) {
    char lower[12];
    size_t n = 0;
    for (; text[n] != '\0' && n < sizeof(lower) - 1; n++) lower[n] = (char)tolower((unsigned char)text[n]);
    lower[n] = '\0';
    if (text[n] != '\0') return true;  // longer than any false word
    return !(strcmp(lower, "0") == 0 || strcmp(lower, "false") == 0 || strcmp(lower, "off") == 0 ||
             strcmp(lower, "disabled") == 0 || strcmp(lower, "no") == 0);
}

void hk_state_init(hk_state_t *s) {
    memset(s, 0, sizeof(*s));
    s->mode = HK_HOST_GENERIC;
    s->host_proto = 1;
    // The host polls both lists until it says otherwise.
    s->docker_meta.enabled = true;
    s->vm_meta.enabled = true;
}

bool hk_metric_live(const hk_metric_t *m, uint64_t now_ms) {
    return m->has && hk_since(now_ms, m->at_ms) < HK_METRIC_STALE_MS;
}

bool hk_work_stale(const hk_work_meta_t *m, uint64_t now_ms) {
    return m->has && hk_since(now_ms, m->at_ms) >= HK_WORK_STALE_MS;
}

// ---- Workloads ----------------------------------------------------------------------------------------------------

// The end of the next field: the first '|', else '=', else '/' (the host turns '|' into '/'). NULL when none.
static char *field_end(char *p) {
    char *e = strchr(p, '|');
    if (e == NULL) e = strchr(p, '=');
    if (e == NULL) e = strchr(p, '/');
    return e;
}

static void trim(char *text) {
    size_t n = strlen(text);
    while (n > 0 && isspace((unsigned char)text[n - 1])) text[--n] = '\0';
    size_t start = 0;
    while (isspace((unsigned char)text[start])) start++;
    if (start > 0) memmove(text, text + start, n - start + 1);
}

static bool status_is_running(const char *status) {
    char lower[48];
    size_t n = 0;
    for (; status[n] != '\0' && n < sizeof(lower) - 1; n++) lower[n] = (char)tolower((unsigned char)status[n]);
    lower[n] = '\0';
    // As the ESPHome firmware: "unhealthy" contains "healthy" and counts as running.
    return strstr(lower, "up") != NULL || strstr(lower, "running") != NULL || strstr(lower, "healthy") != NULL;
}

// Running first, then stopped, each in payload order. Returns the number written to out (at most max).
static int sort_docker(const hk_docker_item_t *parsed, int count, hk_docker_item_t *out, int max) {
    int n = 0;
    for (int pass = 0; pass < 2; pass++) {
        for (int i = 0; i < count && n < max; i++) {
            if (parsed[i].running == (pass == 0)) out[n++] = parsed[i];
        }
    }
    return n;
}

// Running, then paused, then the rest, each in payload order.
static int sort_vms(const hk_vm_item_t *parsed, int count, hk_vm_item_t *out, int max) {
    int n = 0;
    for (int pass = 0; pass < 3; pass++) {
        for (int i = 0; i < count && n < max; i++) {
            const int rank = parsed[i].kind == HK_VM_RUNNING ? 0 : parsed[i].kind == HK_VM_PAUSED ? 1 : 2;
            if (rank == pass) out[n++] = parsed[i];
        }
    }
    return n;
}

// Sets a VM's state key (lower-cased; "stopped" when empty), its kind, and its label (the host's, else one derived
// from the kind).
static void vm_set_state(hk_vm_item_t *v, const char *state, const char *label) {
    copy_text(v->state, sizeof(v->state), state[0] != '\0' ? state : "stopped");
    for (char *c = v->state; *c != '\0'; c++) *c = (char)tolower((unsigned char)*c);
    if (strcmp(v->state, "running") == 0) v->kind = HK_VM_RUNNING;
    else if (strcmp(v->state, "paused") == 0) v->kind = HK_VM_PAUSED;
    else if (strcmp(v->state, "stopped") == 0) v->kind = HK_VM_STOPPED;
    else v->kind = HK_VM_OTHER;
    static const char *const derived[] = {"Running", "Paused", "Stopped", "Unknown"};
    copy_text(v->label, sizeof(v->label), label[0] != '\0' ? label : derived[v->kind]);
}

int hk_parse_docker(const char *payload, hk_docker_item_t *out, int max) {
    static char buf[HB1_RX_LINE_MAX + 1];
    static hk_docker_item_t parsed[HK_WORK_MAX];
    copy_text(buf, sizeof(buf), payload);
    int count = 0;
    char *save = NULL;
    for (char *item = strtok_r(buf, ";", &save); item != NULL && count < HK_WORK_MAX;
         item = strtok_r(NULL, ";", &save)) {
        char *sep = field_end(item);
        const char *status = "--";
        if (sep != NULL) {
            *sep = '\0';
            status = sep + 1;
        }
        trim(item);
        if (item[0] == '\0') continue;
        hk_docker_item_t *d = &parsed[count++];
        d->name_cut = copy_text(d->name, sizeof(d->name), item);
        copy_text(d->status, sizeof(d->status), status);
        trim(d->status);
        if (d->status[0] == '\0') copy_text(d->status, sizeof(d->status), "--");
        d->running = status_is_running(d->status);
    }
    return sort_docker(parsed, count, out, max);
}

static int32_t parse_count(const char *text) {
    if (text[0] == '\0') return -1;
    char *end = NULL;
    const long v = strtol(text, &end, 10);
    if (end == text || *end != '\0' || v < 0 || v > 0x7FFFFFFF) return -1;
    return (int32_t)v;
}

int hk_parse_vms(const char *payload, hk_vm_item_t *out, int max) {
    static char buf[HB1_RX_LINE_MAX + 1];
    static hk_vm_item_t parsed[HK_WORK_MAX];
    copy_text(buf, sizeof(buf), payload);
    int count = 0;
    char *save = NULL;
    for (char *item = strtok_r(buf, ";", &save); item != NULL && count < HK_WORK_MAX;
         item = strtok_r(NULL, ";", &save)) {
        trim(item);
        if (item[0] == '\0' || strcmp(item, "-") == 0) continue;
        // Up to five fields: name, state key, vCPUs, memory MiB, state label.
        char empty[1] = "";
        char *fields[5] = {item, empty, empty, empty, empty};
        char *p = item;
        for (int f = 1; f < 5; f++) {
            char *e = field_end(p);
            if (e == NULL) break;
            *e = '\0';
            p = e + 1;
            fields[f] = p;
        }
        for (int f = 0; f < 5; f++) trim(fields[f]);
        if (fields[0][0] == '\0') continue;
        hk_vm_item_t *v = &parsed[count++];
        v->name_cut = copy_text(v->name, sizeof(v->name), fields[0]);
        v->vcpus = parse_count(fields[2]);
        v->mem_mib = parse_count(fields[3]);
        vm_set_state(v, fields[1], fields[4]);
    }
    return sort_vms(parsed, count, out, max);
}

// ---- Workloads, version 2 -----------------------------------------------------------------------------------------
// Base64 never holds ',' or ';', so the separators are unambiguous and every name survives exactly.

// Splits text at each ',' in place, keeping empty fields (",," is an unknown vCPU count, not a missing field).
// Fields past max are left joined to the last one; missing fields point at "". Returns the number found.
static int split_commas(char *text, char **fields, int max) {
    static char empty[1];
    int n = 0;
    fields[n++] = text;
    for (char *c = text; *c != '\0' && n < max; c++) {
        if (*c == ',') {
            *c = '\0';
            fields[n++] = c + 1;
        }
    }
    for (int i = n; i < max; i++) fields[i] = empty;
    return n;
}

// Decodes a base64 text field into dst (size bytes), cut at a character boundary. Returns false when it is not
// valid base64 (dst is then ""); *cut is set when the text was longer than dst holds.
static bool decode_field(const char *field, char *dst, size_t size, bool *cut) {
    // Room for the longest text a whole line could carry, so the decoder never cuts and copy_text can tell.
    static char wide[HB1_RX_LINE_MAX];
    if (cut != NULL) *cut = false;
    if (!hk_b64_decode_text(field, strlen(field), wide, sizeof(wide))) {
        dst[0] = '\0';
        return false;
    }
    const bool was_cut = copy_text(dst, size, wide);
    if (cut != NULL) *cut = was_cut;
    return true;
}

int hk_parse_docker_v2(const char *payload, hk_docker_item_t *out, int max) {
    static char buf[HB1_RX_LINE_MAX + 1];
    static hk_docker_item_t parsed[HK_WORK_MAX];
    copy_text(buf, sizeof(buf), payload);
    int count = 0;
    char *save = NULL;
    for (char *item = strtok_r(buf, ";", &save); item != NULL && count < HK_WORK_MAX;
         item = strtok_r(NULL, ";", &save)) {
        // name (b64), running 1/0, status text (b64)
        char *fields[3];
        split_commas(item, fields, 3);
        hk_docker_item_t *d = &parsed[count];
        memset(d, 0, sizeof(*d));
        if (!decode_field(fields[0], d->name, sizeof(d->name), &d->name_cut) || d->name[0] == '\0') continue;
        d->running = strcmp(fields[1], "1") == 0;
        decode_field(fields[2], d->status, sizeof(d->status), NULL);
        if (d->status[0] == '\0') copy_text(d->status, sizeof(d->status), "--");
        count++;
    }
    return sort_docker(parsed, count, out, max);
}

int hk_parse_vms_v2(const char *payload, hk_vm_item_t *out, int max) {
    static char buf[HB1_RX_LINE_MAX + 1];
    static hk_vm_item_t parsed[HK_WORK_MAX];
    copy_text(buf, sizeof(buf), payload);
    int count = 0;
    char *save = NULL;
    for (char *item = strtok_r(buf, ";", &save); item != NULL && count < HK_WORK_MAX;
         item = strtok_r(NULL, ";", &save)) {
        // name (b64), state key, vCPUs, memory MiB, state label (b64)
        char *fields[5];
        split_commas(item, fields, 5);
        hk_vm_item_t *v = &parsed[count];
        memset(v, 0, sizeof(*v));
        if (!decode_field(fields[0], v->name, sizeof(v->name), &v->name_cut) || v->name[0] == '\0') continue;
        v->vcpus = parse_count(fields[2]);
        v->mem_mib = parse_count(fields[3]);
        char label[sizeof(v->label)];
        decode_field(fields[4], label, sizeof(label), NULL);
        // Version 2's "shutoff" is version 1's "stopped": the same kind, pill and actions. "crashed" and "other"
        // fall to HK_VM_OTHER, as any unknown key does.
        vm_set_state(v, strcmp(fields[1], "shutoff") == 0 ? "stopped" : fields[1], label);
        count++;
    }
    return sort_vms(parsed, count, out, max);
}

// ---- Frames -------------------------------------------------------------------------------------------------------

static void set_metric(hk_metric_t *m, float value, uint64_t now_ms) {
    m->value = value;
    m->at_ms = now_ms;
    m->has = true;
    m->unknown = false;
}

// Reads a SYS value into *out. Returns false when the key is missing or empty. Empty from a version 1 host is ignored
// (the last value stays until it goes stale, as the ESPHome firmware had it); from a version 2 host it means the host
// could not read it, so the value goes at once and the pages show "--" (contracts/hb1/README.md "SYS, version 2").
static bool sys_value(const hk_state_t *s, const char *line, const char *key, hk_metric_t *m, uint64_t now, float *out) {
    if (!get(line, key)) return false;
    if (s_val[0] != '\0') {
        const float v = strtof(s_val, NULL);
        // "nan" and "inf" read as numbers; they would put garbage in the histories (a NaN cast to an integer).
        if (!isfinite(v)) return false;
        *out = v;
        return true;
    }
    if (s->host_proto >= 2) {
        m->has = false;
        m->unknown = true;
        m->at_ms = now;
    }
    return false;
}

static uint32_t on_hello(hk_state_t *s, const char *line, uint64_t now) {
    uint32_t ch = 0;
    if (get(line, "SESSION") && s_val[0] != '\0' && strcmp(s_val, s->session) != 0) {
        copy_text(s->session, sizeof(s->session), s_val);
        ch |= HK_CH_SESSION;
    }
    if (get(line, "REQ") && strcmp(s_val, "VIEW") == 0) ch |= HK_CH_REQ_VIEW;
    if (get(line, "HOSTNAME") && s_val[0] != '\0' && strcmp(s_val, s->host_name) != 0) {
        copy_text(s->host_name, sizeof(s->host_name), s_val);
        ch |= HK_CH_HOST;
    }
    if (get(line, "HOSTIP") && s_val[0] != '\0' && strcmp(s_val, s->host_ip) != 0) {
        copy_text(s->host_ip, sizeof(s->host_ip), s_val);
        ch |= HK_CH_HOST;
    }
    if (get(line, "PWR") && s_val[0] != '\0' && strcmp(s_val, s->power) != 0) {
        copy_text(s->power, sizeof(s->power), s_val);
        ch |= HK_CH_HOST;
    }
    // TIME and TZ (version 2): missing is no news, present but empty is "not known". TIME=0 counts as not known.
    if (get(line, "TIME")) {
        unsigned long unix_s = 0;
        s->host_time_known = hb1_get_u32(line, "TIME", &unix_s) && unix_s > 0;
        if (s->host_time_known) s->host_time_offset_ms = (int64_t)unix_s * 1000 - (int64_t)now;
    }
    if (get(line, "TZ")) {
        char *end = NULL;
        const long tz = strtol(s_val, &end, 10);
        // Real offsets run from UTC-12 to UTC+14; anything else is a broken value and is not kept.
        s->host_tz_known = s_val[0] != '\0' && end != s_val && *end == '\0' && tz >= -12 * 60 && tz <= 14 * 60;
        s->host_tz_minutes = s->host_tz_known ? (int16_t)tz : 0;
    }
    // Unlike the fields above, PROTO is read from every HELLO: a HELLO without it is a version 1 host (a Host Bridge
    // that went back to version 1, or an older one), so a missing field here means 1, not "no news".
    unsigned long proto = 0;
    s->host_proto = hb1_get_u32(line, "PROTO", &proto) && proto >= 1 ? (uint8_t)(proto > 255 ? 255 : proto) : 1;
    return ch;
}

static uint32_t on_sys(hk_state_t *s, const char *line, uint64_t now) {
    uint32_t ch = HK_CH_METRICS;
    if (get(line, "MODE") && s_val[0] != '\0') {
        const hk_host_mode_t mode = strcmp(s_val, "HOMEASSISTANT") == 0 ? HK_HOST_HOMEASSISTANT
                                    : strcmp(s_val, "UNRAID") == 0      ? HK_HOST_UNRAID
                                    : strcmp(s_val, "LINUX") == 0       ? HK_HOST_LINUX
                                    : strcmp(s_val, "MACOS") == 0       ? HK_HOST_MACOS
                                                                        : HK_HOST_GENERIC;
        if (mode != s->mode) {
            s->mode = mode;
            ch |= HK_CH_HOST;
        }
    }
    // WOLMAC and IFACE: present but empty clears them.
    if (get(line, "WOLMAC") && strcmp(s_val, s->wol_mac) != 0) {
        copy_text(s->wol_mac, sizeof(s->wol_mac), s_val);
        ch |= HK_CH_HOST;
    }
    if (get(line, "IFACE") && strcmp(s_val, s->iface) != 0) {
        copy_text(s->iface, sizeof(s->iface), s_val);
        ch |= HK_CH_HOST;
    }
    if (get(line, "TEMPAV") && s_val[0] != '\0') {
        s->temp_available = hk_parse_enabled(s_val);
        if (!s->temp_available) {
            s->temp.has = false;
            s->h_temp.started = false;
        }
    }
    if (get(line, "DISKTAV") && s_val[0] != '\0') {
        s->disk_temp_available = hk_parse_enabled(s_val);
        if (!s->disk_temp_available) {
            s->disk_temp.has = false;
            s->h_disk_temp.started = false;
        }
    }
    float v = 0.0f;
    if (sys_value(s, line, "CPU", &s->cpu, now, &v)) set_metric(&s->cpu, v, now);
    if (sys_value(s, line, "MEM", &s->mem, now, &v)) set_metric(&s->mem, v, now);
    if (sys_value(s, line, "UP", &s->uptime, now, &v)) set_metric(&s->uptime, v, now);
    if (sys_value(s, line, "DISKPCT", &s->disk_pct, now, &v)) set_metric(&s->disk_pct, v, now);
    // Temperatures count only while the host says the sensor exists.
    if (sys_value(s, line, "TEMP", &s->temp, now, &v) && s->temp_available) set_metric(&s->temp, v, now);
    if (sys_value(s, line, "DISK", &s->disk_temp, now, &v) && s->disk_temp_available) set_metric(&s->disk_temp, v, now);
    if (sys_value(s, line, "RX", &s->rx_kbps, now, &v)) {
        set_metric(&s->rx_kbps, v > 0.0f ? (v > 4294967040.0f ? 4294967040.0f : v) : 0.0f, now);
    }
    if (sys_value(s, line, "TX", &s->tx_kbps, now, &v)) {
        set_metric(&s->tx_kbps, v > 0.0f ? (v > 4294967040.0f ? 4294967040.0f : v) : 0.0f, now);
    }
    s->metrics_generation++;
    return ch;
}

static void set_enabled(hk_work_meta_t *m, bool enabled, uint32_t *ch, uint32_t bit) {
    if (m->enabled == enabled) return;
    m->enabled = enabled;
    if (!enabled) {
        m->has = false;
        m->at_ms = 0;
        m->hash = 0;
        m->count = 0;
    }
    m->generation++;
    *ch |= bit;
}

static void set_payload(hk_work_meta_t *m, uint64_t now, uint32_t *ch, uint32_t bit) {
    const uint32_t h = fnv1a(s_val);
    m->at_ms = now;
    if (!m->has || h != m->hash) {
        m->hash = h;
        m->generation++;
    }
    m->has = true;
    *ch |= bit;
}

static uint32_t on_work(hk_state_t *s, const char *line, uint64_t now) {
    uint32_t ch = 0;
    // As the ESPHome firmware: DOCKEN= with no value means enabled; VMSEN= with no value is ignored.
    if (get(line, "DOCKEN")) set_enabled(&s->docker_meta, hk_parse_enabled(s_val[0] != '\0' ? s_val : "1"), &ch, HK_CH_DOCKER);
    if (get(line, "VMSEN") && s_val[0] != '\0') set_enabled(&s->vm_meta, hk_parse_enabled(s_val), &ch, HK_CH_VMS);
    // A version 2 list (DOCK, VMS) wins over a version 1 one (DOCKTXT, VMSTXT) in the same frame; a host sends one
    // or the other.
    if (get(line, "DOCK")) {
        set_payload(&s->docker_meta, now, &ch, HK_CH_DOCKER);
        s->docker_meta.count = hk_parse_docker_v2(s_val, s->docker, HK_WORK_MAX);
    } else if (get(line, "DOCKTXT")) {
        set_payload(&s->docker_meta, now, &ch, HK_CH_DOCKER);
        s->docker_meta.count = hk_parse_docker(s_val, s->docker, HK_WORK_MAX);
    }
    if (get(line, "VMS")) {
        set_payload(&s->vm_meta, now, &ch, HK_CH_VMS);
        s->vm_meta.count = hk_parse_vms_v2(s_val, s->vms, HK_WORK_MAX);
    } else if (get(line, "VMSTXT")) {
        set_payload(&s->vm_meta, now, &ch, HK_CH_VMS);
        s->vm_meta.count = hk_parse_vms(s_val, s->vms, HK_WORK_MAX);
    }
    return ch;
}

static int8_t get_flag(const char *line, const char *key) {
    if (!get(line, key)) return -1;
    if (strcmp(s_val, "1") == 0) return 1;
    if (strcmp(s_val, "0") == 0) return 0;
    return -1;
}

static int64_t get_number(const char *line, const char *key) {
    unsigned long v = 0;
    return hb1_get_u32(line, key, &v) ? (int64_t)v : -1;
}

static void get_b64(const char *line, const char *key, char *out, size_t size) {
    const char *v = NULL;
    size_t len = 0;
    out[0] = '\0';
    if (hb1_find(line, key, &v, &len)) hk_b64_decode_text(v, len, out, size);
}

static uint32_t on_ai(hk_state_t *s, const char *line, uint64_t now) {
    hk_ai_t *a = &s->ai;
    a->has = true;
    a->at_ms = now;
    a->adopted = get_flag(line, "ADOPT");
    a->protect = get_flag(line, "PROTECT");
    a->vision_ok = get_flag(line, "VLM");
    a->index_ready = get_flag(line, "IDX");
    get_b64(line, "CONSOLE", a->console, sizeof(a->console));
    get(line, "VER");
    copy_text(a->version, sizeof(a->version), s_val);
    get_b64(line, "VLMNAME", a->vision_model, sizeof(a->vision_model));
    get_b64(line, "PROC", a->processors, sizeof(a->processors));
    a->uptime_s = get_number(line, "UP");
    a->captions_ok = get_number(line, "CAPOK");
    a->captions_failed = get_number(line, "CAPFAIL");
    a->caption_avg_ms = get_number(line, "CAPAVG");
    a->caption_last_ms = get_number(line, "CAPLAST");
    a->queue = get_number(line, "QUEUE");
    a->searches = get_number(line, "SEARCH");
    return HK_CH_AI;
}

static uint32_t on_aicap(hk_state_t *s, const char *line) {
    if (!get(line, "ID") || s_val[0] == '\0') return 0;
    // A caption already held is replaced where it is; a new one goes on top and the oldest drops off.
    int slot = -1;
    for (int i = 0; i < s->caption_count; i++) {
        if (strcmp(s->captions[i].id, s_val) == 0) slot = i;
    }
    if (slot < 0) {
        const int keep = s->caption_count < HK_CAPTIONS_MAX ? s->caption_count : HK_CAPTIONS_MAX - 1;
        memmove(&s->captions[1], &s->captions[0], (size_t)keep * sizeof(s->captions[0]));
        s->caption_count = keep + 1;
        slot = 0;
    }
    hk_caption_t *c = &s->captions[slot];
    copy_text(c->id, sizeof(c->id), s_val);
    const int64_t ts = get_number(line, "TS");
    c->ts = ts > 0 ? (uint32_t)ts : 0;
    const int64_t ms = get_number(line, "MS");
    c->ms = ms >= 0 && ms <= 0x7FFFFFFF ? (int32_t)ms : -1;
    get_b64(line, "CAM", c->camera, sizeof(c->camera));
    get_b64(line, "DESC", c->desc, sizeof(c->desc));
    get_b64(line, "TAGS", c->tags, sizeof(c->tags));
    s->captions_generation++;
    return HK_CH_CAPTIONS;
}

// T=ACK: the host's answer to a version 2 command. A frame without a numeric ID answers nothing and is ignored.
static uint32_t on_ack(hk_state_t *s, const char *line, uint64_t now) {
    unsigned long id = 0;
    if (!hb1_get_u32(line, "ID", &id)) return 0;
    hk_ack_t *a = &s->ack;
    a->has = true;
    a->id = (uint32_t)id;
    a->ok = get(line, "OK") && strcmp(s_val, "1") == 0;
    get_b64(line, "MSG", a->msg, sizeof(a->msg));
    a->at_ms = now;
    a->generation++;
    return HK_CH_ACK;
}

uint32_t hk_state_on_line(hk_state_t *s, const char *line, uint64_t now_ms) {
    if (line == NULL || line[0] == '\0') return 0;
    uint32_t ch = HK_CH_ACTIVITY;
    if (!s->host_seen) ch |= HK_CH_FIRST_LINE;
    s->host_seen = true;
    s->host_line_ms = now_ms;
    if (!hb1_is_frame(line)) return ch;

    ch |= HK_CH_HB1;
    s->hb1_seen = true;
    s->hb1_rx_ms = now_ms;
    unsigned long seq = 0;
    if (hb1_get_u32(line, "SEQ", &seq)) s->seq = (uint32_t)seq;

    char type[12];
    hb1_get(line, "T", type, sizeof(type));
    if (strcmp(type, "HELLO") == 0) ch |= on_hello(s, line, now_ms);
    else if (strcmp(type, "SYS") == 0) ch |= on_sys(s, line, now_ms);
    else if (strcmp(type, "WORK") == 0) ch |= on_work(s, line, now_ms);
    else if (strcmp(type, "AI") == 0) ch |= on_ai(s, line, now_ms);
    else if (strcmp(type, "AICAP") == 0) ch |= on_aicap(s, line);
    else if (strcmp(type, "ACK") == 0) ch |= on_ack(s, line, now_ms);
    // Any other type (SET, WIFI, GET, UPD, or one from a later host) is not state: the caller handles or ignores it.
    return ch;
}

// ---- The host's clock ---------------------------------------------------------------------------------------------

uint32_t hk_host_time_now(const hk_state_t *s, uint64_t now_ms) {
    if (!s->host_time_known) return 0;
    const int64_t ms = s->host_time_offset_ms + (int64_t)now_ms;
    return ms <= 0 ? 0 : ms / 1000 > 0xFFFFFFFFLL ? 0xFFFFFFFFu : (uint32_t)(ms / 1000);
}

void hk_time_breakdown(int64_t unix_s, int offset_minutes, hk_local_time_t *out) {
    const int64_t t = unix_s + (int64_t)offset_minutes * 60;
    int64_t days = t / 86400;
    int64_t secs = t % 86400;
    if (secs < 0) {
        secs += 86400;
        days--;
    }
    out->hour = (int)(secs / 3600);
    out->minute = (int)(secs / 60 % 60);
    out->second = (int)(secs % 60);
    out->weekday = (int)(((days % 7) + 11) % 7);  // 1 Jan 1970 was a Thursday
    // Days to civil date (Howard Hinnant's algorithm): eras of 400 years starting 1 March.
    const int64_t z = days + 719468;
    const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
    const int64_t doe = z - era * 146097;
    const int64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const int64_t mp = (5 * doy + 2) / 153;
    out->day = (int)(doy - (153 * mp + 2) / 5 + 1);
    out->month = (int)(mp < 10 ? mp + 3 : mp - 9);
    out->year = (int)(yoe + era * 400 + (out->month <= 2 ? 1 : 0));
}

bool hk_host_local_time(const hk_state_t *s, uint64_t now_ms, hk_local_time_t *out) {
    const uint32_t unix_s = hk_host_time_now(s, now_ms);
    if (unix_s == 0) return false;
    hk_time_breakdown((int64_t)unix_s, s->host_tz_known ? s->host_tz_minutes : 0, out);
    return true;
}

// ---- Once a second ------------------------------------------------------------------------------------------------

static void hist_push(hk_hist_t *h, const hk_metric_t *m, float scale, float max) {
    if (!m->has && !h->started) return;
    if (!h->started) {
        memset(h->v, 0, sizeof(h->v));
        h->started = true;
    }
    memmove(&h->v[0], &h->v[1], (HK_HIST_LEN - 1) * sizeof(h->v[0]));
    float v = m->value * scale;
    if (v < 0.0f) v = 0.0f;
    if (v > max) v = max;
    h->v[HK_HIST_LEN - 1] = (uint32_t)(v + 0.5f);
}

bool hk_state_tick_1s(hk_state_t *s, uint64_t now_ms) {
    // As the ESPHome firmware: once a metric has had a value its history keeps moving, repeating the last value.
    hist_push(&s->h_cpu, &s->cpu, 10.0f, 1000.0f);
    hist_push(&s->h_mem, &s->mem, 10.0f, 1000.0f);
    hist_push(&s->h_disk_pct, &s->disk_pct, 10.0f, 1000.0f);
    if (s->temp_available) hist_push(&s->h_temp, &s->temp, 10.0f, 1000.0f);
    if (s->disk_temp_available) hist_push(&s->h_disk_temp, &s->disk_temp, 10.0f, 1000.0f);
    hist_push(&s->h_rx, &s->rx_kbps, 1.0f, 4294967040.0f);
    hist_push(&s->h_tx, &s->tx_kbps, 1.0f, 4294967040.0f);

    if (s->hb1_seen && hk_since(now_ms, s->hb1_rx_ms) > HK_HB1_RX_TIMEOUT_MS) {
        s->hb1_seen = false;
        return true;
    }
    return false;
}
