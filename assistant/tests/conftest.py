"""The Rook Assistant's tests (assistant/README.md): run on their own with `pytest assistant/tests`.

Every hub a test here makes is a hub with the assistant installed. Core installs its own plugins as each
hub starts (install_defaults); after them, the assistant's plugins in assistant/plugins are installed as
`plugin.install` installs a plugin from a folder: each one that hub lacks, or has at an older version, so a
restarted hub keeps what it had, as a real hub with the assistant does. Core's tests (tests/) never see
them.

Like core's tests (tests/conftest.py), every test runs as a machine with no desktop."""

import json
import pathlib
import types

import pytest

from rook_hub import plugins

PLUGINS = pathlib.Path(__file__).resolve().parents[1] / "plugins"
ASSISTANT = ("agents", "attention", "speech", "remote-voice")      # in this order, as assistant/README.md installs them


def install_assistant(installed):
    """Install the assistant's plugins on a hub's Plugins: each one missing, or older than its folder's."""
    for name in ASSISTANT:
        shipped = json.loads((PLUGINS / name / plugins.MANIFEST).read_text())
        with installed.hub._lock:
            row = installed.hub._db.execute("SELECT version FROM plugins WHERE name = ?", (name,)).fetchone()
        if row is None or plugins.older(row["version"], shipped["version"]):
            installed.install(PLUGINS / name, None)


@pytest.fixture(autouse=True)
def with_the_assistant(monkeypatch):
    """On for every test. A test that makes a hub as it was before the assistant was installed on it
    asks for this fixture and sets `on` false meanwhile."""
    core = plugins.Plugins.install_defaults
    switch = types.SimpleNamespace(on=True)

    def install_defaults(self):
        core(self)
        if switch.on:
            install_assistant(self)
    monkeypatch.setattr(plugins.Plugins, "install_defaults", install_defaults)
    return switch


@pytest.fixture(autouse=True)
def no_desktop(monkeypatch):
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
