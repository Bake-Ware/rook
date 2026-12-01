// Plain C++ for what is spoken (test/atom_test.cpp): a WAV header read as it
// streams in, and text cut into pieces short enough to ask the speech server for.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <string>
#include <vector>

namespace wav {

// Feed it bytes until ready (the samples start at what it did not take) or bad.
class Header {
public:
    bool ready = false, bad = false;
    uint32_t rate = 0, data = 0;
    uint16_t channels = 0, bits = 0;

    size_t feed(const uint8_t* p, size_t n) {
        size_t at = 0;
        while (at < n && !ready && !bad) {
            if (skip_) {
                size_t k = n - at < skip_ ? n - at : skip_;
                skip_ -= (uint32_t)k;
                at += k;
                continue;
            }
            buf_[have_++] = p[at++];
            if (have_ == need_) step();
        }
        return at;
    }

private:
    uint8_t buf_[16];
    size_t have_ = 0, need_ = 12;
    uint32_t skip_ = 0, rest_ = 0;
    int part_ = 0;                            // 0 RIFF, 1 a chunk's header, 2 fmt's body
    bool fmt_ = false;

    uint32_t u32(size_t o) const { return buf_[o] | buf_[o + 1] << 8 | buf_[o + 2] << 16 | (uint32_t)buf_[o + 3] << 24; }
    uint16_t u16(size_t o) const { return (uint16_t)(buf_[o] | buf_[o + 1] << 8); }
    void next(int part, size_t need) { part_ = part; need_ = need; have_ = 0; }

    void step() {
        if (part_ == 0) {
            if (memcmp(buf_, "RIFF", 4) || memcmp(buf_ + 8, "WAVE", 4)) bad = true;
            next(1, 8);
        } else if (part_ == 1) {
            uint32_t size = u32(4);
            if (!memcmp(buf_, "data", 4)) {
                if (!fmt_) bad = true;
                else { data = size; ready = true; }
            } else if (!memcmp(buf_, "fmt ", 4)) {
                if (size < 16 || size > 1024) { bad = true; return; }
                rest_ = size - 16;
                next(2, 16);
            } else {
                if (size > 65536) { bad = true; return; }
                skip_ = size + (size & 1);
                next(1, 8);
            }
        } else {
            channels = u16(2);
            rate = u32(4);
            bits = u16(14);
            fmt_ = true;
            if (u16(0) != 1 || bits != 16 || channels < 1 || channels > 2 || rate < 8000 || rate > 48000) bad = true;
            skip_ = rest_ + (rest_ & 1);
            next(1, 8);
        }
    }
};

// Pieces of at most max bytes, cut after a sentence where there is one, else
// at a space, else between characters (never inside one); markdown's marks and
// spare spaces go.
inline std::vector<std::string> pieces(const std::string& text, size_t max = 180) {
    std::string t;
    for (char c : text) {
        if (c == '*' || c == '`' || c == '#') continue;
        if (c == '\n' || c == '\r' || c == '\t') c = ' ';
        if (c == ' ' && (t.empty() || t.back() == ' ')) continue;
        t += c;
    }
    std::vector<std::string> out;
    size_t at = 0;
    while (at < t.size()) {
        size_t end = t.size();
        if (end - at > max) {
            size_t sentence = 0, space = 0;
            for (size_t i = at; i < at + max; i++) {
                if (t[i] != ' ') continue;
                space = i;
                if (i > at + 20 && strchr(".!?;", t[i - 1])) sentence = i;
            }
            end = sentence ? sentence : space > at ? space : at + max;
            while (end > at + 1 && ((uint8_t)t[end] & 0xC0) == 0x80) end--;
        }
        size_t b = at, e = end;
        while (b < e && t[b] == ' ') b++;
        while (e > b && t[e - 1] == ' ') e--;
        if (e > b) out.push_back(t.substr(b, e - b));
        at = end;
    }
    return out;
}

}  // namespace wav
