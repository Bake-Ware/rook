// A Rook mote on Rook Core: a small Wi-Fi board with a screen that is a worker. This file is
// the device: Wi-Fi, NVS, the screen, the battery, a touch panel and the keys, the firmware slots
// (esp_ota, with the bootloader's rollback), TLS, the serial console and the mote's caps. How it speaks to the
// hub is rookcore; which pins and parts a board has is its profile (board.h, boards/).
//
// Caps: worker.ping, device.info, screen.text, screen.key, screen.shot, screen.rookie,
// battery.status (a board with a battery sense), and the firmware feed's side (firmware.status, firmware.begin, firmware.write,
// firmware.finish; event firmware.ask), as docs/firmware.md says.
//
// Settings (NVS): "rook-mote" holds the device's own (seed, wifi as JSON [{ssid, pass}],
// wifi_last, name, rot, theme, tz), "rook-core" the worker's (link_secret, identity, hub, token, trial_s).
//
// A serial console (115200, over USB) sets it up: "wifi <ssid> <password>", "hub <url>",
// "name <name>", "token <join token>", "rot <0-3>", "theme <name>", "tz <POSIX TZ>", "forget",
// "status", "restart".
// scripts/mote_setup.py sends them from files, so a password is never typed on a command line.
#include <Arduino.h>
#include <Adafruit_GFX.h>
#include <Preferences.h>
#include <SPI.h>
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
#include <sys/time.h>

#include "board.h"
#ifdef ROOK_BOARD_CO5300
#include "co5300.h"
#include "stage.h"
#else
#include <Adafruit_ST7789.h>
#endif
#include "rc_crypto.h"
#include "rc_mark.h"
#include "rc_worker.h"
#include "tetris.h"
#include "ui.h"

#ifndef ROOK_FW_VERSION
#define ROOK_FW_VERSION "0.2.0"
#endif
#ifndef ROOK_HUB
#define ROOK_HUB ""
#endif
#ifndef ROOK_TRIAL_S
#define ROOK_TRIAL_S 300                       // a new build's window to reach a hub when none set one
#endif

RC_FIRMWARE_MARK(ROOK_KIND, ROOK_FW_VERSION)

// A new build is kept only once it reaches a Rook Core hub (Mote::reached), not as soon as it
// boots, which is what the Arduino core would do otherwise.
extern "C" bool verifyRollbackLater() { return true; }

static const char* NS = "rook-mote";
static const char* NS_CORE = "rook-core";
static const uint32_t TASK_STACK = 12288, WORKER_STACK = 20480;
static const size_t CHUNK = 8192;              // bytes per firmware.write the feed sends
static const char* NO_ARGS = R"({"type":"object","additionalProperties":false,"properties":{}})";

static SemaphoreHandle_t log_mu;

static void say(const std::string& line) {
    xSemaphoreTake(log_mu, portMAX_DELAY);
    Serial.printf("[%lu] %s\n", (unsigned long)millis(), line.c_str());
    xSemaphoreGive(log_mu);
}

static uint64_t now_ms() { return (uint64_t)(esp_timer_get_time() / 1000); }

struct Lock {
    SemaphoreHandle_t m;
    explicit Lock(SemaphoreHandle_t x) : m(x) { xSemaphoreTakeRecursive(m, portMAX_DELAY); }
    ~Lock() { xSemaphoreGiveRecursive(m); }
};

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

// ---- settings: NVS ----------------------------------------------------------------------

class Nvs {
public:
    Nvs() { mu_ = xSemaphoreCreateRecursiveMutex(); }
    std::string get(const char* ns, const char* key) {
        Lock l(mu_);
        Preferences p;
        if (!p.begin(ns, true)) return "";
        std::string v = p.isKey(key) ? std::string(p.getString(key, "").c_str()) : "";
        p.end();
        return v;
    }
    void put(const char* ns, const char* key, const std::string& value) {
        Lock l(mu_);
        Preferences p;
        p.begin(ns, false);
        p.putString(key, value.c_str());
        p.end();
    }
    void erase(const char* ns, const char* key) {
        Lock l(mu_);
        Preferences p;
        p.begin(ns, false);
        p.remove(key);
        p.end();
    }
    int get_int(const char* ns, const char* key, int fallback) {
        Lock l(mu_);
        Preferences p;
        if (!p.begin(ns, true)) return fallback;
        int v = p.getInt(key, fallback);
        p.end();
        return v;
    }
    void put_int(const char* ns, const char* key, int value) {
        Lock l(mu_);
        Preferences p;
        p.begin(ns, false);
        p.putInt(key, value);
        p.end();
    }
    bool get_bytes(const char* ns, const char* key, uint8_t* out, size_t n) {
        Lock l(mu_);
        Preferences p;
        if (!p.begin(ns, true)) return false;
        bool ok = p.getBytesLength(key) == n && p.getBytes(key, out, n) == n;
        p.end();
        return ok;
    }
    void put_bytes(const char* ns, const char* key, const uint8_t* data, size_t n) {
        Lock l(mu_);
        Preferences p;
        p.begin(ns, false);
        p.putBytes(key, data, n);
        p.end();
    }

private:
    SemaphoreHandle_t mu_;
};

class CoreStore : public rc::Store {
public:
    explicit CoreStore(Nvs& n) : n_(n) {}
    std::string get(const char* key) override { return n_.get(NS_CORE, key); }
    void put(const char* key, const std::string& v) override { n_.put(NS_CORE, key, v); }
    void erase(const char* key) override { n_.erase(NS_CORE, key); }

private:
    Nvs& n_;
};

// ---- the firmware slots: esp_ota, and the bootloader's rollback (U5) ------------------------

