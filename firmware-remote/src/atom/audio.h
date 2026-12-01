// The one I2S peripheral (I2S0: the only one that takes PDM), as the
// microphone or as the speaker, never both: they share GPIO33, the
// microphone's clock and the speaker's LRCK. Each open installs the driver,
// each close takes it out and leaves the speaker's lines low. The caller
// holds lock() for as long as it has it open.
#pragma once
#include <Arduino.h>

namespace audio {

void begin();
bool lock(uint32_t ms);
void unlock();

bool mic_open();                                   // 16 kHz, 16 bits, both slots
size_t mic_read(int16_t* lr, size_t frames, uint32_t ms);      // stereo frames read
void mic_close();

bool spk_open(uint32_t rate);
size_t spk_write(const int16_t* mono, size_t n, int volume);   // volume 0-100
void spk_close(bool drain);                        // drain: what was written is played out first

}  // namespace audio
