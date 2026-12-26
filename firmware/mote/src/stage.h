// The stage: the whole round glass given to Rookie in three dimensions (rookie3d.h), drawn at
// the glass's own 466x466 and sent as it is drawn, a band on its way out while the next is made.
//
// live: he does what the mote is doing, or what screen.rookie asks. reel: he goes through
// everything he can do, changing his look as he comes and goes. A tap is a poke (live) or the
// next act (reel); swipes change the look and the theme; a hold goes back to the mote's tabs.
//
// The two processors share the drawing: each takes the next band as soon as it is free to.
//
// What others want of him is left as notes, under the device's lock; frame() belongs to the task
// that owns the screen and does the work.
#pragma once
#include <Adafruit_GFX.h>
#include <Fonts/FreeSansBold12pt7b.h>
#include <Fonts/FreeSansBold9pt7b.h>
#include <Fonts/FreeSansBoldOblique18pt7b.h>
#include <Arduino.h>
#include <atomic>
#include <new>
#include <esp_heap_caps.h>
#include <string>
#include "board.h"
#include "co5300.h"
#include "rookie3d.h"
#include "speaker.h"

class Stage {
public:
    enum Mode : uint8_t { OFF, LIVE, REEL };
    static const char* mode_name(int m) { return m == REEL ? "reel" : m == LIVE ? "live" : "off"; }

    std::atomic<uint8_t> mode{OFF};
    std::atomic<bool> failed{false};
    Rookie3D* r = nullptr;
    Speaker* speaker = nullptr;                            // when the board has one

    // ---- notes, under the device's lock ----
    std::string state;                                    // asked for by name; "" follows the mote or the reel
    int variant = -1;
    bool again = false;                                   // do it from the start
    std::string look = "vinyl", theme = "stone";
    int look_by = 0, theme_by = 0;                        // swipes not yet taken
    bool pinned = false;                                  // a look was chosen: the reel leaves it be
    bool poke = false;
    int battery = -1;                                     // percent; -1: no battery to show
    bool charging = false;
    int gauge = -1;                                       // a volume to show, just changed
    bool save = false;                                    // look or theme changed by touch: keep them

    // ---- what it is doing, for device.info ----
    std::atomic<uint32_t> frames{0};
    float ms = 0, lay_ms = 0, draw_ms = 0;              // a frame; laying it out; this processor's bands
    int triangles = 0;

