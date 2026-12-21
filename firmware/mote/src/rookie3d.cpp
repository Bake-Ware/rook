#if defined(ESP_PLATFORM)
#pragma GCC optimize("O3")                // before the header, or what it has inline is not
#include <esp_random.h>
#endif
#include "rookie3d.h"
#include <cstring>

using namespace r3;

namespace {

const float FY = -1.55f;                                  // the floor he stands on

enum State {
    IDLE, LISTENING, THINKING, WAITING, CONFUSED, TALKING, HAPPY_, ERROR_, SLEEPING, LOADING, SEARCHING, WEBSEARCH,
    READING, WRITING, DELETE_, EXEC, DOWNLOADING, UPLOADING, TESTING, DEPLOYING, SPAWNING, MESSAGING, LOCKING, MUSIC,
    WORKING, ENTER, EXIT, HIDDEN, STATES
};
struct StateDef { const char* name; int variants; };
const StateDef STATE[STATES] = {
    {"idle", 1}, {"listening", 1}, {"thinking", 1}, {"waiting", 1}, {"confused", 1}, {"talking", 1}, {"happy", 3},
    {"error", 1}, {"sleeping", 1}, {"loading", 1}, {"searching", 1}, {"websearch", 1}, {"reading", 1}, {"writing", 1},
    {"delete", 2}, {"exec", 1}, {"downloading", 1}, {"uploading", 1}, {"testing", 1}, {"deploying", 2}, {"spawning", 1},
    {"messaging", 1}, {"locking", 1}, {"music", 1}, {"working", 1}, {"enter", 5}, {"exit", 5}, {"hidden", 1}};

enum Look { VINYL, METAL, INK, PIXEL, VOXEL, ASCII, WIRE, N64, FLAT, KAWAII, COMIC, NONE, LOOKS };
enum BodyKind { STOUT, SITE, CUBES, LOWPOLY, SOFT, BODIES };
struct LookDef {
    const char* name;
    int cap, body, cell;
    float eyes, line;                                     // how big his eyes are, how thick his lines
};
const LookDef LOOK[LOOKS] = {
    {"vinyl", CAP_SATIN, STOUT, 1, 1, 1},                 // the toy
    {"metal", CAP_METAL, STOUT, 1, 1, 1},
    {"ink", CAP_TOON, SITE, 1, 1, 1},                     // the site's own artwork
    {"pixel", CAP_PIXEL, STOUT, 6, 1.12f, 2.1f},          // and the site's nine styles, in the round
    {"voxel", CAP_SATIN, CUBES, 1, 1.12f, 1.9f},
    {"ascii", CAP_SATIN, STOUT, 1, 1.10f, 1.7f},
    {"wire", CAP_HOLO, STOUT, 1, 1, 1},
    {"n64", CAP_SATIN, LOWPOLY, 3, 1.05f, 1.6f},
    {"flat", CAP_FLAT, STOUT, 1, .95f, 1.1f},
    {"kawaii", CAP_SOFT, SOFT, 1, 1.42f, 1.15f},
    {"comic", CAP_COMIC, STOUT, 1, 1.05f, 1.45f},
    {"none", CAP_SATIN, STOUT, 1, 1, 1}};

// The site's themes (rookie.js), with a light of its own colour behind him for each.
struct ThemeDef {
    const char* name;
    uint32_t o, s, S, d, h, g, y, r, b, t, n, rim;
};
const ThemeDef THEME[] = {
    {"stone", 0x1b1a2e, 0xc9c3d9, 0x8f88a8, 0x6c6587, 0xeeeaf7, 0x5a5480, 0xf2b84b, 0xef5e6a, 0x8fd3f4, 0x6fcf97, 0x8a6a3a, 0x5fc8ff},
    {"rook", 0x0f0e17, 0xf2b84b, 0xc8902e, 0x8a6420, 0xffd889, 0x4a3a16, 0x8fd3f4, 0xef5e6a, 0xa9c8f0, 0x6fcf97, 0x6c6587, 0x6a8cff},
    {"gameboy", 0x0f380f, 0x8bac0f, 0x306230, 0x255025, 0x9bbc0f, 0x1c4a1c, 0x9bbc0f, 0x306230, 0x9bbc0f, 0x8bac0f, 0x306230, 0x9bbc0f},
    {"amber", 0x1a0f00, 0xe39a1c, 0xb06f00, 0x7a4a00, 0xffc54d, 0x3b2300, 0xffd37a, 0xffb347, 0xffc54d, 0xe39a1c, 0xb06f00, 0xff7a1a},
    {"cga", 0x000000, 0xff55ff, 0xaa00aa, 0x550055, 0xffffff, 0x222222, 0xffffff, 0xff55ff, 0x55ffff, 0x55ffff, 0xaa00aa, 0x55ffff},
    {"ghost", 0xdfe7ff, 0x34314c, 0x25223a, 0x1a1828, 0x57527a, 0x9aa4ff, 0xf2b84b, 0xef5e6a, 0x8fd3f4, 0x6fcf97, 0x5a5480, 0x9aa4ff},
    {"rose", 0x4a2a3a, 0xffd6e7, 0xf3a6c6, 0xd97aa6, 0xfff0f6, 0x7a4a66, 0xffd166, 0xff6b6b, 0x9ad0ff, 0x8be0a8, 0xb07a4a, 0xff7fb0},
    {"matrix", 0x00140a, 0x1fbf5a, 0x128a3f, 0x0b5a2a, 0x7dffb0, 0x0b3a1c, 0xbaffc9, 0xff4d4d, 0x7dffb0, 0x3dff7a, 0x128a3f, 0x3dff7a}};
const int THEMES = sizeof(THEME) / sizeof(THEME[0]);

float s1(float a) { return sinf(a); }
float bump(float t, float a, float b) { return t <= a || t >= b ? 0 : sinf((t - a) / (b - a) * KPI); }
float ease(float t, float a, float b) { return smooth((t - a) / (b - a)); }
float backout(float t) { t = sat(t); float q = t - 1; return 1 + 2.2f * q * q * q + 1.2f * q * q; }

}  // namespace

std::vector<std::string> Rookie3D::states() { std::vector<std::string> o; for (auto& s : STATE) o.push_back(s.name); return o; }
std::vector<std::string> Rookie3D::looks() { std::vector<std::string> o; for (auto& l : LOOK) o.push_back(l.name); return o; }
std::vector<std::string> Rookie3D::themes() { std::vector<std::string> o; for (auto& t : THEME) o.push_back(t.name); return o; }
const char* Rookie3D::state() const { return STATE[state_].name; }
const char* Rookie3D::look() const { return LOOK[look_].name; }
const char* Rookie3D::theme() const { return THEME[theme_].name; }

bool Rookie3D::set(const std::string& name, int variant) {
    for (int i = 0; i < STATES; i++) {
        if (name != STATE[i].name) continue;
        if (i == state_ && variant < 0) return true;
        state_ = i;
        var_ = variant >= 0 && variant < STATE[i].variants ? variant : (int)(rnd() * STATE[i].variants) % STATE[i].variants;
        t_ = 0;
        idle_ = -1;
        idle_at_ = 3 + rnd() * 4;
        return true;
    }
    return false;
}

bool Rookie3D::look(const std::string& name) {
    for (int i = 0; i < LOOKS; i++)
        if (name == LOOK[i].name) {
            if (i != look_) { look_ = i; if (ready_) paint(); }
            return true;
        }
    return false;
}

bool Rookie3D::theme(const std::string& name) {
    for (int i = 0; i < THEMES; i++)
        if (name == THEME[i].name) {
            if (i != theme_) { theme_ = i; if (ready_) paint(); }
            return true;
        }
    return false;
}

bool Rookie3D::begin() {
#if defined(ESP_PLATFORM)
    seed_ = esp_random();
#endif
    if (!scene.begin()) return false;
    build();
    scene.face = this;
    ready_ = true;
    paint();
    return true;
}

// ---- his parts ----------------------------------------------------------------------------------

void Rookie3D::build() {
    Builder B;
    typedef Builder::P P;
    {   // the site's rook, stouter, so there is room for a face
        const P p[] = {{0, -1.55f, .4f}, {1.18f, -1.55f, .55f}, {1.27f, -1.46f, .8f}, {1.27f, -1.27f, 1}, {1.13f, -1.15f, .8f}, {1.10f, -1.03f, .95f},
                       {.985f, -.97f, .72f}, {.955f, -.86f, .82f}, {.90f, -.66f, .95f}, {.865f, -.25f, 1}, {.865f, .15f, 1}, {.90f, .48f, .93f},
                       {.98f, .70f, .74f}, {1.03f, .80f, .66f}, {1.17f, .85f, .72f}, {1.17f, 1.05f, 1}, {1.12f, 1.12f, .95f}, {1.12f, 1.33f, 1},
                       {.78f, 1.33f, .8f}, {.78f, 1.08f, .35f}, {0, 1.08f, .3f}};
        B.lathe(p, sizeof p / sizeof p[0], 24, .035f, -.72f, .72f, .865f);
        for (int i = 0; i < 6; i++) B.arcbox(i * KPI / 3 - .34f, i * KPI / 3 + .34f, .76f, 1.14f, 1.28f, 1.78f, .045f, 3, .62f);
        body_[0] = B.done();
    }
    {   // the site's rook itself (rook-scene.js), its height brought to his
        const float k = .86f, y0 = FY + 2.15f * k;
        const float q[][3] = {{0, -2.15f, .5f}, {1.08f, -2.15f, 1}, {1.12f, -2.06f, 1}, {1.12f, -1.91f, 1}, {.98f, -1.79f, 1}, {.96f, -1.67f, 1}, {.84f, -1.61f, 1},
                              {.81f, -1.44f, 1}, {.74f, -1.35f, 1}, {.66f, -.93f, 1}, {.62f, .46f, 1}, {.66f, .76f, 1}, {.75f, .98f, 1}, {.78f, 1.09f, 1},
                              {.90f, 1.14f, 1}, {.90f, 1.31f, 1}, {.86f, 1.39f, 1}, {.86f, 1.58f, 1}, {.59f, 1.58f, 1}, {.59f, 1.22f, 1}, {0, 1.22f, 1}};
        P p[21];
        for (int i = 0; i < 21; i++) p[i] = {q[i][0] * k, q[i][1] * k + y0, q[i][2]};
        B.lathe(p, 21, 24, .022f, -.45f, 1.02f, .62f * k);
        for (int i = 0; i < 6; i++) B.arcbox(i * KPI / 3 - .34f, i * KPI / 3 + .34f, .58f * k, .88f * k, 1.54f * k + y0, 2.07f * k + y0, .022f, 3, 1);
        body_[1] = B.done();
    }
    {   // of cubes, turned from the same outline
        struct In {
            static float lathe(float y) {
                static const float p[][2] = {{-1.55f, 1.25f}, {-1.20f, 1.25f}, {-1.19f, 1.06f}, {-.98f, 1.06f}, {-.97f, .94f}, {.62f, .94f}, {.63f, 1.0f}, {.80f, 1.0f}, {.81f, 1.17f}, {1.34f, 1.17f}, {1.80f, 1.17f}};
                for (int i = 0; i < 10; i++)
                    if (y >= p[i][0] && y <= p[i + 1][0]) return p[i][1];
                return 0;
            }
            static bool rook(const V3& q, void*) {
                float r = sqrtf(q.x * q.x + q.z * q.z);
                if (r > lathe(q.y) + .02f) return false;
                if (q.y > 1.14f && r < .66f) return false;
                if (q.y > 1.36f) {                            // merlons: front, back and the four between
                    float a = atan2f(q.x, q.z) / (KPI / 3), f = fabsf(a - floorf(a + .5f));
                    return f < .29f;
                }
                return true;
            }
            static bool ball(const V3& q, void*) { return dot(q, q) < 1.02f; }
            static bool pawn(const V3& q, void*) {
                float r = sqrtf(q.x * q.x + q.z * q.z), y = q.y;
                return y < .13f ? r < .46f : y < .28f ? r < .36f : y < .58f ? r < .22f : y < .70f ? r < .32f : r * r + (y - .95f) * (y - .95f) < .083f;
            }
        };
        B.cubes({-1.33f, -1.55f, -1.33f}, {1.33f, 1.80f, 1.33f}, .19f, In::rook, nullptr, -.95f, .80f);
        body_[CUBES] = B.done();
        B.cubes({-1.25f, -1.25f, -1.25f}, {1.25f, 1.25f, 1.25f}, .5f, In::ball, nullptr);
        vball_ = B.done();
        B.cubes({-.5f, 0, -.5f}, {.5f, 1.26f, .5f}, .115f, In::pawn, nullptr);
        vpawn_ = B.done();
    }
    {   // as few sides as will do
        const P p[] = {{0, -1.55f, .5f}, {1.27f, -1.55f, .8f}, {1.27f, -1.22f, 1}, {1.02f, -.98f, .85f}, {.90f, -.60f, .95f}, {.90f, .45f, .95f}, {1.02f, .80f, .75f}, {1.18f, .88f, .9f}, {1.18f, 1.33f, 1},
                       {.78f, 1.33f, .8f}, {.78f, 1.08f, .4f}, {0, 1.08f, .35f}};
        B.lathe(p, sizeof p / sizeof p[0], 10, 0, -.62f, .62f, .90f);
        for (int i = 0; i < 6; i++) B.arcbox(i * KPI / 3 - .33f, i * KPI / 3 + .33f, .78f, 1.18f, 1.30f, 1.80f, .001f, 1, .7f);
        B.facet();
        body_[LOWPOLY] = B.done();
        B.ball({}, {1.08f, 1.08f, 1.08f}, 6, 4);
        B.facet();
        lball_ = B.done();
    }
    {   // a marshmallow
        const P p[] = {{0, -1.55f, .6f}, {1.10f, -1.55f, .75f}, {1.30f, -1.42f, .95f}, {1.32f, -1.22f, 1}, {1.18f, -1.06f, .95f}, {1.03f, -.92f, .92f}, {.985f, -.55f, 1}, {.985f, .25f, 1}, {1.02f, .55f, .97f},
                       {1.14f, .74f, .92f}, {1.26f, .86f, .95f}, {1.28f, 1.05f, 1}, {1.20f, 1.28f, 1}, {.80f, 1.30f, .9f}, {.76f, 1.10f, .6f}, {0, 1.08f, .55f}};
        B.lathe(p, sizeof p / sizeof p[0], 24, .10f, -.80f, .72f, .985f);
        for (int i = 0; i < 6; i++) B.arcbox(i * KPI / 3 - .36f, i * KPI / 3 + .36f, .74f, 1.22f, 1.18f, 1.76f, .125f, 3, .85f);
        body_[SOFT] = B.done();
    }
    B.ball({}, {1, 1, 1}, 14, 8);
    ball_ = B.done();
    B.box({.5f, .5f, .5f}, .07f);
    cube_ = B.done();
    B.box({.5f, .64f, .045f}, .035f);
    slab_ = B.done();
    {
        const P p[] = {{0, 0, .7f}, {1, 0, .8f}, {1, 1, 1}, {0, 1, 1}};
        B.lathe(p, 4, 14, .06f);
        tube_ = B.done();
        const P q[] = {{0, 0, .7f}, {1, 0, .8f}, {.02f, 1, 1}, {0, 1, 1}};
        B.lathe(q, 4, 16, .04f);
        cone_ = B.done();
        const P c[] = {{0, 0, .6f}, {.8f, 0, .7f}, {1, .2f, .9f}, {1, .6f, 1}, {.72f, .85f, 1}, {0, .92f, 1}};
        B.lathe(c, 6, 18, .1f);
        cup_ = B.done();
    }
    B.torus(.36f, .055f, 24, 8);
    B.box({.055f, .26f, .055f}, .03f, {0, -.66f, 0});
    lens_ = B.done();
    B.torus(1.12f, .085f, 22, 8, -KPI / 2, KPI / 2);
    band_ = B.done();
    {   // the site's pawn, a little rounder in the head
        P p[24] = {{0, 0, .6f}, {.42f, 0, .8f}, {.45f, .05f, 1}, {.45f, .12f, 1}, {.37f, .18f, .85f}, {.34f, .25f, 1}, {.26f, .30f, .8f}, {.18f, .56f, .9f}, {.29f, .62f, .85f}, {.30f, .68f, 1}, {.16f, .72f, .7f}};
        int n = 11;
        for (int i = 0; i <= 8; i++) { float a = -1.0f + i / 8.0f * (KPI / 2 + 1.0f); p[n++] = {cosf(a) * .27f, .95f + sinf(a) * .27f, 1}; }
        B.lathe(p, n, 20, .02f);
        pawn_ = B.done();
    }
    B.torus(.17f, .05f, 14, 7);                               // the key: a bow of two loops on a stem
    for (int i = 0; i < B.nv; i++) B.v[i].x -= .17f;
    { int from = B.nv; B.torus(.17f, .05f, 14, 7); for (int i = from; i < B.nv; i++) B.v[i].x += .17f; }
    B.box({.05f, .22f, .05f}, .03f, {0, -.2f, 0});
    key_ = B.done();
    B.box({.30f, .15f, .15f}, .05f);
    hammer_ = B.done();
    {
        const P p[] = {{0, 0, .4f}, {.16f, 0, .6f}, {.22f, .10f, .9f}, {.29f, .38f, 1}, {.28f, .72f, 1}, {.20f, 1.0f, 1}, {.09f, 1.2f, 1}, {0, 1.26f, 1}};
        B.lathe(p, 8, 18, .03f);
        rocket_ = B.done();
    }
    B.torus(.24f, .065f, 14, 8, -KPI / 2, KPI / 2);
    B.box({.06f, .2f, .06f}, .03f, {-.24f, -.16f, 0});
    B.box({.06f, .2f, .06f}, .03f, {.24f, -.16f, 0});
    shackle_ = B.done();
    B.box({.40f, .31f, .17f}, .09f);
    lock_ = B.done();
    {   // a paper dart, both sides of each fold
        const V3 nose(.55f, 0, 0), l(-.45f, .06f, .34f), r(-.45f, .06f, -.34f), ml(-.45f, .05f, .05f), mr(-.45f, .05f, -.05f), keel(-.42f, -.16f, 0);
        const V3 f[4][3] = {{nose, l, ml}, {nose, mr, r}, {nose, ml, keel}, {nose, keel, mr}};
        for (auto& t : f) {
            V3 n = norm(cross(t[1] - t[0], t[2] - t[0]));
            for (int side = 0; side < 2; side++) {
                V3 m = side ? n * -1.0f : n;
                int a = B.vert(t[0], m), b = B.vert(t[1], m), c = B.vert(t[2], m);
                B.tri(a, b, c);
            }
        }
        plane_ = B.done();
    }
    B.box({.78f, .05f, .26f}, .035f);                         // a keyboard
    for (int r = 0; r < 3; r++)
        for (int k = 0; k < 7; k++) B.box({.085f, .035f, .058f}, .02f, {-.63f + k * .21f, .075f, -.15f + r * .15f});
    keys_ = B.done();
}

