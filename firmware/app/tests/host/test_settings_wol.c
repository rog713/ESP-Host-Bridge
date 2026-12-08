// hk_settings (defaults, ranges, SET and CFG) and the wake-on-LAN packet.
#include "hk_settings.h"
#include "hk_test.h"
#include "wol_packet.h"

static void test_settings(void) {
    hk_settings_t s;
    hk_settings_defaults(&s);
    CHECK_INT(s.bright, 255);
    CHECK_INT(s.ssaver_s, 300);
    CHECK_INT(s.sleep_s, 600);
    CHECK_INT(s.offline_s, 15);
    CHECK_INT(s.bootscr_s, 60);
    CHECK_INT(s.particles, 90);

    CHECK_INT(hk_settings_apply_set(&s, "HB1|T=SET|SEQ=40|BRIGHT=180|SLEEP=900"), HK_SET_BRIGHT | HK_SET_SLEEP);
    CHECK_INT(s.bright, 180);
    CHECK_INT(s.sleep_s, 900);
    CHECK_INT(hk_settings_apply_set(&s, "HB1|T=SET|BRIGHT=180"), 0);  // unchanged
    // Out of range is clamped; unparsable is ignored.
    CHECK_INT(hk_settings_apply_set(&s, "HB1|T=SET|SSAVER=5|OFFLINE=999|PARTICLES=abc|BOOTSCR=-1"),
              HK_SET_SSAVER | HK_SET_OFFLINE);
    CHECK_INT(s.ssaver_s, 10);
    CHECK_INT(s.offline_s, 120);
    CHECK_INT(s.particles, 90);
    CHECK_INT(s.bootscr_s, 60);
    CHECK_INT(hk_settings_apply_set(&s, "HB1|T=SET|BRIGHT=0"), HK_SET_BRIGHT);
    CHECK_INT(s.bright, 0);

    s.sleep_s = 1;
    s.particles = 9999;
    hk_settings_clamp(&s);
    CHECK_INT(s.sleep_s, 30);
    CHECK_INT(s.particles, 500);

    char line[256];
    hk_settings_defaults(&s);
    s.bright = 180;
    s.sleep_s = 900;
    hk_settings_format_cfg(&s, "Bench Net", true, line, sizeof(line));
    CHECK_STR(line, "HB1|T=CFG|BRIGHT=180|SSAVER=300|SLEEP=900|OFFLINE=15|BOOTSCR=60|PARTICLES=90|WIFI=QmVuY2ggTmV0|WIFIPW=1");
    // The effective sleep timeout is what the host sees.
    s.sleep_s = 100;
    hk_settings_format_cfg(&s, "", false, line, sizeof(line));
    CHECK_STR(line, "HB1|T=CFG|BRIGHT=180|SSAVER=300|SLEEP=301|OFFLINE=15|BOOTSCR=60|PARTICLES=90|WIFI=|WIFIPW=0");
    // A 32-byte network name fits.
    hk_settings_format_cfg(&s, "abcdefghijklmnopqrstuvwxyz012345", false, line, sizeof(line));
    CHECK(strstr(line, "|WIFI=YWJjZGVmZ2hpamtsbW5vcHFyc3R1dnd4eXowMTIzNDU=|") != NULL);
}

static void test_wol(void) {
    uint8_t p[HK_WOL_PACKET_LEN];
    CHECK(hk_wol_build("02:00:5e:10:AB:ff", p));
    for (int i = 0; i < 6; i++) CHECK_INT(p[i], 0xFF);
    const uint8_t mac[6] = {0x02, 0x00, 0x5E, 0x10, 0xAB, 0xFF};
    for (int r = 0; r < 16; r++) CHECK(memcmp(p + 6 + r * 6, mac, 6) == 0);
    CHECK(!hk_wol_build("", p));
    CHECK(!hk_wol_build("02:00:5e:10:AB", p));
    CHECK(!hk_wol_build("02-00-5e-10-AB-ff", p));
    CHECK(!hk_wol_build("02:00:5g:10:AB:ff", p));
    CHECK(!hk_wol_build("00:00:00:00:00:00", p));
    CHECK(!hk_wol_build("FF:FF:FF:FF:FF:FF", p));
    CHECK(!hk_wol_build("02:00:5e:10:AB:ff ", p));
}

int main(void) {
    RUN(test_settings);
    RUN(test_wol);
    return hk_test_finish("test_settings_wol");
}
