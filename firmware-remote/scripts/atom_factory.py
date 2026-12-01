# PlatformIO post script (env:atom): one image to write at address 0.
#
# bootloader 0x1000, partition table 0x8000, otadata (boot_app0) 0xe000, app
# 0x10000. Writing it also blanks 0x9000-0xdfff (NVS: the Wi-Fi networks and
# the enrollment), so it is for a new board; to keep them, write the parts.
Import("env")  # noqa: F821


def _merge(source, target, env):
    import os
    build = env.subst("$BUILD_DIR")
    boot_app0 = os.path.join(env.PioPlatform().get_package_dir("framework-arduinoespressif32"),
                             "tools", "partitions", "boot_app0.bin")
    parts = [(0x1000, os.path.join(build, "bootloader.bin")), (0x8000, os.path.join(build, "partitions.bin")),
             (0xE000, boot_app0), (0x10000, str(target[0]))]
    out = bytearray()
    for at, path in parts:
        with open(path, "rb") as f:
            data = f.read()
        out += b"\xff" * (at - len(out)) + data
    dest = os.path.join(build, "rook-atom-factory.bin")
    with open(dest, "wb") as f:
        f.write(out)
    with open(boot_app0, "rb") as f, open(os.path.join(build, "boot_app0.bin"), "wb") as g:
        g.write(f.read())
    print("factory image: %s, %d bytes, for address 0x0" % (dest, len(out)))


env.AddPostAction("$BUILD_DIR/${PROGNAME}.bin", _merge)  # noqa: F821
