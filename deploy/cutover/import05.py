#!/usr/bin/env python3
"""Import the live 0.5 hub into a Rook Core hub at cutover (brief I1; the one entry command for P1, P2, P3).

Two commands, run by the steward:

1. On the live hub's machine, a read-only copy of its data (copy_live.py beside this file):

       sudo python3 copy_live.py --hub /var/lib/rook05 --to /tmp/rook-live-copy --keys

2. On the new hub's machine, with the new hub STOPPED, from the checkout the new hub runs:

       PYTHONPATH=protocol/python:hub python3 deploy/cutover/import05.py \\
           --live /tmp/rook-live-copy --data ~/.rook/hub --vault-key ~/.rook/vault.key \\
           [--apply --out ~/rook-cutover] [--only people,secrets,...]

   Without --apply it is a dry run: it writes nothing and says, per type, how many the live hub has,
   how many would be new and how many are here already. With --apply it writes them, and puts what
   only the steward may read in --out (made owner-only): tokens.json (the new tokens), checklist.md
   (where each must be replaced), report.json (every count and note, secret descriptions included,
   never a secret's value). Running it again changes nothing that is already here: every step finds
   what an earlier run made and skips it.

Steps, in this order (--only takes these names):

    people     users of the live hub.yaml, matched by name; one missing here is made with a password
               nobody knows (sign-ins cannot be copied: an owner sets it on the Auth page)
    secrets    every vault entry, by name, in the hub scope, sealed again with this hub's vault key; a
               value that is already here unchanged is skipped. Needs the copy made with --keys.
    settings   plugin settings and per-person settings that have a counterpart here; the rest listed
    <plugins>  every loaded plugin whose installed folder has import05.py, in the order tasks, knowledge,
               agents, huddle, whiteboard, then the rest by name: run(call, live, dry_run, ids), the
               plugin's own code writing its own record types (K2). `ids` is shared by all of them:
               live record id -> new GUID; the appliance plugin adds device:<name> -> the TV's moniker
               (brief G4), which the jobs step reads.
    jobs       every job that is not archived: trigger, call, arguments; a disabled job is paused
    tokens     the list of every live token and agent identity, and with --apply one new token per
               live token, minted for the same person

Secret values are never printed, logged or written anywhere but the new hub's vault.
"""

