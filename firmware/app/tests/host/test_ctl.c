// hk_ctl: the display's behaviour over time (behaviour.md sections 1-3 and 6), driven by a simulated clock.
#include "hk_ctl.h"
#include "hk_test.h"

static hk_state_t S;
static hk_ctl_t C;
static hk_settings_t SET;
static hk_wifi_status_t W;

// Advances the clock in 10 ms steps from *now to end, collecting every action and the time each first appeared.
typedef struct {
    uint32_t acts;
    int sleeps, views, announces, wifis;
    uint64_t first_sleep, second_sleep, dark, first_view;
} run_t;

static run_t run_until(uint64_t *now, uint64_t end) {
    run_t r = {0};
    for (; *now <= end; *now += 10) {
        const uint32_t a = hk_ctl_tick(&C, &S, &SET, &W, *now);
        r.acts |= a;
        if (a & HK_ACT_SEND_SLEEP) {
            if (r.sleeps == 0) r.first_sleep = *now;
            if (r.sleeps == 1) r.second_sleep = *now;
            r.sleeps++;
        }
        if ((a & HK_ACT_PANEL_OFF) && r.dark == 0) r.dark = *now;
        if (a & HK_ACT_SEND_VIEW) {
            if (r.views == 0) r.first_view = *now;
            r.views++;
        }
        if (a & HK_ACT_SEND_ANNOUNCE) r.announces++;
        if (a & HK_ACT_SEND_WIFI) r.wifis++;
    }
    *now -= 10;
    return r;
}

static uint32_t line(const char *text, uint64_t now) {
    return hk_ctl_on_line(&C, &S, hk_state_on_line(&S, text, now), now);
}

static void setup(void) {
    hk_state_init(&S);
    hk_settings_defaults(&SET);
    hk_ctl_init(&C, 0);
    memset(&W, 0, sizeof(W));
    W.last_reason = -1;
}

static void test_boot_announce(void) {
    setup();
    uint64_t now = 0;
    run_t r = run_until(&now, 740);
    CHECK_INT(r.announces, 0);
    r = run_until(&now, 750);
    CHECK_INT(r.announces, 1);
    r = run_until(&now, 2750);
    CHECK_INT(r.announces, 2);  // at 1750 and 2750
    // 30 rounds at most, then silence.
    r = run_until(&now, 60000);
    CHECK_INT(r.announces, 27);
    CHECK_INT(C.disp, HK_DISP_AWAKE);  // the boot screen timed out at 60 s

    // The first host line stops the rounds and answers once.
    setup();
    now = 0;
    run_until(&now, 1800);
    CHECK_INT(C.disp, HK_DISP_BOOT);
    const uint32_t a = line("HB1|T=HELLO|SEQ=1|SESSION=A|REQ=VIEW", 1800);
    CHECK((a & HK_ACT_SEND_HELLO_BACK) != 0);
    CHECK((a & HK_ACT_SEND_DEV) == 0);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    r = run_until(&now, 10000);
    CHECK_INT(r.announces, 0);
    // A later new session asks for DEV again.
    CHECK((line("HB1|T=HELLO|SEQ=1|SESSION=B", 10000) & HK_ACT_SEND_DEV) != 0);
    CHECK((line("HB1|T=HELLO|SEQ=2|SESSION=B", 10010) & HK_ACT_SEND_DEV) == 0);
}