// Materials for the look and theme, and the picture behind him.
void Rookie3D::paint() {
    const ThemeDef& T = THEME[theme_];
    const bool ink = look_ == INK, holo = look_ == WIRE, metal = look_ == METAL, comic = look_ == COMIC, kawaii = look_ == KAWAII, flat = look_ == FLAT;
    make_cap(LOOK[look_].cap);
    auto make = [&](Mat& m, uint32_t deep, uint32_t shade, uint32_t base, uint32_t light, float rim, bool shiny, bool his) {
        uint32_t spec = lerp(light, 0xffffff, shiny ? .85f : .5f);
        m.inked = ink || holo || comic;
        m.toon = ink || comic || flat || look_ == PIXEL;
        m.holo = holo;
        m.dots = comic;
        m.ink = rgb(0x0b0a10);
        if (holo) {
            uint32_t c = lerp(T.rim, base, his ? .30f : .55f);
            ramp(m, lerp(0, c, .10f), lerp(0, c, .30f), lerp(0, c, .62f), c, lerp(c, 0xffffff, .75f), c, .35f);
            m.ink = rgb(lerp(c, 0xffffff, .25f));
        } else if (ink) {
            uint32_t b = theme_ == 0 ? lerp(base, 0xb4a981, his ? .8f : .2f) : base;   // stone is the site's own pigment
            ramp(m, 0x0b0a10, lerp(0x0b0a10, b, .48f), lerp(0x0b0a10, b, .86f), lerp(b, light, .7f), lerp(b, 0xfff6dc, .75f), 0, 0);
        } else if (metal) {
            ramp(m, lerp(0, deep, .35f), lerp(deep, base, .30f), base, lerp(light, 0xffffff, .25f), 0xffffff, T.rim, .5f);
        } else if (look_ == PIXEL) {
            ramp(m, lerp(deep, 0, .3f), his ? lerp(T.d, T.S, .3f) : shade, his ? lerp(T.S, T.s, .75f) : base, his ? T.h : light, spec, 0, 0);
        } else if (look_ == ASCII) {                          // bright, for characters are thin
            uint32_t b = his && theme_ == 0 ? 0x4fe08c : base;
            ramp(m, lerp(0, b, .20f), lerp(0, b, .36f), lerp(0, b, .62f), b, lerp(b, 0xffffff, .3f), 0, 0);
        } else if (flat) {
            uint32_t dim = his ? lerp(T.S, T.d, .25f) : lerp(base, T.o, .30f);
            ramp(m, dim, dim, lerp(dim, base, .8f), his ? T.h : lerp(base, 0xffffff, .3f), light, 0, 0);
        } else if (kawaii) {
            uint32_t b = lerp(base, 0xffffff, his ? .42f : .22f);
            ramp(m, lerp(T.o, base, .30f), lerp(T.o, base, .30f), lerp(base, b, .5f), b, 0xffffff, lerp(T.rim, 0xffffff, .4f), .30f);
            for (int r = 0; r < 8; r++)                       // nothing between the outline and the sweet
                for (int k = 6; k < 26; k++) m.c[r * 64 + k] = m.c[r * 64 + 26];
        } else if (comic) {
            for (int r = 0; r < 8; r++)
                for (int k = 0; k < 64; k++) m.c[r * 64 + k] = k < 5 ? m.ink : k > 54 ? rgb(lerp(light, 0xffffff, .5f)) : rgb(base);
            m.dot_c = rgb(his ? lerp(T.S, T.d, .35f) : lerp(base, T.o, .45f));
        } else {
            ramp(m, deep, shade, base, light, spec, T.rim, rim);
        }
    };
    auto plain = [&](Mat& m, uint32_t c, bool shiny = true) { make(m, lerp(lerp(c, T.o, .35f), 0, .62f), lerp(c, 0x201838, .42f), c, lerp(c, 0xffffff, .35f), .45f, shiny, false); };
    const bool ghost = !strcmp(T.name, "ghost");
    uint32_t inky = ghost ? 0x0c0b14 : T.o;
    make(mat_[BODY], lerp(T.d, inky, .72f), lerp(T.d, T.S, .55f), T.s, T.h, .62f, true, true);
    make(mat_[HAND], lerp(T.d, inky, .60f), T.S, lerp(T.s, T.h, .35f), lerp(T.h, 0xffffff, .3f), .62f, true, true);
    plain(mat_[DARK], ghost ? 0x23213a : lerp(T.o, 0x3a3560, .25f));
    if (ink || comic) ramp(mat_[DARK], 0x0b0a10, 0x0b0a10, 0x17151f, 0x2c2938, 0x4a4658, 0, 0);
    plain(mat_[PAPER], lerp(0xf4efe2, T.h, .2f), false);
    plain(mat_[ACC], T.y);
    plain(mat_[RED], T.r);
    plain(mat_[BLUE], lerp(T.b, 0x2f7fe0, .45f));
    plain(mat_[GREEN], T.t);
    plain(mat_[WOOD], lerp(T.n, 0xc08a4a, .35f), false);
    plain(mat_[STEEL], lerp(0xaab4c8, T.S, .2f));
    plain(mat_[GOLD], lerp(0xf5b93a, T.y, .3f));

    c_acc_ = rgb(T.y);
    c_rim_ = rgb(T.rim);
    c_red_ = rgb(T.r);
    c_green_ = rgb(T.t);
    c_white_ = rgb(lerp(T.h, 0xffffff, .5f));
    c_dim_ = rgb(lerp(0, T.S, .45f));
    c_smoke_ = rgb(lerp(T.S, T.h, .35f));
    c_paper_ = rgb(lerp(T.o, T.d, ghost ? .8f : .35f));
    c_dark_ = rgb(inky);
    blush_ = rgb(lerp(T.r, 0xff9fc0, .6f));

    // the eyes: deep at the top, a little light pooled at the bottom
    if (comic) mat_[DARK].dots = 0;
    const bool chars = look_ == ASCII;                        // his face is where the characters are not, or are
    bool pale = ghost || holo || chars;
    for (int i = 0; i < 32; i++) {
        float t = i / 31.0f;
        uint32_t c = holo ? lerp(0xffffff, T.rim, t * .35f) : ghost ? lerp(0xffffff, T.o, .4f + t * .6f) : lerp(lerp(T.g, T.rim, .38f), lerp(T.o, 0, .45f), smooth(t * 1.5f));
        if (ink || comic || flat || look_ == PIXEL) c = ghost ? T.o : ink || comic ? 0x0b0a10 : T.o;
        if (chars) c = 0xffffff;
        if (kawaii && !ghost) c = lerp(lerp(T.g, T.rim, .55f), lerp(T.o, 0, .2f), smooth(t * 1.3f));
        eye_c_[i] = rgb(c);
    }
    shine_ = rgb(pale ? lerp(T.rim, 0, .55f) : 0xffffff);
    mouth_c_ = rgb(holo || chars ? 0xffffff : ghost ? T.o : lerp(T.o, 0, .35f));
    tongue_c_ = rgb(holo ? lerp(T.rim, 0, .4f) : lerp(T.r, T.o, .12f));
    uint32_t tg = theme_ == 0 || theme_ == 1 ? 0x59f29a : T.t;
    term_[0] = rgb(lerp(0x04070a, tg, .05f));
    term_[1] = rgb(lerp(0, tg, .42f));
    term_[2] = rgb(tg);
    term_[3] = rgb(lerp(tg, 0, .72f));

    // Behind: black, as the glass is when it is off; a breath of light behind his shoulders; and
    // the floor, a pool of it. In ink, the site's drafting rings instead.
    scene.pitch = ink ? .26f : flat ? .12f : .20f;
    scene.scale = scale_ = ink ? 90 : 84;
    scene.cy = ink ? 244 : 236;
    scene.cell = LOOK[look_].cell;
    scene.ascii = chars;
    scene.clear();
    V3 foot = scene.project({0, FY, 0});
    uint32_t halo = lerp(T.rim, T.s, .25f), pool = lerp(T.rim, T.s, .45f), ground = 0;
    float hk = ink || chars ? .10f : holo ? .20f : .30f, pk = ink || chars ? .10f : holo ? .34f : .46f, hr = 215;
    if (flat) { ground = lerp(T.rim, T.o, ghost ? .0f : .52f); if (ghost) ground = 0x4b4f8a; halo = ground; hk = 0; pk = 0; }
    if (kawaii) { ground = ghost ? 0x2a2850 : lerp(lerp(T.rim, T.s, .35f), 0xffffff, .30f); halo = lerp(ground, 0xffffff, ghost ? .15f : .75f); hk = 1; pool = 0xffffff; pk = ghost ? .10f : .30f; }
    if (comic) { ground = lerp(T.rim, T.o, .86f); halo = lerp(T.rim, T.o, .45f); hk = 1.0f; hr = 250; pk = 0; }
    if (look_ == PIXEL || look_ == N64) { hk *= 1.2f; }
    bright_ = ((ground >> 16 & 255) * 3 + (ground >> 8 & 255) * 6 + (ground & 255)) > 1500;
    scene.backdrop(W / 2.0f, 205, hr, halo, hk, foot.x, foot.y, 205, 52, pool, pk, ground, comic);
}

// ---- his face -----------------------------------------------------------------------------------

