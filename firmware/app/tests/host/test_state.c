// hk_state: frames into the snapshot, workloads, Keystone, histories (behaviour.md sections 2, 4, 5).
#include <stdlib.h>

#include "hb1.h"
#include "hk_b64.h"
#include "hk_state.h"
#include "hk_test.h"
#include "hk_vectors.h"

static hk_state_t S;

static const char *vec(const char *name) {
    for (int i = 0; i < HK_VEC_PARSE_COUNT; i++) {
        if (strcmp(HK_VEC_PARSE[i].name, name) == 0) return HK_VEC_PARSE[i].line;
    }
    fprintf(stderr, "no vector %s\n", name);
    exit(2);
}

static void test_every_vector_line_is_accepted(void) {
    hk_state_init(&S);
    for (int i = 0; i < HK_VEC_PARSE_COUNT; i++) {
        const uint32_t ch = hk_state_on_line(&S, HK_VEC_PARSE[i].line, 1000 + (uint64_t)i);
        CHECK((ch & HK_CH_ACTIVITY) != 0);
        CHECK((ch & HK_CH_HB1) != 0);
    }
    CHECK(S.host_seen);
}

static void test_hello(void) {
    hk_state_init(&S);
    uint32_t ch = hk_state_on_line(&S, vec("hello_first"), 100);
    CHECK((ch & HK_CH_FIRST_LINE) != 0);
    CHECK((ch & HK_CH_SESSION) != 0);
    CHECK((ch & HK_CH_REQ_VIEW) != 0);
    CHECK_STR(S.session, "7F3A21C0");
    CHECK_STR(S.host_name, "host-a");
    CHECK_STR(S.host_ip, "192.0.2.10");
    CHECK_STR(S.power, "RUNNING");
    CHECK_INT(S.seq, 1);
    ch = hk_state_on_line(&S, vec("hello_steady"), 200);
    CHECK((ch & (HK_CH_FIRST_LINE | HK_CH_SESSION | HK_CH_REQ_VIEW)) == 0);
    CHECK_STR(S.host_ip, "192.0.2.10");  // a HELLO without HOSTIP keeps the last one
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=2|SESSION=NEW1", 300);
    CHECK_STR(S.session, "NEW1");
}

static void test_sys(void) {
    hk_state_init(&S);
    CHECK(!S.temp_available);
    hk_state_on_line(&S, vec("sys_generic"), 5000);
    CHECK_NEAR(S.cpu.value, 12.3f);
    CHECK_NEAR(S.mem.value, 67.8f);
    CHECK(S.temp_available);
    CHECK(S.temp.has);
    CHECK_NEAR(S.temp.value, 45.6f);
    CHECK_NEAR(S.disk_temp.value, 51.2f);
    CHECK_NEAR(S.disk_pct.value, 73.4f);
    CHECK_NEAR(S.uptime.value, 1234.0f);
    CHECK_NEAR(S.rx_kbps.value, 10.0f);
    CHECK_NEAR(S.tx_kbps.value, 20.0f);
    CHECK_STR(S.iface, "eth0");
    CHECK_STR(S.wol_mac, "02:00:00:00:00:01");
    CHECK_INT(S.mode, HK_HOST_GENERIC);
    CHECK(hk_metric_live(&S.cpu, 5000 + 14999));
    CHECK(!hk_metric_live(&S.cpu, 5000 + 15000));

    // Unavailable temperatures drop their data; present-but-empty WOLMAC and IFACE clear them.
    hk_state_on_line(&S, vec("sys_no_temps_no_mac"), 6000);
    CHECK(!S.temp_available);
    CHECK(!S.temp.has);
    CHECK(!S.disk_temp.has);
    CHECK_STR(S.wol_mac, "");
    CHECK_STR(S.iface, "");
    CHECK_INT(S.mode, HK_HOST_UNRAID);

    // Version 1 (no HELLO with PROTO=2): a value sent empty is ignored and the last one stays until it goes stale.
    hk_state_init(&S);
    hk_state_on_line(&S, vec("sys_generic"), 5000);
    hk_state_on_line(&S, "HB1|T=SYS|CPU=|MEM=|TEMP=|DISK=|DISKPCT=|RX=|TX=|UP=", 6000);
    CHECK(S.cpu.has && S.mem.has && S.temp.has && S.disk_temp.has && S.disk_pct.has && S.rx_kbps.has);
    CHECK(!S.cpu.unknown);
    CHECK_NEAR(S.cpu.value, 12.3f);
    CHECK_INT(S.cpu.at_ms, 5000);

    // TEMP is ignored while the sensor is unavailable; DISK= does not match DISKTAV=.
    hk_state_init(&S);
    hk_state_on_line(&S, "HB1|T=SYS|TEMP=50.0", 1);
    CHECK(!S.temp.has);
    hk_state_on_line(&S, vec("prefix_keys"), 2);
    CHECK(S.disk_temp_available);
    CHECK_NEAR(S.disk_temp.value, 41.0f);
    CHECK(!S.temp_available);
    CHECK(!S.cpu.has);

    // Negative throughput reads as 0; an absent MODE changes nothing; HOMEASSISTANT mode.
    hk_state_on_line(&S, "HB1|T=SYS|RX=-5|MODE=HOMEASSISTANT", 3);
    CHECK_NEAR(S.rx_kbps.value, 0.0f);
    CHECK_INT(S.mode, HK_HOST_HOMEASSISTANT);
    hk_state_on_line(&S, "HB1|T=SYS|CPU=1", 4);
    CHECK_INT(S.mode, HK_HOST_HOMEASSISTANT);
    // LINUX and MACOS (contract vectors); a value the display does not know is GENERIC.
    hk_state_on_line(&S, vec("sys_macos"), 5);
    CHECK_INT(S.mode, HK_HOST_MACOS);
    hk_state_on_line(&S, vec("sys_linux"), 6);
    CHECK_INT(S.mode, HK_HOST_LINUX);
    hk_state_on_line(&S, "HB1|T=SYS|MODE=PLAN9", 7);
    CHECK_INT(S.mode, HK_HOST_GENERIC);
    // The flag words, any case.
    CHECK(!hk_parse_enabled("OFF"));
    CHECK(!hk_parse_enabled("Disabled"));
    CHECK(!hk_parse_enabled("no"));
    CHECK(hk_parse_enabled("1"));
    CHECK(hk_parse_enabled("yes"));
}

