// The voice mote's plain code on the host: the ADPCM frames (with their own
// decoder here; `atom_test frames` writes raw frames of s16le from stdin for
// the hub's), the microphone's slot and DC handling, and the WAV reader.
//   g++ -std=c++17 -Wall -fsanitize=address,undefined -Isrc/atom test/atom_test.cpp -o /tmp/atom_test && /tmp/atom_test
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <string>
#include <vector>
#include "adpcm.h"
#include "fade.h"
#include "mic_dsp.h"
#include "wav.h"

static std::vector<int16_t> speech(size_t n) {
    std::vector<int16_t> v(n);
    for (size_t i = 0; i < n; i++) v[i] = (int16_t)(9000 * sin(i * 0.086) * (0.5 + 0.5 * sin(i / 900.0)) + 3000 * sin(i * 0.7));
    return v;
}

static std::vector<int16_t> decode(const std::vector<uint8_t>& raw) {
    std::vector<int16_t> out;
    for (size_t at = 0; at + adpcm::FRAME <= raw.size(); at += adpcm::FRAME) {
        const uint8_t* f = &raw[at];
        int pred = (int16_t)(f[3] << 8 | f[4]), idx = f[5];
        assert(((f[0] << 8 | f[1]) & 0xFFFF) == (int)(at / adpcm::FRAME) && idx <= 88);
        for (size_t i = 0; i < adpcm::SAMPLES; i++) {
            int n = i & 1 ? f[6 + i / 2] & 15 : f[6 + i / 2] >> 4, st = adpcm::STEPS[idx];
            int d = (st >> 3) + (n & 4 ? st : 0) + (n & 2 ? st >> 1 : 0) + (n & 1 ? st >> 2 : 0);
            pred += n & 8 ? -d : d;
            pred = pred > 32767 ? 32767 : pred < -32768 ? -32768 : pred;
            idx += adpcm::INDEX[n & 7];
            idx = idx < 0 ? 0 : idx > 88 ? 88 : idx;
            out.push_back((int16_t)pred);
        }
    }
    return out;
}

static std::vector<uint8_t> encode(const std::vector<int16_t>& pcm) {
    adpcm::Encoder e;
    std::vector<uint8_t> raw;
    for (size_t i = 0; i + adpcm::SAMPLES <= pcm.size(); i += adpcm::SAMPLES) {
        uint8_t f[adpcm::FRAME];
        e.frame(&pcm[i], f);
        raw.insert(raw.end(), f, f + sizeof f);
    }
    return raw;
}

static std::string le(uint32_t v, int n) {
    std::string s;
    for (int i = 0; i < n; i++) s += (char)(v >> (8 * i));
    return s;
}

static std::string head(int rate, int ch, int bits, const std::string& extra = "", uint32_t data = 8, int fmt = 1) {
    return "RIFF" + le(0, 4) + "WAVE" + extra + "fmt " + le(16, 4) + le(fmt, 2) + le(ch, 2) + le(rate, 4) +
           le(rate * ch * bits / 8, 4) + le(ch * bits / 8, 2) + le(bits, 2) + "data" + le(data, 4);
}

static void test_wav() {
    std::string list = "LIST" + le(5, 4) + "abcde" + std::string(1, 0);       // an odd chunk is padded
    for (auto& x : {std::string(), list}) {
        std::string w = head(24000, 1, 16, x) + "SAMPLES!";
        for (size_t step = 1; step < w.size(); step++) {                       // however it is cut up
            wav::Header h;
            size_t at = 0;
            while (!h.ready && at < w.size()) {
                size_t n = std::min(step, w.size() - at), used = h.feed((const uint8_t*)w.data() + at, n);
                assert(used == n || h.ready);
                at += used;
            }
            assert(h.ready && !h.bad && h.rate == 24000 && h.channels == 1 && h.data == 8 && w.substr(at) == "SAMPLES!");
        }
    }
    auto bad = [](const std::string& w) {
        wav::Header h;
        h.feed((const uint8_t*)w.data(), w.size());
        return h.bad && !h.ready;
    };
    assert(bad("<!doctype html><html>not a wav") && bad(head(24000, 1, 8)) && bad(head(96000, 1, 16)));
    assert(bad(head(24000, 3, 16)) && bad(head(24000, 1, 16, "", 8, 3)));
    assert(bad("RIFF" + le(0, 4) + "WAVEdata" + le(8, 4)));                     // samples before their format

    assert(wav::pieces("").empty() && wav::pieces(" \n * ").empty());
    auto p = wav::pieces("**Hello** there.\nAll `good`.");
    assert(p.size() == 1 && p[0] == "Hello there. All good.");
    std::string text, joined;
    for (int i = 0; i < 30; i++) text += "This is sentence number " + std::to_string(i) + ", said aloud. ";
    for (auto& x : wav::pieces(text)) {
        assert(x.size() <= 180 && x.back() == '.');                             // whole sentences
        joined += x + " ";
    }
    assert(joined == text);
    for (auto& x : wav::pieces(std::string(1000, 'x'))) assert(x.size() <= 180);
    std::string accents;
    for (int i = 0; i < 300; i++) accents += "\xC3\xA9";                       // no spaces: cut between characters
    size_t total = 0;
    for (auto& x : wav::pieces(accents, 181)) {
        assert(x.size() % 2 == 0 && x.size() <= 181);
        total += x.size();
    }
    assert(total == accents.size());
}

