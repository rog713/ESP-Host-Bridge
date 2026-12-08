// HB1 version 2 (contracts/hb1/README.md "Version 2", vectors frames.json "v2"): HELLO PROTO and the host's clock,
// the base64 work lists, ACK; and the display's side, commands and NET in both versions (hk_cmd).
#include <stdlib.h>

#include "hb1.h"
#include "hk_b64.h"
#include "hk_cmd.h"
#include "hk_state.h"
#include "hk_test.h"
#include "hk_vectors.h"

static hk_state_t S;

static const char *v2_line(const char *name) {
    for (int i = 0; i < (int)(sizeof(HK_VEC_V2) / sizeof(HK_VEC_V2[0])); i++) {
        if (strcmp(HK_VEC_V2[i].name, name) == 0) return HK_VEC_V2[i].line;
    }
    fprintf(stderr, "no v2 vector %s\n", name);
    exit(2);
}

#define COUNT(table) ((int)(sizeof(table) / sizeof(table[0])))

static void test_every_v2_host_frame_is_accepted(void) {
    // Frames from the display (CMD, NET) are not state: they count as HB1 activity and change nothing else.
    hk_state_init(&S);
    for (int i = 0; i < COUNT(HK_VEC_V2); i++) {
        const uint32_t ch = hk_state_on_line(&S, HK_VEC_V2[i].line, 1000 + (uint64_t)i);
        CHECK((ch & HK_CH_HB1) != 0);
    }
}

static void test_hello_proto(void) {
    hk_state_init(&S);
    CHECK_INT(S.host_proto, 1);  // until a HELLO says otherwise
    for (int i = 0; i < COUNT(HK_VEC_V2_HELLO); i++) {
        hk_state_on_line(&S, HK_VEC_V2_HELLO[i].line, 100);
        CHECK_INT(S.host_proto, HK_VEC_V2_HELLO[i].proto);
    }
    // A HELLO without PROTO is a version 1 host, whatever came before.
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=2|SESSION=7F3A21C0|HOSTNAME=host-a|PWR=RUNNING", 200);
    CHECK_INT(S.host_proto, 1);
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=3|PROTO=3", 300);
    CHECK_INT(S.host_proto, 3);
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=4|PROTO=x", 400);
    CHECK_INT(S.host_proto, 1);
    // Other frames leave it alone.
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=5|PROTO=2", 500);
    hk_state_on_line(&S, "HB1|T=SYS|SEQ=6|CPU=1.0", 600);
    CHECK_INT(S.host_proto, 2);
}