uint16_t Rookie3D::at(float u, float v, uint16_t skin) {
    const float px = px_, ipx = ipx_;
    if (look_ == VOXEL) {                                     // in little squares
        const float q = .0633f, iq = 15.79f;
        u = ((int)(u * iq + 64) - 63.5f) * q;
        v = ((int)(v * iq + 64) - 63.5f) * q;
    }
    if (face_ == TERMINAL) {
        float w = .66f * fx_, h = .47f * fx_, r = .09f * fx_, qx = fabsf(u) - w + r, qy = fabsf(v - my_) - h + r;
        float d = (qx > 0 && qy > 0 ? root(qx * qx + qy * qy) : most(qx, qy)) - r;
        if (d > px) return skin;
        int a = (int)(sat(.5f - d * ipx) * 32);
        if (d > -.035f * fx_) return blend(skin, term_[3], a);
        uint16_t c = term_[0];
        float fx = (u + w - .07f * fx_) * 16.129f * ifx_, fy = (my_ + h - .075f * fx_ - v) * 8.475f * ifx_;
        int col = (int)floorf(fx), row = (int)floorf(fy);
        if (col >= 0 && row >= 0 && row < 7 && col < 19) {
            uint32_t q = hash(term_line_ + row + 77);
            int in = (q & 3) == 0 ? 2 : 0, len = 5 + (int)((q >> 3) % 13);
            bool last = row == 6;
            if (last) { in = 0; len = 2 + (int)(fract(T_ * 1.6f) * 11); }
            if (last && col == len && fract(T_ * 2.5f) < .6f) { if (fy - row < .82f) c = term_[2]; }
            else if (col >= in && col < len) {
                uint32_t g = hash(q + col * 131);
                if ((g & 7) != 0) {
                    int sx = (int)((fx - col) * 4), sy = (int)((fy - row) * 6);
                    if (sx < 3 && sy < 5 && (((g >> 4) >> (sy * 3 + sx)) & 1)) c = last || (q & 0x300) == 0 ? term_[2] : term_[1];
                }
            }
        }
        return blend(skin, c, a);
    }
    for (int i = 0; i < 2; i++) {
        const Eye& e = eye_[i];
        float dx = u - e.x, dy = v - e.y;
        if (fabsf(dx) > e.w * 1.5f + .03f || fabsf(dy) > e.h * 1.35f + .22f * fx_) continue;
        const float th = .036f * fx_ * line_;
        float open = pose_.open[i];
        if (eyes_ == NORMAL && open > .12f) {
            float ax = dx * e.iw, ay = dy * e.ih, k0 = ax * ax + ay * ay;
            float d;
            if (k0 > 1.5f) d = 1;
            else if (k0 < .7f) d = -e.w;                      // well inside
            else {
                float bx = ax * e.iw, by = ay * e.ih;
                d = (k0 - 1) * .5f * rsq(bx * bx + by * by);
            }
            float lid = dy - e.h * (2.1f * open - 1.05f) + e.h * .18f * ax * ax;
            if (open < .97f) d = most(d, lid);
            if (d < px) {
                int a = (int)(sat(.5f - d * ipx) * 32);
                int k = (int)((ay * .5f + .5f + (1 - open) * 1.1f) * 31.9f);
                uint16_t c = eye_c_[k < 0 ? 0 : k > 31 ? 31 : k];
                float gx = dx + e.w * (.34f - pose_.lx * .16f), gy = dy - e.h * (.36f + pose_.ly * .10f), rr = e.w * .36f;
                float g = root(gx * gx + gy * gy * .8f) - rr;
                if (open < .45f) return blend(skin, c, a);
                if (g < px) c = blend(c, shine_, (int)(sat(.5f - g * ipx) * 32));
                gx = dx - e.w * (.34f + pose_.lx * .16f);
                gy = dy + e.h * .42f;
                g = root(gx * gx + gy * gy) - e.w * .17f;
                if (g < px) c = blend(c, shine_, (int)(sat(.5f - g * ipx) * 24));
                return blend(skin, c, a);
            }
        } else {
            float d;
            if (eyes_ == CROSS) {
                float s = e.w * .85f, p = (dx + dy) * .7071f, q = (dx - dy) * .7071f, L = s * 1.25f;
                float d1 = most(fabsf(p) - L, fabsf(q)), d2 = most(fabsf(q) - L, fabsf(p));
                d = least(d1, d2) - th * 1.15f;
            } else {
                float t = dx * e.iw, dir = eyes_ == HAPPY ? -1.0f : .55f, k = e.h * .52f * dir;
                float y = k * t * t - k * .55f, slope = 2 * k * t * e.iw;
                d = fabsf(dy - y) * rsq(1 + slope * slope);
                float over = fabsf(dx) - e.w * 1.02f;
                if (over > 0) d = root(d * d + over * over);
                d -= th;
            }
            if (d < px) return blend(skin, eyes_ == CROSS && look_ != INK && look_ != ASCII ? c_red_ : eye_c_[27], (int)(sat(.5f - d * ipx) * 32));
        }
        if (pose_.brow > .05f) {
            float side = i ? 1.0f : -1.0f, a = pose_.brow_a * side, bx = dx, by = dy - e.h - (.115f + pose_.brow_y * (i ? 1.0f : .35f)) * fx_ - bx * a;
            float over = fabsf(bx) - e.w * 1.05f, d = fabsf(by) * rsq(1 + a * a);
            if (over > 0) d = root(d * d + over * over);
            d -= .030f * fx_ * pose_.brow * line_;
            if (d < px) return blend(skin, mouth_c_, (int)(sat(.5f - d * ipx) * 32));
        }
    }
    const float mk = 1.28f * fx_, mw = pose_.mw * mk, mx = pose_.lx * .05f * fx_, dx = u - mx, dy = v - my_ + .31f * fx_ - pose_.ly * .03f * fx_;
    if (mw > .01f && fabsf(dx) < mw + .06f && fabsf(dy) < .42f * fx_) {
        float t = clamp(dx * rcp(mw), -1, 1), th = .024f * mk * line_, mid = pose_.smile * mk * t * t, half = pose_.mo * mk * root(1 - t * t);
        float over = fabsf(dx) - mw, d = dy > mid ? dy - mid : mid - 2 * half - dy;
        if (over > 0) d = root(d > 0 ? d * d + over * over : over * over);
        d -= th;
        if (d < px) {
            uint16_t c = mouth_c_;
            if (pose_.mo > .045f) {
                float ty = dy - mid + 2 * half + .01f, tt = ty - (half * .75f) * (1 - t * t * 1.3f);
                if (tt < px) c = blend(c, tongue_c_, (int)(sat(.5f - tt * ipx) * 32));
            }
            return blend(skin, c, (int)(sat(.5f - d * ipx) * 32));
        }
    }
    if (look_ == KAWAII) {                                    // a little colour in his cheeks
        float a = (fabsf(u) - .60f) * 8.0f, b = (v - my_ + .20f) * 11.5f, d2 = a * a + b * b;
        if (d2 < 1) return blend(skin, blush_, (int)((1 - d2) * 26));
    }
    return skin;
}

// ---- helpers ------------------------------------------------------------------------------------

void Rookie3D::put(const Mesh& m, const Mat& mat, const V3& at, const Rot& r, float s, bool clip) { put3(m, mat, at, r, {s, s, s}, clip); }
void Rookie3D::put3(const Mesh& given, const Mat& mat, const V3& at, const Rot& r, const V3& s, bool clip) {
    const Mesh& m = look_ == VOXEL ? (&given == &ball_ ? vball_ : &given == &pawn_ ? vpawn_ : given) : look_ == N64 && &given == &ball_ ? lball_ : given;
    Xf x;
    x.r = r;
    x.s = s;
    x.t = at;
    scene.draw(m, mat, x, V3(), floorf(T_ * 6), clip, look_ == INK ? .006f : 0);
}

V3 Rookie3D::on(const V3& p) const {
    float w = 1 / sqrtf(pose_.sq), h = p.y - FY;
    V3 q(p.x * w + bend_.x * h * h, h * pose_.sq, p.z * w + bend_.z * h * h);
    return body_r_ * q + V3(pose_.p.x, FY + pose_.p.y, pose_.p.z);
}

bool Rookie3D::every(float period, float dt, float phase) const {
    float a = (t_ - phase) / period, b = (t_ - dt - phase) / period;
    return a >= 0 && floorf(a) != floorf(b);
}

enum { DUST, SPARK, CONFETTI, STAR, RISE };
void Rookie3D::spawn(const V3& p, const V3& v, float r, float life, uint8_t kind, uint16_t c) {
    Bit& b = bit_[bit_n_];
    bit_n_ = (bit_n_ + 1) % BITS;
    b.p = p;
    b.v = v;
    b.r = r;
    b.life = life;
    b.age = 0;
    b.kind = kind;
    b.c = c;
}

void Rookie3D::bits(float dt) {
    for (auto& b : bit_) {
        if (b.age >= b.life) continue;
        b.age += dt;
        if (b.age >= b.life) continue;
        float t = b.age / b.life;
        b.p = b.p + b.v * dt;
        if (b.kind == SPARK || b.kind == CONFETTI) b.v.y -= (b.kind == SPARK ? 9.0f : 3.2f) * dt;
        if (b.kind == CONFETTI) b.v = b.v * (1 - 1.2f * dt);
        if (b.kind == DUST) b.v = b.v * (1 - 3.0f * dt);
        V3 q = scene.project(b.p);
        float k = scene.scale * b.r;
        switch (b.kind) {
            case DUST: {                                      // a puff: it swells, then shrinks away
                float r = k * (.55f + .75f * sqrtf(t)) * (1 - t * t * t);
                scene.disc(q.x, q.y, r, b.c, .96f, q.z + .35f);
                scene.disc(q.x - r * .28f, q.y - r * .30f, r * .58f, c_white_, .30f, q.z + .35f);
                break;
            }
            case SPARK: {
                V3 e = scene.project(b.p - b.v * .035f);
                scene.line(q.x, q.y, e.x, e.y, k * (1 - t * .6f), b.c, 1 - t * t);
                break;
            }
            case CONFETTI: {
                float a = b.age * 9 + b.r * 900, w = k * 1.1f;
                scene.line(q.x - cosf(a) * w, q.y - sinf(a) * w * .6f, q.x + cosf(a) * w, q.y + sinf(a) * w * .6f, k * .9f, b.c, 1 - t * t * t, q.z);
                break;
            }
            case STAR: {
                float s = k * sinf(t * KPI);
                scene.line(q.x - s, q.y, q.x + s, q.y, 1.6f + s * .12f, b.c, 1);
                scene.line(q.x, q.y - s * 1.2f, q.x, q.y + s * 1.2f, 1.6f + s * .12f, b.c, 1);
                scene.glow(q.x, q.y, s * 1.6f, b.c, .5f);
                break;
            }
            case RISE: scene.glow(q.x, q.y, k * (1.2f - t * .5f), b.c, (1 - t), q.z); break;
        }
    }
}

// ---- what he does -------------------------------------------------------------------------------
// act() says where every part of him should be now; frame() eases him there. props() draws what
// he does it with.

static const V3 REST[2] = {{-1.27f, -.42f, .42f}, {1.27f, -.42f, .42f}};

