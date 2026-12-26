// Rookie in three dimensions, for a round 466x466 screen: the rook of the hub site's own artwork
// come to life. One figure, posed by springs, that acts out each of the states the pixel Rookie
// has (rookie.h), in one of a dozen looks (three new, and the site's nine
// styles made round) and any of his themes.
//
// Plain C++ over r3d.h. Not safe from two tasks at once.
#pragma once
#include <string>
#include <vector>
#include "r3d.h"
#include "rookie_sound.h"

class Rookie3D : public r3::FacePainter {
public:
    bool begin();                                        // false: not enough memory
    bool ready() const { return ready_; }

    static std::vector<std::string> states();
    static std::vector<std::string> looks();             // vinyl, metal, ink; and the site's: pixel, voxel, ...
    static std::vector<std::string> themes();
    bool set(const std::string& state, int variant = -1);   // variant: which way he does it (-1: any)
    const char* state() const;
    int variant() const { return var_; }
    bool look(const std::string& name);
    const char* look() const;
    bool theme(const std::string& name);
    const char* theme() const;
    float elapsed() const { return t_; }                 // seconds in this state
    float power() const { return power_; }               // 0 to 1: how lit the glass should be (0: he is away)

    const char* shout() const;                            // an action word to letter over him now, or null

    // The light round the glass as a gauge, 0 to 1, for as long as it is asked for; shown is how much of it.
    void gauge(float value, float shown) { gauge_ = value; gauge_a_ = shown; }
    uint16_t text_color() const { return bright_ ? c_dark_ : c_white_; }   // to be read against what is behind him

    // What was to be heard in the last frame(), for a RookieSound to play.
    struct Heard { uint8_t cue; int8_t p; };
    int heard() const { return heard_n_; }
    const Heard& heard(int i) const { return heard_[i]; }

    // Move him on by dt seconds and lay the picture out; then take its bands from scene.
    void frame(float dt);
    r3::Scene scene;

    uint16_t at(float u, float v, uint16_t skin) override;

private:
    struct Pose {
        r3::V3 p;                                        // his foot, from where he stands
        float yaw = 0, pitch = 0, roll = 0, sq = 1;
        float lx = 0, ly = 0, open[2] = {1, 1}, big[2] = {1, 1};
        float brow = 0, brow_a = 0, brow_y = 0;          // how much of them, their slant, their height
        float mw = 0.10f, smile = 0.02f, mo = 0;
        r3::V3 hand[2];
        float hand_s = 1;
    };
    enum Eyes : uint8_t { NORMAL, HAPPY, CLOSED, CROSS };
    enum Face : uint8_t { EYES, TERMINAL };
    struct Bit { r3::V3 p, v; float life = 0, age = 0, r = 0; uint8_t kind = 0; uint16_t c = 0; };

    void build();
    void paint();                                        // materials and what is behind him
    void act(Pose& q, float dt);
    void props(float dt);
    void sounds(float dt);
    void say(uint8_t c, int p = 0) { if (heard_n_ < 8) heard_[heard_n_++] = {c, (int8_t)p}; }
    void bits(float dt);
    void ring();
    void orb();
    void wires();
    void spawn(const r3::V3& p, const r3::V3& v, float r, float life, uint8_t kind, uint16_t c);
    void put(const r3::Mesh& m, const r3::Mat& mat, const r3::V3& at, const r3::Rot& r = r3::Rot(), float s = 1, bool clip = false);
    void put3(const r3::Mesh& m, const r3::Mat& mat, const r3::V3& at, const r3::Rot& r, const r3::V3& s, bool clip = false);
    r3::V3 on(const r3::V3& p) const;                    // a point of his body, where it is now
    float rnd() { seed_ = r3::hash(seed_ + 0x9E37u); return (seed_ & 0xFFFF) / 65536.0f; }
    bool every(float period, float dt, float phase = 0) const;   // true once a period

    bool ready_ = false;
    int state_ = 0, look_ = 0, theme_ = 0, var_ = 0, after_ = 0;
    float t_ = 0, T_ = 0;
    Pose pose_, goal_;
    r3::V3 bend_, bendv_, last_p_;
    r3::Rot body_r_;
    Eyes eyes_ = NORMAL;
    Face face_ = EYES;
    float blink_at_ = 2, blink_ = 0, look_at_ = 1, glx_ = 0, gly_ = 0;
    int idle_ = -1;
    float idle_t_ = 0, idle_at_ = 5;
    float speak_ = 0, power_ = 1, cam_ = 0;
    uint32_t seed_ = 12345;
    static const int BITS = 60;
    Bit bit_[BITS];
    int bit_n_ = 0;
    Heard heard_[8];
    int heard_n_ = 0, syl_ = 0;
    float spoke_ = 0, gauge_ = 0, gauge_a_ = 0;
    bool bright_ = false;

    // the face, worked out once a frame
    struct Eye { float x, y, w, h, iw, ih; } eye_[2];
    float scale_ = 84, line_ = 1;
    float px_ = 0.012f, ipx_ = 84, ifx_ = 1, fx_ = 1, my_ = 0;
    uint16_t eye_c_[32], shine_ = 0, mouth_c_ = 0, tongue_c_ = 0, blush_ = 0, term_[4];
    uint32_t term_line_ = 0;

    enum { BODY, HAND, DARK, PAPER, ACC, RED, BLUE, GREEN, WOOD, STEEL, GOLD, MATS };
    r3::Mat mat_[MATS];
    r3::Mesh body_[5], ball_, vball_, lball_, vpawn_, cube_, slab_, lens_, band_, cone_, tube_, pawn_, key_, hammer_, rocket_, shackle_, lock_, plane_, cup_, keys_;
    uint16_t c_acc_ = 0, c_rim_ = 0, c_red_ = 0, c_green_ = 0, c_white_ = 0, c_dim_ = 0, c_smoke_ = 0, c_paper_ = 0, c_dark_ = 0;
};
