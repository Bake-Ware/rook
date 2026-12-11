"""Tasks, projects and concepts (cutover brief P1): the built-in `tasks` plugin, ported from the live band's
task, project and concept plugins, with live's cap names, arguments and replies; and its cutover importer,
run on a made-up records file laid out as live's records kit lays it out.

A real hub (not served: caps are called with Hub.call, as the door and the site call them), a person
(Alice) and an agent with her token.
"""

import asyncio
import importlib.util
import json
import sqlite3

import pytest

from rook_hub import Hub
from rook_hub.library import Call
from rook_hub.plugins import DEFAULTS

RECORD_CAPS = [f"{p}.{v}" for p in ("task", "project", "concept")
               for v in ("list", "get", "search", "create", "update", "archive", "history")]
TASK_CAPS = [f"task.{v}" for v in ("claim", "release", "link", "comment", "handoff", "request_signoff", "signoff")]
ALL_CAPS = RECORD_CAPS + TASK_CAPS + ["task.comment.list", "task.signoff.list", "concept.pool"]


class Rig:
    def __init__(self, tmp_path):
        self.hub = Hub(tmp_path / "hub")
        self.alice = self.hub.auth.create_user("Alice", "a password", first=True)["guid"]
        self.token = self.hub.auth.mint("agent", user=self.alice)
        self.agent = "agent:" + self.hub._db.execute("SELECT moniker FROM tokens WHERE purpose = 'agent'").fetchone()[0]

    async def call(self, cap, agent=False, **args):
        who = {"token": self.token} if agent else {"user": self.alice}
        return await self.hub.call("hub", cap, args, "a test of the tasks plugin", **who)

    async def ok(self, cap, agent=False, **args):
        reply = await self.call(cap, agent, **args)
        assert reply["type"] == "result", reply
        return reply["result"]

    async def refused(self, cap, code, agent=False, **args):
        reply = await self.call(cap, agent, **args)
        assert reply["type"] == "error" and reply["code"] == code and reply["message"] and reply["next"], reply
        return reply

    def events(self):
        return [e["name"] for e in self.hub.events._queue]


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path)
    yield rig
    rig.hub.close()


def test_installed_by_default_with_live_caps(rig):
    plugin = next(p for p in rig.hub.plugins.list() if p["name"] == "tasks")
    assert set(ALL_CAPS) <= set(rig.hub.plugins.caps)
    assert plugin["site"]
    assert {"tasks", "projects", "concepts", "handoff", "signoff", "ticket-sweep", "verify"} <= set(rig.hub.plugins.skills())


def test_records_as_live_gave_them(rig):
    asyncio.run(_records_as_live_gave_them(rig))


