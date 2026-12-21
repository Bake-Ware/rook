#pragma GCC optimize("O3,fast-math")
#include "rookie_sound.h"
#include <cmath>
#include <cstdlib>
#include <cstring>

namespace {
const int TAB = 1024;
float sine[TAB + 1];
inline float sn(float p) { return sine[(int)(p * TAB) & (TAB - 1)]; }   // p in turns
inline float up(float semis) { return exp2f(semis / 12); }
const int ECHO = 8192;                                       // a third of a second

const int8_t MAJOR[] = {0, 2, 4, 5, 7, 9, 11}, PENTA[] = {0, 2, 4, 7, 9}, MINOR[] = {0, 2, 3, 5, 7, 8, 10}, LYDIAN[] = {0, 2, 4, 6, 7, 9, 11}, DORIAN[] = {0, 2, 3, 5, 7, 9, 10}, OPEN[] = {0, 5, 7};
}  // namespace

using namespace cue;

// Instruments: wave, seconds, loudness, attack, FM ratio, FM index, vibrato.
const RookieSound::Kit RookieSound::KIT[] = {
    // a toy: marimba, plastic tocks, a rubber squeak
    {"vinyl", {FM, .32f, .50f, .002f, 4, .9f, 0}, {FM, .05f, .45f, .001f, 2.4f, 1.2f, 0}, {TRI, .16f, .8f, .002f, 1, 0, 0}, {TRI, .10f, .42f, .008f, 1, 0, .012f}, {SIN, .3f, .42f, .01f, 1, 0, .01f},
     523, 1150, 190, 330, PENTA, sizeof PENTA, .30f, 1.0f, 9000, 1, 0, 0, 0, 1},
    // bells, plate and anvils
    {"metal", {FM, 1.1f, .36f, .001f, 3.53f, 2.6f, 0}, {FM, .14f, .34f, .001f, 5.19f, 2.4f, 0}, {FM, .60f, .62f, .001f, 1.41f, 3.2f, 0}, {FM, .13f, .36f, .006f, 1.01f, 2.2f, 0}, {FM, .45f, .30f, .02f, 2.76f, 1.6f, 0},
     440, 2300, 170, 165, MINOR, sizeof MINOR, .32f, 1.5f, 11000, 1, .13f, .28f, .20f, .95f},
    // pen, paper, and a plucked string or two
    {"ink", {TRI, .20f, .55f, .001f, 1, 0, 0}, {NOI, .022f, 1.0f, .001f, 1, 0, 0}, {TRI, .09f, .65f, .001f, 1, 0, 0}, {TRI, .07f, .28f, .01f, 1, 0, .02f}, {TRI, .3f, .20f, .03f, 1, 0, 0},
     294, 4200, 150, 220, DORIAN, sizeof DORIAN, 1.0f, 1.3f, 7500, 1, 0, 0, 0, 1.1f},
    // four channels and a dream
    {"pixel", {SQR, .13f, .30f, .001f, 1, 0, 0}, {SQR, .030f, .28f, .001f, 1, 0, 0}, {TRI, .14f, .8f, .001f, 1, 0, 0}, {PUL, .055f, .30f, .001f, 1, 0, 0}, {PUL, .22f, .28f, .001f, 1, 0, 0},
     523, 1400, 170, 392, MAJOR, sizeof MAJOR, .42f, 1.2f, 9500, 3, 0, 0, 0, 1.4f},
    // blocks of stone and wood
    {"voxel", {TRI, .22f, .62f, .002f, 1, 0, 0}, {FM, .055f, .60f, .001f, 1.51f, 2.0f, 0}, {FM, .15f, .85f, .001f, .51f, 2.2f, 0}, {TRI, .13f, .50f, .012f, 1, 0, .015f}, {TRI, .3f, .45f, .01f, 1, 0, 0},
     330, 520, 150, 175, PENTA, sizeof PENTA, .60f, .42f, 3800, 2, 0, 0, 0, 1.15f},
    // a terminal, a teletype, a modem
    {"ascii", {SQR, .09f, .25f, .001f, 1, 0, 0}, {NOI, .016f, .75f, .0005f, 1, 0, 0}, {FM, .05f, .60f, .001f, 3.1f, 4, 0}, {SIN, .045f, .42f, .002f, 1, 0, 0}, {SQR, .16f, .18f, .002f, 1, 0, 0},
     494, 5200, 240, 1200, OPEN, sizeof OPEN, .45f, 1.7f, 7000, 4, 0, 0, 0, 1.5f},
    // a hologram: glassy, ringing, far away
    {"wire", {FM, .50f, .34f, .006f, 1.5f, 1.4f, .004f}, {FM, .06f, .30f, .001f, 7.1f, 1.5f, 0}, {SIN, .30f, .70f, .003f, 1, 0, 0}, {FM, .10f, .34f, .01f, 1.26f, 2.4f, .02f}, {FM, .5f, .30f, .02f, 1.007f, 1.3f, .01f},
     587, 2600, 210, 294, LYDIAN, sizeof LYDIAN, .22f, 1.6f, 12000, 1, .21f, .48f, .42f, .9f},
    // a cartridge from 1996: electric piano in a big hall
    {"n64", {FM, .42f, .44f, .004f, 2, 1.5f, .003f}, {FM, .05f, .42f, .001f, 3, 1.6f, 0}, {SIN, .22f, .90f, .002f, 1, 0, 0}, {SAW, .11f, .24f, .012f, 1, 0, .02f}, {TRI, .3f, .46f, .008f, 1, 0, .015f},
     392, 1000, 180, 247, MAJOR, sizeof MAJOR, .45f, .75f, 5500, 2, .16f, .38f, .34f, 1},
    // an interface: soft, short, and out of the way
    {"flat", {SIN, .20f, .50f, .006f, 1, 0, 0}, {SIN, .030f, .45f, .002f, 1, 0, 0}, {SIN, .13f, .70f, .004f, 1, 0, 0}, {SIN, .08f, .40f, .012f, 1, 0, 0}, {SIN, .22f, .38f, .02f, 1, 0, 0},
     659, 1500, 260, 440, MAJOR, sizeof MAJOR, .26f, .8f, 6500, 1, 0, 0, 0, 1},
    // a music box, bubbles and a mouse
    {"kawaii", {FM, .55f, .40f, .002f, 3.99f, .55f, 0}, {SIN, .05f, .50f, .001f, 1, 0, 0}, {SIN, .16f, .75f, .004f, 1, 0, .02f}, {SIN, .085f, .42f, .008f, 1, 0, .035f}, {SIN, .25f, .42f, .008f, 1, 0, .03f},
     1047, 900, 330, 880, PENTA, sizeof PENTA, .24f, 1.0f, 12000, 1, .10f, .25f, .18f, .95f},
    // brass, slide whistles and powder
    {"comic", {SAW, .22f, .32f, .014f, 1, 0, .010f}, {FM, .05f, .55f, .001f, 2.7f, 2, 0}, {FM, .26f, .95f, .001f, .7f, 2.6f, 0}, {SAW, .13f, .28f, .02f, 1, 0, .02f}, {SIN, .35f, .52f, .01f, 1, 0, .022f},
     349, 1300, 150, 233, MAJOR, sizeof MAJOR, .85f, 1.1f, 6500, 1, 0, 0, 0, 1.1f},
    // no figure, no fuss: a glass bowl
    {"none", {FM, .90f, .32f, .03f, 2.76f, .35f, .002f}, {FM, .16f, .22f, .010f, 2.76f, .3f, 0}, {SIN, .40f, .55f, .02f, 1, 0, 0}, {SIN, .18f, .34f, .04f, 1, 0, .006f}, {SIN, .6f, .28f, .08f, 1, 0, .004f},
     440, 880, 220, 262, LYDIAN, sizeof LYDIAN, .20f, .6f, 5000, 1, .24f, .42f, .34f, .95f},
};

