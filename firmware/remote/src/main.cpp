// The Rook remote on Rook Core, for the XIAO ESP32-S3 the 0.5 remote runs on: 11 buttons on a
// PCF8574 and free GPIOs, an SSD1306 128x32 held upright, Wi-Fi. This file is the board:
// Wi-Fi, NVS, the screen, the buttons, the firmware slots (esp_ota, with the bootloader's
// rollback) and TLS. What the remote does is remoteapp; how it speaks to the hub is rookcore.
//
//   I2C SDA GPIO5, SCL GPIO6; PCF8574 at 0x20, SSD1306 at 0x3C. Free GPIOs 1 2 3 4 7 8 9 43 44.
//
// Settings: the 0.5 firmware's NVS namespaces ("rook-remote": seed, wifi, wifi_last, name,
// targets, target, rot, enroll; "rook-buttons": layout), read and written in its formats, and
// "rook-core" for this firmware's own (link_secret, identity, hub, token, trial_s).
//
// A serial console (115200) sets it up: "wifi <ssid> <password>", "hub <url>", "name <name>",
// "token <join token>", "status", "restart".
#include <Arduino.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <esp_ota_ops.h>
#include <esp_random.h>
#include <esp_timer.h>
#include <lwip/etharp.h>
#include <lwip/netif.h>
#include <lwip/priv/tcpip_priv.h>
#include <lwip/tcpip.h>

#include "rc_mark.h"
#include "rc_worker.h"
#include "remote_app.h"

#ifndef ROOK_FW_VERSION
#define ROOK_FW_VERSION "1.0.0"
#endif
#ifndef ROOK_KIND
#define ROOK_KIND "remote-xiao-esp32s3"
#endif
#ifndef ROOK_HUB
#define ROOK_HUB ""
#endif

RC_FIRMWARE_MARK(ROOK_KIND, ROOK_FW_VERSION)

// A new build is kept only once it reaches a Rook Core hub (remote::App::reached), not as soon
// as it boots, which is what the Arduino core would do otherwise.
extern "C" bool verifyRollbackLater() { return true; }

static const uint8_t PCF = 0x20, OLED = 0x3C;
static const int SDA_PIN = 5, SCL_PIN = 6;
static const uint32_t TASK_STACK = 12288, WORKER_STACK = 20480;

static SemaphoreHandle_t log_mu;

static void say(const std::string& line) {
    xSemaphoreTake(log_mu, portMAX_DELAY);
    Serial.printf("[%lu] %s\n", (unsigned long)millis(), line.c_str());
    xSemaphoreGive(log_mu);
}

static uint64_t now_ms() { return (uint64_t)(esp_timer_get_time() / 1000); }

// ---- tasks ----------------------------------------------------------------------------

static void spawn_task(std::function<void()> fn, const char* name, uint32_t stack) {
    auto* f = new std::function<void()>(std::move(fn));
    xTaskCreate(
        [](void* p) {
            auto* g = (std::function<void()>*)p;
            (*g)();
            delete g;
            vTaskDelete(nullptr);
        },
        name, stack, f, 1, nullptr);
}

// ---- the network ----------------------------------------------------------------------

class EspConn : public rc::Conn {
public:
    explicit EspConn(WiFiClient* c) : c_(c) {}
    ~EspConn() override { close(); }
    bool write(const uint8_t* p, size_t n) override {
        size_t off = 0;
        while (off < n) {
            size_t w = c_->write(p + off, n - off);
            if (w == 0) {
                if (!c_->connected()) return false;
                delay(1);
                continue;
            }
            off += w;
        }
        return true;
    }
    int read(uint8_t* buf, size_t n, uint32_t wait_ms) override {
        uint32_t start = millis();
        while (true) {
            int a = c_->available();
            if (a > 0) {
                int got = c_->read(buf, n < (size_t)a ? n : (size_t)a);
                return got > 0 ? got : -1;
            }
            if (!c_->connected()) return -1;
            if (millis() - start >= wait_ms) return 0;
            delay(1);
        }
    }
    void close() override {
        if (c_) c_->stop();
        c_.reset();
    }

private:
    std::unique_ptr<WiFiClient> c_;
};

