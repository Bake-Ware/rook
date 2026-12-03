// What Rook's link needs of cryptography, for a small worker (docs/link-design.md 6.2):
// SHA-256, HMAC-SHA256 and HKDF-SHA256 (written here: Monocypher has none of them),
// and through Monocypher 4.0.2 (third_party/monocypher), X25519, Ed25519 (RFC 8032,
// with its optional SHA-512) and ChaCha20-Poly1305 as RFC 8439 defines it.
// Plain C++17, no platform calls: the same code runs on an ESP32 and on a PC.
#pragma once
#include <cstddef>
#include <cstdint>
#include <string>

namespace rc {

struct Sha256 {
    uint32_t h[8];
    uint64_t bytes;
    uint8_t block[64];
    size_t used;
    Sha256();
    void update(const void* data, size_t n);
    void final(uint8_t out[32]);
};

void sha256(const void* data, size_t n, uint8_t out[32]);
void hmac_sha256(const uint8_t* key, size_t key_len, const uint8_t* msg, size_t msg_len, uint8_t out[32]);
// HKDF-SHA256 (RFC 5869), out_len at most 255 * 32.
void hkdf_sha256(const uint8_t* salt, size_t salt_len, const uint8_t* ikm, size_t ikm_len,
                 const uint8_t* info, size_t info_len, uint8_t* out, size_t out_len);

std::string hex(const uint8_t* data, size_t n);
// Lowercase or uppercase hex of exactly n bytes into out. False on anything else.
bool unhex(const std::string& text, uint8_t* out, size_t n);
std::string b64(const uint8_t* data, size_t n);
bool unb64(const std::string& text, std::string& out);

// Ed25519 (RFC 8032). The 32-byte seed is what a worker keeps.
void ed25519_from_seed(const uint8_t seed[32], uint8_t secret[64], uint8_t pub[32]);
void ed25519_sign(const uint8_t secret[64], const uint8_t* msg, size_t n, uint8_t sig[64]);
bool ed25519_verify(const uint8_t pub[32], const uint8_t* msg, size_t n, const uint8_t sig[64]);

// X25519 (RFC 7748). x25519 answers false when the shared secret is all zero (a small-order point).
void x25519_public(const uint8_t secret[32], uint8_t pub[32]);
bool x25519(const uint8_t secret[32], const uint8_t their_public[32], uint8_t shared[32]);

// ChaCha20-Poly1305 (RFC 8439) with a 12-byte nonce. seal writes n bytes and a 16-byte tag
// after them (out holds n + 16); open checks the tag and writes n bytes.
void aead_seal(const uint8_t key[32], const uint8_t nonce[12], const uint8_t* aad, size_t aad_len,
               const uint8_t* plain, size_t n, uint8_t* out);
bool aead_open(const uint8_t key[32], const uint8_t nonce[12], const uint8_t* aad, size_t aad_len,
               const uint8_t* sealed, size_t sealed_len, uint8_t* out);

void wipe(void* secret, size_t n);

}  // namespace rc
