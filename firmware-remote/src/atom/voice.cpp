#include "voice.h"
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_random.h>
#include <math.h>
#include <algorithm>
#include <deque>
#include <memory>
#include <vector>
#include "adpcm.h"
#include "audio.h"
#include "mic_dsp.h"
#include "rc_util.h"
#include "settings.h"
#include "wav.h"

namespace voice {

static const uint32_t RATE = 16000, MAX_SAMPLES = 30 * RATE;       // the hub hears at most 30 s
static const size_t PART = 13 * adpcm::FRAME;                      // a part event: 1742 bytes, as the others send
static const size_t HOLD_MAX = 72 * 1024, FEED_BYTES = 6000;       // held here while the hub catches up; queued there
static const uint32_t TAP_MS = 400, HOLD_MS = 600, THINK_MS = 160000, SEND_MS = 25000;

enum State : uint8_t { IDLE, LISTENING, SENDING };
static rc::Worker* worker;
static void (*logf_)(const char*, ...);
static TaskHandle_t mic_h;
static SemaphoreHandle_t mu;
static volatile bool on = false, want_stop = false;
static volatile State state = IDLE;
static volatile uint32_t started = 0, thinking_until = 0;
static volatile int lvl = 0, volume_ = 60, gain_ = 4, slot_ = -1;
static std::string last_info, last_reply;                          // under mu
static std::deque<std::string> held;                               // mic task only
static size_t held_bytes = 0;

static void note(const std::string& s) {
    xSemaphoreTake(mu, portMAX_DELAY);
    last_info = s;
    xSemaphoreGive(mu);
    logf_("voice: %s", s.c_str());
}

static bool hub() { return on && WiFi.status() == WL_CONNECTED && worker->hub_ok(); }

// Parts go to the worker's queue only as it has room: the queue drops its
// oldest when full, and a lost part is a hole in what was said.
static bool feed(const char* id, uint32_t& seq) {
    while (!held.empty() && worker->events_bytes() < FEED_BYTES) {
        JsonDocument p;
        p["id"] = id;
        p["seq"] = seq;
        p["data"] = rc::b64((const uint8_t*)held.front().data(), held.front().size());
        if (!worker->emit("remote.voice.part", p.as<JsonObjectConst>())) return false;
        seq++;
        held_bytes -= held.front().size();
        held.pop_front();
    }
    return true;
}

static void record() {
    char id[12], info[120];
    snprintf(id, sizeof id, "%08x", (unsigned)(esp_random() | 1));
    uint32_t seq = 0, samples = 0, bytes = 0;
    const char* ended = "button";
    held.clear();
    held_bytes = 0;
    if (!audio::lock(3000)) { note("the speaker did not let go"); led::fail(); return; }
    struct Closer {                           // whatever happens, the peripheral is given back
        bool open = true;
        void close() {
            if (!open) return;
            open = false;
            audio::mic_close();
            audio::unlock();
        }
        ~Closer() { close(); }
    } closer;
    if (!audio::mic_open()) { note("the microphone did not open"); led::fail(); return; }
    std::unique_ptr<int16_t[]> lr(new int16_t[adpcm::SAMPLES * 2]);
    int16_t mono[adpcm::SAMPLES];
    adpcm::Encoder enc;
    mic::Cleaner clean;
    int slot = 0;
    // The decimator settles for a moment (a big swing); then the slot is picked.
    for (int i = 0; i < 8; i++) {             // 8 x 16 ms
        size_t n = audio::mic_read(lr.get(), adpcm::SAMPLES, 300);
        if (!n) { note("the microphone gives nothing"); led::fail(); return; }
        if (i == 7) {
            slot = mic::pick_slot(lr.get(), n);
            int64_t sum = 0;
            for (size_t k = 0; k < n; k++) sum += lr[2 * k + slot];
            clean.prime((float)(sum / (int64_t)n));
        }
    }
    slot_ = slot;
    state = LISTENING;
    uint32_t t0 = millis();
    std::string part;
    part.reserve(PART);
    while (!want_stop && samples < MAX_SAMPLES) {
        size_t n = audio::mic_read(lr.get(), adpcm::SAMPLES, 500);
        if (n < adpcm::SAMPLES) {
            if (!n) { ended = "microphone"; break; }
            for (size_t k = n; k < adpcm::SAMPLES; k++) lr[2 * k + slot] = lr[2 * (n - 1) + slot];
        }
        int peak = 0, g = gain_;
        for (size_t k = 0; k < adpcm::SAMPLES; k++) {
            mono[k] = clean.one(lr[2 * k + slot], g);
            peak = std::max(peak, abs((int)mono[k]));
        }
        lvl = std::min(100, peak * 100 / 14000);
        uint8_t f[adpcm::FRAME];
        enc.frame(mono, f);
        part.append((const char*)f, sizeof f);
        samples += adpcm::SAMPLES;
        bytes += sizeof f;
        if (part.size() >= PART) {
            held_bytes += part.size();
            held.push_back(part);
            part.clear();
            if (!feed(id, seq)) { ended = "queue"; break; }
            if (held_bytes > HOLD_MAX || ESP.getMaxAllocHeap() < 16384) { ended = "the hub is not keeping up"; break; }
        }
        if (WiFi.status() != WL_CONNECTED) { ended = "Wi-Fi lost"; break; }
    }
    if (samples >= MAX_SAMPLES) ended = "30 s";
    lvl = 0;
    state = SENDING;
    closer.close();                           // the microphone is off before the sending
    if (samples < RATE / 3) { note("too short"); return; }
    if (!part.empty()) {
        held_bytes += part.size();
        held.push_back(part);
    }
    uint32_t until = millis() + SEND_MS;
    bool ok = true;
    while (!held.empty() && (ok = feed(id, seq)) && !held.empty()) {
        if ((int32_t)(millis() - until) >= 0) { ok = false; break; }
        vTaskDelay(pdMS_TO_TICKS(20));
    }
    if (!held.empty() || !ok) {
        held.clear();
        held_bytes = 0;
        note("the hub did not take it");
        led::fail();
        return;
    }
    JsonDocument p;
    p["id"] = id;
    p["parts"] = seq;
    p["bytes"] = bytes;
    p["codec"] = "adpcm16k";
    p["worker"] = settings::name();
    p["ms"] = millis() - t0;
    if (!worker->emit("remote.voice", p.as<JsonObjectConst>())) { note("the queue is full"); led::fail(); return; }
    thinking_until = (millis() + THINK_MS) | 1;
    snprintf(info, sizeof info, "sent %.1f s in %u parts (slot %d, ended by: %s)", samples / (float)RATE, (unsigned)seq, slot, ended);
    note(info);
}

// ---- the speaker ----------------------------------------------------------------

struct Item { std::string text; int hz, ms; };
static std::deque<Item> queue_;               // under mu
static volatile uint32_t epoch = 0;           // up by one: what is being said stops, what waits is gone
static TaskHandle_t say_h;
enum Saying : uint8_t { QUIET, FETCHING, SPEAKING };
static volatile Saying saying = QUIET;
static const size_t QUEUE_MAX = 40;

static bool stopped(uint32_t e) { return e != epoch; }

// The speaker, once nobody is recording. False: told to stop, or it would not open.
static bool speaker(uint32_t rate, uint32_t e) {
    while (started && !stopped(e)) vTaskDelay(pdMS_TO_TICKS(20));
    if (stopped(e) || !audio::lock(3000)) return false;
    if (stopped(e) || !audio::spk_open(rate)) {
        audio::unlock();
        return false;
    }
    saying = SPEAKING;
    return true;
}

static void speaker_done() {
    audio::spk_close();
    audio::unlock();
    saying = QUIET;
}

static void play_tone(int hz, int ms, uint32_t e) {
    const uint32_t rate = 24000;
    if (!speaker(rate, e)) return;
    int16_t b[64];
    uint32_t n = rate / 1000 * ms, ramp = rate / 100;
    for (uint32_t i = 0; i < n && !stopped(e);) {
        size_t k = std::min<uint32_t>(64, n - i);
        for (size_t j = 0; j < k; j++, i++) {
            uint32_t edge = std::min(i, n - i);
            float a = edge < ramp ? (float)edge / ramp : 1.0f;
            b[j] = (int16_t)(20000 * a * sinf(6.2831853f * (float)((uint64_t)hz * i % rate) / rate));
        }
        if (audio::spk_write(b, k, volume_) < k) break;
    }
    speaker_done();
}

// One piece of text: the speech server's POST /api/voice (text in, WAV out, as
// it makes it for the phone app), played as it arrives. "" or why not; again:
// the server is busy (503), ask once more.
static std::string fetch_and_play(const std::string& text, uint32_t e, bool& again) {
    again = false;
    std::string base = settings::kv("tts_url"), key = settings::kv("tts_key"), vc = settings::kv("tts_voice");
    while (!base.empty() && base.back() == '/') base.pop_back();
    bool tls = base.rfind("https://", 0) == 0;
    if (!tls && base.rfind("http://", 0) != 0) return "no speech server set";
    if (WiFi.status() != WL_CONNECTED) return "no Wi-Fi";
    saying = FETCHING;
    JsonDocument d;
    d["text"] = text;
    if (!vc.empty()) d["voice"] = vc;
    String body;
    serializeJson(d, body);
    std::unique_ptr<WiFiClient> c;
    if (tls) {
        auto* sc = new WiFiClientSecure();
        c.reset(sc);
        sc->setInsecure();                    // the voice server signs its own certificate, as the hub's plugin has it
        sc->setHandshakeTimeout(15);
    } else {
        c.reset(new WiFiClient());
    }
    HTTPClient http;
    http.setReuse(false);
    http.useHTTP10(true);                     // no chunks: the body is the WAV as it is
    http.setConnectTimeout(8000);
    http.setTimeout(40000);                   // it answers once the speech is made (25 s at most)
    if (!http.begin(*c, (base + "/api/voice").c_str())) return "bad speech server address";
    http.addHeader("Content-Type", "application/json");
    if (!key.empty()) http.addHeader("Authorization", (std::string("Bearer ") + key).c_str());
    int code = http.POST(body);
    if (stopped(e)) { http.end(); return ""; }
    if (code != 200) {
        again = code == 503;
        std::string why = code < 0 ? std::string("speech server: ") + HTTPClient::errorToString(code).c_str()
                                   : "speech server: HTTP " + std::to_string(code);
        http.end();
        return why;
    }
    WiFiClient* in = http.getStreamPtr();
    wav::Header h;
    std::unique_ptr<uint8_t[]> buf(new uint8_t[2048]);
    static int16_t mono[512];                 // (the one task; off its stack, which TLS needs)
    std::string err;
    bool open = false;
    uint32_t left = 0, last = millis();
    size_t have = 0;                          // bytes in buf not yet played
    while (!stopped(e)) {
        int av = in->available();
        if (av <= 0) {
            if (!in->connected()) { if (!h.ready || left) err = "the speech broke off"; break; }
            if (millis() - last > 10000) { err = "the speech stalled"; break; }
            vTaskDelay(pdMS_TO_TICKS(5));
            continue;
        }
        size_t want = std::min<size_t>(av, 2048 - have);
        if (h.ready) want = std::min<size_t>(want, left - have);
        int got = in->read(buf.get() + have, want);
        if (got <= 0) { vTaskDelay(pdMS_TO_TICKS(5)); continue; }
        last = millis();
        have += got;
        if (!h.ready) {
            size_t used = h.feed(buf.get(), have);
            if (h.bad) { err = "the speech is not 16-bit PCM WAV"; break; }
            memmove(buf.get(), buf.get() + used, have - used);
            have -= used;
            if (!h.ready) continue;
            left = h.data;
            if (!left) break;
            have = std::min<size_t>(have, left);
            if (!speaker(h.rate, e)) { if (!stopped(e)) err = "the speaker did not open"; break; }
            open = true;
        }
        size_t frame = 2 * h.channels, at = 0;
        while (have - at >= frame && !stopped(e)) {
            size_t n = std::min<size_t>(512, (have - at) / frame);
            const uint8_t* p = buf.get() + at;
            for (size_t i = 0; i < n; i++, p += frame) {
                int v = (int16_t)(p[0] | p[1] << 8);
                if (h.channels == 2) v = (v + (int16_t)(p[2] | p[3] << 8)) / 2;
                mono[i] = (int16_t)v;
            }
            if (audio::spk_write(mono, n, volume_) < n) { err = "the speaker stopped taking sound"; break; }
            at += n * frame;
        }
        memmove(buf.get(), buf.get() + at, have - at);
        have -= at;
        left -= std::min<uint32_t>(left, (uint32_t)at);
        if (!err.empty() || left < frame) break;
    }
    if (open) speaker_done();
    http.end();
    return err;
}

static void say_task(void*) {
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        for (;;) {
            Item it;
            uint32_t e;
            xSemaphoreTake(mu, portMAX_DELAY);
            bool any = !queue_.empty();
            if (any) {
                it = queue_.front();
                queue_.pop_front();
            }
            e = epoch;
            xSemaphoreGive(mu);
            if (!any) break;
            std::string err;
            try {
                if (it.hz) {
                    play_tone(it.hz, it.ms, e);
                } else {
                    bool again = true;
                    for (int tries = 0; tries < 4 && again && !stopped(e); tries++) {
                        if (tries) vTaskDelay(pdMS_TO_TICKS(1500));
                        err = fetch_and_play(it.text, e, again);
                    }
                }
            } catch (...) {
                err = "out of memory";
            }
            if (!err.empty() && !stopped(e)) {
                note(err);
                led::fail();
                hush();                       // the rest of it would fail the same way
            }
        }
        saying = QUIET;
    }
}

