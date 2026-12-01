// The Rook voice mote: an M5Stack ATOM Echo (ESP32-PICO-D4, 4 MB) as a worker
// on the band. Hold the button and talk to the house agent; the answer is
// spoken (voice.h); the light says what it is doing (led.h). Wi-Fi, the
// enrollment and the speech server's address come over its serial port
// (scripts/remote-enroll.py) and live in NVS only.
// Pins (M5Stack's ATOM Echo): button 39 (active low, a pull-up on the board),
// light 27, microphone clock 33 and data 23, speaker BCLK 19, LRCK 33, data 22.
#include <Arduino.h>
#include <ArduinoJson.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include <stdarg.h>
#include <algorithm>
#include <string>
#include <vector>
#include "atom_manifest.h"
#include "audio.h"
#include "diag.h"
#include "led.h"
#include "netplan.h"
#include "ota.h"
#include "rc_band.h"
#include "rc_sig.h"
#include "rc_worker.h"
#include "settings.h"
#include "voice.h"

#define FW_VERSION "0.1.2"
#ifndef BUILD_MONIKER
#define BUILD_MONIKER "unknown"
#endif

static const uint8_t PIN_BUTTON = 39;
static const uint32_t LONG_MS = 600;

static rc::Worker worker;
static bool worker_on = false;
static volatile int wifi_reason = 0;
static volatile bool wifi_hold = false;        // a serial scan has the radio
static int power_step = 0;                     // netplan: transmit power, up a step after a round that failed
static std::string chat_status;
static SemaphoreHandle_t mu;

static void logf(const char* fmt, ...) {
    char b[240];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    Serial.printf("[%lu] %s\n", (unsigned long)millis(), b);
}

static led::Mode current_mode() {
    led::Mode m;
    if (ota::busy()) return led::UPDATING;
    if (voice::mode(m)) return m;
    if (!settings::enrollment().ok || settings::wifi().empty()) return led::SETUP;
    if (WiFi.status() != WL_CONNECTED) return led::WIFI;
    return worker_on && worker.hub_ok() ? led::IDLE : led::HUB;
}

static void fill_state(JsonObject r) {
    r["version"] = FW_VERSION;
    r["build"] = BUILD_MONIKER;
    r["board"] = "atom-echo";
    r["name"] = settings::name();
    r["mode"] = led::name(current_mode());
    r["uptime_s"] = (unsigned)(millis() / 1000);
    r["wifi"]["ssid"] = WiFi.SSID();
    r["wifi"]["rssi"] = WiFi.RSSI();
    r["wifi"]["ip"] = WiFi.localIP().toString();
    if (wifi_reason) r["wifi"]["reason"] = (int)wifi_reason;
    r["wifi"]["saved"] = (int)settings::wifi().size();
    r["hub"] = worker_on && worker.hub_ok();
    r["clock"] = worker_on && worker.clock_ok();
    r["heap"] = (unsigned)ESP.getFreeHeap();
    r["heap_block"] = (unsigned)ESP.getMaxAllocHeap();
    r["heap_min"] = (unsigned)ESP.getMinFreeHeap();
    r["events_sent"] = worker.events_sent();
    r["events_queued"] = (unsigned)worker.events_queued();
    r["events_dropped"] = worker.events_dropped();
    xSemaphoreTake(mu, portMAX_DELAY);
    if (!chat_status.empty()) r["status"] = chat_status;
    xSemaphoreGive(mu);
    voice::fill(r["voice"].to<JsonObject>());
    ota::fill(r["update"].to<JsonObject>());
    diag::fill(r);
}

// ---- caps -------------------------------------------------------------------

static bool cap_state(JsonObjectConst, JsonObject r, std::string&) {
    fill_state(r);
    return true;
}

static bool cap_chat(JsonObjectConst a, JsonObject r, std::string&) {
    if (a["clear"] | false) voice::hush();
    if (!a["status"].isNull()) {
        xSemaphoreTake(mu, portMAX_DELAY);
        chat_status = (a["status"] | "");
        chat_status.resize(std::min<size_t>(chat_status.size(), 120));
        xSemaphoreGive(mu);
    }
    std::string text = a["text"] | "";
    if (!text.empty()) voice::heard_chat(a["who"] | "agent", text);
    r["ok"] = true;
    return true;
}

