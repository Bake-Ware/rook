#include "ui.h"
#include <Adafruit_GFX.h>
#include "tetris.h"
#include <algorithm>
#include <cstdio>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <time.h>

namespace ui {

namespace {

constexpr uint16_t C(uint32_t rgb) {
    return (uint16_t)(((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb >> 3) & 0x001F));
}
// Rook's own colours (the site's, and Rookie's "rook" theme).
constexpr uint16_t BG = C(0x0F0E17), INK = C(0xECE8F6), DIM = C(0x8F88A8), PANEL = C(0x2A2238),
                   AMBER = C(0xF2B84B), GREEN = C(0x6FCF97), RED = C(0xEF5E6A),
                   DARK_GREEN = C(0x2F7A52), DARK_AMBER = C(0xC8902E), DARK_RED = C(0xC0303C);

const int MX = 4, MY = 6;                       // the panel's corners are rounded
const int BAR_H = 22, STRIP_Y = MY + BAR_H + 6, STRIP_H = 22;
// On a round screen (233 across, the 1.32" AMOLED's picture): the clock in a pill at the top,
// the rook, Wi-Fi and battery in one at the bottom, the strip under the clock, the body between.
const int R_TOP_Y = 14, R_PILL_H = 20, R_STRIP_Y = 40, R_FOOT = 37;

// The remote's 8x8 pictures (firmware-remote/src/ui.cpp), drawn here two pixels a dot.
const uint8_t IC_TV[] = {0x7E, 0x81, 0x81, 0x81, 0x81, 0x7E, 0x18, 0x3C};
const uint8_t IC_GAME[] = {0x00, 0x7E, 0xFF, 0xDB, 0xFF, 0xE7, 0xC3, 0x00};
const uint8_t IC_CHAT[] = {0x7E, 0x81, 0x81, 0x81, 0x7E, 0x30, 0x20, 0x00};
const uint8_t IC_GEAR[] = {0x18, 0x7E, 0x66, 0xC3, 0xC3, 0x66, 0x7E, 0x18};
const uint8_t IC_X[] = {0x00, 0x42, 0x24, 0x18, 0x18, 0x24, 0x42, 0x00};
const uint8_t IC_DOT[] = {0x00, 0x3C, 0x7E, 0x7E, 0x7E, 0x7E, 0x3C, 0x00};
const uint8_t IC_RING[] = {0x00, 0x3C, 0x42, 0x42, 0x42, 0x42, 0x3C, 0x00};
const uint8_t IC_ROOK[] = {0xDB, 0xFF, 0x7E, 0x3C, 0x3C, 0x3C, 0x7E, 0xFF};
const uint8_t IC_ROOK_X[] = {0x5B, 0xBF, 0x5E, 0x2C, 0x34, 0x38, 0x7C, 0xFE};   // struck through: no hub
const uint8_t IC_BOLT[] = {0x0C, 0x18, 0x30, 0x7E, 0x0C, 0x18, 0x30, 0x20};     // on power
const uint8_t* const TAB_ICONS[Ui::TABS] = {IC_TV, IC_CHAT, IC_GAME, IC_GEAR};

void pic(Adafruit_GFX& g, int x, int y, const uint8_t* bits, int scale, uint16_t color) {
    for (int r = 0; r < 8; r++)
        for (int c = 0; c < 8; c++)
            if (bits[r] & (0x80 >> c)) g.fillRect(x + c * scale, y + r * scale, scale, scale, color);
}

void text(Adafruit_GFX& g, const std::string& s, int x, int y, int size, uint16_t color) {
    g.setTextSize(size);
    g.setTextColor(color);
    g.setCursor(x, y);
    g.print(s.c_str());
}

void centred(Adafruit_GFX& g, const std::string& s, int x, int w, int y, int size, uint16_t color) {
    text(g, s, x + std::max(0, (w - (int)s.size() * 6 * size + size) / 2), y, size, color);
}

// Lines of at most cols characters: broken at a space, or after - or _, else mid-word (the remote's).
std::vector<std::string> wrap(const std::string& t, int cols, size_t maxlines) {
    std::vector<std::string> out;
    std::string para = t;
    while (!para.empty() && out.size() < maxlines) {
        if ((int)para.size() <= cols) { out.push_back(para); break; }
        int cut = cols, skip = 0;
        for (int k = cols; k > 1; k--) {
            if (para[k] == ' ') { cut = k; skip = 1; break; }
            if (para[k - 1] == '-' || para[k - 1] == '_') { cut = k; break; }
        }
        out.push_back(para.substr(0, cut));
        para.erase(0, cut + skip);
    }
    return out;
}

int bars_of(int rssi) { return rssi >= -55 ? 4 : rssi >= -67 ? 3 : rssi >= -75 ? 2 : rssi >= -85 ? 1 : 0; }

}  // namespace

const char* const Ui::TAB_NAMES[Ui::TABS] = {"Devices", "Assistant", "Games", "Settings"};
const char* const KEY_NAMES = "next, prev, up, down, ok, back";

bool key_of(const std::string& name, Key& out) {
    static const char* const NAMES[] = {"next", "prev", "up", "down", "ok", "back"};
    for (int i = 0; i < 6; i++)
        if (name == NAMES[i]) { out = (Key)i; return true; }
    return false;
}

void Ui::facts(const Facts& f) {
    bool same = f.name == f_.name && f.moniker == f_.moniker && f.trial == f_.trial && f.wifi == f_.wifi &&
                f.wifi_set == f_.wifi_set && f.ssid == f_.ssid && f.ip == f_.ip && f.rssi == f_.rssi &&
                f.link == f_.link && f.link_text == f_.link_text && f.battery == f_.battery &&
                f.charging == f_.charging && (int)(f.volts * 100) == (int)(f_.volts * 100) &&
                f.volume == f_.volume && f.percent == f_.percent && f.power == f_.power && f.update == f_.update &&
                f.update_percent == f_.update_percent && f.hub == f_.hub && f.heap / 4096 == f_.heap / 4096 &&
                f.rotation == f_.rotation && f.parts.size() == f_.parts.size() && f.clock_set == f_.clock_set;
    for (size_t i = 0; same && i < f.parts.size(); i++) same = f.parts[i].present == f_.parts[i].present;
    f_ = f;
    if (!same) dirty_ = true;
}

void Ui::tab(int t) {
    tab_ = ((t % TABS) + TABS) % TABS;
    scroll_t0_ = drawn_at_;
    dirty_ = true;
}

int Ui::rows_of(int t) const {
    if (t == 0) return (int)f_.parts.size();
    if (t == 3) return (int)settings().size();
    return 0;
}

void Ui::play(uint16_t keys, int times) {
    if (!playing_) return;
    for (int i = 0; i < times; i++) {         // pressed, then let go, at the same moment
        tetris::tick(now_, keys);
        tetris::tick(now_, 0);
    }
    dirty_ = true;
}

void Ui::stop_game() {
    if (!playing_) return;
    playing_ = false;
    last_score_ = tetris::score();
    best_ = std::max(best_, last_score_);
    dirty_ = true;
}

void Ui::key(Key k) {
    if (playing_) {
        switch (k) {
            case KEY_PREV: play(tetris::LEFT); break;
            case KEY_NEXT: play(tetris::RIGHT); break;
            case KEY_UP: play(tetris::ROTATE); break;
            case KEY_DOWN: play(tetris::DROP); break;
            case KEY_OK: play(tetris::paused() ? tetris::PAUSE : tetris::over() ? tetris::DROP : tetris::HOLD); break;
            case KEY_BACK: stop_game(); break;
        }
        return;
    }
    if (k == KEY_OK && tab_ == 2 && f_.update.empty()) {
        tetris::start(now_);
        playing_ = true;
        dirty_ = true;
        return;
    }
    int n = rows_of(tab_);
    switch (k) {
        case KEY_NEXT: tab(tab_ + 1); break;
        case KEY_PREV: tab(tab_ - 1); break;
        case KEY_UP: if (n) sel_[tab_] = (sel_[tab_] + n - 1) % n; break;
        case KEY_DOWN: if (n) sel_[tab_] = (sel_[tab_] + 1) % n; break;
        case KEY_OK:                              // only the volume has anything to change here
            if (tab_ == 3 && n && settings()[sel_[3] % n].label == "Volume") volume_asked_ = true;
            break;
        case KEY_BACK: tab(1); break;
    }
    scroll_t0_ = drawn_at_;
    dirty_ = true;
}

void Ui::tap(int x, int y) {
    if (playing_) {                           // left of the well, right of it, or on it: turn
        tetris::Well w = tetris::well();
        if (tetris::over()) play(tetris::DROP);
        else if (tetris::paused()) play(tetris::PAUSE);
        else if (x < w.x) play(tetris::LEFT);
        else if (x >= w.x + w.w) play(tetris::RIGHT);
        else play(tetris::ROTATE);
        (void)y;
        return;
    }
    if (y >= strip_y_ && y < strip_y_ + STRIP_H) {
        for (int i = 0; i < TABS; i++)
            if (x >= tab_l_[i] && x < tab_r_[i]) { tab(i); return; }
        return;
    }
    int n = rows_of(tab_);
    if (n && list_row_ && y >= list_y_ && y < list_y_ + list_rows_ * list_row_) {
        int row = first_[tab_] + (y - list_y_) / list_row_;
        if (row < n && row != sel_[tab_]) {
            sel_[tab_] = row;
            scroll_t0_ = drawn_at_;
            dirty_ = true;
            return;
        }
    }
    key(KEY_OK);
}

// Where a band of rows (y to y + h) may be drawn, from l to r: the whole width less the margins
// on a rectangle; on a round screen the circle's chord at the band's edge further from the
// middle, less the margin, so the band's corners stay on the glass.
void Ui::span(int y, int h, int& l, int& r) const {
    if (!round_) { l = MX; r = W_ - MX; return; }
    float c = W_ / 2.0f, R = c - 1, m = H_ / 2.0f;
    float dy = std::max(std::fabs(y - m), std::fabs(y + h - m));
    float half = dy >= R ? 0 : std::sqrt(R * R - dy * dy);
    l = (int)std::ceil(c - half) + MX;
    r = std::max(l, (int)(c + half) - MX);
}

bool Ui::mood(const std::string& state, uint32_t seconds, uint32_t now) {
    if (state == "auto" || state.empty()) {
        mood_.clear();
    } else {
        bool known = false;
        for (auto& s : Rookie::states()) known = known || s == state;
        if (!known) return false;
        mood_ = state;
        mood_until_ = seconds ? (now + seconds * 1000) | 1 : 0;
    }
    dirty_ = true;
    return true;
}

// Rookie shows how the mote is: asleep with no Wi-Fi, busy while it reaches its hub, glad for
// a moment when it does, then himself.
void Ui::follow(uint32_t now) {
    if (!mood_.empty() && mood_until_ && (int32_t)(now - mood_until_) >= 0) { mood_.clear(); dirty_ = true; }
    if (f_.link == LINK_ON && link_was_ != LINK_ON) happy_until_ = (now + 2500) | 1;
    link_was_ = f_.link;
    if (happy_until_ && (int32_t)(now - happy_until_) >= 0) happy_until_ = 0;
    const char* s;
    if (!mood_.empty()) s = mood_.c_str();
    else if (f_.update == "receiving") s = "downloading";
    else if (f_.update == "restarting") s = "deploying";
    else if (f_.update == "failed") s = "error";
    else if (!f_.wifi) s = "sleeping";
    else if (f_.link == LINK_ON) s = happy_until_ ? "happy" : "idle";
    else if (f_.link == LINK_CONNECTING) s = f_.link_text == "waiting for approval" ? "waiting" : "loading";
    else s = "confused";
    if (rookie.state() != s) { rookie.set(s); dirty_ = true; }
}

std::string Ui::clock() const {
    time_t t = time(nullptr);
    if (t <= 1700000000) return "";
    struct tm tm;
    localtime_r(&t, &tm);
    char b[8];
    int h = tm.tm_hour % 12;
    snprintf(b, sizeof b, "%d:%02d", h ? h : 12, tm.tm_min);
    return b;
}

bool Ui::due(uint32_t now) {
    now_ = now;
    follow(now);
    if (playing_ && f_.update.empty() && tetris::tick(now, 0)) dirty_ = true;
    bool rookie_on = tab_ == 1 || !f_.update.empty();
    if (rookie_on && rookie.tick(now)) dirty_ = true;
    if (anim_ && now - drawn_at_ >= 40) dirty_ = true;
    if (blink_ && now / 500 != drawn_at_ / 500) dirty_ = true;
    if (clock() != clock_drawn_) dirty_ = true;
    return dirty_;
}

void Ui::slide(int& v, int to) {
    if (v == to) return;
    int step = (to - v) / 2;
    v += step ? step : (to > v ? 1 : -1);
    anim_ = true;
}

// fit characters of s: the start, and when s is longer a window that walks along it, resting
// a moment at each end (the remote's).
std::string Ui::window(const std::string& s, int fit, uint32_t now) {
    int over = (int)s.size() - fit;
    if (over <= 0 || fit <= 0) return s.substr(0, std::max(0, fit));
    anim_ = true;
    int p = (int)((now - scroll_t0_) / 280) % (over + 10);
    return s.substr(p < 5 ? 0 : std::min(p - 5, over), fit);
}

// The bar: the time (the Wi-Fi network until the clock is set), and at the right a rook for
// the hub (steady: linked; blinking: on its way; struck through: not there), the Wi-Fi's
// strength in four bars, a bolt when on power, and the battery, filled as far as it is charged.
void Ui::bar(Adafruit_GFX& g, uint32_t now) {
    int W = g.width(), x0 = MX, w = W - 2 * MX, y = MY;
    g.fillRoundRect(x0, y, w, BAR_H, 5, INK);
    int x = icons(g, x0 + w - 6, y, now);
    clock_drawn_ = clock();
    int room = x - (x0 + 6);
    if (!clock_drawn_.empty() && (int)clock_drawn_.size() * 12 <= room) {
        text(g, clock_drawn_, x0 + 6, y + 4, 2, BG);
    } else {
        std::string name = f_.wifi ? f_.ssid : f_.wifi_set ? "no Wi-Fi" : "set up Wi-Fi";
        text(g, window(name, room / 6, now), x0 + 6, y + 7, 1, BG);
    }
}

int Ui::icons_width() const { return (f_.battery ? 28 + (f_.charging ? 14 : 0) : 0) + 21 + 20; }

// The bar's pictures, right to left from x, on an INK band from y: the battery, the bolt, the
// Wi-Fi's bars and the rook. Answers where they end on the left.
int Ui::icons(Adafruit_GFX& g, int x, int y, uint32_t now) {
    if (f_.battery) {
        g.drawRoundRect(x - 24, y + 5, 22, 12, 2, BG);
        g.fillRect(x - 2, y + 8, 2, 6, BG);
        int fill = std::max(1, 18 * std::min(100, std::max(0, f_.percent)) / 100);
        g.fillRect(x - 22, y + 7, fill, 8, f_.percent > 30 ? DARK_GREEN : f_.percent > 15 ? DARK_AMBER : DARK_RED);
        x -= 28;
        if (f_.charging) {
            pic(g, x - 14, y + 3, IC_BOLT, 2, DARK_AMBER);
            x -= 14;
        }
    }
    int level = f_.wifi ? bars_of(f_.rssi) : 0;
    for (int b = 0; b < 4; b++) {
        int h = 4 + b * 4;
        if (b < level) g.fillRect(x - 16 + b * 4, y + 19 - h, 3, h, BG);
        else g.fillRect(x - 16 + b * 4, y + 17, 3, 2, f_.wifi ? DIM : BG);
    }
    if (!f_.wifi) pic(g, x - 17, y + 3, IC_X, 1, DARK_RED);
    x -= 21;
    blink_ = f_.link == LINK_CONNECTING;
    if (f_.link == LINK_ON) pic(g, x - 16, y + 3, IC_ROOK, 2, BG);
    else if (f_.link == LINK_OFF) pic(g, x - 16, y + 3, IC_ROOK_X, 2, DARK_RED);
    else if ((now / 500) & 1) pic(g, x - 16, y + 3, IC_ROOK, 2, BG);
    return x - 20;
}

// The bar on a round screen, in two pills: the time (or the Wi-Fi network) at the top, the
// pictures at the bottom, each as wide as the circle lets it be there.
void Ui::bar_round(Adafruit_GFX& g, uint32_t now) {
    int l, r;
    span(R_TOP_Y, R_PILL_H, l, r);
    g.fillRoundRect(l, R_TOP_Y, r - l, R_PILL_H, 8, INK);
    clock_drawn_ = clock();
    if (!clock_drawn_.empty() && (int)clock_drawn_.size() * 12 + 8 <= r - l) {
        centred(g, clock_drawn_, l, r - l, R_TOP_Y + 3, 2, BG);
    } else {
        std::string name = f_.wifi ? f_.ssid : f_.wifi_set ? "no Wi-Fi" : "set up Wi-Fi";
        centred(g, window(name, (r - l - 12) / 6, now), l, r - l, R_TOP_Y + 6, 1, BG);
    }
    int y = H_ - R_FOOT;
    span(y, BAR_H, l, r);
    int w = std::min(icons_width() + 16, r - l);
    int x = (W_ - w) / 2;
    g.fillRoundRect(x, y, w, BAR_H, 8, INK);
    icons(g, x + (w + icons_width()) / 2, y, now);
}

// The strip of tabs: the open one has its picture and its name, the others their picture.
// The highlight slides between them. Answers where the body starts.
int Ui::strip(Adafruit_GFX& g) {
    int y = strip_y_ = round_ ? R_STRIP_Y : STRIP_Y, l, r;
    span(y, STRIP_H, l, r);
    int w[TABS], x[TABS], used = 0;
    for (int i = 0; i < TABS; i++) {
        w[i] = 24 + (i == tab_ ? 5 + (int)strlen(TAB_NAMES[i]) * 6 : 0);
        used += w[i];
    }
    int room = r - l, gap = std::max(0, (room - used) / (TABS - 1));
    int cx = l + std::max(0, (room - used - gap * (TABS - 1)) / 2);
    for (int i = 0; i < TABS; i++) {
        x[i] = cx;
        tab_l_[i] = cx - gap / 2;
        tab_r_[i] = cx + w[i] + (gap + 1) / 2;
        cx += w[i] + gap;
    }
    if (tab_x_ < 0) { tab_x_ = x[tab_]; tab_w_ = w[tab_]; }
    slide(tab_x_, x[tab_]);
    slide(tab_w_, w[tab_]);
    g.fillRoundRect(tab_x_, y, tab_w_, STRIP_H, 5, AMBER);
    auto over = [&](int px) { return px >= tab_x_ && px < tab_x_ + tab_w_; };
    for (int i = 0; i < TABS; i++) {
        pic(g, x[i] + 4, y + 3, TAB_ICONS[i], 2, over(x[i] + 12) ? BG : INK);
        if (i == tab_) text(g, TAB_NAMES[i], x[i] + 24, y + 7, 1, over(x[i] + 26) && over(x[i] + w[i] - 4) ? BG : INK);
    }
    g.drawFastHLine(l, y + STRIP_H + 3, room, PANEL);
    return y + STRIP_H + 8;
}

// A list's highlight: a bar that slides to the row chosen.
void Ui::highlight(Adafruit_GFX& g, int tab, int y0, int target, int h) {
    (void)y0;
    if (hl_tab_ != tab || hl_y_ < 0) { hl_tab_ = tab; hl_y_ = target; }
    slide(hl_y_, target);
    int l, r;
    span(hl_y_, h, l, r);
    g.fillRoundRect(l, hl_y_, r - l - 5, h, 4, INK);
}

// Assistant: Rookie, as large as fits; under him (beside him on a wide screen) the name the
// hub gave this mote, in a frame, and what its link is doing.
void Ui::assistant(Adafruit_GFX& g, int y0, uint32_t now) {
    (void)now;
    if (round_) { assistant_round(g, y0); return; }
    int W = g.width(), H = g.height(), bottom = H - MY;
    bool wide = W > H;
    int scale = wide ? std::max(1, (bottom - y0) / Rookie::ROWS)
                     : std::max(1, std::min((W - 2 * MX) / Rookie::COLS, (bottom - y0 - 100) / Rookie::ROWS));
    int rw = Rookie::COLS * scale, rh = Rookie::ROWS * scale;
    int rx = wide ? MX : (W - rw) / 2;
    rookie.draw(g, rx, y0, scale, BG);
    int tx = wide ? MX + rw + 6 : MX, tw = W - MX - tx, ty = wide ? y0 + 2 : y0 + rh + 6;
    std::string who = f_.moniker.empty() ? f_.name : f_.moniker;
    int cols = std::max(1, (tw - 10) / 12);
    auto ls = wrap(who, cols, 2);
    int fh = (int)ls.size() * 18 + 10;
    g.drawRoundRect(tx, ty, tw, fh, 6, DIM);
    for (size_t i = 0; i < ls.size(); i++) centred(g, ls[i], tx, tw, ty + 6 + (int)i * 18, 2, INK);
    ty += fh + 8;
    uint16_t c = f_.link == LINK_ON ? GREEN : f_.link == LINK_CONNECTING ? AMBER : RED;
    std::string state = !f_.wifi ? (f_.wifi_set ? "no Wi-Fi" : "set up Wi-Fi") : f_.link_text;
    if (!f_.wifi) c = RED;
    if ((int)state.size() * 12 <= tw) {
        centred(g, state, tx, tw, ty, 2, c);
        ty += 22;
    } else {
        for (auto& l : wrap(state, tw / 6, 3)) {
            centred(g, l, tx, tw, ty, 1, c);
            ty += 10;
        }
        ty += 4;
    }
    if (ty + 8 <= bottom) centred(g, "v" + f_.version + (f_.trial ? " trial" : ""), tx, tw, ty, 1, DIM);
}

// Assistant on a round screen: Rookie in the middle, under him the name in a frame (as large
// as the circle lets it be there) and the link's state; the version when there is room.
void Ui::assistant_round(Adafruit_GFX& g, int y0) {
    int l, r;
    int scale = std::max(1, std::min(3, (bottom_ - y0 - 40) / Rookie::ROWS));
    int rw = Rookie::COLS * scale, rh = Rookie::ROWS * scale;
    rookie.draw(g, (W_ - rw) / 2, y0, scale, BG);
    int y = y0 + rh + 4;
    std::string who = f_.moniker.empty() ? f_.name : f_.moniker;
    span(y, 24, l, r);
    int sz = (int)who.size() * 12 + 12 <= r - l ? 2 : 1;
    int fh = 8 * sz + 8, fw = std::min(r - l, (int)who.size() * 6 * sz + 12);
    g.drawRoundRect((W_ - fw) / 2, y, fw, fh, 6, DIM);
    centred(g, who.substr(0, (fw - 8) / (6 * sz)), (W_ - fw) / 2, fw, y + 4, sz, INK);
    y += fh + 4;
    uint16_t c = f_.link == LINK_ON ? GREEN : f_.link == LINK_CONNECTING ? AMBER : RED;
    std::string state = !f_.wifi ? (f_.wifi_set ? "no Wi-Fi" : "set up Wi-Fi") : f_.link_text;
    if (!f_.wifi) c = RED;
    span(y, 16, l, r);
    if ((int)state.size() * 12 <= r - l && y + 16 <= bottom_) {
        centred(g, state, l, r - l, y, 2, c);
        y += 20;
    } else {
        centred(g, window(state, (r - l) / 6, drawn_at_), l, r - l, y, 1, c);
        y += 12;
    }
    span(y, 8, l, r);
    if (y + 8 <= bottom_) centred(g, "v" + f_.version + (f_.trial ? " trial" : ""), l, r - l, y, 1, DIM);
}

// Devices: the parts this board's profile knows on its bus, each there (a green dot) or not (a
// ring, its name dim).
// What the mote controls comes with its buttons.
void Ui::devices(Adafruit_GFX& g, int y0, uint32_t now) {
    const int ROW = 36;
    int bottom = bottom_, n = (int)f_.parts.size(), L, R;
    int rows = std::max(1, (bottom - y0) / ROW);
    int& sel = sel_[0];
    int& first = first_[0];
    if (sel >= n) sel = 0;
    if (sel < first) first = sel;
    if (sel >= first + rows) first = sel - rows + 1;
    list_y_ = y0, list_row_ = ROW, list_rows_ = rows;
    if (n) highlight(g, 0, y0, y0 + (sel - first) * ROW, ROW - 2);
    for (int r = 0; r < rows && first + r < n; r++) {
        const Part& p = f_.parts[first + r];
        int y = y0 + r * ROW;
        span(y, ROW - 2, L, R);
        bool on = first + r == sel && std::abs(hl_y_ - y) < ROW / 2;
        uint16_t ink = on ? BG : p.present ? INK : DIM;
        pic(g, L + 6, y + 9, p.present ? IC_DOT : IC_RING, 2, on ? BG : p.present ? GREEN : DIM);
        text(g, p.name.substr(0, (R - L - 32) / 12), L + 28, y + 3, 2, ink);
        int fit = (R - L - 36) / 6;
        const std::string& what = p.what;
        text(g, first + r == sel ? window(what, fit, now) : what.substr(0, fit), L + 28, y + 22, 1, on ? BG : DIM);
    }
    int y = y0 + std::min(rows, n) * ROW + 6;
    span(y, 28, L, R);
    if (y + 28 <= bottom)
        for (auto& l : wrap(round_ ? "Nothing to control yet." : "Nothing to control yet: that comes with the buttons.",
                            (R - L) / 6, 3)) {
            centred(g, l, L, R - L, y, 1, DIM);
            y += 10;
        }
}

void Ui::games(Adafruit_GFX& g, int y0) {
    int W = g.width(), bottom = bottom_, L, R;
    span(y0, bottom - y0, L, R);
    int w = R - L;
    int y = y0 + std::max(0, (bottom - y0 - 110) / 2);
    if (bottom - y0 >= 110) {
        pic(g, (W - 48) / 2, y, IC_GAME, 6, PANEL);
        y += 58;
    }
    centred(g, "Tetris", L, w, y, 2, INK);
    y += 22;
    centred(g, "ok or tap: play", L, w, y, 1, AMBER);
    y += 12;
    if (best_) {
        char b[40];
        snprintf(b, sizeof b, "last %lu  best %lu", (unsigned long)last_score_, (unsigned long)best_);
        centred(g, b, L, w, y, 1, DIM);
    }
}

std::vector<Ui::Row> Ui::settings() const {
    char b[40];
    std::vector<Row> r;
    r.push_back({"Name", f_.name});
    r.push_back({"Moniker", f_.moniker.empty() ? "-" : f_.moniker});
    r.push_back({"Rook", f_.link_text});
    r.push_back({"Hub", f_.hub.empty() ? "none set" : f_.hub});
    r.push_back({"Wi-Fi", f_.wifi ? f_.ssid : f_.wifi_set ? "not joined" : "none set"});
    r.push_back({"IP", f_.wifi ? f_.ip : "-"});
    snprintf(b, sizeof b, "%d dBm", f_.rssi);
    r.push_back({"Signal", f_.wifi ? b : "-"});
    if (f_.battery) {
        snprintf(b, sizeof b, "%.2f V %d%%", f_.volts, f_.percent);
        r.push_back({"Battery", b});
        r.push_back({"Power", f_.power});
    }
    if (f_.volume >= 0) r.push_back({"Volume", f_.volume ? std::to_string(f_.volume) + " (tap: +20)" : "muted (tap: on)"});
    r.push_back({"Version", f_.version + (f_.trial ? " trial" : "")});
    r.push_back({"Kind", f_.kind});
    r.push_back({"Slot", f_.slot});
    if (!f_.update.empty()) r.push_back({"Update", f_.update});
    snprintf(b, sizeof b, "%dx%d turn %d", f_.width, f_.height, f_.rotation);
    r.push_back({"Screen", b});
    r.push_back({"Rookie", rookie.theme() + ", " + rookie.state()});
    snprintf(b, sizeof b, "%u K free", (unsigned)(f_.heap / 1024));
    r.push_back({"Memory", b});
    return r;
}

// Settings: what the mote is and how it is doing, a row each; the chosen row's value walks
// along when it is too long for the line.
void Ui::settings_tab(Adafruit_GFX& g, int y0, uint32_t now) {
    const int ROW = 18;
    auto all = settings();
    int bottom = bottom_, n = (int)all.size(), L, R;
    int rows = std::max(1, (bottom - y0) / ROW);
    int& sel = sel_[3];
    int& first = first_[3];
    if (sel >= n) sel = 0;
    if (sel < first) first = sel;
    if (sel >= first + rows) first = sel - rows + 1;
    first = std::max(0, std::min(first, n - rows));
    list_y_ = y0, list_row_ = ROW, list_rows_ = rows;
    highlight(g, 3, y0, y0 + (sel - first) * ROW, ROW - 1);
    int tall = rows * ROW, bar_x;                 // the page's place, down the right edge
    span(y0, tall, L, R);
    bar_x = R - 3;
    for (int r = 0; r < rows && first + r < n; r++) {
        const Row& row = all[first + r];
        int y = y0 + r * ROW;
        span(y, ROW - 1, L, R);
        int right = std::min(R - 10, bar_x - 6), cols = (right - L - 5) / 6;
        bool on = first + r == sel && std::abs(hl_y_ - y) < ROW / 2;
        text(g, row.label, L + 5, y + 5, 1, on ? BG : DIM);
        int fit = cols - (int)row.label.size();
        std::string v = first + r == sel ? window(row.value, fit, now) : row.value.substr(0, fit);
        text(g, v, right - (int)v.size() * 6, y + 5, 1, on ? BG : INK);
    }
    if (n > rows) {
        int h = std::max(6, tall * rows / n);
        g.fillRect(bar_x, y0 + (tall - h) * first / (n - rows), 2, h, DIM);
    }
}

// An update takes the body, on whichever tab: its name between rules, how far along, a bar.
void Ui::card(Adafruit_GFX& g, int y0, uint32_t now) {
    int W = g.width(), bottom = bottom_, y = y0, L, R;
    span(y0, bottom - y0, L, R);
    int w = R - L;
    if (bottom - y0 >= 200) {
        int scale = 3;
        rookie.draw(g, (W - Rookie::COLS * scale) / 2, y, scale, BG);
        y += Rookie::ROWS * scale + 8;
    }
    int side = (w - 6 * 6) / 2 - 8;
    centred(g, "UPDATE", L, w, y, 1, INK);
    g.drawFastHLine(L, y + 3, side, DIM);
    g.drawFastHLine(W - L - side, y + 3, side, DIM);
    y += 16;
    char pct[8];
    snprintf(pct, sizeof pct, "%d%%", std::max(0, f_.update_percent));
    std::string body = f_.update == "receiving" ? pct : f_.update;
    centred(g, body, L, w, y, (int)body.size() * 18 <= w ? 3 : 2, f_.update == "failed" ? RED : INK);
    y += 32;
    g.drawRoundRect(L, y, w, 12, 5, INK);
    if (f_.update == "receiving") {
        int fill = (w - 8) * std::min(100, std::max(0, f_.update_percent)) / 100;
        if (fill > 2) g.fillRoundRect(L + 4, y + 3, fill, 6, 2, AMBER);
    } else if (f_.update != "failed") {           // a block going back and forth
        int run = w - 8 - 30, p = (int)(now / 25) % (2 * run);
        g.fillRoundRect(L + 4 + (p < run ? p : 2 * run - p), y + 3, 30, 6, 2, AMBER);
        anim_ = true;
    }
}

void Ui::draw(Adafruit_GFX& g, uint32_t now) {
    anim_ = false;
    W_ = g.width(), H_ = g.height();
    bottom_ = round_ ? H_ - R_FOOT - 6 : H_ - MY;
    list_row_ = 0;
    g.fillScreen(BG);
    g.setTextWrap(false);
    if (playing_ && f_.update.empty()) {      // the game has the whole screen
        tetris::draw(g, round_, BG);
        clock_drawn_ = clock();               // no clock on it: a new minute is not a new picture
        blink_ = false;
        dirty_ = false;
        drawn_at_ = now;
        return;
    }
    if (round_) bar_round(g, now);
    else bar(g, now);
    int y0 = strip(g);
    if (!f_.update.empty()) card(g, y0, now);
    else if (tab_ == 0) devices(g, y0, now);
    else if (tab_ == 1) assistant(g, y0, now);
    else if (tab_ == 2) games(g, y0);
    else settings_tab(g, y0, now);
    dirty_ = false;
    drawn_at_ = now;
}

std::string Ui::shown() const {
    std::string s = clock();
    if (!s.empty()) s += " | ";
    s += std::string("Rook ") + (f_.link == LINK_ON ? "linked" : f_.link == LINK_CONNECTING ? "connecting" : "offline");
    s += " | Wi-Fi " + (f_.wifi ? f_.ssid + " " + std::to_string(bars_of(f_.rssi)) + "/4" : std::string("off"));
    if (f_.battery) {
        char b[40];
        snprintf(b, sizeof b, " | battery %.2f V %d%%%s", f_.volts, f_.percent, f_.charging ? " on power" : "");
        s += b;
    }
    s += "\n";
    for (int i = 0; i < TABS; i++)
        s += std::string(i ? " | " : "") + (i == tab_ ? "[" + std::string(TAB_NAMES[i]) + "]" : std::string(TAB_NAMES[i]));
    s += "\n";
    if (!f_.update.empty()) {
        s += "UPDATE " + f_.update + (f_.update == "receiving" ? " " + std::to_string(f_.update_percent) + "%" : "");
    } else if (tab_ == 0) {
        for (size_t i = 0; i < f_.parts.size(); i++)
            s += std::string((int)i == sel_[0] ? "> " : "  ") + f_.parts[i].name + ": " +
                 (f_.parts[i].present ? "present" : "not found") + "\n";
        s += "Nothing to control yet: that comes with the buttons.";
    } else if (tab_ == 1) {
        s += "Rookie: " + rookie.state() + "\n" + (f_.moniker.empty() ? f_.name : f_.moniker) + "\n" +
             (!f_.wifi ? (f_.wifi_set ? "no Wi-Fi" : "set up Wi-Fi") : f_.link_text) + "\nv" + f_.version +
             (f_.trial ? " trial" : "");
    } else if (playing_) {
        s += tetris::text();
    } else if (tab_ == 2) {
        s += "Tetris: ok or tap to play";
        if (best_) s += "\nlast " + std::to_string(last_score_) + ", best " + std::to_string(best_);
    } else {
        auto all = settings();
        for (size_t i = 0; i < all.size(); i++)
            s += std::string((int)i == sel_[3] ? "> " : "  ") + all[i].label + ": " + all[i].value + (i + 1 < all.size() ? "\n" : "");
    }
    return s;
}

}  // namespace ui