static void test_host_clock(void) {
    hk_state_init(&S);
    hk_local_time_t lt;
    CHECK_INT(hk_host_time_now(&S, 5000), 0);
    CHECK(!hk_host_local_time(&S, 5000, &lt));
    for (int i = 0; i < COUNT(HK_VEC_V2_HELLO); i++) {
        hk_state_init(&S);
        hk_state_on_line(&S, HK_VEC_V2_HELLO[i].line, 5000);
        CHECK_INT(hk_host_time_now(&S, 5000), HK_VEC_V2_HELLO[i].time);
        CHECK_INT(S.host_tz_known, HK_VEC_V2_HELLO[i].has_tz);
        CHECK_INT(S.host_tz_minutes, HK_VEC_V2_HELLO[i].tz_minutes);
    }
    // The vector: TIME=1796400000 is Friday 4 Dec 2026 16:00:00 UTC; TZ=-360 makes it 10:00 local.
    hk_state_init(&S);
    hk_state_on_line(&S, v2_line("hello_v2"), 5000);
    CHECK_INT(hk_host_time_now(&S, 5999), 1796400000);
    CHECK_INT(hk_host_time_now(&S, 6000), 1796400001);
    // The clock runs on from the display's uptime between HELLOs, and while the host is quiet.
    CHECK_INT(hk_host_time_now(&S, 5000 + 3600000), 1796400000 + 3600);
    CHECK(hk_host_local_time(&S, 5000 + 90061000, &lt));  // one day, one hour, one minute, one second later
    CHECK_INT(lt.year, 2026);
    CHECK_INT(lt.month, 12);
    CHECK_INT(lt.day, 5);
    CHECK_INT(lt.hour, 11);
    CHECK_INT(lt.minute, 1);
    CHECK_INT(lt.second, 1);
    CHECK_INT(lt.weekday, 6);  // Saturday
    // A HELLO without TIME or TZ is no news; empty fields make them unknown; a broken TZ is not kept.
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=2|PROTO=2", 6000);
    CHECK_INT(hk_host_time_now(&S, 6000), 1796400001);
    CHECK(S.host_tz_known);
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=3|PROTO=2|TIME=1796400100|TZ=600", 7000);
    CHECK_INT(hk_host_time_now(&S, 7000), 1796400100);
    CHECK(hk_host_local_time(&S, 7000, &lt));
    CHECK_INT(lt.hour, 2);   // 16:01:40 UTC + 10 h = 02:01:40 next day
    CHECK_INT(lt.day, 5);
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=4|PROTO=2|TZ=+2000", 8000);
    CHECK(!S.host_tz_known);
    CHECK(hk_host_local_time(&S, 7000, &lt));
    CHECK_INT(lt.hour, 16);  // UTC when no TZ is known
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=5|PROTO=2|TIME=", 9000);
    CHECK_INT(hk_host_time_now(&S, 9000), 0);
    CHECK(!hk_host_local_time(&S, 9000, &lt));

    // Breakdown edges: the epoch, a leap day, a negative offset across midnight and New Year.
    hk_time_breakdown(0, 0, &lt);
    CHECK(lt.year == 1970 && lt.month == 1 && lt.day == 1 && lt.hour == 0 && lt.weekday == 4);
    hk_time_breakdown(1709208000, 0, &lt);  // 2024-02-29 12:00:00 UTC
    CHECK(lt.year == 2024 && lt.month == 2 && lt.day == 29 && lt.hour == 12 && lt.weekday == 4);
    hk_time_breakdown(1767225600, -300, &lt);  // 2026-01-01 00:00 UTC is 31 Dec 2025 19:00 at UTC-5
    CHECK(lt.year == 2025 && lt.month == 12 && lt.day == 31 && lt.hour == 19 && lt.weekday == 3);
}

static void test_sys_empty_values(void) {
    // Version 2: a value sent empty is one the host could not read; it goes at once.
    hk_state_init(&S);
    hk_state_on_line(&S, v2_line("hello_v2"), 100);
    hk_state_on_line(&S, "HB1|T=SYS|CPU=12.5|MEM=40.0|TEMPAV=1|TEMP=50.0|DISKTAV=1|DISK=38.0|DISKPCT=60.0|RX=10|TX=20|UP=99",
                     1000);
    CHECK(S.cpu.has && S.mem.has && S.temp.has && S.disk_temp.has && S.disk_pct.has && S.rx_kbps.has && S.tx_kbps.has);
    hk_state_on_line(&S, "HB1|T=SYS|CPU=|MEM=41.0|TEMP=|DISK=|DISKPCT=|RX=|TX=|UP=", 2000);
    CHECK(!S.cpu.has);
    CHECK(S.cpu.unknown);
    CHECK(!hk_metric_live(&S.cpu, 2000));
    CHECK(S.mem.has);  // sent with a value: kept
    CHECK(!S.mem.unknown);
    CHECK_NEAR(S.mem.value, 41.0f);
    CHECK(!S.temp.has && S.temp.unknown);
    CHECK(!S.disk_temp.has && !S.disk_pct.has && !S.rx_kbps.has && !S.tx_kbps.has && !S.uptime.has);
    CHECK(S.temp_available);  // the sensor still exists: only this reading is missing
    // A missing field is still no news; a value again clears the unknown mark.
    hk_state_on_line(&S, "HB1|T=SYS|MEM=42.0", 3000);
    CHECK(!S.cpu.has);
    hk_state_on_line(&S, "HB1|T=SYS|CPU=7.0", 4000);
    CHECK(S.cpu.has);
    CHECK(!S.cpu.unknown);
    CHECK_NEAR(S.cpu.value, 7.0f);

    // Version 1 (a HELLO without PROTO): empty is ignored and the last value stays, as before.
    hk_state_on_line(&S, "HB1|T=HELLO|SEQ=9|SESSION=7F3A21C0|HOSTNAME=host-a|PWR=RUNNING", 5000);
    hk_state_on_line(&S, "HB1|T=SYS|CPU=|TEMP=|RX=", 5000);
    CHECK(S.cpu.has);
    CHECK(!S.cpu.unknown);
    CHECK_NEAR(S.cpu.value, 7.0f);
    CHECK(hk_metric_live(&S.cpu, 5000));
}