async def _records_as_live_gave_them(rig):
    p = await rig.ok("project.create", title="Kitchen", slug="kitchen", body="Redo it.")
    assert p["id"].startswith("r_") and len(p["id"]) == 18
    assert {k: p[k] for k in ("revision", "archived", "creator", "person", "state", "concepts", "due")} == {
        "revision": 1, "archived": None, "creator": "person:Alice", "person": None, "state": "active",
        "concepts": None, "due": None}
    t = await rig.ok("task.create", agent=True, title="Tiles chosen", project=p["id"], criteria=["a sample on the wall"],
                     tags=["home"])
    assert t["state"] == "todo" and t["creator"] == rig.agent and t["person"] == "person:Alice"
    assert await rig.ok("task.get", id=t["id"]) == t

    # update needs the current revision (the type keeps history), and gets a new one
    await rig.refused("task.update", "bad_args", id=t["id"], state="blocked")
    await rig.refused("task.update", "conflict", id=t["id"], revision=7, state="blocked")
    u = await rig.ok("task.update", id=t["id"], revision=1, state="blocked", outcome="waiting on samples")
    assert u["revision"] == 2 and u["state"] == "blocked" and u["criteria"] == ["a sample on the wall"]

    # field checks as live's kit made them; nothing here is a limit
    await rig.refused("task.create", "bad_args", title="x", state="someday")
    await rig.refused("task.create", "bad_args", title="x", due="soon")
    await rig.refused("task.create", "bad_args", title="x", project="r_0000000000000000")
    await rig.refused("task.create", "bad_args", state="todo")
    await rig.refused("task.create", "bad_args", title="x", colour="red")
    await rig.refused("project.create", "taken", title="Again", slug="kitchen")
    long_slug = "a" * 200                                          # live capped slugs at 80 characters; not here
    assert (await rig.ok("project.create", title="Long", slug=long_slug))["slug"] == long_slug

    # list: open by default, filters, order, archived; every match unless a limit is asked for
    for n in range(60):
        await rig.ok("task.create", title=f"Step {n}", project=p["id"])
    assert len(await rig.ok("task.list")) == 61
    assert len(await rig.ok("task.list", limit=5, offset=58)) == 3
    assert [x["title"] for x in await rig.ok("task.list", where={"state": "blocked"})] == ["Tiles chosen"]
    assert [x["title"] for x in await rig.ok("task.list", order="created", limit=2)] == ["Tiles chosen", "Step 0"]
    a = await rig.ok("task.archive", id=t["id"], revision=2)
    assert a["archived"] and a["revision"] == 3
    assert t["id"] not in [x["id"] for x in await rig.ok("task.list")]
    assert [x["id"] for x in await rig.ok("task.list", archived=True)] == [t["id"]]
    await rig.ok("task.archive", id=t["id"], revision=3, restore=True)

    # search: every word, in title, body and outcome
    assert [x["id"] for x in await rig.ok("task.search", query="tiles WAITING")] == [t["id"]]
    assert await rig.ok("task.search", query="tiles kitchen") == []      # "kitchen" is in no search field of the task
    assert len(await rig.ok("task.search", query="step")) == 60

    hist = await rig.ok("task.history", id=t["id"])
    assert [(h["revision"], h["op"], h["actor"]) for h in hist] == [
        (1, "create", rig.agent), (2, "update", "person:Alice"), (3, "archive", "person:Alice"),
        (4, "restore", "person:Alice")]
    assert hist[1]["data"]["outcome"] == "waiting on samples"
    assert "task.task.created" in rig.events() and "task.task.archived" in rig.events()
    await rig.refused("task.get", "not_found", id="r_ffffffffffffffff")


def test_claims_links_comments_handoff(rig):
    asyncio.run(_claims_links_comments_handoff(rig))


async def _claims_links_comments_handoff(rig):
    t = await rig.ok("task.create", title="Fix the gate")
    claimed = await rig.ok("task.claim", agent=True, id=t["id"])
    assert claimed["task"]["state"] == "in_progress" and claimed["also_claimed_by"] == []
    (c,) = claimed["task"]["claims"]
    assert c["actor"] == rig.agent and c["person"] == "person:Alice" and c["session"] == rig.agent[6:]
    second = await rig.ok("task.claim", id=t["id"])
    assert second["also_claimed_by"] == [rig.agent]

    linked = await rig.ok("task.link", agent=True, id=t["id"], kind="pr", ref="Bake-Ware/rook#1", note="the fix")
    assert linked["links"][0] == {**linked["links"][0], "kind": "pr", "ref": "Bake-Ware/rook#1", "relation": "evidence",
                                  "note": "the fix", "by": rig.agent}
    await rig.ok("task.link", id=t["id"], kind="task", ref="r_1", relation="blocked_by")
    assert len((await rig.ok("task.link", id=t["id"], kind="pr", ref="Bake-Ware/rook#1", remove=True))["links"]) == 1
    await rig.refused("task.link", "no_link", id=t["id"], kind="pr", ref="nope", remove=True)
    await rig.refused("task.link", "bad_args", id=t["id"], kind="Not A Kind", ref="x")

    said = await rig.ok("task.comment", agent=True, id=t["id"], text="Hinge ordered.")
    assert said == {"id": said["id"], "task": t["id"], "by": rig.agent}
    await rig.refused("task.comment", "bad_args", id=t["id"], text="  ")

    released = await rig.ok("task.release", id=t["id"])                       # Alice's own; the agent's stays
    assert [c["actor"] for c in released["claims"]] == [rig.agent] and released["state"] == "in_progress"
    await rig.refused("task.release", "no_claim", id=t["id"], actor="person:Nobody")

    handed = await rig.ok("task.handoff", agent=True, id=t["id"], to="role:qa", note="Check it swings.")
    assert handed == {"id": t["id"], "revision": handed["revision"], "state": "todo", "assignee": "role:qa", "claims": []}
    comments = await rig.ok("task.comment.list", where={"task": t["id"]}, order="created")
    assert [x["text"] for x in comments] == ["Hinge ordered.", "Handed to role:qa: Check it swings."]
    assert "task.handed_off" in rig.events()

    await rig.ok("task.update", id=t["id"], revision=handed["revision"], state="done")
    await rig.refused("task.claim", "closed", id=t["id"])
    await rig.refused("task.handoff", "closed", id=t["id"], to="x", note="y")