static void test_view_handshake(void) {
    setup();
    uint64_t now = 0;
    run_t r = run_until(&now, 5000);
    CHECK_INT(r.views, 0);  // nothing before the first host line
    line("hello from something", 5000);
    r = run_until(&now, 11000);
    CHECK_INT(r.views, 3);  // no HB1 yet: every 3 s (5000, 8000, 11000)
    CHECK_INT(r.first_view, 5000);
    line("HB1|T=SYS|SEQ=1|CPU=1", now);
    r = run_until(&now, 14010);
    CHECK_INT(r.views, 1);  // the handshake view still owed goes out once the 3 s gap has passed...
    r = run_until(&now, 28000);
    CHECK_INT(r.views, 0);  // ...then nothing while frames keep coming (the last frame was at 11000, under 18 s ago)
    line("HB1|T=SYS|SEQ=2", now);
    hk_ctl_set_view(&C, "DOCKER");
    r = run_until(&now, now + 100);
    CHECK_INT(r.views, 1);
    CHECK_INT(r.first_view, 28000);
    hk_ctl_set_view(&C, "VMS");
    r = run_until(&now, 30990);
    CHECK_INT(r.views, 0);  // within 3 s of the last VIEW it waits
    r = run_until(&now, 31010);
    CHECK_INT(r.views, 1);
    // REQ=VIEW skips the gap.
    line("HB1|T=HELLO|SEQ=3|SESSION=A|REQ=VIEW", now);
    r = run_until(&now, now + 20);
    CHECK_INT(r.views, 1);
    // No HB1 frame for 18 s: the handshake starts again.
    const uint64_t last = now;
    r = run_until(&now, last + 18000);
    CHECK_INT(r.views, 0);
    r = run_until(&now, last + 19100);
    CHECK_INT(r.views, 1);
    r = run_until(&now, last + 22100);
    CHECK_INT(r.views, 1);
}

// Counts HK_ACT_SEND_WOL over a stretch of time.
static int run_wol(uint64_t *now, uint64_t end) {
    int n = 0;
    for (; *now <= end; *now += 10) {
        if (hk_ctl_tick(&C, &S, &SET, &W, *now) & HK_ACT_SEND_WOL) n++;
    }
    *now -= 10;
    return n;
}

static void test_host_offline(void) {
    setup();
    SET.bootscr_s = 5;
    uint64_t now = 0;
    run_until(&now, 5000);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    CHECK_INT(C.link, HK_LINK_UNKNOWN);
    run_until(&now, 14990);
    CHECK(!C.offline_shown);
    run_until(&now, 15000);  // 15 s since power-on with no host line
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    CHECK(C.offline_shown);
    CHECK(hk_ctl_host_away(&C));
    // Any host line: online, screen down at once.
    line("HB1|T=HELLO|SEQ=1|SESSION=A|PWR=RUNNING", 20000);
    now = 20000;
    CHECK_INT(C.link, HK_LINK_ONLINE);
    CHECK(!C.offline_shown);
    run_until(&now, 34990);
    CHECK(!C.offline_shown);
    run_until(&now, 35000);
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    CHECK(C.offline_shown);
    // DISMISS: down until the host's state changes, however long that takes.
    hk_ctl_dismiss_offline(&C);
    run_until(&now, 200000);
    CHECK(!C.offline_shown);
    CHECK(hk_ctl_host_away(&C));   // the badges still say OFFLINE
    line("HB1|T=SYS|CPU=1", now);
    CHECK(!C.dismissed);
    // Never during the boot screen.
    setup();
    now = 0;
    SET.offline_s = 3;
    run_until(&now, 30000);
    CHECK_INT(C.disp, HK_DISP_BOOT);
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    CHECK(!C.offline_shown);
}

static void test_host_power_states(void) {
    // Restart: the host says so; the screen shows at once, without WAKE (the UI's part), and waits 5 minutes.
    setup();
    hk_ctl_hide_boot_screen(&C);
    uint64_t now = 1000;
    line("HB1|T=HELLO|SEQ=1|SESSION=A|PWR=RUNNING", now);
    line("HB1|T=HELLO|SEQ=2|SESSION=A|PWR=RESTARTING", now);
    CHECK_INT(C.link, HK_LINK_RESTARTING);
    CHECK(C.offline_shown);
    line("HB1|T=SYS|SEQ=3|CPU=4", now + 500);   // other lines keep the state the last HELLO gave
    CHECK_INT(C.link, HK_LINK_RESTARTING);
    run_until(&now, 1500 + 299000);
    CHECK_INT(C.link, HK_LINK_RESTARTING);
    // Back within 5 minutes: online.
    line("HB1|T=HELLO|SEQ=1|SESSION=B|PWR=RUNNING", now);
    CHECK_INT(C.link, HK_LINK_ONLINE);
    CHECK(!C.offline_shown);
    // Not back within 5 minutes: offline.
    line("HB1|T=HELLO|SEQ=2|SESSION=B|PWR=RESTARTING", now);
    const uint64_t quiet = now;
    run_until(&now, quiet + 300010);
    CHECK_INT(C.link, HK_LINK_OFFLINE);

    // Shutdown: shown at once, offline once the host goes quiet for the offline timeout.
    setup();
    hk_ctl_hide_boot_screen(&C);
    now = 1000;
    line("HB1|T=HELLO|SEQ=1|SESSION=A|PWR=SHUTTING_DOWN", now);
    CHECK_INT(C.link, HK_LINK_SHUTTING_DOWN);
    CHECK(C.offline_shown);
    run_until(&now, 1000 + 14990);
    CHECK_INT(C.link, HK_LINK_SHUTTING_DOWN);
    run_until(&now, 1000 + 15010);
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    // A shutdown that did not happen (Host Bridge goes back to PWR=RUNNING): online.
    line("HB1|T=HELLO|SEQ=2|SESSION=A|PWR=RUNNING", now);
    CHECK_INT(C.link, HK_LINK_ONLINE);
}

