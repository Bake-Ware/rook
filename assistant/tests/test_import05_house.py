"""The cutover import (brief I1) on a hub with the Rook Assistant: core's tests/test_import05.py, with the house
agent's and remote voice's parts. The hub's first start here installs the assistant (assistant/tests/conftest.py)
before import05.py runs as a program, so it finds their importers (import05.py beside their hub code) and their
settings, as on a hub where the assistant was installed from its folders: the agents plugin's agents and
sessions with the conversation, the jobs that call agent.chat.send and remote-voice.hear, and their settings."""

import json
import sqlite3
import stat

from rook_hub import Hub
from rook_hub.library import Call, Settings
from test_import05 import COPY, IMPORT, SECRETS, T0, asyncio_run, counts, hub_jobs_list, make_live, run, snapshot


def test_import_dry_run_then_apply_then_again_with_the_house_agent(tmp_path):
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
