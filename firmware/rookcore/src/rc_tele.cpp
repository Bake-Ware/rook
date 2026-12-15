#include "rc_tele.h"
#include "rc_crypto.h"
#include "rc_json.h"
#include <cstring>

namespace rc {

static const char* CIPHER = "chacha20-poly1305";
static const uint8_t T_CONTROL = 0x00, T_CHANNEL = 0x02;
static const uint8_t SYN = 0x01, FIN = 0x02, ACK = 0x04, RST = 0x08;
static const int HELLO = 1, HELLO_ACK = 2, KEEPALIVE_MSG = 3, GOODBYE = 6;
static const uint32_t HELLO_BACKOFF[] = {500, 1000, 2000, 4000};

// HKDF-SHA256(salt "telesthete-v1", ikm psk, info "encryption-" cipher ["-session-" epoch_be8]): SPEC 3.1.
static void derive(const std::string& psk, const uint64_t* epoch, uint8_t out[32]) {
    std::string info = std::string("encryption-") + CIPHER;
    if (epoch) {
        info += "-session-";
        for (int i = 7; i >= 0; i--) info += (char)(*epoch >> (8 * i) & 0xff);
    }
    static const char salt[] = "telesthete-v1";
    hkdf_sha256((const uint8_t*)salt, sizeof salt - 1, (const uint8_t*)psk.data(), psk.size(),
                (const uint8_t*)info.data(), info.size(), out, 32);
}

static void nonce_of(uint64_t seq, uint8_t n[12]) {
    memset(n, 0, 4);
    for (int i = 0; i < 8; i++) n[4 + i] = (uint8_t)(seq >> (56 - 8 * i));
}

static void put64(std::string& s, uint64_t v) {
    for (int i = 7; i >= 0; i--) s += (char)(v >> (8 * i) & 0xff);
}

static uint64_t get64(const uint8_t* p) {
    uint64_t v = 0;
    for (int i = 0; i < 8; i++) v = v << 8 | p[i];
    return v;
}

void Tele::begin(const std::string& psk, uint64_t epoch, const std::string& hostname, uint64_t seq, uint64_t now) {
    uint8_t h[32];
    sha256(psk.data(), psk.size(), h);
    memcpy(band_, h, 16);
    derive(psk, nullptr, base_key_);
    derive(psk, &epoch, my_key_);
    psk_ = psk;
    my_epoch_ = epoch;
    hostname_ = hostname;
    outer_ = seq & 0x7fffffffffffffffULL;       // a 63-bit start (SPEC 3.3)
    started_ = now;
    hello_at_ = now;
    hello_tries_ = 0;
}

void Tele::fail(const std::string& why) {
    if (dead_) return;
    dead_ = true;
    why_ = why;
    wipe(&psk_[0], psk_.size());
    psk_.clear();
    wipe(base_key_, 32);
    wipe(my_key_, 32);
    wipe(peer_key_, 32);
    state_ = CLOSED;
    unacked_.clear();
    queue_.clear();
    held_.clear();
    parts_.clear();
}

void Tele::end() {
    if (!dead_ && answered_) control(GOODBYE, "{}", false);
    fail("the link was ended on this side");
}

// One frame: the 27-byte header, then the plaintext sealed under key with the header's
// channel type and id as its AAD, under a fresh outer sequence (SPEC 1, 3.2).
void Tele::frame_out(uint8_t type, const uint8_t* key, const std::string& plain) {
    if (!transmit) return;
    uint64_t seq = ++outer_;
    std::string f(HEADER + plain.size() + TAG, '\0');
    uint8_t* p = (uint8_t*)&f[0];
    memcpy(p, band_, 16);
    p[16] = type;
    p[17] = 0;
    p[18] = 0;                                    // channel id 0, for Control and for Channel 0
    for (int i = 0; i < 8; i++) p[19 + i] = (uint8_t)(seq >> (56 - 8 * i));
    uint8_t nonce[12], aad[3] = {type, 0, 0};
    nonce_of(seq, nonce);
    aead_seal(key, nonce, aad, 3, (const uint8_t*)plain.data(), plain.size(), p + HEADER);
    transmit(p, f.size());
}

void Tele::control(int type, const std::string& payload, bool base) {
    frame_out(T_CONTROL, base ? base_key_ : my_key_,
              "{\"payload\":" + payload + ",\"type\":" + std::to_string(type) + "}");
}

void Tele::hello(bool ack) {
    JsonDocument d;
    d["capabilities"].to<JsonArray>();
    d["ciphers"].to<JsonArray>().add(CIPHER);
    if (ack) d["cipher"] = CIPHER;
    d["hostname"] = hostname_;
    d["session"] = my_epoch_;
    std::string payload;
    serializeJson(d, payload);
    control(ack ? HELLO_ACK : HELLO, payload, true);      // HELLO and HELLO_ACK: the base key (SPEC 3.5)
}

void Tele::connected(uint64_t now) {
    if (dead_) return;
    hello(false);
    if (!answered_) {
        hello_tries_ = 0;
        hello_at_ = now + HELLO_BACKOFF[0];
    }
}

void Tele::receive(const uint8_t* f, size_t n, uint64_t now) {
    now_ = now;
    if (dead_ || n < HEADER + TAG || memcmp(f, band_, 16) != 0) return;
    uint8_t type = f[16];
    uint16_t id = (uint16_t)(f[17] << 8 | f[18]);
    if (id != 0 || (type != T_CONTROL && type != T_CHANNEL)) return;   // anything else: dropped (SPEC 2)
    uint64_t seq = get64(f + 19);
    uint8_t nonce[12], aad[3] = {type, 0, 0};
    nonce_of(seq, nonce);
    std::string plain(n - HEADER - TAG, '\0');
    uint8_t* out = (uint8_t*)&plain[0];
    bool peer = peer_epoch_ >= 0 && aead_open(peer_key_, nonce, aad, 3, f + HEADER, n - HEADER, out);
    if (type == T_CONTROL) {
        bool base = false;
        if (!peer) {
            if (!aead_open(base_key_, nonce, aad, 3, f + HEADER, n - HEADER, out)) return;
            base = true;
        }
        on_control(out, plain.size(), seq, base, now);
        return;
    }
    if (!peer) return;                            // a data frame before the hub's HELLO_ACK: dropped (SPEC 3.1)
    if (have_mark_[1] && seq <= mark_[1]) return;  // a replay (SPEC 3.3)
    have_mark_[1] = true;
    mark_[1] = seq;
    last_rx_ = now;
    on_channel(out, plain.size(), now);
}

void Tele::on_control(const uint8_t* plain, size_t n, uint64_t seq, bool base, uint64_t now) {
    JsonDocument d;
    if (deserializeJson(d, (const char*)plain, n)) return;
    int type = d["type"] | 0;
    if (base && type != HELLO && type != HELLO_ACK) return;    // only the handshake rides the base key
    if (type == HELLO || type == HELLO_ACK) {
        int64_t epoch = d["payload"]["session"] | (int64_t)0;
        if (epoch < peer_epoch_) return;                      // from before a restart: ignored (SPEC 4.3)
        if (peer_epoch_ >= 0 && epoch > peer_epoch_) {
            // The hub started a new session under this key. A restarted hub holds no session
            // key at all, so this cannot be a live hub: the link is over (SPEC 4.11 step 4).
            fail("the hub started a new Telesthete session");
            return;
        }
        if (peer_epoch_ < 0) {                    // the hub's data key, under its epoch (SPEC 3.1)
            peer_epoch_ = epoch;
            uint64_t e = (uint64_t)epoch;
            derive(psk_, &e, peer_key_);
        }
    }
    if (have_mark_[0] && seq <= mark_[0]) return;
    have_mark_[0] = true;
    mark_[0] = seq;
    last_rx_ = now;
    if (type == HELLO) hello(true);               // every HELLO is answered, a repeated one too (SPEC 4.11)
    if ((type == HELLO || type == HELLO_ACK) && !answered_) {
        answered_ = true;
        keepalive_at_ = now + KEEPALIVE;
        state_ = SYN_SENT;                        // this side opens Channel 0 (link design 4.1)
        snd_next_ = 0;
        unacked_[0] = Frame{SYN, 0, std::string(), now, 0};
        snd_next_ = 1;
        channel_out(SYN, 0, std::string());
    }
    if (type == GOODBYE) fail("the hub said GOODBYE");
}

// A Channel frame (SPEC 6.1): flags, ack_num, window, inner seq, then the data.
void Tele::channel_out(uint8_t flags, uint64_t seq, const std::string& data) {
    std::string p;
    p.reserve(19 + data.size());
    p += (char)flags;
    put64(p, rcv_next_);
    size_t w = rx_window();
    p += (char)(w >> 8 & 0xff);
    p += (char)(w & 0xff);
    put64(p, seq);
    p += data;
    frame_out(T_CHANNEL, my_key_, p);
}

void Tele::on_channel(const uint8_t* p, size_t n, uint64_t now) {
    (void)now;
    if (n < 19 || (p[0] & 0xf0)) return;          // short, or reserved flags set: dropped (SPEC 6.2)
    uint8_t flags = p[0];
    uint64_t ack = get64(p + 1);
    remote_window_ = (size_t)(p[9] << 8 | p[10]);
    uint64_t seq = get64(p + 11);
    std::string data((const char*)p + 19, n - 19);
    if (flags & RST) { fail("the hub reset Channel 0"); return; }
    if (state_ == SYN_SENT && (flags & SYN) && (flags & ACK) && seq != rcv_next_) {
        rcv_next_ = seq;
        held_.clear();
    }
    if (flags & ACK) acked(ack);
    if (dead_) return;
    if (data.empty() && !(flags & (SYN | FIN))) return;        // a pure ACK
    if (seq < rcv_next_) {                        // seen before: say so again
        channel_out(ACK, snd_next_, std::string());
        return;
    }
    if (seq > rcv_next_) {                        // early: held if there is room, the hub resends it otherwise
        if (seq < rcv_next_ + RX_WINDOW && !held_.count(seq) && held_.size() < RX_WINDOW)
            held_[seq] = {flags, data};
        channel_out(ACK, snd_next_, std::string());
        return;
    }
    rcv_next_++;
    deliver(flags, data);
    while (!dead_ && held_.count(rcv_next_)) {
        auto it = held_.find(rcv_next_);
        auto f = it->second;
        held_.erase(it);
        rcv_next_++;
        deliver(f.first, f.second);
    }
    if (!dead_) channel_out(ACK, snd_next_, std::string());
}

void Tele::deliver(uint8_t flags, const std::string& data) {
    if (flags & SYN) {
        if (state_ == SYN_SENT && (flags & ACK)) {
            state_ = EST;
            pump();
        } else if (state_ == EST && !(flags & ACK)) {
            fail("the hub opened Channel 0 again");   // a new incarnation (SPEC 6.7 e)
        }
        return;
    }
    if (flags & FIN) {
        fail("the hub closed Channel 0");
        return;
    }
    if (!data.empty()) chunk(data);
}

// The 6.6 envelope: version, fragment id, chunk index, chunk count, then the chunk.
void Tele::chunk(const std::string& c) {
    if (c.size() < FRAG_HEADER || (uint8_t)c[0] != 0x01) return;
    const uint8_t* p = (const uint8_t*)c.data();
    uint16_t idx = (uint16_t)(p[17] << 8 | p[18]), total = (uint16_t)(p[19] << 8 | p[20]);
    if (total == 0 || idx >= total) return;
    if (total == 1) {
        std::string m = c.substr(FRAG_HEADER);
        if (on_message) on_message(m);
        return;
    }
    if (total_ == 0 || memcmp(fid_, p + 1, 16) != 0 || total != total_) {
        // A new message. The hub sends one message's chunks one after another, in order, so
        // a message left part way is one that can no longer complete.
        memcpy(fid_, p + 1, 16);
        total_ = total;
        got_ = 0;
        parts_.assign(total, std::string());
        have_.assign(total, false);
        if ((size_t)total * CHUNK > max_message + CHUNK) {        // more than this side said it takes
            total_ = 0;
            parts_.clear();
            return;
        }
    }
    if (have_[idx]) return;                       // a duplicate
    have_[idx] = true;
    parts_[idx] = c.substr(FRAG_HEADER);
    if (++got_ < total_) return;
    std::string m;
    size_t size = 0;
    for (auto& part : parts_) size += part.size();
    m.reserve(size);
    for (auto& part : parts_) {                   // each part let go as it is joined on
        m += part;
        std::string().swap(part);
    }
    total_ = 0;
    parts_.clear();
    have_.clear();
    if (on_message) on_message(m);
}

void Tele::acked(uint64_t ack) {
    if (ack > snd_next_) ack = snd_next_;
    bool any = false;
    for (auto it = unacked_.begin(); it != unacked_.end() && it->first < ack;) {
        it = unacked_.erase(it);
        any = true;
    }
    if (any) pump();
}

void Tele::pump() {
    if (state_ != EST || dead_) return;
    size_t window = remote_window_ < tx_window ? remote_window_ : tx_window;
    while (!queue_.empty() && unacked_.size() < window) {
        uint64_t seq = snd_next_++;
        unacked_[seq] = Frame{ACK, seq, queue_.front(), 0, 0};
        queue_.pop_front();
        Frame& f = unacked_[seq];
        f.sent_at = now_;
        channel_out(f.flags, f.seq, f.data);
    }
}

bool Tele::send(const std::string& m) { return send(std::string(m)); }

// The message is cut into its chunks from the end, and gives each piece up as it goes, so a
// long one (a small device's heartbeat with all its caps) is never held twice.
bool Tele::send(std::string&& m) {
    if (dead_) return false;
    uint8_t fid[16];
    if (random) random(fid, 16);
    size_t total = m.empty() ? 1 : (m.size() + CHUNK - 1) / CHUNK;
    if (total > 65535) return false;               // SPEC 6.6: a message is at most 65535 chunks
    size_t at = queue_.size();
    for (size_t i = total; i-- > 0;) {
        std::string c;
        c.reserve(FRAG_HEADER + (m.size() - i * CHUNK));
        c += (char)0x01;
        c.append((const char*)fid, 16);
        c += (char)(i >> 8 & 0xff);
        c += (char)(i & 0xff);
        c += (char)(total >> 8 & 0xff);
        c += (char)(total & 0xff);
        c.append(m, i * CHUNK, CHUNK);
        m.resize(i * CHUNK);
        if (i * 2 == total || i == 0) m.shrink_to_fit();
        queue_.insert(queue_.begin() + at, std::move(c));
    }
    pump();
    return true;
}

void Tele::tick(uint64_t now) {
    now_ = now;
    if (dead_) return;
    if (!answered_) {
        if (now - started_ >= PEER_TIMEOUT) {
            fail("the hub did not answer HELLO");
            return;
        }
        if (now >= hello_at_) {                   // SPEC 4.11: resent after 0.5, 1, 2, 4 s, then every 5 s
            hello(false);
            hello_tries_++;
            hello_at_ = now + (hello_tries_ < 4 ? HELLO_BACKOFF[hello_tries_] : KEEPALIVE);
        }
        return;
    }
    if (now - last_rx_ >= PEER_TIMEOUT) {
        fail("no word from the hub for 15 s");
        return;
    }
    if (now >= keepalive_at_) {
        control(KEEPALIVE_MSG, "{}", false);
        keepalive_at_ = now + KEEPALIVE;
    }
    for (auto& kv : unacked_) {
        Frame& f = kv.second;
        if (now - f.sent_at < RTO) continue;
        if (f.retries >= MAX_RETRIES) {
            fail("the hub stopped acknowledging");
            return;
        }
        f.retries++;
        f.sent_at = now;
        channel_out(f.flags, f.seq, f.data);      // the same frame under a fresh outer sequence (SPEC 6.1)
    }
}

}  // namespace rc
