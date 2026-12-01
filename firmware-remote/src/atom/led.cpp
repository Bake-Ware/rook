#include "led.h"
#include <math.h>

namespace led {

static const uint8_t PIN = 27;
static volatile uint32_t fail_at = 0, hold_until = 0;
static volatile bool held = false, hold_forever = false;
static volatile uint8_t hr, hg, hb;
static int last = -1;
static uint32_t next = 0;

const char* name(Mode m) {
    static const char* const N[] = {"setup", "wifi", "hub", "idle", "listening", "sending", "thinking", "fetching",
                                    "speaking", "updating"};
    return N[m];
}

static void show(int r, int g, int b) {
    int v = r << 16 | g << 8 | b;
    if (v == last) return;
    last = v;
    neopixelWrite(PIN, r, g, b);
}

// 0..1 and back, once every period ms.
static float breathe(uint32_t ms, uint32_t period) { return 0.5f - 0.5f * cosf((ms % period) * 6.2831853f / period); }

void begin() { show(0, 0, 0); }

void fail() { fail_at = millis() | 1; }

void hold(uint8_t r, uint8_t g, uint8_t b, uint32_t ms) {
    hr = r; hg = g; hb = b;
    hold_until = millis() + ms;
    hold_forever = ms == 0;
    held = true;
}

void release() { held = false; }

void tick(Mode m, int level) {
    uint32_t ms = millis();
    if ((int32_t)(ms - next) < 0) return;
    next = ms + 25;
    if (fail_at) {
        uint32_t t = ms - fail_at;
        if (t < 900) { show((t / 150) % 2 ? 0 : 90, 0, 0); return; }
        fail_at = 0;
    }
    if (held) {
        if (hold_forever || (int32_t)(ms - hold_until) < 0) { show(hr, hg, hb); return; }
        held = false;
    }
    float b;
    switch (m) {
        case SETUP: if ((ms / 700) % 2) show(0, 0, 0); else show(40, 0, 50); break;
        case WIFI: b = breathe(ms, 1600); show(0, 0, 6 + (int)(54 * b)); break;
        case HUB: b = breathe(ms, 1600); show(0, 4 + (int)(36 * b), 4 + (int)(36 * b)); break;
        case IDLE: show(0, 4, 0); break;
        case LISTENING: show(30 + level * 2, 0, 0); break;
        case SENDING:
        case THINKING: b = breathe(ms, 1200); show(10 + (int)(70 * b), 4 + (int)(28 * b), 0); break;
        case FETCHING: b = breathe(ms, 500); show(10 + (int)(70 * b), 6 + (int)(40 * b), 0); break;
        case SPEAKING: show(0, 80, 10); break;
        case UPDATING: if ((ms / 300) % 2) show(0, 0, 0); else show(40, 40, 40); break;
    }
}

}  // namespace led