static bool cap_say(JsonObjectConst a, JsonObject r, std::string& err) {
    std::string text = a["text"] | "";
    if (text.empty() || text.size() > 4000) { err = "bad args: text must be 1-4000 characters"; return false; }
    if (settings::kv("tts_url").empty()) { err = "no speech server set (remote-enroll.py --tts-url)"; return false; }
    voice::say(text);
    r["queued"] = true;
    return true;
}

static bool cap_tone(JsonObjectConst a, JsonObject r, std::string& err) {
    if (!voice::tone(a["hz"] | 440, a["ms"] | 400, err)) return false;
    r["queued"] = true;
    return true;
}

static bool cap_led(JsonObjectConst a, JsonObject r, std::string&) {
    if (a["auto"] | false) led::release();
    else led::hold(a["r"] | 0, a["g"] | 0, a["b"] | 0, (uint32_t)(a["seconds"] | 10) * 1000);
    r["mode"] = led::name(current_mode());
    return true;
}

static bool cap_set(JsonObjectConst a, JsonObject r, std::string&) {
    if (!a["volume"].isNull()) voice::set_volume(a["volume"] | 60);
    if (!a["gain"].isNull()) voice::set_gain(a["gain"] | 4);
    voice::fill(r);
    return true;
}

static bool cap_update(JsonObjectConst a, JsonObject r, std::string& err) {
    std::string url = a["url"] | "";
    if (!url.empty()) {
        if (!ota::start(url, a["sha256"] | "", err)) return false;
        r["started"] = true;
    }
    r["version"] = FW_VERSION;
    r["build"] = BUILD_MONIKER;
    ota::fill(r);
    return true;
}

static bool cap_coredump(JsonObjectConst a, JsonObject r, std::string& err) {
    if (a["erase"] | false) {
        if (!diag::coredump_erase(err)) return false;
        r["erased"] = true;
        return true;
    }
    size_t size = 0;
    if (!diag::coredump_size(size)) {
        r["size"] = 0;
        return true;
    }
    size_t off = (size_t)(a["offset"] | 0), len = (size_t)(a["length"] | 1536);
    std::string data;
    if (!diag::coredump_read(off, len, data, err)) return false;
    r["size"] = (unsigned)size;
    r["offset"] = (unsigned)off;
    r["length"] = (unsigned)len;
    r["data"] = data;
    return true;
}

// ---- serial: one JSON object (or a bare word) a line, answered as "@ {...}" ---

static void reply(JsonDocument& d) {
    Serial.print("@ ");
    serializeJson(d, Serial);
    Serial.println();
}