static void test_work_vectors(void) {
    hk_state_init(&S);
    hk_state_on_line(&S, vec("work_sanitized"), 100);
    CHECK_INT(S.docker_meta.count, 2);
    CHECK_STR(S.docker[0].name, "alpha");
    CHECK_STR(S.docker[0].status, "up");
    CHECK(S.docker[0].running);
    CHECK_STR(S.docker[1].name, "bravo");
    CHECK(!S.docker[1].running);
    CHECK_INT(S.vm_meta.count, 1);
    CHECK_STR(S.vms[0].name, "vm-a");
    CHECK_INT(S.vms[0].kind, HK_VM_RUNNING);
    CHECK_INT(S.vms[0].vcpus, 2);
    CHECK_INT(S.vms[0].mem_mib, 2048);
    CHECK_STR(S.vms[0].label, "Running");
    CHECK(!hk_work_stale(&S.docker_meta, 100 + 29999));
    CHECK(hk_work_stale(&S.docker_meta, 100 + 30000));

    // The same payload again refreshes the time but not the generation; a new one moves it.
    const uint32_t gen = S.docker_meta.generation;
    hk_state_on_line(&S, vec("work_sanitized"), 200);
    CHECK_INT(S.docker_meta.generation, gen);
    CHECK_INT(S.docker_meta.at_ms, 200);
    hk_state_on_line(&S, "HB1|T=WORK|DOCKTXT=alpha/down", 300);
    CHECK_INT(S.docker_meta.generation, gen + 1);

    hk_state_on_line(&S, vec("work_disabled"), 400);
    CHECK(!S.docker_meta.enabled);
    CHECK(!S.vm_meta.enabled);
    CHECK_INT(S.docker_meta.count, 0);
    CHECK_INT(S.vm_meta.count, 0);

    // DOCKEN= with no value means enabled; VMSEN= with no value is ignored.
    hk_state_on_line(&S, "HB1|T=WORK|DOCKEN=|VMSEN=", 500);
    CHECK(S.docker_meta.enabled);
    CHECK(!S.vm_meta.enabled);
}

