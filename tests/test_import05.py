"""The cutover import (brief I1): deploy/cutover/copy_live.py and import05.py on a made-up live hub.

Everything here is made up: a 0.5 hub's folder with a vault sealed under a made-up root key, jobs,
agents, a conversation, tokens and settings. The copy and the import run as the steward runs them,
as programs; the new hub is a scratch hub in tmp_path.
"""

import json
import os
import pathlib
import sqlite3
import stat
import subprocess
import sys

import nacl.hash
import nacl.secret
import nacl.utils
from nacl.encoding import RawEncoder

from rook_hub import Hub

REPO = pathlib.Path(__file__).resolve().parents[1]
COPY, IMPORT = REPO / "deploy" / "cutover" / "copy_live.py", REPO / "deploy" / "cutover" / "import05.py"
SECRETS = {"gh-token": ("made-up-github-value-1234567890", "GitHub, for merges"),
           "tv-key": ("made-up-tv-pairing-key", ""),
           "bot": ("made-up-bot-token-abcdefghij", "the band's bot")}
T0 = 1_790_000_000.0


def _table(db, name, columns):
    db.execute(f'CREATE TABLE "{name}" (id TEXT PRIMARY KEY, band TEXT NOT NULL DEFAULT "b", revision INTEGER '
               f'NOT NULL DEFAULT 1, created REAL NOT NULL, updated REAL NOT NULL, archived REAL, creator TEXT, '
               f'person TEXT, {", ".join(f"{c} TEXT" for c in columns)})')


def _insert(db, table, **row):
    row.setdefault("updated", row["created"])
    db.execute(f'INSERT INTO "{table}" ({", ".join(row)}) VALUES ({", ".join("?" * len(row))})',
               [json.dumps(v) if isinstance(v, (list, dict)) else v for v in row.values()])


