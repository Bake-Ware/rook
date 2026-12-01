// The speaker's edges made soft: sound begins from silence and ends in it
// over a few ms, wherever it was, so the cone never steps. Plain C++
// (test/atom_test.cpp).
#pragma once
#include <stddef.h>
#include <stdint.h>

class Fade {
public:
    explicit Fade(uint32_t rate = 24000, uint32_t ms = 12) : n_(rate * ms / 1000 ? rate * ms / 1000 : 1) {}
    size_t length() const { return n_; }
    int16_t in(int16_t x) {                    // each sample on its way out
        if (at_ < n_) x = (int16_t)((int32_t)x * (int32_t)at_++ / (int32_t)n_);
        return last_ = x;
    }
    int16_t out(size_t i) const {              // i 0..length()-1: from the last sample down to nothing
        return i + 1 >= n_ ? 0 : (int16_t)((int32_t)last_ * (int32_t)(n_ - 1 - i) / (int32_t)n_);
    }

private:
    uint32_t n_, at_ = 0;
    int16_t last_ = 0;
};
