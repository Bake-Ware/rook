"""The Rook Assistant's plugins as a hub gets them (assistant/README.md).

1. Each plugin's version and a SHA-256 of its files, as core records its built-ins (tests/test_default_plugins.py,
   whose checks these are): a plugin whose files change gets a newer version, so `plugin.install` over an older
   copy is seen as the update it is. The history before the assistant left core is core's, kept here.
2. The upgrade (assistant/README.md, "Upgrading a hub that has the house agent"): a hub made by the core before
   this split has the old agents plugin, which declares agent.skill, and agent-runs 0.1.0, which does not. Started
   with today's core, nothing of the assistant is touched (install_defaults only adds and updates core's own),
   agent-runs 0.2.0, which declares agent.skill, is refused while the old agents holds that cap, and so the old
   agent-runs and every other plugin load as before, agent.skill still answering. Once the assistant's agents
   is installed from its folder and the hub restarted, agent-runs 0.2.0 goes in and serves agent.skill, and the
   house agent's records and data folder are as they were."""

import asyncio
import json
import pathlib
import shutil
import subprocess

import pytest

import rook_hub.plugins
from rook_hub import Hub
from rook_hub.plugins import DEFAULTS, older
from test_default_plugins import not_kept, unversioned_changes

PLUGINS = pathlib.Path(__file__).resolve().parents[1] / "plugins"
ASSISTANT = ("agents", "attention", "speech", "remote-voice")

# Every version of every assistant plugin, oldest first, as test_default_plugins.RECORDED keeps core's: a
# line here never changes once merged; a plugin whose files change gets a newer version and a new line.
RECORDED = {
    "agents": {"0.1.0": "a848c4503bd9e67f25b9bfb9c58de5851dc5ad36e1a3bd49af3b7de3041d72a4",
               "0.2.0": "909084182684abe95242f81f66aa119ea74810d347693557fe2e96a23234e76a",
               "0.3.0": "a21cae8e3453a4b38a9242f235c14df7ea3a1750ac779aee0bf7fd6de374fa68",
               "0.4.0": "ba113ee293f5b629cf888c673a9a96cb217841b75a9d7b1bee0106ae68527618",    # memory (MEM5)
               "0.5.0": "b162812e1d3a8d05545d7ce41bc0629cea66ae28d30ae5719a6a0c8b7871b996",    # the dock's read let go of on pagehide (HA7)
               "0.6.0": "054d95158063f1b1cb7748a9c5e15c063b82c79dc123e8863e53e609b55fe130",    # the chat is a phone's whole screen; [[open: app]] (AP1)
               "0.6.1": "3c6304ec5676565f422aef981aac0cfca6825c4c3612d5b892ae63228c8c9cbe",   # the chat open or closed is decided once it has loaded (AP6)
               "0.6.2": "6a4a3b128aad07bf008ea8ef894e609cf1bd12f776bd171d25775b673ba0b66a",   # [[open: phone]], a phone's settings (AP9)
               "0.6.3": "fd7bf7036abda5d8a16f8e93a1734d06e272348f6bc857d09a6298bcc4d75919",    # dockHooks.reply, for the mic's spoken replies (V1)
               "0.6.4": "f2879b66a10982867f5e851916e8d2e5ea181e0db73f0f904ad0ad96999ddd9d",   # import05.py: 0.5's agents at cutover; history sessions left alone (I1)
               "0.6.5": "5b7bbb4461397ebe3fc0965a3011c0c66aaf0c783deed84a9cc6051f3854ce57",   # agent.skill reads a knowledge page of kind skill (cutover P2)
               "0.7.0": "0cb90b75c86d454e9315a6862fa0acd401c718f8fb3288ff3c671b0a1b276a05",   # the turn as it happens: progress, working, agent.chat.tail; deltas go once the reply lands (S3)
               "0.7.1": "c9a0d3cc7e3ab64cad9bbfb7efc37f9b28eafb54a957d4a6862d68d0d0ee6380",   # import05.py finds a live person whatever the case of the name (fix/import-person-case)
               "0.8.0": "1f9ff2225b9c8cc22e560a760c2c757d712e96b752cc685d97592f6fa901f990"},   # out of core into assistant/; agent.skill is agent-runs' now
    "attention": {"0.1.0": "0b7ce70da25384634f396e454787a13631dcebb86cdec05208b000dd8c7ca101"},   # what wants the person's attention, from the live band (cutover G2)
    "remote-voice": {"0.1.0": "5439719c45d25d468d85532b86409167d3f5801727870f6f4f0f4d3a51dca35b"},   # a remote's voice heard and answered on its screen: live's remote-voice.hear (cutover G6)
    "speech": {"0.1.0": "d6d51352d71f1a7cd7205f7e78796b796fc028d26cfff11417343a1303b2aa0b",   # voice: stt, tts, voices, the dock's mic (V1)
               "0.2.0": "6ed698387ebe1ee9dc417813b3b7b6bee814ea24c5c54eba817fc9b88492a5ff"},   # the mic is a toggle: tap to start, tap to send (V2)
}
MERGED = "origin/house-agent"