bool RookieSound::begin(void* (*big)(size_t)) {
    for (int i = 0; i <= TAB; i++) sine[i] = sinf(i * 2 * 3.14159265f / TAB);
    echo_ = (int16_t*)big(ECHO * 2);
    if (echo_) memset(echo_, 0, ECHO * 2);
    k_ = &KIT[0];
    return echo_;
}

void RookieSound::look(const std::string& name) {
    if (name == k_->name) return;
    for (auto& k : KIT)
        if (name == k.name) { k_ = &k; hush(); return; }
}

void RookieSound::hush() {
    for (auto& v : v_) if (v.on) { v.wait = 0; v.left = v.left < 240 ? v.left : 240; v.hold_n = 0; v.mul = v.mul < .96f ? v.mul : .96f; }
}

float RookieSound::deg(int d) const {
    const int m = k_->steps;
    int o = 0;
    while (d < 0) { d += m; o--; }
    while (d >= m) { d -= m; o++; }
    return k_->key * up((float)(k_->scale[d] + 12 * o));
}

RookieSound::Voice* RookieSound::get() {
    Voice* best = &v_[0];
    for (auto& v : v_) {
        if (!v.on) return &v;
        if (v.left + v.wait < best->left + best->wait) best = &v;
    }
    return best;
}

void RookieSound::n(const Ins& i, float hz, float at, float vol, float dur, float to) {
    if (i.wave == NOI) { h(hz, to > 0 ? to : hz * .8f, at, dur > 0 ? dur : i.dur, i.vol * vol, i.atk); return; }
    if (dur <= 0) dur = i.dur;
    Voice& v = *get();
    v = Voice();
    v.wave = i.wave;
    v.wait = (int)(at * RATE);
    v.left = (int)(dur * RATE);
    v.atk_n = (int)(i.atk * RATE) + 1;
    v.atk = 1.0f / v.atk_n;
    v.hold_n = to > 0 ? (int)(v.left * .62f) : 0;           // a slide is heard to its end
    v.mul = expf(-5.8f / (v.left - v.hold_n) * 16);
    v.env = 1;
    v.vol = i.vol * vol * k_->gain;
    v.ph = i.wave == TRI ? .25f : 0;
    v.mph = 0;
    v.inc = hz / RATE;
    v.slide = to > 0 ? expf(logf(to / hz) * 16 / v.left) : 1;
    v.ratio = i.ratio;
    v.index = i.index * .159f;                              // in turns
    v.idx_mul = expf(-3.2f * 16 / v.left);
    v.vib = i.vib;
    v.vph = 0;
    v.on = true;
}