    // Draws one frame and sends it. follow: the state the mote itself is in.
    bool frame(Co5300& panel, int rotation, const std::string& follow, SemaphoreHandle_t mu) {
        if (!r && !start()) return false;
        uint32_t t0 = micros();
        float dt = last_ ? (t0 - last_) / 1e6f : .033f;
        last_ = t0;
        xSemaphoreTakeRecursive(mu, portMAX_DELAY);
        direct(dt, follow);
        xSemaphoreGiveRecursive(mu);
        vTaskPrioritySet(nullptr, PRIORITY);               // a frame is drawn in one go; between frames all is even
        uint32_t t1 = micros();
        r->frame(dt);
        if (speaker) for (int i = 0; i < r->heard(); i++) speaker->play(r->heard(i).cue, r->heard(i).p);
        caption();
        letter();
        status();
        lay_ms = lay_ms * .9f + (micros() - t1) * 1e-4f;
        triangles = r->scene.tris();
        turn_ = rotation & 3;
        if ((turn_ & 1) && !spare_) {
            spare_mu_ = xSemaphoreCreateMutex();
            spare_ = (uint16_t*)fast(r3::W * r3::BH * 2);
        }
        if (!spare_) turn_ &= 2;
        uint32_t busy = 0;
        panel.stream_begin(r3::W, r3::H);
        me_ = xTaskGetCurrentTaskHandle();
        sent_ = 0;
        next_ = 0;                                         // from here the helper may take bands
        xTaskNotifyGive(helper_);
        while (sent_ < r3::BANDS) {
            int i = sent_;
            if (ready_[i & 3] == i + 1) {                  // the next to go out is drawn
                if (turn_ & 1) {                           // a quarter turned: a strip of columns
                    const int y = i * r3::BH, n = r->scene.band_rows(i);
                    panel.stream_at(buf_[i & 3], turn_ == 1 ? r3::W - y - n : y, 0, n, r3::W);
                } else {
                    panel.stream(buf_[i & 3], pixels(i), i == 0, i == r3::BANDS - 1);
                }
                sent_ = i + 1;
                xTaskNotifyGive(helper_);
            } else if (take(i)) {
                t1 = micros();
                draw(i, buf_[i & 3], 0);
                ready_[i & 3] = i + 1;
                busy += micros() - t1;
            } else {
                ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(50));
            }
        }
        panel.stream_end();
        vTaskPrioritySet(nullptr, 1);
        if (shot_busy_) { shot_busy_ = false; shot_ready_ = true; }
        int light = (int)(board::LCD_BRIGHT * r3::sat(r->power()));
        if (light != light_) { light_ = light; panel.brightness(light); }
        frames++;
        ms = ms * .9f + (micros() - t0) * 1e-4f;
        draw_ms = draw_ms * .9f + busy * 1e-4f;
        return true;
    }
    // The screen is someone else's again.
    void leave(Co5300& panel) {
        last_ = 0;
        if (speaker) speaker->hush();
        if (light_ != board::LCD_BRIGHT) panel.brightness(light_ = board::LCD_BRIGHT);
    }

    // Keep the next whole frame: last_shot() is it once it is drawn.
    bool arm() {
        if (mode == OFF || !r) return false;
        if (!shot_) shot_ = (uint16_t*)heap_caps_malloc(r3::W * r3::H * 2, MALLOC_CAP_SPIRAM);
        if (!shot_) return false;
        shot_ready_ = false;
        shot_busy_ = true;
        return true;
    }
    // The next whole frame, W x H pixels, for a task other than the screen's: waits for it; null
    // when none came.
    const uint16_t* shot() {
        if (!arm()) return nullptr;
        for (int i = 0; i < 100 && !shot_ready_; i++) vTaskDelay(pdMS_TO_TICKS(10));
        return shot_ready_ ? shot_ : nullptr;
    }
    const uint16_t* last_shot() const { return shot_ready_ ? shot_ : nullptr; }