def make_live(folder):
    """A made-up 0.5 hub's folder: hub.yaml (as JSON, which is YAML too) and data/."""
    data = folder / "data"
    (data / "keys").mkdir(parents=True)
    (folder / "hub.yaml").write_text(json.dumps({
        "users": {"bake": {"preset": "owner"}, "autumn": {"preset": "member"}},
        "agents": {"claude-web": {"grants": ["*"]}},
        "transport": {"bands": [{"psk": "made-up-band-psk"}]},
        "settings": {"telegram": {"token": "bot"}, "backup": {"target": "worker:kaiju"}}}))
    # The vault, sealed as 0.5 seals it: a data key under the root key's vault key.
    seed = nacl.utils.random(32)
    (data / "keys" / "root.key").write_text(seed.hex())
    root = nacl.secret.SecretBox(nacl.hash.blake2b(b"", key=seed, person=b"rook-vault-v1", digest_size=32,
                                                   encoder=RawEncoder))
    dek = nacl.utils.random(32)
    vault = sqlite3.connect(data / "vault.db")
    vault.executescript("CREATE TABLE secrets (name TEXT PRIMARY KEY, value BLOB NOT NULL, description TEXT NOT NULL "
                        "DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL, set_by TEXT NOT NULL);"
                        "CREATE TABLE wraps (kind TEXT PRIMARY KEY, box BLOB NOT NULL);")
    vault.execute("INSERT INTO wraps VALUES ('root', ?)", (root.encrypt(dek),))
    box = nacl.secret.SecretBox(dek)
    for name, (value, doc) in SECRETS.items():
        vault.execute("INSERT INTO secrets VALUES (?, ?, ?, ?, ?, ?)", (name, box.encrypt(value.encode()), doc, T0, T0,
                                                                         "person:bake"))
    vault.commit()
    vault.close()
    records = sqlite3.connect(data / "records.db")
    records.execute("CREATE TABLE kit_schema (type TEXT PRIMARY KEY, fields TEXT, search TEXT)")
    records.execute("INSERT INTO kit_schema VALUES ('job.job', ?, '[]')", (json.dumps({
        "trigger": {"type": "map"}, "args": {"type": "map"}, "enabled": {"type": "bool"},
        "catch_up": {"type": "bool"}}),))
    _table(records, "r:job.job", ["name", "doc", "trigger", "call", "worker", "args", "script", "run", "run_as",
                                  "persona", "enabled", "catch_up", "timeout", "notify", "retries", "vars"])
    jobs = [  # name, trigger, call, worker, args, enabled, extra
        ("every-quarter", {"every": "15m"}, "agent.chat.send", None, {"agent": "house", "text": "look"}, 1, {}),
        ("paused-daily", {"cron": "40 3 * * *"}, "job.list", "rook", {}, 0, {"timeout": "45m"}),
        ("secret-ref", {"manual": True}, "secret.list", "rook", {"token": "{{secret:gh-token}}"}, 1, {}),
        ("secret-in-text", {"manual": True}, "secret.list", "rook", {"h": "Bearer {{secret:gh-token}}"}, 1, {}),
        ("on-button", {"on": "remote.button", "filter": {"button": "ok"}}, "tv.hid.key", "office-tv", {"key": "ENTER"}, 1, {}),
        ("weekly", {"cron": "0 9 * * 1"}, "job.list", "rook", {}, 1, {}),
        ("scripted", {"cron": "30 4 * * *"}, None, None, {}, 0, {"script": "print(1)"}),
        ("not-here", {"on": "x.y"}, "remote-update.check", "rook", {}, 1, {}),
        ("remote-voice", {"on": "remote.voice"}, "remote-voice.hear", "rook", {}, 1, {}),
    ]
    for i, (name, trigger, cap, worker, args, enabled, extra) in enumerate(jobs):
        _insert(records, "r:job.job", id=f"r_job{i:013d}", created=T0 + i, person="person:bake", name=name,
                trigger=trigger, call=cap, worker=worker, args=args, enabled=enabled, run_as="creator", **extra)
    _insert(records, "r:job.job", id="r_jobarchived0000", created=T0, archived=T0 + 5, name="gone",
            trigger={"manual": True}, call="job.list", worker="rook", args={}, enabled=1)
    _table(records, "r:agent.agent", ["name", "persona", "title", "summary", "prompt", "skills", "grants", "backend",
                                      "model", "always_on", "cwd", "awake", "dreamed"])
    _insert(records, "r:agent.agent", id="r_agenthouse0000", created=T0, name="house", persona="house",
            title="House agent", summary="the house", prompt="0.5's house words", skills=["notepad"], grants=["*"],
            backend="default", model={"two": "made-up-model"}, always_on=1, cwd="/made/up/work")
    _insert(records, "r:agent.agent", id="r_agentlead00000", created=T0 + 1, name="lead", persona="lead",
            title="Lead developer", summary="leads", prompt="lead words", skills=[], grants=["task.*"],
            backend="default", model={}, always_on=0, cwd="")
    for table in ("r:agent.memory", "r:agent.note"):
        _table(records, table, ["agent", "text"])
    _insert(records, "r:agent.memory", id="r_mem1", created=T0, agent="house", text="Bake likes it short")
    _insert(records, "r:agent.memory", id="r_mem2", created=T0 + 1, agent="house", text="an old one", archived=T0 + 2)
    _insert(records, "r:agent.note", id="r_note1", created=T0, agent="lead", text="look at the build")
    records.commit()
    records.close()
    streams = sqlite3.connect(data / "stream-events.db")
    streams.executescript("CREATE TABLE streams (id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL "
                          "DEFAULT '', host TEXT NOT NULL DEFAULT '', producer TEXT NOT NULL DEFAULT '', participants "
                          "TEXT NOT NULL DEFAULT '[]', attrs TEXT NOT NULL DEFAULT '{}', types TEXT NOT NULL, input "
                          "INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, closed REAL, last_seq INTEGER NOT NULL "
                          "DEFAULT 0, input_seq INTEGER NOT NULL DEFAULT 0);"
                          "CREATE TABLE events (stream TEXT NOT NULL, seq INTEGER NOT NULL, at REAL NOT NULL, type "
                          "TEXT NOT NULL, by TEXT NOT NULL DEFAULT '', body BLOB NOT NULL, text TEXT NOT NULL DEFAULT "
                          "'', PRIMARY KEY (stream, seq)) WITHOUT ROWID;")
    sessions = {"s_bake": ("house", "person:bake", "person"), "s_web": ("house", "agent:claude-web", "agent")}
    for sid, (agent, party, kind) in sessions.items():
        streams.execute("INSERT INTO streams (id, kind, title, attrs, types, created) VALUES (?, 'session', ?, ?, '[]', ?)",
                        (sid, f"{agent} with {party}", json.dumps({"agent": agent, "party": party,
                                                                     "harness": f"harness-{sid}",
                                                                     "harness_backend": "agents-claude-code.turn"}), T0))
        events = [("input", party, {"text": f"hello from {party}"}),
                  ("turn", f"agents.{agent}", {"role": "prompt", "text": f"hello from {party}", "by": party}),
                  ("turn", f"agents.{agent}", {"role": "reply", "text": "hi", "usage": {"output_tokens": 1}}),
                  ("input", party, {"text": "second"}),
                  ("turn", f"agents.{agent}", {"role": "prompt", "text": "second", "by": party}),
                  ("turn", f"agents.{agent}", {"role": "reply", "text": "again"})]
        for seq, (type, by, body) in enumerate(events, 1):
            streams.execute("INSERT INTO events (stream, seq, at, type, by, body) VALUES (?, ?, ?, ?, ?, ?)",
                            (sid, seq, T0 + seq, type, by, json.dumps(body).encode()))
    streams.commit()
    streams.close()
    sqlite3.connect(data / "streams.db").close()
    (data / "tokens.json").write_text(json.dumps({
        "a" * 64: {"person": "person:bake", "agent": None, "label": "first owner", "created": int(T0)},
        "b" * 64: {"person": "person:bake", "agent": "agent:claude-web", "label": "claude.ai connector", "created": int(T0) + 1},
        "c" * 64: {"person": "person:bake", "agent": "agent:hermes", "label": "hermes (0.4 key 1)", "created": int(T0) + 2,
                   "rights": {"grants": ["*"]}, "by": "migrate:0.4"}}))
    (data / "settings.json").write_text(json.dumps({"agent": {"house_name": "Sojourn"},
                                                    "agents-claude-code": {"worker": "rig", "door_url": "https://old/mcp",
                                                                           "permission_mode": "bypassPermissions"},
                                                    "github": {"token": "gh-token"},
                                                    "remote-voice": {"voice_url": "https://voice"},
                                                    "remote-update": {"firmware_url": "https://firmware"}}))
    (data / "person-settings.json").write_text(json.dumps({"person:bake": {"agent": {"rookie": "voxel", "sound": True,
                                                                                     "chat_side": "left"}}}))
    (data / "passwords.json").write_text(json.dumps({"bake": {"hash": "made-up"}}))
    journal = sqlite3.connect(data / "journal.db")
    journal.execute("CREATE TABLE journal (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, person TEXT, agent TEXT)")
    journal.executemany("INSERT INTO journal (ts, person, agent) VALUES (?, ?, ?)",
                        [(T0 + 10, "person:bake", "agent:claude-web"), (T0 + 20, "person:bake", None)])
    journal.commit()
    journal.close()