static void test_work_lists(void) {
    for (int w = 0; w < COUNT(HK_VEC_V2_WORK); w++) {
        const char *name = HK_VEC_V2_WORK[w].name;
        hk_state_init(&S);
        // Something there first, so an empty list has to clear it.
        hk_state_on_line(&S, "HB1|T=WORK|DOCKEN=1|DOCKTXT=old/up|VMSEN=1|VMSTXT=oldvm/running", 50);
        const uint32_t ch = hk_state_on_line(&S, HK_VEC_V2_WORK[w].line, 100);
        if (HK_VEC_V2_WORK[w].docker_count >= 0) {
            CHECK((ch & HK_CH_DOCKER) != 0);
            CHECK_INT(S.docker_meta.count, HK_VEC_V2_WORK[w].docker_count);
            CHECK(S.docker_meta.has);
            CHECK_INT(S.docker_meta.at_ms, 100);
        }
        if (HK_VEC_V2_WORK[w].vms_count >= 0) CHECK_INT(S.vm_meta.count, HK_VEC_V2_WORK[w].vms_count);
        if (HK_VEC_V2_WORK[w].docker_enabled >= 0) CHECK_INT(S.docker_meta.enabled, HK_VEC_V2_WORK[w].docker_enabled);
        if (HK_VEC_V2_WORK[w].vms_enabled >= 0) CHECK_INT(S.vm_meta.enabled, HK_VEC_V2_WORK[w].vms_enabled);
        // The items, in the vector's order (which is already the display's order) and exactly as written there.
        int d = 0;
        for (int i = 0; i < COUNT(HK_VEC_V2_DOCKER); i++) {
            if (strcmp(HK_VEC_V2_DOCKER[i].work, name) != 0) continue;
            CHECK_STR(S.docker[d].name, HK_VEC_V2_DOCKER[i].name);
            CHECK_INT(S.docker[d].running, HK_VEC_V2_DOCKER[i].running);
            CHECK_STR(S.docker[d].status, HK_VEC_V2_DOCKER[i].status);
            CHECK(!S.docker[d].name_cut);
            d++;
        }
        int v = 0;
        for (int i = 0; i < COUNT(HK_VEC_V2_VMS); i++) {
            if (strcmp(HK_VEC_V2_VMS[i].work, name) != 0) continue;
            const char *state = HK_VEC_V2_VMS[i].state;
            CHECK_STR(S.vms[v].name, HK_VEC_V2_VMS[i].name);
            CHECK_INT(S.vms[v].vcpus, HK_VEC_V2_VMS[i].vcpus);
            CHECK_INT(S.vms[v].mem_mib, HK_VEC_V2_VMS[i].mem_mib);
            CHECK_STR(S.vms[v].label, HK_VEC_V2_VMS[i].label);
            // shutoff is shown as stopped; the other keys keep their names.
            CHECK_STR(S.vms[v].state, strcmp(state, "shutoff") == 0 ? "stopped" : state);
            const hk_vm_kind_t kind = strcmp(state, "running") == 0   ? HK_VM_RUNNING
                                      : strcmp(state, "paused") == 0  ? HK_VM_PAUSED
                                      : strcmp(state, "shutoff") == 0 ? HK_VM_STOPPED
                                                                      : HK_VM_OTHER;
            CHECK_INT(S.vms[v].kind, kind);
            v++;
        }
    }
    // The same payload again keeps the generation; DOCK wins over DOCKTXT in one frame.
    hk_state_init(&S);
    hk_state_on_line(&S, v2_line("work_v2"), 100);
    const uint32_t gen = S.docker_meta.generation;
    hk_state_on_line(&S, v2_line("work_v2"), 200);
    CHECK_INT(S.docker_meta.generation, gen);
    hk_state_on_line(&S, "HB1|T=WORK|DOCKTXT=a/up;b/up|DOCK=d2ViLzE=,1,", 300);  // "web/1"
    CHECK_INT(S.docker_meta.count, 1);
    CHECK_STR(S.docker[0].name, "web/1");
    CHECK_STR(S.docker[0].status, "--");  // empty status text
}

