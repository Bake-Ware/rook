"""Attention on Rook Core (cutover brief G2, gap 2 of docs/cutover-gaps.md): the live band's `attention`
plugin as a built-in, with live's caps and arguments, its skill, its job and its importer.

Everything runs on a real hub in this process, or (the import) as the steward runs I1's entry command,
as a program. Callers are a person (Alice, acting directly) and an agent at the door (a token of hers).
The live copy here is made up: the live hub's tables, with invented rows.

1. attention.create, get, update, archive, list, search, as live answers them; creator and person name
   who wrote it; the events live emitted, without the record (live's type was private); what is refused.
2. The skill: agent.skill attention reads it, the house agent's persona lists it, it never names
   approvals, and the job it tells the house agent to make is the live job, accepted by job.create.
3. The import (I1's deploy/cutover/import05.py): live's attention records with their ids, and live's
   attention job, dry run, apply, and a second run that changes nothing.
"""

import asyncio
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys

import pytest

from rook_hub import Hub

REPO = pathlib.Path(__file__).resolve().parents[1]
IMPORT = REPO / "deploy" / "cutover" / "import05.py"
T0 = 1_790_000_000.0
# The live job's words, as origin/live rook/plugins/attention/plugin.yaml 0.5.1 has them.
LIVE_TEXT = ("Attention pass: follow your attention skill (agent.skill attention). Look at what has arrived for the "
             "people you look after since your last pass, curate what matters into attention records, and reach "
             "them only if something can't wait.")
FIELDS = ["id", "revision", "created", "updated", "archived", "creator", "person", "summary", "source", "whose",
          "due", "told"]


class Rig:
    def __init__(self, tmp_path):
        self.hub = Hub(tmp_path / "hub")
        self.alice = self.hub.auth.create_user("Alice", "a password")["guid"]
        self.agent = self.hub.auth.mint("agent", user=self.alice)
        self.events = []
        emit = self.hub.events.emit

        def record(name, payload, **kw):
            self.events.append((name, payload))
            return emit(name, payload, **kw)
        self.hub.events.emit = record

    async def call(self, cap, args, as_agent=False):
        who = {"token": self.agent} if as_agent else {"user": self.alice}
        reply = await self.hub.call("hub", cap, args, "a test of attention", **who)
        if reply["type"] == "error":
            raise AssertionError(reply)
        return reply["result"]

    async def fails(self, cap, args):
        reply = await self.hub.call("hub", cap, args, "a test of what is refused", user=self.alice)
        assert reply["type"] == "error", reply
        return reply["code"]


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path)
    yield rig
    rig.hub.close()


