// The mote's one light (SK6812, GPIO27): what it is doing, as a colour.
//   setup (no Wi-Fi saved or not enrolled)  purple, slow blink
//   wifi (joining)      blue, breathing      hub (band up, no hub)  cyan, breathing
//   idle                a dim green          listening              red, brighter as it hears more
//   sending, thinking   amber, breathing     fetching               amber, faster
//   speaking            green                updating               white, blinking
// fail(): three red blinks over whatever it shows. hold(): a colour someone asked for.
#pragma once
#include <Arduino.h>

namespace led {

enum Mode : uint8_t { SETUP, WIFI, HUB, IDLE, LISTENING, SENDING, THINKING, FETCHING, SPEAKING, UPDATING };
const char* name(Mode m);
void begin();
void tick(Mode m, int level);                  // often; level 0-100 while listening
void fail();
void hold(uint8_t r, uint8_t g, uint8_t b, uint32_t ms);      // ms 0: until release()
void release();

}  // namespace led