static void test_wake_host(void) {
    setup();
    hk_ctl_hide_boot_screen(&C);
    uint64_t now = 0;
    run_until(&now, 20000);
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    // No wake address yet; then no Wi-Fi set up; then Wi-Fi down: nothing sent, the reason recorded.
    hk_ctl_wake_host(&C, &S, &W, now);
    CHECK_INT(C.wake_note, HK_WAKE_NOTE_NO_TARGET);
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    snprintf(S.wol_mac, sizeof(S.wol_mac), "02:00:00:00:B0:01");
    hk_ctl_wake_host(&C, &S, &W, now);
    CHECK_INT(C.wake_note, HK_WAKE_NOTE_NO_WIFI_SETUP);
    W.configured = true;
    hk_ctl_wake_host(&C, &S, &W, now);
    CHECK_INT(C.wake_note, HK_WAKE_NOTE_NO_WIFI);
    CHECK_INT(run_wol(&now, now + 5000), 0);
    // Wi-Fi up: waking, three packets a second apart, the screen stays up.
    W.connected = true;
    hk_ctl_wake_host(&C, &S, &W, now);
    const uint64_t woke = now;
    CHECK_INT(C.link, HK_LINK_WAKING);
    CHECK_INT(C.wake_note, HK_WAKE_NOTE_NONE);
    CHECK_INT(run_wol(&now, woke + 2500), 3);
    CHECK(C.offline_shown);
    CHECK_INT(run_wol(&now, woke + 10000), 0);
    // No answer in 3 minutes: offline, "no answer".
    run_until(&now, woke + 179990);
    CHECK_INT(C.link, HK_LINK_WAKING);
    run_until(&now, woke + 180010);
    CHECK_INT(C.link, HK_LINK_OFFLINE);
    CHECK_INT(C.wake_note, HK_WAKE_NOTE_NO_ANSWER);
    // Try again; the host answers: online, the note cleared.
    hk_ctl_wake_host(&C, &S, &W, now);
    CHECK_INT(C.link, HK_LINK_WAKING);
    line("HB1|T=HELLO|SEQ=1|SESSION=A|PWR=RUNNING", now + 40000);
    CHECK_INT(C.link, HK_LINK_ONLINE);
    CHECK_INT(C.wake_note, HK_WAKE_NOTE_NONE);
    CHECK_INT(C.wake_packets_left, 0);
}