import argparse
import base64
import contextlib
import importlib.util
import json
import os
import pathlib
import re
import secrets as _secrets
import sqlite3
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[2]
for _path in (REPO / "hub", REPO / "protocol" / "python"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from rook_hub import Hub, caps as hub_caps, config as hub_config, jobs as hub_jobs  # noqa: E402
from rook_hub.errors import HubError  # noqa: E402
from rook_hub.library import Call, Settings  # noqa: E402

CORE_STEPS = ("people", "secrets", "settings", "jobs", "tokens")
PLUGIN_ORDER = ("tasks", "knowledge", "agents", "huddle", "whiteboard")
NOT_COPIED = "<not copied>"        # copy_live.py's mark for a credential a test copy leaves out
SECRETISH = re.compile(r"(token|key|psk|password|secret)", re.I)
LONE_REF = re.compile(r"\s*\{\{\s*secret:\s*([A-Za-z0-9][A-Za-z0-9._-]{0,63})\s*\}\}\s*")
ANY_REF = re.compile(r"\{\{\s*secret:")


# ------------------------------------------------------------------------------ the live copy

class Live:
    """The folder copy_live.py made, read-only."""

    def __init__(self, folder):
        self.path = pathlib.Path(folder)
        self.data = self.path / "data"
        if not (self.data / "records.db").exists():
            raise SystemExit(f"import05: {self.path} is not a copy of a live hub (no data/records.db); "
                             "make one with copy_live.py.")
        self.config = self.json("hub.json", {}, top=True)

    def json(self, name, default, top=False):
        path = (self.path if top else self.data) / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    def db(self, name):
        db = sqlite3.connect(f"file:{self.data / name}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db

    def records(self, type):
        """Every record of a kit type ("job.job"), with list, map and json fields decoded."""
        db = self.db("records.db")
        try:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (f"r:{type}",)).fetchone():
                return []
            row = db.execute("SELECT fields FROM kit_schema WHERE type = ?", (type,)).fetchone()
            fields = json.loads(row["fields"]) if row else {}
            out = []
            for r in db.execute(f'SELECT * FROM "r:{type}" ORDER BY created'):
                rec = dict(r)
                for name, spec in fields.items():
                    kind = spec.get("type") if isinstance(spec, dict) else None
                    if rec.get(name) is not None and kind in ("list", "map", "json"):
                        rec[name] = json.loads(rec[name])
                    elif rec.get(name) is not None and kind == "bool":
                        rec[name] = rec[name] not in (0, "0", False, "false")
                out.append(rec)
            return out
        finally:
            db.close()


# --------------------------------------------------------------------------------- helpers

@contextlib.contextmanager
def at(hub, when):
    """Make what is written now carry the live time `when` (created_at, a stream entry's time)."""
    if not when:
        yield
        return
    clock = hub.clock
    hub.clock = lambda: when
    try:
        yield
    finally:
        hub.clock = clock


def person_name(who):
    """"person:Bake" or "Bake" -> "bake" (casefolded, as users() keys them); None for anything else."""
    if not isinstance(who, str) or not who:
        return None
    return who.removeprefix("person:").casefold() if ":" not in who.removeprefix("person:") else None


def users(hub):
    """casefolded name -> GUID of every user that is a person: a live name finds its user here whatever
    its case (live `bake`, this hub `Bake`), as the people step matches them."""
    return {u["name"].casefold(): u["guid"] for u in hub.auth.list_users()}


def first_person(hub):
    """The longest-standing person on this hub: what a live job no person made runs as."""
    with hub._lock:
        row = hub._db.execute("SELECT guid FROM users WHERE system = 0 AND revoked_at IS NULL "
                              "ORDER BY created_at LIMIT 1").fetchone()
    return row["guid"] if row else hub.auth.system


def worker_named(hub, name):
    """The moniker of the one worker or device here called `name` (moniker, GUID or name); None if none
    or several."""
    with hub._lock:
        rows = hub._db.execute("SELECT moniker FROM workers WHERE guid = ? OR moniker = ? OR name = ? "
                               "UNION SELECT moniker FROM devices WHERE guid = ? OR moniker = ? OR name = ?",
                               (name,) * 6).fetchall()
    return rows[0]["moniker"] if len(rows) == 1 else None


def hub_caps_here(hub):
    return set(hub_caps.CAPS) | set(hub.plugins.caps)


def count(live, new=0, skipped=0):
    return {"live": live, "new": new, "skipped": skipped}


# ----------------------------------------------------------------------------------- people

def step_people(live, hub, apply, out, ids):
    report, notes = count(0), []
    keyed = users(hub)
    for name, spec in sorted((live.config.get("users") or {}).items()):
        report["live"] += 1
        guid = keyed.get(name.casefold())
        if guid:
            report["skipped"] += 1
        else:
            report["new"] += 1
            if apply:
                guid = hub.auth.create_user(name, _secrets.token_urlsafe(32))["guid"]
            notes.append(f"person {name} is not on this hub: {'made' if apply else 'would be made'} with no "
                         "password anyone knows; an owner sets one on the Auth page (sign-ins are not copied).")
        if guid:
            ids[f"person:{name}"] = guid
        preset = (spec or {}).get("preset")
        if preset and preset != "owner":
            notes.append(f"person {name} has preset {preset} on the live hub; Rook Core has no presets "
                         "(every user may do what a user may do).")
    return {"people": report, "notes": notes}


# ---------------------------------------------------------------------------------- secrets

def live_values(live):
    """name -> value, opened with the live hub's root key as its vault opens them; None without the key."""
    key = live.data / "keys" / "root.key"
    if not key.exists():
        return None
    import nacl.hash
    import nacl.secret
    from nacl.encoding import RawEncoder
    seed = bytes.fromhex(key.read_text(encoding="ascii").strip())
    root = nacl.secret.SecretBox(nacl.hash.blake2b(b"", key=seed, person=b"rook-vault-v1", digest_size=32,
                                                   encoder=RawEncoder))
    db = live.db("vault.db")
    try:
        wrap = db.execute("SELECT box FROM wraps WHERE kind = 'root'").fetchone()
        if wrap is None:
            return {}
        box = nacl.secret.SecretBox(root.decrypt(wrap["box"]))
        return {r["name"]: box.decrypt(r["value"]).decode("utf-8") for r in db.execute("SELECT name, value FROM secrets")}
    finally:
        db.close()


def step_secrets(live, hub, apply, out, ids):
    report, notes, listed = dict(count(0), no_key=0), [], []
    if not (live.data / "vault.db").exists():
        return {"secrets": report, "notes": ["the live copy has no vault.db"]}
    db = live.db("vault.db")
    try:
        rows = [dict(r) for r in db.execute("SELECT name, description, created, updated, set_by FROM secrets ORDER BY name")]
    finally:
        db.close()
    values = live_values(live)
    if values is None:
        notes.append("the live copy has no data/keys/root.key, so no value can be opened: names counted only. "
                     "Copy again with copy_live.py --keys to import them.")
    elif hub.vault.state != "open":
        raise SystemExit(f"import05: this hub's vault is {hub.vault.state}: give --vault-key the hub's own key file.")
    with hub._lock:
        here = {r["name"]: r["hash"] for r in hub._db.execute("SELECT name, hash FROM secrets WHERE kind = 'hub'")}
    actor = {"user": first_person(hub), "token": None}
    for row in rows:
        report["live"] += 1
        listed.append({k: row[k] for k in ("name", "description", "created", "updated", "set_by")})
        if values is None:
            report["skipped" if row["name"] in here else "no_key"] += 1
            continue
        value = values[row["name"]]
        if row["name"] in here and here[row["name"]] == hub.vault.keyed_hash(value):
            report["skipped"] += 1
            continue
        report["new"] += 1
        if apply:
            hub.vault.create({"scope": "hub", "name": row["name"], "value": value}, actor, replace=True)
    if any(r["description"] for r in rows):
        notes.append("Rook Core's vault has no description field: each secret's live description is in "
                     "report.json (secrets_listed), not in the vault.")
    return {"secrets": report, "notes": notes, "secrets_listed": listed}


# --------------------------------------------------------------------------------- settings

# Live plugin settings with a counterpart here under another name: (live plugin, key) -> [(plugin, key)].
# Any other live setting whose plugin and name a loaded plugin here declares goes to that one.
SETTING_MAP = {
    ("agent", "house_name"): [("agents", "house_name")],
    ("agent", "dock"): [("agents", "dock")],
    ("agent", "backend"): [("agents", "backend")],
    ("agent", "sound"): [("agents", "sound")],
    ("agent", "rookie"): [("agents", "rookie")],
    ("agent", "rookie_theme"): [("agents", "rookie_theme")],
    ("agents-claude-code", "worker"): [("agents", "worker")],
    ("agent", "chat_agent"): [("telegram", "chat_agent"), ("discord", "chat_agent")],    # brief P4: one per bot
}
# The engine's own settings in 0.5 are the engine worker's config here (agents-claude-code's worker_config).
ENGINE_CONFIG = ("claude", "allowed_tools", "permission_mode", "model", "model_three", "mcp_config", "isolate",
                 "tools", "endpoint", "endpoint_key")
LEFT_OUT = {("agents-claude-code", "door_url"): "it names the live hub's door; here the engine uses the door of the "
                                                "hub it links to"}


def _vault_raw(hub, apply, name, value):
    """Keep a credential a live setting held as its value in the vault, as hub secret `name`."""
    with hub._lock:
        held = hub._db.execute("SELECT hash FROM secrets WHERE kind = 'hub' AND name = ?", (name,)).fetchone()
    if apply and (held is None or held["hash"] != hub.vault.keyed_hash(value)):
        hub.vault.create({"scope": "hub", "name": name, "value": value}, {"user": first_person(hub), "token": None},
                         replace=True)


def _live_settings(live):
    """[(where, plugin, key, value)]: where "hub" or "person:<name>", from settings.json, hub.yaml's
    settings: (settings.json wins, as on the live hub) and person-settings.json."""
    hub_wide = {}
    for source in (live.config.get("settings") or {}, live.json("settings.json", {})):
        for plugin, values in source.items():
            if isinstance(values, dict):
                hub_wide.setdefault(plugin, {}).update(values)
    out = [("hub", p, k, v) for p, values in sorted(hub_wide.items()) for k, v in sorted(values.items())]
    for who, plugins in sorted(live.json("person-settings.json", {}).items()):
        for plugin, values in sorted((plugins or {}).items()):
            out += [(who, plugin, k, v) for k, v in sorted((values or {}).items())]
    return out


def step_settings(live, hub, apply, out, ids):
    report, notes, none_here = dict(count(0), no_counterpart=0, waiting=0), [], []
    people = users(hub)
    vault_names = set()
    if (live.data / "vault.db").exists():
        db = live.db("vault.db")
        vault_names = {r[0] for r in db.execute("SELECT name FROM secrets")}
        db.close()
    engine = {}
    for where, plugin, key, value in _live_settings(live):
        report["live"] += 1
        if plugin == "agents-claude-code" and key in ENGINE_CONFIG:
            engine[key] = value
            continue
        raw = SECRETISH.search(key) and isinstance(value, str) and value and value != NOT_COPIED \
            and value not in vault_names        # a credential held as the value, not a vault name
        vaulted = f"{plugin}-{key}".replace("_", "-")
        targets = SETTING_MAP.get((plugin, key)) or [(plugin, key)]
        targets = [(p, k) for p, k in targets
                   if p in hub.plugins.declared and k in hub.plugins.declared_settings(p)]
        if not targets:
            why = LEFT_OUT.get((plugin, key), "no plugin here has this setting")
            if raw:
                why += f"; it holds a credential, so it is kept in the vault as hub secret {vaulted}"
                _vault_raw(hub, apply, vaulted, value)
            elif SECRETISH.search(key) and value in vault_names:
                why += f"; its value names vault secret {value}, which the secrets step imports"
            elif value == NOT_COPIED:
                why += "; a credential this copy left out (copy_live.py --keys copies it)"
            none_here.append({"where": where, "plugin": plugin, "key": key, "why": why})
            report["no_counterpart"] += 1
            continue
        if value == NOT_COPIED:
            notes.append(f"setting {plugin}.{key}: a credential this copy left out (copy_live.py --keys copies it).")
            report["waiting"] += 1
            continue
        if raw:          # the setting here names the secret (as 0.5's did), never holds it (brief P4)
            _vault_raw(hub, apply, vaulted, value)
            notes.append(f"setting {plugin}.{key} held a credential: it is hub secret {vaulted} now, and the "
                         "setting names it.")
            value = vaulted
        if (plugin, key) == ("agents-claude-code", "worker"):
            moniker = worker_named(hub, value)
            if moniker is None:
                notes.append(f"the engine worker {value} is not on this hub yet, so agents.worker is not set: run "
                             "the settings step again once it has joined.")
                report["waiting"] += 1
                continue
            value = moniker
        for new_plugin, new_key in targets:
            declared = hub.plugins.declared_settings(new_plugin)
            if declared[new_key]["where"] == "hub":
                user = None
            else:
                user = people.get(person_name(where) or "")
                if user is None:
                    notes.append(f"setting {plugin}.{key} of {where}: that person is not on this hub.")
                    report["waiting"] += 1
                    continue
            settings = Settings(hub, new_plugin, user)
            if settings.chosen(new_key) and settings.get(new_key) == value:
                report["skipped"] += 1
                continue
            report["new"] += 1
            if apply:
                settings.set(new_key, value)
    if engine:
        named = (dict(_live_settings_map(live)).get(("agents-claude-code", "worker")))
        moniker = worker_named(hub, named) if named else None
        if moniker is None:
            notes.append(f"the engine's settings ({', '.join(sorted(engine))}) belong in the config of the engine "
                         f"worker {named or '(none named)'}, which is not on this hub yet: run the settings step "
                         "again once it has joined.")
            report["waiting"] += len(engine)
        else:
            guid = hub.get_worker(moniker)["guid"]
            current = hub_config._values(hub, guid)
            for k, v in list(engine.items()):          # a credential: in the vault, the config refers to it
                if SECRETISH.search(k) and isinstance(v, str) and v and v != NOT_COPIED:
                    if v not in vault_names:
                        _vault_raw(hub, apply, f"agents-claude-code-{k}".replace("_", "-"), v)
                        v = f"agents-claude-code-{k}".replace("_", "-")
                    engine[k] = f"secret:{v}"
            changes = {k: v for k, v in engine.items() if current.get(k) != v}
            report["skipped"] += len(engine) - len(changes)
            report["new"] += len(changes)
            if apply and changes:
                hub_config.set_values(hub, {"worker": moniker, "set": changes}, {"user": first_person(hub), "token": None})
    for item in none_here:
        notes.append(f"setting {item['plugin']}.{item['key']} ({item['where']}) has no counterpart: {item['why']}.")
    return {"settings": report, "notes": notes, "settings_without_counterpart": none_here}


def _live_settings_map(live):
    return [((p, k), v) for where, p, k, v in _live_settings(live) if where == "hub"]


# ------------------------------------------------------------------------------------- jobs

_CRON_DAILY = re.compile(r"(\d{1,2}) (\d{1,2}) \* \* \*\Z")
_CRON_EVERY = re.compile(r"\*/(\d{1,2}) \* \* \* \*\Z")
_EVERY = re.compile(r"(\d+)\s*(s|m|h|d)?\Z")


def live_timezone(live):
    tz = (live.json("settings.json", {}).get("job") or {}).get("timezone") \
        or ((live.config.get("settings") or {}).get("job") or {}).get("timezone") or "UTC"
    return tz


def _at_local(hour, minute, tz):
    """HH:MM in the live jobs' time zone, as HH:MM on this hub's own clock (its "at" schedules), today."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo(tz)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    local = datetime.fromtimestamp(today.timestamp(), timezone.utc).astimezone()
    return f"at {local.hour:02d}:{local.minute:02d}"


def job_match(trigger, tz):
    """(event, payload) for a live trigger, or (None, why not)."""
    if not isinstance(trigger, dict):
        return None, "its trigger is not a map"
    if "on" in trigger:
        flt = trigger.get("filter") or {}
        if any("." in str(k) or isinstance(v, (list, dict)) for k, v in flt.items()):
            return None, "its filter uses a dotted key or a list, which a payload match here cannot say"
        if any(ch in str(trigger["on"]) for ch in "*?["):
            return None, f"it fires on the pattern {trigger['on']}, and a match here is one event name"
        return trigger["on"], dict(flt)
    if "every" in trigger:
        m = _EVERY.match(str(trigger["every"]).strip())
        if m:
            n, unit = int(m.group(1)), m.group(2) or "s"
            minutes = {"s": n / 60, "m": n, "h": n * 60, "d": n * 1440}[unit]
            if minutes >= 1 and minutes == int(minutes):
                return "schedule", {"schedule": f"every {int(minutes)}m"}
        return None, f"every {trigger['every']} is not a whole number of minutes"
    if "cron" in trigger:
        spec = " ".join(str(trigger["cron"]).split())
        m = _CRON_EVERY.match(spec)
        if m and 60 % int(m.group(1)) == 0:
            return "schedule", {"schedule": f"every {int(m.group(1))}m"}
        m = _CRON_DAILY.match(spec)
        if m and int(m.group(2)) < 24 and int(m.group(1)) < 60:
            return "schedule", {"schedule": _at_local(int(m.group(2)), int(m.group(1)), tz)}
        return None, f"cron {spec} is neither once a day nor every N minutes, the schedules a hub here keeps"
    if "manual" in trigger:
        return "manual", {}          # an event nobody emits: the job runs when someone calls job.run
    return None, "its trigger is none of on, every, cron, manual"


def job_args(args):
    """The live call's args with each lone {{secret:NAME}} as secret:NAME; None if one sits inside text."""
    bad = []

    def put(value):
        if isinstance(value, str):
            m = LONE_REF.fullmatch(value)
            if m:
                return f"secret:{m.group(1)}"
            if ANY_REF.search(value):
                bad.append(value)
            return value
        if isinstance(value, dict):
            return {k: put(v) for k, v in value.items()}
        if isinstance(value, list):
            return [put(v) for v in value]
        return value
    out = put(args or {})
    return None if bad else out


def step_jobs(live, hub, apply, out, ids):
    report, notes, archived, waiting = dict(count(0), not_imported=0), [], 0, {}
    tz = live_timezone(live)
    with hub._lock:
        have = {r["title"] for r in hub._db.execute("SELECT title FROM jobs")}
    people, served = users(hub), hub_caps_here(hub)
    for job in live.records("job.job"):
        if job.get("archived"):
            archived += 1
            continue
        report["live"] += 1
        name = job["name"]
        if name in have:
            report["skipped"] += 1
            continue
        why = None
        event, payload = job_match(job.get("trigger"), tz)
        if event is None:
            why = payload
        elif job.get("script") or job.get("run") or not job.get("call"):
            why = "it runs a script, not one cap call; Rook Core jobs make one call (J1, J6)"
        args = job_args(job.get("args"))
        if why is None and args is None:
            why = "a {{secret:...}} sits inside a longer text in its arguments; here a reference is a whole value"
        worker = None
        if why is None:
            live_worker = job.get("worker")
            if live_worker in ("rook", "hub") and job["call"] not in served:
                why = (f"{job['call']} ran on the live hub itself, and this hub serves no {job['call']} yet: "
                       "run the jobs step again once a plugin here serves it")
            elif live_worker in ("rook", "hub") or (not live_worker and job["call"] in served):
                worker = "hub"
            elif live_worker:
                # A TV the appliance step brought (or, in a dry run, would bring) is a device by its live name.
                worker = worker_named(hub, live_worker) or ids.get(f"device:{live_worker}")
                if worker is None:
                    why = (f"worker {live_worker} is not on this hub yet (or several have that name): "
                           "run the jobs step again once it has joined")
            else:
                serving = [w["moniker"] for w in hub.list_workers()
                           if job["call"] in [c.get("name") for c in w["caps"] if isinstance(c, dict)]]
                if len(serving) == 1:
                    worker = serving[0]
                else:
                    why = (f"it names no worker, and {len(serving)} workers here serve {job['call']}: "
                           "run the jobs step again once one has joined")
        if why:
            waiting.setdefault(why, []).append(name)
            report["not_imported"] += 1
            continue
        owner = people.get(person_name(job.get("person")) or "") or first_person(hub)
        dropped = [f"{k} {job[k]}" for k in ("timeout", "retries", "notify", "vars") if job.get(k)]
        if job.get("catch_up"):
            dropped.append("catch_up")
        if job.get("run_as") == "persona":
            dropped.append(f"runs as persona {job.get('persona')} (here it runs as its owner)")
        if dropped:
            notes.append(f"job {name}: not carried: {'; '.join(dropped)}.")
        if job.get("trigger", {}).get("cron") and payload.get("schedule", "").startswith("at ") and tz != "local":
            notes.append(f"job {name}: cron {job['trigger']['cron']} ({tz}) is {payload['schedule']} on this hub's "
                         "clock today; a daylight-saving change moves it by an hour.")
        report["new"] += 1
        if apply:
            spec = {"title": name, "description": job.get("doc") or "",
                    "match": {"event": event, "payload": payload},
                    "call": {"worker": worker, "cap": job["call"], "args": args}}
            actor = {"user": owner, "token": None}
            with at(hub, job.get("created")):
                made = hub_jobs.create(hub, spec, actor)
            if job.get("enabled") is False:
                hub_jobs.pause(hub, {"job": made["job"]["guid"]}, actor)
            ids[job["id"]] = made["job"]["guid"]
    for why, names in waiting.items():
        notes.append(f"{len(names)} job{'s' if len(names) > 1 else ''} not imported ({', '.join(names)}): {why}.")
    if archived:
        notes.append(f"{archived} archived live jobs were left out (archived is deleted on 0.5).")
    return {"jobs": report, "notes": notes, "jobs_not_imported": waiting}


# ----------------------------------------------------------------------------------- tokens

WHERE = [   # (label or agent matches, where its replacement goes): the steward's checklist
    (re.compile(r"claude\.ai connector", re.I), "the claude.ai custom connector (claude.ai > Settings > Connectors): "
                                               "new URL = the new hub's /mcp, the new token as its bearer"),
    (re.compile(r"claude web", re.I), "an older claude.ai connector or Claude web client"),
    (re.compile(r"claude[ -]?code", re.I), "Claude Code's MCP config on the machine that uses it "
                                           "(claude mcp add --transport http rook <url> --header 'Authorization: Bearer <token>')"),
    (re.compile(r"first owner", re.I), "the owner's own token (owner.token, the rook CLI and any script that reads it)"),
]


def where_used(rec):
    text = f"{rec.get('label') or ''} {rec.get('agent') or ''}"
    for pattern, where in WHERE:
        if pattern.search(text):
            return where
    agent = (rec.get("agent") or "").partition(":")[2]
    return f"the MCP client config of {agent or 'its program'} (the program or machine called {agent})"


def live_tokens(live):
    """Every live token and agent identity: [{id, person, agent, label, created, by, grants, last_used}]."""
    stored, last = live.json("tokens.json", {}), live.json("last-used.json", {}, top=True)
    configured = live.config.get("agents") or {}
    out = []
    for digest, rec in sorted(stored.items(), key=lambda kv: kv[1].get("created") or 0):
        agent = (rec.get("agent") or "").partition(":")[2]
        grants = (rec.get("rights") or {}).get("grants") or (configured.get(agent) or {}).get("grants")
        out.append({"id": digest[:12], "person": rec.get("person"), "agent": rec.get("agent"),
                    "label": rec.get("label") or "", "created": rec.get("created"), "by": rec.get("by"),
                    "grants": grants if agent else "the person's own rights",
                    "last_used": last.get(f"{rec.get('person') or ''}|{rec.get('agent') or ''}")})
    return out


def _when(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)) if t else "never (since the journal began)"


