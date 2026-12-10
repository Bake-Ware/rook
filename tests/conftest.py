"""Every test runs as a machine with no desktop (brief P5): the desktop plugins (screen-desktop,
hid-desktop, notification-desktop) announce their caps only when the worker's environment names a
display, so a test that counts a worker's caps would otherwise depend on the shell it was run from.
A test of a desktop sets WAYLAND_DISPLAY itself (tests/test_desktop_plugins.py)."""

import pytest


@pytest.fixture(autouse=True)
def no_desktop(monkeypatch):
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
