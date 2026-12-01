// The one I2S peripheral (I2S0: the only one that takes PDM), as the
// microphone or as the speaker, never both: they share GPIO33, the
// microphone's clock and the speaker's LRCK. Nothing here runs by itself: the
// driver is in only between an open and its close, and from begin() on the
// amplifier's three lines are driven low the rest of the time. The caller
// holds lock() for as long as it has it open.
#pragma once
#include <Arduino.h>

namespace audio {

void begin();                                      // first thing in setup(): the amplifier's lines low, the lock made
uint32_t mic_opens();                              // since the start: neither moves while the mote is idle
uint32_t spk_opens();
bool lock(uint32_t ms);                            // false: not had in time (or begin has not run)
void unlock();

bool mic_open();                                   // 16 kHz, 16 bits, both slots
size_t mic_read(int16_t* lr, size_t frames, uint32_t ms);      // stereo frames read
void mic_close();

bool spk_open(uint32_t rate);                      // clocks and 20 ms of silence
size_t spk_write(const int16_t* mono, size_t n, int volume);   // volume 0-100
void spk_close();                                  // plays out what it was given, fades, silence, lines low

}  // namespace audio
