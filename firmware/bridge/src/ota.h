// Firmware updates over the air, into the spare app slot, two ways:
// - the firmware feed (docs/firmware.md): the hub sends a build in pieces over the link
//   (firmware.begin, firmware.write, firmware.finish: feed_begin, feed_write, feed_finish);
// - remote.update {url, sha256}, as 0.5's: the remote pulls the build from a URL itself. A
//   download that stalls or breaks off is tried again a few times, from where it got to (an
//   HTTP Range request; a server that ignores it is read past what was had).
// Either way the whole build is checked against the SHA-256 that came over the link before it
// is booted. While it runs, quiet(true) asks the rest of the remote to keep the radio free (no
// Bluetooth scanning). The new build is on trial: it is kept once a Rook Core hub answers it
// (a knock reply or a heartbeat reply) within the trial window (the hub's, 300 s unless it
// says otherwise); else the bootloader goes back to the build before.
#pragma once
#include <Arduino.h>
#include <ArduinoJson.h>
#include <functional>
#include <string>

namespace ota {

void begin(std::function<void(const char*)> log, std::function<void(const std::string&)> show,
           std::function<void(bool)> quiet = nullptr);
// Call often: keeps a build on trial once a Rook Core hub has answered, or gives it up when
// the window ends; restarts into a build just taken; gives up a feed that stopped sending.
void tick(bool hub_reached);
void confirm();                        // keep the build on trial (by hand, over serial)
bool on_trial();                       // this build is on trial now
// Told when the trial ends: kept (why: "reached the hub", "settled", "by hand")
// or given up (why: what it did not do), just before the restart into the build before.
void on_trial_end(std::function<void(bool kept, const char* why)> f);
bool busy();
// Start an update in the background. False with err when it can't start.
bool start(const std::string& url, const std::string& sha256, std::string& err);
// The firmware feed. feed_begin: a build of size bytes with this SHA-256 (hex) starts; trial_s
// is the window it will have to reach a hub. feed_write: the piece at offset (the bytes taken
// so far); next is the offset wanted now, whatever the answer. feed_finish: all of it is
// here: checked, booted next, and the remote restarts in a moment.
bool feed_begin(size_t size, const std::string& sha256, uint32_t trial_s, std::string& err);
bool feed_write(size_t offset, const uint8_t* data, size_t n, size_t& next, std::string& err);
bool feed_finish(std::string& err);
bool receiving();
// state (idle, receiving, downloading, failed, restarting), percent, offset,
// error, slot, trial; after a failed download: tries, heap_min, and free heap
// and largest block when it failed.
void fill(JsonObject o);

}  // namespace ota