class EspDialer : public rc::Dialer {
public:
    rc::Conn* dial(const std::string& host, uint16_t port, bool tls, std::string& err) override {
        WiFiClient* c;
        if (tls) {
            auto* s = new WiFiClientSecure();
            // The hub is known by its key, not its certificate: the approval is signed by the
            // hub key and every link is signed by it (docs/link-design.md 2). A build that sets
            // ROOK_CA_PEM checks the certificate as well (docs/firmware.md, "TLS").
#ifdef ROOK_CA_PEM
            s->setCACert(ROOK_CA_PEM);
#else
            s->setInsecure();
#endif
            c = s;
        } else {
            c = new WiFiClient();
        }
        if (!c->connect(host.c_str(), port)) {
            delete c;
            err = "cannot connect to " + host + ":" + std::to_string(port);
            return nullptr;
        }
        c->setNoDelay(true);
        return new EspConn(c);
    }
    uint64_t ms() override { return now_ms(); }
    void random(uint8_t* out, size_t n) override { esp_fill_random(out, n); }
};

// ---- settings: NVS, in the 0.5 firmware's namespaces and formats -----------------------

class Nvs : public remote::Prefs {
public:
    Nvs() { mu_ = xSemaphoreCreateRecursiveMutex(); }
    std::string get(const char* ns, const char* key) override {
        Lock l(this);
        Preferences p;
        if (!p.begin(ns, true)) return "";
        std::string v = p.isKey(key) ? std::string(p.getString(key, "").c_str()) : "";
        p.end();
        return v;
    }
    void put(const char* ns, const char* key, const std::string& value) override {
        Lock l(this);
        Preferences p;
        p.begin(ns, false);
        p.putString(key, value.c_str());
        p.end();
    }
    void erase(const char* ns, const char* key) override {
        Lock l(this);
        Preferences p;
        p.begin(ns, false);
        p.remove(key);
        p.end();
    }
    int get_int(const char* ns, const char* key, int fallback) override {
        Lock l(this);
        Preferences p;
        if (!p.begin(ns, true)) return fallback;
        int v = p.getInt(key, fallback);
        p.end();
        return v;
    }
    void put_int(const char* ns, const char* key, int value) override {
        Lock l(this);
        Preferences p;
        p.begin(ns, false);
        p.putInt(key, value);
        p.end();
    }
    bool get_bytes(const char* ns, const char* key, uint8_t* out, size_t n) override {
        Lock l(this);
        Preferences p;
        if (!p.begin(ns, true)) return false;
        bool ok = p.getBytesLength(key) == n && p.getBytes(key, out, n) == n;
        p.end();
        return ok;
    }
    void put_bytes(const char* ns, const char* key, const uint8_t* data, size_t n) override {
        Lock l(this);
        Preferences p;
        p.begin(ns, false);
        p.putBytes(key, data, n);
        p.end();
    }

private:
    SemaphoreHandle_t mu_;
    struct Lock {
        Nvs* n;
        explicit Lock(Nvs* x) : n(x) { xSemaphoreTakeRecursive(n->mu_, portMAX_DELAY); }
        ~Lock() { xSemaphoreGiveRecursive(n->mu_); }
    };
};

class CoreStore : public rc::Store {
public:
    explicit CoreStore(Nvs& n) : n_(n) {}
    std::string get(const char* key) override { return n_.get("rook-core", key); }
    void put(const char* key, const std::string& v) override { n_.put("rook-core", key, v); }
    void erase(const char* key) override { n_.erase("rook-core", key); }

private:
    Nvs& n_;
};

// ---- the screen ---------------------------------------------------------------------------

class Oled : public remote::Canvas {
public:
    Adafruit_SSD1306 d{128, 32, &Wire, -1};
    bool ok = false;
    SemaphoreHandle_t mu = xSemaphoreCreateMutex();
    bool begin(int rotation) {
        ok = d.begin(SSD1306_SWITCHCAPVCC, OLED);
        if (ok) {
            d.setRotation(rotation & 3);
            d.setTextWrap(false);
            d.clearDisplay();
            d.display();
        }
        return ok;
    }
    int columns() override { return d.width() / 6; }
    int rows() override { return d.height() / 8; }
    void draw(const std::vector<std::string>& lines, int hl) override {
        if (!ok) return;
        xSemaphoreTake(mu, portMAX_DELAY);
        d.clearDisplay();
        d.setTextSize(1);
        for (int i = 0; i < (int)lines.size() && i < rows(); i++) {
            if (i == hl) {
                d.fillRect(0, i * 8, d.width(), 8, SSD1306_WHITE);
                d.setTextColor(SSD1306_BLACK);
            } else {
                d.setTextColor(SSD1306_WHITE);
            }
            d.setCursor(0, i * 8);
            d.print(lines[i].c_str());
        }
        d.display();
        xSemaphoreGive(mu);
    }
};