void Rookie3D::act(Pose& q, float dt) {
    const float t = t_, T = T_;
    for (int i = 0; i < 2; i++) q.hand[i] = REST[i] + V3(0, .045f * s1(T * 2.1f + i * .7f), 0);
    q.sq = 1 + .012f * s1(T * 2.1f);
    switch (state_) {
        case IDLE: {
            q.lx = glx_;
            q.ly = gly_;
            q.yaw = glx_ * .32f;
            q.pitch = -gly_ * .06f;
            if (idle_ < 0 && t > idle_at_) { idle_ = (int)(rnd() * 6) % 6; idle_t_ = 0; }
            if (idle_ < 0) break;
            float a = idle_t_ += dt;
            float dur = 0;
            if (idle_ == 0) {                                 // round he goes, with a hop
                dur = 1.5f;
                q.yaw = 2 * KPI * smooth(a / 1.1f);
                q.p.y = .30f * bump(a, .1f, .9f);
                q.sq = 1 - .10f * bump(a, 0, .16f) - .12f * bump(a, .88f, 1.12f);
                if (a >= 1.1f) { pose_.yaw -= pose_.yaw > KPI ? 2 * KPI : 0; q.yaw = 0; }
            } else if (idle_ == 1) {                          // the yo-yo
                dur = 5;
                q.hand[1] = {1.32f, .28f + .10f * s1(a * 5.0f), .85f};
                q.lx = .8f;
                q.ly = -.2f - .8f * fabsf(s1(a * 2.5f));
                q.yaw = .22f;
                q.smile = .05f;
            } else if (idle_ == 2) {                          // a good stretch
                dur = 2.2f;
                float k = bump(a, 0, 2.2f);
                q.sq = 1 + .10f * k;
                q.hand[0] = mix(REST[0], {-1.25f, 1.55f, .2f}, k);
                q.hand[1] = mix(REST[1], {1.25f, 1.55f, .2f}, k);
                if (k > .35f) eyes_ = CLOSED;
                q.mo = .10f * k;
                q.mw = .08f;
            } else if (idle_ == 3) {                          // juggling pawns' heads
                dur = 5;
                for (int i = 0; i < 2; i++) q.hand[i] = {(i ? .82f : -.82f) , -.35f + .13f * s1(a * 7.5f + i * KPI), 1.25f};
                q.ly = .75f;
                q.lx = .5f * s1(a * 3.75f);
                q.smile = .05f;
            } else if (idle_ == 4) {                          // hello
                dur = 2.4f;
                q.hand[1] = {1.42f + .16f * s1(a * 11), .95f, .55f};
                q.roll = -.07f;
                q.smile = .07f;
                q.mw = .15f;
                if (a > .5f && a < 1.0f) q.open[1] = 0;       // and a wink
            } else {                                          // nodding off, and a start
                dur = 3.4f;
                float k = smooth(a / 2.2f);
                if (a < 2.4f) { q.pitch = .20f * k; q.open[0] = q.open[1] = 1 - .95f * k; q.sq = 1 - .03f * k; }
                else { q.p.y = .16f * bump(a, 2.4f, 2.7f); q.big[0] = q.big[1] = 1.18f; q.lx = s1(a * 9) * .7f; }
            }
            if (a > dur) { idle_ = -1; idle_at_ = t + 4 + rnd() * 6; }
            break;
        }
        case LISTENING:
            q.hand[1] = {1.08f, .62f, .55f};
            q.roll = -.09f + .02f * s1(T * 1.7f);
            q.yaw = -.20f;
            q.lx = .35f;
            q.ly = .15f;
            q.big[0] = q.big[1] = 1.14f;
            q.mw = .045f;
            q.pitch = .05f + .04f * bump(fract(t / 2.6f), .55f, .8f);
            q.brow = .8f;
            q.brow_y = .03f;
            break;
        case THINKING:
            q.hand[1] = {.36f, -.60f + .02f * s1(T * 6), 1.18f};
            q.hand[0] = {-.55f, -.98f, 1.10f};
            q.lx = .7f + .15f * s1(t * .9f);
            q.ly = .8f;
            q.roll = .07f + .02f * s1(t * .8f);
            q.yaw = .15f;
            q.mw = .06f;
            q.brow = 1;
            q.brow_y = .07f;
            q.brow_a = -.12f;
            break;
        case WAITING:
            q.hand[0] = {-1.02f, -.78f, .78f};
            q.hand[1] = {.98f, -.78f, .78f};
            q.lx = fract(t / 4.4f) < .62f ? .85f : -.2f;
            q.ly = fract(t / 4.4f) < .62f ? -.25f : .1f;
            q.open[0] = q.open[1] = .66f;
            q.yaw = .15f;
            q.roll = .025f;
            q.sq = 1 - .03f * bump(fract(t * 1.7f), 0, .3f);
            q.mw = .11f;
            q.smile = -.02f;
            break;
        case CONFUSED:
            q.big[0] = 1.25f;
            q.big[1] = .86f;
            q.roll = .15f * smooth(t * 3) * (fract(t / 4) < .5f ? 1 : -1);
            q.hand[1] = {.88f, 1.62f + .05f * s1(T * 13), .62f};
            q.lx = .2f * s1(t * 1.3f);
            q.ly = .3f;
            q.brow = 1;
            q.brow_a = -.2f;
            q.brow_y = .06f;
            q.mw = .10f;
            q.smile = -.045f;
            break;
        case TALKING: {
            float g = sat(.75f + .6f * s1(t * 1.9f) + .4f * s1(t * 3.1f + 1)), a = fabsf(s1(t * 9.5f)) * .6f + fabsf(s1(t * 14.3f + .6f)) * .4f;
            speak_ += (g * a - speak_) * sat(dt * 26);
            q.mo = .015f + .10f * speak_;
            q.mw = .125f - .03f * speak_;
            q.smile = .03f;
            q.yaw = .16f * s1(t * .9f);
            q.pitch = .05f * s1(t * 3.1f) * g;
            q.p.y = .03f * speak_;
            q.hand[0] = {-1.20f - .08f * s1(t * 2.6f), -.25f + .32f * s1(t * 2.3f), .85f};
            q.hand[1] = {1.20f + .08f * s1(t * 2.2f), -.25f + .32f * s1(t * 1.9f + 2), .85f};
            break;
        }
        case HAPPY_:
            eyes_ = HAPPY;
            q.mw = .17f;
            q.smile = .10f;
            q.mo = .055f;
            if (var_ == 1) {                                  // a twirl in the air
                float a = fract(t / 1.9f);
                q.p.y = .62f * bump(a, .12f, .62f);
                q.yaw = 2 * KPI * smooth((a - .12f) / .5f);
                q.sq = 1 - .15f * bump(a, 0, .14f) - .17f * bump(a, .60f, .78f);
                for (int i = 0; i < 2; i++) q.hand[i] = {(i ? 1.35f : -1.35f), .9f, .2f};
            } else if (var_ == 2) {                           // clapping
                float c = fabsf(s1(t * 8));
                q.hand[0] = {-.20f - .45f * c, -.55f, 1.35f};
                q.hand[1] = {.20f + .45f * c, -.55f, 1.35f};
                q.roll = .09f * s1(t * 4);
                q.p.y = .08f * fabsf(s1(t * 4));
            } else {                                          // jumping for it
                float a = fract(t / .82f);
                q.p.y = .52f * bump(a, .1f, .8f);
                q.sq = 1 - .13f * bump(a, 0, .16f) - .15f * bump(a, .78f, 1) + .06f * bump(a, .15f, .5f);
                q.roll = .05f * s1(t * 3.8f);
                for (int i = 0; i < 2; i++) q.hand[i] = {(i ? 1.30f : -1.30f) , 1.25f + .2f * s1(t * 15 + i), .35f};
            }
            break;
        case ERROR_: {
            eyes_ = CROSS;
            float k = fract(t / 1.6f) < .28f ? 1 : 0;
            q.p.x = .055f * s1(t * 55) * k;
            q.roll = .05f * s1(t * 1.4f);
            q.hand[0] = {-.86f, 1.02f, .82f};
            q.hand[1] = {.86f, 1.02f, .82f};
            q.mw = .13f;
            q.smile = -.07f;
            q.sq = .97f;
            break;
        }
        case SLEEPING: {
            eyes_ = CLOSED;
            float b = s1(t * 1.35f);
            q.sq = .965f + .028f * b;
            q.pitch = .15f;
            q.roll = .09f;
            q.mw = .035f;
            q.mo = .012f + .012f * b;
            q.hand[0] = {-1.15f, -.95f + .02f * b, .62f};
            q.hand[1] = {1.15f, -.95f + .02f * b, .62f};
            break;
        }
        case LOADING: {
            float a = t * 3.1f;
            q.lx = .95f * s1(a);
            q.ly = .95f * cosf(a);
            q.yaw = .16f * s1(a);
            q.pitch = -.05f * cosf(a);
            q.big[0] = q.big[1] = 1.08f;
            q.mw = .05f;
            break;
        }
        case SEARCHING: {
            float x = .05f + .62f * s1(t * 1.15f), y = .16f + .14f * s1(t * 2.05f);
            q.hand[1] = {x + .16f, y - .88f, 1.42f};
            q.lx = x * 1.1f;
            q.ly = (y - .1f) * 1.2f;
            q.yaw = x * .28f;
            for (int i = 0; i < 2; i++) {
                float d = fabsf(x - (i ? .33f : -.33f)) / .36f;
                q.big[i] = 1 + .42f * (1 - smooth(d));
            }
            q.mw = .06f;
            q.hand[0] = {-1.12f, -.70f, .75f};
            q.brow = .8f;
            q.brow_a = .12f;
            break;
        }
        case WEBSEARCH:
            q.hand[1] = {1.38f, -.62f + .04f * s1(T * 2), .78f};
            q.hand[0] = {-1.02f, -.40f + .1f * s1(t * 2.2f), .95f};
            q.yaw = .24f;
            q.lx = .85f;
            q.ly = -.12f;
            q.roll = -.03f;
            q.smile = .035f;
            break;
        case READING: {
            float a = fract(t / 3.4f);
            q.hand[0] = {-.98f, -1.02f, 1.32f};
            q.hand[1] = {.98f, -1.02f, 1.32f};
            if (a > .82f) q.hand[1] = mix(q.hand[1], {.1f, -.55f, 1.55f}, bump(a, .82f, 1));
            q.pitch = .11f;
            q.ly = -.85f;
            q.lx = -.5f + 1.0f * fract(a * 4.88f);
            if (a > .82f) q.lx = 0;
            q.open[0] = q.open[1] = .80f;
            q.mw = .05f;
            break;
        }
        case WRITING: {
            float a = fract(t / 4.2f), line = floorf(a * 5), x = fract(a * 5);
            q.hand[1] = {1.12f + .46f * x, -.10f - .17f * line + .025f * s1(t * 24), 1.18f};
            q.hand[0] = {-1.10f, -.55f, .72f};
            q.lx = .75f + .2f * x;
            q.ly = -.5f - .08f * line;
            q.yaw = .26f;
            q.pitch = .05f;
            q.mw = .05f;
            q.brow = .7f;
            q.brow_a = .10f;
            break;
        }
        case DELETE_:
            if (var_ == 0) {                                  // the plunger
                float a = fract(t / 3.8f) * 3.8f;
                float down = a < 1.0f ? 0 : a < 1.12f ? (a - 1.0f) / .12f : a < 2.6f ? 1 : 1 - smooth((a - 2.6f) / .6f);
                float y = -.40f - .42f * down;
                q.hand[0] = {-1.42f, y, .85f};
                q.hand[1] = a > 1.05f && a < 2.2f ? V3(1.0f, .35f, .9f) : REST[1];
                q.lx = a < .8f ? .85f : a < 1.1f ? -.7f : .7f;
                q.ly = -.4f;
                q.yaw = a < .8f ? .2f : a < 1.1f ? -.2f : -.12f;
                q.roll = a > 1.15f && a < 2.0f ? .10f * (1 - smooth((a - 1.15f) / .85f)) : 0;
                q.p.x = -.16f * bump(a, 1.12f, 1.9f);
                q.brow = 1;
                q.brow_a = a < 1.15f ? .30f : -.15f;
                if (a > 1.15f && a < 1.6f) eyes_ = CLOSED;
                q.smile = a > 1.7f ? .08f : a < 1.1f ? .05f : 0;
                q.mw = .13f;
                q.sq = 1 - .05f * bump(a, 1.0f, 1.25f);
            } else {                                          // the hammer
                float a = fract(t / 2.7f) * 2.7f;
                float w = a < .55f ? smooth(a / .55f) : a < .66f ? 1 - (a - .55f) / .11f : 0;
                q.hand[1] = mix(V3(1.25f, -.45f, 1.0f), V3(1.05f, .95f, .8f), w);
                q.lx = .85f;
                q.ly = -.55f;
                q.yaw = .30f - .25f * w;
                q.roll = -.10f * w + (a > .6f ? .06f * bump(a, .6f, .9f) : 0);
                q.brow = 1;
                q.brow_a = .30f;
                q.mw = .13f;
                q.smile = a > .9f ? .06f : -.02f;
            }
            break;
        case EXEC:
            face_ = TERMINAL;
            for (int i = 0; i < 2; i++) q.hand[i] = {(i ? .42f : -.42f) + .14f * s1(t * 5.3f + i * 2), -1.02f + .09f * fabsf(s1(t * 15 + i * 1.6f)), 1.62f};
            q.pitch = .03f;
            q.yaw = .05f * s1(t * .8f);
            break;
        case DOWNLOADING:
        case UPLOADING: {
            float a = fract(t / .9f), y = state_ == DOWNLOADING ? 1 - 2 * a : 2 * a - 1;
            q.lx = .85f;
            q.ly = y * .8f;
            q.yaw = .24f;
            q.pitch = -y * .05f;
            q.hand[1] = state_ == DOWNLOADING ? V3(1.02f, -.72f, 1.15f) : V3(1.05f, -.30f + .25f * a, 1.05f);
            q.hand[0] = {-1.12f, -.5f, .6f};
            q.mw = .07f;
            break;
        }
        case TESTING: {
            float a = fract(t / 4.8f) * 4.8f;
            int n = a < .9f ? 0 : a < 2.0f ? 1 : a < 3.1f ? 2 : 3;
            q.hand[1] = {1.08f, .10f - .30f * (n > 2 ? 2 : n), 1.22f};
            q.hand[0] = {-1.10f, -.55f, .7f};
            q.lx = .8f;
            q.ly = -.1f - .25f * n;
            q.yaw = .24f;
            q.brow = .8f;
            q.brow_a = n == 2 ? .25f : 0;
            q.brow_y = n == 2 ? -.02f : .03f;
            q.mw = .07f;
            q.smile = n == 3 ? .05f : 0;
            break;
        }
        case DEPLOYING:
            if (var_ == 0) {                                  // a launch
                float a = fract(t / 4.6f) * 4.6f, up = a > 1.5f ? (a - 1.5f) : 0;
                q.lx = .8f;
                q.ly = a < 1.5f ? -.35f : clamp(-.35f + up * 1.3f, -.35f, 1);
                q.yaw = .22f;
                q.pitch = a > 1.5f ? -.10f * smooth(up) : .04f;
                q.hand[1] = a < 1.5f ? V3(.95f, -.75f, .95f) : V3(1.25f, .4f + .9f * smooth(up), .5f);
                q.p.x = a > 1.2f && a < 2.2f ? .02f * s1(t * 70) : 0;
                if (a > 2.3f && a < 4.2f) { q.smile = .08f; q.mw = .15f; q.mo = .04f; }
                q.big[0] = q.big[1] = a > 1.2f && a < 2.4f ? 1.12f : 1;
            } else {                                          // out of the door with it
                float a = fract(t / 1.5f), k = smooth(a / .5f) - smooth((a - .72f) / .28f);
                q.roll = -.13f;
                q.yaw = .55f;
                q.p.x = -.35f + .34f * k;
                for (int i = 0; i < 2; i++) q.hand[i] = {.95f, -.62f + i * .42f, .55f + i * .5f};
                q.lx = .5f;
                q.brow = 1;
                q.brow_a = .30f;
                q.mw = .11f;
                q.smile = -.02f;
                q.sq = 1 - .04f * k;
            }
            break;
        case SPAWNING: {
            float a = fract(t / 4.2f) * 4.2f;
            q.yaw = .26f;
            q.lx = .85f;
            q.ly = -.45f;
            if (a < 2.4f) {                                   // winding it up
                float w = a * 9;
                q.hand[1] = {1.02f + .02f * s1(w), -.72f + .10f * s1(w), 1.15f + .08f * cosf(w)};
                q.brow = .8f;
                q.brow_a = .22f;
                q.mw = .06f;
            } else {
                q.hand[1] = {1.25f, .35f + .15f * s1(a * 12), .6f};
                q.smile = .08f;
                q.mw = .14f;
                q.lx = .95f;
            }
            break;
        }
        case MESSAGING: {
            float a = fract(t / 3.6f) * 3.6f, th = -2.0f + a * 2.6f;
            if (a < .5f) q.hand[1] = mix(V3(1.3f, .55f, .3f), V3(1.05f, .55f, 1.3f), smooth((a - .22f) / .15f));
            q.lx = a < .4f ? .7f : s1(th) * .9f;
            q.ly = .30f + .25f * s1(th * 1.5f);
            q.yaw = q.lx * .24f;
            q.smile = .06f;
            q.mw = .13f;
            break;
        }
        case LOCKING: {
            float a = fract(t / 3.0f) * 3.0f;
            q.lx = .75f;
            q.ly = -.35f;
            q.yaw = .24f;
            q.hand[1] = a < 1.0f ? V3(1.62f, -.02f + .42f * (1 - smooth((a - .55f) / .2f)), 1.0f) : V3(1.32f, -1.02f, 1.35f);
            q.mw = .07f;
            q.smile = a > 1.0f ? .06f : 0;
            q.p.y = .06f * bump(a, .72f, .95f);
            break;
        }
        case MUSIC: {
            float b = t * 2 * KPI * 1.05f, k = fabsf(s1(b / 2));
            eyes_ = fract(t / 6.2f) < .7f ? CLOSED : HAPPY;
            q.roll = .10f * s1(b / 2);
            q.p.y = .07f * k;
            q.sq = 1 - .05f * (1 - k);
            q.p.x = .08f * s1(b / 2);
            q.hand[0] = {-1.22f, -.15f + .22f * s1(b), .75f};
            q.hand[1] = {1.22f, -.15f - .22f * s1(b), .75f};
            q.smile = .07f;
            q.mw = .13f;
            break;
        }
        case WORKING: {
            float a = fract(t / .74f), w = a < .62f ? smooth(a / .62f) : 1 - (a - .62f) / .14f;
            w = sat(w);
            q.hand[1] = mix(V3(1.22f, -.62f, 1.0f), V3(1.10f, .62f, .75f), w);
            q.hand[0] = {.92f, -.98f, 1.25f};
            q.lx = .8f;
            q.ly = -.55f;
            q.yaw = .28f - .14f * w;
            q.roll = -.05f * w;
            q.brow = 1;
            q.brow_a = .25f;
            q.mw = .10f;
            q.sq = 1 + .02f * w;
            break;
        }
        case ENTER: {
            q.big[0] = q.big[1] = 1.08f;
            if (var_ == 3) q.p.y = -3.6f * (1 - backout((t - .45f) / .8f));
            if (var_ == 4) {
                float f = sat(t / .42f);
                q.p.y = t < .42f ? 4.6f * (1 - f * f) : .20f * bump(t, .5f, .78f);
                q.sq = t < .42f ? 1.08f : 1 - .24f * bump(t, .40f, .60f) - .06f * bump(t, .76f, .92f);
                for (int i = 0; i < 2; i++) q.hand[i] = REST[i] + V3(0, t < .42f ? 1.4f : 0, 0);
            }
            if (t > 1.0f) { q.smile = .06f; q.mw = .13f; }
            break;
        }
        case EXIT:
            if (t < .35f && var_ != 4) { q.hand[1] = {1.36f, .75f + .12f * s1(t * 30), .5f}; q.smile = .05f; }
            if (var_ == 3) q.p.y = -3.6f * smooth((t - .55f) / .7f);
            if (var_ == 4) {
                q.sq = 1 - .22f * bump(t, 0, .42f) + (t > .4f ? .1f : 0);
                q.p.y = t > .4f ? 9.0f * (t - .4f) * (t - .4f) + 1.6f * (t - .4f) : 0;
                q.ly = .9f;
                for (int i = 0; i < 2; i++) q.hand[i] = REST[i] + V3(0, t > .4f ? -.5f : .3f, 0);
            }
            break;
        default: break;
    }
}

// Strokes on a flat thing: points across a and up b from at.
static void strokes(Scene& s, const V3& at, const V3& a, const V3& b, const float* p, int n, float w, uint16_t c, float al = 1) {
    for (int i = 0; i + 3 < n * 2; i += 2) s.line3(at + a * p[i] + b * p[i + 1], at + a * p[i + 2] + b * p[i + 3], w, c, al, true);
}

