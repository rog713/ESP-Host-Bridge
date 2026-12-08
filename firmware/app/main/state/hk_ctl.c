#include "hk_ctl.h"

#include <stdio.h>
#include <string.h>

#include "wol_packet.h"

void hk_ctl_init(hk_ctl_t *c, uint64_t now_ms) {
    memset(c, 0, sizeof(*c));
    c->disp = HK_DISP_BOOT;
    c->link = HK_LINK_UNKNOWN;
    c->link_since_ms = now_ms;
    // The idle timers count from boot.
    c->last_touch_ms = now_ms;
    c->announce_left = HK_ANNOUNCE_ROUNDS;
    c->announce_next_ms = now_ms + HK_ANNOUNCE_FIRST_MS;
    c->next_second_ms = now_ms + 1000ULL;
    snprintf(c->view, sizeof(c->view), "HOME");
    c->view_dirty = true;
}

static void force_view(hk_ctl_t *c) {
    c->view_dirty = true;
    c->view_sent_once = false;  // no 3 s gap for this one
}

static void set_link(hk_ctl_t *c, hk_link_t link, uint64_t now) {
    if (c->link == link) return;
    c->link = link;
    c->link_since_ms = now;
    c->dismissed = false;   // a dismiss holds only until the host's state changes
    if (link == HK_LINK_ONLINE) {
        c->wake_note = HK_WAKE_NOTE_NONE;
        c->wake_packets_left = 0;
    }
}

uint32_t hk_ctl_on_line(hk_ctl_t *c, const hk_state_t *s, uint32_t changes, uint64_t now_ms) {
    uint32_t acts = 0;
    if (changes & HK_CH_ACTIVITY) {
        // The host is there; what it last said about its power decides which state. PWR comes in HELLO, so other
        // lines keep the state the last HELLO gave.
        if (strcmp(s->power, "SHUTTING_DOWN") == 0) set_link(c, HK_LINK_SHUTTING_DOWN, now_ms);
        else if (strcmp(s->power, "RESTARTING") == 0) set_link(c, HK_LINK_RESTARTING, now_ms);
        else set_link(c, HK_LINK_ONLINE, now_ms);
        if (c->disp == HK_DISP_BOOT) c->disp = HK_DISP_AWAKE;
    }
    if (changes & HK_CH_FIRST_LINE) {
        c->announce_left = 0;
        acts |= HK_ACT_SEND_HELLO_BACK;
    }
    if (changes & HK_CH_SESSION) {
        force_view(c);
        // The first HELLO's session is not news: HELLO_BACK already told the host who we are.
        if (!(changes & HK_CH_FIRST_LINE)) acts |= HK_ACT_SEND_DEV;
    }
    if (changes & HK_CH_REQ_VIEW) force_view(c);
    // A returning host takes the screen down at once rather than at the next tick.
    c->offline_shown = c->disp == HK_DISP_AWAKE && hk_ctl_host_away(c) && !c->dismissed;
    return acts;
}

// Wakes from the screensaver or sleep. Returns actions, 0 when the display was already awake.
static uint32_t wake(hk_ctl_t *c) {
    if (c->disp != HK_DISP_ASLEEP && c->disp != HK_DISP_SCREENSAVER) return 0;
    const bool was_asleep = c->disp == HK_DISP_ASLEEP;
    c->disp = HK_DISP_AWAKE;
    c->sleep_second_ms = 0;
    c->sleep_dark_ms = 0;
    // Changed: no 8 s grace before the HOST OFFLINE screen may show. The ESPHome firmware needed it because the host
    // stopped sending while the display slept; Host Bridge keeps sending HELLO, so the link state is current.
    if (was_asleep) force_view(c);
    return HK_ACT_PANEL_ON | HK_ACT_SEND_WAKE | HK_ACT_SEND_WIFI;
}

uint32_t hk_ctl_on_touch(hk_ctl_t *c, bool pressed, uint64_t now_ms, bool *swallow) {
    uint32_t acts = 0;
    bool hide = c->swallowing;
    if (!pressed) {
        c->swallowing = false;
    } else {
        c->last_touch_ms = now_ms;
        c->hints_dismissed = true;
        if (!c->swallowing) {
            acts = wake(c);
            // A touch that wakes the display only wakes it: the page underneath never sees it.
            if (acts != 0) {
                c->swallowing = true;
                hide = true;
            }
        }
    }
    if (swallow != NULL) *swallow = hide;
    return acts;
}

