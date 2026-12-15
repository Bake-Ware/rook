#include "rc_worker.h"
#include "rc_crypto.h"
#include "rc_tele.h"
#include <cstring>

namespace rc {

static const int PROTOCOL = 1;
static const uint32_t KNOCK_EVERY = 5000;                    // as the Python worker's knock_every
static const uint32_t RETRY_FIRST = 500, RETRY_MOST = 30000; // link design 3.2: 0.5 s doubling to 30 s, +-20 %

static std::string signed_text(const char* text, std::initializer_list<const uint8_t*> keys) {
    std::string s(text);
    for (auto k : keys) s.append((const char*)k, 32);
    return s;
}

std::string sign_link_key(const uint8_t secret[64], const uint8_t link_key[32]) {
    std::string m = signed_text("rook-link-key-v1:", {link_key});
    uint8_t sig[64];
    ed25519_sign(secret, (const uint8_t*)m.data(), m.size(), sig);
    return hex(sig, 64);
}

std::string sign_link_open(const uint8_t secret[64], const uint8_t hub_key[32], const uint8_t key[32],
                           const uint8_t ephemeral[32]) {
    std::string m = signed_text("rook-link-open-v1:", {hub_key, key, ephemeral});
    uint8_t sig[64];
    ed25519_sign(secret, (const uint8_t*)m.data(), m.size(), sig);
    return hex(sig, 64);
}

bool verify_link_accept(const uint8_t hub_key[32], const uint8_t key[32], const uint8_t ephemeral[32],
                        const uint8_t hub_ephemeral[32], const uint8_t hub_link_key[32], const uint8_t sig[64]) {
    std::string m = signed_text("rook-link-accept-v1:", {key, ephemeral, hub_ephemeral, hub_link_key});
    return ed25519_verify(hub_key, (const uint8_t*)m.data(), m.size(), sig);
}

std::string session_psk(const uint8_t key[32], const uint8_t ephemeral[32], const uint8_t hub_ephemeral[32],
                        const uint8_t ephemeral_secret[32], const uint8_t link_secret[32],
                        const uint8_t hub_link_key[32]) {
    uint8_t ikm[64], info[96], okm[32];
    if (!x25519(ephemeral_secret, hub_ephemeral, ikm) || !x25519(link_secret, hub_link_key, ikm + 32)) {
        wipe(ikm, sizeof ikm);
        return "";
    }
    memcpy(info, key, 32);
    memcpy(info + 32, ephemeral, 32);
    memcpy(info + 64, hub_ephemeral, 32);
    static const char salt[] = "rook-link-v1";
    hkdf_sha256((const uint8_t*)salt, sizeof salt - 1, ikm, 64, info, 96, okm, 32);
    std::string psk = hex(okm, 32);
    wipe(ikm, sizeof ikm);
    wipe(okm, sizeof okm);
    return psk;
}

// ---------------------------------------------------------------------------------

void Worker::cap(const std::string& name, const std::string& description, const std::string& schema, Handler fn) {
    Cap c;
    c.description = description;
    c.schema = schema;
    c.fn = fn;
    caps_[name] = c;
}

void Worker::cap_static(const char* name, const char* description, const char* schema, Handler fn) {
    Cap c;
    c.description_c = description;
    c.schema_c = schema;
    c.fn = fn;
    caps_[name] = c;
}

// The caps as a JSON list, put on the end of out one cap at a time: no document ever holds
// them all (a knock and every heartbeat carry every cap, and on a small device they are the
// biggest thing it sends).
size_t Worker::caps_size() const {
    size_t n = 2;
    for (auto& c : caps_) n += c.first.size() + strlen(c.second.about()) + strlen(c.second.shape()) + 64;
    return n;
}

void Worker::caps_json(std::string& out) const {
    std::string one;
    bool first = true;
    out += '[';
    for (auto& c : caps_) {
        JsonDocument d;
        d["name"] = c.first;
        d["description"] = c.second.about();
        d["returns"] = "result";
        serializeJson(d, one);                            // {"name":...,"description":...,"returns":"result"}
        one.pop_back();
        if (!first) out += ',';
        first = false;
        out += one;
        out += ",\"schema\":";
        out += c.second.shape();
        out += '}';
    }
    out += ']';
}

void Worker::begin(const std::string& hub_url, const std::string& name, const std::string& token) {
    hub_ = hub_url;
    while (!hub_.empty() && hub_.back() == '/') hub_.pop_back();
    name_ = name;
    token_ = token;
    keys();
    load_identity();
}

void Worker::say(const std::string& s) { dev_.log(s); }

void Worker::set_status(const std::string& s) {
    {
        std::lock_guard<std::mutex> g(mu_);
        if (status_ == s) return;
        status_ = s;
    }
    dev_.state(s);
}

std::string Worker::status() {
    std::lock_guard<std::mutex> g(mu_);
    return status_;
}

std::string Worker::moniker() {
    std::lock_guard<std::mutex> g(mu_);
    return moniker_;
}

std::string Worker::key_hex() { return hex(key_, 32); }

// The identity key from the device's seed (R5), and the X25519 link key kept beside it (link design 2.2).
void Worker::keys() {
    dev_.seed(seed_);
    ed25519_from_seed(seed_, secret_, key_);
    std::string ls = dev_.store().get("link_secret");
    if (!unhex(ls, link_secret_, 32)) {
        dev_.dialer().random(link_secret_, 32);
        dev_.store().put("link_secret", hex(link_secret_, 32));
    }
    x25519_public(link_secret_, link_key_);
}

void Worker::load_identity() {
    have_identity_ = false;
    JsonDocument d;
    if (deserializeJson(d, dev_.store().get("identity"))) return;
    std::string hub = d["hub"] | "", key = d["key"] | "";
    if (hub != hub_ || key != hex(key_, 32)) return;     // approved by another hub, or for another key: knock again
    if (!unhex(d["hub_key"] | "", hub_key_, 32)) return;
    guid_ = d["guid"] | "";
    moniker_ = d["moniker"] | "";
    have_identity_ = true;
}

// ---- knock (R2, R5) ------------------------------------------------------------

bool Worker::knock() {
    std::string body;
    {
    JsonDocument k;
    k["type"] = "knock";
    k["protocol"] = PROTOCOL;
    k["name"] = name_;
    k["key"] = hex(key_, 32);
    JsonArray macs = k["macs"].to<JsonArray>();
    for (auto& m : dev_.macs()) macs.add(m);
    k["link_key"] = hex(link_key_, 32);
    k["link_signature"] = sign_link_key(secret_, link_key_);
    if (!token_.empty()) k["token"] = token_;
    body.reserve(measureJson(k) + caps_size() + 16);
    serializeJson(k, body);
    body.pop_back();                                      // the caps go on the end, one at a time
    body += ",\"caps\":";
    caps_json(body);
    body += '}';
    }                                                     // the document is let go before the request is made
    Reply r;
    std::string err;
    if (!http(dev_.dialer(), "POST", hub_ + "/knock", body, r, err)) {
        set_status("no hub: " + err);
        return false;
    }
    JsonDocument d;
    if (deserializeJson(d, r.body) || !d["type"].is<const char*>()) {
        set_status("not a Rook hub: " + hub_);
        return false;
    }
    std::string type = d["type"] | "";
    if (type == "error") {
        std::string code = d["code"] | "", msg = d["message"] | "", next = d["next"] | "";
        set_status("knock refused: " + code);
        say("The hub refused the knock: " + code + ": " + msg + " " + next);
        if (code.rfind("token_", 0) == 0) token_.clear();       // a spent or bad token is not sent again
        return false;
    }
    if (type != "knock_reply") return false;
    dev_.reached();
    if (std::string(d["status"] | "") != "approved") {
        set_status("waiting for approval");
        return false;
    }
    uint8_t sig[64], hub_key[32];
    if (!unhex(d["signature"] | "", sig, 64) || !unhex(d["hub_key"] | "", hub_key, 32)) return false;
    std::string m = std::string("rook-worker-key:") + std::string((const char*)key_, 32);
    if (!ed25519_verify(hub_key, (const uint8_t*)m.data(), m.size(), sig)) {
        say("The approval's signature does not verify under the hub key it came with; nothing kept.");
        return false;
    }
    JsonDocument id;
    id["hub"] = hub_;
    id["key"] = hex(key_, 32);
    id["guid"] = d["guid"] | "";
    id["moniker"] = d["moniker"] | "";
    id["signature"] = d["signature"] | "";
    id["hub_key"] = d["hub_key"] | "";
    std::string text;
    serializeJson(id, text);
    dev_.store().put("identity", text);
    dev_.store().erase("token");
    token_.clear();
    memcpy(hub_key_, hub_key, 32);
    {
        std::lock_guard<std::mutex> g(mu_);
        guid_ = id["guid"] | "";
        moniker_ = id["moniker"] | "";
    }
    have_identity_ = true;
    say("Approved as " + moniker_ + ".");
    return true;
}

// ---- the session (link design 3.1) --------------------------------------------

std::string Worker::heartbeat() {
    JsonDocument b;
    b["type"] = "heartbeat";
    b["protocol"] = PROTOCOL;
    b["identity"]["name"] = name_;
    b["identity"]["key"] = hex(key_, 32);
    JsonObject facts = b["facts"].to<JsonObject>();
    dev_.facts(facts);
    JsonArray macs = facts["macs"].to<JsonArray>();
    for (auto& m : dev_.macs()) macs.add(m);
    std::string gw = dev_.gateway_mac();
    if (gw.empty()) b["band"]["gateway_mac"] = nullptr;
    else b["band"]["gateway_mac"] = gw;
    dev_.health(b["health"].to<JsonObject>());
    b["max_message"] = max_message;
    if (!config_version_.empty()) b["config_version"] = config_version_;
    std::string s;
    s.reserve(measureJson(b) + caps_size() + 16);
    serializeJson(b, s);
    s.pop_back();                                         // the caps go on the end, one at a time
    s += ",\"caps\":";
    caps_json(s);
    s += '}';
    return s;
}

void Worker::queue(uint32_t session, std::string message) {
    std::lock_guard<std::mutex> g(mu_);
    out_.emplace_back(session, std::move(message));
}

size_t Worker::queued_bytes() {
    std::lock_guard<std::mutex> g(mu_);
    size_t n = 0;
    for (auto& m : out_) n += m.second.size();
    return n;
}

bool Worker::emit(const std::string& name, JsonVariantConst payload) {
    if (!linked_) return false;                           // as the Python worker: no link, not sent
    JsonDocument e;
    e["type"] = "event";
    e["name"] = name;
    e["payload"] = payload;
    if (!e["payload"].is<JsonObject>()) e["payload"].to<JsonObject>();
    std::string s;
    serializeJson(e, s);
    queue(session_, std::move(s));
    events_sent_++;
    return true;
}

static std::string error_message(const std::string& id, const std::string& code, const std::string& message,
                                 const std::string& next) {
    JsonDocument e;
    e["type"] = "error";
    if (!id.empty()) e["id"] = id;
    e["code"] = code;
    e["message"] = message;
    e["next"] = next;
    std::string s;
    serializeJson(e, s);
    return s;
}

void Worker::answer(std::shared_ptr<Call> call) {
    auto it = caps_.find(call->cap);
    std::string reply;
    try {
    if (it == caps_.end()) {
        reply = error_message(call->id, "unknown_cap", name_ + " does not serve " + call->cap + ".",
                              "List the caps " + name_ + " announces and call one of those.");
    } else if (it->second.fn(*call)) {
        // Written round the result as it stands (serializeJson starts the string afresh, so the
        // result goes in first and the head is put before it): no second copy in another document.
        JsonDocument id;
        id.set(call->id);
        std::string head;
        serializeJson(id, head);
        head = "{\"type\":\"result\",\"id\":" + head + ",\"result\":";
        reply.reserve(head.size() + measureJson(call->result) + 1);
        serializeJson(call->result, reply);
        reply.insert(0, head);
        reply += "}";
        call->result.clear();
    } else {
        reply = error_message(call->id, call->code.empty() ? "cap_failed" : call->code,
                              call->message.empty() ? call->cap + " failed." : call->message,
                              call->next.empty() ? "Read " + name_ + "'s state (remote.state) and try again." : call->next);
    }
    } catch (...) {
        // Out of memory while the cap ran or its answer was written (a small device): the caller
        // is told so, in a few bytes, rather than left waiting.
        std::string().swap(reply);
        call->result.clear();
        try {
            reply = error_message(call->id, "cap_failed", name_ + " ran out of memory answering " + call->cap + ".",
                                  "Call it again in a moment; ask for less at once if it has a way to.");
        } catch (...) {
        }
    }
    {
        std::lock_guard<std::mutex> g(mu_);
        running_.erase(call->id);
    }
    if (!call->stopped() && !reply.empty()) queue(call->session, std::move(reply));   // stopped: the hub has ended it already
}

void Worker::handle(const std::string& message, uint32_t session, bool& replied) {
    JsonDocument d;
    if (deserializeJson(d, message)) {
        queue(session, error_message("", "bad_message", "That message is not JSON.",
                                     "Send messages as docs/protocol.md defines them."));
        return;
    }
    std::string type = d["type"] | "";
    if (type == "heartbeat_reply") {
        if (!replied) {
            replied = true;
            linked_ = true;
            set_status("linked");
            say("Linked to " + hub_ + " as " + moniker() + ".");
            dev_.reached();
        }
        uint32_t interval = d["interval"] | 30;
        if (interval_ != 0 && interval != interval_) changed_ = true;   // a new interval: heartbeat now (H2)
        interval_ = interval;
    } else if (type == "call") {
        auto call = std::make_shared<Call>();
        call->id = d["id"] | "";
        call->cap = d["cap"] | "";
        call->args.set(d["args"]);
        call->session = session;
        if (call->args.overflowed()) {
            // No memory for the arguments (a small device): said so, not run on half of them.
            queue(session, error_message(call->id, "cap_failed", name_ + " had no memory to take that call.",
                                         "Call it again in a moment."));
            return;
        }
        {
            std::lock_guard<std::mutex> g(mu_);
            running_[call->id] = call->stop_;
        }
        dev_.spawn([this, call]() { answer(call); }, "rook-call");
    } else if (type == "call_stop") {
        std::lock_guard<std::mutex> g(mu_);
        auto it = running_.find(d["id"] | "");
        if (it != running_.end()) it->second->store(true);
    } else if (type == "config") {                       // applied, then acknowledged by a heartbeat (CF2)
        config_.set(d["values"]);
        config_version_ = d["version"] | "";
        changed_ = true;
    } else if (type == "error") {
        std::string code = d["code"] | "";
        if (code == "key_revoked" || code == "unknown_key") {
            say("The hub says " + code + ": " + std::string(d["message"] | "") + " Knocking again.");
            dev_.store().erase("identity");
            have_identity_ = false;
        }
    } else if (type == "stream_data" || type == "stream_close" || type == "stream_resize" ||
               type == "stream_signal" || type == "result_ack") {
        // No cap of this worker opens a stream or sends a result in pieces (W2): nothing to do.
    } else if (!type.empty() && type != "plugins") {
        queue(session, error_message("", "bad_message", "This worker does not know messages of type " + type + ".",
                                     "Send it only the messages docs/protocol.md requires of a minimum worker."));
    }
}

bool Worker::session() {
    Dialer& net = dev_.dialer();
    // The exchange (link design 2): a new ephemeral key, link_open signed for the stored hub key.
    uint8_t eph_secret[32], eph[32];
    net.random(eph_secret, 32);
    x25519_public(eph_secret, eph);
    JsonDocument o;
    o["type"] = "link_open";
    o["protocol"] = PROTOCOL;
    o["key"] = hex(key_, 32);
    o["ephemeral"] = hex(eph, 32);
    o["signature"] = sign_link_open(secret_, hub_key_, key_, eph);
    std::string body;
    serializeJson(o, body);
    set_status("linking");
    Reply r;
    std::string err;
    if (!http(net, "POST", hub_ + "/link", body, r, err)) {
        wipe(eph_secret, 32);
        set_status("no hub: " + err);
        return false;
    }
    JsonDocument a;
    if (deserializeJson(a, r.body)) {
        wipe(eph_secret, 32);
        set_status("not a Rook hub: " + hub_);
        return false;
    }
    std::string type = a["type"] | "";
    if (type == "error") {
        wipe(eph_secret, 32);
        std::string code = a["code"] | "";
        set_status("link refused: " + code);
        if (code == "unknown_key" || code == "key_revoked") {
            say("The hub refused the link: " + code + ". Knocking again.");
            dev_.store().erase("identity");
            have_identity_ = false;
        }
        return false;
    }
    uint8_t hub_eph[32], hub_link[32], sig[64];
    std::string psk;
    if (type != "link_accept" || !unhex(a["ephemeral"] | "", hub_eph, 32) ||
        !unhex(a["hub_link_key"] | "", hub_link, 32) || !unhex(a["signature"] | "", sig, 64) ||
        !verify_link_accept(hub_key_, key_, eph, hub_eph, hub_link, sig) ||
        (psk = session_psk(key_, eph, hub_eph, eph_secret, link_secret_, hub_link)).empty()) {
        wipe(eph_secret, 32);
        set_status("the hub's link_accept failed the checks of link design 2.5");
        return false;
    }
    wipe(eph_secret, 32);
    bool knows_start = a["hub_start"].is<int64_t>();
    int64_t hub_start = a["hub_start"] | (int64_t)0;

    Url u;
    u.parse(hub_);
    std::string band = std::string(u.tls ? "wss://" : "ws://") + u.host +
                       (u.port == (u.tls ? 443 : 80) ? "" : ":" + std::to_string(u.port)) + u.path + "/band";
    WebSocket ws;
    if (!ws.open(net, band, err)) {
        wipe(&psk[0], psk.size());
        set_status("no link: " + err);
        return false;
    }
    uint32_t session = ++session_;
    Tele t;
    t.max_message = max_message;
    t.tx_window = tx_window < 1 ? 1 : tx_window > Tele::TX_WINDOW ? Tele::TX_WINDOW : tx_window;
    t.random = [&net](uint8_t* p, size_t n) { net.random(p, n); };
    t.transmit = [&ws](const uint8_t* p, size_t n) { return ws.send(p, n); };
    bool replied = false;
    uint64_t beat_at = 0;
    t.on_message = [&](std::string& m) { handle(m, session, replied); };
    uint64_t seq;
    net.random((uint8_t*)&seq, sizeof seq);
    uint64_t now = net.ms();
    t.begin(psk, 1 + now, name_, seq, now);
    wipe(&psk[0], psk.size());
    t.connected(now);
    uint64_t reconnect_at = 0;
    bool sent_first = false;
    while (!t.dead() && have_identity_) {
        std::string frame;
        int got = ws.connected() ? ws.recv(frame, 20) : (dev_.sleep(20), 0);
        now = net.ms();
        if (got == 1) {
            t.receive((const uint8_t*)frame.data(), frame.size(), now);
        } else if (got < 0 || (!ws.connected() && now >= reconnect_at)) {
            // The WebSocket dropped: connect again under the same session (link design 3.3), and
            // read the hub's start number: a different one means the hub that held it is gone.
            if (ws.open(net, band, err)) {
                t.connected(net.ms());
                if (knows_start) {
                    Reply s;
                    JsonDocument sd;
                    if (http(net, "GET", hub_ + "/link", "", s, err) && !deserializeJson(sd, s.body) &&
                        std::string(sd["type"] | "") == "hub_start" && (sd["hub_start"] | (int64_t)0) != hub_start)
                        break;
                }
            } else {
                reconnect_at = net.ms() + 1000;
            }
        }
        t.tick(now);
        if (t.open()) {
            // Connecting is the first heartbeat; then one each interval the hub gives, and one at
            // once whenever something changes (H1, H2).
            if (!sent_first || changed_ || (beat_at && now >= beat_at)) {
                changed_ = false;
                sent_first = true;
                t.send(heartbeat());
                beat_at = interval_ ? now + (uint64_t)interval_ * 1000 : 0;
            }
            if (!beat_at && interval_) beat_at = now + (uint64_t)interval_ * 1000;
            std::deque<std::pair<uint32_t, std::string>> out;
            {
                std::lock_guard<std::mutex> g(mu_);
                out.swap(out_);
            }
            for (auto& m : out) {
                if (m.first == session) t.send(std::move(m.second));    // a message of an earlier session: its call is over
                std::string().swap(m.second);
            }
        }
    }
    linked_ = false;
    {
        std::lock_guard<std::mutex> g(mu_);
        for (auto& r : running_) r.second->store(true);      // the hub ended these with worker_disconnected
        out_.clear();
    }
    if (!t.dead()) t.end();
    else say("The link ended: " + t.why() + ".");
    ws.close();
    set_status(replied ? "link lost" : "no answer on " + band);
    return replied;
}

void Worker::run() {
    uint32_t wait = 0;
    while (true) {
        if (!dev_.online()) {
            set_status("no network");
            dev_.sleep(1000);
            continue;
        }
        if (!have_identity_) {
            set_status("knocking");
            if (!knock()) {
                dev_.sleep(KNOCK_EVERY);
                continue;
            }
        }
        bool held = false;
        try {
            held = session();
        } catch (...) {
            // Out of memory in the middle of a message (a small device): this session is over,
            // its calls with it, and the next one starts as after any lost link.
            linked_ = false;
            {
                std::lock_guard<std::mutex> g(mu_);
                for (auto& r : running_) r.second->store(true);
                out_.clear();
            }
            set_status("link lost");
        }
        if (held) {
            wait = 0;
            continue;
        }
        wait = wait == 0 ? RETRY_FIRST : (wait * 2 > RETRY_MOST ? RETRY_MOST : wait * 2);
        uint8_t r;
        dev_.dialer().random(&r, 1);
        dev_.sleep(wait * (80 + (uint32_t)r * 40 / 255) / 100);
    }
}

}  // namespace rc
