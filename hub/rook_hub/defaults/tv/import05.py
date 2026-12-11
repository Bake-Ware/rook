"""MACs the live band's TVs reported while they were on (cutover brief G4), for the cutover's import command
(brief I1: deploy/cutover/import05.py), which calls run(call, live, dry_run, ids) with this plugin's Call as
the hub's system owner, after the appliance plugin's import.

On 0.5 the tv plugin kept them in its data folder, live/data/plugins/tv/macs.json, by the TV's name (copied
by copy_live.py). Here they are this plugin's data too, <plugin data>/macs.json, by the TV's device GUID
(hub.py's _Learned), and every call sends them with the TV's own `mac`, so tv.power.on can wake a TV that
is off. The appliance plugin's import put each TV it brought in `ids` (`appliance:<name>`: the device
GUID, None in a dry run). A TV it did not bring keeps its learned MACs in the live copy and is named.

Idempotent: MACs already kept for that device are skipped. A dry run reads and counts only.
"""

import json
import pathlib


def run(call, live, dry_run, ids):
    report = {"live": 0, "new": 0, "skipped": 0, "waiting": 0}
    out = {"learned-macs": report, "notes": []}
    path = pathlib.Path(live) / "data" / "plugins" / "tv" / "macs.json"
    try:
        learned = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["notes"].append("no plugins/tv/macs.json in the live copy: no MACs were learned there (or the copy "
                            "was made by a copy_live.py before brief G4)")
        return out
    mine = call.data / "macs.json"
    try:
        known = json.loads(mine.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    changed = False
    for name, macs in sorted(learned.items()):
        if not isinstance(macs, list) or not macs:
            continue
        report["live"] += 1
        if f"appliance:{name}" not in ids:
            report["waiting"] += 1
            out["notes"].append(f"{name}'s learned MACs wait: the appliance import did not bring a TV called {name}.")
            continue
        guid = ids[f"appliance:{name}"]
        if guid is not None and known.get(guid) == macs:
            report["skipped"] += 1
            continue
        report["new"] += 1
        if not dry_run:
            known[guid] = macs
            changed = True
    if changed:
        mine.write_text(json.dumps(known, indent=1), encoding="utf-8")
    return out