def step_tokens(live, hub, apply, out, ids):
    report, notes = count(0), []
    listed = live_tokens(live)
    runs = [r["name"] for r in live.records("agent.agent") if not r.get("archived")]
    minted_path = out / "tokens.json" if out else None
    minted = json.loads(minted_path.read_text(encoding="utf-8")) if minted_path and minted_path.exists() else {}
    with hub._lock:
        alive = {r["guid"] for r in hub._db.execute("SELECT guid FROM tokens WHERE revoked_at IS NULL")}
    people = users(hub)
    for rec in listed:
        report["live"] += 1
        held = minted.get(rec["id"])
        if held and held["guid"] in alive:
            report["skipped"] += 1
            continue
        owner = people.get(person_name(rec["person"]) or "")
        if owner is None:
            notes.append(f"token {rec['id']} ({rec['label']}): its person {rec['person']} is not on this hub; "
                         "run the people step first.")
            continue
        report["new"] += 1
        if apply:
            jwt = hub.auth.mint("agent", user=owner)
            claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "=="))
            with hub._lock:
                moniker = hub._db.execute("SELECT moniker FROM tokens WHERE guid = ?", (claims["jti"],)).fetchone()[0]
            minted[rec["id"]] = {"guid": claims["jti"], "moniker": moniker, "person": rec["person"],
                                 "agent": rec["agent"], "label": rec["label"], "token": jwt}
            _write_private(minted_path, json.dumps(minted, indent=1))
    notes.append("Rook Core tokens carry no grants: each new token may do what its person may (T5, F8); the "
                 "live grants are listed for the record.")
    if apply and out:
        _write_private(out / "checklist.md", checklist(listed, minted, runs, live))
    return {"tokens": report, "notes": notes, "tokens_listed": listed, "hub_run_agents": runs}