static void test_docker_parsing(void) {
    hk_docker_item_t d[HK_WORK_MAX];
    int n = hk_parse_docker("s1/exited;r1/Up 3 hours;s2/stopped;r2/healthy;r3|running", d, HK_WORK_MAX);
    CHECK_INT(n, 5);
    CHECK_STR(d[0].name, "r1");
    CHECK_STR(d[1].name, "r2");
    CHECK_STR(d[2].name, "r3");
    CHECK_STR(d[3].name, "s1");
    CHECK_STR(d[4].name, "s2");
    // The separator is the first '|', else '=', else '/'; no separator means status "--"; empty names are skipped.
    n = hk_parse_docker("a=up;;/x;b;c/;web/api/up", d, HK_WORK_MAX);
    CHECK_INT(n, 4);
    CHECK_STR(d[0].name, "a");
    CHECK_STR(d[1].name, "web");       // today's rule: a name holding '/' is cut there...
    CHECK_STR(d[1].status, "api/up");
    CHECK(d[1].running);               // ...and the rest, holding "up", reads as running
    CHECK_STR(d[2].name, "b");
    CHECK_STR(d[2].status, "--");
    CHECK_STR(d[3].name, "c");
    CHECK_STR(d[3].status, "--");
    // "unhealthy" counts as running, as the ESPHome firmware had it.
    n = hk_parse_docker("x/unhealthy", d, HK_WORK_MAX);
    CHECK(d[0].running);
    // Names up to 127 bytes are kept whole; a longer one is cut on a character boundary and marked.
    char long_name[400];
    memset(long_name, 'a', 126);
    strcpy(long_name + 126, "\xC3\xA9/up;short/up");   // 126 'a' then "é" (2 bytes) makes 128 bytes
    n = hk_parse_docker(long_name, d, HK_WORK_MAX);
    CHECK_INT(n, 2);
    CHECK(d[0].name_cut);
    CHECK_INT(strlen(d[0].name), 126);                     // the "é" did not fit whole, so it was dropped
    CHECK(!d[1].name_cut);
    CHECK_STR(d[1].name, "short");
    memset(long_name, 'b', 127);
    strcpy(long_name + 127, "/running");
    n = hk_parse_docker(long_name, d, HK_WORK_MAX);
    CHECK(!d[0].name_cut);
    CHECK_INT(strlen(d[0].name), 127);
    // At most 32 items.
    char big[2048] = "";
    for (int i = 0; i < 40; i++) {
        char item[24];
        snprintf(item, sizeof(item), "c%d/up;", i);
        strcat(big, item);
    }
    CHECK_INT(hk_parse_docker(big, d, HK_WORK_MAX), 32);
    CHECK_INT(hk_parse_docker(big, d, 10), 10);
}

static void test_vm_parsing(void) {
    hk_vm_item_t v[HK_WORK_MAX];
    const int n = hk_parse_vms("v1/paused;v2/running/4/8192;-;v3/crashed/1/512/Crashed;v4;v5/RUNNING/x/1", v, HK_WORK_MAX);
    CHECK_INT(n, 5);
    CHECK_STR(v[0].name, "v2");
    CHECK_INT(v[0].vcpus, 4);
    CHECK_INT(v[0].mem_mib, 8192);
    CHECK_STR(v[1].name, "v5");
    CHECK_INT(v[1].vcpus, -1);
    CHECK_INT(v[1].mem_mib, 1);
    CHECK_STR(v[2].name, "v1");
    CHECK_STR(v[2].label, "Paused");
    CHECK_STR(v[3].name, "v3");
    CHECK_INT(v[3].kind, HK_VM_OTHER);
    CHECK_STR(v[3].label, "Crashed");
    CHECK_STR(v[4].name, "v4");
    CHECK_STR(v[4].state, "stopped");
    CHECK_STR(v[4].label, "Stopped");
    CHECK_INT(v[4].vcpus, -1);
}

static void test_keystone_status(void) {
    for (int i = 0; i < HK_VEC_AI_COUNT; i++) {
        const hk_vec_ai_t *w = &HK_VEC_AI[i];
        hk_state_init(&S);
        const uint32_t ch = hk_state_on_line(&S, w->line, 10);
        CHECK((ch & HK_CH_AI) != 0);
        CHECK(S.ai.has);
        CHECK_STR(S.ai.console, w->console);
        CHECK_STR(S.ai.version, w->version);
        CHECK_STR(S.ai.vision_model, w->vision_model);
        CHECK_STR(S.ai.processors, w->processors);
        CHECK_INT(S.ai.adopted, w->adopted);
        CHECK_INT(S.ai.protect, w->protect);
        CHECK_INT(S.ai.vision_ok, w->vision_ok);
        CHECK_INT(S.ai.index_ready, w->index_ready);
        CHECK_INT(S.ai.uptime_s, w->uptime_s);
        CHECK_INT(S.ai.captions_ok, w->captions_ok);
        CHECK_INT(S.ai.captions_failed, w->captions_failed);
        CHECK_INT(S.ai.caption_avg_ms, w->caption_avg_ms);
        CHECK_INT(S.ai.caption_last_ms, w->caption_last_ms);
        CHECK_INT(S.ai.queue, w->queue);
        CHECK_INT(S.ai.searches, w->searches);
    }
}

