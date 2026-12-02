#include "rc_crypto.h"
#include <cstring>

extern "C" {
#include "../third_party/monocypher/monocypher.h"
#include "../third_party/monocypher/monocypher-ed25519.h"
}

namespace rc {

// ---- SHA-256 (FIPS 180-4) ----------------------------------------------------

static const uint32_t K[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

static inline uint32_t ror(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }

static void compress(uint32_t h[8], const uint8_t b[64]) {
    uint32_t w[64];
    for (int i = 0; i < 16; i++)
        w[i] = (uint32_t)b[4 * i] << 24 | (uint32_t)b[4 * i + 1] << 16 | (uint32_t)b[4 * i + 2] << 8 | b[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ror(w[i - 15], 7) ^ ror(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ror(w[i - 2], 17) ^ ror(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = h[0], bb = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = hh + (ror(e, 6) ^ ror(e, 11) ^ ror(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
        uint32_t t2 = (ror(a, 2) ^ ror(a, 13) ^ ror(a, 22)) + ((a & bb) ^ (a & c) ^ (bb & c));
        hh = g; g = f; f = e; e = d + t1; d = c; c = bb; bb = a; a = t1 + t2;
    }
    h[0] += a; h[1] += bb; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
}

Sha256::Sha256() : h{0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19},
                   bytes(0), used(0) {}

void Sha256::update(const void* data, size_t n) {
    const uint8_t* p = (const uint8_t*)data;
    bytes += n;
    while (n) {
        size_t take = 64 - used < n ? 64 - used : n;
        memcpy(block + used, p, take);
        used += take;
        p += take;
        n -= take;
        if (used == 64) {
            compress(h, block);
            used = 0;
        }
    }
}

void Sha256::final(uint8_t out[32]) {
    uint64_t bits = bytes * 8;
    uint8_t pad = 0x80;
    update(&pad, 1);
    uint8_t zero = 0;
    while (used != 56) update(&zero, 1);
    uint8_t len[8];
    for (int i = 0; i < 8; i++) len[i] = (uint8_t)(bits >> (56 - 8 * i));
    update(len, 8);
    for (int i = 0; i < 8; i++) {
        out[4 * i] = (uint8_t)(h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(h[i] >> 8);
        out[4 * i + 3] = (uint8_t)h[i];
    }
}

void sha256(const void* data, size_t n, uint8_t out[32]) {
    Sha256 s;
    s.update(data, n);
    s.final(out);
}

void hmac_sha256(const uint8_t* key, size_t key_len, const uint8_t* msg, size_t msg_len, uint8_t out[32]) {
    uint8_t k[64] = {0};
    if (key_len > 64) sha256(key, key_len, k);
    else memcpy(k, key, key_len);
    uint8_t pad[64];
    for (int i = 0; i < 64; i++) pad[i] = k[i] ^ 0x36;
    Sha256 inner;
    inner.update(pad, 64);
    inner.update(msg, msg_len);
    uint8_t ih[32];
    inner.final(ih);
    for (int i = 0; i < 64; i++) pad[i] = k[i] ^ 0x5c;
    Sha256 outer;
    outer.update(pad, 64);
    outer.update(ih, 32);
    outer.final(out);
    wipe(k, sizeof k);
}

void hkdf_sha256(const uint8_t* salt, size_t salt_len, const uint8_t* ikm, size_t ikm_len,
                 const uint8_t* info, size_t info_len, uint8_t* out, size_t out_len) {
    uint8_t prk[32];
    hmac_sha256(salt, salt_len, ikm, ikm_len, prk);
    uint8_t t[32];
    size_t t_len = 0, done = 0;
    uint8_t counter = 1;
    std::string buf;
    while (done < out_len) {
        buf.assign((const char*)t, t_len);
        buf.append((const char*)info, info_len);
        buf.push_back((char)counter++);
        hmac_sha256(prk, 32, (const uint8_t*)buf.data(), buf.size(), t);
        t_len = 32;
        size_t take = out_len - done < 32 ? out_len - done : 32;
        memcpy(out + done, t, take);
        done += take;
    }
    wipe(prk, sizeof prk);
    wipe(t, sizeof t);
}

// ---- text ----------------------------------------------------------------------

std::string hex(const uint8_t* data, size_t n) {
    static const char* d = "0123456789abcdef";
    std::string s;
    s.reserve(2 * n);
    for (size_t i = 0; i < n; i++) {
        s += d[data[i] >> 4];
        s += d[data[i] & 15];
    }
    return s;
}

static int nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

bool unhex(const std::string& text, uint8_t* out, size_t n) {
    if (text.size() != 2 * n) return false;
    for (size_t i = 0; i < n; i++) {
        int a = nibble(text[2 * i]), b = nibble(text[2 * i + 1]);
        if (a < 0 || b < 0) return false;
        out[i] = (uint8_t)(a << 4 | b);
    }
    return true;
}

static const char* B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::string b64(const uint8_t* p, size_t n) {
    std::string s;
    s.reserve((n + 2) / 3 * 4);
    size_t i = 0;
    for (; i + 2 < n; i += 3) {
        uint32_t v = (uint32_t)p[i] << 16 | (uint32_t)p[i + 1] << 8 | p[i + 2];
        s += B64[v >> 18];
        s += B64[(v >> 12) & 63];
        s += B64[(v >> 6) & 63];
        s += B64[v & 63];
    }
    if (i + 1 == n) {
        uint32_t v = (uint32_t)p[i] << 16;
        s += B64[v >> 18];
        s += B64[(v >> 12) & 63];
        s += "==";
    } else if (i + 2 == n) {
        uint32_t v = (uint32_t)p[i] << 16 | (uint32_t)p[i + 1] << 8;
        s += B64[v >> 18];
        s += B64[(v >> 12) & 63];
        s += B64[(v >> 6) & 63];
        s += '=';
    }
    return s;
}

bool unb64(const std::string& text, std::string& out) {
    out.clear();
    out.reserve(text.size() / 4 * 3);
    uint32_t v = 0;
    int bits = 0, pad = 0;
    for (char c : text) {
        if (c == '=') { pad++; continue; }
        if (pad) return false;                         // nothing after the padding
        const char* at = strchr(B64, c);
        if (!at || !c) return false;
        v = v << 6 | (uint32_t)(at - B64);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            out += (char)(v >> bits & 0xff);
        }
    }
    return pad <= 2 && (text.size() % 4 == 0);
}

// ---- Monocypher ------------------------------------------------------------------

void ed25519_from_seed(const uint8_t seed[32], uint8_t secret[64], uint8_t pub[32]) {
    uint8_t s[32];
    memcpy(s, seed, 32);                 // Monocypher wipes the seed it is given
    crypto_ed25519_key_pair(secret, pub, s);
}

void ed25519_sign(const uint8_t secret[64], const uint8_t* msg, size_t n, uint8_t sig[64]) {
    crypto_ed25519_sign(sig, secret, msg, n);
}

bool ed25519_verify(const uint8_t pub[32], const uint8_t* msg, size_t n, const uint8_t sig[64]) {
    return crypto_ed25519_check(sig, pub, msg, n) == 0;
}

void x25519_public(const uint8_t secret[32], uint8_t pub[32]) { crypto_x25519_public_key(pub, secret); }

bool x25519(const uint8_t secret[32], const uint8_t their_public[32], uint8_t shared[32]) {
    crypto_x25519(shared, secret, their_public);
    uint8_t any = 0;
    for (int i = 0; i < 32; i++) any |= shared[i];
    return any != 0;
}

void aead_seal(const uint8_t key[32], const uint8_t nonce[12], const uint8_t* aad, size_t aad_len,
               const uint8_t* plain, size_t n, uint8_t* out) {
    crypto_aead_ctx ctx;
    crypto_aead_init_ietf(&ctx, key, nonce);
    crypto_aead_write(&ctx, out, out + n, aad, aad_len, plain, n);
    crypto_wipe(&ctx, sizeof ctx);
}

bool aead_open(const uint8_t key[32], const uint8_t nonce[12], const uint8_t* aad, size_t aad_len,
               const uint8_t* sealed, size_t sealed_len, uint8_t* out) {
    if (sealed_len < 16) return false;
    size_t n = sealed_len - 16;
    crypto_aead_ctx ctx;
    crypto_aead_init_ietf(&ctx, key, nonce);
    int bad = crypto_aead_read(&ctx, out, sealed + n, aad, aad_len, sealed, n);
    crypto_wipe(&ctx, sizeof ctx);
    return bad == 0;
}

void wipe(void* secret, size_t n) { crypto_wipe(secret, n); }

}  // namespace rc