def run(*args):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(REPO / "hub"), str(REPO / "protocol" / "python")]))
    got = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, env=env)
    assert got.returncode == 0, got.stdout + got.stderr
    return got.stdout


def counts(stdout):
    """{(step, kind): (live, new, here already)} from what import05.py printed."""
    out = {}
    for line in stdout.splitlines():
        parts = line.replace(",", "").split()
        if len(parts) >= 9 and parts[2] == "live":
            new_at = parts.index("new") + 1 if "new" in parts else None
            out[(parts[0], parts[1])] = (int(parts[3]), int(parts[new_at]), int(parts[parts.index("already") + 1]))
    return out


def snapshot(data):
    db = sqlite3.connect(data / "hub.db")
    try:
        return {table: db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("records", "secrets", "jobs", "tokens", "users", "plugin_settings", "stream_data")}
    finally:
        db.close()


def test_copy_hides_credentials_without_keys(tmp_path):
    make_live(tmp_path / "live")
    run(COPY, "--hub", tmp_path / "live", "--to", tmp_path / "copy")
    copy = tmp_path / "copy"
    assert not (copy / "data" / "keys" / "root.key").exists()
    config = json.loads((copy / "hub.json").read_text())
    assert config["transport"]["bands"][0]["psk"] == "<not copied>"
    assert config["settings"]["telegram"]["token"] == "<not copied>"
    assert json.loads((copy / "data" / "settings.json").read_text())["github"]["token"] == "<not copied>"
    assert not (copy / "data" / "passwords.json").exists()
    assert json.loads((copy / "data" / "has-password.json").read_text()) == ["bake"]
    assert json.loads((copy / "last-used.json").read_text()) == {
        "person:bake|": T0 + 20, "person:bake|agent:claude-web": T0 + 10, "person:bake|agent:hermes": None}
    for path in [copy, *copy.rglob("*")]:
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600), path
    # The live databases were read, not changed.
    assert sqlite3.connect(copy / "data" / "records.db").execute('SELECT COUNT(*) FROM "r:job.job"').fetchone()[0] == 10


