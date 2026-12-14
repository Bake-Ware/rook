#include "rookie.h"
#include <Adafruit_GFX.h>
#include <cstring>
#include <esp_random.h>
#include "rookie_frames.h"

namespace rd = rookie_data;

namespace {

const int N_ROWS = sizeof(rd::ROWS_BY_NAME) / sizeof(rd::ROWS_BY_NAME[0]);
const int N_THEMES = sizeof(rd::THEMES) / sizeof(rd::THEMES[0]);
const char* const ACTS[] = {"idle-turn", "idle-yoyo", "idle-stretch"};
const char* const LOOKS[] = {"idle", "idle-left", "idle-right", "idle-up"};

int row_of(const char* name) {
    for (int i = 0; i < N_ROWS; i++)
        if (strcmp(rd::ROWS_BY_NAME[i].name, name) == 0) return i;
    return -1;
}

uint32_t rnd(uint32_t n) { return esp_random() % n; }

// His shadow: black at 38 % over what is behind him.
uint16_t shade(uint16_t c) {
    int r = (c >> 11) & 31, g = (c >> 5) & 63, b = c & 31;
    return (uint16_t)(((r * 62 / 100) << 11) | ((g * 62 / 100) << 5) | (b * 62 / 100));
}

}  // namespace

std::vector<std::string> Rookie::states() {
    std::vector<std::string> out;
    for (auto& r : rd::ROWS_BY_NAME)
        if (strncmp(r.name, "idle-", 5) != 0) out.push_back(r.name);
    return out;
}

std::vector<std::string> Rookie::themes() {
    std::vector<std::string> out;
    for (auto& t : rd::THEMES) out.push_back(t.name);
    return out;
}

bool Rookie::set(const std::string& state) {
    if (state.compare(0, 5, "idle-") == 0 || row_of(state.c_str()) < 0) return false;
    if (state == state_) return true;
    state_ = state;
    t0_ = n_;
    act_ = -1;
    next_act_ = n_ + 25 + rnd(50);
    pick();
    return true;
}

bool Rookie::theme(const std::string& name) {
    for (int i = 0; i < N_THEMES; i++)
        if (name == rd::THEMES[i].name) { theme_ = i; return true; }
    return false;
}

std::string Rookie::theme() const { return rd::THEMES[theme_].name; }
std::string Rookie::row() const { return rd::ROWS_BY_NAME[row_].name; }

// Which row and frame the tick he is on shows.
void Rookie::pick() {
    const char* name = state_.c_str();
    uint32_t f = n_ - t0_;
    if (state_ == "idle") {
        f = n_;
        if (act_ >= 0) { name = ACTS[act_]; f = n_ - act_t0_; }
        else if (blink_until_ > n_) name = "idle-blink";
        else name = LOOKS[look_];
    }
    int r = row_of(name);
    if (r < 0) r = 0;
    row_ = r;
    frame_ = rd::ROWS_BY_NAME[r].frames[f % rd::ROWS_BY_NAME[r].count];
}

bool Rookie::tick(uint32_t now) {
    if (!started_) { started_ = true; last_ = now; pick(); return true; }
    if (now - last_ < TICK_MS) return false;
    last_ = now - last_ >= 4 * TICK_MS ? now : last_ + TICK_MS;      // not seen for a while: no catching up
    n_++;
    if (n_ >= next_blink_) { blink_until_ = n_ + 1; next_blink_ = n_ + 18 + rnd(30); }
    if (state_ == "idle") {
        if (act_ >= 0 && n_ - act_t0_ >= rd::ROWS_BY_NAME[row_of(ACTS[act_])].count) { act_ = -1; next_act_ = n_ + 25 + rnd(50); }
        if (act_ < 0 && n_ >= next_act_) { act_ = (int)rnd(3); act_t0_ = n_; }
        if (act_ < 0 && n_ >= next_look_) {
            static const int WHERE[] = {0, 1, 2, 3, 0};
            look_ = WHERE[rnd(5)];
            look_until_ = n_ + 5;
            next_look_ = n_ + 14 + rnd(20);
        }
    }
    if (n_ > look_until_) look_ = 0;
    int was = frame_;
    pick();
    return frame_ != was;
}

void Rookie::draw(Adafruit_GFX& g, int x, int y, int scale, uint16_t behind) {
    const uint8_t* cells = rd::FRAMES[frame_];
    const uint16_t* colors = rd::THEMES[theme_].color;
    uint16_t shadow = shade(behind);
    for (int cy = 0; cy < ROWS; cy++) {
        const uint8_t* row = cells + cy * COLS;
        for (int cx = 0; cx < COLS;) {                    // runs of one colour, a rectangle each
            uint8_t v = row[cx];
            int end = cx + 1;
            while (end < COLS && row[end] == v) end++;
            if (v) g.fillRect(x + cx * scale, y + cy * scale, (end - cx) * scale, scale,
                              v == 1 ? shadow : colors[v - rd::FIRST_COLOR]);
            cx = end;
        }
    }
    drawn_++;
}