void Rookie3D::props(float dt) {
    const float t = t_, T = T_;
    const V3 L = on(pose_.hand[0]), R = on(pose_.hand[1]);
    const uint16_t inkc = c_dark_;
    auto pr = [&](const V3& p) { return scene.project(p); };
    switch (state_) {
        case IDLE: {
            if (idle_ == 1) {
                float y = fabsf(s1(idle_t_ * 2.5f)) * 1.45f;
                V3 y0 = R - V3(0, .16f, 0), y1 = R - V3(0, .30f + y, 0);
                scene.line3(y0, y1, 1.6f, c_white_, .9f);
                put3(ball_, mat_[RED], y1, rz(idle_t_ * 14) * ry(.35f), {.21f, .21f, .10f});
                put3(ball_, mat_[PAPER], y1 + V3(.03f, 0, .09f), Rot(), {.07f, .07f, .03f});
            } else if (idle_ == 3) {
                for (int i = 0; i < 3; i++) {
                    float a = fract(idle_t_ * .8f + i / 3.0f), side = fract(idle_t_ * .4f + i / 6.0f) < .5f ? 1.0f : -1.0f;
                    V3 p(side * .82f * (1 - 2 * a), -.12f + 6.2f * a * (1 - a), 1.25f);
                    put(ball_, mat_[i == 0 ? RED : i == 1 ? ACC : BLUE], on(p), rx(T * 5), .15f);
                }
            }
            break;
        }
        case THINKING: {
            const float rad[3] = {.07f, .12f, .37f};
            const V3 at[3] = {{1.30f, .72f, .4f}, {1.52f, .95f, .4f}, {1.80f, 1.40f, .3f}};
            for (int i = 0; i < 3; i++) {
                float k = backout((t - .25f * i) / .4f), bob = .03f * s1(T * 1.6f + i);
                if (t < .25f * i) continue;
                V3 p = pr(at[i] + V3(0, bob, 0));
                float r = rad[i] * k * scene.scale;
                if (i < 2) { scene.disc(p.x, p.y, r, c_white_); continue; }
                scene.disc(p.x - r * .55f, p.y + r * .12f, r * .72f, c_white_);
                scene.disc(p.x + r * .58f, p.y + r * .10f, r * .66f, c_white_);
                scene.disc(p.x, p.y - r * .28f, r * .82f, c_white_);
                scene.disc(p.x, p.y + r * .22f, r * .72f, c_white_);
                for (int d = 0; d < 3; d++) {
                    float u = fract(t * .9f - d * .16f), h = bump(u, 0, .45f);
                    scene.disc(p.x + (d - 1) * r * .52f, p.y - h * r * .30f, r * .15f, c_paper_, .55f + .45f * h);
                }
            }
            break;
        }
        case WAITING: {
            float a = fract(t / 4.4f), turn = a > .84f ? smooth((a - .84f) / .16f) * KPI : 0, sand = sat(a / .80f);
            V3 at(1.66f, -.62f, .7f);
            Rot r = rz(turn) * rx(-.05f);
            auto o = [&](float y) { return at + r * V3(0, y, 0); };
            put3(tube_, mat_[WOOD], o(.54f), r, {.38f, .09f, .38f});
            put3(tube_, mat_[WOOD], o(-.63f), r, {.38f, .09f, .38f});
            for (int i = 0; i < 3; i++) {
                float q = i * 2.094f + .5f;
                put3(tube_, mat_[WOOD], at + r * V3(.31f * s1(q), -.55f, .31f * cosf(q)), r, {.030f, 1.1f, .030f});
            }
            float hi = .46f * (1 - sand) + .02f, lo = .44f * sand + .02f;
            put3(cone_, mat_[GOLD], o(hi), r * rx(KPI), {.27f * (hi / .48f), hi, .27f * (hi / .48f)});
            put3(cone_, mat_[GOLD], o(-.53f), r, {.27f, lo, .27f});
            if (turn == 0 && sand < 1) scene.line3(o(.02f), o(-.50f), 2.2f, mat_[GOLD].c[45], 1);
            V3 c = pr(at);
            float s = scene.scale;                            // the glass: its edges and a shine
            for (int k = -1; k <= 1; k += 2) {
                V3 p0 = r * V3(k * .29f, .52f, .1f), p1 = r * V3(k * .03f, 0, .1f), p2 = r * V3(k * .29f, -.52f, .1f);
                scene.line(c.x + p0.x * s, c.y - p0.y * s, c.x + p1.x * s, c.y - p1.y * s, 2, c_white_, .55f);
                scene.line(c.x + p1.x * s, c.y - p1.y * s, c.x + p2.x * s, c.y - p2.y * s, 2, c_white_, .55f);
            }
            break;
        }
        case CONFUSED: {
            float q[26];                                      // a question mark: most of a circle, and down
            for (int i = 0; i < 11; i++) { float g = -1.75f + i * .385f; q[i * 2] = .25f * s1(g); q[i * 2 + 1] = .30f + .25f * cosf(g); }
            q[22] = 0; q[23] = -.02f; q[24] = 0; q[25] = -.16f;
            float k = backout(t / .35f), a = .12f * s1(t * 2.4f);
            V3 at(-1.62f, 1.10f + .06f * s1(t * 2), .3f), u = V3(cosf(a), s1(a), 0) * k, v = V3(-s1(a), cosf(a), 0) * k;
            strokes(scene, at, u, v, q, 13, 16, inkc);
            strokes(scene, at, u, v, q, 13, 10, c_acc_);
            V3 d = pr(at + v * -.40f);
            scene.disc(d.x, d.y, 8.5f * k, inkc);
            scene.disc(d.x, d.y, 5.5f * k, c_acc_);
            break;
        }
        case HAPPY_:
            if (var_ == 0 && every(.82f, dt, .1f))
                for (int i = 0; i < 3; i++) spawn({(rnd() - .5f) * 4.2f, .2f + rnd() * 1.8f, .4f}, {}, .16f + rnd() * .12f, .6f, STAR, rnd() < .5f ? c_acc_ : c_white_);
            if (var_ == 1 && every(1.9f, dt, .3f))
                for (int i = 0; i < 26; i++) {
                    const uint16_t c[5] = {c_acc_, c_red_, c_green_, c_rim_, c_white_};
                    float a = rnd() * 2 * KPI, v = 1.2f + rnd() * 2.2f;
                    spawn({0, 1.4f, .2f}, {cosf(a) * v, 2.2f + rnd() * 2.6f, .3f}, .055f + rnd() * .03f, 1.6f + rnd() * .5f, CONFETTI, c[i % 5]);
                }
            if (var_ == 2 && every(KPI / 8, dt, KPI / 8))
                for (int i = 0; i < 4; i++) { float a = rnd() * KPI; spawn(on({0, -.4f, 1.5f}), {cosf(a) * 2.4f, sinf(a) * 2.4f, .5f}, .035f, .3f, SPARK, c_acc_); }
            break;
        case ERROR_: {
            float k = backout(t / .3f), y = .05f * s1(t * 5);
            V3 a = pr({1.66f, 1.62f + y, .3f}), b = pr({1.62f, 1.10f + y, .3f}), d = pr({1.60f, .80f + y, .3f});
            scene.line(a.x, a.y, b.x, b.y, 19 * k, inkc);
            scene.disc(d.x, d.y, 10.5f * k, inkc);
            scene.line(a.x, a.y, b.x, b.y, 12 * k, c_red_);
            scene.disc(d.x, d.y, 6.5f * k, c_red_);
            if (every(1.6f, dt))
                for (int i = 0; i < 9; i++) { float q = rnd() * 2 * KPI; spawn(on({(rnd() - .5f) * 1.2f, 1.7f, .5f}), {cosf(q) * 2.4f, 2 + rnd() * 2.5f, .5f}, .04f, .5f + rnd() * .3f, SPARK, rnd() < .5f ? c_acc_ : c_red_); }
            if (every(.35f, dt)) spawn(on({(rnd() - .5f) * .7f, 1.5f, 0}), {(rnd() - .5f) * .3f, .8f, 0}, .16f, 1.2f, DUST, c_dim_);
            break;
        }
        case SLEEPING:
            for (int i = 0; i < 3; i++) {
                static const float z[] = {-.5f, .5f, .5f, .5f, -.5f, -.5f, .5f, -.5f};
                float a = fract(t / 3.3f + i / 3.0f), s = .16f + .22f * a, x = .85f + 1.0f * a + .10f * s1(a * 7 + i), al = bump(a, 0, 1);
                V3 at(x, .95f + 1.15f * a, .4f);
                strokes(scene, at, V3(s, s * .12f, 0), V3(-s * .12f, s, 0), z, 4, 2.5f + 3.5f * a, c_rim_, al);
            }
            break;
        case SEARCHING: {
            V3 at = R + V3(-.05f, .92f, .02f);
            put(lens_, mat_[ACC], at, rz(.06f), 1.05f);
            V3 p = pr(at);
            scene.glow(p.x, p.y, 44, c_white_, .16f);
            scene.line(p.x - 17, p.y - 6, p.x - 8, p.y - 18, 3.5f, c_white_, .75f);
            break;
        }
        case WEBSEARCH: {
            V3 at = R + V3(.12f, .78f, .05f);
            float a = t * 1.1f, r = .52f;
            put(ball_, mat_[BLUE], at, Rot(), r);
            static const float land[][4] = {{.2f, .5f, .30f, .20f}, {1.0f, .05f, .24f, .30f}, {2.3f, .42f, .34f, .20f}, {3.0f, -.25f, .22f, .26f}, {4.2f, .3f, .30f, .26f}, {5.0f, -.45f, .20f, .16f}, {5.6f, .72f, .2f, .12f}};
            for (auto& l : land) {
                Rot q = rz(-.3f) * ry(l[0] + a) * rx(-l[1]);
                put3(ball_, mat_[GREEN], at + q * V3(0, 0, r * .90f), q, {l[2] * r * 1.15f, l[3] * r * 1.15f, r * .13f});
            }
            V3 prev;                                          // something in orbit
            for (int i = 0; i <= 20; i++) {
                float b = i / 20.0f * 2 * KPI;
                V3 p = at + rz(-.35f) * V3(.78f * s1(b), 0, .78f * cosf(b));
                if (i) scene.line3(prev, p, 1.7f, c_rim_, .6f);
                prev = p;
            }
            V3 m = at + rz(-.35f) * V3(.78f * s1(t * 2.6f), 0, .78f * cosf(t * 2.6f)), q = pr(m);
            scene.disc(q.x, q.y, 4.5f, c_white_, 1, q.z);
            scene.glow(q.x, q.y, 15, c_rim_, .8f, q.z);
            break;
        }
        case READING: {
            float a = fract(t / 3.4f), bob = .02f * s1(T * 2);
            V3 at(0, -.93f + bob, 1.42f);
            const Rot tilt = rx(-.62f);
            for (int i = 0; i < 2; i++) {
                float s = i ? 1.0f : -1.0f;
                Rot r = tilt * ry(-s * .30f);
                put3(slab_, mat_[RED], at + tilt * V3(s * .42f, 0, -.05f), r, {.90f, .82f, .7f});
                put3(slab_, mat_[PAPER], at + tilt * V3(s * .40f, .01f, .035f), r, {.82f, .75f, 1.1f});
                V3 u = r * V3(1, 0, 0), v = r * V3(0, 1, 0), c = at + tilt * V3(s * .40f, .01f, .10f);
                for (int k = 0; k < 4; k++) scene.line3(c + u * -.27f + v * (.27f - k * .17f), c + u * (k == 3 ? .05f : .27f) + v * (.27f - k * .17f), 2.6f, c_paper_, .75f, true);
            }
            if (a > .82f) {                                   // a page goes over
                float q = (a - .82f) / .18f, g = -KPI / 2 + KPI * smooth(q);
                Rot r = tilt * ry(-g);
                put3(slab_, mat_[PAPER], at + tilt * V3(.42f * -s1(g), 0, .10f + .42f * cosf(g)), r * ry(KPI / 2) , {.80f, .74f, .35f});
            }
            break;
        }
        case WRITING:
        case TESTING: {
            bool test = state_ == TESTING;
            V3 at(1.60f, -.42f + .02f * s1(T * 2), .72f);
            Rot r = ry(-.28f) * rx(-.10f);
            put3(slab_, mat_[WOOD], at + r * V3(0, 0, -.06f), r, {1.12f, 1.12f, .9f});
            put3(slab_, mat_[PAPER], at + r * V3(0, -.04f, .02f), r, {.98f, .96f, .7f});
            put3(cube_, mat_[STEEL], at + r * V3(0, .66f, .04f), r, {.40f, .15f, .16f});
            V3 u = r * V3(1, 0, 0), v = r * V3(0, 1, 0), c = at + r * V3(0, 0, .09f);
            if (!test) {
                float a = fract(t / 4.2f);
                int n = (int)(a * 5);
                for (int k = 0; k <= n && k < 5; k++) {
                    float w = k < n ? (k == 4 ? .5f : .72f + .06f * (float)(k & 1)) : .78f * fract(a * 5);
                    scene.line3(c + u * -.38f + v * (.36f - k * .20f), c + u * (-.38f + w) + v * (.36f - k * .20f), 4, c_paper_, .95f, true);
                }
            } else {
                float a = fract(t / 4.8f) * 4.8f;
                for (int k = 0; k < 3; k++) {
                    float y = .32f - k * .34f, d = sat((a - .7f - k * 1.1f) / .25f);
                    scene.line3(c + u * .0f + v * y, c + u * .36f + v * y, 5, c_paper_, .55f, true);
                    static const float ok[] = {-.36f, .0f, -.27f, -.10f, -.12f, .14f};
                    if (d <= 0) {
                        static const float sq[] = {-.36f, .09f, -.16f, .09f, -.16f, -.10f, -.36f, -.10f, -.36f, .09f};
                        strokes(scene, c + v * y, u, v, sq, 5, 2.6f, c_paper_, .6f);
                    } else if (k == 1 && a < 3.6f) {
                        scene.line3(c + u * -.35f + v * (y + .10f), c + u * (-.35f + .2f * d) + v * (y + .10f - .2f * d), 5.5f, c_red_, 1, true);
                        if (d >= 1) scene.line3(c + u * -.15f + v * (y + .10f), c + u * -.35f + v * (y - .10f), 5.5f, c_red_, 1, true);
                    } else {
                        const float* o = ok;
                        scene.line3(c + u * o[0] + v * (y + o[1]), c + u * o[2] + v * (y + o[3]), 5.5f, c_green_, 1, true);
                        if (d > .4f) scene.line3(c + u * o[2] + v * (y + o[3]), c + u * mix(o[2], o[4], d) + v * (y + mix(o[3], o[5], d)), 5.5f, c_green_, 1, true);
                    }
                }
            }
            Rot q = rz(-.75f) * rx(.35f);                     // the pencil
            V3 tip = R + V3(-.08f, .02f, .16f);
            put3(cone_, mat_[PAPER], tip + q * V3(0, .12f, 0), q * rx(KPI), {.062f, .15f, .062f});
            put3(tube_, mat_[ACC], tip + q * V3(0, .11f, 0), q, {.062f, .56f, .062f});
            put3(tube_, mat_[RED], tip + q * V3(0, .67f, 0), q, {.066f, .11f, .066f});
            break;
        }
        case DELETE_:
            if (var_ == 0) {
                float a = fract(t / 3.8f) * 3.8f;
                V3 bx(-1.42f, FY + .34f, .85f);
                put3(cube_, mat_[RED], bx, ry(.2f), {.66f, .62f, .56f});
                put3(cube_, mat_[STEEL], bx + V3(0, .33f, 0), ry(.2f), {.5f, .08f, .42f});
                float top = L.y - .10f;
                put3(tube_, mat_[STEEL], {bx.x, bx.y + .3f, bx.z}, Rot(), {.045f, fmaxf(top - bx.y - .3f, .05f), .045f});
                put3(cube_, mat_[DARK], {bx.x, top, bx.z}, ry(.2f), {.62f, .13f, .15f});
                scene.line3(bx + V3(.3f, -.25f, .1f), {1.3f, FY + .06f, .75f}, 2.4f, c_dim_, 1);
                V3 f(1.62f, -.95f, .62f);
                if (a < 1.12f || a > 3.15f) {                 // the file
                    float in = a > 3.15f ? backout((a - 3.15f) / .45f) : 1;
                    Rot r = ry(-.3f) * rz(.05f * s1(t * 2));
                    put3(slab_, mat_[PAPER], f, r, {.78f * in, .80f * in, .9f});
                    V3 u = r * V3(in, 0, 0), v = r * V3(0, in, 0), c = f + r * V3(0, 0, .06f);
                    for (int k = 0; k < 3; k++) scene.line3(c + u * -.24f + v * (.25f - k * .2f), c + u * (k == 2 ? .02f : .24f) + v * (.25f - k * .2f), 3, c_paper_, .8f, true);
                    if (a > .7f && a < 1.12f) scene.glow(pr(f).x, pr(f).y, 60, c_red_, .5f + .5f * s1(t * 40));
                }
                float w = t - 1.12f;                          // the bang
                if (w >= 0 && every(3.8f, dt, 1.12f)) {
                    for (int i = 0; i < 20; i++) { float g = rnd() * 2 * KPI, v = 2 + rnd() * 4; spawn(f, {cosf(g) * v, sinf(g) * v + 1.5f, rnd()}, .05f, .45f + rnd() * .4f, SPARK, i % 3 ? c_acc_ : c_red_); }
                    for (int i = 0; i < 13; i++) { float g = i / 13.0f * 2 * KPI, v = .9f + rnd() * 1.2f; spawn(f + V3(cosf(g) * .2f, sinf(g) * .2f, 0), {cosf(g) * v, sinf(g) * v + .5f, .2f}, .24f + rnd() * .14f, .8f + rnd() * .6f, DUST, i % 3 ? c_smoke_ : c_dim_); }
                }
                if (a > 1.12f && a < 1.50f) {
                    float k = (a - 1.12f) / .38f;
                    V3 p = pr(f);
                    scene.glow(p.x, p.y, 170 * (1 - k * .4f), mat_[GOLD].c[50], 1 - k);
                    scene.disc(p.x, p.y, 62 * bump(k, -.35f, 1), c_acc_);
                    scene.disc(p.x, p.y, 40 * bump(k, -.45f, .85f), 0xFFFF);
                }
            } else {
                float a = fract(t / 2.7f) * 2.7f, w = a < .55f ? smooth(a / .55f) : a < .66f ? 1 - (a - .55f) / .11f : 0;
                Rot q = ry(-.2f) * rz(-1.35f + 1.75f * w);
                put3(tube_, mat_[WOOD], R + q * V3(0, -.10f, 0), q, {.055f, .95f, .055f});
                put(hammer_, mat_[STEEL], R + q * V3(0, .86f, 0), q, 1.25f);
                V3 f(1.98f, FY + .16f, 1.0f);
                bool flat = a > .64f && a < 2.2f;
                float in = a >= 2.2f ? backout((a - 2.2f) / .4f) : 1;
                if (!flat) put3(slab_, mat_[PAPER], f + V3(0, .32f * in, 0), ry(-.3f), {.62f * in, .62f * in, .9f});
                else if (a < 1.5f) put3(slab_, mat_[PAPER], f - V3(0, .12f, 0), rx(KPI / 2), {.95f * (1 - sat((a - 1.2f) / .3f)), .7f * (1 - sat((a - 1.2f) / .3f)), .5f});
                if (every(2.7f, dt, .65f))
                    for (int i = 0; i < 16; i++) { float g = rnd() * KPI, v = 1.4f + rnd() * 2.6f; spawn(f, {cosf(g) * v, sinf(g) * v, .4f}, i % 2 ? .05f : .16f, .5f + rnd() * .5f, i % 2 ? SPARK : DUST, i % 2 ? c_acc_ : c_smoke_); }
            }
            break;
        case EXEC: {
            put(keys_, mat_[DARK], {0, -1.42f, 1.72f}, rx(.30f), .92f);
            V3 p = pr(on({0, my_, .9f}));
            scene.glow(p.x, p.y, 120, term_[2], .13f + .03f * s1(t * 23));
            break;
        }
        case DOWNLOADING:
        case UPLOADING: {
            bool up = state_ == UPLOADING;
            V3 c(1.62f, FY + .30f, .72f);
            const Mat& wood = mat_[WOOD];
            Rot r = ry(-.35f);                                // an open crate: four sides
            for (int i = 0; i < 4; i++) {
                Rot q = r * ry(i * KPI / 2);
                put3(cube_, wood, c + q * V3(0, 0, .40f), q, {.88f, .56f, .09f});
                put3(cube_, wood, c + q * V3(0, .30f, .42f), q, {.95f, .10f, .12f});
            }
            for (int i = 0; i < 3; i++) {
                float a = fract(t / .9f / 3 + i / 3.0f), y = up ? a * 3.1f : (1 - a) * (1 - a) * 1.2f + (1 - a) * 1.9f;
                V3 p = c + V3(.10f * s1(a * 9 + i), .10f + y, 0);
                float s = .30f * sat(up ? (1 - a) * 5 : a * 6 + .1f);
                put(cube_, mat_[up ? GREEN : BLUE], p, ry(t * 2.4f + i) * rx(t * 1.7f + i * 2), s);
                if (every(.12f, dt)) spawn(p + V3(0, up ? -.2f : .2f, -.1f), {0, up ? -.3f : .3f, 0}, .13f, .45f, RISE, up ? c_green_ : c_rim_);
            }
            break;
        }
        case DEPLOYING:
            if (var_ == 0) {
                float a = fract(t / 4.6f) * 4.6f, up = a > 1.5f ? a - 1.5f : 0, y = up * up * 2.0f, shake = a > 1.0f ? .018f * s1(t * 80) : 0;
                float in = a < .4f ? backout(a / .4f) : 1;
                V3 at(1.66f + shake, FY + .30f + y, .75f);
                put3(tube_, mat_[STEEL], {1.66f, FY, .75f}, Rot(), {.42f, .10f, .42f});
                if (y < 6) {
                    put(rocket_, mat_[PAPER], at, Rot(), 1.05f * in);
                    put3(cone_, mat_[RED], at + V3(0, 1.0f * in, 0), Rot(), {.235f * in, .42f * in, .235f * in});
                    for (int i = 0; i < 3; i++) {
                        Rot q = ry(i * 2.094f + .5f);
                        put3(cube_, mat_[RED], at + q * V3(0, .16f * in, .33f * in), q * rx(.35f), {.06f, .42f * in, .24f * in});
                    }
                    V3 w = at + V3(0, .62f, .28f);
                    put3(ball_, mat_[STEEL], w, Rot(), {.135f, .135f, .05f});
                    put3(ball_, mat_[BLUE], w + V3(0, 0, .03f), Rot(), {.095f, .095f, .05f});
                }
                if (a > 1.1f && y < 5) {
                    V3 p = pr(at - V3(0, .06f, 0));
                    float f = (a > 1.5f ? 1 : .5f) * (.8f + .2f * s1(t * 60));
                    scene.glow(p.x, p.y + 14, 80 * f, mat_[GOLD].c[44], .9f, p.z - .4f);
                    scene.line(p.x, p.y, p.x, p.y + 44 * f, 21 * f, c_red_, .9f, p.z - .3f);
                    scene.line(p.x, p.y, p.x, p.y + 28 * f, 13 * f, c_acc_, 1, p.z - .3f);
                    scene.line(p.x, p.y, p.x, p.y + 13 * f, 7 * f, 0xFFFF, 1, p.z - .3f);
                    if (every(.05f, dt)) spawn(up > .1f ? at - V3(0, .5f, 0) : V3(1.66f, FY + .1f, .8f), {(rnd() - .5f) * (up < .8f ? 3.4f : .6f), up < .8f ? .25f : -.4f, rnd()}, .17f + rnd() * .1f, .9f + rnd() * .5f, DUST, rnd() < .6f ? c_smoke_ : c_dim_);
                }
            } else {
                float a = fract(t / 1.5f), k = smooth(a / .5f) - smooth((a - .72f) / .28f), x = 1.50f + .34f * k;
                V3 at(x, FY + .52f, .75f);
                put(cube_, mat_[WOOD], at, ry(-.12f), 1.02f);
                put3(cube_, mat_[ACC], at, ry(-.12f), {1.04f, .17f, 1.04f});
                put3(cube_, mat_[ACC], at, ry(-.12f), {.17f, 1.04f, 1.04f});
                if (a < .4f && every(.07f, dt)) spawn({x - .55f, FY + .06f, 1.1f}, {-.8f - rnd(), .4f, 0}, .10f, .5f, DUST, c_dim_);
            }
            break;
        case SPAWNING: {
            float a = fract(t / 4.2f) * 4.2f, in = backout(a / .4f), hop = 0, x = 1.52f, yaw = -.35f, sq = 1;
            if (a < 2.4f) { yaw += .03f * s1(a * 27); sq = 1 - .05f * smooth(a / 2.4f); }
            else {                                            // off it goes
                float b = (a - 2.4f) / .42f;
                hop = .34f * fabsf(s1(b * KPI)) * (a < 4.1f ? 1 : 0);
                x += .42f * (a - 2.4f);
                sq = 1 + .06f * s1(b * 2 * KPI);
                yaw = .35f;
            }
            float s = 1.18f * in;
            V3 at(x, FY + hop, .85f);
            Rot r = ry(yaw) * rz(a > 2.4f ? .08f * s1((a - 2.4f) * 7.5f) : 0);
            put3(pawn_, mat_[ACC], at, r, {s, s * sq, s});
            for (int i = 0; i < 2; i++) {
                V3 e = at + r * (V3(i ? .10f : -.10f, .97f * sq, .235f) * s);
                put3(ball_, mat_[DARK], e, r, {.045f * s, .068f * s, .03f * s});
                V3 q = pr(e + V3(-.012f, .02f, .05f));
                scene.disc(q.x, q.y, 1.6f, 0xFFFF, .95f);
            }
            float turn = a < 2.4f ? a * 9 : 21.6f - (a - 2.4f) * 14;
            V3 k = at + r * (V3(-.60f, .40f, .02f) * s);      // the key, in his side
            if (a > 2.4f) k = at + r * (V3(-.52f, .40f, 0) * s);
            put(key_, mat_[STEEL], k, r * rz(KPI / 2) * ry(turn), .95f * in);
            break;
        }
        case MESSAGING: {
            float a = fract(t / 3.6f) * 3.6f;
            if (a < .36f) put(plane_, mat_[PAPER], R + V3(.05f, .12f, .15f), ry(-2.2f) * rz(.35f), .8f * backout(a / .2f));
            else if (a < 3.3f) {
                float th = .55f - (a - .36f) * 2.55f, r = 1.95f;
                auto at = [&](float q) { return V3(r * s1(q), .35f + .55f * s1(q * 1.5f + .5f), r * .8f * cosf(q)); };
                V3 p = at(th), d = norm(at(th - .05f) - p);
                float yaw = atan2f(-d.z, d.x), up = asinf(clamp(d.y, -1, 1));
                put(plane_, mat_[PAPER], p, ry(yaw) * rz(up) * rx(.45f), .95f * sat((3.3f - a) * 5));
                for (int i = 1; i < 12; i++) {
                    float q0 = th + i * .11f, q1 = q0 + .055f;
                    if (q1 > .55f) break;
                    scene.line3(at(q0), at(q1), 2.4f, c_white_, .8f * (1 - i / 12.0f));
                }
            }
            break;
        }
        case LOCKING: {
            float a = fract(t / 3.0f) * 3.0f, open = a < .72f ? 1 : a > 2.75f ? (a - 2.75f) / .25f : 0;
            V3 at(1.62f, -.66f, .85f);
            Rot r = ry(-.22f);
            float drop = a < .55f ? 1 : a < .72f ? 1 - (a - .55f) / .17f : 0;
            drop = fmaxf(drop, a > 2.75f ? open : 0);
            at.y -= .05f * bump(a, .72f, .9f);
            put(shackle_, mat_[STEEL], at + r * V3(0, .44f + .24f * drop, 0), r * ry(drop * .5f), 1.15f);
            put(lock_, mat_[GOLD], at, r, 1.15f);
            V3 k = pr(at + r * V3(0, .05f, .24f)), k2 = pr(at + r * V3(0, -.13f, .24f));
            scene.disc(k.x, k.y, 7.5f, inkc);
            scene.line(k.x, k.y, k2.x, k2.y, 6, inkc);
            if (every(3.0f, dt, .72f)) {
                for (int i = 0; i < 9; i++) { float g = i / 9.0f * 2 * KPI; spawn(at + V3(cosf(g) * .5f, sinf(g) * .5f, .2f), {cosf(g) * 2.2f, sinf(g) * 2.2f, 0}, .04f, .3f, SPARK, c_white_); }
                spawn(at + V3(-.35f, .3f, .4f), {}, .24f, .5f, STAR, 0xFFFF);
            }
            break;
        }
        case MUSIC: {
            const float side = look_ == INK ? .86f : look_ == KAWAII ? 1.24f : 1.14f;
            float up = look_ == INK ? .95f : .74f;
            Rot r = body_r_;
            put3(band_, mat_[DARK], on({0, up, 0}), r, {side / 1.10f, 1.18f, 1.3f}, true);
            for (int i = 0; i < 2; i++) {
                float s = i ? 1.0f : -1.0f;
                put3(cup_, mat_[ACC], on({s * (side - .06f), up - .06f, 0}), r * rz(-s * KPI / 2), {.34f, .26f, .34f}, true);
                put3(cup_, mat_[DARK], on({s * (side + .12f), up - .06f, 0}), r * rz(-s * KPI / 2), {.22f, .12f, .22f}, true);
            }
            for (int i = 0; i < 4; i++) {
                float a = fract(t / 2.6f + i / 4.0f), s = i & 1 ? 1.0f : -1.0f, x = s * (1.45f + .45f * a) + .12f * s1(a * 8 + i), k = 1.0f + .3f * a;
                V3 p = pr({x, -.2f + 1.9f * a, .4f});
                uint16_t c = i == 0 ? c_acc_ : i == 1 ? c_rim_ : i == 2 ? c_red_ : c_white_;
                float al = bump(a, 0, 1), tilt = .15f * s1(t * 4 + i);
                scene.disc(p.x, p.y, 6.5f * k, c, al);
                scene.line(p.x + 5.2f * k, p.y - 1, p.x + (5.2f + 24 * tilt) * k, p.y - 25 * k, 3 * k, c, al);
                scene.line(p.x + (5.2f + 24 * tilt) * k, p.y - 25 * k, p.x + (15 + 24 * tilt) * k, p.y - 18 * k, 4.5f * k, c, al);
            }
            break;
        }
        case WORKING: {
            float a = fract(t / .74f), w = a < .62f ? smooth(a / .62f) : 1 - (a - .62f) / .14f;
            w = sat(w);
            V3 an(1.74f, FY, .95f);                           // an anvil
            put3(cube_, mat_[DARK], an + V3(0, .12f, 0), ry(-.15f), {.62f, .24f, .5f});
            put3(cube_, mat_[STEEL], an + V3(0, .32f, 0), ry(-.15f), {.34f, .30f, .32f});
            put3(cube_, mat_[STEEL], an + V3(0, .53f, 0), ry(-.15f), {.92f, .22f, .46f});
            float hot = .75f + .25f * s1(t * 8);
            put3(cube_, mat_[RED], an + V3(.02f, .69f, .02f), ry(-.15f), {.40f, .11f, .20f});
            V3 p = pr(an + V3(.02f, .72f, .1f));
            scene.glow(p.x, p.y, 50 * hot, c_red_, .7f);
            Rot q = ry(-.15f) * rz(-1.28f + 1.5f * w);
            put3(tube_, mat_[WOOD], R + q * V3(0, -.10f, 0), q, {.055f, .85f, .055f});
            put(hammer_, mat_[STEEL], R + q * V3(0, .74f, 0), q, 1.1f);
            if (every(.74f, dt, .74f * .76f)) {
                for (int i = 0; i < 10; i++) { float g = .3f + rnd() * 2.5f, v = 2 + rnd() * 3; spawn(an + V3(0, .75f, .2f), {cosf(g) * v, sinf(g) * v, .4f}, .035f + rnd() * .02f, .35f + rnd() * .3f, SPARK, rnd() < .7f ? c_acc_ : c_white_); }
            }
            break;
        }
        case ENTER:
        case EXIT: {
            const bool in = state_ == ENTER;
            const float foot = pr({0, FY, 0}).y + 28, top = pr({0, 1.9f, 0}).y - 6;
            float u = in ? t / 1.5f : 1 - (t - .3f) / 1.3f;
            u = sat(u);
            power_ = in ? smooth(t / .8f) : 1 - smooth((t - .5f) / .9f);
            if (var_ == 0) {                                  // the transporter
                float edge = foot + (top - foot) * smooth((u - .15f) / .75f);
                for (int y = 0; y < H; y++) { float k = (y - edge) / 70 + .5f; scene.seen[y] = (uint8_t)(sat(k) * 255); }
                float s = bump(u, 0, 1);
                for (int i = 0; i < 13; i++) {
                    float x = W / 2.0f + (i - 6) * 19 + 6 * s1(T * 9 + i * 2), h = 90 + 60 * s1(T * 7 + i * 1.7f);
                    scene.line(x, edge - h, x, edge + h * .5f, 3 + 2 * s1(i * 3 + T * 20), i % 3 ? c_rim_ : c_white_, s * (.18f + .16f * s1(T * 16 + i * 5)));
                }
                scene.glow(W / 2.0f, edge, 150, c_rim_, .5f * s);
                if (every(.02f, dt) && s > .1f) spawn({(rnd() - .5f) * 2.3f, (scene.cy - edge) / scene.scale + (rnd() - .5f), 1.1f}, {0, .9f, 0}, .06f, .5f, RISE, rnd() < .5f ? c_white_ : c_rim_);
            } else if (var_ == 1) {                           // the smoke bomb
                float at = in ? .28f : .42f;
                bool here = in ? t > at : t < at + .06f;
                memset(scene.seen, here ? 255 : 0, H);
                if (in && t < at) {
                    V3 p(-.9f + 3.2f * t, FY + 2.6f * (1 - (t / at) * (t / at)), .9f);
                    put(ball_, mat_[DARK], p, Rot(), .15f);
                    V3 q = pr(p + V3(.08f, .16f, 0));
                    scene.glow(q.x, q.y, 14, c_acc_, 1);
                }
                if (every(99, dt, at))
                    for (int i = 0; i < 30; i++) {
                        float g = rnd() * 2 * KPI, v = .5f + rnd() * 2.2f;
                        spawn({cosf(g) * .5f, FY + .2f + rnd() * 2.6f, .9f + rnd() * .5f}, {cosf(g) * v, .25f + rnd() * .9f, sinf(g) * .5f}, .46f + rnd() * .26f, .9f + rnd() * .7f, DUST, i % 5 == 1 ? c_white_ : c_smoke_);
                    }
                if (t > at && t < at + .16f) scene.glow(W / 2.0f, scene.cy + 20, 210, c_white_, 1 - (t - at) / .16f);
            } else if (var_ == 2) {                           // a hoop passes over him
                float k = smooth((u - .12f) / .72f), y = mix(1.98f, FY - .02f, k), edge = scene.cy - y * scene.scale * cosf(scene.pitch);
                for (int i = 0; i < H; i++) scene.seen[i] = i < edge ? 255 : 0;
                scene.curved = true;
                scene.curve_x = scene.cx;
                scene.curve_r = 1.20f * scene.scale;
                scene.curve_k = 1.20f * scene.scale * sinf(scene.pitch);
                float r = 1.55f * backout(u / .14f) * (1 - smooth((u - .9f) / .1f));
                V3 prev;
                for (int i = 0; i <= 36 && r > .05f; i++) {
                    float a = i / 36.0f * 2 * KPI + T * .8f, w = 1 + .025f * s1(a * 7 + T * 12);
                    V3 p(r * w * s1(a), y, r * w * cosf(a));
                    if (i) { scene.line3(prev, p, 12, c_rim_, .30f); scene.line3(prev, p, 5.5f, i % 6 ? c_rim_ : c_white_, 1); }
                    prev = p;
                }
                if (every(.03f, dt) && r > 1) { float a = rnd() * 2 * KPI; spawn({1.5f * s1(a), y, 1.5f * cosf(a)}, {0, .7f, 0}, .08f, .5f, RISE, c_rim_); }
            } else if (var_ == 3) {                           // a door in the floor
                float r = 1.62f * (in ? backout(t / .4f) * (1 - smooth((t - 1.25f) / .3f)) : backout((t - .2f) / .35f) * (1 - smooth((t - 1.3f) / .3f)));
                float cut = pr({0, FY, 0}).y;
                scene.curved = true;
                scene.curve_x = scene.cx;
                scene.curve_r = 1.30f * scene.scale;
                scene.curve_k = 1.30f * scene.scale * sinf(scene.pitch);
                bool under = in ? t < 1.25f : t > .5f;
                for (int i = 0; i < H; i++) scene.seen[i] = !under || i < cut ? 255 : 0;
                for (int ring = 0; ring < 3 && r > .05f; ring++) {
                    V3 prev;
                    float q = r * (1 - ring * .24f - .06f * fract(T * 1.5f));
                    for (int i = 0; i <= 32; i++) {
                        float a = i / 32.0f * 2 * KPI;
                        V3 p(q * s1(a), FY + .01f, q * cosf(a));
                        if (i) scene.line3(prev, p, ring ? 3.0f : 6.5f, ring == 1 ? c_acc_ : c_rim_, ring ? .55f : 1);
                        prev = p;
                    }
                }
                V3 f = pr({0, FY, 0});
                scene.glow(f.x, f.y, 110 * r / 1.6f, c_rim_, .45f);
                if (every(.04f, dt) && r > .8f) { float a = rnd() * 2 * KPI; spawn({r * .9f * s1(a), FY, r * .9f * cosf(a)}, {0, 1.6f, 0}, .10f, .7f, RISE, rnd() < .6f ? c_rim_ : c_acc_); }
            } else {                                          // down from the sky, or up into it
                if (every(99, dt, in ? .42f : .40f))
                    for (int i = 0; i < 22; i++) {
                        float a = i / 22.0f * 2 * KPI, v = 1.7f + rnd() * 1.4f;
                        spawn({1.1f * s1(a), FY + .08f, 1.1f * cosf(a)}, {v * s1(a), .35f + rnd() * .4f, v * cosf(a)}, .16f + rnd() * .10f, .6f + rnd() * .4f, DUST, i % 3 ? c_smoke_ : c_dim_);
                    }
            }
            break;
        }
        default: break;
    }
}

