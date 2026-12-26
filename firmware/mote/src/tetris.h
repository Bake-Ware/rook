// Tetris for the mote's colour screen. The rules are the bridge's (firmware/bridge/src/tetris.cpp:
// the classic 10 x 20 well, a bag of seven, a held piece, where the piece will land shown in
// outline); only the drawing is the mote's, laid out for its screen. On a round screen the well
// stands in the circle's middle with the score, level and lines at its left and the next and
// held pieces at its right; on a tall one they go above it.
//
// The caller feeds it the keys held now; it finds the presses and repeats itself. A key that
// comes as a single event (a tap, screen.key) is held for one tick and let go the next.
#pragma once
#include <cstdint>
#include <string>

class Adafruit_GFX;

namespace tetris {

enum : uint16_t {
    LEFT = 1, RIGHT = 2, DOWN = 4, ROTATE = 8, DROP = 16, PAUSE = 32,
    ROTATE_BACK = 128,      // a quarter turn the other way
    HOLD = 256,             // put the piece aside (once a piece), or swap it with the one put aside
};

// Where the well is on the screen the game was last drawn on, for a tap.
struct Well {
    int x = 0, y = 0, w = 0, h = 0;
};

void start(uint32_t ms);                  // a new game; keys held now don't count as presses
bool tick(uint32_t ms, uint16_t keys);    // true: the picture changed
bool over();
bool paused();
uint32_t score();
int level();
int lines();
void draw(Adafruit_GFX& g, bool round, uint16_t background);
Well well();
std::string text();                       // the well and the numbers, as lines of text

}  // namespace tetris
