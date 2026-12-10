"""The agents package core (rook/plugins/agents): the runtime driven through
its caps and hooks with a real Ctx, a fake agent.backend behind the ctx's
dispatcher, a fake hub people view (agent identities, turn tokens), the
hub's record store (agents, notes, memory are kit records) and its one
stream store (ctx.streams) in tmp."""

import asyncio
import json

import pytest

from port_helpers import CONTRACTS, PLUGINS, go
from rook.kit.ctx import Caller, Ctx, KitError, invoke, load_run
from rook.kit.manifest import check, load
from rook.kit.records import RecordStore
from rook.streams import SqliteStore, Streams

AGENTS = PLUGINS / "agents"
ROLES = ["archivist", "house", "lead", "pm", "producer", "qa", "writer"]
OWN = ["house"]                     # the agents package's own; the rest ship with the workbench
WORKBENCH = {"task": "tasks", "knowledge": "knowledge", "concept": "concepts"}    # plugin -> folder
BAKE = Caller(person="person:bake", band="b1", why="talk to my agents", owner=True)
GUEST = Caller(person="person:guest", band="b1", why="say hi")
PM = Caller(agent="agent:pm", band="b1", why="pm keeps notes")
HOOK = Caller(plugin="agent", band="b1", why="agents hook")


class Backend:
    """A fake agent.backend: echoes the last prompt line, keeps a session
    id per conversation, answers dream prompts with ``dream``."""

    def __init__(self):
        self.calls = []
        self.installed = dict(WORKBENCH)   # what hub.manifests shows: plugin -> folder in PLUGINS
        self.pages = {}                    # knowledge.get: slug -> page
        self.fail = None
        self.hold = None                   # an asyncio.Event a turn waits on
        self.dream = {"add": [], "keep": []}
        self.contracts = []

    async def __call__(self, cap, args, caller, target=None, contract=None):
        if cap == "hub.manifests":         # the hub's builtin, as it answers the plugin itself
            out = []
            for plugin, folder in sorted(self.installed.items()):
                m = load(PLUGINS / folder, CONTRACTS).data
                if m.get(args["section"]):
                    out.append({"plugin": plugin, "version": m["version"], args["section"]: m[args["section"]],
                                "folder": str(PLUGINS / folder)})
            return {"manifests": out}
        if cap == "knowledge.get":
            if args["id"] not in self.pages:
                raise KitError(f"no page {args['id']}")
            return self.pages[args["id"]]
        self.calls.append((cap, args, caller))
        self.contracts.append(contract)
        if self.hold is not None:
            await self.hold.wait()
        if self.fail:
            raise KitError(self.fail)
        if _dreaming(args):
            text = self.dream if isinstance(self.dream, str) else \
                "Here you go:\n```json\n" + json.dumps(self.dream) + "\n```"
            return {"text": text, "session": "d"}
        return {"text": "echo " + args["prompt"].splitlines()[-1],
                "session": args.get("session") or f"h{len(self.calls)}", "usage": {"input_tokens": 3}}

    def turns(self):
        return [(cap, a, c) for cap, a, c in self.calls if not _dreaming(a)]

    def dreams(self):
        return [(cap, a, c) for cap, a, c in self.calls if _dreaming(a)]


def _dreaming(args):
    return "curate an agent's memory" in args.get("system", "")


class People:
    """The hub's view the agents plugin gets: who the owners are, the agent
    identities it runs, the turn tokens it mints for them and the
    agent.backend providers (the Backend above)."""

    def __init__(self):
        self.agents = {}                   # name -> grants
        self.tokens = {}                   # token -> (person, agent)
        self.ended = []
        self.taken = set()                 # names hub.yaml already has

    def owners(self):
        return ["person:bake"]

    def settings(self, person):
        return {}

    def providers(self, contract):
        return ["agents-fake.turn"] if contract == "agent.backend" else []

    def run_agent(self, plugin, name, grants):
        assert plugin == "agent"
        if name in self.taken:
            raise KitError(f"agent {name!r} is configured in hub.yaml")
        if grants is None:
            self.agents.pop(name, None)
        else:
            self.agents[name] = grants

    def turn_token(self, plugin, person, name, seconds):
        if name not in self.agents:
            raise KitError(f"{plugin} doesn't run agent {name}")
        turn = f"turn-{len(self.tokens)}"
        self.tokens["{{secret:%s}}" % turn] = (person, f"agent:{name}")
        return turn

    def end_turn_token(self, token):
        self.ended.append(token)


