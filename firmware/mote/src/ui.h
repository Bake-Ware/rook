// The mote's interface: the Rook remote's look (firmware-remote/src/ui.cpp, the bridge's and
// the gamepad's wide screen) on a colour screen. A status bar with the clock and pictures for
// Rook, Wi-Fi and the battery; the remote's four tabs, Devices, Assistant, Games and Settings,
// with its sliding highlight; Rookie on the Assistant tab; and a card for an update.
//
// It draws on any Adafruit_GFX, from what it was last told (Facts), and takes keys (Key) from
// whatever buttons a board has: today the BOOT button, a touch panel's gestures and taps, and
// the cap screen.key, later the Wiimote's buttons. It knows nothing of the board but whether
// its screen is round. Not safe from two tasks at once: the
// device holds its lock around every call.
#pragma once
#include <cstdint>
#include <string>
#include <vector>
#include "rookie.h"

class Adafruit_GFX;

namespace ui {

// What a button means here. A board's button layer turns its buttons into these.
enum Key : uint8_t { KEY_NEXT, KEY_PREV, KEY_UP, KEY_DOWN, KEY_OK, KEY_BACK };
bool key_of(const std::string& name, Key& out);          // "next", "prev", "up", "down", "ok", "back"
extern const char* const KEY_NAMES;                       // those, for a message

enum Link : uint8_t { LINK_OFF, LINK_CONNECTING, LINK_ON };

struct Part {
    std::string name, what;
    bool present = false;
};

// What the device knows, as the interface shows it.
struct Facts {
    std::string name, moniker, version, kind, hub, slot;
    bool trial = false;
    bool wifi = false, wifi_set = false;
    std::string ssid, ip;
    int rssi = 0;
    Link link = LINK_CONNECTING;
    std::string link_text = "starting";                  // the worker's own word for it
    bool battery = false, charging = false;
    float volts = 0;
    int percent = 0;
    int volume = -1;                                      // of the speaker, 0 to 100; -1: it has none
    std::string power;                                    // "charging", "fully-charged", "discharging"
    std::string update;                                   // "" when none: "receiving", "restarting", "failed"
    int update_percent = -1;
    std::vector<Part> parts;
    int rotation = 0, width = 0, height = 0;
    uint32_t heap = 0;
    bool clock_set = false;
};

class Ui {
public:
    static const int TABS = 4;
    static const char* const TAB_NAMES[TABS];             // Devices, Assistant, Games, Settings
    Rookie rookie;

    void facts(const Facts& f);
    // True once after ok on the Settings tab's Volume row: it is to be stepped.
    bool volume_asked() { bool a = volume_asked_; volume_asked_ = false; return a; }
    void key(Key k);
    // A touch let go where it was put down, at x, y of the picture: a tab in the strip opens it,
    // a row of a list is chosen (or, chosen already, is ok), anywhere else is ok.
    void tap(int x, int y);
    bool on_strip(int y) const { return y >= strip_y_ && y < strip_y_ + 24; }   // the row of tabs
    // Tetris, on the Games tab (ok, or a tap, starts it). While it is played it has the whole
    // screen and the keys: prev and next move the piece, up turns it, down drops it, ok holds
    // it (or goes on, paused; or starts again, over), back leaves the game.
    bool playing() const { return playing_; }
    // Keys of the game (tetris.h), each pressed and let go, times times; and leaving it.
    void play(uint16_t keys, int times = 1);
    void stop_game();
    // A round screen: everything is kept inside the circle the picture's square holds.
    void round(bool r) { round_ = r; dirty_ = true; }
    bool round() const { return round_; }
    void tab(int t);
    int tab() const { return tab_; }
    // Rookie's state: "auto" follows the link (the default), or one of Rookie::states() for
    // seconds (0: until the next call). False: no such state.
    bool mood(const std::string& state, uint32_t seconds, uint32_t now);
    std::string mood() const { return mood_.empty() ? "auto" : mood_; }

    // True when the picture would differ from the one last drawn.
    bool due(uint32_t now);
    void draw(Adafruit_GFX& g, uint32_t now);
    std::string shown() const;                            // what the screen says, as text

private:
    bool volume_asked_ = false;
    struct Row {
        std::string label, value;
    };
    std::vector<Row> settings() const;
    void span(int y, int h, int& l, int& r) const;
    int icons(Adafruit_GFX& g, int x, int y, uint32_t now);
    int icons_width() const;
    void bar_round(Adafruit_GFX& g, uint32_t now);
    void assistant_round(Adafruit_GFX& g, int y0);
    int rows_of(int tab) const;
    void follow(uint32_t now);
    void bar(Adafruit_GFX& g, uint32_t now);
    int strip(Adafruit_GFX& g);
    void assistant(Adafruit_GFX& g, int y0, uint32_t now);
    void devices(Adafruit_GFX& g, int y0, uint32_t now);
    void games(Adafruit_GFX& g, int y0);
    void settings_tab(Adafruit_GFX& g, int y0, uint32_t now);
    void card(Adafruit_GFX& g, int y0, uint32_t now);
    void highlight(Adafruit_GFX& g, int tab, int y0, int target, int h);
    std::string window(const std::string& s, int fit, uint32_t now);
    void slide(int& v, int to);
    std::string clock() const;

    Facts f_;
    int tab_ = 1;                                          // Assistant: where Rookie lives
    int sel_[TABS] = {0, 0, 0, 0}, first_[TABS] = {0, 0, 0, 0};
    int hl_y_ = -1, hl_tab_ = -1;                          // the row highlight, sliding
    int tab_x_ = -1, tab_w_ = 0;                           // the strip's highlight, sliding
    bool dirty_ = true, anim_ = false, blink_ = false;
    uint32_t drawn_at_ = 0, scroll_t0_ = 0;
    std::string clock_drawn_;
    std::string mood_;                                     // "" follows the link
    uint32_t mood_until_ = 0, happy_until_ = 0;
    Link link_was_ = LINK_CONNECTING;
    bool round_ = false;
    bool playing_ = false;
    uint32_t now_ = 0, best_ = 0, last_score_ = 0;          // now_: the time due() was last given
    int W_ = 0, H_ = 0, bottom_ = 0, strip_y_ = 0;          // the last picture's size and where its parts are
    int tab_l_[TABS] = {}, tab_r_[TABS] = {};               // each tab's place in the strip
    int list_y_ = 0, list_row_ = 0, list_rows_ = 0;         // the open list's rows, for a tap
};

}  // namespace ui
