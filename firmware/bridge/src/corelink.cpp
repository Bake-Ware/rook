#include "corelink.h"
#include <Arduino.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <deque>
#include <esp_random.h>
#include <esp_timer.h>
#include <lwip/etharp.h>
#include <lwip/netif.h>
#include <lwip/priv/tcpip_priv.h>
#include <lwip/tcpip.h>
#include <memory>
#include "rc_worker.h"
#include "settings.h"

#ifndef ROOK_FW_VERSION
#define ROOK_FW_VERSION "1.0.0"
#endif
#ifndef ROOK_KIND
#define ROOK_KIND "remote-onn-xiao-esp32c3"
#endif

namespace core {

static const uint32_t WORKER_STACK = 12288, CALL_STACK = 8192;
static const int EXTRA_CALLS = 2;              // tasks of their own at once, beside the standing one

static std::function<void(const char*)> log_;
static Preferences prefs_;
static SemaphoreHandle_t prefs_mu, held_mu;
static TaskHandle_t worker_task_ = nullptr, call_task_ = nullptr;
static QueueHandle_t jobs_ = nullptr;
static volatile bool call_idle_ = false, started_ = false, reached_ = false, linked_edge_ = false;
static volatile int extra_ = 0;
static volatile uint32_t dropped_ = 0;
static std::string name_;

static void say(const std::string& s) {
    if (log_) log_(s.c_str());
}

std::string get(const char* key) {
    xSemaphoreTake(prefs_mu, portMAX_DELAY);
    std::string v = prefs_.isKey(key) ? std::string(prefs_.getString(key, "").c_str()) : "";
    xSemaphoreGive(prefs_mu);
    return v;
}

void put(const char* key, const std::string& value) {
    xSemaphoreTake(prefs_mu, portMAX_DELAY);
    prefs_.putString(key, value.c_str());
    xSemaphoreGive(prefs_mu);
}

void erase(const char* key) {
    xSemaphoreTake(prefs_mu, portMAX_DELAY);
    if (prefs_.isKey(key)) prefs_.remove(key);
    xSemaphoreGive(prefs_mu);
}

// ---- the network ----------------------------------------------------------------------

class EspConn : public rc::Conn {
public:
    explicit EspConn(WiFiClient* c) : c_(c) {}
    ~EspConn() override { close(); }
    bool write(const uint8_t* p, size_t n) override {
        size_t off = 0;
        uint32_t stuck = millis();
        while (off < n) {
            if (!c_) return false;
            size_t w = c_->write(p + off, n - off);
            if (w == 0) {
                if (!c_->connected() || millis() - stuck > 10000) return false;
                delay(2);
                continue;
            }
            stuck = millis();
            off += w;
        }
        return true;
    }
    int read(uint8_t* buf, size_t n, uint32_t wait_ms) override {
        uint32_t start = millis();
        while (true) {
            if (!c_) return -1;
            int a = c_->available();
            if (a > 0) {
                int got = c_->read(buf, n < (size_t)a ? n : (size_t)a);
                return got > 0 ? got : -1;
            }
            if (!c_->connected()) return -1;
            if (millis() - start >= wait_ms) return 0;
            delay(2);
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
        if (WiFi.status() != WL_CONNECTED) {
            err = "no Wi-Fi";
            return nullptr;
        }
        WiFiClient* c;
        if (tls) {
            // TLS takes about 40 KB of heap on this chip (two 16 KB record buffers), more than a
            // C3 with Bluetooth up has: a bridge is given its hub as http:// (docs/firmware.md).
            // The hub is known by its key either way (docs/link-design.md 2).
            auto* s = new (std::nothrow) WiFiClientSecure();
            if (!s) { err = "out of memory"; return nullptr; }
            s->setInsecure();
            c = s;
        } else {
            c = new (std::nothrow) WiFiClient();
            if (!c) { err = "out of memory"; return nullptr; }
        }
        if (!c->connect(host.c_str(), port, 8000)) {
            delete c;
            err = "cannot connect to " + host + ":" + std::to_string(port);
            return nullptr;
        }
        c->setNoDelay(true);
        return new EspConn(c);
    }
    uint64_t ms() override { return (uint64_t)(esp_timer_get_time() / 1000); }
    void random(uint8_t* out, size_t n) override { esp_fill_random(out, n); }
};

// ---- the gateway's MAC (B2), read from lwIP's ARP table on its own thread ------------------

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

// ---- calls: one standing task, and tasks of their own when it is busy -------------------------

using Job = std::function<void()>;

static void run_job(Job* j) {
    try {
        (*j)();
    } catch (...) {
        say("rook: a call was interrupted by an error (heap " + std::to_string(ESP.getFreeHeap()) + ")");
    }
    delete j;
}

static void call_loop(void*) {
    for (;;) {
        Job* j = nullptr;
        call_idle_ = true;
        if (xQueueReceive(jobs_, &j, portMAX_DELAY) != pdTRUE || !j) continue;
        call_idle_ = false;
        run_job(j);
    }
}

static void call_once(void* p) {
    run_job((Job*)p);
    extra_--;
    vTaskDelete(nullptr);
}

// ---- the device ---------------------------------------------------------------------------

class Store : public rc::Store {
public:
    std::string get(const char* key) override { return core::get(key); }
    void put(const char* key, const std::string& v) override { core::put(key, v); }
    void erase(const char* key) override { core::erase(key); }
};

class Bridge : public rc::Device {
public:
    EspDialer net;
    Store store_;
    std::string status_ = "starting";