// ---- the firmware slots: esp_ota, and the bootloader's rollback (U5) ------------------------

class OtaSlots : public remote::Slots {
public:
    std::string running() override {
        const esp_partition_t* p = esp_ota_get_running_partition();
        return p ? p->label : "?";
    }
    size_t room() override {
        const esp_partition_t* p = esp_ota_get_next_update_partition(nullptr);
        return p ? p->size : 0;
    }
    bool trial() override {
        esp_ota_img_states_t st;
        const esp_partition_t* p = esp_ota_get_running_partition();
        return p && esp_ota_get_state_partition(p, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY;
    }
    bool begin(size_t size, std::string& err) override {
        abort();
        next_ = esp_ota_get_next_update_partition(nullptr);
        if (!next_) { err = "this device has no spare firmware slot"; return false; }
        if (size > next_->size) {
            err = "the build (" + std::to_string(size) + " bytes) is bigger than the spare slot (" +
                  std::to_string(next_->size) + ")";
            return false;
        }
        esp_err_t e = esp_ota_begin(next_, size, &h_);
        if (e != ESP_OK) { err = std::string("the spare slot could not be opened: ") + esp_err_to_name(e); return false; }
        open_ = true;
        return true;
    }
    bool write(const uint8_t* data, size_t n, std::string& err) override {
        if (!open_) { err = "no update is open"; return false; }
        esp_err_t e = esp_ota_write(h_, data, n);
        if (e != ESP_OK) { err = std::string("the flash write failed: ") + esp_err_to_name(e); return false; }
        return true;
    }
    bool finish(std::string& err) override {
        if (!open_) { err = "no update is open"; return false; }
        open_ = false;
        esp_err_t e = esp_ota_end(h_);              // checks the image is one for this chip
        if (e != ESP_OK) { err = std::string("not a build for this board: ") + esp_err_to_name(e); return false; }
        e = esp_ota_set_boot_partition(next_);
        if (e != ESP_OK) { err = std::string("could not boot it next: ") + esp_err_to_name(e); return false; }
        return true;
    }
    void abort() override {
        if (open_) esp_ota_abort(h_);
        open_ = false;
    }
    void keep() override { esp_ota_mark_app_valid_cancel_rollback(); }
    void back() override { esp_ota_mark_app_invalid_rollback_and_reboot(); }

private:
    const esp_partition_t* next_ = nullptr;
    esp_ota_handle_t h_ = 0;
    bool open_ = false;
};

// ---- the buttons ------------------------------------------------------------------------------
// Each scan looks for a button wired any of three ways, keyed as the 0.5 firmware keyed them so
// a saved layout means the same buttons: "P3" an expander line to ground, "G2" a GPIO to
// ground, "0-2" two expander lines joined (seen from both ends, which rejects radio noise on
// the expander's weak pull-ups). Debounced: 5 scans to be down, 8 to be up; "long" once held
// 600 ms, otherwise "press" on release.

class Scanner {
public:
    std::function<void(const std::string&, const char*, uint32_t)> fire;
    std::vector<std::string> held;