static void test_work_v2_awkward_items(void) {
    hk_docker_item_t d[HK_WORK_MAX];
    hk_vm_item_t v[HK_WORK_MAX];
    // Bad base64 or an empty name skips the item; running is only "1"; stopped items sort after running ones.
    int n = hk_parse_docker_v2("bm9wZQ,1,;,1,;YQ==,yes,;Yg==,1,dXA=;;", d, HK_WORK_MAX);
    CHECK_INT(n, 2);
    CHECK_STR(d[0].name, "b");
    CHECK(d[0].running);
    CHECK_STR(d[0].status, "up");
    CHECK_STR(d[1].name, "a");
    CHECK(!d[1].running);
    CHECK_INT(hk_parse_docker_v2("", d, HK_WORK_MAX), 0);
    // Names over 127 bytes are cut on a character boundary and marked.
    char name[200];
    memset(name, 'a', 126);
    strcpy(name + 126, "\xC3\xA9xyz");  // 126 'a', "é" (2 bytes): the "é" does not fit whole
    char payload[400];
    hk_b64_encode(name, strlen(name), payload, sizeof(payload));
    strcat(payload, ",1,");
    n = hk_parse_docker_v2(payload, d, HK_WORK_MAX);
    CHECK_INT(n, 1);
    CHECK(d[0].name_cut);
    CHECK_INT(strlen(d[0].name), 126);
    // VMs: unknown counts, a state key never seen before, no label (derived), crashed is "other".
    n = hk_parse_vms_v2("dg==,crashed,1,512,;dw==,weird,,,;eA==,paused,x,-1,", v, HK_WORK_MAX);
    CHECK_INT(n, 3);
    CHECK_STR(v[0].name, "x");
    CHECK_INT(v[0].kind, HK_VM_PAUSED);
    CHECK_INT(v[0].vcpus, -1);
    CHECK_INT(v[0].mem_mib, -1);
    CHECK_STR(v[0].label, "Paused");
    CHECK_STR(v[1].name, "v");
    CHECK_INT(v[1].kind, HK_VM_OTHER);
    CHECK_STR(v[1].label, "Unknown");
    CHECK_STR(v[2].state, "weird");
    // At most 32 items.
    char big[2048] = "";
    for (int i = 0; i < 40; i++) strcat(big, "YQ==,1,;");
    CHECK_INT(hk_parse_docker_v2(big, d, HK_WORK_MAX), 32);
}