def test_import_dry_run_then_apply_then_again(tmp_path):
    make_live(tmp_path / "live")
    run(COPY, "--hub", tmp_path / "live", "--to", tmp_path / "copy", "--keys")
    data, key, out = tmp_path / "hub", tmp_path / "vault.key", tmp_path / "out"
    hub = Hub(data, vault_key_file=key)
    bake = hub.auth.create_user("bake", "a password")["guid"]
    hub.close()
    base = [IMPORT, "--live", tmp_path / "copy", "--data", data, "--vault-key", key]

    before = snapshot(data)
    dry = run(*base)
    assert snapshot(data) == before                       # a dry run writes nothing
    seen = counts(dry)
    assert seen[("people", "people")] == (2, 1, 1)
    assert seen[("secrets", "secrets")] == (3, 3, 0)
    assert seen[("agents", "agent")] == (2, 2, 0)
    assert seen[("agents", "agent-session")] == (2, 2, 0)
    assert seen[("tokens", "tokens")] == (3, 3, 0)

    first = run(*base, "--apply", "--out", out)
    for value, _ in SECRETS.values():                     # no secret value is ever printed or reported
        assert value not in first and value not in dry
        for path in out.iterdir():
            assert value not in path.read_text()
    seen = counts(first)
    assert seen[("secrets", "secrets")] == (3, 3, 0)
    assert seen[("jobs", "jobs")] == (9, 4, 0)

    hub = Hub(data, vault_key_file=key)
    try:
        # secrets: each by name in the hub scope, sealed with this hub's key; descriptions in the report
        listed = {s["name"]: s for s in hub.vault.list({}, {"user": bake, "token": None})["secrets"]}
        assert set(listed) == set(SECRETS)
        for name, (value, _) in SECRETS.items():
            assert listed[name]["scope"] == "hub"
            assert hub.vault.reveal(listed[name]["guid"], user=bake) == value
        report = json.loads((out / "report.json").read_text())
        assert {s["name"]: s["description"] for s in report["steps"]["secrets"]["secrets_listed"]} == \
            {n: d for n, (_, d) in SECRETS.items()}
        # people: autumn made, with a password nobody knows
        assert {u["name"] for u in hub.auth.list_users()} == {"bake", "autumn"}
        # jobs
        jobs = {j["title"]: j for j in hub_jobs_list(hub, bake)}
        assert jobs["every-quarter"]["match"] == {"event": "schedule", "payload": {"schedule": "every 15m"}}
        assert jobs["every-quarter"]["call"] == {"worker": "hub", "cap": "agent.chat.send",
                                                 "args": {"agent": "house", "text": "look"}}
        assert jobs["paused-daily"]["paused"] and jobs["paused-daily"]["match"]["payload"]["schedule"].startswith("at ")
        assert jobs["secret-ref"]["call"]["args"] == {"token": "secret:gh-token"}
        assert jobs["secret-ref"]["match"]["event"] == "manual"
        assert not {"secret-in-text", "on-button", "weekly", "scripted", "not-here", "gone"} & set(jobs)
        assert jobs["remote-voice"]["match"] == {"event": "remote.voice", "payload": {}}      # live's, on the hub (G6)
        assert jobs["remote-voice"]["call"] == {"worker": "hub", "cap": "remote-voice.hear", "args": {}}
        notes = " ".join(report["steps"]["jobs"]["notes"])
        assert "worker office-tv is not on this hub yet" in notes and "inside a longer text" in notes
        assert "cron 0 9 * * 1" in notes and "runs a script" in notes and "serves no remote-update.check" in notes
        # settings: counterparts set, the rest listed
        assert Settings(hub, "agents", None).get("house_name") == "Sojourn"
        assert Settings(hub, "remote-voice", None).get("voice_url") == "https://voice"         # G6
        assert Settings(hub, "agents", bake).get("rookie") == "voxel" and Settings(hub, "agents", bake).get("sound") is True
        without = {(s["plugin"], s["key"]) for s in report["steps"]["settings"]["settings_without_counterpart"]}
        assert {("agent", "chat_side"), ("agents-claude-code", "door_url"), ("remote-update", "firmware_url"),
                ("backup", "target"), ("github", "token")} <= without
        assert ("telegram", "token") not in without and Settings(hub, "telegram", None).get("token")   # P4's bot
        # agents: the house agent keeps this hub's persona, takes 0.5's fields; lead is a record
        call = Call(hub, "agents", {"user": hub.auth.system, "token": None}, hub.auth.system, None)
        agents = {r["body"]["name"]: r for r in call.search("agent", limit=-1)}
        house = agents["house"]["body"]
        assert house["from05"] == "r_agenthouse0000" and house["model"] == {"two": "made-up-model"}
        assert "prompt" not in house and house["prompt05"] == "0.5's house words" and house["cwd"] == "/made/up/work"
        assert [m["text"] for m in house["memory05"]] == ["Bake likes it short", "an old one"]
        assert agents["lead"]["body"]["prompt"] == "lead words" and agents["lead"]["body"]["notes05"][0]["text"] == "look at the build"
        assert agents["lead"]["created_at"] == T0 + 1
        # sessions: Bake's is his conversation here, in order, resuming 0.5's harness session
        sessions = {r["body"]["party"]: r["body"] for r in call.search("agent-session", limit=-1)}
        assert sessions["person:bake"]["user"] == bake and sessions["person:bake"]["harness"] == "harness-s_bake"
        assert sessions["agent:claude-web"]["user"] is None
        got = asyncio_run(hub.call("hub", "agent.chat.read", {"agent": "house"}, "test", user=bake))["result"]
        assert [(e["seq"], e["type"], e["by"]) for e in got["events"]] == [
            (1, "input", "person:bake"), (2, "turn", "agent:house"), (3, "turn", "agent:house"),
            (4, "input", "person:bake"), (5, "turn", "agent:house"), (6, "turn", "agent:house")]
        assert [e["at"] for e in got["events"]] == [T0 + n for n in range(1, 7)]
        assert got["events"][0]["data"] == {"text": "hello from person:bake", "from": "person:bake", "channel": "site"}
        # only conversations with people are the house agent's to take up (turns, restarts, dreams)
        import importlib
        house_module = importlib.import_module(hub.plugins._modules["agents"])
        assert [r["body"]["party"] for r in house_module._sessions(call)] == ["person:bake"]
        # tokens: one per live token, for the same person, that this hub accepts
        minted = json.loads((out / "tokens.json").read_text())
        assert set(minted) == {"a" * 12, "b" * 12, "c" * 12}
        for rec in minted.values():
            assert hub.auth.verify(rec["token"], "client")["owner"] == bake
        checklist = (out / "checklist.md").read_text()
        assert "claude.ai custom connector" in checklist and "hermes" in checklist and "telegram bot" in checklist
        assert "never" in checklist                         # hermes was never used
        for name in ("tokens.json", "checklist.md", "report.json"):
            assert stat.S_IMODE((out / name).stat().st_mode) == 0o600
        assert stat.S_IMODE(out.stat().st_mode) == 0o700
    finally:
        hub.close()

    # Again: nothing new, nothing changed.
    before = snapshot(data)
    again = run(*base, "--apply", "--out", out)
    assert snapshot(data) == before
    assert all(new == 0 for _, new, _ in counts(again).values()), again

    # The live hub ran on after a rehearsal import: a run on a newer copy adds what its conversations gained.
    live = sqlite3.connect(tmp_path / "copy" / "data" / "stream-events.db")
    live.execute("INSERT INTO events (stream, seq, at, type, by, body) VALUES ('s_bake', 7, ?, 'input', "
                 "'person:bake', ?)", (T0 + 7, json.dumps({"text": "later"}).encode()))
    live.commit()
    live.close()
    later = run(*base, "--apply", "--out", out)
    assert "events added 1" in later
    hub = Hub(data, vault_key_file=key)
    try:
        got = asyncio_run(hub.call("hub", "agent.chat.read", {"agent": "house"}, "test", user=bake))["result"]
        assert (got["events"][6]["seq"], got["events"][6]["data"]["text"]) == (7, "later")
        # nothing answered it before the flip: the house agent says so at its start, as on any restart
        assert got["events"][7]["type"] == "status" and "send it again" in got["events"][7]["data"]["error"]
    finally:
        hub.close()
    before = snapshot(data)
    run(*base, "--apply", "--out", out)
    assert snapshot(data) == before