class OtaSlots {
public:
    std::string running() {
        const esp_partition_t* p = esp_ota_get_running_partition();
        return p ? p->label : "?";
    }
    size_t room() {
        const esp_partition_t* p = esp_ota_get_next_update_partition(nullptr);
        return p ? p->size : 0;
    }
    bool trial() {
        esp_ota_img_states_t st;
        const esp_partition_t* p = esp_ota_get_running_partition();
        return p && esp_ota_get_state_partition(p, &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY;
    }
    bool begin(size_t size, std::string& err) {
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
    bool write(const uint8_t* data, size_t n, std::string& err) {
        if (!open_) { err = "no update is open"; return false; }
        esp_err_t e = esp_ota_write(h_, data, n);
        if (e != ESP_OK) { err = std::string("the flash write failed: ") + esp_err_to_name(e); return false; }
        return true;
    }
    bool finish(std::string& err) {
        if (!open_) { err = "no update is open"; return false; }
        open_ = false;
        esp_err_t e = esp_ota_end(h_);              // checks the image is one for this chip
        if (e != ESP_OK) { err = std::string("not a build for this board: ") + esp_err_to_name(e); return false; }
        e = esp_ota_set_boot_partition(next_);
        if (e != ESP_OK) { err = std::string("could not boot it next: ") + esp_err_to_name(e); return false; }
        return true;
    }
    void abort() {
        if (open_) esp_ota_abort(h_);
        open_ = false;
    }
    void keep() { esp_ota_mark_app_valid_cancel_rollback(); }
    void back() { esp_ota_mark_app_invalid_rollback_and_reboot(); }

private:
    const esp_partition_t* next_ = nullptr;
    esp_ota_handle_t h_ = 0;
    bool open_ = false;
};

// ---- the screen: an ST7789 on SPI, or a CO5300 AMOLED on QSPI ------------------------------------
// Everything is drawn on a picture in memory (PSRAM), and push() sends the panel only the part
// that differs from what it holds: nothing flickers, and a frame of Rookie costs his rectangle.
// The ST7789 turns the picture itself. The CO5300's picture is 1/LCD_SCALE of the glass across,
// and push() enlarges it and turns it on its way out; the glass is square, so every turn fits.

static uint16_t rgb565(uint32_t rgb) {
    return (uint16_t)(((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb >> 3) & 0x001F));
}

struct Line {
    std::string text;
    uint8_t size = 2;
    uint32_t color = 0xFFFFFF;
};

#ifdef ROOK_BOARD_CO5300
static_assert(board::LCD_W == board::LCD_H, "a CO5300 glass turned in software must be square");
static_assert(board::LCD_SCALE % 2 == 0 || board::LCD_SCALE == 1, "windows on the CO5300 start even");
#endif

class Screen {
public:
#ifdef ROOK_BOARD_ROUND
    // screen.text keeps to the square inside the circle.
    static const int MARGIN_X = (board::LCD_W / board::LCD_SCALE) * 3 / 20 + 2, MARGIN_Y = MARGIN_X;
#else
    static const int MARGIN_X = 4, MARGIN_Y = 8;   // the panel's corners are rounded
#endif
#ifdef ROOK_BOARD_CO5300
    Co5300 panel;
#else
    Adafruit_ST7789 tft{&SPI, board::LCD_CS, board::LCD_DC, board::LCD_RST};
#endif
    GFXcanvas16* cv = nullptr;                     // what is drawn
    bool ok = false;
    int rotation = 0;
    // Counted for device.info: pictures drawn, those that changed the panel, and pixels sent.
    std::atomic<uint32_t> frames{0}, pushes{0}, last_pixels{0};
    std::atomic<uint64_t> pixels{0};

#ifdef ROOK_BOARD_CO5300
    bool panel_ok = false;
    void begin(int rot) {
        rotation = rot & 3;
        panel_ok = panel.begin({board::LCD_CS, board::LCD_SCLK, board::LCD_D0, board::LCD_D1, board::LCD_D2,
                                board::LCD_D3, board::LCD_RST},
                               board::LCD_W, board::LCD_H, board::LCD_HZ, board::LCD_MADCTL, board::LCD_X_OFFSET,
                               board::LCD_Y_OFFSET);
        cv = new GFXcanvas16(board::LCD_W / board::LCD_SCALE, board::LCD_H / board::LCD_SCALE);
        size_t bytes = (size_t)cv->width() * cv->height() * 2;
        sent_ = (uint16_t*)(psramFound() ? ps_malloc(bytes) : malloc(bytes));
        ok = panel_ok && cv->getBuffer() && sent_;
        if (ok) {
            cv->setTextWrap(false);
            cv->fillScreen(0);
            push();                                // the whole glass, black, before it lights
            light(board::LCD_BRIGHT);
        }
    }
    void light(uint8_t level) { panel.brightness(level); }
    int width() { return cv ? cv->width() : 0; }
    int height() { return cv ? cv->height() : 0; }
    // A point of the glass (as the touch panel gives it) to one of the picture, under the turn.
    void to_picture(int gx, int gy, int& x, int& y) {
        const int L = width();
        int px = std::min(L - 1, std::max(0, gx / board::LCD_SCALE)), py = std::min(L - 1, std::max(0, gy / board::LCD_SCALE));
        switch (rotation) {
            case 1: x = py; y = L - 1 - px; break;
            case 2: x = L - 1 - px; y = L - 1 - py; break;
            case 3: x = L - 1 - py; y = px; break;
            default: x = px; y = py;
        }
    }
#else
    void begin(int rot) {
        SPI.begin(board::LCD_SCLK, -1, board::LCD_MOSI, board::LCD_CS);
        tft.init(board::LCD_W, board::LCD_H);
        tft.setSPISpeed(board::LCD_HZ);
        rotation = rot & 3;
        tft.setRotation(rotation);
        tft.fillScreen(0);
        ledcSetup(0, 5000, 8);
        ledcAttachPin(board::LCD_BL, 0);
        light(board::LCD_BRIGHT);
        cv = new GFXcanvas16(tft.width(), tft.height());
        size_t bytes = (size_t)tft.width() * tft.height() * 2;
        sent_ = (uint16_t*)(psramFound() ? ps_malloc(bytes) : malloc(bytes));
        ok = cv->getBuffer() && sent_;
        if (ok) cv->setTextWrap(false);
    }
    void light(uint8_t level) { ledcWrite(0, board::LCD_BL_ON ? level : 255 - level); }
    int width() { return tft.width(); }
    int height() { return tft.height(); }
#endif
    int columns(int size) { return (width() - 2 * MARGIN_X) / (6 * size); }
    int rows(int size) { return (height() - 2 * MARGIN_Y) / (8 * size + 2); }
    // Lines of text over a background: the whole picture.
    void lines(const std::vector<Line>& lines, uint32_t background) {
        if (!ok) return;
        cv->fillScreen(rgb565(background));
        int y = MARGIN_Y;
        for (auto& l : lines) {
            int h = 8 * l.size + 2;
            if (y + h > cv->height() - MARGIN_Y + 2) break;
            cv->setTextSize(l.size);
            cv->setTextColor(rgb565(l.color));
            cv->setCursor(MARGIN_X, y);
            cv->print(l.text.substr(0, columns(l.size)).c_str());
            y += h;
        }
    }
    // Send the panel what changed: each run of rows that differ, as wide as they differ.
    void push() {
        if (!ok) return;
        xSemaphoreTake(mu_, portMAX_DELAY);
        const int W = cv->width(), H = cv->height();
        const uint16_t* now = cv->getBuffer();
        uint32_t px = 0;
        frames++;
#ifndef ROOK_BOARD_CO5300
        tft.startWrite();
#endif
        int y = 0;
        while (y < H) {
            if (!all_ && memcmp(now + y * W, sent_ + y * W, W * 2) == 0) { y++; continue; }
            int top = y, x0 = W, x1 = -1;
            for (; y < H; y++) {
                const uint16_t* a = now + y * W;
                const uint16_t* b = sent_ + y * W;
                int l = 0, r = W - 1;
                if (!all_) {
                    while (l < W && a[l] == b[l]) l++;
                    if (l == W) break;
                    while (a[r] == b[r]) r--;
                }
                x0 = l < x0 ? l : x0;
                x1 = r > x1 ? r : x1;
            }
            int w = x1 - x0 + 1;
#ifdef ROOK_BOARD_CO5300
            send(now, W, x0, top, w, y - top);
            for (int r = top; r < y; r++) memcpy(sent_ + r * W + x0, now + r * W + x0, w * 2);
#else
            tft.setAddrWindow(x0, top, w, y - top);
            for (int r = top; r < y; r++) {
                tft.writePixels((uint16_t*)(now + r * W + x0), w);
                memcpy(sent_ + r * W + x0, now + r * W + x0, w * 2);
            }
#endif
            px += (uint32_t)w * (y - top);
        }
#ifndef ROOK_BOARD_CO5300
        tft.endWrite();
#endif
        all_ = false;
        if (px) { pushes++; pixels += px; last_pixels = px; }
        xSemaphoreGive(mu_);
    }
    // The panel was drawn on by someone else: the whole picture goes next time.
    void forget() { all_ = true; }
    // What the panel was last sent, a rectangle of it: RGB565, high byte first, rows top to bottom.
    bool shot(int x, int y, int w, int h, std::string& out) {
        if (!ok || x < 0 || y < 0 || w < 1 || h < 1 || x + w > cv->width() || y + h > cv->height()) return false;
        xSemaphoreTake(mu_, portMAX_DELAY);
        out.resize((size_t)w * h * 2);
        size_t i = 0;
        for (int r = y; r < y + h; r++)
            for (int c = x; c < x + w; c++) {
                uint16_t v = sent_[r * cv->width() + c];
                out[i++] = (char)(v >> 8);
                out[i++] = (char)(v & 0xFF);
            }
        xSemaphoreGive(mu_);
        return true;
    }

private:
#ifdef ROOK_BOARD_CO5300
    // A rectangle of the picture (x, y, w, h) to the glass: turned, each pixel LCD_SCALE square,
    // high byte first.
    void send(const uint16_t* pic, int W, int x, int y, int w, int h) {
        const int L = W, S = board::LCD_SCALE;
        int gx, gy, gw = w, gh = h;                // where it lands, in picture pixels of the glass
        switch (rotation) {
            case 1: gx = L - y - h; gy = x; gw = h; gh = w; break;
            case 2: gx = L - x - w; gy = L - y - h; break;
            case 3: gx = y; gy = L - x - w; gw = h; gh = w; break;
            default: gx = x; gy = y;
        }
        int rot = rotation;
        panel.rect(gx * S, gy * S, gw * S, gh * S, [&](int row, uint16_t* out) {
            int py = gy + row / S;
            for (int i = 0; i < gw; i++) {
                int px = gx + i, cx, cy;
                switch (rot) {
                    case 1: cx = py; cy = L - 1 - px; break;
                    case 2: cx = L - 1 - px; cy = L - 1 - py; break;
                    case 3: cx = L - 1 - py; cy = px; break;
                    default: cx = px; cy = py;
                }
                uint16_t v = pic[cy * W + cx];
                v = (uint16_t)((v << 8) | (v >> 8));
                for (int k = 0; k < S; k++) *out++ = v;
            }
        });
    }
#endif
    uint16_t* sent_ = nullptr;                     // what the panel holds
    bool all_ = true;                              // nothing sent yet: the whole picture goes
    SemaphoreHandle_t mu_ = xSemaphoreCreateMutex();
};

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

// ---- text ---------------------------------------------------------------------------------------

// The built-in font is ASCII: anything else becomes one '?' per character.
static std::string ascii(const std::string& s) {
    std::string out;
    for (size_t i = 0; i < s.size(); i++) {
        unsigned char c = (unsigned char)s[i];
        if (c == '\n' || (c >= 0x20 && c < 0x7F)) out += (char)c;
        else if (c == '\t') out += ' ';
        else if (c >= 0xC0) out += '?';                  // a UTF-8 lead byte; its followers are dropped
        else if (c < 0x80 && c != '\r') out += '?';
    }
    return out;
}

static std::vector<std::string> wrap(const std::string& text, int cols) {
    std::vector<std::string> lines;
    if (cols < 1) return lines;
    size_t start = 0;
    while (start <= text.size()) {
        size_t nl = text.find('\n', start);
        std::string para = text.substr(start, nl == std::string::npos ? std::string::npos : nl - start);
        std::string line;
        size_t i = 0;
        while (i < para.size()) {
            size_t sp = para.find(' ', i);
            std::string word = para.substr(i, sp == std::string::npos ? std::string::npos : sp - i);
            i = sp == std::string::npos ? para.size() : sp + 1;
            while ((int)word.size() > cols) {                // a word longer than a line is cut
                if (!line.empty()) { lines.push_back(line); line.clear(); }
                lines.push_back(word.substr(0, cols));
                word.erase(0, cols);
            }
            if (line.empty()) line = word;
            else if ((int)(line.size() + 1 + word.size()) <= cols) line += " " + word;
            else { lines.push_back(line); line = word; }
        }
        lines.push_back(line);
        if (nl == std::string::npos) break;
        start = nl + 1;
    }
    return lines;
}

static bool parse_color(const std::string& s, uint32_t& out) {
    static const struct { const char* name; uint32_t rgb; } NAMES[] = {
        {"white", 0xFFFFFF}, {"black", 0x000000}, {"red", 0xFF3030}, {"green", 0x30E060}, {"blue", 0x4080FF},
        {"yellow", 0xFFD030}, {"orange", 0xFF9020}, {"cyan", 0x30D0E0}, {"magenta", 0xE040E0}, {"grey", 0x909090},
        {"gray", 0x909090}};
    for (auto& n : NAMES)
        if (s == n.name) { out = n.rgb; return true; }
    if (s.size() == 7 && s[0] == '#') {
        char* end = nullptr;
        unsigned long v = strtoul(s.c_str() + 1, &end, 16);
        if (end && *end == 0) { out = (uint32_t)v; return true; }
    }
    return false;
}

// ---- the mote -----------------------------------------------------------------------------------

class Mote : public rc::Device {
public:
    Nvs nvs;
    CoreStore store_{nvs};
    OtaSlots ota;
    EspDialer net;
    Screen screen;
    rc::Worker* worker = nullptr;
    std::string name;
    volatile bool wifi_dirty = false;
    SemaphoreHandle_t mu = xSemaphoreCreateRecursiveMutex();      // what is shown, and the update
    SemaphoreHandle_t wire_mu = xSemaphoreCreateRecursiveMutex();

    // What the screen shows: the interface (ui.h), or the text screen.text put there.
    ui::Ui ui;
    uint64_t facts_at = 0, battery_at = 0, parts_at = 0;
    float battery_v = 0;                          // the cell, read every few seconds and smoothed
    std::vector<bool> parts_here;
    bool showing_text = false;
    std::vector<Line> text_lines;
    std::string text_raw;
    uint32_t text_bg = 0;
    uint64_t text_until = 0;
    std::string wstate = "starting";
    std::atomic<bool> dirty{true};

    // The firmware update (U3, U5; docs/firmware.md).
    std::string up_state = "idle", up_error, up_version;
    size_t up_size = 0, up_got = 0;
    uint8_t up_sha[32] = {};
    rc::Sha256 up_hash;
    uint32_t up_trial = 0;
    uint64_t trial_until = 0, restart_at = 0;
    bool trial = false;

    // ---- rc::Device ----
    rc::Dialer& dialer() override { return net; }
    rc::Store& store() override { return store_; }
    void seed(uint8_t out[32]) override {
        if (nvs.get_bytes(NS, "seed", out, 32)) return;
        esp_fill_random(out, 32);
        nvs.put_bytes(NS, "seed", out, 32);
    }
    void log(const std::string& line) override { say(line); }
    void spawn(std::function<void()> fn, const char* n) override { spawn_task(std::move(fn), n, TASK_STACK); }
    void sleep(uint32_t ms) override { vTaskDelay(pdMS_TO_TICKS(ms ? ms : 1)); }
    void facts(JsonObject f) override {
        f["os"] = "esp32";
        f["arch"] = board::ARCH;
        f["hostname"] = name;
        f["form"] = "esp32";
        f["version"] = ROOK_FW_VERSION;
        f["board"] = board::NAME;
        f["kind"] = ROOK_KIND;
    }
    void health(JsonObject h) override {
        h["heap_free"] = ESP.getFreeHeap();
        h["uptime"] = (double)now_ms() / 1000.0;
        h["rssi"] = rssi();
#ifdef ROOK_BOARD_BATTERY
        h["battery_volts"] = round(battery_volts() * 100) / 100.0;
#endif
    }
    std::string gateway_mac() override {
        if (WiFi.status() != WL_CONNECTED) return "";
        GatewayCall c{};
        if (tcpip_api_call(gateway_lookup, &c.base) != ERR_OK || !c.ok) return "";
        char b[18];
        snprintf(b, sizeof b, "%02x:%02x:%02x:%02x:%02x:%02x", c.mac[0], c.mac[1], c.mac[2], c.mac[3], c.mac[4], c.mac[5]);
        return b;
    }
    std::vector<std::string> macs() override { return {mac()}; }
    bool online() override { return WiFi.status() == WL_CONNECTED; }
    void state(const std::string& s) override {
        bool linked;
        {
            Lock l(mu);
            linked = s == "linked" && wstate != "linked";
            wstate = s;
        }
        dirty = true;
        if (linked && worker) {
            // Linked: the device asks its hub which build it should run (docs/firmware.md).
            JsonDocument p;
            p["kind"] = ROOK_KIND;
            p["version"] = ROOK_FW_VERSION;
            worker->emit("firmware.ask", p.as<JsonVariantConst>());
        }
    }
    void reached() override {
        Lock l(mu);
        if (!trial) return;
        trial = false;
        ota.keep();
        nvs.erase(NS_CORE, "trial_s");
        say("update: this build reached the hub; kept");
    }

    // ---- the device's own facts ----
    std::string mac() {
        String m = WiFi.macAddress();
        m.toLowerCase();
        return std::string(m.c_str());
    }
    std::string ssid() { return online() ? std::string(WiFi.SSID().c_str()) : ""; }
    int rssi() { return online() ? WiFi.RSSI() : 0; }
    std::string ip() { return online() ? std::string(WiFi.localIP().toString().c_str()) : ""; }

#ifdef ROOK_BOARD_BATTERY
    // The cell's voltage through the board's divider, averaged.
    float battery_volts() {
        uint32_t mv = 0;
        for (int i = 0; i < 8; i++) mv += analogReadMilliVolts(board::BAT_ADC);
        return (float)mv / 8.0f / 1000.0f * board::BAT_DIVIDER;
    }
    // A lithium cell at rest: volts to percent.
    static int battery_percent(float v) {
        static const struct { float v; int p; } CURVE[] = {
            {4.20f, 100}, {4.06f, 90}, {3.98f, 80}, {3.92f, 70}, {3.87f, 60}, {3.82f, 50},
            {3.79f, 40},  {3.77f, 30}, {3.74f, 20}, {3.68f, 10}, {3.45f, 5},  {3.30f, 0}};
        if (v >= CURVE[0].v) return 100;
        for (size_t i = 1; i < sizeof(CURVE) / sizeof(CURVE[0]); i++)
            if (v >= CURVE[i].v) {
                float span = CURVE[i - 1].v - CURVE[i].v;
                return CURVE[i].p + (int)((v - CURVE[i].v) / span * (CURVE[i - 1].p - CURVE[i].p) + 0.5f);
            }
        return 0;
    }
#endif

#ifdef ROOK_BOARD_BATTERY
    static const char* power_status(float v, bool usb) {
        return v >= 4.15f ? "fully-charged" : usb ? "charging" : "discharging";
    }
#endif

    // ---- the screen ----
    // What the interface shows, gathered about once a second (the battery and the bus less often).
    void gather() {
        uint64_t now = now_ms();
        ui::Facts f;
        f.name = name;
        f.moniker = worker ? worker->moniker() : "";
        f.version = ROOK_FW_VERSION;
        f.kind = ROOK_KIND;
        f.hub = worker ? worker->hub() : "";
        f.slot = ota.running();
        f.wifi = online();
        f.wifi_set = !nvs.get(NS, "wifi").empty();
        f.ssid = ssid();
        f.ip = ip();
        f.rssi = rssi();
        f.rotation = screen.rotation;
        f.width = screen.width();
        f.height = screen.height();
        f.heap = ESP.getFreeHeap();
        struct timeval tv;
        gettimeofday(&tv, nullptr);
        f.clock_set = tv.tv_sec > 1700000000;
#ifdef ROOK_BOARD_BATTERY
        if (!battery_at || now - battery_at >= 5000) {
            float v = battery_volts();
            battery_v = battery_at ? battery_v * 0.7f + v * 0.3f : v;
            battery_at = now ? now : 1;
        }
        bool usb = Serial.isPlugged();
        f.battery = true;
        f.volts = battery_v;
        f.percent = battery_percent(battery_v);
        f.power = power_status(battery_v, usb);
        f.charging = f.power != "discharging";
#endif
#ifdef ROOK_BOARD_CO5300
        if (speaker.ok()) f.volume = speaker.volume();
        { Lock l(mu); stage.battery = f.battery ? f.percent : -1; stage.charging = f.charging; }
#endif
        if (!parts_at || now - parts_at >= 10000) {
            Lock l(wire_mu);
            parts_here.clear();
            for (auto& p : board::PARTS) {
                Wire.beginTransmission(p.address);
                parts_here.push_back(Wire.endTransmission() == 0);
            }
            parts_at = now ? now : 1;
        }
        size_t i = 0;
        for (auto& p : board::PARTS) f.parts.push_back({p.name, p.what, i < parts_here.size() && parts_here[i++]});
        Lock l(mu);
        f.trial = trial;
        f.link_text = wstate;
        f.link = wstate == "linked" ? ui::LINK_ON
                 : wstate == "linking" || wstate == "knocking" || wstate == "starting" || wstate == "waiting for approval"
                       ? ui::LINK_CONNECTING : ui::LINK_OFF;
        if (up_state != "idle") {
            f.update = up_state;
            f.update_percent = up_size ? (int)(up_got * 100 / up_size) : 0;
        }
        ui.facts(f);
    }
    std::string showing() {
        Lock l(mu);
        return showing_text ? text_raw : ui.shown();
    }
    // A key of the interface, from whatever buttons the board has. Any key puts screen.text's
    // text away first.
    void key(ui::Key k) {
        Lock l(mu);
        if (showing_text) {
            showing_text = false;
            text_until = 0;
#ifdef ROOK_BOARD_CO5300
        } else if (stage_on()) {
            stage_key(k);
        } else if (k == ui::KEY_OK && ui.tab() == 1 && !ui.playing() && up_state != "receiving") {
            stage_mode(Stage::LIVE);                  // Rookie, chosen: he steps out
#endif
        } else {
            ui.key(k);
#ifdef ROOK_BOARD_CO5300
            volume_step();
#endif
        }
        dirty = true;
    }
#ifdef ROOK_BOARD_CO5300
    // ---- the stage: Rookie in three dimensions, with the whole glass (stage.h) ----
    Stage stage;
    Speaker speaker;
    void volume(int v) {
        speaker.volume(v);
        nvs.put_int(NS, "volume", speaker.volume());
        if (speaker.volume()) nvs.put_int(NS, "loud", speaker.volume());
        stage.gauge = speaker.volume();
        facts_at = 0;
    }
    void volume_step() {                              // the Settings tab's row: up by twenty, and round to none
        if (!ui.volume_asked() || !speaker.ok()) return;
        volume(speaker.volume() >= 100 ? 0 : speaker.volume() / 20 * 20 + 20);
        speaker.play(cue::PING);
    }
    void mute() { volume(speaker.volume() ? 0 : nvs.get_int(NS, "loud", 60)); speaker.play(cue::PING); }
    // A finger going round the rim turns the volume, a lap for all of it, from where it was. True
    // while it does; the picture's middle is at 116.5 on both axes.
    bool t_vol = false;
    float t_ang = 0, t_ang0 = 0, t_r0 = 0, vol_f = 0;
    bool rim(int x, int y, bool first) {
        const float dx = x - 116.5f, dy = y - 116.5f, rad = sqrtf(dx * dx + dy * dy), a = atan2f(dx, -dy);
        auto turn = [](float v) { return v > PI ? v - 2 * PI : v < -PI ? v + 2 * PI : v; };
        if (first) { t_vol = false; t_ang = t_ang0 = a; t_r0 = rad; return false; }
        if (!speaker.ok() || t_r0 < 88) return false;
        Lock l(mu);
        if (!stage_on()) return t_vol;
        if (!t_vol) {
            if (fabsf(turn(a - t_ang0)) * rad < 9 || fabsf(rad - t_r0) > 14) return false;
            t_vol = true;
            t_ang = t_ang0;
            vol_f = speaker.volume();
        }
        vol_f += turn(a - t_ang) / (2 * PI) * 100;
        vol_f = vol_f < 0 ? 0 : vol_f > 100 ? 100 : vol_f;
        t_ang = a;
        const int v = (int)(vol_f + .5f), was = speaker.volume();
        if (v != was) {
            speaker.volume(v);
            if (v / 4 != was / 4) speaker.play(cue::TICK, v / 4 & 1);
        }
        stage.gauge = v;
        return true;
    }
    bool stage_was = false;
    // It gives way to text put on the screen and to an update's card.
    bool stage_on() { return stage.mode != Stage::OFF && !stage.failed && !showing_text && up_state != "receiving" && up_state != "restarting"; }
    void stage_mode(int m) {
        stage.mode = (uint8_t)m;
        stage.state.clear();
        nvs.put_int(NS, "stage", m);
        dirty = true;
    }
    // Swipes left and right change his look, up and down his theme, a tap pokes him, a hold (or
    // the PWR key) goes back to the tabs.
    void stage_key(ui::Key k) {
        switch (k) {
            case ui::KEY_NEXT: stage.look_by++; break;
            case ui::KEY_PREV: stage.look_by--; break;
            case ui::KEY_DOWN: stage.theme_by++; break;
            case ui::KEY_UP: stage.theme_by--; break;
            case ui::KEY_OK: stage.poke = true; break;
            case ui::KEY_BACK: stage_mode(Stage::OFF); break;
        }
    }
    void stage_begin() {
        std::string l = nvs.get(NS, "look"), t = nvs.get(NS, "theme3d");
        if (!l.empty()) stage.look = l;
        if (!t.empty()) stage.theme = t;
        stage.pinned = !l.empty();
        stage.mode = (uint8_t)nvs.get_int(NS, "stage", Stage::LIVE);
        if (speaker.begin(wire_mu, nvs.get_int(NS, "volume", 60))) stage.speaker = &speaker;
    }
    // One frame of it, when it has the screen. True: it had.
    bool stage_tick(uint32_t now) {
        std::string follow;
        bool on, keep = false;
        {
            Lock l(mu);
            on = stage_on();
            if (on) {
                ui.due(now);                          // moves the mote's own mood on
                if (ui.mood() == "auto") follow = ui.rookie.state();
                else stage.state = ui.mood(), stage_mood = true;
                if (stage_mood && ui.mood() == "auto") { stage.state.clear(); stage_mood = false; }
                keep = stage.save;
                stage.save = false;
            }
        }
        if (keep) { nvs.put(NS, "look", stage.look); nvs.put(NS, "theme3d", stage.theme); }
        if (on && stage.frame(screen.panel, screen.rotation, follow, mu)) { stage_was = true; return true; }
        if (stage_was) {
            stage_was = false;
            stage.leave(screen.panel);
            screen.forget();
            dirty = true;
        }
        return false;
    }
    bool stage_mood = false;                          // the state asked for came by screen.rookie
#endif

    // The board's own button, until the Wiimote's are wired: a press is the next tab, held it
    // steps down the list.
    void button(bool down) {
        uint64_t now = now_ms();
        if (down && !btn_down) { btn_since = now; btn_repeat = 0; }
        if (down && btn_down && now - btn_since >= 600 && now - btn_repeat >= 350) {
            btn_repeat = now;
            key(ui::KEY_DOWN);
        }
        if (!down && btn_down && !btn_repeat && now - btn_since >= 30) key(ui::KEY_NEXT);
        btn_down = down;
    }
    bool btn_down = false;
    uint64_t btn_since = 0, btn_repeat = 0;

    // Text of the device's own on the screen, as screen.text shows it, for seconds.
    void notice(const std::string& t, uint32_t seconds) {
        Lock l(mu);
        showing_text = true;
        text_raw = t;
        text_bg = 0;
        text_lines.clear();
        for (auto& line : wrap(t, screen.columns(2))) text_lines.push_back({line, 2, 0xFFFFFF});
        text_until = now_ms() + seconds * 1000ull;
        dirty = true;
    }

#ifdef ROOK_BOARD_PWR_KEY
    // The PWR key: a press is back (to Assistant); held three seconds it lets go of the latch
    // that keeps the board on, so on battery it is off once the key is let go. On USB power it
    // stays on, and the latch is taken again.
    void pwr_button(bool down) {
        uint64_t now = now_ms();
        if (!pwr_seen_up) {                       // the press that switched it on is not a key
            pwr_seen_up = !down;
            return;
        }
        if (down && !pwr_down) { pwr_since = now; pwr_off = false; }
        if (down && pwr_down && !pwr_off && now - pwr_since >= 3000) {
            pwr_off = true;
            say("power: PWR held; letting go of the latch (on USB the board stays on)");
            notice("Off", 5);
            digitalWrite(board::BAT_EN, LOW);
        }
        if (!down && pwr_down) {
            if (pwr_off) pwr_off_at = now ? now : 1;
            else if (now - pwr_since >= 30) key(ui::KEY_BACK);
        }
        if (pwr_off_at && now - pwr_off_at >= 1500) {   // still here: on USB power
            pwr_off_at = 0;
            digitalWrite(board::BAT_EN, HIGH);
            say("power: still on (USB power); latch taken again");
            notice("On USB power: stays on", 3);
        }
        pwr_down = down;
    }
    bool pwr_seen_up = false, pwr_down = false, pwr_off = false;
    uint64_t pwr_since = 0, pwr_off_at = 0;
#endif

#ifdef ROOK_BOARD_TOUCH
    // ---- the touch panel: a CST820, read every 20 ms. Let go, a touch is a gesture: a swipe left
    // or right is the next or previous tab, up or down steps down or up the list, a press held
    // 0.7 s is back, and a tap is Ui::tap where the finger went down.
    // In Tetris: a finger dragged sideways takes the piece with it, a cell for every 12 pixels
    // (as it goes); a swipe down drops it, a swipe up holds it, a press held 0.7 s pauses (held
    // again, paused: leaves the game), a tap is Ui::tap (left or right of the well: a step that
    // way; on it: a turn).
    bool touch_ok = false;
    uint32_t touches = 0, touch_errors = 0;
    std::string touch_last;
    int touch_x = -1, touch_y = -1;
    bool t_down = false;
    int t_x0 = 0, t_y0 = 0, t_x = 0, t_y = 0, t_misses = 0, t_step_x = 0;
    bool t_dragged = false;
    uint64_t t_since = 0, t_polled = 0;

    bool t_fresh = false;                         // the finger has only just come down
    void touch_begin() {
        pinMode(board::TOUCH_INT, INPUT_PULLUP);
        pinMode(board::TOUCH_RST, OUTPUT);
        digitalWrite(board::TOUCH_RST, LOW);
        delay(10);
        digitalWrite(board::TOUCH_RST, HIGH);
        delay(60);
        Lock l(wire_mu);
        Wire.beginTransmission(board::TOUCH_ADDR);
        touch_ok = Wire.endTransmission() == 0;
    }
    void touch_poll() {
        uint64_t now = now_ms();
        if (now - t_polled < 20) return;
        t_polled = now;
        uint8_t b[5] = {};
        bool got;
        {
            Lock l(wire_mu);
            Wire.beginTransmission(board::TOUCH_ADDR);
            Wire.write(0x02);                     // fingers, then X and Y (the event in X's top bits)
            got = Wire.endTransmission(false) == 0 && Wire.requestFrom((int)board::TOUCH_ADDR, 5) == 5;
            for (int i = 0; got && i < 5; i++) b[i] = Wire.read();
        }
        if (!got) touch_errors++;
        bool touching = got && (b[0] & 0x0F) && (b[1] >> 6) != 1;
        if (touching) {
            int gx = ((b[1] & 0x0F) << 8) | b[2], gy = ((b[3] & 0x0F) << 8) | b[4];
            if (board::TOUCH_MIRROR) { gx = board::LCD_W - gx; gy = board::LCD_H - gy; }
            int x, y;
            screen.to_picture(gx, gy, x, y);
            if (!t_down) { t_down = true; t_since = now; t_x0 = t_step_x = x; t_y0 = y; t_dragged = false; t_fresh = true; }
            t_x = x;
            t_y = y;
            t_misses = 0;
#ifdef ROOK_BOARD_CO5300
            if (rim(x, y, t_fresh)) { t_fresh = false; return; }
            t_fresh = false;
#endif
            drag();
        } else if (t_down && ++t_misses >= 2) {   // two reads without the finger: let go
            t_down = false;
#ifdef ROOK_BOARD_CO5300
            if (t_vol) { t_vol = false; touches++; touch_last = "volume"; volume(speaker.volume()); return; }
#endif
            gesture(now - t_since);
        }
    }
    // Tetris: a sideways drag moves the piece while the finger is still down.
    void drag() {
        const int STEP = 12;
        Lock l(mu);
        if (!ui.playing() || showing_text) return;
        if (std::abs(t_y - t_y0) > std::abs(t_x - t_x0)) return;
        while (std::abs(t_x - t_step_x) >= STEP) {
            int dir = t_x > t_step_x ? 1 : -1;
            ui.play(dir > 0 ? tetris::RIGHT : tetris::LEFT);
            t_step_x += dir * STEP;
            t_dragged = true;
            dirty = true;
        }
    }
    bool game_gesture(int dx, int dy, uint64_t held, int SWIPE) {
        Lock l(mu);
        if (!ui.playing() || showing_text) return false;
        if (t_dragged) touch_last = "drag";
        else if (dy >= SWIPE && dy > std::abs(dx)) { touch_last = "swipe-down"; ui.play(tetris::DROP); }
        else if (-dy >= SWIPE && -dy > std::abs(dx)) { touch_last = "swipe-up"; ui.play(tetris::HOLD); }
        else if (std::abs(dx) >= SWIPE) touch_last = dx < 0 ? "swipe-left" : "swipe-right";   // moved as it went
        else if (held >= 700) {
            touch_last = "hold";
            if (tetris::paused()) ui.stop_game();
            else ui.play(tetris::PAUSE);
        } else {
            touch_last = "tap";
            ui.tap(t_x0, t_y0);
        }
        dirty = true;
        return true;
    }
    void gesture(uint64_t held) {
        const int SWIPE = 24;                     // picture pixels: about 3.5 mm of glass
        int dx = t_x - t_x0, dy = t_y - t_y0;
        touches++;
        touch_x = t_x0;
        touch_y = t_y0;
        if (game_gesture(dx, dy, held, SWIPE)) {
            say("touch: " + touch_last + " in the game");
            return;
        }
        if (std::abs(dx) >= SWIPE && std::abs(dx) >= std::abs(dy)) {
            touch_last = dx < 0 ? "swipe-left" : "swipe-right";
            key(dx < 0 ? ui::KEY_NEXT : ui::KEY_PREV);
        } else if (std::abs(dy) >= SWIPE) {
            touch_last = dy < 0 ? "swipe-up" : "swipe-down";
            key(dy < 0 ? ui::KEY_DOWN : ui::KEY_UP);
        } else if (held >= 700) {
            touch_last = "hold";
            key(ui::KEY_BACK);
        } else {
            touch_last = "tap";
            Lock l(mu);
            if (showing_text) {
                showing_text = false;
                text_until = 0;
#ifdef ROOK_BOARD_CO5300
            } else if (stage_on() && speaker.ok() && t_y0 >= 200 && std::abs(t_x0 - 116) < 52) {
                mute();                               // on the speaker and the battery at the foot
            } else if (stage_on() || (ui.tab() == 1 && !ui.on_strip(t_y0))) {
                key(ui::KEY_OK);
#endif
            } else {
                ui.tap(t_x0, t_y0);
#ifdef ROOK_BOARD_CO5300
                volume_step();
#endif
            }
            dirty = true;
        }
        say("touch: " + touch_last + " at " + std::to_string(t_x0) + "," + std::to_string(t_y0));
    }
#endif

    // ---- the firmware update ----
    void fill_update(JsonObject o) {
        Lock l(mu);
        o["state"] = up_state;
        if (!up_error.empty()) o["error"] = up_error;
        if (up_state == "receiving") {
            o["percent"] = up_size ? (int)(up_got * 100 / up_size) : 0;
            o["offset"] = up_got;
        }
        o["trial"] = trial;
        o["slot"] = ota.running();
        o["room"] = ota.room();
    }
    void update_failed(const std::string& err) {
        Lock l(mu);
        ota.abort();
        up_state = "failed";
        up_error = err;
        say("update: " + err);
        dirty = true;
    }
    bool update_begin(size_t size, const std::string& sha, const std::string& version, uint32_t trial_s, std::string& err) {
        Lock l(mu);
        if (!rc::unhex(sha, up_sha, 32)) { err = "sha256 is the build's SHA-256, 64 hex characters"; return false; }
        if (up_state == "receiving") ota.abort();           // a new one replaces it
        if (!ota.begin(size, err)) {
            up_state = "failed";
            up_error = err;
            return false;
        }
        up_hash = rc::Sha256();
        up_size = size;
        up_got = 0;
        up_version = version;
        up_trial = trial_s ? trial_s : ROOK_TRIAL_S;
        up_error.clear();
        up_state = "receiving";
        dirty = true;
        return true;
    }
    bool update_write(const uint8_t* data, size_t n, std::string& err) {
        Lock l(mu);
        if (up_got + n > up_size) { err = "more bytes than firmware.begin said"; return false; }
        if (!ota.write(data, n, err)) return false;
        up_hash.update(data, n);
        up_got += n;
        return true;
    }
    bool update_finish(std::string& err) {
        Lock l(mu);
        if (up_got != up_size) {
            err = "only " + std::to_string(up_got) + " of " + std::to_string(up_size) + " bytes arrived";
            return false;
        }
        uint8_t got[32];
        up_hash.final(got);
        if (memcmp(got, up_sha, 32) != 0) {
            err = "the build's SHA-256 is " + rc::hex(got, 32) + ", not the one given";
            return false;
        }
        if (!ota.finish(err)) return false;
        nvs.put_int(NS_CORE, "trial_s", (int)up_trial);     // the window the hub set (U3)
        up_state = "restarting";
        restart_at = now_ms() + 2000;                        // the reply and the log line go out first
        dirty = true;
        return true;
    }

    void begin_trial() {
        if (!ota.trial()) return;
        int s = nvs.get_int(NS_CORE, "trial_s", ROOK_TRIAL_S);
        trial = true;
        trial_until = now_ms() + (uint64_t)(s > 0 ? s : ROOK_TRIAL_S) * 1000;
        say("update: this build is on trial; it is kept once a Rook Core hub answers");
    }

    void tick() {
        uint64_t now = now_ms();
        bool back = false, restart = false;
        {
            Lock l(mu);
            if (showing_text && text_until && now >= text_until) {
                showing_text = false;
                text_until = 0;
                dirty = true;
            }
            if (trial && now >= trial_until) back = true;
            if (restart_at && now >= restart_at) restart = true;
        }
        if (back) {
            say("update: no Rook Core hub answered in the trial window; going back to the build before");
            nvs.erase(NS_CORE, "trial_s");
            delay(200);
            ota.back();
        }
        if (restart) {
            say("update: written and checked; restarting into it");
            delay(300);
            ESP.restart();
        }
        if (!facts_at || now - facts_at >= 1000 || dirty) {
            facts_at = now ? now : 1;
            gather();
        }
#ifdef ROOK_BOARD_CO5300
        if (stage_tick((uint32_t)now)) { dirty = false; return; }
#endif
        bool draw = dirty.exchange(false);
        {
            Lock l(mu);
            if (showing_text) {
                if (draw) screen.lines(text_lines, text_bg);
            } else if (screen.ok && (ui.due((uint32_t)now) || draw)) {
                ui.draw(*screen.cv, (uint32_t)now);
                draw = true;
            }
        }
        if (draw) screen.push();
    }

    void caps(rc::Worker& w);
};

static Mote mote;
static rc::Worker* worker;

static const char* reset_reason() {
    switch (esp_reset_reason()) {
        case ESP_RST_POWERON: return "power on";
        case ESP_RST_SW: return "restart";
        case ESP_RST_PANIC: return "crash";
        case ESP_RST_INT_WDT:
        case ESP_RST_TASK_WDT:
        case ESP_RST_WDT: return "watchdog";
        case ESP_RST_DEEPSLEEP: return "deep sleep";
        case ESP_RST_BROWNOUT: return "brownout";
        default: return "other";
    }
}

void Mote::caps(rc::Worker& w) {
    w.cap("worker.ping",
          "Whether this worker answers: gives pong true and at, the worker's clock in seconds since 1970 (0 until "
          "it has the time from the network), and uptime in seconds.",
          NO_ARGS, [](rc::Call& c) {
              struct timeval tv;
              gettimeofday(&tv, nullptr);
              c.result["pong"] = true;
              c.result["at"] = tv.tv_sec > 1600000000 ? (double)tv.tv_sec + tv.tv_usec / 1e6 : 0.0;
              c.result["uptime"] = (double)now_ms() / 1000.0;
              return true;
          });

    w.cap("device.info",
          "What this device is: its board and chip, memory, firmware kind, version and slot, Wi-Fi, the screen "
          "(its size, what it shows as text, the open tab, how many pictures it has drawn and Rookie's state), and the parts its board profile knows on its I2C bus, each present or not.",
          NO_ARGS, [this](rc::Call& c) {
              JsonObject r = c.result.to<JsonObject>();
              r["name"] = name;
              r["moniker"] = worker ? worker->moniker() : "";
              r["board"] = board::NAME;
              r["kind"] = ROOK_KIND;
              r["version"] = ROOK_FW_VERSION;
              r["slot"] = ota.running();
              r["trial"] = trial;
              JsonObject chip = r["chip"].to<JsonObject>();
              chip["model"] = ESP.getChipModel();
              chip["revision"] = ESP.getChipRevision();
              chip["cores"] = ESP.getChipCores();
              chip["mhz"] = ESP.getCpuFreqMHz();
              chip["sdk"] = ESP.getSdkVersion();
              JsonObject mem = r["memory"].to<JsonObject>();
              mem["heap_free"] = ESP.getFreeHeap();
              mem["heap_low"] = ESP.getMinFreeHeap();
              mem["psram"] = ESP.getPsramSize();
              mem["psram_free"] = ESP.getFreePsram();
              mem["flash"] = ESP.getFlashChipSize();
              JsonObject wifi = r["wifi"].to<JsonObject>();
              wifi["ssid"] = ssid();
              wifi["rssi"] = rssi();
              wifi["ip"] = ip();
              wifi["mac"] = mac();
              wifi["channel"] = online() ? WiFi.channel() : 0;
              r["hub"] = worker ? worker->hub() : "";
              r["uptime"] = (double)now_ms() / 1000.0;
              r["started_by"] = reset_reason();
              JsonObject s = r["screen"].to<JsonObject>();
              s["width"] = screen.width();
              s["height"] = screen.height();
              s["rotation"] = screen.rotation;
              s["columns"] = screen.columns(2);
              s["rows"] = screen.rows(2);
#ifdef ROOK_BOARD_CO5300
              // The glass, which the picture above is enlarged onto.
              JsonObject gl = s["glass"].to<JsonObject>();
              gl["driver"] = "co5300";
              gl["width"] = board::LCD_W;
              gl["height"] = board::LCD_H;
              gl["scale"] = board::LCD_SCALE;
              gl["started"] = screen.panel_ok;
#endif
#ifdef ROOK_BOARD_ROUND
              s["round"] = true;
#endif
#ifdef ROOK_BOARD_TOUCH
              JsonObject t = s["touch"].to<JsonObject>();
              t["chip"] = "CST820";
              t["started"] = touch_ok;
              t["touches"] = touches;
              t["read_errors"] = touch_errors;
              if (!touch_last.empty()) {
                  t["last"] = touch_last;
                  t["x"] = touch_x;
                  t["y"] = touch_y;
              }
#endif
              s["showing"] = showing();
              {
                  // The interface, and proof it is being drawn: pictures made, those that changed
                  // the panel, the pixels sent, and where Rookie is.
                  Lock l(mu);
                  s["text"] = showing_text;
                  s["tab"] = ui::Ui::TAB_NAMES[ui.tab()];
                  s["frames"] = screen.frames.load();
                  s["pushes"] = screen.pushes.load();
                  s["pixels"] = screen.pixels.load();
                  s["last_pixels"] = screen.last_pixels.load();
                  JsonObject k = s["rookie"].to<JsonObject>();
                  k["state"] = ui.rookie.state();
                  k["mood"] = ui.mood();
                  k["theme"] = ui.rookie.theme();
                  k["row"] = ui.rookie.row();
                  k["frame"] = ui.rookie.frame();
                  k["steps"] = ui.rookie.steps();
                  k["drawn"] = ui.rookie.drawn();
#ifdef ROOK_BOARD_CO5300
                  JsonObject g = s["stage"].to<JsonObject>();
                  g["mode"] = Stage::mode_name(stage.mode);
                  g["look"] = stage.look;
                  g["theme"] = stage.theme;
                  if (stage.failed) g["error"] = "not enough memory";
                  if (stage.r) {
                      g["state"] = stage.r->state();
                      g["frames"] = stage.frames.load();
                      g["fps"] = stage.ms > 0 ? round(10000 / stage.ms) / 10.0 : 0;
                      g["frame_ms"] = round(stage.ms * 10) / 10.0;
                      g["layout_ms"] = round(stage.lay_ms * 10) / 10.0;
                      g["draw_ms"] = round(stage.draw_ms * 10) / 10.0;
                      g["triangles"] = stage.triangles;
                  }
#endif
              }
              // The board's parts (its profile), and whether each answers on the bus now.
              JsonArray parts = r["parts"].to<JsonArray>();
              {
                  Lock l(wire_mu);
                  for (auto& p : board::PARTS) {
                      JsonObject o = parts.add<JsonObject>();
                      o["name"] = p.name;
                      o["what"] = p.what;
                      char a[8];
                      snprintf(a, sizeof a, "0x%02x", p.address);
                      o["address"] = a;
                      Wire.beginTransmission(p.address);
                      o["present"] = Wire.endTransmission() == 0;
                      o["served"] = p.served;
                  }
              }
#ifdef ROOK_BOARD_AUDIO
              JsonObject au = r["audio"].to<JsonObject>();
              au["codec"] = ROOK_BOARD_AUDIO;
              au["served"] = speaker.ok();
              au["volume"] = speaker.volume();
              au["cues"] = speaker.cues.load();
              au["load"] = round(speaker.cost / 10.0) / 10.0;    // percent of one processor
              au["note"] = "the speaker plays Rookie's sounds while he has the stage; the microphone is not used yet";
#endif
              return true;
          });

    w.cap("screen.text",
          "Show text on this device's screen, wrapped to its width. seconds: how long it stays before the "
          "interface comes back (0, the default, keeps it until the next call or a key). size 1 to 6 (default 2: about 13 "
          "characters by 17 lines held upright; device.info's screen columns and rows say how many fit). color and background: a name (white, black, red, green, blue, "
          "yellow, orange, cyan, magenta, grey) or #rrggbb. Empty text brings the interface back. The font is "
          "ASCII; other characters show as ?.",
          R"({"type":"object","additionalProperties":false,"required":["text"],"properties":{"text":{"type":"string"},"seconds":{"type":"number","minimum":0},"size":{"type":"integer","minimum":1,"maximum":6},"color":{"type":"string"},"background":{"type":"string"}}})",
          [this](rc::Call& c) {
              std::string text = ascii(c.args["text"] | "");
              int size = c.args["size"] | 2;
              if (size < 1 || size > 6) {
                  c.message = "size is 1 to 6.";
                  c.next = "Call screen.text with size from 1 (smallest) to 6.";
                  return false;
              }
              uint32_t fg = 0xFFFFFF, bg = 0x000000;
              for (auto key : {"color", "background"}) {
                  if (c.args[key].isNull()) continue;
                  if (!parse_color(c.args[key] | "", key[0] == 'c' ? fg : bg)) {
                      c.message = std::string(key) + " is not a colour this screen knows.";
                      c.next = "Give a name (white, black, red, green, blue, yellow, orange, cyan, magenta, grey) or #rrggbb.";
                      return false;
                  }
              }
              double seconds = c.args["seconds"] | 0.0;
              int cols = screen.columns(size), rows = screen.rows(size);
              std::vector<std::string> lines = text.empty() ? std::vector<std::string>() : wrap(text, cols);
              {
                  Lock l(mu);
                  showing_text = !text.empty();
                  text_raw = text;
                  text_bg = bg;
                  text_lines.clear();
                  for (int i = 0; i < (int)lines.size() && i < rows; i++) text_lines.push_back({lines[i], (uint8_t)size, fg});
                  text_until = showing_text && seconds > 0 ? now_ms() + (uint64_t)(seconds * 1000) : 0;
                  dirty = true;
              }
              c.result["shown"] = !text.empty();
              c.result["columns"] = cols;
              c.result["rows"] = rows;
              c.result["lines"] = lines.size();
              c.result["cut"] = (int)lines.size() > rows;       // more lines than the screen holds
              return true;
          });

    w.cap("screen.key",
          "Press a key of this device's interface, as its buttons do: next or prev (the tab: Devices, Assistant, "
          "Games, Settings), up or down (the row in a list), ok, back. Any key puts screen.text's text away. Gives "
          "the open tab and what the screen then shows.",
          R"({"type":"object","additionalProperties":false,"required":["key"],"properties":{"key":{"type":"string","enum":["next","prev","up","down","ok","back"]}}})",
          [this](rc::Call& c) {
              ui::Key k;
              if (!ui::key_of(c.args["key"] | "", k)) {
                  c.message = "No such key.";
                  c.next = std::string("Give key as one of: ") + ui::KEY_NAMES + ".";
                  return false;
              }
              key(k);
              Lock l(mu);
              c.result["tab"] = ui::Ui::TAB_NAMES[ui.tab()];
              c.result["showing"] = showing();
              return true;
          });

    w.cap("screen.shot",
          "What this device's screen was last sent, or a rectangle of it (x, y, width, height; the default is the "
          "whole screen): data is base64 of RGB565 pixels, two bytes each, the high byte first, rows top to "
          "bottom. At most 8192 pixels a call: take a tall screen in bands.",
          R"({"type":"object","additionalProperties":false,"properties":{"x":{"type":"integer","minimum":0},"y":{"type":"integer","minimum":0},"width":{"type":"integer","minimum":1},"height":{"type":"integer","minimum":1}}})",
          [this](rc::Call& c) {
              int x = c.args["x"] | 0, y = c.args["y"] | 0, W = screen.width(), H = screen.height();
#ifdef ROOK_BOARD_CO5300
              // On the stage the picture is the glass's own size: a call at the top takes a new
              // one, calls lower down go on with it.
              bool on;
              { Lock l(mu); on = stage_on() && stage.r; }
              if (on) { W = r3::W; H = r3::H; }
#endif
              int w = c.args["width"] | (W - x), h = c.args["height"] | (H - y);
              c.result["screen_width"] = W;
              c.result["screen_height"] = H;
              if (w < 1 || h < 1 || x + w > W || y + h > H) {
                  c.message = "That rectangle is not on the screen.";
                  c.next = "The screen is " + std::to_string(W) + " by " + std::to_string(H) + ".";
                  return false;
              }
              if ((long)w * h > 8192) {
                  c.message = "That is " + std::to_string((long)w * h) + " pixels; one call gives at most 8192.";
                  c.next = "Take it in bands: at this width, height " + std::to_string(8192 / w) + " at most, moving y.";
                  return false;
              }
              std::string raw;
#ifdef ROOK_BOARD_CO5300
              if (on) {
                  const uint16_t* p = y > 0 ? stage.last_shot() : nullptr;
                  if (!p) p = stage.shot();
                  if (p) {
                      raw.resize((size_t)w * h * 2);
                      size_t i = 0;
                      for (int r = y; r < y + h; r++)
                          for (int q = x; q < x + w; q++) { uint16_t v = p[r * W + q]; raw[i++] = (char)(v >> 8); raw[i++] = (char)v; }
                  }
              }
              if (raw.empty() && (on || !screen.shot(x, y, w, h, raw))) {
#else
              if (!screen.shot(x, y, w, h, raw)) {
#endif
                  c.message = "The screen has no picture to give.";
                  c.next = "device.info says whether the screen started.";
                  return false;
              }
              c.result["x"] = x;
              c.result["y"] = y;
              c.result["width"] = w;
              c.result["height"] = h;
              c.result["format"] = "rgb565be";
              c.result["frames"] = screen.frames.load();
              c.result["data"] = rc::b64((const uint8_t*)raw.data(), raw.size());
              return true;
          });

    w.cap("screen.rookie",
          "Set what Rookie, the animated rook on the Assistant tab, is doing: state is auto (the default: he "
          "follows the link: asleep with no Wi-Fi, loading while the mote reaches its hub, idle once linked) or "
          "one of his states (idle, listening, thinking, waiting, confused, talking, happy, error, sleeping, "
          "loading, working and more: states lists them), for seconds (0: until the next call). theme recolours "
          "him (themes lists them) and is kept. With no arguments it only reports."
#ifdef ROOK_BOARD_CO5300
          " stage gives him the whole glass in three dimensions: live (he does what state says), reel (he goes "
          "through everything he can do) or off (the tabs), and is kept. There look is one of looks (each with its own sounds), volume is "
          "how loud he is on the speaker (0 to 100; 0 is silent; kept), "
          "variant picks one of a state's ways of doing it, and states include enter, exit and hidden.",
          R"({"type":"object","additionalProperties":false,"properties":{"state":{"type":"string"},"seconds":{"type":"number","minimum":0},"theme":{"type":"string"},"stage":{"type":"string","enum":["live","reel","off"]},"look":{"type":"string"},"volume":{"type":"integer","minimum":0,"maximum":100},"variant":{"type":"integer","minimum":0}}})",
#else
          ,
          R"({"type":"object","additionalProperties":false,"properties":{"state":{"type":"string"},"seconds":{"type":"number","minimum":0},"theme":{"type":"string"}}})",
#endif
          [this](rc::Call& c) {
              Lock l(mu);
              JsonArray st = c.result["states"].to<JsonArray>();
              for (auto& x : Rookie::states()) st.add(x);
              JsonArray th = c.result["themes"].to<JsonArray>();
              for (auto& x : Rookie::themes()) th.add(x);
              if (!c.args["theme"].isNull()) {
                  std::string t = c.args["theme"] | "";
                  if (!ui.rookie.theme(t)) {
                      c.message = "Rookie has no theme called that.";
                      c.next = "Give theme as one of themes.";
                      return false;
                  }
                  nvs.put(NS, "theme", t);
#ifdef ROOK_BOARD_CO5300
                  stage.theme = t;
                  nvs.put(NS, "theme3d", t);
#endif
              }
#ifdef ROOK_BOARD_CO5300
              if (!c.args["look"].isNull()) {
                  std::string l = c.args["look"] | "";
                  bool known = false;
                  for (auto& x : Rookie3D::looks()) known = known || x == l;
                  if (!known && !l.empty()) {
                      c.message = "Rookie has no look called that.";
                      c.next = "Give look as one of looks (empty: the reel changes it as it likes).";
                      return false;
                  }
                  if (known) stage.look = l;
                  stage.pinned = known;
                  nvs.put(NS, "look", l);
              }
              if (!c.args["volume"].isNull()) volume(c.args["volume"] | 60);
              if (!c.args["stage"].isNull()) {
                  std::string m = c.args["stage"] | "";
                  stage_mode(m == "reel" ? Stage::REEL : m == "live" ? Stage::LIVE : Stage::OFF);
                  if (m == "reel") ui.mood("auto", 0, (uint32_t)now_ms());
              }
              std::string want = c.args["state"] | "";
              stage.variant = c.args["variant"] | -1;
              stage.again = !want.empty() && want != "auto";
              if (want == "auto") { stage.state.clear(); stage_mood = false; }
              if (stage_on() && (want == "enter" || want == "exit" || want == "hidden")) {
                  ui.mood("auto", 0, (uint32_t)now_ms());
                  stage.state = want;
                  stage_mood = false;
              } else
#endif
              if (!c.args["state"].isNull()) {
                  double seconds = c.args["seconds"] | 0.0;
                  if (!ui.mood(c.args["state"] | "", (uint32_t)seconds, (uint32_t)now_ms())) {
                      c.message = "Rookie has no state called that.";
                      c.next = "Give state as auto or one of states.";
                      return false;
                  }
              }
              dirty = true;
              c.result["state"] = ui.mood();
              c.result["theme"] = ui.rookie.theme();
#ifdef ROOK_BOARD_CO5300
              c.result["stage"] = Stage::mode_name(stage.mode);
              c.result["look"] = stage.look;
              c.result["volume"] = speaker.volume();
              JsonArray lk = c.result["looks"].to<JsonArray>();
              for (auto& x : Rookie3D::looks()) lk.add(x);
#endif
              return true;
          });

#ifdef ROOK_BOARD_BATTERY
    w.cap("battery.status",
          "This device's battery: volts at the cell, percent charged (a lithium cell's curve), status (charging, "
          "fully-charged or discharging) and usb, whether a computer is on its USB plug. The board gives no charger "
          "signal, so status is worked out: on USB, or at 4.15 V and above, it is charging, or fully-charged from "
          "4.15 V; otherwise discharging. With no cell fitted it reads the charger's own voltage.",
          NO_ARGS, [this](rc::Call& c) {
              float v = battery_volts();
              bool usb = Serial.isPlugged();
              c.result["volts"] = round(v * 100) / 100.0;
              c.result["percent"] = battery_percent(v);
              c.result["status"] = power_status(v, usb);
              c.result["usb"] = usb;
              return true;
          });
#endif

    // The firmware feed's side (docs/firmware.md): the hub sends a build in pieces over the link.
    w.cap("firmware.status",
          "This device's kind and running version, the update's state, its firmware slots, and the size of piece "
          "firmware.write takes (chunk).",
          R"({"type":"object","properties":{}})", [this](rc::Call& c) {
              c.result["kind"] = ROOK_KIND;
              c.result["version"] = ROOK_FW_VERSION;
              c.result["chunk"] = CHUNK;
              c.result["asked"] = false;
              fill_update(c.result.as<JsonObject>());
              return true;
          });

    w.cap("firmware.begin",
          "Start taking a build into the spare slot: its version, size in bytes and SHA-256 (hex), and trial, the "
          "seconds the new build has to reach a Rook Core hub before the device goes back to this one (default 300).",
          R"({"type":"object","required":["size","sha256"],"properties":{"version":{"type":"string"},"size":{"type":"integer","minimum":1},"sha256":{"type":"string"},"trial":{"type":"integer","minimum":0}}})",
          [this](rc::Call& c) {
              std::string err;
              if (!update_begin((size_t)(c.args["size"] | 0), c.args["sha256"] | "", c.args["version"] | "",
                                (uint32_t)(c.args["trial"] | ROOK_TRIAL_S), err)) {
                  c.message = "The update could not start: " + err + ".";
                  c.next = "firmware.status shows the spare slot's room; send a build that fits.";
                  return false;
              }
              c.result["chunk"] = CHUNK;
              c.result["offset"] = 0;
              return true;
          });

    w.cap("firmware.write",
          "The next piece of the build firmware.begin started: offset (bytes taken so far) and data (base64).",
          R"({"type":"object","required":["offset","data"],"properties":{"offset":{"type":"integer","minimum":0},"data":{"type":"string"}}})",
          [this](rc::Call& c) {
              size_t at = (size_t)(c.args["offset"] | (int64_t)0);
              std::string raw, err;
              {
                  Lock l(mu);
                  if (up_state != "receiving") {
                      c.message = "No update is being taken (state " + up_state + ").";
                      c.next = "Call firmware.begin first.";
                      return false;
                  }
                  if (at != up_got) {
                      c.message = "This piece starts at " + std::to_string(at) + "; the next byte is " +
                                  std::to_string(up_got) + ".";
                      c.next = "Send the piece that starts at " + std::to_string(up_got) + ".";
                      c.result["offset"] = up_got;
                      return false;
                  }
              }
              if (!rc::unb64(c.args["data"] | "", raw)) {
                  c.message = "data is not base64.";
                  c.next = "Send the piece as standard base64 with padding.";
                  return false;
              }
              if (!update_write((const uint8_t*)raw.data(), raw.size(), err)) {
                  update_failed(err);
                  c.message = "The piece could not be written: " + err + ".";
                  c.next = "Start again with firmware.begin.";
                  return false;
              }
              Lock l(mu);
              c.result["offset"] = up_got;
              return true;
          });

    w.cap("firmware.finish",
          "Check the build firmware.begin and firmware.write sent against its SHA-256, boot it next, and restart "
          "into it. It is on trial until it reaches a Rook Core hub.",
          R"({"type":"object","properties":{}})", [this](rc::Call& c) {
              std::string err;
              if (!update_finish(err)) {
                  update_failed(err);
                  c.message = "The build was not taken: " + err + ".";
                  c.next = "Send it again from firmware.begin.";
                  return false;
              }
              c.result["restarting"] = true;
              c.result["version"] = up_version;
              return true;
          });
}

// ---- Wi-Fi: the saved networks, the last one used first ----------------------------------------------

static void wifi_task() {
    uint32_t wait = 0;
    while (true) {
        if (WiFi.status() == WL_CONNECTED && !mote.wifi_dirty) {
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }
        mote.wifi_dirty = false;
        JsonDocument d;
        deserializeJson(d, mote.nvs.get(NS, "wifi"));
        std::vector<std::pair<std::string, std::string>> nets;
        std::string last = mote.nvs.get(NS, "wifi_last");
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
                mote.nvs.put(NS, "wifi_last", n.first);
                say("wifi: on " + n.first + " as " + mote.ip());
                joined = true;
                break;
            }
        }
        mote.dirty = true;
        if (joined) {
            wait = 0;
        } else {
            say("wifi: none of the saved networks took this device");
            wait = wait ? (wait * 2 > 30000 ? 30000 : wait * 2) : 1000;
            vTaskDelay(pdMS_TO_TICKS(wait));
        }
    }
}

// ---- the serial console ------------------------------------------------------------------------------
// One command a line. Words are parted by tabs when the line has one (so an SSID or a password
// may hold spaces), else by the first spaces. Nothing secret is echoed.

static void restart_soon(const std::string& why) {
    say(why + "; restarting");
    delay(300);
    ESP.restart();
}

static void console(const std::string& line) {
    char sep = line.find('\t') != std::string::npos ? '\t' : ' ';
    size_t sp = line.find(sep);
    std::string verb = line.substr(0, sp), rest = sp == std::string::npos ? "" : line.substr(sp + 1);
    if (verb == "wifi" && !rest.empty()) {
        size_t s2 = rest.find(sep);
        std::string ssid = rest.substr(0, s2), pass = s2 == std::string::npos ? "" : rest.substr(s2 + 1);
        JsonDocument d;
        deserializeJson(d, mote.nvs.get(NS, "wifi"));
        JsonDocument out;
        JsonArray a = out.to<JsonArray>();
        JsonObject first = a.add<JsonObject>();
        first["ssid"] = ssid;
        first["pass"] = pass;
        for (JsonObjectConst n : d.as<JsonArrayConst>())
            if (std::string(n["ssid"] | "") != ssid) a.add(n);
        std::string j;
        serializeJson(out, j);
        mote.nvs.put(NS, "wifi", j);
        mote.wifi_dirty = true;
        say("saved Wi-Fi " + ssid);
    } else if (verb == "hub" && !rest.empty()) {
        mote.nvs.put(NS_CORE, "hub", rest);
        restart_soon("hub saved: " + rest);
    } else if (verb == "name" && !rest.empty()) {
        mote.nvs.put(NS, "name", rest);
        restart_soon("name saved: " + rest);
    } else if (verb == "token" && !rest.empty()) {
        mote.nvs.put(NS_CORE, "token", rest);
        restart_soon("join token saved");
    } else if (verb == "rot" && !rest.empty()) {
        mote.nvs.put_int(NS, "rot", atoi(rest.c_str()) & 3);
#ifdef ROOK_BOARD_CO5300
        Lock l(mote.mu);                              // the glass is square and turned as it is sent: at once
        mote.screen.rotation = atoi(rest.c_str()) & 3;
        mote.screen.forget();
        mote.dirty = true;
        say("rotation " + std::to_string(mote.screen.rotation));
#else
        restart_soon("rotation saved");
#endif
    } else if (verb == "theme" && !rest.empty()) {
        Lock l(mote.mu);
        if (mote.ui.rookie.theme(rest)) {
            mote.nvs.put(NS, "theme", rest);
            mote.dirty = true;
            say("theme saved: " + rest);
        } else {
            std::string all;
            for (auto& t : Rookie::themes()) all += (all.empty() ? "" : ", ") + t;
            say("no such theme; they are: " + all);
        }
    } else if (verb == "tz" && !rest.empty()) {
        // A POSIX TZ ("CST6CDT,M3.2.0,M11.1.0"): the clock in the bar is in it.
        mote.nvs.put(NS, "tz", rest);
        setenv("TZ", rest.c_str(), 1);
        tzset();
        mote.dirty = true;
        say("time zone saved: " + rest);
    } else if (verb == "forget") {
        // The hub's approval and any join token: the next start knocks again, with the same key.
        mote.nvs.erase(NS_CORE, "identity");
        mote.nvs.erase(NS_CORE, "token");
        restart_soon("approval forgotten");
    } else if (verb == "status") {
        say("Rook mote " ROOK_FW_VERSION " (" ROOK_KIND ") on " + mote.ota.running() + "; name " + mote.name +
            "; moniker " + worker->moniker() + "; key " + worker->key_hex() + "; hub " + worker->hub() + "; " +
            worker->status() + "; wifi " + mote.ssid() + " " + mote.ip() + "; mac " + mote.mac());
#ifdef ROOK_BOARD_CO5300
    } else if (verb == "stage") {
        // stage off|live|reel; stage look <name>; stage theme <name>; stage state <name>[:variant]
        size_t s2 = rest.find(sep);
        std::string what = rest.substr(0, s2), arg = s2 == std::string::npos ? "" : rest.substr(s2 + 1);
        Lock l(mote.mu);
        if (what == "off" || what == "live" || what == "reel") mote.stage_mode(what == "off" ? Stage::OFF : what == "live" ? Stage::LIVE : Stage::REEL);
        else if (what == "look") mote.stage.look = arg, mote.stage.pinned = !arg.empty();
        else if (what == "theme") mote.stage.theme = arg;
        else if (what == "volume") mote.volume(atoi(arg.c_str()));
        else if (what == "cue") mote.speaker.play((uint8_t)atoi(arg.c_str()));
#ifdef ROOK_AUDIO_TEST
        else if (what == "hear") {                            // the room, then the look's motif, through the microphone
            float a, b, x, y;
            mote.speaker.hush();
            delay(300);
            mote.speaker.hear(1, 1000, a, x);
            for (int i = 0; i < 3; i++) mote.speaker.play(cue::SIGN);
            mote.speaker.hear(1, 1000, b, y);
            say("heard: quiet " + std::to_string(a) + ", playing " + std::to_string(b));
        }
#endif
        else if (what == "state") {
            size_t c = arg.find(':');
            mote.stage.variant = c == std::string::npos ? -1 : atoi(arg.c_str() + c + 1);
            mote.stage.state = arg.substr(0, c);
            mote.stage.again = !arg.empty();
        }
        say(std::string("stage ") + Stage::mode_name(mote.stage.mode) + ", " + mote.stage.look + ", " + mote.stage.theme + "; volume " + std::to_string(mote.speaker.volume()) + (mote.speaker.ok() ? "" : " (no codec)") +
            ", cues " + std::to_string(mote.speaker.cues.load()) + ", us per 10 ms " + std::to_string(mote.speaker.cost.load()) + ", late " + std::to_string(mote.speaker.late.load()));
        if (Rookie3D* r = mote.stage.r) {                  // and where a frame's time goes, since last asked
            static uint32_t at = 0;
            uint32_t n = std::max<uint32_t>(1, mote.stage.frames - at);
            uint32_t* s = r->scene.spent;
            say("us a frame: behind " + std::to_string(s[0] / n) + ", solids " + std::to_string(s[1] / n) + ", shapes " + std::to_string(s[2] / n) +
                ", ring " + std::to_string(s[3] / n) + "; layout " + std::to_string((int)(mote.stage.lay_ms * 1000)) + "; all " +
                std::to_string((int)(mote.stage.ms * 1000)) + "; heap " + std::to_string(ESP.getFreeHeap()) + "; size " + std::to_string(sizeof(Rookie3D)) + "; " + std::to_string(n) + " frames");
            for (int i = 0; i < 4; i++) s[i] = 0;
            at = mote.stage.frames;
        }
    } else if (verb == "shot") {
        // The stage's next frame, as base64 of RGB565, high byte first, a row a line.
        bool armed;
        { Lock l(mote.mu); armed = mote.stage_on() && mote.stage.arm(); }
        if (armed) mote.stage_tick((uint32_t)now_ms());     // this is the screen's own task: draw it now
        const uint16_t* p = armed ? mote.stage.last_shot() : nullptr;
        if (!p) { say("no stage to picture: stage live"); return; }
        std::string row(r3::W * 2, 0);
        for (int y = 0; y < r3::H; y++) {
            for (int x = 0; x < r3::W; x++) { uint16_t v = p[y * r3::W + x]; row[x * 2] = (char)(v >> 8); row[x * 2 + 1] = (char)v; }
            Serial.println(("shot " + std::to_string(y) + " " + rc::b64((const uint8_t*)row.data(), row.size())).c_str());
        }
        say("shot done: " + mote.stage.look + ", " + mote.stage.theme + ", " + mote.stage.r->state());
#endif
    } else if (verb == "restart") {
        ESP.restart();
    } else if (!verb.empty()) {
        say("commands: wifi <ssid> <password> | hub <url> | name <name> | token <join token> | rot <0-3> | "
            "theme <name> | tz <POSIX TZ> | forget | status | restart"
#ifdef ROOK_BOARD_CO5300
            " | stage off|live|reel | stage look|theme|state <name> | stage volume <0-100> | shot"
#endif
        );
    }
}

static std::string hub_url() {
    std::string h = mote.nvs.get(NS_CORE, "hub");
    return h.empty() ? std::string(ROOK_HUB) : h;
}

void setup() {
    log_mu = xSemaphoreCreateMutex();
    Serial.setRxBufferSize(2048);                     // a join token is one long line
    Serial.begin(115200);
    board::begin();                                   // the pins of parts this firmware leaves alone
    Wire.begin(board::I2C_SDA, board::I2C_SCL);
    Wire.setClock(400000);
    Wire.setTimeOut(20);
    mote.screen.begin(mote.nvs.get_int(NS, "rot", board::LCD_ROTATION));
#ifdef ROOK_BOARD_ROUND
    mote.ui.round(true);
#endif
#ifdef ROOK_BOARD_TOUCH
    mote.touch_begin();
#endif
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    configTime(0, 0, "pool.ntp.org", "time.cloudflare.com");
    std::string tz = mote.nvs.get(NS, "tz");
    if (!tz.empty()) {                                // else the bar's clock is in UTC
        setenv("TZ", tz.c_str(), 1);
        tzset();
    }
    mote.ui.rookie.theme(mote.nvs.get(NS, "theme"));  // one not known leaves the site's default
#ifdef ROOK_BOARD_CO5300
    mote.stage_begin();
#endif
#ifdef ROOK_BOARD_BUTTON
    pinMode(board::BUTTON_BOOT, INPUT_PULLUP);
#endif
#ifdef ROOK_BOARD_PWR_KEY
    pinMode(board::BUTTON_PWR, INPUT_PULLUP);
#endif

    mote.name = mote.nvs.get(NS, "name");
    if (mote.name.empty()) {
        std::string m = mote.mac();                   // "mote-e33c": the MAC's last two bytes
        mote.name = "mote-" + m.substr(12, 2) + m.substr(15, 2);
    }
    WiFi.setHostname(mote.name.c_str());
    worker = new rc::Worker(mote);
    mote.worker = worker;
    mote.caps(*worker);
    mote.begin_trial();
    std::string hub = hub_url();
    worker->begin(hub, mote.name, mote.nvs.get(NS_CORE, "token"));
    // The build's marks (rc_mark.h), read here so the linker keeps them in the image.
    say(std::string(rc_firmware_mark) + " " + (rc_firmware_mark + strlen(rc_firmware_mark) + 1));
    say("Rook mote " ROOK_FW_VERSION " on " + mote.ota.running() + "; name " + mote.name + "; key " + worker->key_hex() +
        (hub.empty() ? "; no hub set: type  hub <url>" : "; hub " + hub));
    if (hub.empty()) mote.state("no hub set");

    spawn_task(wifi_task, "rook-wifi", 4096);
    if (!hub.empty()) spawn_task([]() { worker->run(); }, "rook-worker", WORKER_STACK);
}

void loop() {
    static std::string line;
    while (Serial.available()) {
        char c = (char)Serial.read();
        if (c == '\n' || c == '\r') {
            if (!line.empty()) console(line);
            line.clear();
        } else if (line.size() < 2048) {
            line += c;
        }
    }
#ifdef ROOK_BOARD_BUTTON
    mote.button(digitalRead(board::BUTTON_BOOT) == LOW);
#endif
#ifdef ROOK_BOARD_PWR_KEY
    mote.pwr_button(digitalRead(board::BUTTON_PWR) == LOW);
#endif
#ifdef ROOK_BOARD_TOUCH
    mote.touch_poll();
#endif
    mote.tick();
#ifdef ROOK_BOARD_CO5300
    delay(mote.stage_was ? 1 : 10);
#else
    delay(10);
#endif
}