static void handle_line(const std::string& line) {
    JsonDocument in, out;
    if (line.empty()) return;
    if (line[0] == '{') {
        if (deserializeJson(in, line)) { out["ok"] = false; out["error"] = "bad json"; reply(out); return; }
    } else {
        in["cmd"] = line.c_str();
    }
    std::string cmd = in["cmd"] | "", err;
    const Enrollment& e = settings::enrollment();
    out["ok"] = true;
    if (cmd == "status") {
        fill_state(out["state"].to<JsonObject>());
        out["enrolled"] = e.ok;
        out["worker_id"] = e.worker_id;
    } else if (cmd == "key") {
        uint8_t seed[32], sec[64], pub[32];
        settings::seed(seed);
        rc::key_from_seed(seed, sec, pub);
        out["key"] = rc::pub_text(pub);
        out["name"] = settings::name();
        out["enrolled"] = e.ok;
        out["worker_id"] = e.worker_id;
        out["mac"] = WiFi.macAddress();
    } else if (cmd == "wifi") {
        std::string ssid = in["ssid"] | "";
        if (ssid.empty()) { out["ok"] = false; out["error"] = "ssid is needed"; }
        else settings::wifi_add(ssid, in["pass"] | "");
        out["networks"] = (int)settings::wifi().size();
    } else if (cmd == "wifi.clear") {
        settings::wifi_clear();
    } else if (cmd == "name") {
        settings::set_name(in["name"] | "atom");
    } else if (cmd == "enroll") {
        if (!settings::set_enrollment(in["bundle"].as<JsonObjectConst>(), in["name"] | "", err)) {
            out["ok"] = false;
            out["error"] = err;
        }
    } else if (cmd == "unenroll") {
        settings::clear_enrollment();
    } else if (cmd == "tts") {                 // the speech server: never read back with its key
        if (!in["url"].isNull()) settings::set_kv("tts_url", in["url"] | "");
        if (!in["key"].isNull()) settings::set_kv("tts_key", in["key"] | "");
        if (!in["voice"].isNull()) settings::set_kv("tts_voice", in["voice"] | "");
        voice::reload();
        out["url"] = settings::kv("tts_url");
        out["voice"] = settings::kv("tts_voice");
        out["key_set"] = !settings::kv("tts_key").empty();
    } else if (cmd == "tone") {
        if (!voice::tone(in["hz"] | 440, in["ms"] | 400, err)) { out["ok"] = false; out["error"] = err; }
    } else if (cmd == "say") {
        voice::say(in["text"] | "Hello from Rook.");
    } else if (cmd == "talk") {                // press and release the button from here (a press: start or send)
        voice::button(true);
        voice::button(false);
    } else if (cmd == "set") {
        cap_set(in.as<JsonObjectConst>(), out["levels"].to<JsonObject>(), err);
    } else if (cmd == "led") {
        cap_led(in.as<JsonObjectConst>(), out["led"].to<JsonObject>(), err);
    } else if (cmd == "probe") {               // what makes a noise? radio and light off or on, until a restart
        if (!in["radio"].isNull()) {
            wifi_hold = !(in["radio"] | true);
            if (wifi_hold) WiFi.mode(WIFI_OFF);
            else WiFi.mode(WIFI_STA);
        }
        if (!in["light"].isNull()) {
            if (in["light"] | true) led::release();
            else led::hold(0, 0, 0, 0);
        }
        out["radio"] = WiFi.getMode() != WIFI_OFF;
        out["mic_opens"] = audio::mic_opens();
        out["spk_opens"] = audio::spk_opens();
        out["uptime_s"] = (unsigned)(millis() / 1000);
        out["reset"] = diag::reset_word();
    } else if (cmd == "ota.keep") {
        ota::confirm();
    } else if (cmd == "factory") {
        settings::factory_reset();
        reply(out);
        delay(200);
        ESP.restart();
    } else if (cmd == "reboot") {
        reply(out);
        delay(200);
        ESP.restart();
    } else if (cmd == "show") {                // remote-enroll.py's words for a screen: here, the log
        std::string t = in["text"] | "";
        std::replace(t.begin(), t.end(), '\n', ' ');
        if (!t.empty()) logf("%s", t.c_str());
    } else {
        out["ok"] = false;
        out["error"] = "unknown command";
    }
    reply(out);
}

static void serial_tick() {
    static std::string line;
    while (Serial.available()) {
        char c = (char)Serial.read();
        if (c == '\n' || c == '\r') {
            handle_line(line);
            line.clear();
        } else if (line.size() < 3500) {
            line += c;
        }
    }
}

// ---- tasks --------------------------------------------------------------------

static void rook_task(void*) {
    for (;;) {
        try {
            if (worker_on && WiFi.status() == WL_CONNECTED) worker.loop();
        } catch (...) {
            logf("rook: the band loop was interrupted by an error (heap %u)", (unsigned)ESP.getFreeHeap());
        }
        vTaskDelay(pdMS_TO_TICKS(5));
    }
}

