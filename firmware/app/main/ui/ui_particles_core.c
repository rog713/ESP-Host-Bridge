// The screensaver's particle simulation (ui_particles_core.h). The keypad's particles_v2_core.c with this project's
// names; the look and the arithmetic are the keypad's.
#include "ui_particles_core.h"

#include <math.h>
#include <stddef.h>

#define UI_PCORE_TAU 6.28318530718f

// Three cool colour families on black: a saturated blue for about half the field, a lighter azure for a fifth and a
// violet for a quarter. Blue is every colour's strongest channel, jitter included, so no particle drifts toward white,
// green or a warm colour.
static const ui_pcore_family_t KEYPAD_FAMILIES[] = {
    {.r = 0x24, .g = 0x5B, .b = 0xFF, .jitter = 12, .weight = 52},   // blue
    {.r = 0x52, .g = 0xBE, .b = 0xFF, .jitter = 10, .weight = 21},   // azure
    {.r = 0x8E, .g = 0x5C, .b = 0xF2, .jitter = 12, .weight = 27},   // violet
};

// Five diameters from a speck to a small dot: 5, 7, 9, 11 and 14 px on this display's 456 px width.
static const uint16_t KEYPAD_SIZES[] = {10, 15, 19, 25, 31};

const ui_pcore_recipe_t ui_pcore_recipe_keypad = {
    .families = KEYPAD_FAMILIES,
    .family_count = (uint8_t)(sizeof(KEYPAD_FAMILIES) / sizeof(KEYPAD_FAMILIES[0])),
    .sizes_permille = KEYPAD_SIZES,
    .size_count = (uint8_t)(sizeof(KEYPAD_SIZES) / sizeof(KEYPAD_SIZES[0])),
    // Own speed 0.03-0.16 widths/s leaning right (bias within +-0.5 rad), plus a rightward drift of 0.03.
    .speed_min = 0.03f,
    .speed_max = 0.16f,
    .heading = 0.0f,
    .heading_spread = 0.5f,
    // A slow swing of up to ~0.95 rad over 6-11 s and a quicker ripple of up to ~0.35 rad over 2.8-4.5 s: a path
    // bends one way then the other within a few seconds, never sharply (at most about 1.8 rad/s).
    .wander1_amp_min = 0.5f,
    .wander1_amp_max = 0.95f,
    .wander1_period_min = 6.0f,
    .wander1_period_max = 11.0f,
    .wander2_amp_min = 0.15f,
    .wander2_amp_max = 0.35f,
    .wander2_period_min = 2.8f,
    .wander2_period_max = 4.5f,
    // Brightness between two fifths and full, a cycle every 4-5 s, each particle at its own point in it.
    .pulse_floor = 0.4f,
    .pulse_period_min = 4.0f,
    .pulse_period_max = 5.0f,
    .drift_x = 0.03f,
    .drift_y = 0.0f,
    // The whole field sways up and down by 3 % of the width (about 14 px here) once every 20 s.
    .sway_x = 0.0f,
    .sway_y = 0.03f,
    .sway_period = 20.0f,
};

uint32_t ui_pcore_rand(uint32_t *state) {
    uint32_t x = *state;
    if (x == 0U) x = 0x9E3779B9U;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *state = x;
    return x;
}

float ui_pcore_rand_range(uint32_t *state, float lo, float hi) {
    // The top 24 bits give a float in [0, 1) exactly.
    const float unit = (float)(ui_pcore_rand(state) >> 8) * (1.0f / 16777216.0f);
    const float v = lo + (hi - lo) * unit;
    return v < hi ? v : lo;   // rounding can land on hi when hi - lo is large next to lo
}

static float wrap_phase(float ph) {
    if (!isfinite(ph)) return 0.0f;
    if (ph >= 0.0f && ph < UI_PCORE_TAU) return ph;
    ph = fmodf(ph, UI_PCORE_TAU);
    if (ph < 0.0f) ph += UI_PCORE_TAU;
    return ph < UI_PCORE_TAU ? ph : 0.0f;
}

// One axis of the wrap: the domain is [-d/2, size + d/2), period size + d.
static float wrap_axis(float v, float size, float d, bool *bad) {
    const float lo = -0.5f * d;
    const float period = size + d;
    const float hi = lo + period;
    if (!isfinite(v)) {
        *bad = true;
        return 0.0f;
    }
    if (v >= lo && v < hi) return v;
    float off = fmodf(v - lo, period);
    if (off < 0.0f) off += period;
    v = lo + off;
    return v < hi ? v : lo;
}

