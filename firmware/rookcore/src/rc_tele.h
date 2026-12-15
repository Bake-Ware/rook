// One session's link to the hub over Telesthete, for a small worker: the link profile of
// Telesthete SPEC 12.6 as docs/link-design.md 6.2 asks for it. The baseline cipher only
// (ChaCha20-Poly1305), Control (HELLO, HELLO_ACK, KEEPALIVE, GOODBYE), and one reliable
// Channel, id 0, opened by this side (SPEC 6), with the 6.6 fragmentation envelope: every
// Rook message is one Channel message (docs/protocol.md, "Carriage").
//
// It owns no socket and no clock. The worker gives it each frame the transport received
// (receive), calls tick often, and hands it a `transmit` function that puts one frame on
// the transport (one binary WebSocket message, SPEC 9.3). Times are milliseconds.
//
// The link is over (dead() true, why() says why) when the hub does not answer HELLO within
// PEER_TIMEOUT, when nothing authenticated comes from it for PEER_TIMEOUT once it has, when
// Channel 0 resets for any reason (RST, FIN, a new SYN, the hub starting a new session) and
// when the hub stops acknowledging (10 resends, SPEC 6.7 g). The worker then makes a new
// session (docs/link-design.md 3.2), as the Python worker does.
#pragma once
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <string>
#include <vector>

namespace rc {

class Tele {
public:
    static const uint32_t PEER_TIMEOUT = 15000, KEEPALIVE = 5000, RTO = 500;
    static const int MAX_RETRIES = 10;
    static const size_t MAX_CHANNEL_DATA = 1024, FRAG_HEADER = 21, CHUNK = 1003, HEADER = 27, TAG = 16;
    static const size_t TX_WINDOW = 4, RX_WINDOW = 8;      // frames: the profile's 1 to 4 out, a few held in

    std::function<bool(const uint8_t*, size_t)> transmit;   // one frame onto the transport
    std::function<void(std::string&)> on_message;           // one whole Rook message from Channel 0
    std::function<void(uint8_t*, size_t)> random;           // fills bytes from a good source

    // psk: the 64-character text the link exchange made. epoch: this side's session epoch (SPEC 4.3);
    // with a fresh key per connection any value is accepted (link design 6.2). seq: a random start.
    void begin(const std::string& psk, uint64_t epoch, const std::string& hostname, uint64_t seq, uint64_t now);
    void connected(uint64_t now);                 // the transport (re)connected: HELLO goes first (SPEC 9.3)
    void receive(const uint8_t* frame, size_t n, uint64_t now);
    void tick(uint64_t now);
    bool send(const std::string& message);
    bool send(std::string&& message);             // the same, and the message is used up        // queued in order on Channel 0; false once dead
    bool answered() const { return answered_; }   // the hub answered HELLO: it holds this session's key
    bool open() const { return state_ == EST; }   // Channel 0 is established
    bool dead() const { return dead_; }
    const std::string& why() const { return why_; }
    size_t tx_window = TX_WINDOW;                  // frames sent and not yet acknowledged: 1 to TX_WINDOW
    size_t max_message = 65536;                    // the largest message this side takes (heartbeat max_message)
    size_t queued() const { return queue_.size() + unacked_.size(); }
    void end();                                   // GOODBYE, and the link is over

private:
    enum State { CLOSED, SYN_SENT, EST };
    struct Frame { uint8_t flags; uint64_t seq; std::string data; uint64_t sent_at; int retries; };

    uint8_t band_[16] = {}, base_key_[32] = {}, my_key_[32] = {}, peer_key_[32] = {};
    uint64_t my_epoch_ = 0, outer_ = 0, started_ = 0, last_rx_ = 0, hello_at_ = 0, keepalive_at_ = 0;
    int64_t peer_epoch_ = -1;
    int hello_tries_ = 0;
    bool answered_ = false, dead_ = false, have_mark_[2] = {false, false};
    uint64_t mark_[2] = {0, 0};                   // replay high-water marks: Control, Channel 0 (SPEC 3.3)
    std::string why_, hostname_, psk_;
    uint64_t now_ = 0;

    State state_ = CLOSED;
    uint64_t snd_next_ = 0, rcv_next_ = 0;
    size_t remote_window_ = 32;
    std::map<uint64_t, Frame> unacked_;
    std::deque<std::string> queue_;               // enveloped chunks waiting for the window
    std::map<uint64_t, std::pair<uint8_t, std::string>> held_;   // out of order, by inner seq
    uint8_t fid_[16] = {};
    uint16_t total_ = 0, got_ = 0;
    std::vector<std::string> parts_;
    std::vector<bool> have_;

    void fail(const std::string& why);
    void frame_out(uint8_t type, const uint8_t* key, const std::string& plain);
    void control(int type, const std::string& payload, bool base);
    void hello(bool ack);
    void channel_out(uint8_t flags, uint64_t seq, const std::string& data);
    void consume(uint8_t flags, const std::string& data);
    void pump();
    void acked(uint64_t ack);
    void on_control(const uint8_t* plain, size_t n, uint64_t seq, bool base, uint64_t now);
    void on_channel(const uint8_t* plain, size_t n, uint64_t now);
    void deliver(uint8_t flags, const std::string& data);
    void chunk(const std::string& c);
    size_t rx_window() const { return held_.size() >= RX_WINDOW ? 0 : RX_WINDOW - held_.size(); }
};

}  // namespace rc
