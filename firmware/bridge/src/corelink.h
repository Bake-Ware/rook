// The bridge's link to its Rook Core hub: rookcore's worker (knock, the link exchange, the
// Telesthete link, heartbeat, calls, events; docs/protocol.md) with what an ESP32-C3 gives it:
// Wi-Fi sockets, NVS ("rook-core": link_secret, identity, hub, token, trial_s), the identity
// key's seed where the 0.5 firmware kept it ("rook-remote"/"seed": the same key), and tasks.
//
// Memory is short on a C3 with Bluetooth and Wi-Fi up (about 30 KB free), so:
// - calls are answered on one standing task made at start, while memory is whole; a call that
//   comes while it is busy (remote.ask waits for a person) gets a task of its own when there is
//   memory for its stack, and waits its turn otherwise;
// - the worker takes messages of at most 8 KB (max_message), and firmware.write pieces of 2 KB;
// - an event made while the link is down (the remote just woke: Wi-Fi takes a few seconds) is
//   held a short while and sent when the link is back, or dropped and counted.
#pragma once
#include <ArduinoJson.h>
#include <functional>
#include <string>

namespace core {

// A cap handler fills result or answers false with err set (as the 0.5 firmware's).
using Handler = std::function<bool(JsonObjectConst args, JsonObject result, std::string& err)>;

void begin(std::function<void(const char*)> log);
void on(const char* cap, const char* description, const char* schema, Handler h);
// Knock on hub as name and keep the link up, from a task of its own. False: no hub is set.
bool start(const std::string& hub, const std::string& name);
bool started();
bool linked();                       // the hub has answered this session's heartbeat
bool reached();                      // a Rook Core hub has answered since this start (a build on trial is kept)
bool take_linked();                  // true once after each time the link comes up
std::string status();                // knocking, waiting for approval, linking, linked, no hub: ...
std::string moniker();
std::string key();                   // the identity key, hex
std::string hub();
// An event for the hub. Sent at once when linked; else held up to keep_ms and sent when the
// link is back (pump), or dropped. False: dropped now.
bool emit(const char* event, JsonObjectConst payload, uint32_t keep_ms = 15000);
void pump();                         // from the loop, often
uint32_t events_sent();
uint32_t events_dropped();
size_t events_queued();
size_t events_bytes();               // held here and waiting in the worker, as JSON
void forget();                       // drop the approval: it knocks again with the same key
unsigned stack_free();               // the worker task's stack, least seen
unsigned call_stack_free();          // the standing call task's
unsigned calls_waiting();

// "rook-core" in NVS.
std::string get(const char* key);
void put(const char* key, const std::string& value);
void erase(const char* key);

static const size_t MAX_MESSAGE = 8192, HELD_BYTES = 12288, FIRMWARE_CHUNK = 2048;

}  // namespace core
