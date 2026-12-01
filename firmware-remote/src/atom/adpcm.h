// The frames the remotes send voice in: Google's voice-over-BLE (ATVV 0.4), 134
// bytes each: sequence (2, big-endian), remote id, the IMA ADPCM predictor (2,
// big-endian) and step index the frame starts from, then 256 samples of 4-bit
// IMA ADPCM, high nibble first. Plain C++: test/atom_test.cpp and the hub's own
// decoder (rook/plugins/remote-voice) check it.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace adpcm {

static const size_t SAMPLES = 256, FRAME = 134;

static const int16_t STEPS[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107,
    118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963,
    1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894,
    6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794,
    32767};
static const int8_t INDEX[8] = {-1, -1, -1, -1, 2, 4, 6, 8};

class Encoder {
public:
    // SAMPLES samples in, FRAME bytes out. The state moves as the decoder's does, so they never drift.
    void frame(const int16_t* s, uint8_t* out) {
        out[0] = (uint8_t)(seq_ >> 8);
        out[1] = (uint8_t)seq_;
        out[2] = 1;
        out[3] = (uint8_t)((uint16_t)pred_ >> 8);
        out[4] = (uint8_t)pred_;
        out[5] = (uint8_t)index_;
        for (size_t i = 0; i < SAMPLES; i++) {
            int step = STEPS[index_], diff = s[i] - pred_, n = 0;
            if (diff < 0) { n = 8; diff = -diff; }
            if (diff >= step) { n |= 4; diff -= step; }
            if (diff >= step >> 1) { n |= 2; diff -= step >> 1; }
            if (diff >= step >> 2) n |= 1;
            int d = step >> 3;
            if (n & 4) d += step;
            if (n & 2) d += step >> 1;
            if (n & 1) d += step >> 2;
            pred_ = n & 8 ? pred_ - d : pred_ + d;
            pred_ = pred_ > 32767 ? 32767 : pred_ < -32768 ? -32768 : pred_;
            index_ += INDEX[n & 7];
            index_ = index_ < 0 ? 0 : index_ > 88 ? 88 : index_;
            if (i & 1) out[6 + i / 2] |= (uint8_t)n;
            else out[6 + i / 2] = (uint8_t)(n << 4);
        }
        seq_++;
    }

private:
    int pred_ = 0, index_ = 0;
    uint16_t seq_ = 0;
};

}  // namespace adpcm