def test_an_assistant_plugin_whose_files_changed_has_a_new_version():
    assert sorted(RECORDED) == sorted(ASSISTANT)
    problems = unversioned_changes(PLUGINS, RECORDED)
    assert not problems, "\n\n".join(problems).replace("tests/test_default_plugins.py", "assistant/tests/test_assistant_plugins.py")
    for name, versions in RECORDED.items():      # oldest first, each newer than the one before
        listed = list(versions)
        assert all(older(a, b) for a, b in zip(listed, listed[1:])), (name, listed)


def test_the_record_keeps_what_was_merged(tmp_path):
    """What house-agent merged of these plugins, in core's defaults before they left and under assistant/plugins
    since, is in the record with its files unchanged. Needs a git checkout with origin/house-agent."""
    root = PLUGINS.parents[1]
    git = ["git", "-C", str(root)]
    if subprocess.run([*git, "rev-parse", "--verify", "--quiet", MERGED + "^{commit}"], capture_output=True).returncode:
        pytest.skip(f"no git checkout with {MERGED} here: nothing merged to compare with")
    from test_default_plugins import built_ins
    import io
    import tarfile
    merged = {}
    for where in ("hub/rook_hub/defaults", "assistant/plugins"):
        listed = subprocess.run([*git, "ls-tree", "--name-only", MERGED, where + "/"], capture_output=True, text=True)
        if listed.returncode or not listed.stdout.strip():
            continue
        archive = subprocess.run([*git, "archive", MERGED, where], capture_output=True, check=True).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tmp_path / where.replace("/", "-"), filter="data")
        merged.update({name: v for name, v in built_ins(tmp_path / where.replace("/", "-") / where).items()
                       if name in ASSISTANT})
    problems = not_kept(merged, RECORDED, MERGED)
    assert not problems, "\n\n".join(problems)


# ------------------------------------------------------------------------------------------- the upgrade

def old_core(to):
    """Core's defaults as the core before this split shipped them, for what matters here: agent-runs 0.1.0,
    which does not declare agent.skill, and the assistant's four among them, with agents 0.7.1, which does."""
    shutil.copytree(DEFAULTS, to, ignore=shutil.ignore_patterns("__pycache__"))
    runs = to / "agent-runs"
    (runs / "plugin.json").write_text(json.dumps(dict(json.loads((runs / "plugin.json").read_text()), version="0.1.0")))
    with open(runs / "hub.py", "a") as f:
        f.write('\nCAPS.pop("agent.skill")       # 0.1.0 had none: the agents plugin served it\n')
    for name in ASSISTANT:
        shutil.copytree(PLUGINS / name, to / name, ignore=shutil.ignore_patterns("__pycache__"))
    agents = to / "agents"
    (agents / "plugin.json").write_text(json.dumps(dict(json.loads((agents / "plugin.json").read_text()), version="0.7.1")))
    with open(agents / "hub.py", "a") as f:
        f.write('''

_setup_08 = setup


def setup(plugin):              # 0.7.1 also served agent.skill
    _setup_08(plugin)

    async def old_skill(call, args):
        return {"name": args.get("name"), "text": "the old agents plugin's agent.skill"}
    plugin.cap("agent.skill", "A skill's playbook (markdown) by name, to read before following it.",
               {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}})(old_skill)
''')
    return to


