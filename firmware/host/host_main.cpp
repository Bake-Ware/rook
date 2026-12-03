// The Rook remote's firmware, built for a PC: rookcore and the remote app exactly as the
// ESP32-S3 runs them, with this file standing in for the board. It is how the firmware is
// proved without a device (docs/firmware.md, "Proof"): it knocks on a real hub, links over
// Telesthete, heartbeats, answers the remote's caps, sends remote.button events, and takes a
// firmware update into an emulated spare slot, booting it on trial with the bootloader's
// rollback emulated.
//
//   rook-remote-host --state DIR --hub http://127.0.0.1:8740 [--name N] [--token JWT]
//                    [--layout up,down,...] [--version V]
//
// Standard input, one line each: "press NAME", "long NAME", "key KEY press|long", "quit".
// The screen and the log go to standard output: lines that start "screen|" and "log|".
//
// State in DIR, one JSON file per settings namespace (rook-remote, rook-buttons, rook-core),
// and the slots: slot-a.bin, slot-b.bin, boot (a or b), pending (the slot on trial) and
// tried (it booted once on trial). A slot image is "ROOKHOST\n" and any bytes that carry the
// firmware marks (rc_mark.h) for kind remote-host: what an image of the real board carries.
#include "rc_crypto.h"
#include "rc_net.h"
#include "rc_worker.h"
#include "remote_app.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <mutex>
#include <sstream>
#include <thread>

static std::string state_dir, version_built = "1.0.0";
static std::mutex out_mu;
static std::vector<std::string> args_kept;

static void out(const std::string& kind, const std::string& line) {
    std::lock_guard<std::mutex> g(out_mu);
    std::cout << kind << "|" << line << std::endl;
}

static std::string slurp(const std::string& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return "";
    std::stringstream s;
    s << f.rdbuf();
    return s.str();
}

static void spit(const std::string& path, const std::string& data) {
    std::string tmp = path + ".tmp";
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        f << data;
    }
    rename(tmp.c_str(), path.c_str());
}

