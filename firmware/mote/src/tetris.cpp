#include "tetris.h"
#include <Adafruit_GFX.h>
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <esp_random.h>

namespace {

constexpr uint16_t C(uint32_t rgb) {
    return (uint16_t)(((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb >> 3) & 0x001F));
}

const int COLS = 10, ROWS = 20, BASE_MS = 650;
const uint16_t FULL = (1u << COLS) - 1;
const char NAMES[] = "IJLOSTZ";
// Each piece's four turns as a 4x4 bitmap, top-left bit first.
const uint16_t SHAPES[7][4] = {
    {0x0F00, 0x2222, 0x00F0, 0x4444},   // I
    {0x44C0, 0x8E00, 0x6440, 0x0E20},   // J
    {0x4460, 0x0E80, 0xC440, 0x2E00},   // L
    {0xCC00, 0xCC00, 0xCC00, 0xCC00},   // O
    {0x06C0, 0x8C40, 0x6C00, 0x4620},   // S
    {0x0E40, 0x4C40, 0x4E00, 0x4640},   // T
    {0x0C60, 0x4C80, 0xC600, 0x2640},   // Z
};
const uint32_t FIRST_REPEAT[3] = {180, 180, 60}, REPEAT[3] = {60, 60, 40};   // left, right, down (ms)

// I, J, L, O, S, T, Z; the rest in Rook's colours (ui.cpp's).
const uint16_t COLOUR[7] = {C(0x00DCFF), C(0x4664FF), C(0xFF9600), C(0xFFE100),
                            C(0x28DC3C), C(0xBE50FF), C(0xFF3737)};
const uint16_t INK = C(0xECE8F6), DIM = C(0x8F88A8), EDGE = C(0x5A5F82), FAINT = C(0x787878),
               PANEL = C(0x2A2238), AMBER = C(0xF2B84B);

uint16_t board[ROWS];
uint8_t tint[ROWS][COLS];        // which piece each settled cell came from
int kind, rot, px, py, next_kind, held_kind;
uint32_t points;
int cleared;
bool game_over, is_paused, down_blocked, hold_used;
uint16_t prev_keys;
uint32_t next_fall, repeat_at[3];
int bag[7], bag_n;
tetris::Well where;

int from_bag() {
    if (bag_n == 0) {
        for (int i = 0; i < 7; i++) bag[i] = i;
        for (int i = 6; i > 0; i--) {
            int j = esp_random() % (i + 1);
            int t = bag[i]; bag[i] = bag[j]; bag[j] = t;
        }
        bag_n = 7;
    }
    return bag[--bag_n];
}

bool hits(int k, int r, int x, int y) {
    uint16_t m = SHAPES[k][r];
    for (int i = 0; i < 16; i++) {
        if (!(m & (0x8000 >> i))) continue;
        int bx = x + i % 4, by = y + i / 4;
        if (bx < 0 || bx >= COLS || by >= ROWS) return true;
        if (by >= 0 && (board[by] >> bx & 1)) return true;
    }
    return false;
}

uint32_t interval() {
    int v = BASE_MS - (cleared / 10) * 40;
    return v < 60 ? 60 : v;
}

void enter(int k) {
    kind = k;
    rot = 0;
    px = 3;
    py = 0;
    if (hits(kind, rot, px, py)) game_over = true;
}

void spawn() {
    int k = next_kind;
    next_kind = from_bag();
    hold_used = false;
    enter(k);
}

void lock() {
    uint16_t m = SHAPES[kind][rot];
    for (int i = 0; i < 16; i++) {
        int by = py + i / 4;
        if ((m & (0x8000 >> i)) && by >= 0 && by < ROWS) {
            board[by] |= 1u << (px + i % 4);
            tint[by][px + i % 4] = (uint8_t)kind;
        }
    }
    int n = 0;
    for (int y = ROWS - 1; y >= 0;) {
        if (board[y] == FULL) {
            for (int k = y; k > 0; k--) {
                board[k] = board[k - 1];
                memcpy(tint[k], tint[k - 1], COLS);
            }
            board[0] = 0;
            n++;
        } else {
            y--;
        }
    }
    static const int WORTH[5] = {0, 100, 300, 500, 800};
    points += WORTH[n > 4 ? 4 : n] * (cleared / 10 + 1);
    cleared += n;
    down_blocked = true;       // a held DOWN doesn't carry into the next piece
    spawn();
}

bool step_down() {
    if (!hits(kind, rot, px, py + 1)) {
        py++;
        return true;
    }
    lock();
    return false;
}

bool turn(int by) {
    int r = (rot + by + 4) % 4;
    for (int dx : {0, -1, 1, -2, 2}) {
        if (hits(kind, r, px + dx, py)) continue;
        rot = r;
        px += dx;
        return true;
    }
    return false;
}

int ghost_y() {
    int gy = py;
    while (!hits(kind, rot, px, gy + 1)) gy++;
    return gy;
}

// A piece in small, for the next one and the one held, centred in a box size*4 square.
void mini(Adafruit_GFX& g, int k, int x, int y, int size) {
    if (k < 0) return;
    uint16_t m = SHAPES[k][0];
    int c0 = 4, c1 = -1, r0 = 4, r1 = -1;
    for (int i = 0; i < 16; i++)
        if (m & (0x8000 >> i)) {
            c0 = std::min(c0, i % 4), c1 = std::max(c1, i % 4);
            r0 = std::min(r0, i / 4), r1 = std::max(r1, i / 4);
        }
    int ox = x + (4 - (c1 - c0 + 1)) * size / 2 - c0 * size, oy = y + (4 - (r1 - r0 + 1)) * size / 2 - r0 * size;
    for (int i = 0; i < 16; i++)
        if (m & (0x8000 >> i)) g.fillRect(ox + (i % 4) * size, oy + (i / 4) * size, size - 1, size - 1, COLOUR[k]);
}

void label(Adafruit_GFX& g, const char* s, int x, int y, int size, uint16_t c, bool right = false) {
    g.setTextSize(size);
    g.setTextColor(c);
    g.setCursor(right ? x - (int)strlen(s) * 6 * size + size : x, y);
    g.print(s);
}

void centred(Adafruit_GFX& g, const char* s, int cx, int y, int size, uint16_t c) {
    label(g, s, cx - ((int)strlen(s) * 6 * size - size) / 2, y, size, c);
}

}  // namespace

