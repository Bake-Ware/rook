// HTTP/1.1 and WebSocket (RFC 6455) clients over a connection the platform opens: what a
// worker needs to knock, to make its link (POST /knock, POST /link, GET /link) and to carry
// Telesthete frames on /band (SPEC 9.3: one frame per binary message). Plain C++: the platform
// gives the bytes (TCP, or TLS on the device), this gives the protocols.
#pragma once
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>

namespace rc {

class Conn {
public:
    virtual ~Conn() {}
    virtual bool write(const uint8_t* data, size_t n) = 0;
    // Up to n bytes into buf: the count, 0 when nothing came within wait_ms, -1 once closed.
    virtual int read(uint8_t* buf, size_t n, uint32_t wait_ms) = 0;
    virtual void close() = 0;
};

class Dialer {
public:
    virtual ~Dialer() {}
    virtual Conn* dial(const std::string& host, uint16_t port, bool tls, std::string& err) = 0;
    virtual uint64_t ms() = 0;
    virtual void random(uint8_t* out, size_t n) = 0;
};

struct Url {
    bool tls = false;
    std::string host, path;                   // path without a trailing slash: "" or "/rook"
    uint16_t port = 80;
    bool parse(const std::string& text);      // http(s):// or ws(s)://
    std::string origin() const;               // scheme://host[:port]
};

struct Reply {
    int status = 0;
    std::string body;
};

// One request on a connection of its own. False with err when there was no HTTP answer.
// wait_ms bounds each wait for the hub (link design: "a knock or link_open waits at most 10 s").
bool http(Dialer& d, const char* method, const std::string& url, const std::string& body, Reply& out,
          std::string& err, uint32_t wait_ms = 10000);

// GET a file of any size, handing its body to `sink` as it comes (total: its length, -1 when
// the server gave none). Follows redirects. False with err when it did not arrive whole.
bool http_get(Dialer& d, const std::string& url, const std::function<bool(const uint8_t*, size_t, long)>& sink,
              std::string& err, uint32_t wait_ms = 15000);

class WebSocket {
public:
    ~WebSocket() { close(); }
    bool open(Dialer& d, const std::string& url, std::string& err, uint32_t wait_ms = 10000);
    bool send(const uint8_t* data, size_t n);                // one binary message
    // 1: a binary message is in out. 0: none within wait_ms. -1: closed.
    int recv(std::string& out, uint32_t wait_ms);
    void close();
    bool connected() const { return conn_ != nullptr; }

private:
    Dialer* d_ = nullptr;
    std::unique_ptr<Conn> conn_;
    std::string in_;                                          // bytes read and not yet a frame
    std::string message_;                                     // a fragmented message so far
    uint8_t msg_op_ = 0;
    bool frame(uint8_t op, const uint8_t* data, size_t n);
    int fill(uint32_t wait_ms);
};

}  // namespace rc