static uint64_t now_ms() {
    using namespace std::chrono;
    return (uint64_t)duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

// ---- the network ----------------------------------------------------------------------

class TcpConn : public rc::Conn {
public:
    explicit TcpConn(int fd) : fd_(fd) {}
    ~TcpConn() override { close(); }
    bool write(const uint8_t* p, size_t n) override {
        while (n) {
            ssize_t w = ::send(fd_, p, n, MSG_NOSIGNAL);
            if (w <= 0) return false;
            p += w;
            n -= (size_t)w;
        }
        return true;
    }
    int read(uint8_t* buf, size_t n, uint32_t wait_ms) override {
        if (fd_ < 0) return -1;
        pollfd pf{fd_, POLLIN, 0};
        int r = poll(&pf, 1, (int)wait_ms);
        if (r == 0) return 0;
        if (r < 0) return -1;
        ssize_t got = ::recv(fd_, buf, n, 0);
        return got <= 0 ? -1 : (int)got;
    }
    void close() override {
        if (fd_ >= 0) ::close(fd_);
        fd_ = -1;
    }

private:
    int fd_;
};

class HostDialer : public rc::Dialer {
public:
    rc::Conn* dial(const std::string& host, uint16_t port, bool tls, std::string& err) override {
        if (tls) {
            err = "the host build speaks plain http only; TLS is the device's (WiFiClientSecure)";
            return nullptr;
        }
        addrinfo hints{}, *res = nullptr;
        hints.ai_socktype = SOCK_STREAM;
        if (getaddrinfo(host.c_str(), std::to_string(port).c_str(), &hints, &res) != 0 || !res) {
            err = "cannot resolve " + host;
            return nullptr;
        }
        int fd = -1;
        for (addrinfo* a = res; a; a = a->ai_next) {
            fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
            if (fd < 0) continue;
            if (connect(fd, a->ai_addr, a->ai_addrlen) == 0) break;
            ::close(fd);
            fd = -1;
        }
        freeaddrinfo(res);
        if (fd < 0) {
            err = "cannot connect to " + host + ":" + std::to_string(port);
            return nullptr;
        }
        int one = 1;
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        return new TcpConn(fd);
    }
    uint64_t ms() override { return now_ms(); }
    void random(uint8_t* out, size_t n) override {
        std::ifstream f("/dev/urandom", std::ios::binary);
        f.read((char*)out, (std::streamsize)n);
    }
};

// ---- settings, as JSON files per namespace -----------------------------------------------

class FilePrefs : public remote::Prefs {
public:
    std::string get(const char* ns, const char* key) override {
        std::lock_guard<std::mutex> g(mu_);
        JsonDocument d = load(ns);
        return d[key].is<const char*>() ? std::string(d[key].as<const char*>()) : "";
    }
    void put(const char* ns, const char* key, const std::string& v) override {
        std::lock_guard<std::mutex> g(mu_);
        JsonDocument d = load(ns);
        d[key] = v;
        save(ns, d);
    }
    void erase(const char* ns, const char* key) override {
        std::lock_guard<std::mutex> g(mu_);
        JsonDocument d = load(ns);
        d.remove(key);
        save(ns, d);
    }
    int get_int(const char* ns, const char* key, int fallback) override {
        std::lock_guard<std::mutex> g(mu_);
        JsonDocument d = load(ns);
        return d[key].is<int>() ? d[key].as<int>() : fallback;
    }
    void put_int(const char* ns, const char* key, int v) override {
        std::lock_guard<std::mutex> g(mu_);
        JsonDocument d = load(ns);
        d[key] = v;
        save(ns, d);
    }
    bool get_bytes(const char* ns, const char* key, uint8_t* out, size_t n) override {
        std::string h = get(ns, key);
        return rc::unhex(h, out, n);
    }
    void put_bytes(const char* ns, const char* key, const uint8_t* data, size_t n) override {
        put(ns, key, rc::hex(data, n));
    }

private:
    std::mutex mu_;
    JsonDocument load(const char* ns) {
        JsonDocument d;
        deserializeJson(d, slurp(state_dir + "/" + ns + ".json"));
        if (!d.is<JsonObject>()) d.to<JsonObject>();
        return d;
    }
    void save(const char* ns, JsonDocument& d) {
        std::string s;
        serializeJson(d, s);
        spit(state_dir + "/" + ns + ".json", s);
    }
};

class CoreStore : public rc::Store {
public:
    explicit CoreStore(FilePrefs& p) : p_(p) {}
    std::string get(const char* key) override { return p_.get("rook-core", key); }
    void put(const char* key, const std::string& v) override { p_.put("rook-core", key, v); }
    void erase(const char* key) override { p_.erase("rook-core", key); }

private:
    FilePrefs& p_;
};

// ---- the screen: 5 columns by 16 rows, as the remote held upright ------------------------

class TextCanvas : public remote::Canvas {
public:
    int columns() override { return 5; }
    int rows() override { return 16; }
    void draw(const std::vector<std::string>& lines, int hl) override {
        std::string s;
        for (size_t i = 0; i < lines.size(); i++) s += (i ? "/" : "") + std::string((int)i == hl ? ">" : "") + lines[i];
        if (s == last_) return;
        last_ = s;
        out("screen", s);
    }

private:
    std::string last_;
};

// ---- the slots, and the bootloader's part of an update ------------------------------------

class FileSlots : public remote::Slots {
public:
    static std::string path(const std::string& slot) { return state_dir + "/slot-" + slot + ".bin"; }
    static std::string boot() {
        std::string b = slurp(state_dir + "/boot");
        return b == "b" ? "b" : "a";
    }
    static std::string other(const std::string& s) { return s == "a" ? "b" : "a"; }
    // What the bootloader does at start: a build on trial that already booted once on trial
    // and was never kept is given up, and the one before boots (ESP-IDF app rollback).
    static void bootloader() {
        std::string pending = slurp(state_dir + "/pending");
        if (pending.empty() || pending != boot()) return;
        if (!slurp(state_dir + "/tried").empty()) {
            out("log", "bootloader: the build on trial was not kept; booting the one before");
            spit(state_dir + "/boot", other(pending));
            unlink((state_dir + "/pending").c_str());
            unlink((state_dir + "/tried").c_str());
            return;
        }
        spit(state_dir + "/tried", "1");
    }
    static std::string mark(const std::string& img, const std::string& name) {
        std::string m = "rook-firmware-" + name + ":";
        size_t at = img.find(m);
        if (at == std::string::npos) return "";
        size_t end = img.find('\0', at + m.size());
        return end == std::string::npos ? "" : img.substr(at + m.size(), end - at - m.size());
    }
    static std::string version() {
        std::string img = slurp(path(boot()));
        if (img.rfind("ROOKHOST\n", 0) != 0) return version_built;      // the factory build
        return mark(img, "version");
    }
    std::string running() override { return "slot-" + boot(); }
    size_t room() override { return 4 * 1024 * 1024; }
    bool trial() override { return slurp(state_dir + "/pending") == boot(); }
    bool begin(size_t size, std::string& err) override {
        if (size > room()) {
            err = "the build (" + std::to_string(size) + " bytes) is bigger than the spare slot (" +
                  std::to_string(room()) + ")";
            return false;
        }
        f_.reset(new std::ofstream(path(other(boot())), std::ios::binary | std::ios::trunc));
        return (bool)*f_;
    }
    bool write(const uint8_t* p, size_t n, std::string& err) override {
        if (!f_ || !f_->write((const char*)p, (std::streamsize)n)) {
            err = "the spare slot could not be written";
            return false;
        }
        return true;
    }
    bool finish(std::string& err) override {
        if (!f_) { err = "nothing was written"; return false; }
        f_->close();
        f_.reset();
        std::string img = slurp(path(other(boot())));
        if (img.rfind("ROOKHOST\n", 0) != 0 || mark(img, "kind") != "remote-host" || mark(img, "version").empty()) {
            err = "not a build for this board (no ROOKHOST header, or not kind remote-host)";
            return false;
        }
        std::string next = other(boot());
        spit(state_dir + "/boot", next);
        spit(state_dir + "/pending", next);
        unlink((state_dir + "/tried").c_str());
        return true;
    }
    void abort() override { f_.reset(); }
    void keep() override {
        unlink((state_dir + "/pending").c_str());
        unlink((state_dir + "/tried").c_str());
    }
    void back() override {
        spit(state_dir + "/boot", other(boot()));
        unlink((state_dir + "/pending").c_str());
        unlink((state_dir + "/tried").c_str());
        restart_process();
    }
    static void restart_process() {
        out("log", "restarting");
        std::vector<char*> argv;
        for (auto& a : args_kept) argv.push_back((char*)a.c_str());
        argv.push_back(nullptr);
        execv("/proc/self/exe", argv.data());
        _exit(3);
    }

private:
    std::unique_ptr<std::ofstream> f_;
};

// ---- the board and the device -----------------------------------------------------------

class HostBoard : public remote::Board, public rc::Device {
public:
    FilePrefs prefs_;
    CoreStore store_{prefs_};
    TextCanvas canvas_;
    FileSlots slots_;
    HostDialer dialer_;
    remote::App* app = nullptr;
    std::string name;

    remote::Prefs& prefs() override { return prefs_; }
    remote::Canvas& canvas() override { return canvas_; }
    remote::Slots& slots() override { return slots_; }
    rc::Dialer& dialer() override { return dialer_; }
    std::string wifi_ssid() override { return "host"; }
    int wifi_rssi() override { return -40; }
    std::string ip() override { return "127.0.0.1"; }
    void wifi_changed() override {}
    uint64_t ms() override { return now_ms(); }
    void sleep(uint32_t ms) override { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }
    uint32_t heap() override { return 200000; }
    void restart() override { FileSlots::restart_process(); }
    void spawn(std::function<void()> fn) override { std::thread(fn).detach(); }
    void log(const std::string& line) override { out("log", line); }
    std::string version() override { return FileSlots::version(); }
    std::string kind() override { return "remote-host"; }

    // rc::Device
    rc::Store& store() override { return store_; }
    void seed(uint8_t out[32]) override {
        if (prefs_.get_bytes("rook-remote", "seed", out, 32)) return;
        dialer_.random(out, 32);
        prefs_.put_bytes("rook-remote", "seed", out, 32);
    }
    void spawn(std::function<void()> fn, const char*) override { std::thread(fn).detach(); }
    void facts(JsonObject f) override {
        f["os"] = "host";
        f["arch"] = "x86_64";
        f["hostname"] = name;
        f["form"] = "esp32-host";
        f["version"] = version();
    }
    void health(JsonObject h) override {
        h["heap_free"] = heap();
        h["uptime"] = (double)(now_ms() - started) / 1000.0;
    }
    std::string gateway_mac() override { return ""; }
    std::vector<std::string> macs() override { return {}; }
    void state(const std::string& s) override {
        out("state", s);
        if (app) app->worker_state(s);
    }
    void reached() override {
        if (app) app->reached();
    }
    uint64_t started = now_ms();
};

int main(int argc, char** argv) {
    for (int i = 0; i < argc; i++) args_kept.push_back(argv[i]);
    std::string hub, name, token, layout;
    for (int i = 1; i + 1 < argc; i += 2) {
        std::string k = argv[i], v = argv[i + 1];
        if (k == "--state") state_dir = v;
        else if (k == "--hub") hub = v;
        else if (k == "--name") name = v;
        else if (k == "--token") token = v;
        else if (k == "--layout") layout = v;
        else if (k == "--version") version_built = v;
    }
    if (state_dir.empty() || hub.empty()) {
        fprintf(stderr, "usage: %s --state DIR --hub URL [--name N] [--token JWT] [--layout a,b,...]\n", argv[0]);
        return 2;
    }
    FileSlots::bootloader();
    static HostBoard board;
    if (!name.empty()) board.prefs_.put("rook-remote", "name", name);
    if (!layout.empty() && board.prefs_.get("rook-buttons", "layout").empty()) {
        JsonDocument d;
        JsonArray p = d["pairs"].to<JsonArray>(), n = d["names"].to<JsonArray>();
        std::stringstream ss(layout);
        std::string item;
        int i = 0;
        while (std::getline(ss, item, ',')) {
            p.add("h" + std::to_string(i++));
            n.add(item);
        }
        std::string j;
        serializeJson(d, j);
        board.prefs_.put("rook-buttons", "layout", j);
    }
    if (!token.empty() && board.store_.get("token").empty()) board.store_.put("token", token);
    static rc::Worker worker(board);
    static remote::App app(board, worker);
    board.app = &app;
    board.name = app.name();
    app.begin();
    worker.begin(hub, app.name(), board.store_.get("token"));
    out("log", "Rook remote (host build) " + board.version() + " on " + board.slots_.running() + "; key " + worker.key_hex());
    std::thread([]() { worker.run(); }).detach();
    std::thread([]() {
        while (true) {
            app.tick();
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
    }).detach();
    std::string line;
    while (std::getline(std::cin, line)) {
        std::stringstream ss(line);
        std::string verb, a, b;
        ss >> verb >> a >> b;
        if (verb == "quit") break;
        remote::Press p;
        if (verb == "press" || verb == "long") {
            p.name = a;
            p.action = verb;
            p.held_ms = verb == "long" ? 700 : 80;
            app.press(p);
        } else if (verb == "key") {
            p.key = a;
            p.action = b.empty() ? "press" : b;
            p.held_ms = 80;
            app.press(p);
        }
    }
    _exit(0);
}