def test_the_caps_answer_as_live(rig):
    async def go():
        moniker = rig.hub._db.execute("SELECT moniker FROM tokens WHERE purpose = 'agent'").fetchone()[0]
        a = await rig.call("attention.create", {"summary": "The school office wants the permission slip back by "
                                                           "Friday: sign it and send it with Sam.",
                                                "source": "phone: Gmail, the school office", "whose": "person:Alice",
                                                "due": T0}, as_agent=True)
        assert list(a) == FIELDS
        assert re.fullmatch(r"r_[0-9a-f]{16}", a["id"]) and a["revision"] == 1 and a["archived"] is None
        assert a["creator"] == f"agent:{moniker}" and a["person"] == "person:Alice"    # an agent, for Alice
        b = await rig.call("attention.create", {"summary": "The card bill looks twice last month's.",
                                                "source": "phone: the bank"})
        assert b["creator"] == "person:Alice" and b["person"] is None             # Alice herself
        assert b["whose"] is None and b["due"] is None and b["told"] is None

        assert await rig.call("attention.get", {"id": a["id"]}) == a
        told = await rig.call("attention.update", {"id": a["id"], "revision": 1, "told": T0 + 60})
        assert told["told"] == T0 + 60 and told["revision"] == 2 and told["summary"] == a["summary"]
        assert await rig.fails("attention.update", {"id": a["id"], "revision": 1, "told": T0}) == "conflict"
        more = await rig.call("attention.update", {"id": a["id"], "summary": "Permission slip: signed copy due "
                                                                             "Friday."})
        assert more["revision"] == 3 and more["told"] == T0 + 60                  # no revision: no check, as live

        listed = await rig.call("attention.list", {})
        assert [r["id"] for r in listed] == [a["id"], b["id"]]                    # -updated
        assert [r["id"] for r in await rig.call("attention.list", {"order": "created"})] == [a["id"], b["id"]]
        assert [r["id"] for r in await rig.call("attention.list", {"where": {"whose": "person:Alice"}})] == [a["id"]]
        assert [r["id"] for r in await rig.call("attention.list", {"limit": 1, "offset": 1})] == [b["id"]]
        assert [r["id"] for r in await rig.call("attention.search", {"query": "school SLIP"})] == [a["id"]]
        assert [r["id"] for r in await rig.call("attention.search", {"query": "bank"})] == [b["id"]]
        assert await rig.call("attention.search", {"query": "school bank"}) == []

        gone = await rig.call("attention.archive", {"id": b["id"]})
        assert gone["archived"] is not None and gone["revision"] == 2
        assert [r["id"] for r in await rig.call("attention.list", {})] == [a["id"]]
        assert [r["id"] for r in await rig.call("attention.list", {"archived": True})] == [b["id"]]
        assert await rig.call("attention.search", {"query": "bank"}) == []
        back = await rig.call("attention.archive", {"id": b["id"], "restore": True})
        assert back["archived"] is None and back["revision"] == 3

        seen = [(n, p) for n, p in rig.events if n.startswith("attention.")]
        assert [n for n, _ in seen] == ["attention.attention.created", "attention.attention.created",
                                        "attention.attention.updated", "attention.attention.updated",
                                        "attention.attention.archived", "attention.attention.updated"]
        assert all(set(p) == {"id", "revision", "by"} for _, p in seen)           # private on live: no record

        for cap, args, code in (("attention.create", {"source": "no summary"}, "bad_args"),
                                ("attention.create", {"summary": 5}, "bad_args"),
                                ("attention.create", {"summary": "x", "due": "Friday"}, "bad_args"),
                                ("attention.create", {"summary": "x", "colour": "red"}, "bad_args"),
                                ("attention.update", {"id": a["id"], "summary": None}, "bad_args"),
                                ("attention.get", {"id": "r_0000000000000000"}, "not_found"),
                                ("attention.list", {"where": {"colour": "red"}}, "bad_args"),
                                ("attention.list", {"order": "colour"}, "bad_args"),
                                ("attention.search", {"query": "  "}, "bad_args")):
            got = await rig.fails(cap, args)
            assert got in (code, "bad_message"), (cap, args, got)      # bad_message: the hub's schema check
        assert len(await rig.call("attention.list", {})) == 2                     # nothing refused was written
    asyncio.run(go())


def test_the_skill_and_its_job(rig):
    async def go():
        skill = await rig.call("agent.skill", {"name": "attention"})
        assert skill["description"].startswith("Look over everything trying to get the person's attention")
        assert "approval" not in skill["text"]                    # approvals are gone by rule (brief G2)
        assert "notepad" not in skill["text"] and "reach-the-user" not in skill["text"]   # not on Core
        for cap in ("notification.list", "sms.list", "attention.create", "attention.update", "attention.archive",
                    "attention.list", "job.create"):
            assert f"`{cap}`" in skill["text"]
        assert rig.hub.plugins.skills()["attention"][0] == "attention"     # declared by this plugin

        # The job the skill tells the house agent to make: live's, accepted by job.create.
        part = skill["text"].split("## Turning it on", 1)[1]
        match = json.loads(re.search(r"`match`: `(\{.*?\})`", part, re.S).group(1))
        call = json.loads(re.sub(r"\s*\n\s*", " ", re.search(r"`call`: `(\{.*?\}\})`", part, re.S).group(1)))
        assert match == {"event": "schedule", "payload": {"schedule": "every 15m"}}
        assert call == {"worker": "hub", "cap": "agent.chat.send", "args": {"agent": "house", "text": LIVE_TEXT}}
        made = await rig.call("job.create", {"title": "attention", "match": match, "call": call})
        assert made["warnings"] == []
        job = next(j for j in (await rig.call("job.list", {}))["jobs"] if j["title"] == "attention")
        assert job["match"] == match and job["call"] == call and not job["paused"]
    asyncio.run(go())


# ------------------------------------------------------------------------------- the import