    bool begin() {
        for (int g : GP) pinMode(g, INPUT_PULLUP);
        return out(0xFF);
    }
    void poll() {
        if (!out(0xFF)) return;
        delayMicroseconds(40);
        int idle = in();
        if (idle < 0) return;
        uint8_t gnd = (uint8_t)~idle;
        bool seen[8][8] = {};
        for (int a = 0; a < 8; a++) {
            if (gnd & (1 << a)) continue;
            if (!out(0xFF & ~(1 << a))) { out(0xFF); return; }
            delayMicroseconds(40);
            int v = in();
            if (v < 0) { out(0xFF); return; }
            for (int b = 0; b < 8; b++)
                if (b != a && !(gnd & (1 << b)) && !(v & (1 << b))) seen[a][b] = true;
        }
        out(0xFF);
        uint32_t ms = millis();
        std::vector<std::string> now;
        for (int i = 0; i < 8; i++) step(line_[i], gnd & (1 << i), ms, "P" + std::to_string(i), now);
        for (int i = 0; i < NG; i++) step(gpio_[i], !digitalRead(GP[i]), ms, "G" + std::to_string(GP[i]), now);
        for (int a = 0; a < 8; a++)
            for (int b = a + 1; b < 8; b++)
                step(pair_[a][b], seen[a][b] && seen[b][a], ms, std::to_string(a) + "-" + std::to_string(b), now);
        held.swap(now);
    }

private:
    struct S { int seen = 0, missing = 0; bool down = false, long_sent = false; uint32_t since = 0; };
    static constexpr int GP[] = {1, 2, 3, 4, 7, 8, 9, 43, 44};
    static constexpr int NG = sizeof(GP) / sizeof(GP[0]);
    S line_[8], gpio_[NG], pair_[8][8];

    bool out(uint8_t v) {
        Wire.beginTransmission(PCF);
        Wire.write(v);
        return Wire.endTransmission() == 0;
    }
    int in() {
        if (Wire.requestFrom(PCF, (uint8_t)1) != 1) return -1;
        return Wire.read();
    }
    void step(S& s, bool active, uint32_t ms, const std::string& key, std::vector<std::string>& now) {
        if (active) {
            s.missing = 0;
            if (!s.down && ++s.seen >= 5) { s.down = true; s.since = ms; s.long_sent = false; }
            if (s.down && !s.long_sent && ms - s.since >= 600) {
                s.long_sent = true;
                if (fire) fire(key, "long", ms - s.since);
            }
        } else {
            s.seen = 0;
            if (s.down && ++s.missing >= 8) {
                s.down = false;
                if (!s.long_sent && fire) fire(key, "press", ms - s.since);
            }
        }
        if (s.down) now.push_back(key);
    }
};
constexpr int Scanner::GP[];

// ---- the gateway's MAC (B2), read from lwIP's ARP table on its own thread ------------------------

struct GatewayCall {
    tcpip_api_call_data base;
    uint8_t mac[6];
    bool ok;
};

static err_t gateway_lookup(tcpip_api_call_data* d) {
    auto* c = (GatewayCall*)d;
    netif* n = netif_default;
    if (!n || ip4_addr_isany_val(*netif_ip4_gw(n))) return ERR_IF;
    eth_addr* e = nullptr;
    const ip4_addr_t* ip = nullptr;
    if (etharp_find_addr(n, netif_ip4_gw(n), &e, &ip) >= 0 && e) {
        memcpy(c->mac, e->addr, 6);
        c->ok = true;
    }
    return ERR_OK;
}

// ---- the board ----------------------------------------------------------------------------------

class Remote : public remote::Board, public rc::Device {
public:
    Nvs nvs;
    CoreStore store_{nvs};
    Oled oled;
    OtaSlots ota;
    EspDialer net;
    Scanner buttons;
    remote::App* app = nullptr;
    std::string name;
    volatile bool wifi_dirty = false;

    remote::Prefs& prefs() override { return nvs; }
    remote::Canvas& canvas() override { return oled; }
    remote::Slots& slots() override { return ota; }
    rc::Dialer& dialer() override { return net; }
    std::string wifi_ssid() override { return WiFi.status() == WL_CONNECTED ? std::string(WiFi.SSID().c_str()) : ""; }
    int wifi_rssi() override { return WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0; }
    std::string ip() override { return WiFi.status() == WL_CONNECTED ? std::string(WiFi.localIP().toString().c_str()) : ""; }
    void wifi_changed() override { wifi_dirty = true; }
    uint64_t ms() override { return now_ms(); }
    void sleep(uint32_t ms) override { vTaskDelay(pdMS_TO_TICKS(ms ? ms : 1)); }
    uint32_t heap() override { return ESP.getFreeHeap(); }
    void restart() override { ESP.restart(); }
    void spawn(std::function<void()> fn) override { spawn_task(std::move(fn), "rook-task", TASK_STACK); }
    void log(const std::string& line) override { say(line); }
    std::string version() override { return ROOK_FW_VERSION; }
    std::string kind() override { return ROOK_KIND; }