def test_signoff_and_the_concept_pool(rig):
    asyncio.run(_signoff_and_the_concept_pool(rig))


async def _signoff_and_the_concept_pool(rig):
    await rig.ok("concept.create", title="Software", slug="software", roles=["lead", "qa"], skills=["code-review"])
    await rig.ok("concept.create", title="Hardware", slug="hardware", roles=["qa", "ee"], trust="sacred")
    await rig.ok("concept.create", title="Groceries", slug="groceries", signoff="none")
    got = await rig.ok("concept.pool", concepts=["software", "hardware", "software", "nothing-here"])
    assert got["roles"] == ["lead", "qa", "ee"] and got["skills"] == ["code-review"]
    assert got["signoff"] == "experts" and got["trust"] == "sacred" and got["missing"] == ["nothing-here"]
    assert (await rig.ok("concept.pool", concepts=["nothing"]))["signoff"] is None

    p = await rig.ok("project.create", title="Firmware", concepts=["software", "hardware"])
    t = await rig.ok("task.create", title="Boot in a second", project=p["id"])
    asked = await rig.ok("task.request_signoff", agent=True, id=t["id"], note="PR #9")
    assert [(s["reviewer"], s["state"], s["by"]) for s in asked["signoff"]] == [
        ("role:lead", "requested", rig.agent), ("role:qa", "requested", rig.agent), ("role:ee", "requested", rig.agent)]
    assert "task.signoff_requested" in rig.events()
    answered = await rig.ok("task.signoff", id=t["id"], approve=False, reviewer="role:qa", note="no test")
    assert ("role:qa", "declined", "person:Alice", "no test") in [
        (s["reviewer"], s["state"], s["by"], s["note"]) for s in answered["signoff"]]
    mine = await rig.ok("task.signoff", agent=True, id=t["id"], approve=True)
    assert (rig.agent, "approved") in [(s["reviewer"], s["state"]) for s in mine["signoff"]]
    rows = await rig.ok("task.signoff.list", where={"task": t["id"]})
    assert len(rows) == 4 and all(r["key"] == f"{t['id']} {r['reviewer']}" for r in rows)

    g = await rig.ok("project.create", title="Week's shop", concepts=["groceries"])
    gt = await rig.ok("task.create", title="Milk", project=g["id"])
    assert await rig.ok("task.request_signoff", id=gt["id"]) == {"id": gt["id"], "signoff": [], "needed": False}
    bare = await rig.ok("task.create", title="No project")
    await rig.refused("task.request_signoff", "no_reviewers", id=bare["id"])
    named = await rig.ok("task.request_signoff", id=bare["id"], reviewers=["person:Bob", "person:Bob"])
    assert [s["reviewer"] for s in named["signoff"]] == ["person:Bob"]


# ------------------------------------------------------------------ the cutover importer