void ui_pcore_init(ui_pcore_t *f, ui_pcore_particle_t *storage, uint16_t capacity, const ui_pcore_recipe_t *recipe,
                   float width, float height, uint32_t seed) {
    f->p = storage;
    f->capacity = capacity;
    f->count = 0U;
    f->width = (isfinite(width) && width >= 1.0f) ? width : 1.0f;
    f->height = (isfinite(height) && height >= 1.0f) ? height : 1.0f;
    f->recipe = recipe;
    // Spread the seed's bits before the first draw, so seeds 1, 2, 3 do not start alike.
    uint32_t s = seed * 0x9E3779B1U + 0x7F4A7C15U;
    s ^= s >> 16;
    f->rng = s != 0U ? s : 0x9E3779B9U;
    f->sway_ph = 0.0f;
    f->sway_w = recipe->sway_period > 0.0f ? UI_PCORE_TAU / recipe->sway_period : 0.0f;
}

void ui_pcore_spawn(ui_pcore_t *f, uint16_t i) {
    const ui_pcore_recipe_t *const r = f->recipe;
    ui_pcore_particle_t *const p = &f->p[i];
    uint32_t *const rng = &f->rng;

    // The family by its weight.
    uint32_t total = 0U;
    for (uint8_t k = 0U; k < r->family_count; k++) total += r->families[k].weight;
    uint8_t family = 0U;
    if (total > 0U) {
        uint32_t pick = ui_pcore_rand(rng) % total;
        while (family + 1U < r->family_count && pick >= r->families[family].weight) {
            pick -= r->families[family].weight;
            family++;
        }
    }
    const ui_pcore_family_t *const fam = &r->families[family];
    p->family = family;
    const uint8_t base[3] = {fam->r, fam->g, fam->b};
    uint8_t own[3];
    for (int c = 0; c < 3; c++) {
        const int32_t spread = (int32_t)fam->jitter * 2 + 1;
        int32_t v = (int32_t)base[c] + (int32_t)(ui_pcore_rand(rng) % (uint32_t)spread) - (int32_t)fam->jitter;
        if (v < 0) v = 0;
        if (v > 255) v = 255;
        own[c] = (uint8_t)v;
    }
    p->r = own[0];
    p->g = own[1];
    p->b = own[2];

    // The size, each an equal share.
    const uint16_t permille = r->sizes_permille[ui_pcore_rand(rng) % r->size_count];
    float d = (float)permille * f->width / 1000.0f + 0.5f;
    if (d < 1.0f) d = 1.0f;
    if (d > 255.0f) d = 255.0f;
    p->diameter = (uint8_t)d;

    p->speed = ui_pcore_rand_range(rng, r->speed_min, r->speed_max) * f->width;
    p->bias = r->heading + ui_pcore_rand_range(rng, -r->heading_spread, r->heading_spread);
    p->amp1 = ui_pcore_rand_range(rng, r->wander1_amp_min, r->wander1_amp_max);
    p->w1 = UI_PCORE_TAU / ui_pcore_rand_range(rng, r->wander1_period_min, r->wander1_period_max);
    p->ph1 = ui_pcore_rand_range(rng, 0.0f, UI_PCORE_TAU);
    p->amp2 = ui_pcore_rand_range(rng, r->wander2_amp_min, r->wander2_amp_max);
    p->w2 = UI_PCORE_TAU / ui_pcore_rand_range(rng, r->wander2_period_min, r->wander2_period_max);
    p->ph2 = ui_pcore_rand_range(rng, 0.0f, UI_PCORE_TAU);
    p->pulse_w = UI_PCORE_TAU / ui_pcore_rand_range(rng, r->pulse_period_min, r->pulse_period_max);
    p->pulse_ph = ui_pcore_rand_range(rng, 0.0f, UI_PCORE_TAU);

    // Scattered over the whole visible field at once: nothing streams in from an edge.
    p->x = ui_pcore_rand_range(rng, 0.0f, f->width);
    p->y = ui_pcore_rand_range(rng, 0.0f, f->height);
}

