"""The live band's appliances (cutover brief G4, gap 4 of docs/cutover-gaps.md), for the cutover's import
command (brief I1: deploy/cutover/import05.py), which calls run(call, live, dry_run, ids) with this
plugin's Call as the hub's system owner, after the secrets step and before the jobs step.

`live` is the folder of the read-only copy of the live hub (copy_live.py): the registry is
live/data/appliances.json (0.5's rook/core2/hub/appliance: name, plugin, delegates, host, port,
settings, added, added_by), its delegates are live worker ids named in live/data/workers.json, and the
vault's names are in live/data/vault.db (read for names only; no value is opened here).

Each live appliance of a plugin this hub has (KINDS: tv, tv-roku) becomes what appliance.add makes, without
the pairing: a device by the live name with the plugin's driver, and this plugin's `appliance` record. The
TV was paired on 0.5 and its key comes with the import, so nobody has to be at the TV:

- the key: a secret setting names a vault secret (on 0.5 `appliance.<name>.client_key`). The secrets step,
  before this one, brings every live vault entry by name, sealed under this hub's key; the device's
  config refers to it (client_key: secret:<name>), as appliance.add's does. No value is read here.
- the MAC for Wake-on-LAN (setting `mac`) goes into the device's config. MACs the TV reported while it was
  on are the tv plugin's own data: its import05.py brings them, by the device made here (`ids`).
- the route: pinned to a worker here, as appliance.add pins one added without a band. The live delegates
  are tried in their order (the first is the one that worked last): a worker here with the delegate's
  name; or, for a delegate that does not move to Rook Core (0.5's net worker `cachyrig-net` runs only
  beside the 0.5 worker: docs/hardware-proof.md), the worker of its machine, the delegate's name up to its
  last `-` (`cachyrig`). It carries the plugin's worker part (tv.drive) as any Python worker does. None
  here yet: the appliance waits, and the import says to run it again once that worker has joined.
- the device belongs to the person who added the appliance on 0.5 (its primitives act as them, D4).

`ids` gets `device:<name>` (the device's moniker; in a dry run a placeholder for the one it would make) and
`appliance:<name>` (the device's GUID, None in a dry run), so the jobs step finds the TVs the remote's
jobs name, also in a dry run, and the tv plugin's import finds the devices.

Idempotent: an appliance whose name is in the registry here already is skipped. An appliance of a plugin
this hub has no appliance plugin for (0.5's Bishop `window`) is listed and left out. A dry run reads and
counts only.
"""

import asyncio
import importlib.util
import json
import pathlib
import sqlite3

from rook_hub.errors import HubError

_spec = importlib.util.spec_from_file_location(f"{__name__}_hub", pathlib.Path(__file__).with_name("hub.py"))
appliance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(appliance)

NOT_COPIED = "<not copied>"        # copy_live.py's mark where a copy without --keys left a value out


def _json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _vault_names(live):
    path = live / "data" / "vault.db"
    if not path.exists():
        return set()
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {row[0] for row in db.execute("SELECT name FROM secrets")}
    finally:
        db.close()


def _live_jobs(live):
    """{target name: how many live jobs (not archived) call it}."""
    path = live / "data" / "records.db"
    out = {}
    if not path.exists():
        return out
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'r:job.job'").fetchone():
            for (worker,) in db.execute('SELECT worker FROM "r:job.job" WHERE archived IS NULL OR archived = 0'):
                out[worker] = out.get(worker, 0) + 1
    finally:
        db.close()
    return out


def _jobs_words(n):
    return f"{n} live job{'' if n == 1 else 's'} call{'s' if n == 1 else ''} it"


def _route(delegates, live_workers, here):
    """(the worker here the appliance is pinned to, how it was chosen) or (None, why not)."""
    names = [live_workers.get(d, {}).get("name") or d for d in delegates]
    for name in names:
        found = [w for w in here if w["name"] == name]
        if len(found) == 1:
            return found[0], f"its live delegate {name}"
    for name in names:
        machine = name.rpartition("-")[0]
        found = [w for w in here if machine and w["name"] == machine]
        if len(found) == 1:
            return found[0], f"the worker of the machine its live delegate {name} runs on ({name} stays on 0.5)"
    return None, (f"no worker here is called {' or '.join(names)}, or by the machine "
                  f"{' or '.join(sorted({n.rpartition('-')[0] for n in names if '-' in n})) or '(none)'}: run the "
                  "import again once that worker has joined")