uint32_t hk_ctl_wake(hk_ctl_t *c, uint64_t now_ms) {
    c->last_touch_ms = now_ms;
    return wake(c);
}

void hk_ctl_set_view(hk_ctl_t *c, const char *view) {
    if (view == NULL || view[0] == '\0' || strcmp(view, c->view) == 0) return;
    snprintf(c->view, sizeof(c->view), "%s", view);
    c->view_dirty = true;
}

void hk_ctl_hide_boot_screen(hk_ctl_t *c) {
    if (c->disp == HK_DISP_BOOT) c->disp = HK_DISP_AWAKE;
}

void hk_ctl_dismiss_offline(hk_ctl_t *c) {
    // Changed: down until the host's state changes (the ESPHome firmware brought it back after 15 s).
    c->dismissed = true;
}

void hk_ctl_wake_host(hk_ctl_t *c, const hk_state_t *s, const hk_wifi_status_t *wifi, uint64_t now_ms) {
    uint8_t mac[6];
    if (!hk_wol_parse_mac(s->wol_mac, mac)) {
        c->wake_note = HK_WAKE_NOTE_NO_TARGET;
    } else if (wifi == NULL || !wifi->configured) {
        c->wake_note = HK_WAKE_NOTE_NO_WIFI_SETUP;
    } else if (!wifi->connected) {
        c->wake_note = HK_WAKE_NOTE_NO_WIFI;
    } else {
        // Changed: a few packets a second apart (the ESPHome firmware sent one), and the screen stays up counting
        // until the host answers (it used to hide for 15 s, so "Wake packet sent..." was never seen).
        c->wake_note = HK_WAKE_NOTE_NONE;
        c->link = HK_LINK_WAKING;   // a new wake restarts the wait even when already waking
        c->link_since_ms = now_ms;
        c->dismissed = false;
        c->wake_packets_left = HK_WAKE_PACKETS;
        c->wake_next_ms = now_ms;
    }
}

uint32_t hk_ctl_start_screensaver(hk_ctl_t *c, uint64_t now_ms) {
    (void)now_ms;
    if (c->disp != HK_DISP_AWAKE) return 0;
    c->disp = HK_DISP_SCREENSAVER;
    // Started by a long press: the finger is still down, and must not count as the touch that leaves it. It is
    // ignored until it lifts.
    c->swallowing = true;
    return 0;
}

void hk_ctl_set_pattern(hk_ctl_t *c, bool on, uint64_t now_ms) {
    c->pattern = on;
    c->last_touch_ms = now_ms;
}

