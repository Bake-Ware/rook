// What the microphone's samples go through: which of the two I2S slots it is
// in (the louder, with each slot's own offset taken off), the PDM decimator's
// DC taken off, and the gain. Plain C++ (test/atom_test.cpp).
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace mic {

// n stereo frames: the slot (0 or 1) that carries sound. Equal: 0.
inline int pick_slot(const int16_t* lr, size_t n) {
    if (!n) return 0;
    int64_t sum[2] = {0, 0}, dev[2] = {0, 0};
    for (size_t i = 0; i < n * 2; i++) sum[i & 1] += lr[i];
    int32_t mean[2] = {(int32_t)(sum[0] / (int64_t)n), (int32_t)(sum[1] / (int64_t)n)};
    for (size_t i = 0; i < n * 2; i++) {
        int32_t d = lr[i] - mean[i & 1];
        dev[i & 1] += d < 0 ? -d : d;
    }
    return dev[1] > dev[0] ? 1 : 0;
}

class Cleaner {
public:
    // Starts the DC estimate where the signal is, so it does not thump.
    void prime(float dc) { dc_ = dc; }
    int16_t one(int16_t x, int gain) {
        dc_ += (x - dc_) * 0.004f;             // about 10 Hz at 16 kHz
        float y = (x - dc_) * gain;
        return y > 32767 ? 32767 : y < -32768 ? -32768 : (int16_t)y;
    }

private:
    float dc_ = 0;
};

}  // namespace mic