private:
    int band_of(int i) const { return turn_ == 2 ? r3::BANDS - 1 - i : i; }
    int pixels(int i) const { return r3::W * r->scene.band_rows(band_of(i)); }
    // The i-th band to go out, drawn and made ready to send.
    void draw(int i, uint16_t* px, int who) {
        const int b = band_of(i), n = pixels(i);
        r->scene.band(b, px, who);
        if (shot_ && shot_busy_) memcpy(shot_ + b * r3::BH * r3::W, px, n * 2);
        if (turn_ & 2) for (int k = 0; k < n / 2; k++) { uint16_t v = px[k]; px[k] = px[n - 1 - k]; px[n - 1 - k] = v; }
        if (turn_ & 1) {                                  // one spare band serves both processors: it is soon done
            xSemaphoreTake(spare_mu_, portMAX_DELAY);
            r3::quarter(px, spare_, n / r3::W);
            xSemaphoreGive(spare_mu_);
            return;
        }
        uint32_t* w = (uint32_t*)px;                      // high byte first, two pixels at a time
        for (int k = 0; k < n / 2; k++) w[k] = ((w[k] & 0x00FF00FF) << 8) | ((w[k] >> 8) & 0x00FF00FF);
    }
    // The next band to draw, when there is a buffer for it: band i goes in buffer i & 3, which is
    // free once band i - 4 has left, and that is sure when band i - 3 has been handed over.
    bool take(int& i) {
        portENTER_CRITICAL(&mux_);
        bool ok = next_ < r3::BANDS && next_ <= sent_ + 2;
        if (ok) { i = next_; next_ = i + 1; }
        portEXIT_CRITICAL(&mux_);
        return ok;
    }
    void help() {
        int i;
        while (true) {
            if (take(i)) {
                draw(i, buf_[i & 3], 1);
                ready_[i & 3] = i + 1;
                xTaskNotifyGive(me_);
            } else {
                ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
            }
        }
    }
    static void* fast(size_t n) { return heap_caps_malloc(n, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT); }
    static void* big(size_t n) { return heap_caps_malloc(n, MALLOC_CAP_SPIRAM); }

    bool start() {
        if (failed) return false;
        r3::mem = {fast, big, []() -> uint32_t { return micros(); }};
        for (auto& b : buf_) b = (uint16_t*)heap_caps_malloc(r3::W * r3::BH * 2, MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
        void* at = fast(sizeof(Rookie3D));                // his colours are read for every pixel
        r = at ? new (at) Rookie3D : new Rookie3D;
        word_ = new GFXcanvas1(WORD_W, WORD_H);
        word_->setFont(&FreeSansBoldOblique18pt7b);
        word_->setTextWrap(false);
        stat_ = new GFXcanvas1(STAT_W, STAT_H);
        stat_->setFont(&FreeSansBold9pt7b);
        stat_->setTextWrap(false);
        cap_ = new GFXcanvas1(CAP_W, CAP_H);
        cap_->setFont(&FreeSansBold12pt7b);
        cap_->setTextWrap(false);
        bool bufs = true;
        for (auto& b : buf_) bufs = bufs && b;
        if (!bufs || !r->begin() ||
            xTaskCreatePinnedToCore([](void* me) { ((Stage*)me)->help(); }, "rookie-bands", 4096, this, PRIORITY, &helper_, 0) != pdPASS) {
            failed = true;
            mode = OFF;
            return false;
        }
        r->set("enter");
        return true;
    }

    void say(const std::string& s) {
        cap_->fillScreen(0);
        int16_t x, y;
        uint16_t w, h;
        cap_->getTextBounds(s.c_str(), 0, 0, &x, &y, &w, &h);
        cap_->setCursor((CAP_W - (int)w) / 2 - x, 22);
        cap_->setTextColor(1);
        cap_->print(s.c_str());
        cap_t_ = 0;
    }
    void caption() {
        cap_t_ += dt_;
        float a = cap_t_ < .2f ? cap_t_ / .2f : cap_t_ > 2.0f ? 1 - (cap_t_ - 2.0f) / .5f : 1;
        if (a <= 0) return;
        r->scene.cap = cap_->getBuffer();
        r->scene.cap_x = (r3::W - CAP_W) / 2;
        r->scene.cap_y = 404;
        r->scene.cap_w = CAP_W;
        r->scene.cap_h = CAP_H;
        r->scene.cap_c = r->text_color();
        r->scene.cap_a = a * .85f;
    }

    // At the foot of the glass: how loud, and how much is left in the battery.
    void status() {
        const int vol = speaker && speaker->ok() ? speaker->volume() : -1, bat = battery;
        if (vol < 0 && bat < 0) return;
        const int key = (vol + 1) * 1000 + (bat + 1) * 2 + (charging ? 1 : 0);
        if (key != stat_key_) {
            stat_key_ = key;
            GFXcanvas1& g = *stat_;
            g.fillScreen(0);
            char t[8] = "";
            int16_t bx, by;
            uint16_t bw = 0, bh = 0;
            if (bat >= 0) { snprintf(t, sizeof t, "%d%%", bat); g.getTextBounds(t, 0, 0, &bx, &by, &bw, &bh); }
            const int wide = (vol >= 0 ? 19 : 0) + (vol >= 0 && bat >= 0 ? 10 : 0) + (bat >= 0 ? 28 + 5 + bw + (charging ? 11 : 0) : 0);
            int x = (STAT_W - wide) / 2;
            if (vol >= 0) {                                    // a speaker, and its waves
                g.fillRect(x, 6, 4, 6, 1);
                g.fillTriangle(x + 3, 9, x + 9, 2, x + 9, 15, 1);
                if (!vol) for (int k = 0; k < 2; k++) { g.drawLine(x + 12 + k, 6, x + 17 + k, 11, 1); g.drawLine(x + 12 + k, 11, x + 17 + k, 6, 1); }
                for (int w = 0; w < 2; w++) {
                    if (vol <= w * 45) break;
                    const int q = 4 + w * 4;
                    for (int y = -q; y <= q; y++) { int d = (int)(sqrtf((float)(q * q + q - y * y)) * .75f); g.drawFastHLine(x + 10 + d, 8 + y, 2, 1); }
                }
                x += 29;
            }
            bat_x_ = -1;
            if (bat >= 0) {
                if (charging) {                                // a bolt
                    g.fillTriangle(x + 5, 1, x, 10, x + 5, 9, 1);
                    g.fillTriangle(x + 3, 16, x + 8, 7, x + 3, 8, 1);
                    x += 11;
                }
                g.drawRoundRect(x, 2, 26, 13, 3, 1);
                g.drawRoundRect(x + 1, 3, 24, 11, 2, 1);
                g.fillRect(x + 26, 6, 2, 5, 1);
                bat_x_ = x + 3;
                g.setCursor(x + 33 - bx, 15);
                g.setTextColor(1);
                g.print(t);
            }
        }
        const uint16_t c = r->text_color();
        const bool low = bat >= 0 && bat <= 15 && !charging;
        const float a = low ? .75f + .25f * sinf(millis() * .006f) : .62f;
        auto& s = r->scene;
        const int x0 = (r3::W - STAT_W) / 2;
        if (bat_x_ >= 0) {
            int w = (20 * bat + 99) / 100;
            if (w > 0) s.marks[s.marks_n++] = {nullptr, x0 + bat_x_, STAT_Y + 5, w, 7, (uint16_t)(bat > 30 ? 0x4E6C : bat > 15 ? 0xF5A5 : 0xF22B), low ? a : .85f};
        }
        s.marks[s.marks_n++] = {stat_->getBuffer(), x0, STAT_Y, STAT_W, STAT_H, c, a};
    }

    // The comic's action words, over his head.
    void letter() {
        const char* w = r->shout();
        if (!w) { said_ = nullptr; return; }
        if (w != said_) {
            said_ = w;
            word_->fillScreen(0);
            int16_t x, y;
            uint16_t ww, h;
            word_->getTextBounds(w, 0, 0, &x, &y, &ww, &h);
            word_->setCursor((WORD_W - (int)ww) / 2 - x, 32);
            word_->setTextColor(1);
            word_->print(w);
        }
        r->scene.word = word_->getBuffer();
        r->scene.word_x = (r3::W - WORD_W) / 2;
        r->scene.word_y = 26;
        r->scene.word_w = WORD_W;
        r->scene.word_h = WORD_H;
        r->scene.word_c = 0xFF87;
        r->scene.word_e = 0x0841;
    }

    static int index_of(const std::vector<std::string>& v, const std::string& s) {
        for (size_t i = 0; i < v.size(); i++) if (v[i] == s) return (int)i;
        return 0;
    }
    void dress(const std::string& l, const std::string& t) { look = l; theme = t; }

    // What he should be doing now.
    void direct(float dt, const std::string& follow) {
        dt_ = dt;
        if (look_by || theme_by) {
            auto ls = Rookie3D::looks();
            auto ts = Rookie3D::themes();
            int nl = (int)ls.size(), nt = (int)ts.size();
            look = ls[(index_of(ls, look) + look_by % nl + nl) % nl];
            theme = ts[(index_of(ts, theme) + theme_by % nt + nt) % nt];
            if (look_by && speaker) { speaker->look(look); speaker->play(cue::SIGN); }
            look_by = theme_by = 0;
            pinned = save = true;
            say(look + " / " + theme);
        }
        if (mode == REEL && state.empty()) reel(dt);
        else {
            const std::string& want = state.empty() ? (poked_ > 0 ? HAPPY : follow) : state;
            if (poke) { poke = false; poked_ = 1.7f; if (speaker) speaker->play(cue::POKE); }
            poked_ -= dt;
            std::string now = r->state();
            bool coming = now == "enter" && r->elapsed() < 1.7f && state.empty();
            if (again) { r->set(want, variant); again = false; }
            else if (now == "hidden" && want != "hidden" && want != "exit" && want != "enter") r->set("enter");
            else if (!coming && now != want && !(want == "exit" && now == "hidden") && !(want == "enter" && now == "idle")) r->set(want, variant);
        }
        if (gauge >= 0) {
            gauge_v_ = gauge / 100.0f;
            gauge_t_ = 1.8f;
            char b[20];
            if (gauge) snprintf(b, sizeof b, "volume %d", gauge); else strcpy(b, "muted");
            say(b);
            gauge = -1;
        }
        gauge_t_ -= dt;
        r->gauge(gauge_v_, r3::sat(gauge_t_ * 3));
        r->look(look);
        if (speaker) speaker->look(r->look());
        r->theme(theme);
    }

    void reel(float dt) {
        static const struct { const char* state; float s; } ACT[] = {
            {"enter", 1.8f}, {"idle", 6.5f}, {"listening", 4}, {"thinking", 4}, {"talking", 4.5f}, {"happy", 4}, {"exit", 2.4f},
            {"enter", 2.4f}, {"searching", 5}, {"websearch", 4.5f}, {"reading", 5}, {"writing", 5}, {"testing", 5.6f}, {"exit", 2.4f},
            {"enter", 2.4f}, {"exec", 5}, {"working", 4.5f}, {"spawning", 6}, {"delete", 5}, {"deploying", 5.4f}, {"exit", 2.4f},
            {"enter", 2.4f}, {"downloading", 4.5f}, {"uploading", 4.5f}, {"locking", 4.5f}, {"messaging", 5}, {"music", 6}, {"exit", 2.4f},
            {"enter", 2.4f}, {"waiting", 5}, {"loading", 4.5f}, {"confused", 4.5f}, {"error", 4}, {"sleeping", 5.5f}, {"exit", 2.4f}};
        static const char* const WEAR[][2] = {{"voxel", "stone"}, {"kawaii", "rose"}, {"comic", "stone"}, {"n64", "rook"}, {"pixel", "stone"}, {"flat", "stone"},
                                              {"wire", "stone"}, {"ascii", "matrix"}, {"none", "stone"}, {"vinyl", "stone"}, {"metal", "rook"}, {"ink", "stone"},
                                              {"voxel", "rook"}, {"kawaii", "stone"}, {"comic", "rook"}, {"n64", "gameboy"}, {"pixel", "gameboy"}, {"vinyl", "ghost"}};
        const int n = sizeof ACT / sizeof ACT[0];
        reel_t_ += dt;
        bool next = reel_i_ < 0 || reel_t_ >= ACT[reel_i_].s || poke;
        poke = false;
        if (!next) return;
        reel_i_ = (reel_i_ + 1) % n;
        reel_t_ = 0;
        bool in = !strcmp(ACT[reel_i_].state, "enter"), out = !strcmp(ACT[reel_i_].state, "exit");
        if (in) {
            if (!pinned) { dress(WEAR[wear_][0], WEAR[wear_][1]); wear_ = (wear_ + 1) % (int)(sizeof WEAR / sizeof WEAR[0]); }
            trans_ = (trans_ + 1) % 5;
            say(look);
        }
        r->set("hidden");                                 // so the same state twice starts over
        r->set(ACT[reel_i_].state, in ? trans_ : out ? (trans_ + 2) % 5 : -1);
        if (!in && !out) say(ACT[reel_i_].state);
    }

    const std::string HAPPY = "happy";
    static const int PRIORITY = 4;
    static const int CAP_W = 240, CAP_H = 32, WORD_W = 320, WORD_H = 40, STAT_W = 128, STAT_H = 18, STAT_Y = 436;
    uint16_t* buf_[4] = {nullptr, nullptr, nullptr, nullptr};
    TaskHandle_t helper_ = nullptr, me_ = nullptr;
    portMUX_TYPE mux_ = portMUX_INITIALIZER_UNLOCKED;
    volatile int next_ = r3::BANDS, sent_ = 0;             // bands taken to draw; bands handed to the panel
    volatile int ready_[4] = {0, 0, 0, 0};                 // the band (from 1) each buffer holds, drawn
    uint16_t* spare_ = nullptr;
    SemaphoreHandle_t spare_mu_ = nullptr;
    volatile uint8_t turn_ = 0;                            // quarters, clockwise
    uint16_t* shot_ = nullptr;
    volatile bool shot_busy_ = false, shot_ready_ = false;
    GFXcanvas1 *cap_ = nullptr, *word_ = nullptr, *stat_ = nullptr;
    int stat_key_ = -1, bat_x_ = -1;
    float gauge_v_ = 0, gauge_t_ = 0;
    const char* said_ = nullptr;
    float cap_t_ = 99, poked_ = 0, reel_t_ = 0, dt_ = 0;
    int reel_i_ = -1, wear_ = 0, trans_ = -1, light_ = board::LCD_BRIGHT;
    uint32_t last_ = 0;
};
