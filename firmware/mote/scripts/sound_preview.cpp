// Rookie's sounds on a desktop: sound_preview <out.wav> <look> <state[:variant]>[,<seconds>] ...
// g++ -O2 -std=c++17 -I../src sound_preview.cpp ../src/r3d.cpp ../src/rookie3d.cpp ../src/rookie_sound.cpp
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
#include "rookie3d.h"

int main(int c, char** a) {
    if (c < 4) return 2;
    r3::mem = {malloc, malloc, []() -> uint32_t { return 0; }};
    static Rookie3D r;
    static RookieSound s;
    if (!r.begin() || !s.begin(malloc) || !r.look(a[2])) return 3;
    s.look(a[2]);
    std::vector<int16_t> out;
    double busy = 0;
    const int F = 1520 / 16 * 16;                              // a frame: about 63 ms, as on the board
    for (int i = 3; i < c; i++) {
        std::string w = a[i];
        float secs = 4;
        size_t q = w.find(',');
        if (q != std::string::npos) { secs = (float)atof(w.c_str() + q + 1); w = w.substr(0, q); }
        int v = -1;
        if ((q = w.find(':')) != std::string::npos) { v = atoi(w.c_str() + q + 1); w = w.substr(0, q); }
        if (w == "sign") { r.set("hidden"); s.play(cue::SIGN); }
        else if (!r.set("hidden") || !r.set(w, v)) return 4;
        for (float t = 0; t < secs; t += F / (float)RookieSound::RATE) {
            r.frame(F / (float)RookieSound::RATE);
            for (int k = 0; k < r.heard(); k++) s.play(r.heard(k).cue, r.heard(k).p);
            size_t n = out.size();
            out.resize(n + F);
            auto t0 = std::chrono::steady_clock::now();
            s.render(&out[n], F);
            busy += std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        }
    }
    FILE* f = fopen(a[1], "wb");
    uint32_t n = (uint32_t)out.size() * 2, h[11] = {0x46464952, n + 36, 0x45564157, 0x20746d66, 16, 0x00010001, RookieSound::RATE, RookieSound::RATE * 2, 0x00100002, 0x61746164, n};
    fwrite(h, 4, 11, f);
    fwrite(out.data(), 2, out.size(), f);
    fclose(f);
    fprintf(stderr, "%.1f s of sound in %.0f ms\n", out.size() / (double)RookieSound::RATE, busy * 1000);
}