static uint32_t wifi_sig(const hk_wifi_status_t *w) {
    uint32_t h = 2166136261u;
    for (const char *p = w->ip; *p != '\0'; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    h = (h ^ '|') * 16777619u;
    for (const char *p = w->ssid; *p != '\0'; p++) h = (h ^ (uint8_t)*p) * 16777619u;
    return h;
}

static uint32_t wifi_tick(hk_ctl_t *c, const hk_wifi_status_t *w, uint64_t now) {
    if (w == NULL) return 0;
    uint32_t acts = 0;
    const uint32_t sig = w->connected ? wifi_sig(w) : 0;
    // Changed: with no network saved the report goes once a minute, not every 10 s.
    const uint64_t down_period = w->configured ? HK_WIFI_DOWN_PERIOD_MS : HK_WIFI_CONNECTED_PERIOD_MS;
    if (!c->wifi_known) {
        c->wifi_known = true;
        c->wifi_was_connected = w->connected;
        c->wifi_was_configured = w->configured;
        c->wifi_sig = sig;
        c->wifi_next_ms = now + (w->connected ? HK_WIFI_CONNECT_DELAY_MS : down_period);
    } else if (w->connected && !c->wifi_was_connected) {
        c->wifi_was_connected = true;
        c->wifi_sig = sig;
        c->wifi_next_ms = now + HK_WIFI_CONNECT_DELAY_MS;
        c->wifi_change = true;
    } else if (!w->connected && c->wifi_was_connected) {
        c->wifi_was_connected = false;
        c->wifi_next_ms = now;
        c->wifi_change = true;
    } else if (w->connected && sig != c->wifi_sig) {
        c->wifi_sig = sig;
        c->wifi_next_ms = now;
        c->wifi_change = true;
    } else if (w->configured != c->wifi_was_configured) {
        // A network was saved or forgotten: say so at once.
        c->wifi_next_ms = now;
        c->wifi_change = true;
    }
    c->wifi_was_configured = w->configured;
    if (now < c->wifi_next_ms) return 0;
    const bool change = c->wifi_change;
    c->wifi_change = false;
    if (w->connected) {
        // While connected the periodic report pauses in the screensaver and in sleep (sleep has its own 60 s report).
        // Changed in 0.7.5: a change (connected again, a new address or network) is still reported there, or the host
        // keeps showing "disconnected" after Wi-Fi is saved from the web page while the display is in its screensaver.
        if (change || (c->disp != HK_DISP_SCREENSAVER && c->disp != HK_DISP_ASLEEP)) acts |= HK_ACT_SEND_WIFI;
        c->wifi_next_ms = now + HK_WIFI_CONNECTED_PERIOD_MS;
    } else {
        acts |= HK_ACT_SEND_WIFI;
        c->wifi_next_ms = now + down_period;
    }
    return acts;
}

// The host's state over time, the wake packets, and whether the HOST OFFLINE screen is up.
static uint32_t link_tick(hk_ctl_t *c, const hk_state_t *s, const hk_settings_t *set, uint64_t now) {
    uint32_t acts = 0;
    const uint64_t quiet = hk_since(now, s->host_seen ? s->host_line_ms : 0);
    const uint64_t in_state = hk_since(now, c->link_since_ms);
    const uint64_t offline_after = (uint64_t)set->offline_s * 1000ULL;
    switch (c->link) {
        case HK_LINK_UNKNOWN:
        case HK_LINK_ONLINE:
        case HK_LINK_SHUTTING_DOWN:
            if (quiet >= offline_after) set_link(c, HK_LINK_OFFLINE, now);
            break;
        case HK_LINK_RESTARTING:
            if (quiet >= HK_RESTART_WAIT_MS) set_link(c, HK_LINK_OFFLINE, now);
            break;
        case HK_LINK_WAKING:
            if (in_state >= HK_WAKE_WAIT_MS) {
                set_link(c, HK_LINK_OFFLINE, now);
                c->wake_note = HK_WAKE_NOTE_NO_ANSWER;
            }
            break;
        case HK_LINK_OFFLINE:
            break;
    }
    if (c->wake_packets_left > 0 && now >= c->wake_next_ms) {
        acts |= HK_ACT_SEND_WOL;
        c->wake_packets_left--;
        c->wake_next_ms = now + HK_WAKE_PACKET_GAP_MS;
    }
    // The screen shows on an awake display (never under the boot screen, the screensaver or sleep) while the host is
    // away and the user has not dismissed it.
    c->offline_shown = c->disp == HK_DISP_AWAKE && hk_ctl_host_away(c) && !c->dismissed;
    return acts;
}

bool hk_ctl_host_away(const hk_ctl_t *c) {
    return c->link == HK_LINK_OFFLINE || c->link == HK_LINK_WAKING || c->link == HK_LINK_RESTARTING ||
           c->link == HK_LINK_SHUTTING_DOWN;
}

uint32_t hk_ctl_tick(hk_ctl_t *c, hk_state_t *s, const hk_settings_t *set, const hk_wifi_status_t *wifi,
                     uint64_t now) {
    uint32_t acts = 0;

    if (now >= c->next_second_ms) {
        c->next_second_ms += 1000ULL;
        if (c->next_second_ms <= now) c->next_second_ms = now + 1000ULL;
        if (hk_state_tick_1s(s, now)) {
            // No HB1 frame for 18 s: the handshake starts again, VIEW every 3 s until a frame arrives.
            c->view_dirty = true;
        }
    }

    if (c->disp == HK_DISP_BOOT && now >= (uint64_t)set->bootscr_s * 1000ULL) c->disp = HK_DISP_AWAKE;

    if (!s->host_seen && c->announce_left > 0 && now >= c->announce_next_ms) {
        acts |= HK_ACT_SEND_ANNOUNCE;
        c->announce_left--;
        c->announce_next_ms = now + HK_ANNOUNCE_PERIOD_MS;
    }

    // The sleep sequence: display_sleep, 150 ms, display_sleep, 75 ms, dark.
    if (c->sleep_second_ms != 0 && now >= c->sleep_second_ms) {
        c->sleep_second_ms = 0;
        acts |= HK_ACT_SEND_SLEEP;
    }
    if (c->sleep_dark_ms != 0 && now >= c->sleep_dark_ms) {
        c->sleep_dark_ms = 0;
        acts |= HK_ACT_PANEL_OFF;
    }

    const uint64_t idle = hk_since(now, c->last_touch_ms);
    if (c->pattern) {
        c->last_touch_ms = now;
    } else if ((c->disp == HK_DISP_AWAKE || c->disp == HK_DISP_SCREENSAVER) &&
        idle >= (uint64_t)hk_settings_sleep_effective_s(set) * 1000ULL) {
        c->disp = HK_DISP_ASLEEP;
        acts |= HK_ACT_SEND_SLEEP;
        c->sleep_second_ms = now + HK_SLEEP_SECOND_MS;
        c->sleep_dark_ms = now + HK_SLEEP_DARK_MS;
        c->sleep_resend_ms = now + HK_SLEEP_RESEND_MS;
    } else if (c->disp == HK_DISP_AWAKE && idle >= (uint64_t)set->ssaver_s * 1000ULL) {
        c->disp = HK_DISP_SCREENSAVER;
    }
    if (c->disp == HK_DISP_ASLEEP && now >= c->sleep_resend_ms) {
        acts |= HK_ACT_SEND_SLEEP | HK_ACT_SEND_WIFI;
        c->sleep_resend_ms = now + HK_SLEEP_RESEND_MS;
    }

    acts |= link_tick(c, s, set, now);

    // VIEW: after the first host line, never asleep, at most every 3 s; every 3 s while no HB1 frame has arrived,
    // otherwise once per change.
    if (s->host_seen && c->disp != HK_DISP_ASLEEP && c->view[0] != '\0' && (!s->hb1_seen || c->view_dirty)) {
        if (!c->view_sent_once || hk_since(now, c->view_sent_ms) >= HK_VIEW_MIN_GAP_MS) {
            acts |= HK_ACT_SEND_VIEW;
            c->view_sent_ms = now;
            c->view_sent_once = true;
            if (s->hb1_seen) c->view_dirty = false;
        }
    }

    acts |= wifi_tick(c, wifi, now);
    return acts;
}

// Commas, CR and LF would break the line apart; an empty value is "-".
static void wifi_value(const char *in, char *out, size_t size) {
    size_t n = 0;
    for (; in[n] != '\0' && n + 1 < size; n++) {
        const char ch = in[n];
        out[n] = (ch == ',' || ch == '\r' || ch == '\n') ? '_' : ch;
    }
    out[n] = '\0';
    if (n == 0 && size > 1) {
        out[0] = '-';
        out[1] = '\0';
    }
}

int hk_format_wifi_line(const hk_wifi_status_t *w, char *out, size_t size) {
    if (!w->connected) {
        return snprintf(out, size, "ESP=WIFI,STATE=DISCONNECTED,REASON=%d,SSID_LEN=%u", w->last_reason,
                        w->configured ? (unsigned)strlen(w->ssid) : 0U);
    }
    char ip[20];
    char ssid[40];
    wifi_value(w->ip, ip, sizeof(ip));
    wifi_value(w->ssid, ssid, sizeof(ssid));
    if (w->rssi_valid && w->rssi > -200 && w->rssi < 1) {
        return snprintf(out, size, "ESP=WIFI,STATE=CONNECTED,RSSI=%d,IP=%s,SSID=%s", w->rssi, ip, ssid);
    }
    return snprintf(out, size, "ESP=WIFI,STATE=CONNECTED,IP=%s,SSID=%s", ip, ssid);
}