static void push(const Item& it) {
    xSemaphoreTake(mu, portMAX_DELAY);
    if (queue_.size() < QUEUE_MAX) queue_.push_back(it);
    xSemaphoreGive(mu);
    xTaskNotifyGive(say_h);
}

static void mic_task(void*) {
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        try {
            record();
        } catch (...) {
            held.clear();
            held_bytes = 0;
            logf_("voice: out of memory (heap %u)", (unsigned)ESP.getFreeHeap());
            led::fail();
        }
        lvl = 0;
        state = IDLE;
        started = 0;
    }
}

void begin(rc::Worker* w, void (*log)(const char*, ...)) {
    worker = w;
    logf_ = log;
    mu = xSemaphoreCreateMutex();
    std::string v = settings::kv("vol"), g = settings::kv("gain");
    if (!v.empty()) volume_ = atoi(v.c_str());
    if (!g.empty()) gain_ = atoi(g.c_str());
    audio::begin();
    xTaskCreatePinnedToCore(mic_task, "mic", 8192, nullptr, 4, &mic_h, 1);
    xTaskCreatePinnedToCore(say_task, "say", 12288, nullptr, 3, &say_h, 1);
}

void ready(bool r) { on = r; }

void button(bool down) {
    uint32_t ms = millis();
    if (started) {                            // recording (or about to)
        if (state == SENDING) return;
        if (down ? ms - started > TAP_MS : ms - started > HOLD_MS) want_stop = true;
        return;
    }
    if (!down) return;
    hush();
    if (!hub()) {
        logf_("voice: no hub to talk to");
        led::fail();
        return;
    }
    want_stop = false;
    thinking_until = 0;
    started = ms | 1;
    xTaskNotifyGive(mic_h);
}