def live_file(path):
    """A records file as live's kit lays one out (r:<type>, h:<type>, kit_schema), with made-up rows."""
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    kit = "id TEXT PRIMARY KEY, band TEXT, revision INTEGER, created REAL, updated REAL, archived REAL, creator TEXT, person TEXT"
    db.execute(f'CREATE TABLE "r:project.project" ({kit}, title, slug, body, state, concepts, due)')
    db.execute(f'CREATE TABLE "r:concept.concept" ({kit}, title, slug, doc, roles, skills, signoff, trust, "from")')
    db.execute(f'CREATE TABLE "r:task.task" ({kit}, title, slug, body, project, parent, state, criteria, outcome, '
               'assignee, due, tags, claims, links)')
    db.execute(f'CREATE TABLE "r:task.comment" ({kit}, task, text)')
    db.execute(f'CREATE TABLE "r:task.signoff" ({kit}, task, reviewer, state, note, by, key)')
    for t in ("project.project", "concept.concept", "task.task"):
        db.execute(f'CREATE TABLE "h:{t}" (id TEXT, revision INTEGER, ts REAL, actor TEXT, op TEXT, data TEXT)')
    band = "b" * 32
    db.execute('INSERT INTO "r:project.project" VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               ("r_aaaaaaaaaaaaaaaa", band, 2, 100.0, 150.0, None, "agent:made-up", None, "Shed", "shed", "Build a shed.",
                "active", json.dumps(["woodwork"]), None))
    db.execute('INSERT INTO "r:concept.concept" VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               ("r_cccccccccccccccc", band, 1, 90.0, 90.0, None, "agent:made-up", None, "Woodwork", "woodwork",
                "Measure twice.", json.dumps(["carpenter"]), None, "experts", "normal", None))
    claims = [{"actor": "agent:made-up", "person": "person:pat", "session": "s1", "since": 120.0}]
    links = [{"kind": "url", "ref": "https://example.invalid/plan", "relation": "evidence", "note": "", "by": "agent:made-up",
              "when": 130.0}]
    db.execute('INSERT INTO "r:task.task" VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               ("r_tttttttttttttttt", band, 3, 110.0, 140.0, None, "agent:made-up", "person:pat", "Floor laid", "floor",
                "Joists first.", "r_aaaaaaaaaaaaaaaa", None, "in_progress", json.dumps(["level"]), None, None, None,
                json.dumps(["shed"]), json.dumps(claims), json.dumps(links)))
    db.execute('INSERT INTO "r:task.task" VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               ("r_uuuuuuuuuuuuuuuu", band, 2, 111.0, 160.0, 160.0, "person:pat", None, "Old idea", None, None,
                None, "r_tttttttttttttttt", "cancelled", None, None, None, None, None, None, None))
    db.execute('INSERT INTO "r:task.comment" VALUES (?,?,?,?,?,?,?,?,?,?)',
               ("r_mmmmmmmmmmmmmmmm", band, 1, 135.0, 135.0, None, "system", None, "r_tttttttttttttttt", "Wood arrived."))
    for row in (("r_aaaaaaaaaaaaaaaa", 1, 100.0, "agent:made-up", "create", {"title": "Shed"}),
                ("r_aaaaaaaaaaaaaaaa", 2, 150.0, "agent:made-up", "update", {"title": "Shed", "concepts": ["woodwork"]}),
                ("r_cccccccccccccccc", 1, 90.0, "agent:made-up", "create", {"title": "Woodwork"}),
                ("r_tttttttttttttttt", 1, 110.0, "agent:made-up", "create", {"title": "Floor"}),
                ("r_tttttttttttttttt", 2, 120.0, "agent:made-up", "update", {"title": "Floor"}),
                ("r_tttttttttttttttt", 3, 140.0, "agent:made-up", "update", {"title": "Floor laid"}),
                ("r_uuuuuuuuuuuuuuuu", 1, 111.0, "person:pat", "create", {"title": "Old idea"}),
                ("r_uuuuuuuuuuuuuuuu", 2, 160.0, "person:pat", "archive", {"title": "Old idea"})):
        table = {"r_a": "project.project", "r_c": "concept.concept"}.get(row[0][:3], "task.task")
        db.execute(f'INSERT INTO "h:{table}" VALUES (?,?,?,?,?,?)', (*row[:5], json.dumps(row[5])))
    db.commit()
    db.close()


