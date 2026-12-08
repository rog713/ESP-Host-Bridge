// The screensaver's particle field, the simulation only: plain C, no LVGL, no ESP-IDF. Ported from the keypad
// project's screensaver (firmware/app/main/features/screensaver/particles_v2_core.c there), the owner's choice for this
// display ("we need to use the screensaver from our keypad project here"). ui_overlays.c draws it;
// tests/host/test_particles.c drives it on the Mac.
//
// A field is a number of discs, each with its own size, colour, brightness pulse and meandering path, carried by a
// velocity shared by the whole field (a drift to the right and a slow sway up and down), wrapping at the four edges.
// Everything a look is made of sits in a recipe; ui_pcore_recipe_keypad is the keypad's look.
//
// Units: positions and diameters in pixels; a recipe's lengths and speeds in shares of the field's width (so the look
// keeps its proportions on any panel: the keypad's 480 px wide portrait panel, this display's 456 x 280), its times in
// seconds, its angles in radians, 0 pointing right and +pi/2 pointing down.
//
// Every phase is kept in [0, 2*pi), so a field that runs for days loses no precision, and a step longer than
// UI_PCORE_MAX_DT_S is cut to it: a stalled caller resumes with one bounded step, never a jump across the screen. The
// caller owns the particle storage; the core allocates nothing and has no static state.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define UI_PCORE_MAX_DT_S 0.25f   // the longest step the core takes at once

// One colour family: a full-strength colour, its share of the field, and how far each channel of a particle's own
// colour may stray from it (uniform in +-jitter, clamped to 0..255).
typedef struct {
    uint8_t r, g, b;
    uint8_t jitter;
    uint16_t weight;   // relative share
} ui_pcore_family_t;

// A look. A particle's own velocity is speed * (cos h, sin h), its heading h its own bias plus two sine waves (the
// meander); the field adds the drift and the sway's velocity to every particle alike.
typedef struct {
    const ui_pcore_family_t *families;
    uint8_t family_count;            // 1..255
    const uint16_t *sizes_permille;  // diameters, in thousandths of the field's width, each an equal share
    uint8_t size_count;              // 1..255
    float speed_min, speed_max;      // own speed, widths per second, uniform per particle
    float heading;                   // the mean heading of the particles' own motion
    float heading_spread;            // each particle's bias, uniform in heading +- spread
    float wander1_amp_min, wander1_amp_max;        // the slow meander: amplitude, radians
    float wander1_period_min, wander1_period_max;  // and its period, seconds
    float wander2_amp_min, wander2_amp_max;        // the quicker meander laid on it
    float wander2_period_min, wander2_period_max;
    float pulse_floor;                             // the dimmest brightness, a share of full, (0, 1]
    float pulse_period_min, pulse_period_max;      // seconds per brightness cycle, uniform per particle
    float drift_x, drift_y;          // the shared drift, widths per second
    float sway_x, sway_y;            // the shared sway's displacement amplitude, widths
    float sway_period;               // seconds; 0 for no sway
} ui_pcore_recipe_t;

typedef struct {
    float x, y;          // centre, pixels; kept in [-d/2, size + d/2) on each axis (ui_pcore_wrap)
    float speed;         // own speed, pixels per second
    float bias;          // heading bias, radians
    float amp1, amp2;    // meander amplitudes, radians
    float w1, w2;        // meander angular rates, radians per second
    float ph1, ph2;      // meander phases, [0, 2*pi)
    float pulse_w;       // pulse angular rate, radians per second
    float pulse_ph;      // pulse phase, [0, 2*pi); 0 is the dimmest point
    uint8_t diameter;    // pixels, at least 1, fixed for the particle's life
    uint8_t family;      // index into the recipe's families
    uint8_t r, g, b;     // full-strength colour, fixed for the particle's life
} ui_pcore_particle_t;

typedef struct {
    ui_pcore_particle_t *p;   // caller storage, capacity entries
    uint16_t capacity;
    uint16_t count;           // particles in use: p[0..count)
    float width, height;      // the field, pixels
    const ui_pcore_recipe_t *recipe;
    uint32_t rng;             // xorshift32 state, never 0
    float sway_ph;            // the shared sway's phase, [0, 2*pi)
    float sway_w;             // its angular rate, radians per second (0: no sway)
} ui_pcore_t;

// The keypad's look: discs of five sizes from about 1 % to 3 % of the width; about half saturated blue, a fifth azure,
// a quarter violet; brightness pulsing between 40 % and full every 4 to 5 s; a meandering own motion leaning right
// plus a rightward drift, about a tenth of the width per second in all, and a 20 s sway up and down.
extern const ui_pcore_recipe_t ui_pcore_recipe_keypad;

// xorshift32, the core's only randomness, so a seed decides everything. A zero state is replaced by a fixed one.
uint32_t ui_pcore_rand(uint32_t *state);
// Uniform in [lo, hi).
float ui_pcore_rand_range(uint32_t *state, float lo, float hi);

// Starts a field of width x height pixels with no particles. storage holds capacity entries. Any seed (0 included).
void ui_pcore_init(ui_pcore_t *f, ui_pcore_particle_t *storage, uint16_t capacity, const ui_pcore_recipe_t *recipe,
                   float width, float height, uint32_t seed);

// Makes the field hold n particles (clamped to the capacity) and returns the count. New particles are drawn from the
// recipe and scattered over the whole field at once; existing ones keep their places; a smaller n drops the last.
uint16_t ui_pcore_set_count(ui_pcore_t *f, uint16_t n);

// A new particle in p[i] from the recipe, placed uniformly over the field.
void ui_pcore_spawn(ui_pcore_t *f, uint16_t i);

// Advances every particle by dt seconds (clamped to [0, UI_PCORE_MAX_DT_S]; a NaN or infinite dt moves nothing).
void ui_pcore_step(ui_pcore_t *f, float dt);

// The velocity particle i moves with now, pixels per second: its own plus the shared drift and sway.
void ui_pcore_velocity(const ui_pcore_t *f, uint16_t i, float *vx, float *vy);

// The fastest any particle of this field can move, pixels per second.
float ui_pcore_speed_bound(const ui_pcore_t *f);

// Puts particle i back inside the wrapped domain, on each axis [-d/2, size + d/2): a disc leaves an edge whole before
// it re-enters, hidden, just beyond the opposite one. A non-finite coordinate is replaced by a random one.
void ui_pcore_wrap(ui_pcore_t *f, uint16_t i);

// Particle i's brightness now, in [pulse_floor, 1]: a raised cosine of its pulse phase.
float ui_pcore_level(const ui_pcore_t *f, uint16_t i);

// Particle i's colour now: its own colour scaled by its brightness (drawn on black, so dimming is fading).
void ui_pcore_colour(const ui_pcore_t *f, uint16_t i, uint8_t *r, uint8_t *g, uint8_t *b);

// The top-left pixel of particle i's d x d box, its centre rounded to the nearest pixel.
void ui_pcore_box(const ui_pcore_t *f, uint16_t i, int32_t *x1, int32_t *y1);

#ifdef __cplusplus
}
#endif