static void test_ack(void) {
    for (int i = 0; i < COUNT(HK_VEC_V2_ACK); i++) {
        hk_state_init(&S);
        const uint32_t ch = hk_state_on_line(&S, HK_VEC_V2_ACK[i].line, 4242);
        CHECK((ch & HK_CH_ACK) != 0);
        CHECK(S.ack.has);
        CHECK_INT(S.ack.id, HK_VEC_V2_ACK[i].id);
        CHECK_INT(S.ack.ok, HK_VEC_V2_ACK[i].ok);
        CHECK_STR(S.ack.msg, HK_VEC_V2_ACK[i].msg);
        CHECK_INT(S.ack.at_ms, 4242);
        CHECK_INT(S.ack.generation, 1);
    }
    // No ID: not an answer. Bad base64: an empty message.
    hk_state_init(&S);
    CHECK((hk_state_on_line(&S, "HB1|T=ACK|OK=1|MSG=SGk=", 1) & HK_CH_ACK) == 0);
    CHECK(!S.ack.has);
    hk_state_on_line(&S, "HB1|T=ACK|ID=3|OK=1|MSG=***", 2);
    CHECK_INT(S.ack.id, 3);
    CHECK_STR(S.ack.msg, "");
}

static void test_command_lines(void) {
    char line[HK_CMD_LINE_MAX];
    // Version 2: exactly the vectors.
    for (int i = 0; i < COUNT(HK_VEC_V2_CMD); i++) {
        const size_t n = hk_cmd_format(line, sizeof(line), 2, HK_VEC_V2_CMD[i].id, HK_VEC_V2_CMD[i].verb,
                                       HK_VEC_V2_CMD[i].target);
        CHECK_STR(line, HK_VEC_V2_CMD[i].line);
        CHECK_INT(n, strlen(HK_VEC_V2_CMD[i].line));
    }
    // Version 1: the legacy lines.
    hk_cmd_format(line, sizeof(line), 1, 7, "docker_stop", "db/primary");
    CHECK_STR(line, "CMD=docker_stop:db/primary");
    hk_cmd_format(line, sizeof(line), 1, 8, "shutdown", NULL);
    CHECK_STR(line, "CMD=shutdown");
    hk_cmd_format(line, sizeof(line), 0, 8, "display_sleep", "");
    CHECK_STR(line, "CMD=display_sleep");
    // Too small: nothing, never a cut line.
    char small[30];
    CHECK_INT(hk_cmd_format(small, sizeof(small), 2, 7, "docker_stop", "db/primary"), 0);
    CHECK_STR(small, "");

    // hk_cmd_build: IDs count from 1, only for version 2; bad verbs and names send nothing.
    hk_cmd_t c;
    hk_cmd_init(&c);
    CHECK(hk_cmd_build(&c, 1, "docker_stop", "db/primary", true, 0, line, sizeof(line)) > 0);
    CHECK_STR(line, "CMD=docker_stop:db/primary");
    CHECK_INT(c.last_id, 0);
    CHECK(hk_cmd_build(&c, 2, "display_sleep", NULL, false, 0, line, sizeof(line)) > 0);
    CHECK_STR(line, "HB1|T=CMD|ID=1|DO=display_sleep");
    CHECK(hk_cmd_build(&c, 2, "docker_stop", "db/primary", true, 0, line, sizeof(line)) > 0);
    CHECK_STR(line, "HB1|T=CMD|ID=2|DO=docker_stop|NAME=ZGIvcHJpbWFyeQ==");
    CHECK_INT(hk_cmd_build(&c, 2, "docker_stop", NULL, true, 0, line, sizeof(line)), 0);
    CHECK_INT(hk_cmd_build(&c, 2, "shutdown", "x", true, 0, line, sizeof(line)), 0);
    CHECK_INT(hk_cmd_build(&c, 2, "format_disk", NULL, true, 0, line, sizeof(line)), 0);
    CHECK_INT(hk_cmd_build(&c, 1, "rm -rf", NULL, true, 0, line, sizeof(line)), 0);
    CHECK_INT(c.last_id, 2);
    // The longest name (127 bytes) fits.
    char name[128];
    memset(name, 'n', 127);
    name[127] = '\0';
    CHECK(hk_cmd_build(&c, 2, "vm_force_stop", name, true, 0, line, sizeof(line)) > 0);
    CHECK_INT(c.last_id, 3);
}