// Joins the saved networks in their order, each at its strongest access point,
// as WPA2 without PMF (the house mesh's WPA3 handshake never completes on
// these radios); a round that fails waits longer before the next (netplan.h).
static bool wifi_join() {
    WiFi.disconnect();
    vTaskDelay(pdMS_TO_TICKS(200));
    // Moderate power, as the other remotes: a full-power burst pulls on the supply the amplifier shares.
    WiFi.setTxPower((wifi_power_t)netplan::POWER[power_step]);
    int n = WiFi.scanNetworks(false, true, false, 300);
    if (n < 0) return false;
    struct Cand { std::string ssid, pass; int ch, rssi; uint8_t bssid[6]; };
    std::vector<Cand> heard;
    for (auto& net : settings::wifi()) {
        int best = -1;
        for (int i = 0; i < n; i++)
            if (settings::wifi_same(net.first, WiFi.SSID(i).c_str()) && (best < 0 || WiFi.RSSI(i) > WiFi.RSSI(best))) best = i;
        if (best < 0) continue;
        Cand c{WiFi.SSID(best).c_str(), net.second, (int)WiFi.channel(best), (int)WiFi.RSSI(best), {}};
        memcpy(c.bssid, WiFi.BSSID(best), 6);
        heard.push_back(c);
    }
    WiFi.scanDelete();
    if (heard.empty()) logf("wifi: heard %d networks, none of them saved", n);
    for (auto& c : heard) {
        logf("wifi: joining %s (ch %d, %d dBm)", c.ssid.c_str(), c.ch, c.rssi);
        WiFi.begin(c.ssid.c_str(), c.pass.c_str(), c.ch, c.bssid, false);
        wifi_config_t conf;
        if (esp_wifi_get_config(WIFI_IF_STA, &conf) == ESP_OK) {
            conf.sta.pmf_cfg.capable = false;
            conf.sta.pmf_cfg.required = false;
            esp_wifi_set_config(WIFI_IF_STA, &conf);
        }
        WiFi.setTxPower(c.rssi > -45 ? WIFI_POWER_8_5dBm
                                      : (wifi_power_t)netplan::POWER[netplan::join_step(power_step, c.rssi)]);
        esp_wifi_connect();
        for (int t = 0; t < 150 && WiFi.status() != WL_CONNECTED; t++) vTaskDelay(pdMS_TO_TICKS(100));
        if (WiFi.status() == WL_CONNECTED) return true;
        logf("wifi: %s failed (reason %d)", c.ssid.c_str(), (int)wifi_reason);
        WiFi.disconnect();
        vTaskDelay(pdMS_TO_TICKS(200));
    }
    return false;
}

static void wifi_task(void*) {
    unsigned fails = 0;
    uint32_t next = 0;
    for (;;) {
        if (WiFi.status() == WL_CONNECTED) {
            fails = 0;
            next = 0;
        } else if (!wifi_hold && !settings::wifi().empty() && (next == 0 || (int32_t)(millis() - next) >= 0)) {
            bool joined = wifi_join();
            power_step = netplan::power_step_after(power_step, joined);
            if (joined) {
                fails = 0;
                next = 0;
            } else {
                fails++;
                next = (millis() + netplan::retry_delay(fails)) | 1;
            }
        }
        vTaskDelay(pdMS_TO_TICKS(300));
    }
}

static std::string replay_blob(const rc::Gate& g) {
    std::string s;
    for (auto& r : g.replay) s += r.nonce + ":" + std::to_string((long long)r.until) + ",";
    return s;
}

static void load_replay(rc::Gate& g, const std::string& s) {
    size_t pos = 0;
    while (pos < s.size()) {
        size_t c = s.find(',', pos);
        std::string item = s.substr(pos, c - pos);
        size_t k = item.find(':');
        if (k != std::string::npos) g.replay.push_back({item.substr(0, k), atoll(item.c_str() + k + 1)});
        if (c == std::string::npos) break;
        pos = c + 1;
    }
}