bool busy() { return started != 0 || saying != QUIET; }

bool mode(led::Mode& m) {
    if (state == LISTENING) m = led::LISTENING;
    else if (state == SENDING) m = led::SENDING;
    else if (saying == SPEAKING) m = led::SPEAKING;
    else if (saying == FETCHING) m = led::FETCHING;
    else if (thinking_until && (int32_t)(millis() - thinking_until) < 0) m = led::THINKING;
    else return false;
    return true;
}

int level() { return lvl; }

void heard_chat(const std::string& who, const std::string& text) {
    if (who == "agent") {
        thinking_until = 0;
        xSemaphoreTake(mu, portMAX_DELAY);
        last_reply = text;
        xSemaphoreGive(mu);
        logf_("agent: %s", text.c_str());
        say(text);
    } else if (who == "you") {                // what the hub heard: the answer is on its way
        logf_("heard: %s", text.c_str());
        if (thinking_until) thinking_until = (millis() + THINK_MS) | 1;
    } else {
        thinking_until = 0;
        logf_("note: %s", text.c_str());
        led::fail();
    }
}

void say(const std::string& text) {
    for (auto& p : wav::pieces(text)) push({p, 0, 0});
}

void hush() {
    xSemaphoreTake(mu, portMAX_DELAY);
    epoch = epoch + 1;
    queue_.clear();
    xSemaphoreGive(mu);
}

bool tone(int hz, int ms, std::string& err) {
    if (hz < 100 || hz > 4000 || ms < 20 || ms > 3000) { err = "bad args: hz 100-4000, ms 20-3000"; return false; }
    push({"", hz, ms});
    return true;
}

void reload() { hush(); }

void fill(JsonObject o) {
    o["volume"] = (int)volume_;
    o["gain"] = (int)gain_;
    o["mic_opens"] = audio::mic_opens();
    o["spk_opens"] = audio::spk_opens();
    if (slot_ >= 0) o["mic_slot"] = (int)slot_;
    xSemaphoreTake(mu, portMAX_DELAY);
    if (!last_info.empty()) o["last"] = last_info;
    if (!last_reply.empty()) o["reply"] = last_reply;
    xSemaphoreGive(mu);
    o["tts_set"] = !settings::kv("tts_url").empty();
}

void set_volume(int v) {
    volume_ = std::max(0, std::min(100, v));
    settings::set_kv("vol", std::to_string(volume_));
}

void set_gain(int g) {
    gain_ = std::max(1, std::min(32, g));
    settings::set_kv("gain", std::to_string(gain_));
}

}  // namespace voice