// The light round the edge of the glass says what he is about, from across a room.
void Rookie3D::ring() {
    const float t = t_;
    float base = 0, amp = 0;
    uint16_t c = c_rim_;
    enum { STILL, COMET, WAVE, FILL } how = STILL;
    float speed = 0, fill = 0;
    switch (state_) {
        case LISTENING: how = WAVE; base = .85f; amp = 9; break;
        case TALKING: how = WAVE; base = .9f; amp = 34 * speak_; c = c_acc_; break;
        case MUSIC: how = WAVE; base = .85f; amp = 15; c = c_acc_; break;
        case THINKING: base = .30f + .22f * s1(t * 2.4f); break;
        case WAITING: how = FILL; base = .8f; fill = 1 - sat(fract(t / 4.4f) / .8f); c = c_acc_; break;
        case CONFUSED: base = .32f; c = c_acc_; break;
        case HAPPY_: base = .75f; c = c_green_; break;
        case ERROR_: base = .55f + .45f * s1(t * 7.8f); c = c_red_; break;
        case SLEEPING: base = .14f + .08f * s1(t * 1.35f); break;
        case LOADING: how = COMET; base = 1; speed = 3.1f; break;
        case SEARCHING: case WEBSEARCH: how = COMET; base = .75f; speed = 1.6f; break;
        case DOWNLOADING: how = FILL; base = .95f; fill = fract(t / 9); break;
        case UPLOADING: how = FILL; base = .95f; fill = fract(t / 9); c = c_green_; break;
        case TESTING: how = FILL; base = .9f; fill = sat((fract(t / 4.8f) * 4.8f - .7f) / 2.6f); c = fill > .42f && fill < 1 ? c_red_ : c_green_; break;
        case EXEC: how = COMET; base = .9f; speed = 4.5f; c = term_[2]; break;
        case READING: case WRITING: base = .28f; break;
        case DELETE_: { float a = var_ ? fract(t / 2.7f) * 2.7f - .65f : fract(t / 3.8f) * 3.8f - 1.12f; base = a > 0 ? sat(1 - a * 1.4f) : .22f; c = c_red_; break; }
        case DEPLOYING: case WORKING: case SPAWNING: how = COMET; base = .7f; speed = 2.2f; c = c_acc_; break;
        case LOCKING: { float a = fract(t / 3) * 3 - .72f; base = a > 0 ? .25f + .75f * sat(1 - a * 1.6f) : .25f; c = c_green_; break; }
        case MESSAGING: base = .35f; break;
        case ENTER: case EXIT: base = .8f * bump(t, 0, 1.6f); break;
        case IDLE: base = .13f; break;
        default: break;
    }
    scene.ring_on = base > .01f;
    scene.ring_w = 1.6f;
    for (int i = 0; i < 128; i++) {
        float a = base, d = 0;
        if (how == COMET) {
            float k = fract(speed * t / (2 * KPI) - i / 128.0f);
            a = base * (.08f + powf(1 - k, 3.2f));
            d = 5 * powf(1 - k, 6);
        } else if (how == WAVE) {
            float x = i < 64 ? i : 128 - i;                   // the same on both sides
            float v = .5f + .28f * s1(x * .52f + t * 9.0f) + .22f * s1(x * .87f - t * 13.0f) ;
            float env = .35f + .65f * sinf(x / 64 * KPI);
            d = amp * v * env;
            a = base * (.35f + .65f * sat(v * env * 1.3f));
        } else if (how == FILL) {
            float k = fill * 128 - i;
            a = base * (.10f + .90f * sat(k));
        }
        scene.ring_a[i] = (uint8_t)(sat(a) * 32);
        scene.ring_d[i] = (uint8_t)clamp(d * 2, 0, 72);
        scene.ring_c[i] = c;
    }
    if (gauge_a_ > 0) {                                       // a thick arc from the top, clockwise
        scene.ring_on = true;
        for (int i = 0; i < 128; i++) {
            const float k = sat(gauge_ * 128 - i), lit = .22f + .78f * k;
            scene.ring_a[i] = (uint8_t)(mix((float)scene.ring_a[i], lit * 32, gauge_a_));
            scene.ring_d[i] = (uint8_t)(mix((float)scene.ring_d[i], 10 + 18 * k, gauge_a_));
            scene.ring_c[i] = k > 0 ? c_acc_ : c_rim_;
        }
    }
}

