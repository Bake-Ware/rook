// The Rook remote on Rook Core: what it does, apart from its hardware. The ESP32-S3 build
// (firmware/remote) and the host build (firmware/host) both run this, each with its own Board:
// the screen, the settings store, the firmware slots and Wi-Fi.
//
// Caps and events as the 0.5 remote had them (firmware-remote/manifest/remote.yaml on
// origin/live), same names, arguments and reply fields: remote.state, remote.display,
// remote.ask, remote.wait, remote.map, remote.wifi, remote.update; remote.button events.
// Plus the firmware feed's side (firmware.status, firmware.begin, firmware.write,
// firmware.finish) and the firmware.ask event (docs/firmware.md).
//
// Settings stay where the 0.5 firmware kept them, in its formats (NVS namespaces
// "rook-remote" and "rook-buttons"), so a remote that moves from 0.5 keeps its Wi-Fi, name,
// button layout, button names and targets, and its key: the same seed, so the same Ed25519
// identity key, which the switchover's sweep approves (deploy/move/approve_moved.py).
#pragma once
#include "rc_crypto.h"
#include "rc_worker.h"
#include <atomic>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

namespace remote {

class Prefs {
public:
    virtual ~Prefs() {}
    virtual std::string get(const char* ns, const char* key) = 0;
    virtual void put(const char* ns, const char* key, const std::string& value) = 0;
    virtual void erase(const char* ns, const char* key) = 0;
    virtual int get_int(const char* ns, const char* key, int fallback) = 0;
    virtual void put_int(const char* ns, const char* key, int value) = 0;
    virtual bool get_bytes(const char* ns, const char* key, uint8_t* out, size_t n) = 0;
    virtual void put_bytes(const char* ns, const char* key, const uint8_t* data, size_t n) = 0;
};

// What the screen shows: lines of text, one of them highlighted (-1: none).
class Canvas {
public:
    virtual ~Canvas() {}
    virtual int columns() = 0;                // characters per line
    virtual int rows() = 0;
    virtual void draw(const std::vector<std::string>& lines, int highlight) = 0;
};

// The firmware's two slots (U5): the running build, and the spare one an update goes into.
class Slots {
public:
    virtual ~Slots() {}
    virtual std::string running() = 0;       // the running slot's name
    virtual size_t room() = 0;                // the spare slot's size in bytes
    virtual bool trial() = 0;                 // the running build is new and not yet kept
    virtual bool begin(size_t size, std::string& err) = 0;
    virtual bool write(const uint8_t* data, size_t n, std::string& err) = 0;
    virtual bool finish(std::string& err) = 0;            // checked, and booted next
    virtual void abort() = 0;
    virtual void keep() = 0;                  // the build on trial is kept
    virtual void back() = 0;                  // the build on trial is given up: the one before boots
};

class Board {
public:
    virtual ~Board() {}
    virtual Prefs& prefs() = 0;
    virtual Canvas& canvas() = 0;
    virtual Slots& slots() = 0;
    virtual rc::Dialer& dialer() = 0;
    virtual std::string wifi_ssid() = 0;
    virtual int wifi_rssi() = 0;
    virtual std::string ip() = 0;
    virtual void wifi_changed() = 0;          // the saved networks changed
    virtual uint64_t ms() = 0;
    virtual void sleep(uint32_t ms) = 0;
    virtual uint32_t heap() = 0;
    virtual void restart() = 0;
    virtual void spawn(std::function<void()> fn) = 0;    // a task of its own
    virtual void log(const std::string& line) = 0;
    virtual std::string version() = 0;        // this build's version
    virtual std::string kind() = 0;           // what the firmware feed calls this kind of device
};

struct Press {
    std::string key;                          // the scanner's key for it: "0-2", "P3", "G2"; or "" with name
    std::string name;                         // a button named outright (the host build)
    std::string action;                       // "press" or "long"
    uint32_t held_ms = 0;
};

class App {
public:
    static const int EXPECTED = 11;           // the remote's buttons
    App(Board& b, rc::Worker& w) : board_(b), worker_(w) {}
    void begin();                             // caps on the worker; the layout; a build on trial
    void press(const Press& p);
    void held(const std::vector<std::string>& keys);
    void tick();
    void reached();                           // a Rook Core hub answered: a build on trial is kept
    void worker_state(const std::string& s);
    std::string name();
    std::string screen();                     // what the screen shows, as text

private:
    struct Event { uint32_t seq; int index; std::string name, key, action; uint32_t held_ms; uint64_t at; };
    enum Mode { STATUS, TEXT, ASK, MENU };
    Board& board_;
    rc::Worker& worker_;
    std::recursive_mutex mu_;
    std::vector<std::string> keys_, names_, targets_, held_;
    int target_ = 0;
    std::deque<Event> recent_;
    uint32_t seq_ = 0;
    Mode mode_ = STATUS;
    std::vector<std::string> text_;
    int scroll_ = 0;
    uint64_t text_until_ = 0, flash_until_ = 0, menu_until_ = 0;
    std::string flash_, prompt_, wstate_ = "starting";
    std::vector<std::string> options_;
    int choice_ = 0;
    std::atomic<int> answer_{-1};
    std::atomic<bool> asking_{false}, asked_{false};
    // The firmware update.
    std::string up_state_ = "idle", up_error_, up_version_;
    size_t up_size_ = 0, up_got_ = 0;
    uint8_t up_sha_[32] = {};
    rc::Sha256 up_hash_;
    uint32_t up_trial_ = 0;
    uint64_t trial_until_ = 0, restart_at_ = 0;
    bool trial_ = false;

    void load_layout();
    void save_layout();
    void load_targets();
    int index_of(const std::string& key, bool learn);
    std::string button_name(int i);
    bool learning() { return (int)keys_.size() < EXPECTED; }
    void draw();
    std::vector<std::string> wrap(const std::string& text);
    void show_text(const std::string& text, int seconds);
    void flash(const std::string& text);
    void open_menu();
    void menu_pick();
    void fill_state(JsonObject r);
    void fill_update(JsonObject r);
    bool update_begin(size_t size, const std::string& sha, const std::string& version, uint32_t trial, std::string& err);
    bool update_write(const uint8_t* data, size_t n, std::string& err);
    bool update_finish(std::string& err);
    void update_failed(const std::string& err);
    void pull(std::string url, std::string sha);
    std::vector<std::pair<std::string, std::string>> wifi();
    void wifi_save(const std::vector<std::pair<std::string, std::string>>& nets);
};

}  // namespace remote