    rc::Store& store() override { return store_; }
    void seed(uint8_t out[32]) override {
        if (nvs.get_bytes("rook-remote", "seed", out, 32)) return;      // the 0.5 firmware's key, kept
        esp_fill_random(out, 32);
        nvs.put_bytes("rook-remote", "seed", out, 32);
    }
    void spawn(std::function<void()> fn, const char* n) override { spawn_task(std::move(fn), n, TASK_STACK); }
    void facts(JsonObject f) override {
        f["os"] = "esp32";
        f["arch"] = "xtensa-esp32s3";
        f["hostname"] = name;
        f["form"] = "esp32";
        f["version"] = version();
        f["board"] = "seeed_xiao_esp32s3";
    }
    void health(JsonObject h) override {
        h["heap_free"] = ESP.getFreeHeap();
        h["uptime"] = (double)now_ms() / 1000.0;
        h["rssi"] = wifi_rssi();
    }
    std::string gateway_mac() override {
        if (WiFi.status() != WL_CONNECTED) return "";
        GatewayCall c{};
        if (tcpip_api_call(gateway_lookup, &c.base) != ERR_OK || !c.ok) return "";
        char b[18];
        snprintf(b, sizeof b, "%02x:%02x:%02x:%02x:%02x:%02x", c.mac[0], c.mac[1], c.mac[2], c.mac[3], c.mac[4], c.mac[5]);
        return b;
    }
    std::vector<std::string> macs() override {
        String m = WiFi.macAddress();
        m.toLowerCase();
        return {std::string(m.c_str())};
    }
    bool online() override { return WiFi.status() == WL_CONNECTED; }
    void state(const std::string& s) override {
        if (app) app->worker_state(s);
    }
    void reached() override {
        if (app) app->reached();
    }
};

static Remote board;
static rc::Worker* worker;
static remote::App* app;

// ---- Wi-Fi: the networks the 0.5 firmware saved, the last one used first ---------------------------

static void wifi_task() {
    uint32_t wait = 0;
    while (true) {
        if (WiFi.status() == WL_CONNECTED && !board.wifi_dirty) {
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }
        board.wifi_dirty = false;
        JsonDocument d;
        deserializeJson(d, board.nvs.get("rook-remote", "wifi"));
        std::vector<std::pair<std::string, std::string>> nets;
        std::string last = board.nvs.get("rook-remote", "wifi_last");
        for (JsonObjectConst n : d.as<JsonArrayConst>()) {
            std::string ssid = n["ssid"] | "", pass = n["pass"] | "";
            if (ssid == last) nets.insert(nets.begin(), {ssid, pass});
            else nets.push_back({ssid, pass});
        }
        if (nets.empty()) {
            vTaskDelay(pdMS_TO_TICKS(2000));
            continue;
        }
        bool joined = false;
        for (auto& n : nets) {
            say("wifi: joining " + n.first);
            WiFi.disconnect();
            WiFi.begin(n.first.c_str(), n.second.c_str());
            uint32_t start = millis();
            while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) vTaskDelay(pdMS_TO_TICKS(100));
            if (WiFi.status() == WL_CONNECTED) {
                board.nvs.put("rook-remote", "wifi_last", n.first);
                say("wifi: on " + n.first + " as " + board.ip());
                joined = true;
                break;
            }
        }
        if (joined) {
            wait = 0;
            board.wifi_dirty = false;
        } else {
            wait = wait ? (wait * 2 > 30000 ? 30000 : wait * 2) : 1000;
            vTaskDelay(pdMS_TO_TICKS(wait));
        }
    }
}

// ---- the serial console ------------------------------------------------------------------------------