def test_without_the_root_key_secrets_are_counted_only(tmp_path):
    make_live(tmp_path / "live")
    run(COPY, "--hub", tmp_path / "live", "--to", tmp_path / "copy")
    data, key = tmp_path / "hub", tmp_path / "vault.key"
    Hub(data, vault_key_file=key).close()
    printed = run(IMPORT, "--live", tmp_path / "copy", "--data", data, "--vault-key", key, "--apply",
                  "--out", tmp_path / "out", "--only", "secrets")
    assert "no key 3" in printed and "copy_live.py --keys" in printed
    hub = Hub(data, vault_key_file=key)
    try:
        assert hub._db.execute("SELECT COUNT(*) FROM secrets").fetchone()[0] == 0
    finally:
        hub.close()


def test_import_refuses_a_hub_that_is_serving(tmp_path):
    make_live(tmp_path / "live")
    run(COPY, "--hub", tmp_path / "live", "--to", tmp_path / "copy")
    data, key = tmp_path / "hub", tmp_path / "vault.key"
    hub = Hub(data, vault_key_file=key)
    hub._take_over()                                    # what serve() holds
    try:
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(REPO / "hub"), str(REPO / "protocol" / "python")]))
        got = subprocess.run([sys.executable, str(IMPORT), "--live", str(tmp_path / "copy"), "--data", str(data),
                              "--vault-key", str(key)], capture_output=True, text=True, env=env)
        assert got.returncode != 0 and "Another hub is serving" in got.stderr
    finally:
        hub.close()