uint16_t ui_pcore_set_count(ui_pcore_t *f, uint16_t n) {
    if (n > f->capacity) n = f->capacity;
    for (uint16_t i = f->count; i < n; i++) ui_pcore_spawn(f, i);
    f->count = n;
    return n;
}

void ui_pcore_velocity(const ui_pcore_t *f, uint16_t i, float *vx, float *vy) {
    const ui_pcore_recipe_t *const r = f->recipe;
    const ui_pcore_particle_t *const p = &f->p[i];
    const float heading = p->bias + p->amp1 * sinf(p->ph1) + p->amp2 * sinf(p->ph2);
    // The sway is a displacement A sin(phase); its velocity is A w cos(phase).
    const float sway_v = f->sway_w * cosf(f->sway_ph) * f->width;
    *vx = p->speed * cosf(heading) + r->drift_x * f->width + r->sway_x * sway_v;
    *vy = p->speed * sinf(heading) + r->drift_y * f->width + r->sway_y * sway_v;
}

float ui_pcore_speed_bound(const ui_pcore_t *f) {
    const ui_pcore_recipe_t *const r = f->recipe;
    const float drift = sqrtf(r->drift_x * r->drift_x + r->drift_y * r->drift_y);
    const float sway = sqrtf(r->sway_x * r->sway_x + r->sway_y * r->sway_y) * f->sway_w;
    return (r->speed_max + drift + sway) * f->width;
}

void ui_pcore_wrap(ui_pcore_t *f, uint16_t i) {
    ui_pcore_particle_t *const p = &f->p[i];
    const float d = (float)p->diameter;
    bool bad = false;
    p->x = wrap_axis(p->x, f->width, d, &bad);
    if (bad) p->x = ui_pcore_rand_range(&f->rng, 0.0f, f->width);
    bad = false;
    p->y = wrap_axis(p->y, f->height, d, &bad);
    if (bad) p->y = ui_pcore_rand_range(&f->rng, 0.0f, f->height);
}

void ui_pcore_step(ui_pcore_t *f, float dt) {
    if (!isfinite(dt) || dt <= 0.0f) return;
    if (dt > UI_PCORE_MAX_DT_S) dt = UI_PCORE_MAX_DT_S;
    for (uint16_t i = 0U; i < f->count; i++) {
        ui_pcore_particle_t *const p = &f->p[i];
        float vx, vy;
        ui_pcore_velocity(f, i, &vx, &vy);
        p->x += vx * dt;
        p->y += vy * dt;
        ui_pcore_wrap(f, i);
        p->ph1 = wrap_phase(p->ph1 + p->w1 * dt);
        p->ph2 = wrap_phase(p->ph2 + p->w2 * dt);
        p->pulse_ph = wrap_phase(p->pulse_ph + p->pulse_w * dt);
    }
    f->sway_ph = wrap_phase(f->sway_ph + f->sway_w * dt);
}

float ui_pcore_level(const ui_pcore_t *f, uint16_t i) {
    float floor_level = f->recipe->pulse_floor;
    if (!(floor_level > 0.0f)) floor_level = 0.01f;   // never a pulse that reaches black
    if (floor_level > 1.0f) floor_level = 1.0f;
    const float wave = 0.5f - 0.5f * cosf(f->p[i].pulse_ph);   // 0 at phase 0, 1 at pi
    const float level = floor_level + (1.0f - floor_level) * wave;
    if (level < floor_level) return floor_level;
    return level > 1.0f ? 1.0f : level;
}

void ui_pcore_colour(const ui_pcore_t *f, uint16_t i, uint8_t *r, uint8_t *g, uint8_t *b) {
    const ui_pcore_particle_t *const p = &f->p[i];
    const float level = ui_pcore_level(f, i);
    *r = (uint8_t)((float)p->r * level + 0.5f);
    *g = (uint8_t)((float)p->g * level + 0.5f);
    *b = (uint8_t)((float)p->b * level + 0.5f);
}

void ui_pcore_box(const ui_pcore_t *f, uint16_t i, int32_t *x1, int32_t *y1) {
    const ui_pcore_particle_t *const p = &f->p[i];
    const float half = 0.5f * (float)p->diameter;
    *x1 = (int32_t)floorf(p->x - half + 0.5f);
    *y1 = (int32_t)floorf(p->y - half + 0.5f);
}