def make_live(folder):
    """A made-up 0.5 hub's data: the attention records and the attention job, as live's kit keeps them."""
    data = folder / "data"
    data.mkdir(parents=True)
    db = sqlite3.connect(data / "records.db")
    db.execute("CREATE TABLE kit_schema (type TEXT PRIMARY KEY, fields TEXT, search TEXT)")
    db.execute("INSERT INTO kit_schema VALUES ('job.job', ?, '[]')", (json.dumps({
        "trigger": {"type": "map"}, "args": {"type": "map"}, "enabled": {"type": "bool"}}),))
    db.execute('CREATE TABLE "r:job.job" (id TEXT PRIMARY KEY, band TEXT, revision INTEGER, created REAL, '
               'updated REAL, archived REAL, creator TEXT, person TEXT, name TEXT, doc TEXT, trigger TEXT, call TEXT, '
               'worker TEXT, args TEXT, run_as TEXT, persona TEXT, enabled INTEGER)')
    db.execute('INSERT INTO "r:job.job" VALUES (?, ?, 1, ?, ?, NULL, ?, NULL, ?, ?, ?, ?, NULL, ?, ?, ?, 1)',
               ("r_jobattention000", "b", T0, T0, "plugin:attention", "attention",
                "Every 15 minutes the house agent looks over what is trying to reach the person and curates it "
                "(its attention skill).", json.dumps({"every": "15m"}), "agent.chat.send",
                json.dumps({"agent": "house", "text": LIVE_TEXT}), "persona", "house"))
    db.execute('CREATE TABLE "r:attention.attention" (id TEXT PRIMARY KEY, band TEXT NOT NULL, revision INTEGER '
               'NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, archived REAL, creator TEXT, person TEXT, '
               'summary TEXT, source TEXT, whose TEXT, due REAL, told REAL)')
    rows = [("r_att000000000001", 3, T0, T0 + 50, None, "agent:house", None, "A made-up parcel waits at the depot.",
             "phone: a made-up courier", "person:bake", T0 + 86400, T0 + 40),
            ("r_att000000000002", 1, T0 + 1, T0 + 1, None, "agent:house", None, "A made-up renewal is due.", None,
             None, None, None),
            ("r_att000000000003", 2, T0 + 2, T0 + 9, T0 + 9, "agent:house", None, "A made-up thing, handled.",
             "phone: made up", "person:bake", None, None)]
    for row in rows:
        db.execute('INSERT INTO "r:attention.attention" VALUES (?, \'b\', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', row)
    db.commit()
    db.close()
    return rows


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
            new_at = parts.index("new") + 1
            out[(parts[0], parts[1])] = (int(parts[3]), int(parts[new_at]), int(parts[parts.index("already") + 1]))
    return out


def test_the_import_brings_the_records_and_the_job(tmp_path):
    rows = make_live(tmp_path / "live")
    data, key = tmp_path / "hub", tmp_path / "vault.key"
    hub = Hub(data, vault_key_file=key)
    bake = hub.auth.create_user("bake", "a password")["guid"]
    hub.close()
    base = [IMPORT, "--live", tmp_path / "live", "--data", data, "--vault-key", key, "--only", "attention,jobs"]

    assert counts(run(*base))[("attention", "attention.attention")] == (3, 3, 0)          # a dry run
    first = counts(run(*base, "--apply", "--out", tmp_path / "out"))
    assert first[("attention", "attention.attention")] == (3, 3, 0)
    assert first[("jobs", "jobs")] == (1, 1, 0)                   # agent.chat.send is served here: it comes over
    again = counts(run(*base, "--apply", "--out", tmp_path / "out"))
    assert again[("attention", "attention.attention")] == (3, 0, 3)
    assert again[("jobs", "jobs")] == (1, 0, 1)

    hub = Hub(data, vault_key_file=key)
    try:
        async def go():
            async def call(cap, args):
                reply = await hub.call("hub", cap, args, "a test of the attention import", user=bake)
                assert reply["type"] != "error", reply
                return reply["result"]
            open_ = await call("attention.list", {"order": "created"})
            assert [r["id"] for r in open_] == ["r_att000000000001", "r_att000000000002"]
            first = rows[0]
            assert open_[0] == dict(zip(FIELDS, first[:4] + (None,) + first[5:]))   # as live gave it
            assert [r["id"] for r in await call("attention.list", {"archived": True})] == ["r_att000000000003"]
            changed = await call("attention.update", {"id": "r_att000000000002", "revision": 1, "told": T0 + 99})
            assert changed["revision"] == 2                       # live's revision goes on from where it was
            job = next(j for j in (await call("job.list", {}))["jobs"] if j["title"] == "attention")
            assert job["match"] == {"event": "schedule", "payload": {"schedule": "every 15m"}}
            assert job["call"] == {"worker": "hub", "cap": "agent.chat.send",
                                   "args": {"agent": "house", "text": LIVE_TEXT}}
            assert job["owner"] == hub.auth._user(bake)["moniker"] and not job["paused"]   # runs as its owner
        asyncio.run(go())
    finally:
        hub.close()