def checklist(listed, minted, runs, live):
    lines = ["# Where each live token must be replaced", "",
             "One new token per live token, minted for the same person, is in tokens.json beside this file "
             "(by the live token's id). Put it where the live one is, with the new hub's door URL, then tick it.",
             "Never used (no journal entry under that identity) means it can most likely be left unreplaced.", ""]
    for rec in listed:
        new = minted.get(rec["id"], {})
        lines.append(f"- [ ] {rec['label'] or '(no label)'}: live token {rec['id']}, {rec['agent'] or 'the person'} "
                     f"for {rec['person']}; last used {_when(rec['last_used'])}; new token {new.get('moniker', '(not minted)')}. "
                     f"Replace in: {where_used(rec)}.")
    settings = (live.config.get("settings") or {})
    lines += ["", "## Not tokens, but they point at the live hub", ""]
    for plugin in ("telegram", "discord"):
        if (settings.get(plugin) or {}).get("token"):
            lines.append(f"- [ ] The {plugin} bot: its token is in the new hub's vault and {plugin}.token names it. "
                         "Stop the live hub's poller (or the live hub) BEFORE starting the new hub after the import: "
                         "the new poller starts as soon as the hub does, and two pollers on one bot token steal "
                         "each other's updates.")
    lines.append("- [ ] Workers keep their own keys: they move with the switch (deploy/move/approve_moved.py), "
                 "no token to replace.")
    if runs:
        lines.append(f"- [ ] Hub-run agents ({', '.join(runs)}) get a door token for each turn on Rook Core; "
                     "nothing to replace.")
    return "\n".join(lines) + "\n"