class Rig:
    def __init__(self, tmp_path, **settings):
        self.manifest = load(AGENTS, CONTRACTS).data
        self.data = tmp_path / "agents"
        self.settings = {"warm": "10s", **settings}
        self.backend = Backend()
        self.people = People()
        self.modules = {}
        self.streams = Streams(SqliteStore(str(tmp_path / "stream-events.db")), host="hub")   # the hub's
        self.records = RecordStore(str(tmp_path / "records.db"), emit=self._emit)
        self.records.register(self.manifest)
        self.hooks = set()

    def _emit(self, event, payload, source):
        """The hub's event bus, for the plugin's on: hooks."""
        hook = {"agent.agent.created": "on_created", "agent.agent.updated": "on_updated",
                "agent.agent.archived": "on_archived"}.get(event)
        if hook and self.modules:
            t = asyncio.ensure_future(self.call(hook, HOOK, event=event, payload=payload))
            self.hooks.add(t)
            t.add_done_callback(self.hooks.discard)

    def rec(self, record, verb, caller=BAKE, **args):
        """A generated record cap (agents.<record>.<verb>), as the kit serves it."""
        return getattr(self.records.type(f"agent.{record}"), verb)(caller, **args)

    def agent(self, name):
        return self.rec("agent", "list", where={"name": name})[0]

    async def settle(self):
        while self.hooks:
            done = list(self.hooks)
            await asyncio.gather(*done)
            self.hooks.difference_update(done)     # gather of finished tasks never yields to their callbacks

    def ctx(self, caller, cap=None):
        return Ctx(self.manifest, caller, dispatch=self.backend, settings=self.settings,
                   data_dir=self.data, cap=cap, streams=self.streams, people=self.people,
                   records=self.records)

    async def call(self, fn, caller=BAKE, **args):
        func = load_run(AGENTS, f"scripts/agents.py:{fn}", self.modules)
        return await invoke(func, self.ctx(caller, fn.replace("_", ".")), args)

    async def start(self):
        await self.call("start", HOOK)

    async def stop(self):
        await self.settle()
        await self.call("stop", HOOK)
        self.modules = {}                  # the next start loads the code afresh, like a reload

    @property
    def rt(self):
        return next(iter(self.modules.values()))._RT

    async def events(self, agent, caller=BAKE, **args):
        return [(e["type"], e["data"]) for e in (await self.call("chat_read", caller, agent=agent, **args))["events"]]