void RookieSound::h(float cut, float to, float at, float dur, float vol, float atk) {
    Voice& v = *get();
    v = Voice();
    v.wave = NOI;
    v.wait = (int)(at * RATE);
    v.left = (int)(dur * RATE);
    v.atk_n = (int)(atk * RATE) + 1;
    v.atk = 1.0f / v.atk_n;
    v.hold_n = dur > .3f ? (int)(v.left * .3f) : 0;
    v.mul = expf(-5.0f / (v.left - v.hold_n) * 16);
    v.env = 1;
    v.vol = vol * k_->gain;
    v.cut = cut;
    v.cut_mul = expf(logf(to / cut) * 16 / v.left);
    v.l1 = v.l2 = 0;
    v.seed = seed_ = seed_ * 69069u + 1;
    v.on = true;
}

void RookieSound::click(float at, float vol, float pitch) { n(k_->click, k_->click_f * pitch, at, vol); }
void RookieSound::thud(float at, float vol, float pitch) {
    n(k_->thud, k_->thud_f * 2.2f * pitch, at, vol, 0, k_->thud_f * .75f * pitch);
    h(1500 * k_->bright, 300, at, .05f, .5f * vol * k_->hiss);
}

// ---- what each look does its own way ----
bool RookieSound::own(uint8_t c, int p) {
    const std::string L = k_->name;
    const float B = k_->bright;
    if (L == "metal") {
        static const Ins ring = {FM, 1.4f, .42f, .001f, 2.76f, 3.0f, 0}, hi = {FM, .9f, .22f, .001f, 5.4f, 2.0f, 0};
        switch (c) {
            case HAMMER: n(ring, 610); n(hi, 1420, 0, .8f); h(7000, 2500, 0, .03f, .4f); return true;
            case SMASH: case THOOM: n(ring, 196, 0, 1.5f, 2.0f); n(ring, 277, .004f, 1, 1.6f); n(hi, 930, 0, .8f); h(5000, 600, 0, .12f, .5f); return true;
            case BANG: n(ring, 98, 0, 1.7f, 2.6f); n(ring, 147, .01f, 1.2f, 2.2f); n(hi, 523, .02f, 1, 1.6f); h(4500, 250, 0, .7f, .7f); return true;
            case CLAP: n(hi, 2093 + 240.0f * (p & 1), 0, 1.1f, .35f); return true;
            case LOCK: click(0, 1.1f, .8f); n(ring, 880, .05f, .8f, .5f); return true;
            case JUMP: n(hi, 740, 0, .8f, .3f); return true;
        }
    } else if (L == "ink") {
        auto stroke = [&](float at, float dur, float vol, float a, float b) { h(a, b, at, dur, vol, .03f); };
        switch (c) {
            case SCRATCH: for (int i = 0; i < 6; i++) stroke(i * .105f + rnd() * .02f, .06f + rnd() * .035f, .55f + .25f * rnd(), 3000 + rnd() * 2600, 3600 + rnd() * 2000); return true;
            case ENTER: for (int i = 0; i < 5; i++) stroke(i * .22f, .19f, .65f, i & 1 ? 5200 : 2600, i & 1 ? 2600 : 5200); lead(0, 1.12f); lead(4, 1.24f); return true;
            case EXIT: for (int i = 0; i < 9; i++) stroke(.25f + i * .10f, .08f, .60f, i & 1 ? 1300 : 1000, i & 1 ? 1000 : 1300); lead(4, .1f, .7f); return true;   // rubbed out
            case SYL: stroke(0, .055f, .5f, 2200 + 500.0f * (p % 5), 3400); n(k_->talk, k_->talk_f * up((float)(p % 5) * 2), 0, .9f); return true;
            case BUZZ: stroke(0, .16f, 1.0f, 2000, 5600); stroke(.17f, .18f, 1.0f, 5600, 1700); thud(.36f); return true;           // crossed out
            case CROSS: stroke(0, .10f, 1, 2400, 5200); stroke(.13f, .10f, 1, 5200, 2400); return true;
            case CHECK: stroke(0, .05f, .8f, 4200, 2600); stroke(.06f, .13f, 1, 2600, 6000); return true;
            case BANG: h(6500, 1800, 0, .30f, 1.1f); thud(.05f, 1.5f); for (int i = 0; i < 6; i++) h(5200, 3000, .3f + i * .09f + rnd() * .04f, .04f, .5f); return true;   // torn up
            case HAMMER: n(k_->click, 2600, 0, 1); n(k_->lead, 1175, 0, .7f, .06f); return true;
            case SPIN: case FWIP: stroke(0, .34f, .8f, 1500, 6000); return true;
        }
    } else if (L == "pixel") {
        auto arp = [&](int d, float at, int k, float each, float vol = 1) { for (int i = 0; i < k; i++) lead(d + i * 2, at + i * each, vol, each * 1.4f); };
        switch (c) {
            case SPARKLE: arp(7, 0, 4, .04f, .8f); return true;
            case JUMP: case HOP: slide(300, 900, 0, .13f, 1); return true;
            case FANFARE: arp(0, 0, 4, .07f); lead(9, .30f, 1, .3f); lead(7, .30f, .7f, .3f); return true;
            case CHECK: lead(7, 0, 1, .06f); lead(11, .06f, 1, .16f); return true;
            case POKE: lead(9, 0, 1, .05f); lead(6, .05f, 1, .05f); lead(11, .10f, 1, .10f); return true;
            case BANG: h(7000, 300, 0, .85f, 1.4f); n(k_->thud, 420, 0, 1.4f, .5f, 45); for (int i = 0; i < 5; i++) n(k_->click, 220.0f / (i + 1) + 60, i * .05f, 1, .05f); return true;
            case ENTER: for (int i = 0; i < 16; i++) n(k_->click, 262 * up((float)((i % 4) * 4 + (i / 4) * 5)), i * .055f, .9f, .05f); arp(4, 1.0f, 3, .06f); return true;
            case EXIT: for (int i = 0; i < 16; i++) n(k_->click, 1568 * up(-(float)((i % 4) * 4 + (i / 4) * 5)), .25f + i * .055f, .9f, .05f); return true;
            case DOT: lead(3 + p * 2, 0, .7f, .05f); return true;
        }
    } else if (L == "voxel") {
        switch (c) {
            case BANG: case SMASH: for (int i = 0; i < (c == BANG ? 11 : 6); i++) { float a = i * .055f * (1 + rnd()); thud(a, 1.3f - i * .09f, .7f + rnd()); } h(1400, 160, 0, .8f, 1.0f); return true;   // rubble
            case HAMMER: click(0, 1.3f, .9f); thud(0, .9f, 1.3f); h(1900, 700, .01f, .06f, .6f); return true;       // a pick on stone
            case ENTER: for (int i = 0; i < 9; i++) { thud(i * .115f, .6f + i * .05f, .8f + i * .09f); click(i * .115f, .6f, .8f + i * .08f); } lead(0, 1.15f); lead(3, 1.27f); return true;   // stacked up
            case EXIT: for (int i = 0; i < 9; i++) { thud(.25f + i * .10f, 1 - i * .08f, 1.5f - i * .09f); click(.25f + i * .10f, .6f, 1.5f - i * .09f); } return true;
            case LAND: thud(0, 1.2f, .8f); h(1100, 300, 0, .10f, .6f); return true;
            case SPARKLE: lead(4, 0, .7f); lead(6, .07f, .6f); return true;
        }
    } else if (L == "ascii") {
        static const Ins fsk = {SIN, .03f, .40f, .001f, 1, 0, 0}, bell = {SQR, .15f, .26f, .001f, 1, 0, 0}, carrier = {SIN, .3f, .26f, .01f, 1, 0, 0};
        auto data = [&](float at, int bits, float vol) { for (int i = 0; i < bits; i++) n(fsk, rnd() < .5f ? 1270 : 2225, at + i * .03f, vol, .034f); };
        switch (c) {
            case ENTER:                                       // a line is opened
                n(carrier, 2100, 0, 1, .28f); data(.30f, 14, .9f); n(carrier, 1200, .30f, .7f, .42f); h(4200, 2600, .74f, .34f, .5f, .02f); n(bell, 988, 1.14f, 1, .16f); return true;
            case EXIT: data(.2f, 10, .8f); h(3600, 900, .5f, .3f, .4f, .01f); n(bell, 494, .85f, 1, .22f); return true;
            case SYL: n(fsk, p & 1 ? 2225 : 1270, 0, 1); n(fsk, (p >> 1) & 1 ? 2225 : 1270, .03f, 1); return true;
            case BUZZ: for (int i = 0; i < 3; i++) n(bell, 880, i * .19f, 1, .11f); return true;
            case BANG: for (int i = 0; i < 14; i++) h(6000 - i * 330.0f, 800, i * .042f, .034f, 1.1f - i * .06f); n(bell, 110, 0, 1.6f, .4f); return true;
            case DOT: n(bell, 660 + 110.0f * p, 0, .6f, .05f); return true;
            case NOTE: n(bell, deg(p / 2), 0, .9f, .12f); return true;
            case SPARKLE: data(0, 5, .6f); return true;
        }
    } else if (L == "wire") {
        static const Ins beam = {SAW, .20f, .22f, .001f, 1, 0, 0}, hum = {FM, 1.2f, .28f, .25f, 1.003f, 1.0f, .01f};
        switch (c) {
            case HAMMER: n(beam, 2400, 0, 1.2f, .13f, 260); n(k_->thud, 330, .02f, .5f); return true;
            case ENTER: n(hum, 110, 0, 1.2f, 1.3f, 440); slide(330, 1760, .1f, 1.0f, .8f); for (int i = 0; i < 6; i++) click(.15f + i * .13f, .6f, .8f + i * .12f); lead(4, 1.15f); return true;
            case EXIT: n(hum, 440, .2f, 1.2f, 1.0f, 70); slide(1760, 220, .25f, .8f, .8f); return true;
            case BANG: n(beam, 1800, 0, 1.6f, .7f, 40); n(k_->thud, 200, 0, 1.4f, .8f, 38); h(6000, 200, 0, .7f, .6f); return true;
            case SMASH: n(beam, 3000, 0, 1.4f, .2f, 120); thud(.02f, 1); return true;
            case BUZZ: for (int i = 0; i < 4; i++) n(beam, i & 1 ? 470 : 640, i * .07f, 1.2f, .075f); return true;
            case TAP: click(0, .7f, .6f + .12f * (p % 7)); return true;
        }
    } else if (L == "kawaii") {
        auto pop = [&](float at, float f, float vol = 1) { n(k_->click, f, at, vol, .055f, f * 2.3f); };
        auto squeak = [&](float a, float b, float at, float dur, float vol = 1) { n(k_->slide, a, at, vol, dur, b); };
        switch (c) {
            case HAMMER: squeak(900, 1900, 0, .07f, 1.1f); squeak(1900, 1000, .07f, .08f, .8f); return true;    // a toy hammer
            case SMASH: squeak(700, 2100, 0, .10f, 1.2f); squeak(2100, 800, .10f, .14f); pop(.02f, 300, 1.2f); return true;
            case BANG: pop(0, 180, 1.6f); h(2200, 500, 0, .25f, .5f); for (int i = 0; i < 8; i++) lead(4 + (int)(rnd() * 8), .10f + i * .07f, .6f, .4f); return true;     // a puff of stars
            case BUZZ: squeak(1200, 620, 0, .22f); squeak(1000, 480, .27f, .34f); return true;
            case SYL: squeak(k_->talk_f * up((float)((p * 3) % 8)), k_->talk_f * up((float)((p * 5) % 9 + 1)), 0, .085f, .9f); return true;
            case JUMP: case HOP: squeak(620, 1500, 0, .11f, .9f); return true;
            case LAND: pop(0, 380, .9f); return true;
            case ENTER: for (int i = 0; i < 12; i++) pop(i * .075f, 320 + i * 75.0f + rnd() * 60, .8f); for (int i = 0; i < 4; i++) lead(i * 2, 1.0f + i * .07f, .8f); return true;
            case EXIT: for (int i = 0; i < 4; i++) lead(6 - i * 2, .15f + i * .09f, .8f); for (int i = 0; i < 9; i++) pop(.5f + i * .07f, 1000 - i * 75.0f, .7f); return true;
            case TAP: pop(0, 560 + 90.0f * (p % 6), .7f); return true;
            case SNORE_OUT: squeak(1300, 760, 0, .6f, .35f); return true;
            case SNORE_IN: h(1200, 2400, 0, .6f, .12f, .2f); return true;
        }
    } else if (L == "comic") {
        static const Ins wah = {SAW, .3f, .42f, .03f, 1, 0, .014f}, zap = {SAW, .1f, .36f, .001f, 1, 0, .25f};
        switch (c) {
            case JUMP: slide(420, 1500, 0, .24f, 1); return true;
            case HOP: slide(500, 1100, 0, .14f, .8f); return true;
            case BUZZ: for (int i = 0; i < 6; i++) n(zap, 1500 - 210.0f * i, i * .055f, 1.2f, .06f, 320); h(6000, 3000, 0, .34f, .8f); return true;
            case HUH: n(wah, 262, 0, 1, .16f, 294); n(wah, 311, .20f, 1, .34f, 466); return true;
            case BANG: h(5200, 130, 0, 1.3f, 1.9f); n(k_->thud, 320, 0, 1.6f, .9f, 36); thud(.16f, 1.1f, .7f); for (int i = 0; i < 6; i++) click(.5f + i * .12f + rnd() * .06f, .6f - i * .07f, .5f + rnd()); return true;
            case ENTER: if (p == 4) return false; slide(300, 1700, .05f, .6f); lead(0, 1.0f, 1, .10f); lead(0, 1.10f, 1, .10f); lead(4, 1.21f, 1.2f, .4f); lead(2, 1.21f, .9f, .4f); return true;    // ta-da
            case EXIT: slide(1700, 260, .2f, .7f); if (p != 4) thud(.95f, 1.1f); return true;
            case CROSS: n(wah, 233, 0, 1, .16f, 220); n(wah, 196, .18f, 1, .30f, 165); return true;
            case SNORE_IN: n(zap, 74, 0, .9f, .75f, 98); h(700, 1500, 0, .75f, .8f, .25f); return true;                                  // sawing wood
            case SNORE_OUT: slide(1500, 620, 0, .85f, .5f); return true;
            case CRANK: click(0, 1.1f, .7f); click(.03f, .8f, 1.2f); return true;
            case FWIP: slide(500, 1900, 0, .2f, .7f); h(2500, 6000, 0, .22f, .9f, .05f); return true;
        }
    } else if (L == "n64") {
        switch (c) {
            case JUMP: n(k_->talk, 330, 0, 1.2f, .16f, 620); slide(260, 640, 0, .16f, .7f); return true;
            case SPARKLE: for (int i = 0; i < 5; i++) lead(7 + i * 2, i * .055f, .7f, .35f); return true;
            case ENTER: if (p == 4) return false; for (int i = 0; i < 8; i++) lead(i, i * .10f, .5f + i * .05f, .3f); lead(7, .95f, 1, .7f); lead(9, .95f, .8f, .7f); lead(11, .95f, .7f, .7f); return true;
        }
    } else if (L == "none" || L == "flat") {
        const bool bowl = L == "none";
        switch (c) {
            case BANG: thud(0, 1.4f, .8f); lead(0, 0, .8f); lead(-3, .05f, .7f); return true;
            case SMASH: case THOOM: thud(0, 1.2f); lead(0, .02f, .6f); return true;
            case HAMMER: thud(0, .7f, 1.4f); click(0, .8f); return true;
            case BUZZ: lead(0, 0, 1); lead(-2, bowl ? .24f : .13f, 1); return true;
            case ENTER: lead(0, .1f, .8f); lead(2, .35f, .8f); lead(4, .60f, .9f); if (bowl) lead(7, .85f, .8f); return true;
            case EXIT: lead(4, .1f, .8f); lead(2, .35f, .8f); lead(0, .60f, .8f); return true;
            case SNORE_IN: case SNORE_OUT: if (bowl) { n(k_->lead, deg(c == SNORE_IN ? -7 : -5), 0, .35f, 1.6f); return true; } break;
        }
    }
    (void)B;
    return false;
}