// No figure: a lamp that says how things are.
void Rookie3D::orb() {
    int m = BLUE;
    switch (state_) {
        case ERROR_: m = RED; break;
        case HAPPY_: m = GREEN; break;
        case IDLE: case SLEEPING: case ENTER: case EXIT: case HIDDEN: m = BODY; break;
        case LISTENING: case THINKING: case WAITING: case CONFUSED: case LOADING: m = BLUE; break;
        case TALKING: m = ACC; break;
        default: m = ACC;
    }
    float beat = state_ == TALKING ? .16f * speak_ : state_ == SLEEPING ? .03f * s1(t_ * 1.35f) : state_ == IDLE ? .02f * s1(T_ * 2) : .05f * s1(t_ * 5);
    float r = (state_ == HIDDEN ? 0 : .92f + beat) * power_;
    V3 c(0, .10f + .04f * s1(T_ * 1.4f), 0), q = scene.project(c);
    uint16_t g = m == BODY ? c_rim_ : mat_[m].c[40];
    scene.glow(q.x, q.y, 205 * r, g, state_ == SLEEPING ? .18f : .55f, -4.5f);
    if (r > .05f) put(ball_, mat_[m], c, ry(T_), r, false);
    ring();
    scene.fboxes = 0;
    scene.finish();
}

// The long lines of a wire figure, where his face is not.
void Rookie3D::wires() {
    static const float p[][2] = {{1.27f, -1.46f}, {1.27f, -1.27f}, {1.12f, -1.10f}, {.97f, -.92f}, {.90f, -.66f}, {.87f, -.25f}, {.87f, .15f}, {.90f, .48f}, {.98f, .70f}, {1.17f, .88f}, {1.17f, 1.05f}, {1.12f, 1.33f}};
    const uint16_t c = mat_[BODY].ink;
    auto at = [&](float a, int i) { return on({p[i][0] * 1.004f * s1(a), p[i][1], p[i][0] * 1.004f * cosf(a)}); };
    for (int k = 0; k < 16; k++) {
        float a = k * KPI / 8 + KPI / 16;
        V3 n = body_r_ * V3(s1(a), 0, cosf(a));
        if (n.z < -.05f) continue;
        bool front = fabsf(a > KPI ? a - 2 * KPI : a) < .85f;
        V3 u = at(a, 0);
        for (int i = 1; i < 12; i++) {
            V3 v = at(a, i);
            if (!front || i < 4 || i > 8) scene.line3(u, v, 1.3f, c, .62f);
            u = v;
        }
    }
    static const int rows[4] = {4, 5, 6, 7};
    for (int i : rows) {
        V3 u;
        for (int k = 0; k <= 24; k++) {
            float a = k * KPI / 12;
            V3 v = at(a, i);
            bool front = k < 4 || k > 21;
            if (k && !front && (body_r_ * V3(s1(a), 0, cosf(a))).z > 0) scene.line3(u, v, 1.3f, c, .62f);
            u = v;
        }
    }
}

