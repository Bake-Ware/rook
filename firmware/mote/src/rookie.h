// Rookie, the house agent's avatar, on a small screen: the hub site's pixel style, its frames
// baked by scripts/gen_rookie.js (rookie_frames.h), and the site's own pace of life: he bobs,
// blinks, looks about and now and then turns round, stretches or plays with his yo-yo.
//
// Not safe from two tasks at once: whoever owns the screen holds its lock around these.
#pragma once
#include <cstdint>
#include <string>
#include <vector>

class Adafruit_GFX;

class Rookie {
public:
    static const int COLS = 32, ROWS = 25;               // cells; a cell is scale x scale pixels
    static const uint32_t TICK_MS = 110;                 // a frame: about nine a second

    // The states he has frames for ("idle", "talking", "loading", ...), as the site names them.
    static std::vector<std::string> states();
    static std::vector<std::string> themes();

    bool set(const std::string& state);                  // false: no such state
    const std::string& state() const { return state_; }
    bool theme(const std::string& name);                 // false: no such theme
    std::string theme() const;

    // Move him on to the time now (ms). True when the frame he shows changed.
    bool tick(uint32_t now);
    // Draw the frame he is on, its top left at x, y, over the colour behind him (RGB565).
    void draw(Adafruit_GFX& g, int x, int y, int scale, uint16_t behind);

    std::string row() const;                             // the row of frames he is on ("idle-yoyo")
    int frame() const { return frame_; }                 // which of the baked frames is showing
    uint32_t drawn() const { return drawn_; }            // frames drawn since start
    uint32_t steps() const { return n_; }                // ticks since start

private:
    void pick();
    std::string state_ = "idle";
    int theme_ = 0;
    int row_ = 0, frame_ = 0;
    uint32_t n_ = 0, t0_ = 0, last_ = 0, drawn_ = 0;
    bool started_ = false;
    // idle's own life, as rookie.js runs it
    int act_ = -1;                                       // 0 turn, 1 yoyo, 2 stretch
    uint32_t act_t0_ = 0, next_act_ = 40, next_blink_ = 12, blink_until_ = 0, next_look_ = 10, look_until_ = 0;
    int look_ = 0;                                       // 0 ahead, 1 left, 2 right, 3 up
};