void RookieSound::play(uint8_t c, int p) {
    if (!k_ || !echo_ || own(c, p)) return;
    const float H = k_->hiss, B = k_->bright, T = k_->talk_f, S = k_->key;
    auto talk = [&](float f, float at, float dur, float to, float vol = 1) { n(k_->talk, f, at, vol, dur, to); };
    switch (c) {
        case SIGN: {                                          // five notes, turned round to suit
            static const int8_t tune[6][5] = {{0, 2, 4, 3, 7}, {0, 4, 2, 7, 9}, {4, 2, 0, 4, 7}, {0, 3, 4, 7, 8}, {7, 4, 5, 2, 0}, {0, 1, 4, 6, 7}};
            const int8_t* m = tune[(k_ - KIT) % 6];
            for (int i = 0; i < 5; i++) lead(m[i], i * .11f + (i == 4 ? .05f : 0), .9f);
            break;
        }
        case POKE: talk(T * 1.5f, 0, .09f, T * 2.2f); talk(T * 1.9f, .12f, .12f, T * 2.6f); break;
        case HELLO: talk(T * 1.2f, 0, .12f, T * 1.7f); talk(T * 1.7f, .17f, .20f, T * 1.25f); break;
        case SPIN: h(700 * B, 3200 * B, 0, .5f, .5f * H, .15f); slide(S * .5f, S * 1.2f, 0, .45f, .7f); break;
        case JUMP: case HOP: slide(S * .55f, S * 1.15f, 0, c == JUMP ? .16f : .10f, c == JUMP ? .8f : .6f); break;
        case LAND: thud(0, .7f); break;
        case YOYO: slide(p & 1 ? 420 : 900, p & 1 ? 900 : 420, 0, .5f, .35f); break;
        case STRETCH: talk(T, 0, 1.2f, T * 1.8f, .55f); break;
        case JUGGLE: lead(p % 3 * 2, 0, .45f, .12f); break;
        case NOD: talk(T * 1.3f, 0, 1.1f, T * .6f, .45f); break;
        case START: talk(T * 1.6f, 0, .10f, T * 2.8f, 1); break;
        case PING: lead(2, 0, .9f); lead(4, .13f, .9f); break;
        case DOT: lead(p, 0, .5f, .10f); break;
        case TICK: click(0, .55f, p & 1 ? .84f : 1); break;
        case FLIP: h(900 * B, 2600 * B, 0, .35f, .7f * H, .1f); click(.40f, .7f, .7f); break;
        case HUH: talk(T, 0, .13f, T * 1.1f); talk(T * 1.2f, .19f, .24f, T * 1.9f); break;
        case SYL: { static const int8_t s[8] = {0, 4, 2, 7, 3, 5, 0, 9}; float f = T * up(s[p & 7]); talk(f, 0, .10f, f * (p & 1 ? .88f : 1.14f), .9f); break; }
        case SPARKLE: for (int i = 0; i < 4; i++) lead(7 + (i * 3 + p) % 6, i * .06f, .45f); break;
        case FANFARE: lead(0, 0, .9f); lead(2, .10f, .9f); lead(4, .20f, .9f); lead(7, .31f, 1.1f, k_->lead.dur * 1.6f); lead(4, .31f, .6f); break;
        case CLAP: h(2600 * B, 1200 * B, 0, .045f, 1.1f * H + .15f); click(0, .6f, 1.0f + .08f * (p & 1)); break;
        case BUZZ: { const float lo = S * .5f < 330 ? 330 : S * .5f; n(k_->lead, lo, 0, 1.2f, .20f); n(k_->lead, lo * .944f, 0, 1.0f, .20f); n(k_->lead, lo * .75f, .22f, 1.2f, .34f); n(k_->lead, lo * .707f, .22f, 1, .34f); break; }
        case SNORE_IN: h(350 * B, 900 * B, 0, .9f, .45f * H + .06f, .35f); talk(T * .42f, .1f, .7f, T * .5f, .35f); break;
        case SNORE_OUT: h(1000 * B, 350 * B, 0, 1.0f, .35f * H + .05f, .1f); slide(S * .9f, S * .5f, .1f, .6f, .18f); break;
        case SCAN: slide(S * (p & 1 ? 1.5f : .8f), S * (p & 1 ? .8f : 1.5f), 0, .5f, .35f); click(.55f, .6f, 1.2f); break;
        case ORBIT: slide(S * .75f, S * 1.5f, 0, .45f, .4f); lead(7, .5f, .4f); break;
        case PAGE: h(1300 * B, 4200 * B, 0, .26f, .8f * H + .1f, .08f); h(2600 * B, 1200 * B, .27f, .05f, .7f * H); break;
        case SCRATCH: for (int i = 0; i < 6; i++) h((2600 + rnd() * 1200) * B, 2200 * B, i * .11f + rnd() * .02f, .05f, .5f * H + .05f, .01f); break;
        case CHECK: lead(4, 0, .8f); lead(7, .09f, .9f); break;
        case CROSS: lead(1, 0, .8f); lead(-2, .12f, .9f); break;
        case TAP: click(0, .55f + .25f * rnd(), .85f + .30f * rnd()); break;
        case DROP: slide(S * 1.4f, S * .7f, 0, .20f, .5f); thud(.22f, .55f, 1.2f); break;
        case LIFT: slide(S * .7f, S * 1.5f, 0, .26f, .5f); lead(7, .26f, .35f, .1f); break;
        case FUSE: click(0, .9f, 1.0f + .18f * p); break;
        case PLUNGE: slide(S * .9f, S * .4f, 0, .12f, .7f); click(.1f, 1, .7f); break;
        case BANG: h(3800 * B, 140, 0, 1.0f, 1.1f * H + .5f); n(k_->thud, 380, 0, 1.6f, .7f, 40); thud(.09f, 1.0f, .7f); break;
        case POP: n(k_->click, k_->click_f * .6f, 0, 1, .06f, k_->click_f * 1.3f); break;
        case SWING: h(700 * B, 2400 * B, 0, .30f, .5f * H, .15f); break;
        case SMASH: thud(0, 1.5f, .9f); click(0, 1.2f, .7f); h(3000 * B, 300, 0, .28f, .9f * H + .2f); break;
        case LAUNCH: h(500 * B, 2800 * B, 0, 2.6f, 1.0f * H + .3f, .4f); n(k_->thud, 70, 0, .8f, 1.6f, 160); slide(S * .3f, S * 1.8f, .3f, 1.9f, .5f); break;
        case SHOVE: h(420, 700, 0, .42f, .8f * H + .2f, .10f); talk(T * .8f, 0, .22f, T * .65f, .8f); break;
        case CRANK: click(0, .8f, .72f + .05f * (p % 14)); click(.035f, .45f, 1.1f + .05f * (p % 14)); break;
        case BOING: for (int i = 0; i < 5; i++) slide(S * .5f * (1 + .1f * i), S * .95f, i * .085f, .08f, 1 - i * .16f); break;
        case FWIP: h(1200 * B, 5200 * B, 0, .24f, .9f * H + .1f, .06f); slide(S * .8f, S * 2.0f, 0, .22f, .4f); break;
        case LOCK: click(0, 1.2f, .6f); click(.06f, 1.0f, 1.0f); lead(4, .12f, .6f); break;
        case NOTE: lead(p, 0, .75f); break;
        case HAMMER: click(0, 1.1f, 1.3f); lead(7, 0, .8f, k_->lead.dur * .7f); thud(0, .6f, 1.3f); break;
        case ENTER:
            for (int i = 0; i < 10; i++) lead(i + (i & 1) * 3, i * .085f, .28f + .02f * i, .14f);
            if (p == 2) slide(S * 2.0f, S * .5f, .1f, 1.0f, .4f);
            if (p == 3) slide(S * .35f, S * 1.3f, .40f, .35f, .7f);
            if (p == 4) { slide(S * 2.6f, S * .5f, 0, .42f, .8f); break; }
            lead(7, 1.02f, .8f); lead(11, 1.12f, .8f);
            break;
        case EXIT:
            talk(T * 1.6f, 0, .12f, T * 1.2f, .8f);
            if (p == 4) { slide(S * .5f, S * 3.0f, .40f, .45f, .9f); h(900 * B, 3200 * B, .40f, .5f, .6f * H, .05f); break; }
            for (int i = 0; i < 10; i++) lead(12 - i - (i & 1) * 3, .30f + i * .085f, .42f - .02f * i, .14f);
            break;
        case THOOM: thud(0, 1.7f, .7f); h(1800 * B, 160, 0, .45f, .9f * H + .3f); break;
        case POOF: h(2400 * B, 400, 0, .55f, 1.0f * H + .25f, .004f); thud(0, .7f, .9f); break;
        default: break;
    }
}