static void start_worker() {
    const Enrollment& e = settings::enrollment();
    if (!e.ok) return;
    rc::WorkerConfig c;
    c.worker_id = e.worker_id;
    c.name = settings::name();
    c.description = "Rook voice mote: a button, a microphone and a speaker for the house agent";
    c.version = std::string(FW_VERSION "+atom.") + ATOM_MANIFEST_VERSION;
    c.psk = e.psk;
    c.relay = e.relay;
    c.hub = e.hub;
    c.root = e.root;
    settings::seed(c.seed);
    worker.log = [](const char* m) { logf("rook: %s", m); };
    worker.status = [](JsonObject s) { s["mode"] = led::name(current_mode()); };
    if (!worker.begin(c, ATOM_MANIFEST_JSON, "remote")) {
        logf("enrollment is unusable (hub root key or manifest); enroll again");
        return;
    }
    load_replay(worker.gate, settings::replay());
    worker.gate.on_replay_change = [] { settings::set_replay(replay_blob(worker.gate)); };
    worker.on("remote.state", cap_state);
    worker.on("remote.chat", cap_chat);
    worker.on("remote.say", cap_say);
    worker.on("remote.tone", cap_tone);
    worker.on("remote.led", cap_led);
    worker.on("remote.set", cap_set);
    worker.on("remote.update", cap_update);
    worker.on("remote.coredump", cap_coredump);
    worker_on = true;
    voice::ready(true);
}

static void button_event(const char* action, uint32_t held) {
    if (!worker_on) return;
    JsonDocument p;
    p["button"] = "talk";
    p["action"] = action;
    p["index"] = 0;
    p["held_ms"] = held;
    worker.emit("remote.button", p.as<JsonObjectConst>());
}

// GPIO39 glitches low for an instant when the radio wakes (an ESP32 erratum):
// a change counts once it has stood 30 ms.
static void button_tick() {
    static bool raw = false, down = false, told_long = false;
    static uint32_t since = 0, pressed = 0;
    uint32_t ms = millis();
    bool now = digitalRead(PIN_BUTTON) == LOW;
    if (now != raw) {
        raw = now;
        since = ms;
    }
    if (raw != down && ms - since >= 30) {
        down = raw;
        if (down) {
            pressed = ms;
            told_long = false;
            voice::button(true);
            button_event("press", 0);
        } else {
            voice::button(false);
        }
    }
    if (down && !told_long && ms - pressed >= LONG_MS) {
        told_long = true;
        button_event("long", ms - pressed);
    }
}

void setup() {
    audio::begin();                             // the lines low, and the lock made, before anything draws current or makes noise
    Serial.setRxBufferSize(4096);               // the enrollment bundle arrives as one ~1 KB line
    Serial.begin(115200);
    mu = xSemaphoreCreateMutex();
    settings::begin();
    diag::install_fault_hooks();
    diag::begin();
    rc::heap_check = diag::check;
    settings::wifi_dedupe();
    pinMode(PIN_BUTTON, INPUT);
    led::begin();
    WiFi.onEvent([](WiFiEvent_t ev, WiFiEventInfo_t info) {
        if (ev == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) wifi_reason = info.wifi_sta_disconnected.reason;
        else if (ev == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
            wifi_reason = 0;
            logf("wifi: connected to %s, ip %s", WiFi.SSID().c_str(), WiFi.localIP().toString().c_str());
        }
    });
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(false);
    WiFi.setSleep(false);                       // mains powered: no modem sleep in the audio's way
    WiFi.setHostname(settings::name().c_str());
    configTime(0, 0, "pool.ntp.org", "time.cloudflare.com");
    ota::begin([](const char* m) { logf("%s", m); }, [](const std::string&) {});
    voice::begin(&worker, logf);
    start_worker();
    xTaskCreatePinnedToCore(rook_task, "rook", 16384, nullptr, 1, nullptr, 1);
    xTaskCreatePinnedToCore(wifi_task, "wifi", 6144, nullptr, 1, nullptr, 0);
    logf("Rook voice mote %s (%s) ready; worker %s; started: %s", FW_VERSION, BUILD_MONIKER,
         worker_on ? "on" : "off (not enrolled)", diag::reset_word());
}

void loop() {
    button_tick();
    serial_tick();
    led::tick(current_mode(), voice::level());
    ota::tick(worker_on && worker.hub_ok(), false);       // a build on trial is kept only once it has reached the hub
    delay(5);
}