static void test_answers(void) {
    hk_cmd_t c;
    hk_cmd_init(&c);
    hk_ack_t ack = {0};
    char line[HK_CMD_LINE_MAX];
    // A command from the screen, answered in time: the answer shows.
    hk_cmd_build(&c, 2, "docker_stop", "db/primary", true, 1000, line, sizeof(line));
    hk_state_init(&S);
    hk_state_on_line(&S, "HB1|T=ACK|ID=1|OK=1|MSG=U3RvcHBlZCBkYi9wcmltYXJ5", 3000);
    CHECK(hk_cmd_on_ack(&c, &S.ack, 3000));
    CHECK(c.answer.has);
    CHECK(c.answer.ok);
    CHECK(!c.answer.no_answer);
    CHECK_STR(c.answer.msg, "Stopped db/primary");
    CHECK_INT(c.answer.at_ms, 3000);
    // The same ACK again, or one for a command the controller sent, shows nothing.
    CHECK(!hk_cmd_on_ack(&c, &S.ack, 3100));
    hk_cmd_build(&c, 2, "display_sleep", NULL, false, 4000, line, sizeof(line));
    ack = (hk_ack_t){.has = true, .id = 2, .ok = true};
    CHECK(!hk_cmd_on_ack(&c, &ack, 4100));
    // A refusal shows as not OK.
    hk_cmd_build(&c, 2, "shutdown", NULL, true, 5000, line, sizeof(line));
    ack = (hk_ack_t){.has = true, .id = 3, .ok = false};
    strcpy(ack.msg, "Host commands are turned off");
    const uint32_t gen = c.answer.generation;
    CHECK(hk_cmd_on_ack(&c, &ack, 6000));
    CHECK(!c.answer.ok);
    CHECK_STR(c.answer.msg, "Host commands are turned off");
    CHECK_INT(c.answer.generation, gen + 1);
    // No answer within 15 s: "no answer", once; a late ACK then shows nothing.
    hk_cmd_build(&c, 2, "vm_start", "win11", true, 10000, line, sizeof(line));
    CHECK(!hk_cmd_tick(&c, 10000 + HK_CMD_ANSWER_WAIT_MS - 1));
    CHECK(hk_cmd_tick(&c, 10000 + HK_CMD_ANSWER_WAIT_MS));
    CHECK(c.answer.no_answer);
    CHECK(!c.answer.ok);
    CHECK(!hk_cmd_tick(&c, 10000 + HK_CMD_ANSWER_WAIT_MS + 100));
    ack = (hk_ack_t){.has = true, .id = 4, .ok = true};
    CHECK(!hk_cmd_on_ack(&c, &ack, 10000 + HK_CMD_ANSWER_WAIT_MS + 200));
    CHECK(c.answer.no_answer);
    // A version 1 host never answers, and nothing waits for it.
    hk_cmd_init(&c);
    hk_cmd_build(&c, 1, "shutdown", NULL, true, 0, line, sizeof(line));
    CHECK(!hk_cmd_tick(&c, 60000));
    CHECK(!c.answer.has);
    // More commands than wait slots: the oldest gives way, the newest are still answered.
    hk_cmd_init(&c);
    for (int i = 0; i < HK_CMD_WAIT_MAX + 2; i++) hk_cmd_build(&c, 2, "restart", NULL, true, (uint64_t)i, line, sizeof(line));
    ack = (hk_ack_t){.has = true, .id = 1, .ok = true};
    CHECK(!hk_cmd_on_ack(&c, &ack, 100));
    ack.id = HK_CMD_WAIT_MAX + 2;
    CHECK(hk_cmd_on_ack(&c, &ack, 100));
}