# ------------------------------------------------------------------------------------- helpers

from rook_hub import jobs as _jobs  # noqa: E402
from rook_hub.library import Call, Settings  # noqa: E402


def hub_jobs_list(hub, user):
    return _jobs.list_jobs(hub, {}, {"user": user, "token": None})["jobs"]


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)




def test_a_credential_setting_with_a_counterpart_names_a_vault_secret(tmp_path):
    """A stand-in for brief P4's telegram plugin: its token setting names a vault secret, never holds one."""
    make_live(tmp_path / "live")
    settings = json.loads((tmp_path / "live" / "data" / "settings.json").read_text())
    settings["agent"]["chat_agent"] = "house"
    (tmp_path / "live" / "data" / "settings.json").write_text(json.dumps(settings))
    config = json.loads((tmp_path / "live" / "hub.yaml").read_text())
    config["settings"]["telegram"]["token"] = "made-up-raw-bot-token-123456"     # a raw token, not a vault name
    (tmp_path / "live" / "hub.yaml").write_text(json.dumps(config))
    run(COPY, "--hub", tmp_path / "live", "--to", tmp_path / "copy", "--keys")
    plugin = tmp_path / "telegram"
    plugin.mkdir()
    (plugin / "plugin.json").write_text(json.dumps({"name": "telegram", "version": "0.0.1", "hub": {"module": "hub.py"}}))
    (plugin / "hub.py").write_text("def setup(plugin):\n    plugin.setting('token', 'the bot token: a vault name')\n"
                                   "    plugin.setting('chat_agent', 'who answers')\n")
    data, key = tmp_path / "hub", tmp_path / "vault.key"
    hub = Hub(data, vault_key_file=key)
    bake = hub.auth.create_user("bake", "a password")["guid"]
    hub.plugins.install(plugin, {"user": bake, "token": None})
    hub.close()
    printed = run(IMPORT, "--live", tmp_path / "copy", "--data", data, "--vault-key", key, "--apply",
                  "--out", tmp_path / "out", "--only", "people,secrets,settings")
    assert "made-up-raw-bot-token-123456" not in printed
    hub = Hub(data, vault_key_file=key)
    try:
        assert Settings(hub, "telegram", None).get("token") == "telegram-token"
        assert Settings(hub, "telegram", None).get("chat_agent") == "house"
        secret = next(s for s in hub.vault.list({}, {"user": bake, "token": None})["secrets"] if s["name"] == "telegram-token")
        assert hub.vault.reveal(secret["guid"], user=bake) == "made-up-raw-bot-token-123456"
        assert "made-up-raw-bot-token-123456" not in json.dumps(
            [tuple(r) for r in hub._db.execute("SELECT * FROM plugin_settings")])
    finally:
        hub.close()


