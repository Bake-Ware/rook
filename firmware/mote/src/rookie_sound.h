// Rookie's sounds: a small synthesizer, and for each of his looks a kit of instruments of its
// own, so that the same hammer rings in metal, bleeps in pixel and squeaks in kawaii.
//
// What he does calls for a cue at the moment it happens (Rookie3D::cue); play() turns it into
// notes in the kit of the look he wears; render() mixes them. No samples: everything is made of
// sines, squares, FM and noise as it plays. Plain C++; one task may play while another renders
// only if they share a lock.
#pragma once
#include <cstdint>
#include <string>

namespace cue {
enum Cue : uint8_t {
    SIGN,                                                  // the look's own little motif
    POKE, HELLO, SPIN, LAND, JUMP, YOYO, STRETCH, JUGGLE, NOD, START,
    PING, DOT, TICK, FLIP, HUH, SYL, SPARKLE, FANFARE, CLAP, BUZZ, SNORE_IN, SNORE_OUT,
    SCAN, ORBIT, PAGE, SCRATCH, CHECK, CROSS, TAP, DROP, LIFT,
    FUSE, PLUNGE, BANG, POP, SWING, SMASH, LAUNCH, SHOVE, CRANK, BOING, HOP, FWIP, LOCK, NOTE, HAMMER,
    ENTER, EXIT, THOOM, POOF, CUES
};
}

class RookieSound {
public:
    static const int RATE = 24000;
    bool begin(void* (*big)(size_t));                      // memory for the echo
    void look(const std::string& name);                    // the kit to play in
    void play(uint8_t cue, int p = 0);                     // p: which way, or which step
    void render(int16_t* out, int n);                      // mono; n a multiple of 16
    bool quiet() const { return idle_ > RATE * 3; }        // nothing heard for three seconds
    void hush();                                           // everything stops

private:
    enum Wave : uint8_t { SIN, TRI, SQR, PUL, SAW, NOI, FM };
    struct Ins { Wave wave; float dur, vol, atk, ratio, index, vib; };
    struct Kit {
        const char* name;
        Ins lead, click, thud, talk, slide;
        float key, click_f, thud_f, talk_f;                // hertz
        const int8_t* scale;                               // the steps of an octave, in semitones
        int steps;
        float hiss, bright;                                // its noises: how loud, how sharp
        float tone;                                        // hertz above which all of it is dulled
        int hold;                                          // samples held: an old machine's roughness
        float echo, feed, wet;                             // seconds, how much comes round again, how much is heard
        float gain;
    };
    struct Voice {
        Wave wave;
        bool on = false;
        int wait, left, atk_n, hold_n;
        float ph, inc, slide, mph, ratio, index, idx_mul, env, mul, vol, vib, vph;
        float cut, cut_mul, l1, l2, atk;
        uint32_t seed;
    };
    static const Kit KIT[];
    static const int VOICES = 20;
    Voice v_[VOICES];
    const Kit* k_ = nullptr;
    int kit_ = 0;
    int16_t* echo_ = nullptr;
    int echo_at_ = 0, idle_ = 1 << 30, held_ = 0;
    float dull_ = 0, held_v_ = 0, dc_ = 0;
    uint32_t seed_ = 77;

    float rnd() { seed_ = seed_ * 1664525u + 1013904223u; return (seed_ >> 8) / 16777216.0f; }
    float deg(int d) const;                                // a step of the kit's scale, in hertz
    Voice* get();
    void n(const Ins& i, float hz, float at = 0, float vol = 1, float dur = 0, float to = 0);
    void h(float cut, float to, float at, float dur, float vol, float atk = .002f);        // noise
    void lead(int d, float at = 0, float vol = 1, float dur = 0) { n(k_->lead, deg(d), at, vol, dur); }
    void click(float at = 0, float vol = 1, float pitch = 1);
    void thud(float at = 0, float vol = 1, float pitch = 1);
    void slide(float from, float to, float at, float dur, float vol = 1) { n(k_->slide, from, at, vol, dur, to); }
    bool own(uint8_t c, int p);                            // what a look does in a way all its own
};