    rc::Dialer& dialer() override { return net; }
    rc::Store& store() override { return store_; }
    void seed(uint8_t out[32]) override { settings::seed(out); }     // the 0.5 firmware's key, kept
    void log(const std::string& line) override { say("rook: " + line); }
    void spawn(std::function<void()> fn, const char*) override {
        Job* j = new (std::nothrow) Job(std::move(fn));
        if (!j) return;
        if (!call_idle_ && extra_ < EXTRA_CALLS && ESP.getMaxAllocHeap() > CALL_STACK + 6144) {
            extra_++;
            if (xTaskCreate(call_once, "rook-call", CALL_STACK, j, 1, nullptr) == pdPASS) return;
            extra_--;
        }
        if (xQueueSend(jobs_, &j, 0) != pdTRUE) {
            say("rook: too many calls waiting; one was not answered");
            delete j;
        }
    }
    void sleep(uint32_t ms) override { vTaskDelay(pdMS_TO_TICKS(ms ? ms : 1)); }
    void facts(JsonObject f) override {
        f["os"] = "esp32";
        f["arch"] = "riscv32-esp32c3";
        f["hostname"] = name_;
        f["form"] = "esp32";
        f["version"] = ROOK_FW_VERSION;
        f["board"] = "seeed_xiao_esp32c3";
        f["kind"] = ROOK_KIND;
    }
    void health(JsonObject h) override {
        h["heap_free"] = ESP.getFreeHeap();
        h["heap_block"] = ESP.getMaxAllocHeap();
        h["heap_min"] = ESP.getMinFreeHeap();
        h["uptime"] = (double)millis() / 1000.0;
        h["rssi"] = WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0;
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
        say("rook: " + s);
        if (s == "linked") linked_edge_ = true;
    }
    void reached() override { reached_ = true; }
};

static Bridge* dev_ = nullptr;
static rc::Worker* worker_ = nullptr;

// ---- events held while the link is down ----------------------------------------------------

struct Held {
    std::string event, payload;
    uint32_t until;
};
static std::deque<Held> held_;                 // under held_mu
static size_t held_bytes_ = 0;

void begin(std::function<void(const char*)> log) {
    log_ = log;
    prefs_mu = xSemaphoreCreateMutex();
    held_mu = xSemaphoreCreateMutex();
    prefs_.begin("rook-core", false);
    jobs_ = xQueueCreate(6, sizeof(Job*));
    dev_ = new Bridge();
    worker_ = new rc::Worker(*dev_);
    worker_->max_message = MAX_MESSAGE;
    worker_->tx_window = 1;              // one frame in flight: the lwIP and Wi-Fi buffers hold one, not four
}

void on(const char* cap, const char* description, const char* schema, Handler h) {
    worker_->cap_static(cap, description, schema, [h](rc::Call& c) {
        std::string err;
        JsonObject r = c.result.to<JsonObject>();
        if (h(c.args.as<JsonObjectConst>(), r, err)) return true;
        c.message = err.empty() ? c.cap + " failed." : err;
        if (err.rfind("bad args", 0) == 0) c.next = "Give the arguments the cap's description names.";
        return false;
    });
}

bool start(const std::string& hub_url, const std::string& name) {
    name_ = name;
    worker_->begin(hub_url, name, get("token"));
    if (hub_url.empty()) return false;
    xTaskCreate(call_loop, "rook-calls", CALL_STACK, nullptr, 1, &call_task_);
    xTaskCreate(
        [](void*) {
            for (;;) {
                try {
                    worker_->run();
                } catch (...) {          // out of memory in the middle of a message: the session starts over
                    say("rook: the link was interrupted by an error (heap " + std::to_string(ESP.getFreeHeap()) +
                        ", largest block " + std::to_string(ESP.getMaxAllocHeap()) + ")");
                }
                vTaskDelay(pdMS_TO_TICKS(2000));
            }
        },
        "rook", WORKER_STACK, nullptr, 1, &worker_task_);
    started_ = true;
    return true;
}

bool started() { return started_; }
bool linked() { return started_ && worker_->linked(); }
bool reached() { return reached_; }
bool take_linked() {
    if (!linked_edge_) return false;
    linked_edge_ = false;
    return true;
}
std::string status() { return worker_ ? worker_->status() : "off"; }
std::string moniker() { return worker_ ? worker_->moniker() : ""; }
std::string key() { return worker_ ? worker_->key_hex() : ""; }
std::string hub() { return worker_ ? worker_->hub() : ""; }

bool emit(const char* event, JsonObjectConst payload, uint32_t keep_ms) {
    if (!started_) return false;
    if (linked() && worker_->emit(event, payload)) return true;
    Held h;
    h.event = event;
    serializeJson(payload, h.payload);
    h.until = millis() + keep_ms;
    xSemaphoreTake(held_mu, portMAX_DELAY);
    bool room = keep_ms && held_.size() < 40 && held_bytes_ + h.payload.size() <= HELD_BYTES;
    if (room) {
        held_bytes_ += h.payload.size();
        held_.push_back(std::move(h));
    } else {
        dropped_++;
    }
    xSemaphoreGive(held_mu);
    return room;
}

void pump() {
    if (!started_ || held_.empty()) return;
    bool up = linked();
    uint32_t now = millis();
    for (;;) {
        Held h;
        xSemaphoreTake(held_mu, portMAX_DELAY);
        bool have = !held_.empty() && (up || (int32_t)(now - held_.front().until) >= 0);
        if (have) {
            h = std::move(held_.front());
            held_.pop_front();
            held_bytes_ -= h.payload.size();
        }
        xSemaphoreGive(held_mu);
        if (!have) return;
        bool sent = false;
        if (up && (int32_t)(now - h.until) < 0) {
            JsonDocument d;
            if (!deserializeJson(d, h.payload)) sent = worker_->emit(h.event, d.as<JsonVariantConst>());
        }
        if (!sent) dropped_++;
    }
}

uint32_t events_sent() { return worker_ ? worker_->events_sent() : 0; }
uint32_t events_dropped() { return dropped_; }
size_t events_queued() { return held_.size(); }
size_t events_bytes() { return held_bytes_ + (worker_ ? worker_->queued_bytes() : 0); }

void forget() {
    erase("identity");
    erase("token");
}

unsigned stack_free() { return worker_task_ ? (unsigned)uxTaskGetStackHighWaterMark(worker_task_) : 0; }
unsigned call_stack_free() { return call_task_ ? (unsigned)uxTaskGetStackHighWaterMark(call_task_) : 0; }
unsigned calls_waiting() { return jobs_ ? (unsigned)uxQueueMessagesWaiting(jobs_) + (unsigned)extra_ + (call_idle_ ? 0 : 1) : 0; }

}  // namespace core
