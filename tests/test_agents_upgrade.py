"""A hub that still has the house agent's plugins, upgraded to a core without them.

The house agent, Rookie, attention, speech and remote-voice left core for the Rookie repo
(github.com/Bake-Ware/rookie), whose plugins a hub gets with plugin.install. A hub made by the core before that
has them installed as built-ins: the old agents plugin, which declared agent.skill, and agent-runs 0.1.0, which
did not. Started with today's core, nothing of theirs is touched (install_defaults only adds and updates core's
own), agent-runs 0.2.0, which declares agent.skill, is refused while the old agents holds that cap, and so the
old agent-runs and every other plugin load as before, agent.skill still answering. Once a newer agents without
agent.skill is installed and the hub restarted, agent-runs 0.2.0 goes in and serves it, and the agents plugin's
data folder is as it was.

The Rookie repo's plugins are not here, so stand-ins of the same names take their place: the old agents plugin
(0.7.1, serving agent.skill, agent.chat.send and agent.list, with a skill of its own), its newer copy (0.8.0, the
same without agent.skill), and attention, speech and remote-voice, one cap each."""

import asyncio
import json
import shutil

import rook_hub.plugins
from rook_hub import Hub
from rook_hub.plugins import DEFAULTS

ROOKIE = ("agents", "attention", "speech", "remote-voice")

STAND_IN = '''
OLD = {old}


def setup(plugin):
    plugin.skill("stand-in", "skills/stand-in.md")

    def chat_send(call, args):
        return {{"agent": args.get("agent"), "text": "heard: " + args.get("text", "")}}

    def agent_list(call, args):
        return {{"agents": [{{"name": "house"}}]}}

    def skill(call, args):
        return {{"name": args.get("name"), "text": "the old agents plugin's agent.skill"}}

    plugin.cap("agent.chat.send", "A message to an agent.", {{"type": "object"}})(chat_send)
    plugin.cap("agent.list", "The agents.", {{"type": "object"}})(agent_list)
    if OLD:                     # 0.7.1 served agent.skill; 0.8.0 leaves it to core's agent-runs
        plugin.cap("agent.skill", "A skill's playbook by name.", {{"type": "object"}})(skill)
'''


def stand_in(folder, name, version, hub_py, files=None):
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text(json.dumps({"name": name, "version": version, "hub": {"module": "hub.py"}}))
    (folder / "hub.py").write_text(hub_py)
    for file, text in (files or {}).items():
        (folder / file).parent.mkdir(parents=True, exist_ok=True)
        (folder / file).write_text(text)
    return folder


def agents(folder, old):
    return stand_in(folder, "agents", "0.7.1" if old else "0.8.0", STAND_IN.format(old=old),
                    {"skills/stand-in.md": "---\ndescription: A stand-in's skill.\n---\nFollow the stand-in.\n"})


def old_core(to):
    """Core's defaults as the core before the split shipped them, for what matters here: agent-runs 0.1.0,
    which does not declare agent.skill, and the house agent's four among them, agents 0.7.1 declaring it."""
    shutil.copytree(DEFAULTS, to, ignore=shutil.ignore_patterns("__pycache__"))
    runs = to / "agent-runs"
    (runs / "plugin.json").write_text(json.dumps(dict(json.loads((runs / "plugin.json").read_text()), version="0.1.0")))
    with open(runs / "hub.py", "a") as f:
        f.write('\nCAPS.pop("agent.skill")       # 0.1.0 had none: the agents plugin served it\n')
    agents(to / "agents", old=True)
    for name in ROOKIE[1:]:
        stand_in(to / name, name, "0.1.0",
                 f'def setup(plugin):\n    plugin.cap("{name}.status", "A stand-in.", {{"type": "object"}})'
                 f'(lambda call, args: {{"ok": True}})\n')
    return to


def test_a_hub_with_the_old_agents_plugin_upgrades_without_losing_a_plugin(tmp_path, monkeypatch, caplog):
    asyncio.run(upgrade(tmp_path, monkeypatch, caplog))


async def upgrade(tmp_path, monkeypatch, caplog):
    data = tmp_path / "hub"

    # The hub as the core before the split made it: the house agent's plugins among core's defaults.
    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", old_core(tmp_path / "old-defaults"))
    hub = Hub(data, vault_key=bytes(32))
    alice = hub.auth.create_user("Alice", "a password", first=True)["guid"]
    before = {p["name"]: p["version"] for p in hub.plugins.list()}
    assert before["agents"] == "0.7.1" and before["agent-runs"] == "0.1.0" and set(ROOKIE) <= set(before)
    assert hub.plugins.caps["agent.skill"][0] == "agents"
    (data / "plugin-data" / "agents").mkdir(parents=True, exist_ok=True)
    (data / "plugin-data" / "agents" / "kept.txt").write_text("the house agent's own data")
    hub.close()

    # 1. Today's core (the hub's code updated), started: every plugin installed still loads; agent-runs 0.2.0
    #    is refused while the old agents holds agent.skill, so 0.1.0 stays, and agent.skill still answers.
    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", DEFAULTS)
    with caplog.at_level("ERROR"):
        hub = Hub(data, vault_key=bytes(32))
    listed = {p["name"]: p["version"] for p in hub.plugins.list()}
    assert set(listed) == set(before) and hub.plugins.loaded == set(listed)          # nothing lost, all loaded
    assert listed["agent-runs"] == "0.1.0" and listed["agents"] == "0.7.1"
    assert all(listed[n] == before[n] for n in ROOKIE)                                   # theirs untouched
    assert "Plugin agent-runs 0.2.0 was not installed: Cap agent.skill is already served by plugin agents." in caplog.text
    assert hub.plugins.caps["agent.skill"][0] == "agents" and hub.plugins.caps["agent.start"][0] == "agent-runs"
    for cap, args in (("agent.skill", {"name": "stand-in"}), ("agent.runs", {}), ("agent.chat.send", {"text": "hi"}),
                      ("speech.status", {}), ("attention.status", {}), ("remote-voice.status", {})):
        reply = await hub.call("hub", cap, args, "the upgrade test", user=alice)
        assert reply["type"] == "result", (cap, reply)
    hub.close()

    # 2. The newer agents installed (plugin.install, as from a Rookie checkout), then a restart: it no longer
    #    declares agent.skill, so agent-runs 0.2.0 goes in and serves it.
    hub = Hub(data, vault_key=bytes(32))
    reply = await hub.call("hub", "plugin.install", {"path": str(agents(tmp_path / "rookie" / "agents", old=False))},
                           "the upgrade test", user=alice)
    assert reply["type"] == "result", reply
    assert "agent.skill" not in hub.plugins.caps                 # until the restart
    hub.close()
    hub = Hub(data, vault_key=bytes(32))
    listed = {p["name"]: p["version"] for p in hub.plugins.list()}
    assert listed["agent-runs"] == "0.2.0" and listed["agents"] == "0.8.0" and hub.plugins.loaded == set(listed)
    assert hub.plugins.caps["agent.skill"][0] == "agent-runs" and hub.plugins.caps["agent.chat.send"][0] == "agents"
    reply = await hub.call("hub", "agent.skill", {"name": "stand-in"}, "the upgrade test", user=alice)
    assert reply["type"] == "result" and reply["result"]["text"] == "Follow the stand-in.", reply
    assert (data / "plugin-data" / "agents" / "kept.txt").read_text() == "the house agent's own data"
    hub.close()
