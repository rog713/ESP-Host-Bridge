// The screensaver's particle simulation (main/ui/ui_particles_core.c), the keypad's look on this display's 456 x 280.
#include <math.h>
#include <stdint.h>

#include "hk_test.h"
#include "ui_particles_core.h"

#define W 456.0f
#define H 280.0f
#define CAP 500
#define TAU 6.28318530718f

static ui_pcore_particle_t A[CAP], B[CAP];

static void field(ui_pcore_t *f, ui_pcore_particle_t *store, uint32_t seed, uint16_t n) {
    ui_pcore_init(f, store, CAP, &ui_pcore_recipe_keypad, W, H, seed);
    ui_pcore_set_count(f, n);
}

static void test_determinism(void) {
    ui_pcore_t a, b;
    field(&a, A, 7, 90);
    field(&b, B, 7, 90);
    for (int i = 0; i < 200; i++) {
        ui_pcore_step(&a, 0.05f);
        ui_pcore_step(&b, 0.05f);
    }
    int same = 1;
    for (int i = 0; i < 90; i++) same &= A[i].x == B[i].x && A[i].y == B[i].y && A[i].r == B[i].r;
    CHECK(same);
    field(&b, B, 8, 90);
    int differ = 0;
    for (int i = 0; i < 90; i++) differ |= A[i].diameter != B[i].diameter || A[i].r != B[i].r;
    CHECK(differ);
}

static void test_count(void) {
    ui_pcore_t f;
    field(&f, A, 1, 90);
    CHECK_INT(f.count, 90);
    const float x0 = A[0].x;
    CHECK_INT(ui_pcore_set_count(&f, 120), 120);   // growing keeps the old ones where they are
    CHECK(A[0].x == x0);
    CHECK_INT(ui_pcore_set_count(&f, 40), 40);
    CHECK_INT(ui_pcore_set_count(&f, 9999), CAP);  // clamped to the storage
}

// The keypad's look scaled to 456 px: five sizes, three cool families in about their shares, scattered over the panel.
static void test_look(void) {
    ui_pcore_t f;
    field(&f, A, 3, CAP);
    int sizes_ok = 1, blue_ok = 1, inside = 1, fam[3] = {0, 0, 0};
    for (int i = 0; i < CAP; i++) {
        const int d = A[i].diameter;
        sizes_ok &= d == 5 || d == 7 || d == 9 || d == 11 || d == 14;
        blue_ok &= A[i].b >= A[i].r && A[i].b >= A[i].g;
        inside &= A[i].x >= 0.0f && A[i].x < W && A[i].y >= 0.0f && A[i].y < H;
        fam[A[i].family]++;
    }
    CHECK(sizes_ok);
    CHECK(blue_ok);
    CHECK(inside);
    CHECK(fam[0] > 200 && fam[0] < 320);   // about 52 %
    CHECK(fam[1] > 60 && fam[1] < 150);    // about 21 %
    CHECK(fam[2] > 90 && fam[2] < 190);    // about 27 %
}

// Brightness stays between two fifths and full; a dimmed colour keeps its hue's order.
static void test_pulse(void) {
    ui_pcore_t f;
    field(&f, A, 5, 90);
    int ok = 1;
    for (int s = 0; s < 400; s++) {
        ui_pcore_step(&f, 0.05f);
        for (uint16_t i = 0; i < f.count; i++) {
            const float l = ui_pcore_level(&f, i);
            ok &= l >= 0.4f - 1e-5f && l <= 1.0f;
            uint8_t r, g, b;
            ui_pcore_colour(&f, i, &r, &g, &b);
            ok &= b > 0 && b <= A[i].b;
        }
    }
    CHECK(ok);
}

// No step moves a disc further than the field's speed bound allows; a stalled caller's long step is cut to 0.25 s; a
// NaN step moves nothing; the field drifts right on average.
static void test_motion(void) {
    ui_pcore_t f;
    field(&f, A, 9, 90);
    const float bound = ui_pcore_speed_bound(&f);
    CHECK(bound > 0.1f * W && bound < 0.3f * W);
    float before[90];
    for (int i = 0; i < 90; i++) before[i] = A[i].x;
    ui_pcore_step(&f, NAN);
    int still = 1;
    for (int i = 0; i < 90; i++) still &= A[i].x == before[i];
    CHECK(still);

    int bounded = 1;
    double sum_vx = 0.0;
    for (int s = 0; s < 600; s++) {
        float x[90], y[90];
        for (int i = 0; i < 90; i++) {
            x[i] = A[i].x;
            y[i] = A[i].y;
            float vx, vy;
            ui_pcore_velocity(&f, (uint16_t)i, &vx, &vy);
            sum_vx += vx;
        }
        ui_pcore_step(&f, s == 300 ? 10.0f : 0.05f);   // one stalled caller
        const float dt = s == 300 ? UI_PCORE_MAX_DT_S : 0.05f;
        for (int i = 0; i < 90; i++) {
            const float dx = A[i].x - x[i], dy = A[i].y - y[i];
            const float moved = sqrtf(dx * dx + dy * dy);
            // A wrap jumps across the panel; any other move is within the bound.
            if (fabsf(dx) < W / 2 && fabsf(dy) < H / 2) bounded &= moved <= bound * dt + 0.01f;
        }
    }
    CHECK(bounded);
    CHECK(sum_vx > 0.0);
}

// A disc leaves an edge whole and comes back just past the opposite one; a lost coordinate is replaced.
static void test_wrap(void) {
    ui_pcore_t f;
    field(&f, A, 11, 1);
    const float d = A[0].diameter;
    A[0].x = W + d / 2 + 1.0f;
    A[0].y = -d / 2 - 1.0f;
    ui_pcore_wrap(&f, 0);
    CHECK(A[0].x >= -d / 2 && A[0].x < -d / 2 + 2.0f);
    CHECK(A[0].y < H + d / 2 && A[0].y > H + d / 2 - 2.0f);
    A[0].x = NAN;
    ui_pcore_wrap(&f, 0);
    CHECK(A[0].x >= 0.0f && A[0].x < W);
}

// An hour at 20 updates a second: every disc stays in its domain and every phase in [0, 2 pi).
static void test_long_run(void) {
    ui_pcore_t f;
    field(&f, A, 13, 90);
    for (int s = 0; s < 72000; s++) ui_pcore_step(&f, 0.05f);
    int ok = f.sway_ph >= 0.0f && f.sway_ph < TAU;
    for (int i = 0; i < 90; i++) {
        const float h = A[i].diameter / 2.0f;
        ok &= A[i].x >= -h && A[i].x < W + h && A[i].y >= -h && A[i].y < H + h;
        ok &= A[i].ph1 >= 0.0f && A[i].ph1 < TAU && A[i].ph2 >= 0.0f && A[i].ph2 < TAU;
        ok &= A[i].pulse_ph >= 0.0f && A[i].pulse_ph < TAU;
    }
    CHECK(ok);
}

int main(void) {
    RUN(test_determinism);
    RUN(test_count);
    RUN(test_look);
    RUN(test_pulse);
    RUN(test_motion);
    RUN(test_wrap);
    RUN(test_long_run);
    return hk_test_finish("test_particles");
}