def _write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".part")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------------- plugins

def plugin_steps(hub):
    """[(plugin name, its import05 module path)] in PLUGIN_ORDER, then the rest by name."""
    found = {}
    for name in sorted(hub.plugins.loaded):
        folder = getattr(hub.plugins.declared.get(name), "folder", None)      # the installed copy
        if folder is not None and (pathlib.Path(folder) / "import05.py").is_file():
            found[name] = pathlib.Path(folder) / "import05.py"
    return [(n, found[n]) for n in PLUGIN_ORDER if n in found] + \
           [(n, p) for n, p in found.items() if n not in PLUGIN_ORDER]


def run_plugin(hub, name, path, live, apply, ids):
    spec = importlib.util.spec_from_file_location(f"rook_import05_{name.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    call = Call(hub, name, {"user": hub.auth.system, "token": None}, hub.auth.system, None)
    return module.run(call, live.path, not apply, ids)


# -------------------------------------------------------------------------------------- main

STEPS = {"people": step_people, "secrets": step_secrets, "settings": step_settings, "jobs": step_jobs,
         "tokens": step_tokens}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="import05.py", description="Import the live 0.5 hub into this hub.")
    parser.add_argument("--live", required=True, help="the folder copy_live.py made")
    parser.add_argument("--data", required=True, help="this hub's data directory (the hub must be stopped)")
    parser.add_argument("--vault-key", required=True, help="this hub's vault key file")
    parser.add_argument("--apply", action="store_true", help="write; without it, a dry run that only counts")
    parser.add_argument("--out", help="with --apply: a folder only the steward reads, for tokens.json, "
                                      "checklist.md and report.json")
    parser.add_argument("--only", help="comma-separated steps: people, secrets, settings, jobs, tokens, or a "
                                       "plugin's name")
    args = parser.parse_args(argv)
    if args.apply and not args.out:
        parser.error("--apply needs --out: the new tokens and the report go there")
    live = Live(args.live)
    out = pathlib.Path(args.out).expanduser() if args.out else None
    if out:
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(out, 0o700)
    try:
        hub = Hub(args.data, vault_key_file=args.vault_key)
    except HubError as e:
        sys.exit(f"import05: {e.message['message']} {e.message['next']}")
    try:
        try:
            hub._take_over()          # no hub may serve this data while it is written (or counted)
        except HubError as e:
            sys.exit(f"import05: {e.message['message']} {e.message['next']}")
        only = set(args.only.split(",")) if args.only else None
        plugins = plugin_steps(hub)
        order = ["people", "secrets", "settings"] + [n for n, _ in plugins] + ["jobs", "tokens"]
        unknown = (only or set()) - set(order)
        if unknown:
            sys.exit(f"import05: no step {', '.join(sorted(unknown))}; the steps are {', '.join(order)}.")
        ids, report = {}, {"at": time.time(), "live": str(live.path), "apply": args.apply, "steps": {}}
        paths = dict(plugins)
        print(f"{'Importing' if args.apply else 'Dry run (nothing is written)'}: {live.path} into {hub.state_dir}")
        for name in order:
            if only and name not in only:
                continue
            got = STEPS[name](live, hub, args.apply, out, ids) if name in STEPS else \
                run_plugin(hub, name, paths[name], live, args.apply, ids)
            report["steps"][name] = got
            for kind, counts in got.items():
                if isinstance(counts, dict) and "live" in counts:
                    extra = "".join(f", {k.replace('_', ' ')} {v}" for k, v in counts.items()
                                    if k not in ("live", "new", "skipped"))
                    print(f"  {name:10} {kind:28} live {counts['live']:>6}  "
                          f"{'new' if args.apply else 'would be new'} {counts.get('new', 0):>6}  "
                          f"here already {counts.get('skipped', 0):>6}{extra}")
            for note in got.get("notes", []):
                print(f"  {'':10} - {note}")
        if out:
            _write_private(out / ("report.json" if args.apply else "dry-run.json"), json.dumps(report, indent=1))
            print(f"Report: {out / ('report.json' if args.apply else 'dry-run.json')}"
                  + (f"; new tokens: {out / 'tokens.json'}; checklist: {out / 'checklist.md'}"
                     if args.apply and (not only or "tokens" in only) else ""))
    finally:
        hub.close()


if __name__ == "__main__":
    main()