def importer(hub):
    folder = hub.plugins.root / hub._db.execute("SELECT folder FROM plugins WHERE name = 'tasks'").fetchone()[0]
    spec = importlib.util.spec_from_file_location("tasks_import05_test", folder / "import05.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    system = hub.auth.system
    return module, Call(hub, "tasks", {"user": system, "token": None}, system, None)


def test_importer_keeps_ids_history_and_runs_twice(rig, tmp_path):
    asyncio.run(_importer_keeps_ids_history_and_runs_twice(rig, tmp_path))


async def _importer_keeps_ids_history_and_runs_twice(rig, tmp_path):
    live = tmp_path / "live"
    live_file(live / "data" / "records.db")
    module, call = importer(rig.hub)
    assert (DEFAULTS / "tasks" / "import05.py").is_file()

    dry = module.run(call, live, True, {})
    assert dry["task.task"] == {"live": 2, "new": 2, "skipped": 0} and dry["task.signoff"] == {"live": 0, "new": 0, "skipped": 0}
    assert await rig.ok("task.list", archived=True) == [] and await rig.ok("task.list") == []      # a dry run writes nothing

    ids = {}
    first = module.run(call, live, False, ids)
    assert {t: first[t] for t in first if t != "notes"} == {
        "project.project": {"live": 1, "new": 1, "skipped": 0}, "project.project.history": {"live": 2, "new": 2, "skipped": 0},
        "concept.concept": {"live": 1, "new": 1, "skipped": 0}, "concept.concept.history": {"live": 1, "new": 1, "skipped": 0},
        "task.task": {"live": 2, "new": 2, "skipped": 0}, "task.task.history": {"live": 5, "new": 5, "skipped": 0},
        "task.comment": {"live": 1, "new": 1, "skipped": 0}, "task.signoff": {"live": 0, "new": 0, "skipped": 0}}
    assert set(ids) == {"r_aaaaaaaaaaaaaaaa", "r_cccccccccccccccc", "r_tttttttttttttttt", "r_uuuuuuuuuuuuuuuu",
                        "r_mmmmmmmmmmmmmmmm"}

    t = await rig.ok("task.get", id="r_tttttttttttttttt")      # the live id, unchanged
    assert {k: t[k] for k in ("revision", "created", "updated", "creator", "person", "project", "criteria", "tags")} == {
        "revision": 3, "created": 110.0, "updated": 140.0, "creator": "agent:made-up", "person": "person:pat",
        "project": "r_aaaaaaaaaaaaaaaa", "criteria": ["level"], "tags": ["shed"]}
    assert t["claims"][0]["actor"] == "agent:made-up" and t["links"][0]["ref"] == "https://example.invalid/plan"
    assert [h["revision"] for h in await rig.ok("task.history", id="r_tttttttttttttttt")] == [1, 2, 3]
    assert [x["id"] for x in await rig.ok("task.list", archived=True)] == ["r_uuuuuuuuuuuuuuuu"]
    assert [x["text"] for x in await rig.ok("task.comment.list", where={"task": "r_tttttttttttttttt"})] == ["Wood arrived."]
    assert (await rig.ok("concept.pool", concepts=["woodwork"]))["roles"] == ["carpenter"]

    # Work goes on from the imported state: the next write is revision 4.
    claimed = await rig.ok("task.claim", agent=True, id="r_tttttttttttttttt")
    assert claimed["task"]["revision"] == 4 and claimed["also_claimed_by"] == ["agent:made-up"]

    def kept():
        return rig.hub._db.execute("SELECT guid, type, title, body, updated_at FROM records ORDER BY guid").fetchall()
    before = [tuple(r) for r in kept()]
    second = module.run(call, live, False, {})
    assert all(n["new"] == 0 and n["skipped"] == n["live"] for k, n in second.items() if k != "notes")
    assert [tuple(r) for r in kept()] == before                       # the second run changed nothing


def test_importer_says_what_live_lacks(rig, tmp_path):
    live = tmp_path / "live"
    (live / "data").mkdir(parents=True)
    sqlite3.connect(live / "data" / "records.db").close()
    module, call = importer(rig.hub)
    got = module.run(call, live, False, {})
    assert got["task.task"] == {"live": 0, "new": 0, "skipped": 0} and "live has no table r:task.task" in got["notes"]
    with pytest.raises(Exception) as refused:
        module.run(call, tmp_path / "nowhere", True, {})
    assert "No live records" in str(refused.value)


def test_pages_are_served(rig):
    plugin = {p["name"]: p for p in rig.hub.plugins.list()}["tasks"]
    assert plugin["site"]
    for file in ("site/tasks.js", "site/projects.js"):
        text = (DEFAULTS / "tasks" / file).read_text()
        assert "export default" in text and "call('hub', 'task.list'" in text


# ------------------------------------------------------------------ the pages, in headless Chrome

def test_the_tasks_and_projects_pages(tmp_path):
    from test_site_dock import CHROME
    if CHROME is None:
        pytest.skip("no Chrome to drive the page with")
    asyncio.run(_pages(tmp_path))


async def _pages(tmp_path):
    import yarl
    from test_site import browser, login
    from test_site_dock import Chrome
    hub = Hub(tmp_path / "hub")
    host, port = await hub.serve("127.0.0.1", 0)
    base = f"http://{host}:{port}"
    alice = hub.auth.create_user("Alice", "correct horse", first=True)["guid"]

    async def ok(cap, **args):
        reply = await hub.call("hub", cap, args, "a test of the tasks pages", user=alice)
        assert reply["type"] == "result", reply
        return reply["result"]
    try:
        shed = await ok("project.create", title="Shed", concepts=["woodwork"])
        await ok("project.create", title="Garden")
        floor = await ok("task.create", title="Floor laid", project=shed["id"], body="Joists first.", criteria=["level"])
        await ok("task.create", title="Roof on", project=shed["id"], state="blocked")
        await ok("task.create", title="Bought wood", state="done")
        await ok("task.link", id=floor["id"], kind="url", ref="https://example.invalid/plan", note="the plan")
        await ok("task.comment", id=floor["id"], text="Wood arrived.")
        async with browser() as client:
            assert (await login(client, base, "Alice", "correct horse"))[0] == 200
            cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
        rows = "[...document.querySelectorAll('.tbl .tr')]"
        async with Chrome() as page:
            await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
            await page.cmd("Page.navigate", url=f"{base}/plugins/tasks/tasks")
            await page.until(f"{rows}.length === 2")                       # open tasks: not the done one
            assert json.loads(await page.js(f"JSON.stringify({rows}.map(r => r.querySelector('.cell-title').textContent))")) \
                == ["Floor laid", "Roof on"]          # last changed first (the link)
            await page.js(f"{rows}.find(r => r.textContent.includes('Floor laid')).click()")
            await page.until("document.body.textContent.includes('Wood arrived.')")
            text = await page.js("document.querySelector('.wrap').textContent")
            assert "Joists first." in text and "level" in text and "the plan" in text
            await page.js("(() => { const i = document.querySelector('input[aria-label=\"Add a comment\"]'); i.value = 'Level checked.';"
                          " i.dispatchEvent(new Event('input')); })()")
            await page.js("document.querySelector('form button[type=submit]').click()")
            await page.until("document.body.textContent.includes('Level checked.')")
            said = await ok("task.comment.list", where={"task": floor["id"]}, order="created")
            assert [c["text"] for c in said] == ["Wood arrived.", "Level checked."] and said[1]["creator"] == "person:Alice"
            await page.js("(() => { const s = document.querySelector('select[aria-label=\"Which tasks\"]'); s.value = 'done';"
                          " s.dispatchEvent(new Event('change')); })()")
            await page.until(f"{rows}.length === 1 && {rows}[0].textContent.includes('Bought wood')")

            await page.cmd("Page.navigate", url=f"{base}/plugins/tasks/projects")
            # Both hub calls must have landed: `tasks` starts [] (projects.js), so the counts read
            # before task.list answers are 0. Wait on the page's own data, not a sleep.
            await page.until(f"{rows}.length === 2 && document.querySelector('.callout.bad') === null"
                            f" && [...{rows}].filter(r => r.children[2].textContent.trim() === '0').length === 1")
            counts = json.loads(await page.js(f"JSON.stringify({rows}.map(r => [...r.children].map(c => c.textContent.trim())))"))
            assert {c[0]: c[2] for c in counts} == {"Shed": "2", "Garden": "0"}
            await page.js(f"{rows}.find(r => r.textContent.includes('Shed')).click()")
            await page.until("document.body.textContent.includes('woodwork') && document.body.textContent.includes('Roof on')")
    finally:
        await hub.stop_serving()
        hub.close()