static void test_screensaver_and_sleep(void) {
    setup();
    SET.ssaver_s = 10;
    SET.sleep_s = 30;
    uint64_t now = 0;
    line("HB1|T=HELLO|SEQ=1|SESSION=A", 0);
    // Keep the host alive so the offline screen stays out of the way.
    for (uint64_t t = 1000; t <= 9000; t += 1000) {
        run_until(&now, t);
        line("HB1|T=SYS", t);
    }
    run_until(&now, 9990);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    run_until(&now, 10000);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);
    run_t r = run_until(&now, 29990);
    CHECK_INT(r.sleeps, 0);
    r = run_until(&now, 30300);
    CHECK_INT(C.disp, HK_DISP_ASLEEP);
    CHECK_INT(r.sleeps, 2);
    CHECK_INT(r.first_sleep, 30000);
    CHECK_INT(r.second_sleep, 30150);
    CHECK_INT(r.dark, 30230);  // first tick at or after 30225
    // Asleep: no VIEW even when asked, sleep line and Wi-Fi line every 60 s.
    line("HB1|T=HELLO|SEQ=2|SESSION=A|REQ=VIEW", now);
    r = run_until(&now, 90000);
    CHECK_INT(r.views, 0);
    CHECK_INT(r.sleeps, 1);
    CHECK((r.acts & HK_ACT_SEND_WIFI) != 0);
    // A touch wakes it and is swallowed until the finger lifts.
    bool swallow = false;
    uint32_t a = hk_ctl_on_touch(&C, true, now, &swallow);
    CHECK(swallow);
    CHECK((a & HK_ACT_PANEL_ON) != 0);
    CHECK((a & HK_ACT_SEND_WAKE) != 0);
    CHECK((a & HK_ACT_SEND_WIFI) != 0);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    a = hk_ctl_on_touch(&C, true, now + 50, &swallow);
    CHECK(swallow);
    CHECK_INT(a, 0);
    hk_ctl_on_touch(&C, false, now + 100, &swallow);
    CHECK(swallow);
    a = hk_ctl_on_touch(&C, true, now + 200, &swallow);
    CHECK(!swallow);
    CHECK_INT(a, 0);
    r = run_until(&now, now + 100);
    CHECK_INT(r.views, 1);  // waking from sleep sends VIEW at once
    CHECK_INT(C.disp, HK_DISP_AWAKE);  // the touch at now + 200 is later than this clock: no wrap to a huge idle time

    // A sleep timeout not above the screensaver timeout becomes screensaver + 1 s.
    setup();
    SET.ssaver_s = 300;
    SET.sleep_s = 200;
    CHECK_INT(hk_settings_sleep_effective_s(&SET), 301);
    hk_ctl_hide_boot_screen(&C);
    now = 0;
    run_until(&now, 300000);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);
    run_until(&now, 301000);
    CHECK_INT(C.disp, HK_DISP_ASLEEP);
    // The host's WAKE wakes it as a touch would, with nothing to hide, and restarts the idle timer.
    setup();
    hk_ctl_hide_boot_screen(&C);
    now = 0;
    run_until(&now, 700000);
    CHECK_INT(C.disp, HK_DISP_ASLEEP);
    a = hk_ctl_wake(&C, now);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    CHECK((a & HK_ACT_PANEL_ON) != 0);
    CHECK((a & HK_ACT_SEND_WAKE) != 0);
    CHECK(!C.swallowing);
    run_until(&now, now + 299000);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    CHECK_INT(hk_ctl_wake(&C, now), 0);  // already awake: nothing to do
    // Screensaver by hand (a long press): the finger still down does not leave it; a new touch does.
    setup();
    hk_ctl_hide_boot_screen(&C);
    hk_ctl_start_screensaver(&C, 100);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);
    a = hk_ctl_on_touch(&C, true, 116, &swallow);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);
    CHECK_INT(a, 0);
    CHECK(swallow);
    hk_ctl_on_touch(&C, false, 150, &swallow);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);
    a = hk_ctl_on_touch(&C, true, 200, &swallow);
    CHECK(swallow);
    CHECK_INT(C.disp, HK_DISP_AWAKE);

}

