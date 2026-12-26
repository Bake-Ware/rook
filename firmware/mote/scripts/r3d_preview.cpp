// Draws the 3D Rookie on a computer, with the code the mote runs.
//   g++ -O2 -std=c++17 -I../src r3d_preview.cpp ../src/r3d.cpp ../src/rookie3d.cpp -o r3d_preview
//   ./r3d_preview OUT.rgb LOOK THEME STATE[:VARIANT] FROM_SECONDS FRAMES EVERY_MS
// OUT.rgb takes the frames, one after another: 466 x 466 pixels, RGB565 little end first.
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <string>
#include "rookie3d.h"
#ifdef PREVIEW_FONT      // Adafruit GFX's FreeSansBoldOblique18pt7b.h without its include, for the comic's words
struct GFXglyph { uint16_t bitmapOffset; uint8_t width, height, xAdvance; int8_t xOffset, yOffset; };
struct GFXfont { uint8_t* bitmap; GFXglyph* glyph; uint16_t first, last; uint8_t yAdvance; };
#include PREVIEW_FONT
static void letter(Rookie3D* r) {
    static uint8_t m[40 * 40];
    const char* w = r->shout();
    if (!w) return;
    memset(m, 0, sizeof m);
    const GFXfont& f = FreeSansBoldOblique18pt7b;
    int width = 0, x = 0;
    for (const char* c = w; *c; c++) width += f.glyph[*c - f.first].xAdvance;
    for (const char* c = w; *c; c++) {
        const GFXglyph& g = f.glyph[*c - f.first];
        int bit = 0;
        for (int yy = 0; yy < g.height; yy++)
            for (int xx = 0; xx < g.width; xx++, bit++)
                if (f.bitmap[g.bitmapOffset + bit / 8] & (0x80 >> (bit & 7))) {
                    int px = x + g.xOffset + xx, py = 30 + g.yOffset + yy;
                    if (px >= 0 && px < 320 && py >= 0 && py < 40) m[py * 40 + px / 8] |= 0x80 >> (px & 7);
                }
        x += g.xAdvance;
    }
    r->scene.word = m;
    r->scene.word_x = (r3::W - width) / 2;
    r->scene.word_y = 26;
    r->scene.word_w = 320;
    r->scene.word_h = 40;
    r->scene.word_c = 0xFF87;
    r->scene.word_e = 0x0841;
}
#else
static void letter(Rookie3D*) {}
#endif
int main(int n, char** a) {
    if (n < 8) return 2;
    Rookie3D* r = new Rookie3D;
    if (!r->begin() || !r->look(a[2]) || !r->theme(a[3])) return 3;
    std::string s = a[4];
    int v = -1;
    size_t c = s.find(':');
    if (c != std::string::npos) { v = atoi(s.c_str() + c + 1); s = s.substr(0, c); }
    for (int i = 0; i < 30; i++) r->frame(.033f);
    if (!r->set(s, v)) return 4;
    float from = atof(a[5]), every = atof(a[7]) / 1000;
    int count = atoi(a[6]), tris = 0;
    FILE* f = fopen(a[1], "wb");
    static uint16_t px[r3::W * r3::BH];
    auto t0 = std::chrono::steady_clock::now();
    int drawn = 0;
    for (float t = 0; t < from; t += .033f) r->frame(.033f);
    for (int i = 0; i < count; i++) {
        for (float t = 0; t < every - .001f; t += .0333f) r->frame(fminf(.0333f, every - t));
        letter(r);
        for (int b = 0; b < r3::BANDS; b++) { r->scene.band(b, px); fwrite(px, 2, r3::W * r->scene.band_rows(b), f); }
        tris = r->scene.tris();
        drawn++;
    }
    fclose(f);
    fprintf(stderr, "%d frames, %d triangles in the last, %.2f ms each\n", drawn, tris, std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() * 1000 / drawn);
}
