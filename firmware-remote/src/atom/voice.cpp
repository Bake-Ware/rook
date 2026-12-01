#include "voice.h"
#include <WiFi.h>
#include <esp_random.h>
#include <algorithm>
#include <deque>
#include <memory>
#include <vector>
#include "adpcm.h"
#include "audio.h"
#include "mic_dsp.h"
#include "rc_util.h"
#include "settings.h"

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

bool busy() { return started != 0; }

bool mode(led::Mode& m) {
    if (state == LISTENING) m = led::LISTENING;
    else if (state == SENDING) m = led::SENDING;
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

void say(const std::string&) {}
void hush() {}
bool tone(int, int, std::string& err) { err = "not in this build"; return false; }
void reload() {}

void fill(JsonObject o) {
    o["volume"] = (int)volume_;
    o["gain"] = (int)gain_;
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