def test_a_live_person_is_found_here_whatever_the_case_of_the_name(tmp_path):
    """Live hub.yaml names `bake`; the new hub's owner signed up as `Bake`. Every step finds him: his tokens,
    his own settings, his conversation with the house agent, the jobs he made (the flip's dry run, 11 Dec)."""
    make_live(tmp_path / "live")
    run(COPY, "--hub", tmp_path / "live", "--to", tmp_path / "copy", "--keys")
    data, key, out = tmp_path / "hub", tmp_path / "vault.key", tmp_path / "out"
    hub = Hub(data, vault_key_file=key)
    bake = hub.auth.create_user("Bake", "a password")["guid"]
    hub.close()
    printed = run(IMPORT, "--live", tmp_path / "copy", "--data", data, "--vault-key", key, "--apply", "--out", out)
    seen = counts(printed)
    assert seen[("people", "people")] == (2, 1, 1)                     # bake is Bake; autumn is made
    assert seen[("tokens", "tokens")] == (3, 3, 0)
    assert "person:bake is not on this hub" not in printed and "that person is not on this hub" not in printed
    hub = Hub(data, vault_key_file=key)
    try:
        assert sorted(u["name"] for u in hub.auth.list_users()) == ["Bake", "autumn"]
        for rec in json.loads((out / "tokens.json").read_text()).values():
            assert hub.auth.verify(rec["token"], "client")["owner"] == bake
        assert Settings(hub, "agents", bake).get("rookie") == "voxel"
        call = Call(hub, "agents", {"user": hub.auth.system, "token": None}, hub.auth.system, None)
        sessions = {r["body"]["party"]: r["body"] for r in call.search("agent-session", limit=-1)}
        assert sessions["person:bake"]["user"] == bake                 # his conversation, not history
        imported = {"every-quarter", "paused-daily", "secret-ref", "remote-voice"}
        owners = {j["owner"] for j in hub_jobs_list(hub, bake) if j["title"] in imported}
        assert owners == {hub.auth.get_user(bake)["moniker"]}           # the jobs he made are his
    finally:
        hub.close()
