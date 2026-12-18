"""A plugin's shell part (house agent brief HA1; 0.5's manifest `shell:`): stylesheets and classic
scripts the site loads on every page once a person is signed in, in the manifest's order, driven
through real HTTP on localhost. The Rook Assistant's `agents` plugin ships its chat dock this way
(assistant/tests/test_assistant_site.py); core ships none."""

import asyncio
import json
import pathlib
import shutil

from rook_hub import Hub, site
from test_asset_versions import version
from test_site import ask, browser, login

SHELF = pathlib.Path(__file__).parent / "plugins" / "shelf"


def shelf_with_shell(tmp_path, name, files):
    """The sample plugin shelf, copied as `name`, with a shell part naming `files` (each written), and no
    caps of its own, so it installs beside shelf itself."""
    folder = tmp_path / name
    shutil.copytree(SHELF, folder)
    for file, text in files.items():
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        (folder / file).write_text(text)
    manifest = json.loads((folder / "plugin.json").read_text())
    manifest["name"] = name
    manifest["site"] = {"shell": [{"file": f} for f in files]}
    del manifest["hub"]
    (folder / "plugin.json").write_text(json.dumps(manifest))
    return folder


def test_a_plugins_shell_files_are_listed_in_order_and_served_to_a_session(tmp_path):
    asyncio.run(shell_files(tmp_path))


async def shell_files(tmp_path):
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    hub.auth.create_user("Alice", "correct horse")
    try:
        async with browser() as client, browser() as stranger:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200

            # Core's own plugins have no shell part.
            status, reply = await ask(client, "GET", base + "/api/session")
            assert reply["shell"] == []

            # A plugin's shell files are listed in its manifest's order, each at its version (HA5).
            folder = shelf_with_shell(tmp_path, "lamp-dock", {
                "shell/b.js": "window.b = 1;", "shell/a.css": "#x { color: red; }", "shell/c.js": "window.c = 2;"})
            status, reply = await ask(client, "POST", base + "/api/plugins", {"path": str(folder)})
            assert status == 200, reply
            status, reply = await ask(client, "GET", base + "/api/session")
            assert [(p["plugin"], p["kind"], p["url"]) for p in reply["shell"]] == [
                ("lamp-dock", "script", f"/plugin-files/lamp-dock/shell/b.js?v={version(folder / 'shell/b.js')}"),
                ("lamp-dock", "style", f"/plugin-files/lamp-dock/shell/a.css?v={version(folder / 'shell/a.css')}"),
                ("lamp-dock", "script", f"/plugin-files/lamp-dock/shell/c.js?v={version(folder / 'shell/c.js')}")]

            # Served to a session only, a stylesheet as CSS and a script as JavaScript.
            for file, kind in (("shell/a.css", "text/css"), ("shell/b.js", "text/javascript")):
                async with client.get(f"{base}/plugin-files/lamp-dock/{file}") as response:
                    assert response.status == 200 and response.headers["Content-Type"].startswith(kind)
                    assert await response.read() == (folder / file).read_bytes()
                async with stranger.get(f"{base}/plugin-files/lamp-dock/{file}") as response:
                    assert response.status == 401

            # The shell loads them: shell.js reads `shell` from the session and has the two places.
            text = (pathlib.Path(site.__file__).parent / "site" / "shell.js").read_text()
            assert "session.shell" in text and 'id="work"' in text and 'id="shell-dock"' in text

            # Refused at install, saying what to fix: a file that is neither .css nor .js, one that
            # is missing, and one named twice.
            for name, entries, says in (
                    ("bad-kind", [{"file": "shell/a.html"}], "must end in .css"),
                    ("bad-missing", [{"file": "shell/nothing.js"}], "is missing"),
                    ("bad-twice", [{"file": "shell/a.js"}, {"file": "shell/a.js"}], "used twice")):
                folder = shelf_with_shell(tmp_path, name, {"shell/a.html": "<p>", "shell/a.js": ";"})
                manifest = json.loads((folder / "plugin.json").read_text())
                manifest["site"] = {"shell": entries}
                (folder / "plugin.json").write_text(json.dumps(manifest))
                status, reply = await ask(client, "POST", base + "/api/plugins", {"path": str(folder)})
                assert status == 400 and reply["code"] == "bad_manifest" and says in reply["message"], reply
    finally:
        await hub.stop_serving()
        hub.close()