static void test_net_lines(void) {
    char line[HK_NET_LINE_MAX];
    for (int i = 0; i < COUNT(HK_VEC_V2_NET); i++) {
        hk_wifi_status_t w = {.last_reason = -1};
        const char *state = HK_VEC_V2_NET[i].state;
        w.configured = strcmp(state, "OFF") != 0;
        w.connected = strcmp(state, "CONNECTED") == 0;
        w.rssi_valid = HK_VEC_V2_NET[i].has_rssi;
        w.rssi = HK_VEC_V2_NET[i].rssi;
        if (HK_VEC_V2_NET[i].has_reason) w.last_reason = HK_VEC_V2_NET[i].reason;
        snprintf(w.ip, sizeof(w.ip), "%s", HK_VEC_V2_NET[i].ip);
        snprintf(w.ssid, sizeof(w.ssid), "%s", HK_VEC_V2_NET[i].ssid);
        const size_t n = hk_format_net_line(&w, line, sizeof(line));
        CHECK_STR(line, HK_VEC_V2_NET[i].line);
        CHECK_INT(n, strlen(HK_VEC_V2_NET[i].line));
        // The version 1 line for the same status keeps its old form.
        hk_format_wifi_line(&w, line, sizeof(line));
        CHECK(strncmp(line, "ESP=WIFI,STATE=", 15) == 0);
    }
    // No signal reading: RSSI left out. No disconnect yet: REASON present but empty.
    hk_wifi_status_t w = {.configured = true, .connected = true, .ip = "192.0.2.50", .ssid = "Bench, Net"};
    hk_format_net_line(&w, line, sizeof(line));
    CHECK_STR(line, "HB1|T=NET|STATE=CONNECTED|IP=192.0.2.50|SSID=QmVuY2gsIE5ldA==");
    w.connected = false;
    w.last_reason = -1;
    hk_format_net_line(&w, line, sizeof(line));
    CHECK_STR(line, "HB1|T=NET|STATE=DISCONNECTED|REASON=|SSID=QmVuY2gsIE5ldA==");
    // Version 1 for the connected vector, as today.
    hk_wifi_status_t v1 = {.configured = true, .connected = true, .rssi_valid = true, .rssi = -61, .ip = "192.0.2.50",
                           .ssid = "Bench, Net"};
    hk_format_wifi_line(&v1, line, sizeof(line));
    CHECK_STR(line, "ESP=WIFI,STATE=CONNECTED,RSSI=-61,IP=192.0.2.50,SSID=Bench_ Net");
    // A full 32-byte SSID fits.
    memset(w.ssid, 'S', 32);
    w.ssid[32] = '\0';
    CHECK(hk_format_net_line(&w, line, sizeof(line)) > 0);
}

static void test_b64_encode(void) {
    const char *texts[] = {"", "f", "fo", "foo", "foob", "fooba", "foobar", "a;b=c|d", "\xC3\xA9t\xC3\xA9"};
    for (size_t i = 0; i < sizeof(texts) / sizeof(texts[0]); i++) {
        char enc[64], dec[64];
        CHECK(hk_b64_encode(texts[i], strlen(texts[i]), enc, sizeof(enc)));
        CHECK_INT(strlen(enc), HK_B64_LEN(strlen(texts[i])));
        CHECK(hk_b64_decode_text(enc, strlen(enc), dec, sizeof(dec)));
        CHECK_STR(dec, texts[i]);
    }
    char enc[9];
    CHECK(hk_b64_encode("foobar", 6, enc, sizeof(enc)));
    CHECK_STR(enc, "Zm9vYmFy");
    CHECK(!hk_b64_encode("foobar", 6, enc, 8));  // no room for the terminator: refused, not cut
    CHECK_STR(enc, "");
}

int main(void) {
    RUN(test_every_v2_host_frame_is_accepted);
    RUN(test_hello_proto);
    RUN(test_host_clock);
    RUN(test_sys_empty_values);
    RUN(test_work_lists);
    RUN(test_work_v2_awkward_items);
    RUN(test_ack);
    RUN(test_command_lines);
    RUN(test_answers);
    RUN(test_net_lines);
    RUN(test_b64_encode);
    return hk_test_finish("test_v2");
}