static void test_fade() {
    for (uint32_t rate : {8000u, 24000u, 48000u})
        for (int16_t v : {(int16_t)32767, (int16_t)-32768, (int16_t)0}) {
            Fade f(rate);
            int prev = 0, step = 32768 / (int)f.length() + 2;       // no sample moves more than a slice of full scale
            for (size_t i = 0; i < f.length() + 50; i++) {
                int x = f.in(v);
                assert(abs(x - prev) <= step);
                prev = x;
            }
            assert(prev == v);
            for (size_t i = 0; i < f.length(); i++) {
                int x = f.out(i);
                assert(abs(x - prev) <= step);
                prev = x;
            }
            assert(prev == 0);
        }
    Fade cut(24000);                                                  // stopped while still fading in
    int last = 0;
    for (int i = 0; i < 100; i++) last = cut.in(20000);
    assert(last < 20000 && abs(cut.out(0) - last) < 150 && cut.out(cut.length() - 1) == 0);
    Fade none(24000);                                                 // opened and closed with nothing said
    assert(none.out(0) == 0);
}

int main(int argc, char** argv) {
    if (argc > 1 && !strcmp(argv[1], "frames")) {
        std::vector<int16_t> pcm;
        int16_t s;
        while (fread(&s, 2, 1, stdin) == 1) pcm.push_back(s);
        auto raw = encode(pcm);
        fwrite(raw.data(), 1, raw.size(), stdout);
        return 0;
    }
    auto pcm = speech(16384);
    auto out = decode(encode(pcm));
    double err = 0, sig = 0;
    for (size_t i = 0; i < out.size(); i++) {
        err += pow(out[i] - pcm[i], 2);
        sig += pow(pcm[i], 2);
    }
    double snr = 10 * log10(sig / err);
    printf("adpcm: %.1f dB\n", snr);
    assert(snr > 25);
    std::vector<int16_t> square(8192);
    for (size_t i = 0; i < square.size(); i++) square[i] = (i / 40) % 2 ? 32767 : -32768;
    assert(decode(encode(square)).size() == square.size());

    std::vector<int16_t> lr(512, 0);                        // slot 1 has the sound, slot 0 a big steady offset
    for (int i = 0; i < 256; i++) { lr[2 * i] = 20000; lr[2 * i + 1] = pcm[i]; }
    assert(mic::pick_slot(lr.data(), 256) == 1);
    for (int i = 0; i < 256; i++) { lr[2 * i] = pcm[i]; lr[2 * i + 1] = 0; }
    assert(mic::pick_slot(lr.data(), 256) == 0);
    for (int i = 0; i < 256; i++) lr[2 * i + 1] = lr[2 * i];
    assert(mic::pick_slot(lr.data(), 256) == 0 && mic::pick_slot(lr.data(), 0) == 0);

    mic::Cleaner c;
    c.prime(-1500);
    int worst = 0;
    for (int i = 0; i < 16000; i++) worst = std::max(worst, abs((int)c.one(-1500, 8)));
    assert(worst == 0);                                     // an offset is silence, from the first sample
    mic::Cleaner d;
    assert(d.one(30000, 32) == 32767 && d.one(-30000, 32) == -32768);
    test_wav();
    test_fade();
    puts("ok");
}