static void test_keystone_captions(void) {
    for (int i = 0; i < HK_VEC_CAPTIONS_COUNT; i++) {
        const hk_vec_caption_t *w = &HK_VEC_CAPTIONS[i];
        hk_state_init(&S);
        CHECK((hk_state_on_line(&S, w->line, 10) & HK_CH_CAPTIONS) != 0);
        CHECK_INT(S.caption_count, 1);
        CHECK_STR(S.captions[0].id, w->id);
        CHECK_STR(S.captions[0].camera, w->camera);
        CHECK_STR(S.captions[0].desc, w->desc);
        CHECK_STR(S.captions[0].tags, w->tags);
        CHECK_INT(S.captions[0].ts, w->ts);
        CHECK_INT(S.captions[0].ms, w->ms);
    }
    // Ten kept, newest first; a caption already held is replaced in place.
    hk_state_init(&S);
    for (int i = 0; i < 12; i++) {
        char line[96];
        snprintf(line, sizeof(line), "HB1|T=AICAP|ID=e%02d|TS=%d|DESC=YQ==", i, 1000 + i);
        hk_state_on_line(&S, line, (uint64_t)i);
    }
    CHECK_INT(S.caption_count, HK_CAPTIONS_MAX);
    CHECK_STR(S.captions[0].id, "e11");
    CHECK_STR(S.captions[9].id, "e02");
    hk_state_on_line(&S, "HB1|T=AICAP|ID=e05|DESC=Yg==", 50);
    CHECK_INT(S.caption_count, HK_CAPTIONS_MAX);
    CHECK_STR(S.captions[6].id, "e05");
    CHECK_STR(S.captions[6].desc, "b");
    // No ID: ignored.
    CHECK((hk_state_on_line(&S, "HB1|T=AICAP|DESC=YQ==", 60) & HK_CH_CAPTIONS) == 0);
}

static void test_base64(void) {
    char out[16];
    CHECK(hk_b64_decode_text("aGVsbG8=", 8, out, sizeof(out)));
    CHECK_STR(out, "hello");
    CHECK(hk_b64_decode_text("", 0, out, sizeof(out)));
    CHECK_STR(out, "");
    CHECK(!hk_b64_decode_text("aGVsbG8", 7, out, sizeof(out)));     // not a multiple of 4
    CHECK(!hk_b64_decode_text("aGV$bG8=", 8, out, sizeof(out)));    // bad character
    CHECK(!hk_b64_decode_text("aG=sbG8=", 8, out, sizeof(out)));    // padding in the middle
    CHECK(!hk_b64_decode_text("AAAA", 4, out, sizeof(out)));        // NUL bytes
    // Cut to fit at a character boundary: "a" then a four-byte emoji.
    CHECK(hk_b64_decode_text("YfCfmIA=", 8, out, 4));
    CHECK_STR(out, "a");
    CHECK(hk_b64_decode_text("YfCfmIA=", 8, out, 6));
    CHECK_STR(out, "a\xF0\x9F\x98\x80");
}

static void test_history_and_timeout(void) {
    hk_state_init(&S);
    hk_state_tick_1s(&S, 1000);
    CHECK(!S.h_cpu.started);  // nothing before the first value
    hk_state_on_line(&S, "HB1|T=SYS|CPU=12.3|TEMPAV=0|TEMP=40|RX=900", 1500);
    hk_state_tick_1s(&S, 2000);
    hk_state_tick_1s(&S, 3000);
    CHECK(S.h_cpu.started);
    CHECK_INT(S.h_cpu.v[HK_HIST_LEN - 1], 123);
    CHECK_INT(S.h_cpu.v[HK_HIST_LEN - 2], 123);
    CHECK_INT(S.h_cpu.v[HK_HIST_LEN - 3], 0);
    CHECK_INT(S.h_rx.v[HK_HIST_LEN - 1], 900);
    CHECK(!S.h_temp.started);
    // HB1 times out 18 s after the last frame; a non-HB1 line is activity but not HB1.
    CHECK(S.hb1_seen);
    CHECK(!hk_state_tick_1s(&S, 1500 + 18000));
    CHECK(hk_state_tick_1s(&S, 1500 + 18001));
    CHECK(!S.hb1_seen);
    const uint32_t ch = hk_state_on_line(&S, "I (1) some log line", 20000);
    CHECK((ch & HK_CH_ACTIVITY) != 0);
    CHECK((ch & HK_CH_HB1) == 0);
    CHECK(!S.hb1_seen);
    CHECK_INT(S.host_line_ms, 20000);
    CHECK_INT(hk_state_on_line(&S, "", 20001), 0);
}

int main(void) {
    RUN(test_every_vector_line_is_accepted);
    RUN(test_hello);
    RUN(test_sys);
    RUN(test_work_vectors);
    RUN(test_docker_parsing);
    RUN(test_vm_parsing);
    RUN(test_keystone_status);
    RUN(test_keystone_captions);
    RUN(test_base64);
    RUN(test_history_and_timeout);
    return hk_test_finish("test_state");
}
