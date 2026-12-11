#!/usr/bin/env python3
"""Make a read-only copy of the live 0.5 hub's data for the cutover importers (brief I1).

Run it ON the live hub's machine, as root (its data is owner-only), with the system's python3:

    sudo python3 copy_live.py --hub /var/lib/rook05 --to /tmp/rook-live-copy [--keys] [--owner ubuntu]

Nothing in the live hub is changed: every database is opened read-only (file:...?mode=ro) and copied
with SQLite's online backup, so a hub that is serving goes on serving and the copy is consistent;
plain files are copied byte for byte. The copy is a folder readable by --owner only (mode 0700/0600):

    hub.json              the live hub's hub.yaml, read with PyYAML as the live hub reads it (users,
                          agents, plugin settings). Without --keys every value under a key named like a
                          token, key, psk, password or secret is "<not copied>", here and in the data
                          files below, so a copy made for testing holds no credential.
    data/records.db       every plugin record (tasks, knowledge, jobs, agents, notes, memories, ...)
    data/streams.db       streams, and data/stream-events.db their events (agent sessions, huddles)
    data/vault.db         secrets: names and descriptions in plain, values sealed
    data/*.json           tokens.json (hashes only), settings.json, person-settings.json, enrolled.json,
                          pages.json, appliances.json (the appliances: names, delegates, hosts, settings,
                          a pairing key by vault name only), workers.json; data/plugins/tv/macs.json, the
                          MACs the TVs reported while on (brief G4)
    data/keys/root.key    ONLY with --keys: what opens vault.db. The steward copies it at cutover; a test
                          copy never has it, and the importer then reports secrets by name only.
    last-used.json        per (person, agent): the time of the newest journal entry, read from the live
                          journal by its (agent, seq) index, so the 400 MB journal is not copied.
    copied.json           what was copied, when, and from where.

Standard library and PyYAML (the live machine's python3 has both, and no sqlite3 command). It reads the journal one
indexed lookup per token, and copies the rest file by file, to stay gentle on a small machine.
"""

import argparse
import json
import os
import pathlib
import pwd
import re
import shutil
import sqlite3
import sys
import time

DATABASES = ("records.db", "streams.db", "stream-events.db", "vault.db")
FILES = ("tokens.json", "settings.json", "person-settings.json", "enrolled.json", "pages.json",
         "appliances.json", "workers.json", "passwords.json", "plugins/tv/macs.json")
SECRETISH = re.compile(r"(token|key|psk|password|secret)", re.I)
HIDDEN = "<not copied>"


def backup(src, dst):
    """A consistent copy of the database at `src`, opened read-only, written to `dst`."""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target, pages=256, sleep=0.01)
        finally:
            target.close()
    finally:
        source.close()


def hide(value, key=""):
    """`value` with every leaf under a secret-sounding key replaced (a test copy holds no credential)."""
    if isinstance(value, dict):
        return {k: hide(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [hide(v, key) for v in value]
    if SECRETISH.search(str(key)) and value not in (None, "", [], {}):
        return HIDDEN
    return value


def last_used(journal, tokens):
    """{"person|agent": newest journal time} for every (person, agent) a token stands for."""
    pairs = sorted({(rec.get("person") or "", rec.get("agent") or "") for rec in tokens.values()})
    out = {}
    if not journal.exists():
        return out
    db = sqlite3.connect(f"file:{journal}?mode=ro", uri=True, timeout=30)
    try:
        for person, agent in pairs:
            if agent:
                row = db.execute("SELECT ts FROM journal WHERE agent = ? AND person IS ? ORDER BY seq DESC LIMIT 1",
                                 (agent, person or None)).fetchone()
            else:     # a person's own token: their newest entry with no agent
                row = db.execute("SELECT ts FROM journal WHERE person = ? AND agent IS NULL ORDER BY seq DESC "
                                 "LIMIT 1", (person,)).fetchone()
            out[f"{person}|{agent}"] = row[0] if row else None
    finally:
        db.close()
    return out


def main():
    parser = argparse.ArgumentParser(description="Copy the live hub's data, read-only, for the cutover import.")
    parser.add_argument("--hub", default="/var/lib/rook05", help="the live hub's folder: hub.yaml and data/")
    parser.add_argument("--to", required=True, help="a new folder for the copy")
    parser.add_argument("--keys", action="store_true",
                        help="also copy data/keys/root.key and hub.yaml's credentials (the steward, at cutover)")
    parser.add_argument("--owner", default=os.environ.get("SUDO_USER"),
                        help="the user the copy is given to (default: whoever ran sudo)")
    args = parser.parse_args()
    hub, to = pathlib.Path(args.hub), pathlib.Path(args.to)
    data = hub / "data"
    if to.exists():
        sys.exit(f"copy_live: {to} exists; give a new folder.")
    (to / "data" / "keys").mkdir(parents=True, mode=0o700)
    os.chmod(to, 0o700)
    os.chmod(to / "data", 0o700)
    copied = {"from": str(hub), "at": time.time(), "keys": args.keys, "databases": {}, "files": []}
    for name in DATABASES:
        if (data / name).exists():
            backup(data / name, to / "data" / name)
            copied["databases"][name] = (to / "data" / name).stat().st_size
    for name in FILES:
        if not (data / name).exists():
            continue
        if name == "passwords.json":
            continue      # sign-ins are not copied (brief I1); only who has one is kept, below
        text = (data / name).read_text(encoding="utf-8")
        if not args.keys and name != "tokens.json":       # tokens.json holds hashes only
            text = json.dumps(hide(json.loads(text)), indent=1)
        (to / "data" / name).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        (to / "data" / name).write_text(text, encoding="utf-8")
        copied["files"].append(name)
    if (data / "passwords.json").exists():
        people = json.loads((data / "passwords.json").read_text(encoding="utf-8"))
        (to / "data" / "has-password.json").write_text(json.dumps(sorted(people)), encoding="utf-8")
        copied["files"].append("has-password.json")
    text = (hub / "hub.yaml").read_text(encoding="utf-8")
    try:
        import yaml  # the live hub reads hub.yaml with PyYAML too; the live machine's python3 has it
        config = yaml.safe_load(text) or {}
    except ImportError:
        config = json.loads(text)       # without PyYAML only a hub.yaml written as JSON (also YAML) is read
    (to / "hub.json").write_text(json.dumps(config if args.keys else hide(config), indent=1), encoding="utf-8")
    if args.keys:
        shutil.copyfile(data / "keys" / "root.key", to / "data" / "keys" / "root.key")
    tokens = json.loads((data / "tokens.json").read_text(encoding="utf-8")) if (data / "tokens.json").exists() else {}
    (to / "last-used.json").write_text(json.dumps(last_used(data / "journal.db", tokens), indent=1), encoding="utf-8")
    (to / "copied.json").write_text(json.dumps(copied, indent=1), encoding="utf-8")
    owner = pwd.getpwnam(args.owner) if args.owner else None
    for folder, folders, files in os.walk(to):
        for name in folders + files:
            path = os.path.join(folder, name)
            os.chmod(path, 0o700 if os.path.isdir(path) else 0o600)
            if owner:
                os.chown(path, owner.pw_uid, owner.pw_gid)
    if owner:
        os.chown(to, owner.pw_uid, owner.pw_gid)
    print(f"Copied {len(copied['databases'])} databases and {len(copied['files'])} files to {to}"
          f"{' with the vault key' if args.keys else ' (no keys, credentials hidden)'}.")


if __name__ == "__main__":
    main()