namespace tetris {

void start(uint32_t ms) {
    memset(board, 0, sizeof board);
    points = 0;
    cleared = 0;
    game_over = is_paused = down_blocked = false;
    prev_keys = 0xFFFF;
    bag_n = 0;
    held_kind = -1;
    next_kind = from_bag();
    spawn();
    next_fall = ms + interval();
}

bool tick(uint32_t ms, uint16_t keys) {
    uint16_t pressed = keys & ~prev_keys;
    prev_keys = keys;
    if (game_over) {
        if (!(pressed & DROP)) return false;
        start(ms);
        prev_keys = keys;
        return true;
    }
    if (pressed & PAUSE) {
        is_paused = !is_paused;
        next_fall = ms + interval();
        return true;
    }
    if (is_paused) return false;
    bool changed = false;
    if ((pressed & ROTATE) && turn(1)) changed = true;
    if ((pressed & ROTATE_BACK) && turn(-1)) changed = true;
    if ((pressed & HOLD) && !hold_used) {
        int was = kind;
        if (held_kind < 0) spawn();
        else enter(held_kind);
        held_kind = was;
        hold_used = true;            // not again until a piece has landed
        next_fall = ms + interval();
        changed = true;
    }
    if (!(keys & DOWN)) down_blocked = false;
    static const uint16_t KEY[3] = {LEFT, RIGHT, DOWN};
    for (int i = 0; i < 3 && !game_over; i++) {
        bool fire = false;
        if (pressed & KEY[i]) {
            fire = true;
            repeat_at[i] = ms + FIRST_REPEAT[i];
            if (i == 2) down_blocked = false;
        } else if ((keys & KEY[i]) && (int32_t)(ms - repeat_at[i]) >= 0 && !(i == 2 && down_blocked)) {
            fire = true;
            repeat_at[i] = ms + REPEAT[i];
        }
        if (!fire) continue;
        if (i < 2) {
            int dx = i == 0 ? -1 : 1;
            if (!hits(kind, rot, px + dx, py)) {
                px += dx;
                changed = true;
            }
        } else {
            if (step_down()) points++;
            next_fall = ms + interval();
            changed = true;
        }
    }
    if (!game_over && (pressed & DROP)) {
        while (!hits(kind, rot, px, py + 1)) {
            py++;
            points += 2;
        }
        lock();
        next_fall = ms + interval();
        changed = true;
    }
    if (!game_over && (int32_t)(ms - next_fall) >= 0) {
        step_down();
        next_fall = ms + interval();
        changed = true;
    }
    return changed;
}

bool over() { return game_over; }
bool paused() { return is_paused; }
uint32_t score() { return points; }
int level() { return cleared / 10 + 1; }
int lines() { return cleared; }
Well well() { return where; }

// Round: cells of 10 make a 100 x 200 well whose corners are inside the 233 circle; the numbers
// at its left, the next and held pieces at its right, where the circle is widest, and under
// them a dim arrow each side: a tap there moves the piece that way. Tall: the cells as large
// as fit under a line of numbers and pieces.
void draw(Adafruit_GFX& g, bool round, uint16_t background) {
    const int W = g.width(), H = g.height();
    int cell, x0, top;
    if (round) {
        cell = std::min(W, H) * 10 / 233;
        x0 = (W - COLS * cell) / 2;
        top = (H - ROWS * cell) / 2;
    } else {
        cell = std::max(3, std::min((W - 12) / COLS, (H - 56) / ROWS));
        x0 = (W - COLS * cell) / 2;
        top = H - ROWS * cell - 8;
    }
    where = {x0, top, COLS * cell, ROWS * cell};
    g.fillScreen(background);
    g.setTextWrap(false);
    g.fillRect(x0, top, COLS * cell, ROWS * cell, C(0x15131F));
    g.drawRect(x0 - 2, top - 2, COLS * cell + 3, ROWS * cell + 3, EDGE);

    char sc[12], lv[8], ln[8];
    snprintf(sc, sizeof sc, "%lu", (unsigned long)(points > 9999999 ? 9999999 : points));
    snprintf(lv, sizeof lv, "%d", level());
    snprintf(ln, sizeof ln, "%d", cleared);
    if (round) {
        int r = x0 - 7, l2 = x0 + COLS * cell + 7, side = r - 6;
        int ssz = (int)strlen(sc) * 12 <= side ? 2 : 1;
        label(g, "SCORE", r, 66, 1, DIM, true);
        label(g, sc, r, 77, ssz, INK, true);
        label(g, "LEVEL", r, 102, 1, DIM, true);
        label(g, lv, r, 113, 2, AMBER, true);
        label(g, "LINES", r, 138, 1, DIM, true);
        label(g, ln, r, 149, 2, INK, true);
        label(g, "NEXT", l2, 66, 1, DIM);
        mini(g, next_kind, l2, 77, 7);
        label(g, "HOLD", l2, 116, 1, hold_used ? PANEL : DIM);
        mini(g, held_kind, l2, 127, 7);
        int ay = 180;                             // the tap zones' arrows
        g.fillTriangle(r - 22, ay, r - 10, ay - 8, r - 10, ay + 8, PANEL);
        g.fillTriangle(l2 + 22, ay, l2 + 10, ay - 8, l2 + 10, ay + 8, PANEL);
    } else {
        label(g, sc, 4, 6, 2, INK);
        label(g, "L", 4, 26, 1, DIM);
        label(g, lv, 12, 26, 1, AMBER);
        label(g, "N", W - 30, 4, 1, DIM);
        mini(g, next_kind, W - 24, 4, 5);
        label(g, "H", W - 60, 4, 1, hold_used ? PANEL : DIM);
        mini(g, held_kind, W - 54, 4, 5);
    }

    for (int y = 0; y < ROWS; y++)
        for (int x = 0; x < COLS; x++)
            if (board[y] >> x & 1) g.fillRect(x0 + x * cell, top + y * cell, cell - 1, cell - 1, COLOUR[tint[y][x] % 7]);
    if (!game_over) {
        uint16_t m = SHAPES[kind][rot];
        int gy = ghost_y();
        for (int i = 0; i < 16; i++)
            if ((m & (0x8000 >> i)) && gy != py && gy + i / 4 >= 0)
                g.drawRect(x0 + (px + i % 4) * cell, top + (gy + i / 4) * cell, cell - 1, cell - 1, FAINT);
        for (int i = 0; i < 16; i++)
            if ((m & (0x8000 >> i)) && py + i / 4 >= 0)
                g.fillRect(x0 + (px + i % 4) * cell, top + (py + i / 4) * cell, cell - 1, cell - 1, COLOUR[kind]);
    }
    if (game_over || is_paused) {
        int cx = x0 + COLS * cell / 2, bw = COLS * cell - 8, by = top + ROWS * cell / 2 - 30;
        g.fillRoundRect(cx - bw / 2, by, bw, 60, 6, background);
        g.drawRoundRect(cx - bw / 2, by, bw, 60, 6, INK);
        if (game_over) {
            centred(g, "GAME", cx, by + 6, 2, INK);
            centred(g, "OVER", cx, by + 24, 2, INK);
            centred(g, round ? "tap: again" : "down: again", cx, by + 46, 1, DIM);
        } else {
            centred(g, "PAUSED", cx, by + 14, 2, INK);
            centred(g, round ? "tap: go on" : "ok: go on", cx, by + 40, 1, DIM);
        }
    }
}

std::string text() {
    char b[96];
    snprintf(b, sizeof b, "Tetris: score %lu, level %d, lines %d, next %c, held %c%s\n", (unsigned long)points,
             level(), cleared, NAMES[next_kind], held_kind < 0 ? '-' : NAMES[held_kind],
             game_over ? ", game over" : is_paused ? ", paused" : "");
    std::string s = b;
    uint16_t m = game_over ? 0 : SHAPES[kind][rot];
    int gy = game_over ? py : ghost_y();
    for (int y = 0; y < ROWS; y++) {
        for (int x = 0; x < COLS; x++) {
            char c = board[y] >> x & 1 ? '#' : '.';
            int i = (y - py) * 4 + (x - px), j = (y - gy) * 4 + (x - px);
            if (x >= px && x < px + 4 && y >= gy && y < gy + 4 && (m & (0x8000 >> j))) c = '+';
            if (x >= px && x < px + 4 && y >= py && y < py + 4 && (m & (0x8000 >> i))) c = '@';
            s += c;
        }
        if (y + 1 < ROWS) s += '\n';
    }
    return s;
}

}  // namespace tetris