// What he does, heard: each cue on the beat of the act() it goes with.
void Rookie3D::sounds(float dt) {
    using namespace cue;
    const float t = t_;
    auto step = [&](float period) { return (int)(t / period); };
    // one of a list of moments in a loop
    auto at = [&](float period, float when, uint8_t c, int p = 0) { if (every(period, dt, when)) say(c, p); };
    switch (state_) {
        case IDLE: {
            if (idle_ < 0) break;
            const float a = idle_t_, b = a - dt;
            auto once = [&](float when, uint8_t c, int p = 0) { if (a >= when && b < when) say(c, p); };
            if (idle_ == 0) { once(.05f, SPIN); once(1.0f, LAND); }
            else if (idle_ == 1) { int i = (int)(a / .628f); if (i != (int)(b / .628f) && a < 4.9f) say(YOYO, i & 1 ? 1 : 0); }
            else if (idle_ == 2) once(.35f, STRETCH);
            else if (idle_ == 3) { int i = (int)(a / .4167f); if (i != (int)(b / .4167f)) say(JUGGLE, i % 3); }
            else if (idle_ == 4) once(.12f, HELLO);
            else { once(.5f, NOD); once(2.4f, START); }
            break;
        }
        case LISTENING: at(5.2f, .10f, PING); break;
        case THINKING: for (int i = 0; i < 3; i++) at(3.33f, .02f + .25f * i, DOT, i); break;
        case WAITING:
            if (every(.588f, dt, .02f) && fract(t / 4.4f) < .8f) say(TICK, step(.588f) & 1);
            at(4.4f, 3.70f, FLIP);
            break;
        case CONFUSED: at(4, .12f, HUH); break;
        case TALKING:
            if (speak_ > .42f && spoke_ <= .42f) { syl_ = (syl_ * 5 + 3 + (int)(rnd() * 3)) & 7; say(SYL, syl_); }
            spoke_ = speak_;
            break;
        case HAPPY_:
            if (var_ == 0) { at(.82f, .10f, JUMP); at(.82f, .66f, LAND); at(1.64f, .30f, SPARKLE, step(1.64f)); }
            else if (var_ == 1) { at(1.9f, .24f, SPIN); at(1.9f, .55f, SPARKLE, step(1.9f)); at(1.9f, 1.20f, LAND); }
            else { at(KPI / 8, KPI / 8, CLAP, step(KPI / 8)); at(3.14f, .6f, SPARKLE, step(3.14f)); }
            if (every(99, dt, .02f)) say(FANFARE);
            break;
        case ERROR_: at(1.6f, .02f, BUZZ); break;
        case SLEEPING: at(4.654f, 1.16f, SNORE_OUT); at(4.654f, 3.55f, SNORE_IN); break;
        case LOADING: at(.507f, .10f, TICK, step(.507f)); break;
        case SEARCHING: at(2.73f, .10f, SCAN, step(2.73f) & 1); break;
        case WEBSEARCH: at(2.417f, .15f, ORBIT); break;
        case READING: at(3.4f, 2.78f, PAGE); break;
        case WRITING: at(.84f, .03f, SCRATCH); break;
        case DELETE_:
            if (var_ == 0) { for (int i = 0; i < 3; i++) at(3.8f, .50f + .17f * i, FUSE, i); at(3.8f, 1.0f, PLUNGE); at(3.8f, 1.12f, BANG); at(3.8f, 3.18f, POP); }
            else { at(2.7f, .12f, SWING); at(2.7f, .65f, SMASH); at(2.7f, 2.22f, POP); }
            break;
        case EXEC:
            if (every(.105f, dt, .05f) && rnd() < .78f) say(TAP, (int)(rnd() * 40));
            at(3.1f, 2.7f, DOT, 2);
            break;
        case DOWNLOADING: at(.9f, .45f, DROP); break;
        case UPLOADING: at(.9f, .10f, LIFT); break;
        case TESTING: at(4.8f, .72f, CHECK); at(4.8f, 1.82f, CROSS); at(4.8f, 2.92f, CHECK); at(4.8f, 3.62f, SPARKLE); break;
        case DEPLOYING:
            if (var_ == 0) { for (int i = 0; i < 3; i++) at(4.6f, .25f + .32f * i, FUSE, i); at(4.6f, 1.15f, LAUNCH); }
            else at(1.5f, .04f, SHOVE);
            break;
        case SPAWNING: {
            const float a = fract(t / 4.2f) * 4.2f;
            if (a < 2.35f) { if (every(.175f, dt, .05f)) say(CRANK, (int)(a / .175f)); }
            else { at(4.2f, 2.40f, BOING); for (int i = 1; i < 4; i++) at(4.2f, 2.40f + .42f * i, HOP); }
            break;
        }
        case MESSAGING: at(3.6f, .30f, FWIP); at(3.6f, 3.25f, SPARKLE); break;
        case LOCKING: at(3.0f, .70f, LOCK); break;
        case MUSIC: {                                         // sixteen bars of nothing in particular, over a beat
            static const int8_t tune[32] = {4, -9, 4, 5, 7, -9, 5, -9, 4, -9, 2, 4, 5, -9, -9, -9, 7, -9, 7, 9, 11, -9, 9, 7, 5, -9, 4, 2, 4, -9, -9, 2};
            if (every(.238f, dt, .01f)) {
                const int i = (int)((t - .01f) / .238f) & 31;
                if (tune[i] > -9) say(NOTE, tune[i]);
                if (i % 4 == 0) say(LAND);
                else if (i % 4 == 2) say(TICK, 0);
            }
            break;
        }
        case WORKING: at(.74f, .562f, HAMMER); break;
        case ::ENTER:
            if (var_ == 1) { if (every(99, dt, .28f)) say(POOF); if (every(99, dt, .75f)) say(FANFARE); break; }
            if (every(99, dt, .02f)) say(cue::ENTER, var_);
            if (var_ == 4 && every(99, dt, .42f)) say(THOOM);
            if (var_ == 4 && every(99, dt, .85f)) say(FANFARE);
            break;
        case ::EXIT:
            if (var_ == 1) { if (every(99, dt, .04f)) say(POKE); if (every(99, dt, .42f)) say(POOF); break; }
            if (every(99, dt, .04f)) say(cue::EXIT, var_);
            break;
        default: break;
    }
}

// The comic's action words, on the beat of what he does.
const char* Rookie3D::shout() const {
    if (look_ != COMIC) return nullptr;
    const float t = t_;
    auto beat = [&](float period, float from, float len) { float a = fract(t / period) * period; return a >= from && a < from + len; };
    switch (state_) {
        case DELETE_: return var_ == 0 ? (beat(3.8f, 1.12f, 1.1f) ? "KABOOM!" : beat(3.8f, .55f, .45f) ? "3.. 2.. 1.." : nullptr) : beat(2.7f, .65f, .8f) ? "SMASH!" : nullptr;
        case HAPPY_: return beat(2.4f, .1f, 1.5f) ? "HOORAY!" : nullptr;
        case ERROR_: return beat(1.6f, 0, .9f) ? "ZZZAP!" : nullptr;
        case DEPLOYING: return var_ == 0 ? (beat(4.6f, 1.5f, 1.4f) ? "WHOOOSH!" : nullptr) : beat(1.5f, .05f, .7f) ? "HEAVE!" : nullptr;
        case EXEC: return beat(1.0f, 0, .55f) ? "CLACK CLACK" : nullptr;
        case LOCKING: return beat(3.0f, .72f, .9f) ? "CLICK!" : nullptr;
        case WORKING: return beat(1.48f, .56f, .5f) ? "CLANG!" : nullptr;
        case SPAWNING: return beat(4.2f, 0, 2.3f) ? "CRANK CRANK" : beat(4.2f, 2.5f, 1.2f) ? "BOING!" : nullptr;
        case MESSAGING: return beat(3.6f, .3f, 1.0f) ? "FWIP!" : nullptr;
        case LISTENING: return beat(3.2f, .2f, 1.3f) ? "HM?" : nullptr;
        case CONFUSED: return beat(4, .2f, 1.6f) ? "HUH?!" : nullptr;
        case SLEEPING: return beat(3.3f, .4f, 1.6f) ? "ZZZ..." : nullptr;
        case ENTER: return t > .35f && t < 1.3f ? (var_ == 1 ? "POOF!" : var_ == 4 ? "THOOM!" : "TA-DAA!") : nullptr;
        case EXIT: return t > .45f && t < 1.3f ? (var_ == 1 ? "POOF!" : var_ == 4 ? "ZOOM!" : "BYE!") : nullptr;
        default: return nullptr;
    }
}

void Rookie3D::frame(float dt) {
    if (!ready_) return;
    dt = clamp(dt, .001f, .12f);
    T_ += dt;
    t_ += dt;
    if (state_ == ENTER && t_ > 1.75f) set("idle");
    if (state_ == EXIT && t_ > 1.85f) set("hidden");
    if (state_ != ENTER && state_ != EXIT) power_ += ((state_ == HIDDEN ? 0.0f : 1.0f) - power_) * sat(dt * 6);

    // where he looks, and blinking
    if (T_ > look_at_) {
        float a = rnd();
        glx_ = a < .4f ? 0 : (rnd() - .5f) * 1.8f;
        gly_ = a < .4f ? 0 : (rnd() - .4f) * .9f;
        look_at_ = T_ + 1.2f + rnd() * 2.6f;
    }
    if (T_ > blink_at_) { blink_ = .17f; blink_at_ = T_ + (rnd() < .15f ? .28f : 2.0f + rnd() * 3.4f); }

    goal_ = Pose();
    eyes_ = NORMAL;
    face_ = EYES;
    act(goal_, dt);
    heard_n_ = 0;
    sounds(dt);
    if (blink_ > 0) {
        blink_ -= dt;
        for (float& o : goal_.open) o *= .04f;
    }
    // ease him there: quick for what must land on a beat, slower for the rest
    auto to = [&](float& v, float g, float k) { v += (g - v) * (1 - expf(-dt * k)); };
    auto to3 = [&](V3& v, const V3& g, float k) { to(v.x, g.x, k); to(v.y, g.y, k); to(v.z, g.z, k); };
    Pose& p = pose_;
    const Pose& g = goal_;
    bool jump = t_ <= dt * 1.5f && (state_ == ENTER || state_ == HIDDEN);
    float fast = jump ? 1e4f : 34;
    to3(p.p, g.p, fast);
    to(p.sq, g.sq, fast);
    to(p.yaw, g.yaw, state_ == HAPPY_ || idle_ == 0 ? 60 : 9);
    if (p.yaw > KPI * 1.5f && g.yaw < KPI) p.yaw -= 2 * KPI;
    to(p.pitch, g.pitch, 9);
    to(p.roll, g.roll, 11);
    to(p.lx, g.lx, 16);
    to(p.ly, g.ly, 16);
    for (int i = 0; i < 2; i++) {
        to(p.open[i], g.open[i], 42);
        to(p.big[i], g.big[i], 14);
        to3(p.hand[i], g.hand[i], state_ == WORKING || state_ == DELETE_ || state_ == EXEC ? 38 : 17);
    }
    to(p.brow, g.brow, 14);
    to(p.brow_a, g.brow_a, 14);
    to(p.brow_y, g.brow_y, 14);
    to(p.mw, g.mw, 16);
    to(p.smile, g.smile, 16);
    to(p.mo, g.mo, 30);

    // his top lags behind his foot, and swings back
    V3 vel = (p.p - last_p_) * (1 / dt);
    last_p_ = p.p;
    float tx = clamp(-vel.x * .016f - (g.roll - p.roll) * .10f, -.05f, .05f), tz = clamp((g.yaw - p.yaw) * .0f - (g.pitch - p.pitch) * .10f, -.04f, .04f);
    bendv_.x += ((tx - bend_.x) * 210 - bendv_.x * 13) * dt;
    bendv_.z += ((tz - bend_.z) * 210 - bendv_.z * 13) * dt;
    bend_.x = clamp(bend_.x + bendv_.x * dt, -.07f, .07f);
    bend_.z = clamp(bend_.z + bendv_.z * dt, -.07f, .07f);

    // the face's shapes
    const bool site = look_ == INK;
    line_ = LOOK[look_].line;
    fx_ = site ? .86f : 1;
    my_ = site ? .30f : .06f;
    px_ = 1.0f / scene.scale;
    ipx_ = scene.scale;
    ifx_ = 1 / fx_;
    for (int i = 0; i < 2; i++) {
        Eye& e = eye_[i];
        float s = p.big[i] * LOOK[look_].eyes;
        e.w = .178f * fx_ * s;
        e.h = .262f * fx_ * s;
        e.iw = 1 / e.w;
        e.ih = 1 / e.h;
        e.x = (i ? .325f : -.325f) * fx_ * (site ? .82f : look_ == KAWAII ? 1.18f : look_ == ASCII ? 1.24f : 1) + p.lx * .105f * fx_;
        e.y = my_ + .075f * fx_ + p.ly * .085f * fx_;
    }
    if (every(.16f, dt)) term_line_++;

    // the picture: a step back and to the side when he has something beside him
    static const bool BESIDE[STATES] = {0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 1, 0, 1, 1, 1, 1, 1, 0, 1, 0, 1, 0, 0, 0};
    to(cam_, BESIDE[state_] ? 1 : 0, 5);
    scene.scale = scale_ * (1 - .06f * cam_);
    scene.cx = W / 2.0f - (state_ == DELETE_ && var_ == 0 ? 6 : 36) * cam_;
    scene.clear();
    const float w = 1 / sqrtf(p.sq);
    body_r_ = rz(p.roll) * rx(p.pitch) * ry(p.yaw);
    if (look_ == NONE) { orb(); return; }
    if (state_ != HIDDEN) {
        Xf x;
        x.r = body_r_;
        x.s = {w, p.sq, w};
        x.t = body_r_ * V3(0, -FY * p.sq, 0) + V3(p.p.x, FY + p.p.y, p.p.z);
        scene.draw(body_[LOOK[look_].body], mat_[BODY], x, bend_, FY, true, site ? .006f : 0);
        for (int i = 0; i < 2; i++) {
            V3 at = on(p.hand[i]);
            float s = i ? 1.0f : -1.0f;
            Rot r = body_r_ * rz(s * .25f);
            put3(ball_, mat_[HAND], at, r, {.235f, .255f, .22f}, true);
            put3(ball_, mat_[HAND], at + r * V3(-s * .15f, .17f, .10f), r * rz(s * .55f), {.082f, .14f, .085f}, true);
        }
        V3 f = scene.project({p.p.x, FY, 0});
        float up = clamp(1 - p.p.y * .45f, .3f, 1);
        scene.sh_x = f.x;
        scene.sh_y = f.y + 5;
        scene.sh_rx = 132 * up * (site ? .8f : 1);
        scene.sh_ry = 33 * up * (site ? .8f : 1);
        scene.sh_a = p.p.y < -.2f ? 0 : (look_ == KAWAII ? .22f : look_ == FLAT ? 0 : .85f) * up * power_;
        if (look_ == FLAT && state_ != ENTER && state_ != EXIT) {   // the long shadow such pictures have
            float y = scene.cy - p.p.y * scene.scale;
            scene.line(f.x + 6, y + 8, f.x + 420, y + 422, 176, rgb(0), .20f, -4.6f);
        }
        if (look_ == WIRE) wires();
        if (look_ == KAWAII && every(.7f, dt)) spawn({(rnd() - .5f) * 4.4f, .2f + rnd() * 1.8f, -1.2f}, {0, .1f, 0}, .10f + rnd() * .10f, 1.1f, STAR, 0xFFFF);
    }
    if (site) {                                               // the drafting table he stands on
        static const float rr[3] = {1.45f, 1.80f, 2.18f};
        const uint16_t line = rgb(0x9ca880);
        for (int k = 0; k < 3; k++) {
            V3 a;
            for (int i = 0; i <= 48; i++) {
                float q = i / 48.0f * 2 * KPI + T_ * .05f;
                V3 b(rr[k] * s1(q), FY - .02f, rr[k] * cosf(q));
                if (i && (k != 1 || (i & 1))) scene.line3(a, b, 1.5f, line, k == 0 ? .55f : .34f);
                a = b;
            }
        }
        for (int i = 0; i < 36; i++) {
            float q = i / 36.0f * 2 * KPI + T_ * .05f, r1 = i % 3 ? 2.25f : 2.36f;
            scene.line3({2.18f * s1(q), FY - .02f, 2.18f * cosf(q)}, {r1 * s1(q), FY - .02f, r1 * cosf(q)}, 1.4f, line, .4f);
        }
    }
    props(dt);
    bits(dt);
    ring();
    // where on him his face is
    scene.fboxes = 0;
    auto box = [&](float x, float y, float w, float h) { scene.fbox[scene.fboxes++] = {x - w, x + w, y - h, y + h}; };
    const float edge = look_ == VOXEL ? .07f : .02f;
    if (face_ == TERMINAL) box(0, my_, .66f * fx_ + edge, .47f * fx_ + edge);
    else {
        for (int i = 0; i < 2; i++) {
            const Eye& e = eye_[i];
            const float t = .05f * fx_ * line_;
            box(e.x, e.y, e.w * (eyes_ == CROSS ? 1.12f : 1.02f) + t + edge, e.h * (eyes_ == NORMAL ? 1.0f : .55f) + (eyes_ == CROSS ? e.w * .7f : 0) + (eyes_ == NORMAL ? 0 : t) + edge);
            if (p.brow > .05f) box(e.x, e.y + e.h + (.115f + p.brow_y * .7f) * fx_, e.w * 1.05f + t + edge, e.w * fabsf(p.brow_a) + .06f * fx_ * line_ + .04f + edge);
        }
        const float mk = 1.28f * fx_, t = .024f * mk * line_ + edge;
        const float hi = most(p.smile, 0) * mk + t, lo = least(p.smile, 0) * mk - 2 * p.mo * mk - t;
        box(p.lx * .05f * fx_, my_ - .31f * fx_ + p.ly * .03f * fx_ + (hi + lo) / 2, p.mw * mk + t, (hi - lo) / 2);
        if (look_ == KAWAII) { box(-.60f, my_ - .20f, .13f, .09f); box(.60f, my_ - .20f, .13f, .09f); }
    }
    scene.finish();
}
