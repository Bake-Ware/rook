#include "rc_net.h"
#include "rc_crypto.h"
#include <cstdlib>
#include <cstring>

namespace rc {

bool Url::parse(const std::string& text) {
    size_t colon = text.find("://");
    if (colon == std::string::npos) return false;
    std::string scheme = text.substr(0, colon);
    if (scheme == "https" || scheme == "wss") tls = true;
    else if (scheme == "http" || scheme == "ws") tls = false;
    else return false;
    std::string rest = text.substr(colon + 3);
    size_t slash = rest.find('/');
    std::string hostport = rest.substr(0, slash);
    path = slash == std::string::npos ? "" : rest.substr(slash);
    while (!path.empty() && path.back() == '/') path.pop_back();
    port = tls ? 443 : 80;
    size_t c = hostport.rfind(':');
    if (c != std::string::npos && hostport.find(']') == std::string::npos) {
        port = (uint16_t)atoi(hostport.c_str() + c + 1);
        hostport = hostport.substr(0, c);
    }
    host = hostport;
    return !host.empty() && port != 0;
}

std::string Url::origin() const {
    std::string s = (tls ? "https://" : "http://") + host;
    if (port != (tls ? 443 : 80)) s += ":" + std::to_string(port);
    return s;
}

static std::string lower(std::string s) {
    for (auto& c : s) c = (char)tolower((unsigned char)c);
    return s;
}

// Reads until `want` bytes are buffered (or a line, when want is 0). False once the
// connection closes or the hub is quiet for wait_ms.
static bool more(Conn& c, std::string& buf, uint32_t wait_ms) {
    uint8_t b[1024];
    int n = c.read(b, sizeof b, wait_ms);
    if (n <= 0) return false;
    buf.append((const char*)b, (size_t)n);
    return true;
}

bool http(Dialer& d, const char* method, const std::string& url, const std::string& body, Reply& out,
          std::string& err, uint32_t wait_ms) {
    Url u;
    if (!u.parse(url)) { err = "not an http or https address: " + url; return false; }
    std::unique_ptr<Conn> c(d.dial(u.host, u.port, u.tls, err));
    if (!c) return false;
    std::string target = u.path.empty() ? "/" : u.path;
    std::string req = std::string(method) + " " + target + " HTTP/1.1\r\nHost: " + u.host +
                      (u.port == (u.tls ? 443 : 80) ? "" : ":" + std::to_string(u.port)) +
                      "\r\nUser-Agent: rook-esp32\r\nAccept: application/json\r\nConnection: close\r\n";
    if (!body.empty() || strcmp(method, "POST") == 0)
        req += "Content-Type: application/json\r\nContent-Length: " + std::to_string(body.size()) + "\r\n";
    req += "\r\n";
    // The head, then the body as it is: no second copy of it (a knock carries every cap).
    if (!c->write((const uint8_t*)req.data(), req.size()) ||
        (!body.empty() && !c->write((const uint8_t*)body.data(), body.size()))) {
        err = "could not send to " + u.host;
        return false;
    }
    std::string buf;
    size_t head;
    while ((head = buf.find("\r\n\r\n")) == std::string::npos)
        if (!more(*c, buf, wait_ms)) { err = "no answer from " + u.host; return false; }
    std::string headers = buf.substr(0, head);
    buf.erase(0, head + 4);
    if (headers.compare(0, 5, "HTTP/") != 0) { err = u.host + " did not answer HTTP"; return false; }
    size_t sp = headers.find(' ');
    out.status = sp == std::string::npos ? 0 : atoi(headers.c_str() + sp + 1);
    std::string lh = lower(headers);
    long length = -1;
    size_t at = lh.find("\r\ncontent-length:");
    if (at != std::string::npos) length = atol(lh.c_str() + at + 17);
    bool chunked = lh.find("\r\ntransfer-encoding: chunked") != std::string::npos;
    out.body.clear();
    if (chunked) {
        while (true) {
            size_t eol;
            while ((eol = buf.find("\r\n")) == std::string::npos)
                if (!more(*c, buf, wait_ms)) { err = "the answer from " + u.host + " broke off"; return false; }
            size_t n = strtoul(buf.c_str(), nullptr, 16);
            buf.erase(0, eol + 2);
            if (n == 0) break;
            while (buf.size() < n + 2)
                if (!more(*c, buf, wait_ms)) { err = "the answer from " + u.host + " broke off"; return false; }
            out.body.append(buf, 0, n);
            buf.erase(0, n + 2);
        }
    } else if (length >= 0) {
        while (buf.size() < (size_t)length)
            if (!more(*c, buf, wait_ms)) { err = "the answer from " + u.host + " broke off"; return false; }
        out.body = buf.substr(0, (size_t)length);
    } else {
        while (more(*c, buf, wait_ms)) {}
        out.body = buf;
    }
    c->close();
    return true;
}

bool http_get(Dialer& d, const std::string& first, const std::function<bool(const uint8_t*, size_t, long)>& sink,
              std::string& err, uint32_t wait_ms) {
    std::string url = first;
    for (int hop = 0; hop < 8; hop++) {
        Url u;
        if (!u.parse(url)) { err = "not an http or https address: " + url; return false; }
        std::unique_ptr<Conn> c(d.dial(u.host, u.port, u.tls, err));
        if (!c) return false;
        size_t q = url.find('/', url.find("://") + 3);
        std::string target = q == std::string::npos ? "/" : url.substr(q);
        std::string req = "GET " + target + " HTTP/1.1\r\nHost: " + u.host +
                          (u.port == (u.tls ? 443 : 80) ? "" : ":" + std::to_string(u.port)) +
                          "\r\nUser-Agent: rook-esp32\r\nConnection: close\r\n\r\n";
        if (!c->write((const uint8_t*)req.data(), req.size())) { err = "could not send to " + u.host; return false; }
        std::string buf;
        size_t head;
        while ((head = buf.find("\r\n\r\n")) == std::string::npos)
            if (!more(*c, buf, wait_ms)) { err = "no answer from " + u.host; return false; }
        std::string headers = buf.substr(0, head), lh = lower(headers);
        buf.erase(0, head + 4);
        size_t sp = headers.find(' ');
        int status = sp == std::string::npos ? 0 : atoi(headers.c_str() + sp + 1);
        if (status >= 300 && status < 400) {
            size_t at = lh.find("\r\nlocation:");
            if (at == std::string::npos) { err = "a redirect with no Location"; return false; }
            size_t start = at + 11, end = headers.find("\r\n", start);
            std::string loc = headers.substr(start, end == std::string::npos ? std::string::npos : end - start);
            while (!loc.empty() && loc[0] == ' ') loc.erase(0, 1);
            url = loc.rfind("http", 0) == 0 ? loc : u.origin() + loc;
            continue;
        }
        if (status != 200) { err = "the download answered http " + std::to_string(status); return false; }
        long length = -1;
        size_t at = lh.find("\r\ncontent-length:");
        if (at != std::string::npos) length = atol(lh.c_str() + at + 17);
        if (lh.find("\r\ntransfer-encoding: chunked") != std::string::npos) {
            err = "the server sent the file in chunks; give a URL that serves it with its length";
            return false;
        }
        long got = 0;
        if (!buf.empty()) {
            if (!sink((const uint8_t*)buf.data(), buf.size(), length)) { err = "stopped"; return false; }
            got += (long)buf.size();
        }
        uint8_t b[2048];
        while (length < 0 || got < length) {
            int n = c->read(b, sizeof b, wait_ms);
            if (n < 0) break;
            if (n == 0) { err = "the download stalled"; return false; }
            if (!sink(b, (size_t)n, length)) { err = "stopped"; return false; }
            got += n;
        }
        c->close();
        if (length >= 0 && got != length) { err = "the download broke off"; return false; }
        return true;
    }
    err = "too many redirects";
    return false;
}

// ---- WebSocket -------------------------------------------------------------------

bool WebSocket::open(Dialer& d, const std::string& url, std::string& err, uint32_t wait_ms) {
    close();
    d_ = &d;
    Url u;
    if (!u.parse(url)) { err = "not a ws or wss address: " + url; return false; }
    std::unique_ptr<Conn> c(d.dial(u.host, u.port, u.tls, err));
    if (!c) return false;
    uint8_t nonce[16];
    d.random(nonce, sizeof nonce);
    std::string key = b64(nonce, sizeof nonce);
    std::string req = "GET " + (u.path.empty() ? std::string("/") : u.path) + " HTTP/1.1\r\nHost: " + u.host +
                      (u.port == (u.tls ? 443 : 80) ? "" : ":" + std::to_string(u.port)) +
                      "\r\nUser-Agent: rook-esp32\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n\r\n";
    if (!c->write((const uint8_t*)req.data(), req.size())) { err = "could not send to " + u.host; return false; }
    std::string buf;
    size_t head;
    while ((head = buf.find("\r\n\r\n")) == std::string::npos)
        if (!more(*c, buf, wait_ms)) { err = "no WebSocket answer from " + u.host; return false; }
    std::string headers = lower(buf.substr(0, head));
    if (headers.compare(0, 12, "http/1.1 101") != 0) {
        err = u.host + " refused the WebSocket: " + buf.substr(0, buf.find("\r\n"));
        return false;
    }
    // The server proves it read our key: base64(SHA-1(key + GUID)). SHA-1 is not here, and TLS
    // (or the plain LAN) already says who answered; Telesthete authenticates every frame.
    in_ = buf.substr(head + 4);
    message_.clear();
    conn_ = std::move(c);
    return true;
}

bool WebSocket::frame(uint8_t op, const uint8_t* data, size_t n) {
    if (!conn_) return false;
    std::string f;
    f.reserve(n + 14);
    f += (char)(0x80 | op);
    if (n < 126) {
        f += (char)(0x80 | n);
    } else if (n < 65536) {
        f += (char)(0x80 | 126);
        f += (char)(n >> 8);
        f += (char)(n & 0xff);
    } else {
        f += (char)(0x80 | 127);
        for (int i = 7; i >= 0; i--) f += (char)((uint64_t)n >> (8 * i) & 0xff);
    }
    uint8_t mask[4];
    d_->random(mask, 4);                      // a client masks every frame (RFC 6455 5.3)
    f.append((const char*)mask, 4);
    size_t at = f.size();
    f.append((const char*)data, n);
    for (size_t i = 0; i < n; i++) f[at + i] ^= (char)mask[i & 3];
    if (!conn_->write((const uint8_t*)f.data(), f.size())) {
        close();
        return false;
    }
    return true;
}

bool WebSocket::send(const uint8_t* data, size_t n) { return frame(0x2, data, n); }

int WebSocket::fill(uint32_t wait_ms) {
    uint8_t b[1500];
    int n = conn_->read(b, sizeof b, wait_ms);
    if (n < 0) return -1;
    in_.append((const char*)b, (size_t)n);
    return n;
}

int WebSocket::recv(std::string& out, uint32_t wait_ms) {
    if (!conn_) return -1;
    uint64_t until = d_->ms() + wait_ms;
    while (true) {
        // A whole frame in the buffer?
        if (in_.size() >= 2) {
            const uint8_t* p = (const uint8_t*)in_.data();
            uint8_t op = p[0] & 0x0f;
            bool fin = p[0] & 0x80, masked = p[1] & 0x80;
            uint64_t len = p[1] & 0x7f;
            size_t at = 2;
            if (len == 126) {
                if (in_.size() < 4) goto wait;
                len = (uint64_t)p[2] << 8 | p[3];
                at = 4;
            } else if (len == 127) {
                if (in_.size() < 10) goto wait;
                len = 0;
                for (int i = 0; i < 8; i++) len = len << 8 | p[2 + i];
                at = 10;
            }
            uint8_t mask[4] = {0, 0, 0, 0};
            if (masked) {
                if (in_.size() < at + 4) goto wait;
                memcpy(mask, p + at, 4);
                at += 4;
            }
            if (in_.size() < at + len) goto wait;
            std::string payload = in_.substr(at, (size_t)len);
            in_.erase(0, at + (size_t)len);
            if (masked)
                for (size_t i = 0; i < payload.size(); i++) payload[i] ^= (char)mask[i & 3];
            if (op == 0x8) {                                   // close: answered, and it is over
                frame(0x8, (const uint8_t*)payload.data(), payload.size() < 2 ? 0 : 2);
                close();
                return -1;
            }
            if (op == 0x9) {                                   // ping: pong with the same bytes
                frame(0xA, (const uint8_t*)payload.data(), payload.size());
                continue;
            }
            if (op == 0xA) continue;                           // pong
            if (op == 0x2 || op == 0x1 || op == 0x0) {
                if (op != 0x0) {
                    message_.clear();
                    msg_op_ = op;
                }
                message_ += payload;
                if (!fin) continue;
                out.swap(message_);
                message_.clear();
                if (msg_op_ != 0x2) continue;                  // text: ignored (SPEC 9.3)
                return 1;
            }
            continue;
        }
    wait:
        uint64_t now = d_->ms();
        if (now >= until) return 0;
        int got = fill((uint32_t)(until - now));
        if (got < 0) {
            close();
            return -1;
        }
        if (got == 0) return 0;
    }
}

void WebSocket::close() {
    if (conn_) conn_->close();
    conn_.reset();
    in_.clear();
    message_.clear();
}

}  // namespace rc
