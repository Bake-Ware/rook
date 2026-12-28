"""The plugin repositories this hub looks in, and `plugin.search` (PL4, Bake 28 Dec 2026: "a hub
capability that's like search plugins ... so that any of the plugins that we develop can be added by an
agent", and "make that a list of repositories ... so that people can add their own").

A repository is the https address of a GitHub repository, or the URL of a zip or tar archive of one kept
anywhere else. It holds one plugin (plugin.json at its top) or many, each in a folder of its own, at the
top or under `plugins/`. There is no index to keep: a search downloads each repository's archive and reads
the manifests in it, so what it answers is what is there now. A plugin.json anywhere else (a test's, an
example's) is not offered.

The list is the hub setting `plugin_repos`. Never set, it is Rook's own plugins.
"""

import asyncio
import json
import pathlib
import re
import shutil
import tempfile

from . import plugins
from .errors import HubError

DEFAULT = ("https://github.com/Bake-Ware/rook-plugins",)
_GITHUB = re.compile(r"https://github\.com/([^/?#]+)/([^/?#]+?)(?:\.git)?/?(?:tree/([^?#]+?)/?)?\Z")


def archive_url(url):
    """The archive to download for `url`: a GitHub repository's address (or that of one of its branches,
    `.../tree/<branch>`) gives its archive; any other URL is one already."""
    found = _GITHUB.match(url)
    return f"https://github.com/{found[1]}/{found[2]}/archive/{found[3] or 'HEAD'}.tar.gz" if found else url


def repos(hub):
    with hub._lock:
        row = hub._db.execute("SELECT value FROM settings WHERE key = 'plugin_repos'").fetchone()
    return json.loads(row[0]) if row else list(DEFAULT)


def set_repos(hub, value, actor):
    """Set the list, as setting.set takes it: a list of URLs, or null for Rook's own. Journaled (L1)."""
    if value is not None and not (isinstance(value, list) and all(
            isinstance(url, str) and url.startswith(("http://", "https://")) for url in value)):
        raise HubError("bad_message", "plugin_repos is a list of http or https URLs.",
                       "Give every repository the hub should look in, the ones it has included (setting.list shows "
                       "them), or null for Rook's own.")
    with hub._lock, hub._db:
        who = hub.auth.actor(**actor)
        if value is None:
            hub._db.execute("DELETE FROM settings WHERE key = 'plugin_repos'")
        else:
            hub._db.execute("INSERT INTO settings (key, value) VALUES ('plugin_repos', ?) "
                            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                            (json.dumps(list(dict.fromkeys(value))),))
        hub._journal("auth", who, None, {"plugin_repos": "default" if value is None else value})
    return repos(hub)


def read(url):
    """The plugins in the repository at `url`: [{name, version, description, folder}], folder "" for one
    at its top. A plugin.json that is not a manifest is left out: its author's to fix, not the searcher's."""
    work = pathlib.Path(tempfile.mkdtemp(prefix="rook-plugins-"))
    try:
        with plugins.Archive(url, plugins.download(archive_url(url), work)) as archive:
            found = []
            for name in archive.names:
                *folder, file = pathlib.PurePosixPath(name).parts
                if file != plugins.MANIFEST or not (len(folder) < 2 or (len(folder) == 2 and folder[0] == "plugins")):
                    continue
                try:
                    manifest = json.loads(archive.read(name))
                    entry = {"name": manifest["name"], "version": manifest["version"],
                             "description": manifest.get("description") or "", "folder": "/".join(folder)}
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if all(isinstance(text, str) for text in entry.values()):
                    found.append(entry)
            return found
    finally:
        shutil.rmtree(work, ignore_errors=True)


async def search(hub, args, actor):
    text = args.get("text") or ""
    if not isinstance(text, str):
        raise HubError("bad_message", "args.text must be a string.", "Give words to look for, or leave text out for every plugin.")
    with hub._lock:
        hub.auth.actor(**actor)
    urls, words = repos(hub), text.lower().split()
    answers = await asyncio.gather(*(asyncio.to_thread(read, url) for url in urls), return_exceptions=True)
    with hub._lock:
        installed = dict(tuple(row) for row in hub._db.execute("SELECT name, version FROM plugins"))
    found, failed = [], []
    for url, answer in zip(urls, answers):
        if isinstance(answer, HubError):            # one repository out of reach hides none of the others
            failed.append({"repo": url, "message": answer.message["message"]})
            continue
        if isinstance(answer, BaseException):
            raise answer
        for p in answer:
            if all(word in f"{p['name']} {p['description']}".lower() for word in words):
                found.append({"name": p["name"], "version": p["version"], "description": p["description"],
                              "installed": installed.get(p["name"]),
                              "install": {"url": url, **({"folder": p["folder"]} if p["folder"] else {})}})
    return {"plugins": sorted(found, key=lambda p: p["name"]), "repos": urls, **({"failed": failed} if failed else {})}


CAPS = {
    "plugin.search": (search, {
        "description": "Search the plugin repositories this hub knows for plugins to add: name, version, what each does, "
                       "the version installed here (null: none), and install, the args to give plugin.install.",
        "schema": {"type": "object", "additionalProperties": False, "properties": {
            "text": {"type": "string", "description": "Words, each in the plugin's name or description; leave out for "
                                                      "every plugin. The repositories are the hub setting plugin_repos."}}},
    }),
}