def run(call, live, dry_run, ids):
    live = pathlib.Path(live)
    report = {"live": 0, "new": 0, "skipped": 0, "not_imported": 0, "waiting": 0}
    out = {"appliances": report, "notes": [], "appliances_listed": []}
    registry = _json(live / "data" / "appliances.json", None)
    if registry is None:
        out["notes"].append("no appliances.json in the live copy")
        return out
    live_workers = {w.get("id"): w for w in _json(live / "data" / "workers.json", []) if isinstance(w, dict)}
    vault_live = _vault_names(live)
    jobs = _live_jobs(live)
    here_records = {r["body"]["name"]: r for r in appliance._records(call)}
    workers_here = call.workers()
    for rec in sorted(registry, key=lambda r: str(r.get("name"))):
        name, plugin = rec.get("name"), rec.get("plugin")
        report["live"] += 1
        listed = {"name": name, "plugin": plugin, "jobs": jobs.get(name, 0)}
        out["appliances_listed"].append(listed)
        if name in here_records:
            body = here_records[name]["body"]
            ids[f"device:{name}"], ids[f"appliance:{name}"] = body["moniker"], body["device"]
            listed.update(device=body["moniker"], state="here already")
            report["skipped"] += 1
            continue
        kind = appliance.KINDS.get(plugin)
        if kind is None:
            listed["state"] = "not imported"
            report["not_imported"] += 1
            out["notes"].append(f"appliance {name} is a {plugin} appliance; Rook Core has no {plugin} appliance plugin "
                                f"(its kinds: {', '.join(sorted(appliance.KINDS))}), so it is left out"
                                f"{f'; {_jobs_words(jobs[name])}, and wait' if jobs.get(name) else ''}.")
            continue
        worker, how = _route(rec.get("delegates") or [], live_workers, workers_here)
        if worker is None:
            listed["state"] = "waiting"
            report["waiting"] += 1
            out["notes"].append(f"appliance {name} waits: {how}.")
            continue
        given, keys = {}, []
        for key, value in (rec.get("settings") or {}).items():
            decl = kind["settings"].get(key)
            if decl is None:
                out["notes"].append(f"appliance {name}: setting {key} has no counterpart in {plugin} here; left out.")
                continue
            if decl.get("secret"):
                if value in (None, "", NOT_COPIED):          # a copy without --keys hides the vault name
                    value = f"appliance.{name}.{key}"        # the name 0.5's appliance.add gives it
                keys.append(f"{key} {value} " + ("in the live vault (the secrets step brings it)" if value in vault_live
                                                 else "NOT in the live vault: the TV works once this hub's vault has "
                                                      "it, or after tv.pair at the TV"))
            given[key] = value
        config, shown = appliance._settings(plugin, kind["settings"], given)
        for k in ("host", "port"):
            if rec.get(k) is not None:
                config[k] = rec[k]
        listed.update(worker=worker["moniker"], worker_name=worker["name"], keys=keys, state="new")
        report["new"] += 1
        out["notes"].append(f"appliance {name} ({plugin}): pinned to {worker['name']} ({worker['moniker']}), "
                            f"{how}; {'; '.join(keys) or 'no key'}; {_jobs_words(jobs.get(name, 0))}.")
        if dry_run:
            ids[f"device:{name}"], ids[f"appliance:{name}"] = f"(the new device {name})", None
            continue
        by = str(rec.get("added_by") or "").removeprefix("person:")
        try:
            owner = call.as_caller(call.person(ids.get(f"person:{by}") or by)["guid"]) if by else call
        except HubError:
            owner = call
            out["notes"].append(f"appliance {name}: its live owner {by} is not on this hub; the hub's system owner "
                                "owns its device")
        why = f"Appliance {name} brought from the live 0.5 hub at cutover ({plugin}), pinned to {worker['moniker']}."
        device = asyncio.run(owner.call("hub", "device.add", {
            "name": name, "driver": kind["driver"], "config": config, "route": "pinned", "via": worker["guid"]},
            why))["added"]
        body = {"name": name, "plugin": plugin, "driver": kind["driver"], "carrier": kind["carrier"],
                "device": device["guid"], "moniker": device["moniker"],
                "route": {"kind": "pinned", "via": worker["guid"], "via_name": worker["name"]},
                "host": config.get("host"), "port": config.get("port"), "settings": shown,
                "added": rec.get("added"), "added_by": by or None, "onboarded_by": None,
                "from05": {"delegates": [live_workers.get(d, {}).get("name") or d for d in rec.get("delegates") or []]}}
        owner.create("appliance", name, description=f"{plugin} appliance, device {device['moniker']}", body=body)
        ids[f"device:{name}"], ids[f"appliance:{name}"] = device["moniker"], device["guid"]
        listed["device"] = device["moniker"]
    return out
