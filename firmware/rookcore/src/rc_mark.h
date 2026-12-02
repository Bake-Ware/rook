// The text a build carries so the hub's firmware feed knows what it is (docs/firmware.md):
// "rook-firmware-kind:<kind>" and "rook-firmware-version:<version>", each ended by a zero
// byte. firmware.add reads them and files the build by them, so the version a device reports
// after an update is the one it was sent. Put RC_FIRMWARE_MARK once in a device's build, and
// read rc_firmware_mark somewhere (the remote logs it at boot): the linker drops what nothing reads.
#pragma once
#define RC_FIRMWARE_MARK(kind, version)                                                          \
    extern "C" __attribute__((used)) const char rc_firmware_mark[] =                             \
        "rook-firmware-kind:" kind "\0" "rook-firmware-version:" version;