// ---- sound ----
void RookieSound::render(int16_t* out, int count) {
    if (!k_) { memset(out, 0, count * 2); return; }
    const float dull = 1 - expf(-2 * 3.14159265f * k_->tone / RATE);
    const int hold = k_->hold, delay = (int)(k_->echo * RATE);
    float buf[16];
    for (int at = 0; at < count; at += 16) {
        memset(buf, 0, sizeof buf);
        bool any = false;
        for (auto& v : v_) {
            if (!v.on) continue;
            any = true;
            if (v.wait >= 16) { v.wait -= 16; continue; }
            v.wait = 0;
            if (v.left <= 0) { v.on = false; continue; }
            float g = v.vol, dg = 0;
            if (v.atk_n > 0) {                               // coming in
                const float a = 1 - v.atk_n * v.atk;
                const int rest = v.atk_n - 16;
                g *= a;
                dg = v.vol * ((rest > 0 ? 1 - rest * v.atk : 1) - a) / 16;
                v.atk_n = rest;
            } else {
                g *= v.env;
                if (v.hold_n > 0) v.hold_n -= 16;
                else v.env *= v.mul;
                dg = (v.vol * v.env - g) / 16;
            }
            v.left -= 16;
            if (v.wave == NOI) {
                float c1 = 1 - expf(-6.2832f * v.cut / RATE), c2 = c1 * .22f, l1 = v.l1, l2 = v.l2;
                uint32_t s = v.seed;
                for (int i = 0; i < 16; i++) {
                    s = s * 1664525u + 1013904223u;
                    l1 += ((float)(int32_t)s * (1 / 2147483648.0f) - l1) * c1;
                    l2 += (l1 - l2) * c2;
                    buf[i] += (l1 - l2) * 1.5f * g;
                    g += dg;
                }
                v.l1 = l1; v.l2 = l2; v.seed = s;
                v.cut *= v.cut_mul;
                continue;
            }
            float inc = v.inc;
            if (v.vib > 0) { inc *= 1 + v.vib * sn(v.vph); v.vph += 6.2f * 16 / RATE; if (v.vph >= 1) v.vph -= 1; }
            v.inc *= v.slide;
            float ph = v.ph;
            switch (v.wave) {
                case SIN: for (int i = 0; i < 16; i++) { buf[i] += sn(ph) * g; g += dg; ph += inc; } break;
                case FM: {
                    float m = v.mph;
                    const float mi = inc * v.ratio, x = v.index;
                    for (int i = 0; i < 16; i++) { buf[i] += sn(ph + 4 + x * sn(m)) * g; g += dg; ph += inc; m += mi; }
                    v.mph = m - (int)m;
                    v.index *= v.idx_mul;
                    break;
                }
                case TRI: for (int i = 0; i < 16; i++) { buf[i] += (fabsf(4 * ph - 2) - 1) * g; g += dg; ph += inc; if (ph >= 1) ph -= 1; } break;
                case SAW:                                     // with its corner taken off
                    for (int i = 0; i < 16; i++) { float s = 2 * ph - 1; if (ph > 1 - 2 * inc) s = 1 - (ph - 1 + 2 * inc) / inc; buf[i] += s * g; g += dg; ph += inc; if (ph >= 1) ph -= 1; }
                    break;
                default: {
                    const float w = v.wave == PUL ? .25f : .5f;
                    for (int i = 0; i < 16; i++) { buf[i] += (ph < w ? 1 - w : -w) * 1.5f * g; g += dg; ph += inc; if (ph >= 1) ph -= 1; }
                }
            }
            v.ph = ph - (int)ph;
        }
        for (int i = 0; i < 16; i++) {
            float x = buf[i];
            if (hold > 1) {                                  // coarse in time, and in steps
                if (++held_ >= hold) { held_ = 0; held_v_ = (float)(int)(x * 40 + (x > 0 ? .5f : -.5f)) * (1 / 40.0f); }
                x = held_v_;
            }
            dull_ += (x - dull_) * dull;
            x = dull_;
            if (delay) {
                float e = echo_[(echo_at_ - delay) & (ECHO - 1)] * (1 / 32768.0f);
                float in = x + e * k_->feed;
                in = in > .98f ? .98f : in < -.98f ? -.98f : in;
                echo_[echo_at_] = (int16_t)(in * 32767);
                echo_at_ = (echo_at_ + 1) & (ECHO - 1);
                x += e * k_->wet;
            }
            dc_ += (x - dc_) * .004f;                        // nothing the little speaker cannot move
            x = (x - dc_) * .9f;
            x = x / (1 + .55f * fabsf(x)) * 1.25f;           // loud things lean on each other, not on the rail
            x = x > 1 ? 1 : x < -1 ? -1 : x;
            out[at + i] = (int16_t)(x * 32000);
        }
        if (any) idle_ = 0;
        else if (idle_ < 1 << 30) idle_ += 16;
    }
}