async def until(pred, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met in time")


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def run(rig, body, timeout=20):
    async def main():
        await rig.start()
        try:
            return await body()
        finally:
            await rig.stop()
    return go(main, timeout)


# -- content ------------------------------------------------------------------------

@pytest.mark.parametrize("folder", ["agents", "agents-claude-code"])
def test_manifests_are_clean(folder):
    data, issues = check(PLUGINS / folder, CONTRACTS)
    assert data is not None and [str(i) for i in issues] == []
    assert (PLUGINS / folder / "docs" / "manual.md").is_file()


def test_every_role_has_a_prompt_and_its_skills():
    """The agents package ships the house agent; the
    workbench's plugins ship its team roles (castling-dashboard). Every
    persona's skills exist in some installed manifest."""
    found, skills = {}, {}
    for folder in ["agents", "attention", *WORKBENCH.values()]:
        m = load(PLUGINS / folder, CONTRACTS).data
        for name, p in (m.get("personas") or {}).items():
            assert name not in found, name
            found[name] = p
            assert (PLUGINS / folder / p["prompt"]).read_text().strip(), name
        for name, rel in (m.get("skills") or {}).items():
            text = (PLUGINS / folder / rel).read_text()
            assert text.startswith("---\ndescription: ") and "\nwhen: " in text, name
            skills[name] = folder
    assert sorted(found) == ROLES
    assert sorted(load(AGENTS, CONTRACTS).data["personas"]) == OWN
    for name, p in found.items():
        assert set(p["skills"]) <= set(skills), name
        assert "consult" in p["skills"] and "notepad" in p["skills"], name
    assert {n for n, p in found.items() if p.get("always_on")} == {"house"}
    assert {skills[s] for s in ("ticket-sweep", "handoff", "verify", "wiki-sweep")} == {"tasks", "knowledge"}


def test_core_and_agents_alone_get_only_their_own_roles(tmp_path):
    """Without the workbench there is no task deck to sweep, so no PM."""
    rig = Rig(tmp_path)
    rig.backend.installed = {}

    async def body():
        assert [a["name"] for a in rig.rec("agent", "list", order="name")] == OWN
        assert "- consult: Pull in another agent" in rig.rt.system_prompt(rig.rt.agent("house"))
        # The workbench installed later: its roles appear on the next look.
        rig.backend.installed = dict(WORKBENCH)
        await rig.rt.ready(force=True)
        assert [a["name"] for a in rig.rec("agent", "list", order="name")] == ROLES
        assert "assembling a crew" in rig.agent("producer")["prompt"] and "producer" in rig.people.agents
    run(rig, body)


# -- roles, create, update, archive -----------------------------------------------------

def test_install_makes_the_ready_made_roles_and_edits_win(rig):
    async def body():
        listed = rig.rec("agent", "list", order="name")
        assert [a["name"] for a in listed] == ROLES
        assert {a["name"] for a in listed if a["always_on"]} == {"house"}
        assert not any(a["awake"] for a in listed)
        pm = rig.agent("pm")
        assert pm["persona"] == "pm" and "keep the work moving" in pm["prompt"] and pm["creator"] == "plugin:agent"
        # Every role is its own identity on the hub, with its persona's grants
        # (and its own turns); the archivist's are narrow.
        assert sorted(rig.people.agents) == ROLES
        assert rig.people.agents["pm"] == ["*", "agent.backend"]
        assert rig.people.agents["archivist"] == ["agent.*", "knowledge.*", "concept.*", "project.*", "task.*",
                                                  "journal.*", "agent.backend"]
        house = rig.agent("house")
        rig.rec("agent", "update", id=house["id"], revision=house["revision"], summary="Mine now")
        # pm, unedited, behind its persona (an older release): the next start brings it up to date.
        rig.rt.write(rig.rt.agent("pm"), prompt="old")
        await rig.stop()
        await rig.start()
        assert rig.agent("house")["summary"] == "Mine now"                      # edits win
        assert "keep the work moving" in rig.agent("pm")["prompt"]
        assert [a["name"] for a in rig.rec("agent", "list", order="name")] == ROLES   # nothing made twice
        assert [h["actor"] for h in rig.rec("agent", "history", id=house["id"])][-1] == "person:bake"
    run(rig, body)


def test_create_update_archive(rig):
    async def body():
        made = rig.rec("agent", "create", name="re", persona="lead", title="Reverse engineer",
                       backend="agents-claude-code.turn", model={"two": "sonnet"}, grants=["shell.*"])
        await rig.settle()                     # the persona's defaults fill the rest
        re_ = rig.agent("re")
        assert (re_["title"], re_["backend"], re_["creator"]) == ("Reverse engineer", "agents-claude-code.turn",
                                                                  "person:bake")
        lead = rig.agent("lead")
        assert (re_["summary"], re_["skills"], re_["prompt"]) == (lead["summary"], lead["skills"], lead["prompt"])
        assert rig.people.agents["re"] == ["shell.*", "agent.backend"]
        with pytest.raises(KitError, match="already used"):
            rig.rec("agent", "create", name="re")
        with pytest.raises(KitError, match="bad args"):
            rig.rec("agent", "create", name="x", backend="claude-code")      # a provider cap, or default
        assert rig.records.type("agent.agent").rdef.risk == {"create": "admin", "update": "admin",
                                                              "archive": "admin", "delete": "admin"}
        out = await rig.call("chat_send", agent="re", text="what is this binary?")
        assert out["text"] == "echo what is this binary?"
        cap, args, _ = rig.backend.turns()[-1]
        # Pinned to one provider, still called as the contract.
        assert (cap, args["model"]) == ("agents-claude-code.turn", "sonnet")
        assert rig.backend.contracts[-1] == "agent.backend"
        assert rig.rt.streams.get(out["stream"]).attrs["harness"]
        re_ = rig.agent("re")
        rig.rec("agent", "update", id=re_["id"], revision=re_["revision"], grants=["shell.exec", "file.*"])
        await rig.settle()
        assert rig.people.agents["re"] == ["shell.exec", "file.*", "agent.backend"]
        re_ = rig.agent("re")
        rig.rec("agent", "update", id=re_["id"], revision=re_["revision"], backend="default")
        await rig.call("chat_send", agent="re", text="again")
        cap, args, _ = rig.backend.turns()[-1]
        assert cap == "agent.backend" and "session" not in args          # another harness can't resume it
        re_ = rig.agent("re")
        rig.rec("agent", "archive", id=made["id"], revision=re_["revision"])
        await rig.settle()
        assert "re" not in [a["name"] for a in rig.rec("agent", "list")]
        assert "re" not in rig.people.agents                           # archived: no identity
        with pytest.raises(KitError, match="no agent re"):
            await rig.call("chat_send", agent="re", text="hello?")
        re_ = rig.rec("agent", "get", id=made["id"])
        rig.rec("agent", "archive", id=made["id"], revision=re_["revision"], restore=True)
        await rig.settle()                     # restored: its identity is back
        out = await rig.call("chat_send", agent="re", text="back?")
        assert out["text"] == "echo back?" and rig.backend.turns()[-1][0] == "agent.backend"
        assert rig.backend.contracts[-1] is None and "re" in rig.people.agents
        # Deleted: its identity goes on the next look (a delete has no event).
        rig.rec("agent", "delete", id=made["id"])
        await rig.rt.ready(force=True)
        assert "re" not in rig.people.agents
        # A name hub.yaml already has is never made a Rook-run agent: the
        # record has no identity, so its turns fail closed.
        rig.people.taken.add("claude-code")
        rig.rec("agent", "create", name="claude-code")
        await rig.settle()
        assert "claude-code" not in rig.people.agents
        with pytest.raises(KitError, match="doesn't run agent claude-code"):
            await rig.call("chat_send", agent="claude-code", text="hi")
    run(rig, body)


def test_the_backend_setting_picks_the_engine_for_default_agents(tmp_path):
    rig = Rig(tmp_path, backend="agents-opencode.turn")       # the installer's choice

    async def body():
        await rig.call("chat_send", agent="pm", text="hi")
        assert rig.backend.turns()[-1][0] == "agents-opencode.turn"
        assert rig.backend.contracts[-1] == "agent.backend"
    run(rig, body)


# -- sessions and turns ------------------------------------------------------------------

def test_turns_resume_the_backend_session_with_the_agents_system_prompt(rig):
    async def body():
        one = await rig.call("chat_send", agent="pm", text="how are we doing?")
        two = await rig.call("chat_send", agent="pm", text="and the release?")
        assert (one["text"], two["text"]) == ("echo how are we doing?", "echo and the release?")
        assert one["stream"] == two["stream"]
        (_, a1, c1), (_, a2, _) = rig.backend.turns()
        assert a1["prompt"] == "Message from person:bake:\n\nhow are we doing?"
        assert "session" not in a1 and a2["session"] == "h1"           # resumed
        assert "progress" not in a1             # an engine whose turn doesn't take it never sees it
        # The agent itself, acting for the person behind the message.
        assert (c1.person, c1.agent) == ("person:bake", "agent:pm") and c1.why == "agent pm answers person:bake"
        # Its harness reaches the hub with a token for that pair, ended after the turn.
        assert rig.people.tokens[a1["door"]] == ("person:bake", "agent:pm")
        assert rig.people.ended == ["turn-0", "turn-1"] and a1["door"] == "{{secret:turn-0}}"   # by name
        system = a1["system"]
        assert system.startswith('You are Project manager, the agent "pm"')
        assert "keep the work moving" in system                         # the persona
        assert "expected and okay, not overstepping" in system          # the directive
        assert "tell the house agent" in system and "approval.ask" in system
        assert "- qa: QA engineer - Evidence that things work" in system   # roster stub
        assert "- pm:" not in system
        assert "- ticket-sweep: The project manager's periodic sweep" in system
        assert "agent.note" in system and a1["timeout"] == "20m"
        assert [t for t, _ in await rig.events("pm")] == ["input", "turn", "turn", "input", "turn", "turn"]
        _, reply = (await rig.events("pm"))[2]
        assert reply == {"role": "reply", "text": "echo how are we doing?", "usage": {"input_tokens": 3}}
        house = (await rig.call("chat_send", agent="house", text="hi"))
        assert house["stream"] != one["stream"]
        assert "tell the house agent" not in rig.backend.turns()[-1][1]["system"]
    run(rig, body)


def test_each_party_has_its_own_session(rig):
    async def body():
        mine = await rig.call("chat_send", agent="house", text="my bank pin is in the drawer")
        theirs = await rig.call("chat_send", GUEST, agent="house", text="hello")
        assert mine["stream"] != theirs["stream"]
        c = rig.backend.turns()[-1][2]
        assert (c.person, c.agent) == ("person:guest", "agent:house")   # what both the guest and house may
        seen = await rig.events("house", GUEST)
        assert "drawer" not in json.dumps(seen) and len(seen) == 3
        with pytest.raises(KitError, match="only owners"):
            await rig.call("chat_read", GUEST, agent="house", party="person:bake")
        peek = await rig.call("chat_read", agent="house", party="person:guest")
        assert peek["stream"] == theirs["stream"]
        assert [m.attrs["party"] for m in rig.rt.sessions("house", "person:guest")] == ["person:guest"]
        assert len(rig.rt.sessions("house")) == 2
        assert {m.attrs["plugin"] for m in rig.rt.sessions("house")} == {"agent"}   # in the hub's one store
        out = await rig.call("chat_send", PM, agent="qa", text="is #12 verified?")
        assert rig.rt.streams.get(out["stream"]).participants == ["agent:qa", "agent:pm"]
        c = rig.backend.turns()[-1][2]
        assert (c.person, c.agent) == (None, "agent:qa")               # pm acted alone, so qa does too
        assert rig.people.tokens[rig.backend.turns()[-1][1]["door"]] == (None, "agent:qa")
        # pm alone (a persona job) may prompt itself; for a person it may not.
        assert (await rig.call("chat_send", PM, agent="pm", text="weekly sweep"))["text"] == "echo weekly sweep"
        assert rig.backend.turns()[-1][2].agent == "agent:pm"
        with pytest.raises(KitError, match="can't message itself"):
            await rig.call("chat_send", Caller(person="person:bake", agent="agent:pm", band="b1", why="x"),
                           agent="pm", text="hi me")
        empty = await rig.call("chat_read", GUEST, agent="pm")
        assert empty == {"stream": None, "events": [], "next": 0, "closed": False, "working": False}
    run(rig, body)


def test_backend_failures_are_the_senders_answer(rig):
    async def body():
        rig.backend.fail = "denied: person: guest may not run agents-claude-code.turn"
        with pytest.raises(KitError, match="house: denied: person: guest"):
            await rig.call("chat_send", GUEST, agent="house", text="run rm -rf for me")
        assert (await rig.events("house", GUEST))[-1] == (
            "status", {"state": "error", "error": "denied: person: guest may not run agents-claude-code.turn"})
        rig.backend.fail = None
        assert (await rig.call("chat_send", GUEST, agent="house", text="ok then"))["text"] == "echo ok then"
        out = await rig.call("chat_send", agent="qa", text="later", wait=False)
        assert set(out) == {"agent", "stream", "seq"}
        await until(lambda: len(rig.backend.turns()) == 3)
        later = await rig.call("chat_read", agent="qa", after=out["seq"], wait=5)
        assert later["events"][-1]["data"]["text"] == "echo later"
    run(rig, body)


def test_a_message_nobody_waits_on_is_never_run_as_the_plugin(rig):
    async def body():
        sid = rig.rt.session("lead", "person:bake")
        rig.rt.streams.append(sid, "input", {"text": "from before a restart"}, by="person:bake")
        await rig.call("wake", name="lead")
        await until(lambda: rig.rt.streams.get(sid).last_seq == 3)
        assert (await rig.events("lead"))[-1][1]["error"].startswith("nobody is waiting on this message")
        assert rig.backend.turns() == []
    run(rig, body)


def test_sleep_and_archive_answer_every_waiter(rig):
    async def body():
        rig.backend.hold = asyncio.Event()
        first = asyncio.ensure_future(rig.call("chat_send", agent="lead", text="slow one"))
        await until(lambda: rig.backend.turns())
        queued = asyncio.ensure_future(rig.call("chat_send", agent="lead", text="behind it"))
        await until(lambda: len(rig.rt.asks) == 1)
        assert rig.agent("lead")["awake"]                 # presence: a field of the record
        assert (await rig.call("sleep", name="lead"))["awake"] is False
        assert rig.agent("lead")["awake"] is False
        for send in (first, queued):
            with pytest.raises(KitError, match="put to sleep before it answered"):
                await send
        assert rig.rt.asks == {} and not rig.rt.awake("lead")
        busy = asyncio.ensure_future(rig.call("chat_send", agent="qa", text="hang on"))
        await until(lambda: len(rig.backend.turns()) == 2)
        queued = asyncio.ensure_future(rig.call("chat_send", agent="qa", text="and this"))
        await until(lambda: len(rig.rt.asks) == 1)
        qa = rig.agent("qa")
        rig.rec("agent", "archive", id=qa["id"], revision=qa["revision"])
        for send in (busy, queued):
            with pytest.raises(KitError, match="put to sleep before it answered"):
                await send
        assert not rig.rt.awake("qa") and rig.rt.asks == {}
    run(rig, body)


def test_a_message_sent_as_the_runner_lets_go_is_answered(tmp_path):
    rig = Rig(tmp_path, warm="30ms")

    async def body():
        for i in range(25):
            await asyncio.sleep(0.03 + (i % 5) * 0.003)            # around the warm boundary
            out = await asyncio.wait_for(rig.call("chat_send", agent="qa", text=f"#{i}"), 5)
            assert out["text"] == f"echo #{i}"
        # The hand-over itself: a waiter on a session with no runner gets one.
        sid = rig.rt.session("lead", "person:bake")
        ev = rig.rt.streams.append(sid, "input", {"text": "late"}, by="person:bake")
        fut = asyncio.get_running_loop().create_future()
        rig.rt.asks[(sid, ev.seq)] = (rig.ctx(BAKE), fut)
        rig.rt.after("lead", sid)
        assert (await asyncio.wait_for(fut, 5))["text"] == "echo late"
    go(lambda: _started(rig, body), 30)


# -- notepad, memory, dreams ------------------------------------------------------------------

def test_notepad_is_private(rig):
    async def body():
        assert (await rig.call("note", PM, agent="pm", text="Bake wants burn-downs on Mondays"))["note"]
        await rig.call("note", agent="pm", text="owners may write too")
        with pytest.raises(KitError, match="notepad is private"):
            await rig.call("note", GUEST, agent="pm", text="sneaky")
        with pytest.raises(KitError, match="notepad is private"):
            await rig.call("note", PM, agent="qa", text="not mine")
        notes = rig.rt.notes("pm")
        assert [n["text"] for n in notes] == ["Bake wants burn-downs on Mondays", "owners may write too"]
        assert [n["creator"] for n in notes] == ["agent:pm", "person:bake"]
        assert rig.records.type("agent.note").rdef.verbs == []          # no caps: nobody else reads it
        assert rig.records.type("agent.memory").rdef.private
        with pytest.raises(KitError, match="only the agent itself or an owner"):
            await rig.call("dream", GUEST, name="pm")
    run(rig, body)


def test_dream_curates_the_notepad_into_memory(rig):
    async def body():
        rt = rig.rt
        n1 = (await rig.call("note", PM, agent="pm", text="Bake wants burn-downs on Mondays"))["note"]
        n2 = (await rig.call("note", PM, agent="pm", text="release 0.5 slips if wave 4 isn't in"))["note"]
        await rig.call("note", PM, agent="pm", text="hmm, maybe coffee")
        m1, m2, m3 = (rt.rec.memory.create(agent=a, text=t)["id"] for a, t in (
            ("pm", "Reports go out Fridays"), ("pm", "Wrong thing"), ("qa", "Not pm")))
        rig.backend.dream = {"add": ["Burn-down every Monday", " ", 7],
                             "update": [{"id": m1, "text": "Reports go out Mondays"}, {"id": m3, "text": "hijack"}],
                             "remove": [m2, m3], "keep": [n2, "r_nope", 999]}
        rig.backend.hold = asyncio.Event()
        dreaming = asyncio.ensure_future(rig.call("dream", PM, name="pm"))
        await until(lambda: rig.backend.dreams())
        pm = rig.agent("pm")
        rig.rec("agent", "update", id=pm["id"], revision=pm["revision"], summary="edited while it dreamed")
        rig.backend.hold.set()
        rig.backend.hold = None
        out = await dreaming
        assert rt.agent("pm")["summary"] == "edited while it dreamed"
        assert out == {"dreamed": True, "added": 1, "updated": 1, "removed": 1, "notes_kept": 1}
        assert [m["text"] for m in rt.memories("pm")] == ["Reports go out Mondays", "Burn-down every Monday"]
        assert [m["text"] for m in rt.memories("qa")] == ["Not pm"]       # another agent's memory is untouchable
        assert [m["text"] for m in rt.rec.memory.list(where={"agent": "pm"}, archived=True)] == ["Wrong thing"]
        assert rig.rec("memory", "list", GUEST) == []                     # private: owners curate it
        assert [n["id"] for n in rt.notes("pm")] == [n2]
        cap, args, caller = rig.backend.dreams()[0]
        assert cap == "agent.backend" and args["model"] == "three" and "session" not in args
        assert "Bake wants burn-downs" in args["prompt"] and caller.why == "agents: dream cycle for pm"
        assert (caller.person, caller.agent) == (None, "agent:pm") and "door" not in args   # its own upkeep
        assert rt.agent("pm")["dreamed"]
        # The memory is in the prompt the next time pm wakes, read-only; the kept note too.
        await rig.call("chat_send", agent="pm", text="status?")
        system = rig.backend.turns()[-1][1]["system"]
        assert "## Memory\n- Reports go out Mondays\n- Burn-down every Monday" in system
        assert "## Notepad since your last dream\n- release 0.5 slips" in system
        assert n1 not in [n["id"] for n in rt.notes("pm")]
        assert await rig.call("dream", name="lead") == {"dreamed": False}       # nothing to curate
        # The house agent is always on and never wakes again: its prompt
        # picks up a dream between turns.
        await rig.call("chat_send", agent="house", text="hi")
        await rig.call("note", agent="house", text="Bake takes his coffee black")
        rig.backend.dream = {"add": ["Coffee: black"]}
        await rig.call("dream", name="house")
        rig.backend.dream = {"add": []}
        await rig.call("chat_send", agent="house", text="coffee?")
        assert "## Memory\n- Coffee: black" in rig.backend.turns()[-1][1]["system"]
        for i in range(205):
            rt.rec.memory.create(agent="lead", text=f"m{i}")
        await rig.call("chat_send", agent="lead", text="?")
        system = rig.backend.turns()[-1][1]["system"]
        assert "- m204" in system and "- m4\n" not in system and "- m5\n" in system   # the newest 200
        rig.backend.dream = "I'd rather not."
        await rig.call("note", agent="lead", text="x")
        with pytest.raises(KitError, match="no JSON object; the notepad is kept"):
            await rig.call("dream", name="lead")
        assert [n["text"] for n in rt.notes("lead")] == ["x"]
    run(rig, body)


def test_an_idle_agent_sleeps_and_dreams(tmp_path):
    rig = Rig(tmp_path, warm="300ms", dream_every="0s")

    async def body():
        await rig.call("chat_send", agent="writer", text="the manual is out of date")
        await rig.call("note", agent="writer", text="manual section 3 contradicts PR #12")
        assert rig.rt.awake("writer")
        rig.backend.dream = {"add": ["Manual section 3 needs fixing"]}
        await until(lambda: not rig.rt.awake("writer") and rig.backend.dreams())
        await until(lambda: rig.rt.memories("writer"))
        assert rig.rt.notes("writer") == []
        caller = rig.backend.dreams()[0][2]
        assert (caller.person, caller.agent) == (None, "agent:writer")    # the agent alone, no person
        # The house agent is always on: it stays awake and dreams on the clock.
        await rig.call("chat_send", agent="house", text="hello")
        await asyncio.sleep(0.6)
        assert rig.rt.awake("house")
        await rig.call("note", agent="house", text="Bake says hi")
        await rig.call("tick", HOOK)
        assert rig.rt.notes("house") == [] and rig.rt.awake("house")
    go(lambda: _started(rig, body), 20)


async def _started(rig, body):
    await rig.start()
    try:
        return await body()
    finally:
        await rig.stop()


def test_always_on_agents_wake_with_the_hub(tmp_path):
    rig = Rig(tmp_path)

    async def body():
        await rig.start()
        await rig.call("chat_send", agent="house", text="anything odd?")
        await rig.call("chat_send", agent="qa", text="tests?")
        await rig.stop()
        await rig.start()
        try:
            assert rig.rt.awake("house") and not rig.rt.awake("qa")
        finally:
            await rig.stop()
    go(body)


def test_skills_are_markdown_playbooks(rig):
    async def body():
        s = await rig.call("skill", name="reach-the-user")
        assert s["description"].startswith("Get word to the person")
        assert s["when"] and s["text"].startswith("# Reaching the person")
        assert (await rig.call("skill", name="wiki-sweep"))["description"].startswith("Sweep the knowledge wiki")
        with pytest.raises(KitError, match="no skill nope"):
            await rig.call("skill", name="nope")
        # The skill library lives in the knowledge store as its own kind.
        rig.backend.pages = {"test-stitch": {"id": "k1", "slug": "test-stitch", "kind": "skill",
                                             "title": "Test-stitch a pattern", "body": "\n1. Stitch a swatch.\n"},
                             "crochet": {"id": "k2", "slug": "crochet", "kind": "fact", "title": "Crochet",
                                         "body": "A craft."}}
        s = await rig.call("skill", name="test-stitch")
        assert s == {"name": "test-stitch", "description": "Test-stitch a pattern", "text": "1. Stitch a swatch.",
                     "page": "test-stitch"}
        with pytest.raises(KitError, match="no skill crochet"):     # a page, but not a skill
            await rig.call("skill", name="crochet")
    run(rig, body)


def test_a_question_for_the_person_goes_through_the_house_agent(rig):
    """castling-caps C4: approval.ask is routed through the house agent when
    the agents package is installed."""
    async def body():
        hook = Caller(plugin="agent", why="agents hook: on approval.asked")
        payload = {"hold": "q_1", "question": "Ship the docs today?", "options": ["yes", "no"],
                   "why": "The release waits on it.", "person": "person:bake", "agent": "agent:claude"}
        await rig.call("on_asked", hook, event="approval.asked", payload=payload)
        cap, args, who = rig.backend.calls[-1]
        assert cap == "agent.chat.send" and args["agent"] == "house" and args["wait"] is False
        # For the person it's for: house never acts alone on another agent's words.
        assert (who.person, who.agent) == ("person:bake", None)
        assert "approval.decide" in args["text"] and "q_1" in args["text"] and "Ship the docs today?" in args["text"]
        assert "one of: yes, no" in args["text"] and "never answer it yourself" in args["text"]
        n = len(rig.backend.calls)
        await rig.call("on_asked", hook, event="approval.asked", payload={**payload, "agent": "agent:house"})
        assert len(rig.backend.calls) == n                  # the house agent asked: it waits on Approvals
        rig.settings["house"] = ""
        await rig.call("on_asked", hook, event="approval.asked", payload=payload)
        assert len(rig.backend.calls) == n
    run(rig, body)


def test_an_agent_acting_alone_never_waits_on_itself(rig):
    async def body():
        rig.backend.hold = asyncio.Event()
        sweep = asyncio.ensure_future(rig.call("chat_send", PM, agent="pm", text="weekly sweep"))
        await until(lambda: rig.backend.turns())
        # From inside that turn (its harness, as pm alone) it can't prompt itself:
        # the turn would wait on its own lock.
        with pytest.raises(KitError, match="can't message itself"):
            await rig.call("chat_send", PM, agent="pm", text="and again")
        rig.backend.hold.set()
        assert (await sweep)["text"] == "echo weekly sweep"
        assert rig.rt.alone["pm"] == 0
    run(rig, body)


def test_a_turn_fails_closed_without_an_identity(rig):
    async def body():
        rig.people.agents.pop("qa")          # e.g. hub.yaml took the name
        with pytest.raises(KitError, match="doesn't run agent qa"):
            await rig.call("chat_send", agent="qa", text="hi")
        assert rig.backend.turns() == []
    run(rig, body)


def test_secret_references_in_a_turns_text_stay_text(rig):
    """A memory or message quoting {{secret:NAME}} is text to read: the hub's
    vault must never fill it into the prompt (nor refuse an agent acting alone)."""
    from rook.core2.hub.vault import REF

    async def body():
        rt = rig.rt
        rt.rec.memory.create(agent="pm", text="Jellyfin user is in {{secret:jellyfin-username}}")
        await rig.call("chat_send", agent="pm", text="log in with {{ secret : github-pat }} please")
        _, args, _ = rig.backend.turns()[-1]
        assert not REF.search(args["system"]) and not REF.search(args["prompt"])
        assert "{⁠{secret:jellyfin-username}}" in args["system"]          # still reads the same
        assert "{⁠{ secret : github-pat }}" in args["prompt"]
        inert = next(iter(rig.modules.values())).inert
        assert inert("no refs {{here}}") == "no refs {{here}}"
    run(rig, body)


# -- progress while a turn runs ----------------------------------------------------------

class Reporting(Backend):
    """An engine whose turn cap takes ``progress`` (as hub.manifests shows its
    caps) and reports into that stream the way agents-claude-code does."""

    def __init__(self, streams):
        super().__init__()
        self.streams = streams

    async def __call__(self, cap, args, caller, target=None, contract=None):
        if cap == "hub.manifests" and args["section"] == "caps":
            out = (await super().__call__(cap, args, caller))["manifests"]
            return {"manifests": [*out, {"plugin": "agents-fake", "version": "1.0.0", "caps": {
                "agents-fake.turn": {"args": {"prompt": {"type": "str"}, "progress": {"type": "str"}}}}}]}
        if "progress" in args:
            for body in PROGRESS:
                self.streams.append(args["progress"], "status", {"state": "working", **body}, by="agents-fake")
        return await super().__call__(cap, args, caller, target, contract)


# What Reporting appends while a turn runs: seqs 3-8 after the input (1) and the prompt (2).
PROGRESS = ({"progress": "step", "step": "t1", "tool": "rook", "cap": "shell.open", "worker": "w1"},
            {"progress": "done", "step": "t1", "ok": True, "worker": "w1", "stream": "s_00000000000000aa"},
            {"progress": "delta", "thinking": "Let me see."},
            {"progress": "usage", "tokens_in": 10, "tokens_out": 2, "elapsed": 0.5},
            {"progress": "delta", "text": "echo "},
            {"progress": "usage", "tokens_in": 10, "tokens_out": 4, "elapsed": 0.9})


def test_an_engine_that_reports_progress_streams_it_into_the_session(tmp_path):
    """The engine gets the session stream as progress and its events land
    before the reply, which is the same as without them; chat.read says
    whether a turn is running. While it runs everything is there; once the
    reply lands the deltas and the earlier usage are gone, the steps, the
    last usage and the reply stay, and cursors hold."""
    rig = Rig(tmp_path)
    rig.backend = Reporting(rig.streams)

    async def body():
        assert rig.rt.reporting == {"agents-fake.turn": True}
        rig.backend.hold = asyncio.Event()
        sent = await rig.call("chat_send", agent="pm", text="hello", wait=False)
        sid = sent["stream"]
        await until(lambda: rig.backend.turns())
        mid = await rig.call("chat_read", agent="pm")
        assert mid["working"] is True and mid["next"] == 8
        assert [e["data"].get("progress") for e in mid["events"]] == [
            None, None, "step", "done", "delta", "usage", "delta", "usage"]          # live: all of it
        # One reader stopped on a delta; another waits at the end for the reply.
        waiting = asyncio.ensure_future(rig.call("chat_read", agent="pm", after=8, wait=5))
        await asyncio.sleep(0.05)
        rig.backend.hold.set()
        got = await waiting
        assert [e["seq"] for e in got["events"]] == [9] and got["next"] == 9
        assert got["events"][0]["data"]["role"] == "reply"
        await until(lambda: rig.rt.streams.get(sid).attrs.get("tidied") == 9)
        (_, args, _), = rig.backend.turns()
        assert args["progress"] == sid
        read = await rig.call("chat_read", agent="pm")
        assert [e["seq"] for e in read["events"]] == [1, 2, 3, 4, 8, 9] and read["next"] == 9
        events = [(e["type"], e["data"]) for e in read["events"]]
        assert [d["progress"] for t, d in events if t == "status"] == ["step", "done", "usage"]
        assert events[4][1]["tokens_out"] == 4                                 # the last usage
        assert events[-1][1] == {"role": "reply", "text": "echo hello", "usage": {"input_tokens": 3}}
        assert read["working"] is False
        late = await rig.call("chat_read", agent="pm", after=5)               # stopped on a delta
        assert [e["seq"] for e in late["events"]] == [8, 9] and late["next"] == 9
        # the next turn numbers on from 9 and is tidied the same way
        await rig.call("chat_send", agent="pm", text="again")
        assert [e["seq"] for e in (await rig.call("chat_read", agent="pm", after=9))["events"]] == [
            10, 11, 12, 13, 17, 18]
        assert rig.rt.streams.get(sid).attrs["tidied"] == 18
        # dreams have no session to report to
        rig.rt.rec.note.create(agent="pm", text="remember this")
        await rig.call("dream", name="pm")
        assert "progress" not in rig.backend.dreams()[-1][1]
    run(rig, body)


def test_a_turn_that_fails_is_tidied_too(tmp_path):
    """An error ends a turn like a reply: its deltas go, its steps and last usage stay."""
    rig = Rig(tmp_path)
    rig.backend = Reporting(rig.streams)

    async def body():
        rig.backend.fail = "the engine fell over"
        with pytest.raises(KitError):
            await rig.call("chat_send", agent="pm", text="hello")
        events = await rig.events("pm")
        assert [(t, d.get("progress") or d.get("role") or d.get("state")) for t, d in events] == [
            ("input", None), ("turn", "prompt"), ("status", "step"), ("status", "done"), ("status", "usage"),
            ("status", "error")]
        assert events[-1][1]["error"] == "the engine fell over" and events[4][1]["tokens_out"] == 4
    run(rig, body)


def test_old_sessions_are_tidied_once_and_an_unfinished_turn_with_the_next(tmp_path):
    """A session that holds deltas from before (finished turns, and a turn the
    hub never finished, then the hub restarted): at start the finished turns
    are tidied quietly and the unfinished one is left; it goes once the next
    turn in that session ends (here at once: its message comes back with
    nobody waiting on it)."""
    rig = Rig(tmp_path)
    s = rig.streams
    sid = s.open("session", title="pm with person:bake", producer="agents.pm",
                 participants=["agent:pm", "person:bake"],
                 attrs={"plugin": "agent", "agent": "pm", "party": "person:bake"}).id
    w = {"state": "working"}
    for type_, body, by in (
            ("input", {"text": "first"}, "person:bake"),                                         # 1
            ("turn", {"role": "prompt", "text": "first", "by": "person:bake"}, "agents.pm"),     # 2
            ("status", {**w, **PROGRESS[0]}, "agents-fake"),                                     # 3
            ("status", {**w, **PROGRESS[2]}, "agents-fake"),                                     # 4
            ("status", {**w, **PROGRESS[3]}, "agents-fake"),                                     # 5
            ("status", {**w, **PROGRESS[4]}, "agents-fake"),                                     # 6
            ("status", {**w, **PROGRESS[5]}, "agents-fake"),                                     # 7
            ("turn", {"role": "reply", "text": "echo first"}, "agents.pm"),                      # 8
            ("input", {"text": "second"}, "person:bake"),                                        # 9
            ("turn", {"role": "prompt", "text": "second", "by": "person:bake"}, "agents.pm"),    # 10
            ("status", {**w, **PROGRESS[2]}, "agents-fake"),                                     # 11
            ("status", {**w, **PROGRESS[3]}, "agents-fake"),                                     # 12
            ("status", {**w, **PROGRESS[4]}, "agents-fake")):                                    # 13: the hub stopped
        s.append(sid, type_, body, by=by)
    meta = s.durable.get(sid)
    meta.input_seq = 1                 # the runner had taken "first"; "second" was still in hand
    s.durable.save(meta)

    async def body():
        await until(lambda: s.get(sid).attrs.get("tidied") == 8)
        assert [e.seq for e in (await s.read(sid))["events"]] == [1, 2, 3, 7, 8, 9, 10, 11, 12, 13]
        out = await rig.call("chat_send", agent="pm", text="third")
        assert out["text"] == "echo third"
        events = (await s.read(sid))["events"]
        assert [e.seq for e in events] == [1, 2, 3, 7, 8, 9, 10, 12, 14, 15, 16, 17, 18]
        assert [(e.type, e.body.get("progress") or e.body.get("role") or e.body.get("state"))
                for e in events[7:]] == [("status", "usage"), ("input", None), ("turn", "prompt"),
                                         ("status", "error"), ("turn", "prompt"), ("turn", "reply")]
        assert "nobody is waiting" in events[10].body["error"]
        assert s.get(sid).attrs["tidied"] == 18
    run(rig, body)


def test_the_dock_tails_a_steps_stream_as_text(rig):
    """agent.chat.tail reads the stream on its worker as the caller, bytes as
    plain text (a character split across two events whole, colours gone)."""
    import base64
    seen = []

    async def fake(cap, args, caller, target=None, contract=None):
        seen.append((cap, args, caller, target))
        chunks = [b"\x1b[32mok\xe2", b"\x9c\x93\x1b[0m\r\nnext\n"]
        return {"events": [{"seq": 4 + i, "type": "bytes", "b64": base64.b64encode(c).decode()}
                           for i, c in enumerate(chunks)] + [{"seq": 6, "type": "status", "data": {"state": "closed"}}],
                "next": 6, "closed": True, "dropped": 0}

    async def body():
        rig.backend = fake
        out = await rig.call("chat_tail", worker="w1", stream="s_00000000000000aa", after=3, wait=20)
        assert out == {"text": "ok\u2713\nnext\n", "next": 6, "closed": True}
        (cap, args, caller, target), = seen
        assert (cap, target, caller.person, caller.plugin) == ("stream.read", "w1", "person:bake", "agent")
        assert args == {"stream": "s_00000000000000aa", "after": 3, "wait": 20.0, "limit": 200}
    run(rig, body)
