// Checks rookcore against Rook's own test vectors and against Telesthete's key derivation.
//
//   vectors link < protocol/vectors.json      the link exchange: every value of each "valid" vector
//   vectors seal PSK EPOCH SEQ AAD_HEX PLAIN_HEX   one ChaCha20-Poly1305 frame body under a Telesthete key
//   vectors sha HEX                            SHA-256
//
// Prints what it computed; tests/test_firmware.py compares it with the vectors and PyNaCl.
#include "rc_crypto.h"
#include "rc_json.h"
#include "rc_worker.h"
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <iterator>
#include <string>

static bool raw(const std::string& h, uint8_t* out, size_t n) { return rc::unhex(h, out, n); }

int main(int argc, char** argv) {
    std::string mode = argc > 1 ? argv[1] : "";
    if (mode == "sha" && argc > 2) {
        std::string h = argv[2], b(h.size() / 2, '\0');
        rc::unhex(h, (uint8_t*)&b[0], b.size());
        uint8_t d[32];
        rc::sha256(b.data(), b.size(), d);
        std::cout << rc::hex(d, 32) << "\n";
        return 0;
    }
    if (mode == "seal" && argc > 6) {
        std::string psk = argv[2], aad_h = argv[5], plain_h = argv[6];
        uint64_t epoch = strtoull(argv[3], nullptr, 10), seq = strtoull(argv[4], nullptr, 10);
        std::string info = "encryption-chacha20-poly1305-session-";
        for (int i = 7; i >= 0; i--) info += (char)(epoch >> (8 * i) & 0xff);
        uint8_t key[32];
        const char salt[] = "telesthete-v1";
        rc::hkdf_sha256((const uint8_t*)salt, 13, (const uint8_t*)psk.data(), psk.size(),
                        (const uint8_t*)info.data(), info.size(), key, 32);
        std::string aad(aad_h.size() / 2, '\0'), plain(plain_h.size() / 2, '\0');
        rc::unhex(aad_h, (uint8_t*)&aad[0], aad.size());
        rc::unhex(plain_h, (uint8_t*)&plain[0], plain.size());
        uint8_t nonce[12] = {0};
        for (int i = 0; i < 8; i++) nonce[4 + i] = (uint8_t)(seq >> (56 - 8 * i));
        std::string out(plain.size() + 16, '\0');
        rc::aead_seal(key, nonce, (const uint8_t*)aad.data(), aad.size(), (const uint8_t*)plain.data(), plain.size(),
                      (uint8_t*)&out[0]);
        std::string back(plain.size(), '\0');
        bool ok = rc::aead_open(key, nonce, (const uint8_t*)aad.data(), aad.size(), (const uint8_t*)out.data(),
                                out.size(), (uint8_t*)&back[0]);
        std::cout << rc::hex((const uint8_t*)out.data(), out.size()) << " " << (ok && back == plain ? "opens" : "BAD")
                  << "\n";
        return 0;
    }
    if (mode != "link") {
        fprintf(stderr, "usage: vectors link|seal|sha ...\n");
        return 2;
    }
    std::string text((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
    JsonDocument d;
    if (deserializeJson(d, text)) return 2;
    JsonDocument out;
    for (JsonObjectConst v : d["link"]["valid"].as<JsonArrayConst>()) {
        uint8_t seed[32], secret[64], key[32], link_secret[32], link_key[32], eph_secret[32], eph[32];
        uint8_t hub_key[32], hub_link[32], hub_eph[32], sig[64], ee[32], ss[32];
        raw(v["worker_seed"] | "", seed, 32);
        rc::ed25519_from_seed(seed, secret, key);
        raw(v["worker_link_secret"] | "", link_secret, 32);
        rc::x25519_public(link_secret, link_key);
        raw(v["worker_ephemeral_secret"] | "", eph_secret, 32);
        rc::x25519_public(eph_secret, eph);
        raw(v["hub_key"] | "", hub_key, 32);
        raw(v["hub_link_key"] | "", hub_link, 32);
        raw(v["hub_ephemeral"] | "", hub_eph, 32);
        raw(v["link_accept"]["signature"] | "", sig, 64);
        JsonObject o = out.add<JsonObject>();
        o["name"] = v["name"];
        o["worker_key"] = rc::hex(key, 32);
        o["worker_link_key"] = rc::hex(link_key, 32);
        o["worker_ephemeral"] = rc::hex(eph, 32);
        o["link_signature"] = rc::sign_link_key(secret, link_key);
        o["link_open_signature"] = rc::sign_link_open(secret, hub_key, key, eph);
        o["accept_verifies"] = rc::verify_link_accept(hub_key, key, eph, hub_eph, hub_link, sig);
        sig[0] ^= 1;
        o["tampered_accept_verifies"] = rc::verify_link_accept(hub_key, key, eph, hub_eph, hub_link, sig);
        rc::x25519(eph_secret, hub_eph, ee);
        rc::x25519(link_secret, hub_link, ss);
        o["ee"] = rc::hex(ee, 32);
        o["ss"] = rc::hex(ss, 32);
        std::string psk = rc::session_psk(key, eph, hub_eph, eph_secret, link_secret, hub_link);
        o["psk"] = psk;
        uint8_t bid[32];
        rc::sha256(psk.data(), psk.size(), bid);
        o["band_id"] = rc::hex(bid, 16);
    }
    for (JsonObjectConst v : d["link"]["refused"].as<JsonArrayConst>()) {
        if (std::string(v["check"] | "") != "ee" || std::string(v["side"] | "") != "worker") continue;
        uint8_t key[32], eph[32], hub_eph[32], eph_secret[32], link_secret[32] = {9}, hub_link[32] = {9};
        raw(v["key"] | "", key, 32);
        raw(v["worker_ephemeral"] | "", eph, 32);
        raw(v["hub_ephemeral"] | "", hub_eph, 32);
        raw(v["ephemeral_secret"] | "", eph_secret, 32);
        JsonObject o = out.add<JsonObject>();
        o["name"] = v["name"];
        o["refused"] = rc::session_psk(key, eph, hub_eph, eph_secret, link_secret, hub_link).empty();
    }
    serializeJsonPretty(out, std::cout);
    std::cout << "\n";
    return 0;
}