static void console(const std::string& line) {
    size_t sp = line.find(' ');
    std::string verb = line.substr(0, sp), rest = sp == std::string::npos ? "" : line.substr(sp + 1);
    if (verb == "wifi" && !rest.empty()) {
        size_t s2 = rest.find(' ');
        std::string ssid = rest.substr(0, s2), pass = s2 == std::string::npos ? "" : rest.substr(s2 + 1);
        JsonDocument d;
        deserializeJson(d, board.nvs.get("rook-remote", "wifi"));
        JsonDocument out;
        JsonArray a = out.to<JsonArray>();
        JsonObject first = a.add<JsonObject>();
        first["ssid"] = ssid;
        first["pass"] = pass;
        for (JsonObjectConst n : d.as<JsonArrayConst>())
            if (std::string(n["ssid"] | "") != ssid) a.add(n);
        std::string j;
        serializeJson(out, j);
        board.nvs.put("rook-remote", "wifi", j);
        board.wifi_changed();
        say("saved Wi-Fi " + ssid);
    } else if (verb == "hub" && !rest.empty()) {
        board.nvs.put("rook-core", "hub", rest);
        say("hub saved: " + rest + "; restarting");
        delay(300);
        ESP.restart();
    } else if (verb == "name" && !rest.empty()) {
        board.nvs.put("rook-remote", "name", rest);
        say("name saved: " + rest + "; restarting");
        delay(300);
        ESP.restart();
    } else if (verb == "token" && !rest.empty()) {
        board.nvs.put("rook-core", "token", rest);
        say("join token saved; restarting");
        delay(300);
        ESP.restart();
    } else if (verb == "status") {
        say("Rook remote " ROOK_FW_VERSION " (" ROOK_KIND ") on " + board.ota.running() + "; key " + worker->key_hex() +
            "; hub " + worker->hub() + "; " + worker->status() + "; wifi " + board.wifi_ssid() + " " + board.ip());
    } else if (verb == "restart") {
        ESP.restart();
    } else if (!verb.empty()) {
        say("commands: wifi <ssid> <password> | hub <url> | name <name> | token <join token> | status | restart");
    }
}

// The hub: the one saved here, else the one this build names, else the address the 0.5 firmware
// enrolled with (its "enroll" url), which a switchover keeps pointing at the hub (docs/switchover.md).
static std::string hub_url() {
    std::string h = board.nvs.get("rook-core", "hub");
    if (!h.empty()) return h;
    if (ROOK_HUB[0]) return ROOK_HUB;
    JsonDocument d;
    if (!deserializeJson(d, board.nvs.get("rook-remote", "enroll"))) return d["url"] | "";
    return "";
}

void setup() {
    log_mu = xSemaphoreCreateMutex();
    Serial.begin(115200);
    Wire.begin(SDA_PIN, SCL_PIN);
    Wire.setClock(400000);
    board.oled.begin(board.nvs.get_int("rook-remote", "rot", 3));
    if (!board.buttons.begin()) say("buttons: no PCF8574 at 0x20");
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);

    worker = new rc::Worker(board);
    app = new remote::App(board, *worker);
    board.app = app;
    board.name = app->name();
    app->begin();
    std::string hub = hub_url();
    worker->begin(hub, board.name, board.nvs.get("rook-core", "token"));
    // The build's marks (rc_mark.h), read here so the linker keeps them in the image.
    say(std::string(rc_firmware_mark) + " " + (rc_firmware_mark + strlen(rc_firmware_mark) + 1));
    say("Rook remote " ROOK_FW_VERSION " on " + board.ota.running() + "; key " + worker->key_hex() +
        (hub.empty() ? "; no hub set: type  hub <url>" : "; hub " + hub));

    board.buttons.fire = [](const std::string& key, const char* action, uint32_t held) {
        remote::Press p;
        p.key = key;
        p.action = action;
        p.held_ms = held;
        app->press(p);
    };
    spawn_task(wifi_task, "rook-wifi", 4096);
    if (!hub.empty()) spawn_task([]() { worker->run(); }, "rook-worker", WORKER_STACK);
    spawn_task(
        []() {
            std::vector<std::string> was;
            while (true) {
                board.buttons.poll();
                if (board.buttons.held != was) {
                    was = board.buttons.held;
                    app->held(was);
                }
                vTaskDelay(pdMS_TO_TICKS(5));
            }
        },
        "rook-buttons", 4096);
}

void loop() {
    static std::string line;
    while (Serial.available()) {
        char c = (char)Serial.read();
        if (c == '\n' || c == '\r') {
            if (!line.empty()) console(line);
            line.clear();
        } else {
            line += c;
        }
    }
    app->tick();
    delay(20);
}