static void test_wifi_reports(void) {
    setup();
    uint64_t now = 0;
    // Nothing saved: once a minute.
    run_t r = run_until(&now, 59990);
    CHECK_INT(r.wifis, 0);
    r = run_until(&now, 120000);
    CHECK_INT(r.wifis, 2);
    // A network is saved: at once, then every 10 s while it is down.
    W.configured = true;
    r = run_until(&now, 170000);
    CHECK_INT(r.wifis, 6);  // 120000, 130000, ... 170000
    // Connects: 750 ms later, then every 60 s.
    W.connected = true;
    snprintf(W.ip, sizeof(W.ip), "192.0.2.50");
    snprintf(W.ssid, sizeof(W.ssid), "Bench");
    const uint64_t up = now;
    r = run_until(&now, up + 740);
    CHECK_INT(r.wifis, 0);
    r = run_until(&now, up + 760);
    CHECK_INT(r.wifis, 1);
    r = run_until(&now, up + 750 + 59990);
    CHECK_INT(r.wifis, 0);
    r = run_until(&now, up + 750 + 60010);
    CHECK_INT(r.wifis, 1);
    // A new address: at once.
    snprintf(W.ip, sizeof(W.ip), "192.0.2.51");
    r = run_until(&now, now + 20);
    CHECK_INT(r.wifis, 1);
    // Drops: at once.
    W.connected = false;
    W.last_reason = 201;
    r = run_until(&now, now + 20);
    CHECK_INT(r.wifis, 1);
    // In the screensaver a connected display stays quiet; a disconnected one still reports.
    setup();
    hk_ctl_hide_boot_screen(&C);
    hk_ctl_start_screensaver(&C, 0);
    W.configured = true;
    W.connected = true;
    now = 0;
    r = run_until(&now, 130000);
    CHECK_INT(r.wifis, 0);
    // ...but a change is still reported there (0.7.5): saved again from the web page, it drops at once and comes back
    // 750 ms after it connects, then stays quiet; a new address is reported at once.
    W.connected = false;
    W.last_reason = -1;
    r = run_until(&now, now + 20);
    CHECK_INT(r.wifis, 1);
    W.connected = true;
    snprintf(W.ip, sizeof(W.ip), "192.0.2.50");
    snprintf(W.ssid, sizeof(W.ssid), "Bench");
    const uint64_t back = now;
    r = run_until(&now, back + 740);
    CHECK_INT(r.wifis, 0);
    r = run_until(&now, back + 760);
    CHECK_INT(r.wifis, 1);
    r = run_until(&now, back + 130000);
    CHECK_INT(r.wifis, 0);
    snprintf(W.ip, sizeof(W.ip), "192.0.2.51");
    r = run_until(&now, now + 20);
    CHECK_INT(r.wifis, 1);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);

    char text[128];
    memset(&W, 0, sizeof(W));
    W.configured = true;
    W.last_reason = 201;
    snprintf(W.ip, sizeof(W.ip), "192.0.2.51");
    snprintf(W.ssid, sizeof(W.ssid), "Bench");
    hk_format_wifi_line(&W, text, sizeof(text));
    CHECK_STR(text, "ESP=WIFI,STATE=DISCONNECTED,REASON=201,SSID_LEN=5");
    W.connected = true;
    W.rssi = -61;
    W.rssi_valid = true;
    snprintf(W.ssid, sizeof(W.ssid), "a,b");
    hk_format_wifi_line(&W, text, sizeof(text));
    CHECK_STR(text, "ESP=WIFI,STATE=CONNECTED,RSSI=-61,IP=192.0.2.51,SSID=a_b");
    W.rssi_valid = false;
    W.ip[0] = '\0';
    hk_format_wifi_line(&W, text, sizeof(text));
    CHECK_STR(text, "ESP=WIFI,STATE=CONNECTED,IP=-,SSID=a_b");
    W.configured = false;
    W.connected = false;
    W.last_reason = -1;
    hk_format_wifi_line(&W, text, sizeof(text));
    CHECK_STR(text, "ESP=WIFI,STATE=DISCONNECTED,REASON=-1,SSID_LEN=0");
}

static void test_bezel_pattern_holds_the_screen(void) {
    setup();
    SET.ssaver_s = 10;
    SET.sleep_s = 30;
    uint64_t now = 0;
    line("HB1|T=HELLO|SEQ=1|SESSION=A", 0);
    hk_ctl_set_pattern(&C, true, 0);
    for (uint64_t t = 1000; t <= 120000; t += 1000) {
        run_until(&now, t);
        line("HB1|T=SYS", t);
    }
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    hk_ctl_set_pattern(&C, false, now);
    const uint64_t closed = now;
    for (uint64_t t = closed + 1000; t <= closed + 9000; t += 1000) {
        run_until(&now, t);
        line("HB1|T=SYS", t);
    }
    run_until(&now, closed + 9990);
    CHECK_INT(C.disp, HK_DISP_AWAKE);
    run_until(&now, closed + 10000);
    CHECK_INT(C.disp, HK_DISP_SCREENSAVER);
}

int main(void) {
    RUN(test_boot_announce);
    RUN(test_view_handshake);
    RUN(test_host_offline);
    RUN(test_host_power_states);
    RUN(test_wake_host);
    RUN(test_screensaver_and_sleep);
    RUN(test_wifi_reports);
    RUN(test_bezel_pattern_holds_the_screen);
    return hk_test_finish("test_ctl");
}