def test_a_hub_with_the_old_agents_plugin_upgrades_without_losing_a_plugin(tmp_path, monkeypatch, caplog, with_the_assistant):
    asyncio.run(upgrade(tmp_path, monkeypatch, caplog, with_the_assistant))


async def upgrade(tmp_path, monkeypatch, caplog, assistant):
    assistant.on = False                         # the hub gets the assistant only as these steps install it
    data = tmp_path / "hub"

    # The hub as the core before this split made it: the house agent's plugins among core's defaults.
    monkeypatch.setattr(rook_hub.plugins, "DEFAULTS", old_core(tmp_path / "old-defaults"))
    hub = Hub(data, vault_key=bytes(32))
    alice = hub.auth.create_user("Alice", "a password", first=True)["guid"]
    before = {p["name"]: p["version"] for p in hub.plugins.list()}
    assert before["agents"] == "0.7.1" and before["agent-runs"] == "0.1.0" and set(ASSISTANT) <= set(before)
    assert hub.plugins.caps["agent.skill"][0] == "agents"
    reply = await hub.call("hub", "agent.list", {}, "the upgrade test", user=alice)
    house = reply["result"]["agents"]
    assert [a["name"] for a in house] == ["house"], reply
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
    assert all(listed[n] == v for n, v in before.items() if n in ASSISTANT)               # the assistant's untouched
    assert "Plugin agent-runs 0.2.0 was not installed: Cap agent.skill is already served by plugin agents." in caplog.text
    assert hub.plugins.caps["agent.skill"][0] == "agents" and hub.plugins.caps["agent.start"][0] == "agent-runs"
    reply = await hub.call("hub", "agent.skill", {"name": "first-run"}, "the upgrade test", user=alice)
    assert reply["type"] == "result", reply
    reply = await hub.call("hub", "agent.runs", {}, "the upgrade test", user=alice)
    assert reply["type"] == "result", reply
    hub.close()

    # 2. The assistant installed from its folders (plugin.install, as assistant/README.md does it), then a restart:
    #    agents 0.8.0 no longer declares agent.skill, so agent-runs 0.2.0 goes in and serves it.
    hub = Hub(data, vault_key=bytes(32))
    for name in ASSISTANT:
        reply = await hub.call("hub", "plugin.install", {"path": str(PLUGINS / name)}, "the upgrade test", user=alice)
        assert reply["type"] == "result", reply
    assert "agent.skill" not in hub.plugins.caps                 # until the restart
    hub.close()
    hub = Hub(data, vault_key=bytes(32))
    listed = {p["name"]: p["version"] for p in hub.plugins.list()}
    assert listed["agent-runs"] == "0.2.0" and listed["agents"] == "0.8.0" and hub.plugins.loaded == set(listed)
    assert hub.plugins.caps["agent.skill"][0] == "agent-runs" and hub.plugins.caps["agent.chat.send"][0] == "agents"
    reply = await hub.call("hub", "agent.skill", {"name": "first-run"}, "the upgrade test", user=alice)
    assert reply["type"] == "result" and reply["result"]["name"] == "first-run" and reply["result"]["text"], reply
    assert (data / "plugin-data" / "agents" / "kept.txt").read_text() == "the house agent's own data"
    reply = await hub.call("hub", "agent.list", {}, "the upgrade test", user=alice)
    assert reply["type"] == "result" and reply["result"]["agents"] == house, reply             # the same record
    hub.close()
