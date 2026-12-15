// A Rook Core worker for a small device (W1, W2): it knocks until approved (R2, R5), makes
// a link exchange each time it connects (docs/link-design.md 2), links over Telesthete on the
// hub's /band (rc_tele), heartbeats its whole state (H1, H4), answers calls (C3) and puts
// events on the hub's bus (J2). The messages are docs/protocol.md's, version 1.
//
// The device gives it what only the device has (Device): the network (a Dialer), storage
// that survives a restart, tasks, its facts and health. Caps are added with cap(); each call
// is answered on a task of its own, so a cap may wait for a person (remote.ask) while the
// worker goes on serving.
#pragma once
#include "rc_json.h"
#include "rc_net.h"
#include <atomic>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

namespace rc {

// The link exchange's computations (docs/protocol.md knock, link_open, link_accept), on raw keys.
std::string sign_link_key(const uint8_t secret[64], const uint8_t link_key[32]);
std::string sign_link_open(const uint8_t secret[64], const uint8_t hub_key[32], const uint8_t key[32],
                           const uint8_t ephemeral[32]);
bool verify_link_accept(const uint8_t hub_key[32], const uint8_t key[32], const uint8_t ephemeral[32],
                        const uint8_t hub_ephemeral[32], const uint8_t hub_link_key[32], const uint8_t sig[64]);
// The 64-character PSK, or "" when either X25519 result is all zero.
std::string session_psk(const uint8_t key[32], const uint8_t ephemeral[32], const uint8_t hub_ephemeral[32],
                        const uint8_t ephemeral_secret[32], const uint8_t link_secret[32],
                        const uint8_t hub_link_key[32]);

class Store {
public:
    virtual ~Store() {}
    virtual std::string get(const char* key) = 0;
    virtual void put(const char* key, const std::string& value) = 0;
    virtual void erase(const char* key) = 0;
};

class Device {
public:
    virtual ~Device() {}
    virtual Dialer& dialer() = 0;
    virtual Store& store() = 0;                           // the worker's own: link key, identity
    virtual void seed(uint8_t out[32]) = 0;               // the identity key's seed, made once
    virtual void log(const std::string& line) = 0;
    virtual void spawn(std::function<void()> fn, const char* name) = 0;
    virtual void sleep(uint32_t ms) = 0;
    virtual void facts(JsonObject facts) = 0;             // os, arch, hostname, form, version, macs (H1)
    virtual void health(JsonObject health) = 0;           // heap_free, uptime, ... (H4)
    virtual std::string gateway_mac() = 0;                // "" when none (B2)
    virtual std::vector<std::string> macs() = 0;          // W7
    virtual bool online() { return true; }                // the network is up (Wi-Fi joined)
    virtual void state(const std::string& what) { (void)what; }   // knocking, pending, linked, ...
    virtual void reached() {}                             // a Rook Core hub answered: knock reply or heartbeat reply
};

class Call {
public:
    std::string id, cap;
    JsonDocument args, result;
    std::string code = "cap_failed", message, next;       // a refusal, when the handler answers false
    bool stopped() const { return stop_->load(); }        // call_stop came, or the link it came on ended

private:
    friend class Worker;
    std::shared_ptr<std::atomic<bool>> stop_ = std::make_shared<std::atomic<bool>>(false);
    uint32_t session = 0;
};

using Handler = std::function<bool(Call&)>;

class Worker {
public:
    explicit Worker(Device& d) : dev_(d) {}
    // A cap (W3): name, one line, a JSON Schema as text. The handler fills call.result and
    // answers true, or fills call.message and call.next and answers false.
    void cap(const std::string& name, const std::string& description, const std::string& schema, Handler fn);
    // The same, for a description and a schema that are constants of the program (string
    // literals): they are read where they are, not copied (a small device's heap is small).
    void cap_static(const char* name, const char* description, const char* schema, Handler fn);
    void begin(const std::string& hub_url, const std::string& name, const std::string& token);
    void run();                                           // forever, on its own task
    bool emit(const std::string& name, JsonVariantConst payload);   // false when not linked: not sent
    void changed() { changed_ = true; }                   // heartbeat now (H1)
    bool linked() const { return linked_; }
    std::string moniker();
    std::string hub() const { return hub_; }
    std::string key_hex();
    std::string status();
    size_t tx_window = 4;                                 // frames in flight at once (1 on a device short of memory)
    size_t max_message = 32768;                           // the most this worker takes in one message
    uint32_t events_sent() const { return events_sent_; }
    size_t queued_bytes();                                // messages waiting for the link, as JSON
    const JsonDocument& config() const { return config_; }

private:
    struct Cap {
        std::string description, schema;
        Handler fn;
        const char* description_c = nullptr;              // cap_static: where the texts are
        const char* schema_c = nullptr;
        const char* about() const { return description_c ? description_c : description.c_str(); }
        const char* shape() const { return schema_c ? schema_c : schema.c_str(); }
    };
    Device& dev_;
    std::map<std::string, Cap> caps_;
    std::string hub_, name_, token_, status_ = "starting";
    uint8_t seed_[32] = {}, secret_[64] = {}, key_[32] = {}, link_secret_[32] = {}, link_key_[32] = {};
    uint8_t hub_key_[32] = {};
    std::string guid_, moniker_;
    bool have_identity_ = false;
    std::atomic<bool> linked_{false}, changed_{false};
    std::atomic<uint32_t> session_{0}, events_sent_{0};
    std::mutex mu_;
    std::deque<std::pair<uint32_t, std::string>> out_;    // (session, message) for the link
    std::map<std::string, std::shared_ptr<std::atomic<bool>>> running_;
    JsonDocument config_;
    std::string config_version_;
    uint32_t interval_ = 0;

    void keys();
    void load_identity();
    bool knock();
    bool session();
    void say(const std::string& s);
    void set_status(const std::string& s);
    std::string heartbeat();
    size_t caps_size() const;
    void caps_json(std::string& out) const;
    void handle(const std::string& message, uint32_t session, bool& replied);
    void answer(std::shared_ptr<Call> call);
    void queue(uint32_t session, std::string message);
};

}  // namespace rc
