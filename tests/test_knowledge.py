"""Knowledge, the shared wiki, on Rook Core (cutover brief P2): the live band's plugin ported, with its
caps, arguments and replies (origin/live rook/plugins/knowledge), its page, skills kept as pages, and the
importer that brings the live hub's pages over at the cutover.

1. The caps on a real hub, as a person and as an agent: create, get (links both ways, children,
   missing), search, update with revisions, sources and citations, link, review, archive, list,
   history; what each refuses; everything kept across a restart.
2. agent.skill reads a knowledge page of kind skill when no plugin ships the skill.
3. The importer, on a made-up copy in the live records kit's own tables: every page with its
   revisions, sources, links, folders and the kit's other columns; idempotent; a taken slug noted.
   Search after the import ranks as the live copy's own FTS5 index does.
4. The page in headless Chrome: the tree, a page, search, a new page, review, at phone width too.

Every fixture is made up."""

import asyncio
import importlib.util
import json
import sqlite3
import time

import pytest
import yarl

from rook_hub import Hub, records
from rook_hub.library import Call
from test_site import browser, login
from test_site_dock import CHROME, Chrome

WHY = "a test of the knowledge plugin"


class Rig:
    def __init__(self, tmp_path):
        self.path = tmp_path / "hub"

    def open(self):
        self.hub = Hub(self.path, vault_key=bytes(32))
        users = self.hub.auth.list_users()
        self.alice = users[0]["guid"] if users else self.hub.auth.create_user("Alice", "a password", first=True)["guid"]
        return self

    async def call(self, cap, token=None, **args):
        actor = {"token": token} if token else {"user": self.alice}
        return await self.hub.call("hub", cap, args, WHY, **actor)

    async def ok(self, cap, token=None, **args):
        reply = await self.call(cap, token, **args)
        assert reply["type"] == "result", reply
        return self.hub.joined(reply)

    async def refused(self, cap, code, **args):
        reply = await self.call(cap, **args)
        assert reply["type"] == "error" and reply["code"] == code and reply["next"], reply
        return reply["message"]


# --------------------------------------------------------------------------------- 1. the caps

def test_the_wiki_caps_as_the_live_band_has_them(tmp_path):
    async def body():
        rig = Rig(tmp_path).open()
        caps = {c["name"]: c for c in rig.hub.plugins.descriptors() if c["name"].startswith("knowledge.")}
        assert sorted(caps) == ["knowledge.archive", "knowledge.create", "knowledge.get", "knowledge.history",
                                "knowledge.link", "knowledge.list", "knowledge.review", "knowledge.search",
                                "knowledge.update"]
        assert set(caps["knowledge.create"]["schema"]["properties"]) == {"title", "body", "slug", "kind", "parent", "tags", "sources"}
        assert set(caps["knowledge.update"]["schema"]["properties"]) == {"id", "revision", "title", "body", "slug", "kind",
                                                                        "parent", "tags", "sources"}
        assert set(caps["knowledge.link"]["schema"]["properties"]) == {"id", "kind", "ref", "key", "quote", "note", "remove"}
        assert set(caps["knowledge.list"]["schema"]["properties"]) == {"where", "archived", "limit", "offset", "order"}

        home = await rig.ok("knowledge.create", title="Home Lab", kind="summary", body="Start here.")
        assert home["slug"] == "home-lab" and home["revision"] == 1 and home["id"].startswith("r_")
        assert home["creator"] == home["person"] == "person:Alice" and home["archived"] is None
        assert home["tags"] == [] and home["sources"] == [] and home["verification"] is None
        # A page cites its source; the hub stamps who added it and when.
        note = await rig.ok("knowledge.create", title="Backups run nightly", parent="home-lab", tags=["ops"],
                            body="Backups run at 02:00[^said]. See [[home-lab]] and [[restore-drill]].",
                            sources=[{"key": "said", "kind": "user", "quote": "backups go at two"}])
        assert note["parent"] == home["id"] and note["kind"] == "observation"
        assert note["sources"][0]["by"] == "person:Alice" and note["sources"][0]["when"] > 0
        assert "[^said]" in note["body"]
        # get: links out (and missing), backlinks, children; by id or slug.
        got = await rig.ok("knowledge.get", id="home-lab")
        assert got["backlinks"] == [{"id": note["id"], "slug": note["slug"], "title": note["title"]}]
        assert got["children"] == got["backlinks"] and got["links_out"] == [] and "missing" not in got
        got = await rig.ok("knowledge.get", id=note["id"])
        assert [x["slug"] for x in got["links_out"]] == ["home-lab"] and got["missing"] == ["restore-drill"]
        # Refusals, each saying what to do next.
        assert "[^nope]" in await rig.refused("knowledge.create", "bad_args", title="X", body="Says so[^nope].")
        assert "already used" in await rig.refused("knowledge.create", "slug_taken", title="Again", slug="home-lab")
        assert "does not take" in await rig.refused("knowledge.list", "bad_args", bogus=1)
        assert "needs revision" in await rig.refused("knowledge.update", "bad_args", id="home-lab")
        await rig.refused("knowledge.create", "bad_args", title="Y", kind="rumour")
        await rig.refused("knowledge.create", "bad_args", title="Y", slug="Not A Slug")
        await rig.refused("knowledge.create", "bad_args", title="Y", sources=[{"key": "a"}])
        await rig.refused("knowledge.get", "unknown_page", id="nowhere")
        # The same title again gets the next free slug.
        assert (await rig.ok("knowledge.create", title="Home Lab"))["slug"] == "home-lab-2"

        # update: needs the current revision; sources merge by key; a page never sits under itself.
        assert "revision 1" in await rig.refused("knowledge.update", "changed", id="home-lab", revision=7, title="Z")
        await rig.refused("knowledge.update", "bad_args", id="home-lab", revision=1, parent=note["id"])
        up = await rig.ok("knowledge.update", id=note["id"], revision=1, body="Backups run at 03:00[^said][^log].",
                          sources=[{"key": "said", "kind": "user", "quote": "backups go at three"},
                                   {"key": "log", "kind": "journal", "ref": "j_123"}])
        assert up["revision"] == 2 and [s["key"] for s in up["sources"]] == ["said", "log"]
        assert up["sources"][0]["quote"] == "backups go at three"
        moved = await rig.ok("knowledge.update", id=note["id"], revision=2, parent="")
        assert moved["parent"] is None and moved["revision"] == 3

        # link: add a source without the body; remove refuses while the body still cites it.
        linked = await rig.ok("knowledge.link", id=note["id"], kind="commit", ref="abc123")
        assert linked["revision"] == 4 and linked["sources"][-1]["ref"] == "abc123" and set(linked) == {"id", "slug", "revision", "sources"}
        await rig.refused("knowledge.link", "still_cited", id=note["id"], kind="journal", key="log", remove=True)
        assert (await rig.ok("knowledge.link", id=note["id"], kind="commit", ref="abc123", remove=True))["revision"] == 5
        await rig.refused("knowledge.link", "no_such_source", id=note["id"], kind="commit", ref="abc123", remove=True)
        await rig.refused("knowledge.link", "bad_args", id=note["id"], kind="commit")

        # review: who and when kept; as an agent, the creator names the agent's token.
        reviewed = await rig.ok("knowledge.review", id="home-lab", verdict="disputed", note="Out of date.")
        assert (reviewed["verification"], reviewed["review_note"], reviewed["reviewed_by"]) == ("disputed", "Out of date.", "person:Alice")
        token = rig.hub.auth.mint("agent", user=rig.alice)
        made = await rig.ok("knowledge.create", token=token, title="Agent notes")
        assert made["creator"].startswith("agent:") and made["person"] == "person:Alice"

        # search: every word must match, best first (bm25 over title and body), archived left out.
        assert [p["slug"] for p in await rig.ok("knowledge.search", query="backups 03")] == [note["slug"]]
        assert await rig.ok("knowledge.search", query="backups nothing") == []
        await rig.refused("knowledge.search", "bad_args", query="   ")
        # archive and restore, with the revision; list sees each side.
        page = await rig.ok("knowledge.get", id=note["id"])
        gone = await rig.ok("knowledge.archive", id=note["id"], revision=page["revision"])
        assert gone["archived"] and await rig.ok("knowledge.search", query="backups") == []
        assert [p["id"] for p in await rig.ok("knowledge.list", archived=True)] == [note["id"]]
        assert note["id"] not in [p["id"] for p in await rig.ok("knowledge.list")]
        back = await rig.ok("knowledge.archive", id=note["id"], revision=gone["revision"], restore=True)
        assert back["archived"] is None
        # list: no limit of its own; where, order, offset and limit as the kit took them.
        everything = await rig.ok("knowledge.list")
        assert len(everything) == 4 and everything[0]["id"] == note["id"]          # -updated first
        assert [p["slug"] for p in await rig.ok("knowledge.list", where={"kind": "summary"})] == ["home-lab"]
        assert [p["slug"] for p in await rig.ok("knowledge.list", order="slug", limit=2, offset=1)] == ["backups-run-nightly", "home-lab"]
        await rig.refused("knowledge.list", "bad_args", where={"colour": "red"})
        # history: one snapshot per write, in order, with who did it.
        history = await rig.ok("knowledge.history", id=note["id"])
        assert [h["op"] for h in history] == ["create", "update", "update", "update", "update", "archive", "restore"]
        assert [h["revision"] for h in history] == list(range(1, 8)) and history[0]["actor"] == "person:Alice"
        assert history[0]["data"]["body"].startswith("Backups run at 02:00")
        rig.hub.close()

        # Everything is kept across a restart: the index is read back from the records.
        rig.open()
        again = await rig.ok("knowledge.get", id=note["slug"])
        assert again["revision"] == 7 and again["sources"] == back["sources"]
        assert [p["slug"] for p in await rig.ok("knowledge.search", query="backups 03")] == [note["slug"]]
        assert len(await rig.ok("knowledge.history", id=note["id"])) == 7
        rig.hub.close()
    asyncio.run(body())


# ------------------------------------------------------------------------- 2. skills as pages

def test_agent_skill_reads_a_skill_page(tmp_path):
    async def body():
        rig = Rig(tmp_path).open()
        await rig.ok("knowledge.create", title="Water the plants", slug="water-plants", kind="skill",
                     body="1. Check the soil.\n2. Water.")
        await rig.ok("knowledge.create", title="Plants", slug="plants", body="Not a skill.")
        assert await rig.ok("agent.skill", name="water-plants") == {
            "name": "water-plants", "description": "Water the plants", "text": "1. Check the soil.\n2. Water.",
            "page": "water-plants"}
        reply = await rig.call("agent.skill", name="plants")
        assert reply["type"] == "error" and reply["code"] == "unknown_skill"
        # A skill a plugin ships still comes first, as before.
        assert (await rig.ok("agent.skill", name="wiki-sweep"))["description"].startswith("Sweep the knowledge wiki")
        rig.hub.close()
    asyncio.run(body())


# -------------------------------------------------------------------------- 3. the importer

KIT_FIELDS = {"title": {"type": "str", "required": True}, "slug": {"type": "str", "unique": True},
              "body": {"type": "markdown"}, "kind": {"type": "str"}, "parent": {"type": "ref", "to": "knowledge.knowledge"},
              "tags": {"type": "list"}, "sources": {"type": "list"}, "verification": {"type": "str"},
              "review_note": {"type": "str"}, "reviewed_by": {"type": "str"}, "reviewed_at": {"type": "float"},
              "legacy": {"type": "map"}}
BAND = "0123456789abcdef0123456789abcdef"


def live_copy(folder, pages):
    """A made-up copy of a live hub, as copy_live.py writes one: data/records.db in the records kit's
    own tables (r: rows, h: one snapshot per write, f: its FTS5 index over title and body, kit_refs,
    kit_schema). `pages` are dicts of the kit's columns; each gets one snapshot per revision."""
    (folder / "data").mkdir(parents=True)
    db = sqlite3.connect(folder / "data" / "records.db")
    cols = ["id", "band", "revision", "created", "updated", "archived", "creator", "person", *KIT_FIELDS]
    db.executescript(f"""
        CREATE TABLE kit_schema (type TEXT PRIMARY KEY, fields TEXT, search TEXT);
        CREATE TABLE kit_refs (src TEXT, src_id TEXT, field TEXT, dst TEXT, dst_id TEXT, band TEXT, private_creator TEXT);
        CREATE TABLE "r:knowledge.knowledge" ({", ".join(f'"{c}"' for c in cols)});
        CREATE TABLE "h:knowledge.knowledge" (id TEXT, revision INTEGER, ts REAL, actor TEXT, op TEXT, data TEXT,
                                             PRIMARY KEY (id, revision));
        CREATE VIRTUAL TABLE "f:knowledge.knowledge" USING fts5(id UNINDEXED, title, body);""")
    db.execute("INSERT INTO kit_schema VALUES ('knowledge.knowledge', ?, ?)", (json.dumps(KIT_FIELDS), '["title", "body"]'))
    for p in pages:
        row = {c: p.get(c) for c in cols} | {"band": BAND}
        for c in ("tags", "sources", "legacy"):
            row[c] = None if row[c] is None else json.dumps(row[c], sort_keys=True)
        db.execute(f'INSERT INTO "r:knowledge.knowledge" VALUES ({", ".join("?" * len(cols))})', [row[c] for c in cols])
        db.execute('INSERT INTO "f:knowledge.knowledge" (id, title, body) VALUES (?, ?, ?)', (p["id"], p["title"], p["body"]))
        for n in range(1, p["revision"] + 1):
            data = {f: p.get(f) for f in KIT_FIELDS if f != "legacy"} | {"body": f"{p['body']} (revision {n})"}
            db.execute('INSERT INTO "h:knowledge.knowledge" VALUES (?, ?, ?, ?, ?, ?)',
                       (p["id"], n, p["created"] + n, p["creator"], "create" if n == 1 else "update", json.dumps(data, sort_keys=True)))
        if p.get("parent"):
            db.execute("INSERT INTO kit_refs VALUES ('knowledge.knowledge', ?, 'parent', 'knowledge.knowledge', ?, ?, NULL)",
                       (p["id"], p["parent"], BAND))
    db.commit()
    db.close()


def made_up_pages():
    base = 1_790_000_000.0
    page = lambda n, title, slug, body, **more: {"id": f"r_{n:016x}", "revision": 1, "created": base + n, "updated": base + n + 0.5,
                                                 "archived": None, "creator": "agent.claude.web", "person": None,
                                                 "title": title, "slug": slug, "body": body, "kind": "fact", "tags": [],
                                                 "sources": [], **more}
    return [
        page(1, "Garden", "garden", "Everything about the garden.", kind="summary", revision=3,
             verification="verified", reviewed_by="person:alex", reviewed_at=base + 9),
        page(2, "Tomatoes", "tomatoes", "Tomatoes like sun[^s]. See [[garden]] and [[compost]].", parent="r_0000000000000001",
             tags=["veg", "summer"], sources=[{"key": "s", "kind": "user", "quote": "full sun", "by": "person:alex", "when": base}],
             revision=2),
        page(3, "Compost", "compost", "Turn the compost weekly; tomatoes love it.", parent="r_0000000000000001",
             legacy={"from": "0.4", "score": 3}),
        page(4, "Old shed", "old-shed", "The shed was taken down.", archived=base + 50, kind="observation"),
        page(5, "Watering", "watering", "Water tomatoes at dawn, tomatoes tomatoes.", parent="r_0000000000000002",
             kind="procedure", revision=2),
        page(6, "Planting calendar", "planting-calendar", "Sow in spring.", kind="skill"),
    ]


def importer(hub):
    """The importer as the entry command (brief I1) finds it: import05.py in the installed plugin's folder."""
    path = next(hub.state_dir.glob("plugins/knowledge*/import05.py"))
    spec = importlib.util.spec_from_file_location("knowledge_import05", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def import_once(path, live, dry_run):
    hub = Hub(path, vault_key=bytes(32))
    try:
        call = Call(hub, "knowledge", {"user": hub.auth.system, "token": None}, hub.auth.system, None)
        ids = {}
        return importer(hub).run(call, live, dry_run, ids), ids
    finally:
        hub.close()


def test_the_importer_brings_every_page_once(tmp_path):
    pages = made_up_pages()
    live = tmp_path / "live"
    live_copy(live, pages)
    hub_path = tmp_path / "hub"

    # A page made on the new hub first takes a slug a live page has: that live page is noted, not imported.
    async def first():
        rig = Rig(tmp_path).open()
        await rig.ok("knowledge.create", title="Planting calendar")
        rig.hub.close()
    asyncio.run(first())

    dry, ids = import_once(hub_path, live, True)
    assert dry["knowledge"] == {"live": 6, "new": 5, "skipped": 1} and ids == {}
    assert dry["knowledge-revision"] == {"live": 10, "new": 9, "skipped": 1}
    assert len(dry["notes"]) == 1 and "planting-calendar" in dry["notes"][0]
    done, ids = import_once(hub_path, live, False)
    assert done == dry and sorted(ids) == [p["id"] for p in pages[:5]]
    again, ids2 = import_once(hub_path, live, False)
    assert again["knowledge"] == {"live": 6, "new": 0, "skipped": 6} and ids2 == ids
    assert again["knowledge-revision"] == {"live": 10, "new": 0, "skipped": 10}

    async def check():
        rig = Rig(tmp_path).open()
        for p in pages[:5]:
            got = await rig.ok("knowledge.get", id=p["id"])
            for f in ("id", "revision", "created", "updated", "archived", "creator", "person", "title", "slug", "body",
                      "kind", "parent", "tags", "sources", "verification", "reviewed_by", "reviewed_at"):
                assert got[f] == p.get(f), (p["id"], f)
            history = await rig.ok("knowledge.history", id=p["id"])
            assert [h["revision"] for h in history] == list(range(1, p["revision"] + 1))
            assert history[-1]["data"]["body"].endswith(f"(revision {p['revision']})") and history[0]["actor"] == p["creator"]
        garden = await rig.ok("knowledge.get", id="garden")
        assert {c["slug"] for c in garden["children"]} == {"tomatoes", "compost"}
        assert [b["slug"] for b in garden["backlinks"]] == ["tomatoes"]
        tomatoes = await rig.ok("knowledge.get", id="tomatoes")
        assert "missing" not in tomatoes and [x["slug"] for x in tomatoes["links_out"]] == ["garden", "compost"]
        assert [p["slug"] for p in await rig.ok("knowledge.list", archived=True)] == ["old-shed"]
        record = next(r for r in records.search(rig.hub, "knowledge") if r["body"]["id"] == pages[2]["id"])
        assert record["body"]["attrs"] == {"legacy": {"from": "0.4", "score": 3}} and record["body"]["from05"] == pages[2]["id"]
        # Search finds what the live copy's own index finds (title and body, archived left out); the
        # page not imported aside. Its order is bm25's, as live's: the real copy's proof is in the PR.
        live_db = sqlite3.connect(f"file:{live}/data/records.db?mode=ro", uri=True)
        for query in ("tomatoes", "garden", "the"):
            want = [r[0] for r in live_db.execute(
                'SELECT r.id FROM "f:knowledge.knowledge" f JOIN "r:knowledge.knowledge" r ON r.id = f.id '
                'WHERE "f:knowledge.knowledge" MATCH ? AND r.archived IS NULL ORDER BY bm25("f:knowledge.knowledge")',
                (f'"{query}"',))]
            have = [p["id"] for p in await rig.ok("knowledge.search", query=query) if p["id"] in {x["id"] for x in pages[:5]}]
            assert have, query
            assert set(have) == set(want) - {pages[5]["id"]}, query
        live_db.close()
        # An imported page is edited as any other, keeping its live id and its import mark.
        edited = await rig.ok("knowledge.update", id="tomatoes", revision=2, body="Tomatoes like sun[^s], lots.")
        assert edited["revision"] == 3 and len(await rig.ok("knowledge.history", id="tomatoes")) == 3
        assert edited["id"] == pages[1]["id"]
        assert next(r for r in records.search(rig.hub, "knowledge") if r["body"]["id"] == edited["id"])["body"]["from05"] == edited["id"]
        rig.hub.close()
    asyncio.run(check())


# ------------------------------------------------------------------------------- 4. the page

@pytest.mark.skipif(CHROME is None, reason="no Chrome to drive the page with")
def test_the_knowledge_page_in_a_browser(tmp_path):
    async def body():
        hub = Hub(tmp_path / "hub", vault_key=bytes(32))
        host, port = await hub.serve("127.0.0.1", 0)
        base = f"http://{host}:{port}"
        alice = hub.auth.create_user("Alice", "correct horse", first=True)["guid"]

        async def ok(cap, **args):
            reply = await hub.call("hub", cap, args, WHY, user=alice)
            assert reply["type"] == "result", reply
            return reply["result"]
        home = await ok("knowledge.create", title="Home Lab", kind="summary", body="Start at **here**. See [[backups]].")
        await ok("knowledge.create", title="Backups", slug="backups", parent=home["id"], body="Nightly[^a].",
                 sources=[{"key": "a", "kind": "user", "quote": "every night"}])
        await ok("knowledge.create", title="Printers", body="The printer is upstairs.")
        await ok("agent.setup", done=True)            # first-run setup is not what this test is about
        try:
            async with browser() as client:
                assert (await login(client, base, "Alice", "correct horse"))[0] == 200
                cookie = client.cookie_jar.filter_cookies(yarl.URL(base))["rook_session"].value
            async with Chrome() as page:
                await page.cmd("Network.setCookie", name="rook_session", value=cookie, url=base)
                await page.cmd("Page.navigate", url=base + "/plugins/knowledge/knowledge")
                # The home view: counts, the sections, the tree with a folder (Home Lab holds Backups).
                await page.until("document.querySelectorAll('.kn-tree-item').length === 2")
                assert "3 pages" in await page.js("document.querySelector('.kn-page .kn-meta').textContent")
                assert await page.js("[...document.querySelectorAll('.kn-sections .kn-card strong')].map(e => e.textContent)") == ["Home Lab"]
                # Open a page from the tree: breadcrumbs, its body as text, the link, the subpage.
                await page.js("[...document.querySelectorAll('.kn-tree-item')].find(b => b.textContent.includes('Home Lab')).click(); true")
                await page.until("document.querySelector('.kn-page h1') && document.querySelector('.kn-page h1').textContent === 'Home Lab'")
                assert "p=home-lab" in await page.js("location.search")
                assert await page.js("document.querySelector('.kn-md strong').textContent") == "here"
                assert await page.js("[...document.querySelectorAll('.kn-page h2')].map(h => h.textContent)") == ["Subpages"]
                await page.js("document.querySelector('.kn-md a.kn-ref').click(); true")
                await page.until("document.querySelector('.kn-page h1').textContent === 'Backups'")
                assert await page.js("[...document.querySelectorAll('.kn-page h2')].map(h => h.textContent)") == ["What links here", "Sources"]
                assert "every night" in await page.js("document.querySelector('.kn-table').textContent")
                await page.shot("knowledge-page.png")
                # Verify it from the page; the hub keeps who did.
                await page.js("[...document.querySelectorAll('.kn-review button')].find(b => b.textContent.includes('Verify')).click(); true")
                await page.until("!!document.querySelector('.kn-review-verified, .kn-error')")
                assert not await page.js("document.querySelector('.kn-error') && document.querySelector('.kn-error').textContent"), \
                    await page.js("document.querySelector('.kn-error').textContent")
                assert (await ok("knowledge.get", id="backups"))["reviewed_by"] == "person:Alice"
                # Search, then a new page through the dialog.
                await page.js("const q = document.querySelector('.kn-tools input[type=search]'); q.value = 'printer'; "
                              "q.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter'})); true")
                await page.until("[...document.querySelectorAll('.kn-index-item')].map(b => b.textContent).join() === 'Printers'")
                await page.js("document.querySelector('.kn-add').click(); true")
                await page.until("!!document.querySelector('dialog.kn-dialog[open]')")
                await page.js("const d = document.querySelector('dialog.kn-dialog'); d.querySelector('[name=title]').value = 'Router'; "
                              "d.querySelector('[name=body]').value = 'Reboot it monthly.'; d.querySelector('form').requestSubmit(); true")
                await page.until("document.querySelector('.kn-page h1').textContent === 'Router'")
                assert (await ok("knowledge.get", id="router"))["body"] == "Reboot it monthly."
                # A pin keeps the page: the address names it.
                await page.cmd("Page.navigate", url=base + "/plugins/knowledge/knowledge?p=backups")
                await page.until("document.querySelector('.kn-page h1') && document.querySelector('.kn-page h1').textContent === 'Backups'")
                # At phone width the page list folds above the page.
                await page.cmd("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=2, mobile=True)
                await page.until("!!document.querySelector('#dock-phone') && getComputedStyle(document.querySelector('#dock-phone')).display !== 'none'")
                if await page.js("document.body.classList.contains('dock-open')"):       # the phone shows the chat first
                    await page.js("document.querySelector('#dock-phone').click(); true")
                    await page.until("!document.body.classList.contains('dock-open')")
                await page.until("getComputedStyle(document.querySelector('.kn-side-toggle')).display !== 'none'")
                assert await page.js("getComputedStyle(document.querySelector('.kn-side-body')).display") == "none"
                assert await page.js("document.documentElement.scrollWidth <= innerWidth + 1")
                await page.shot("knowledge-phone.png")
                assert page.errors == [], page.errors
        finally:
            await hub.stop_serving()
            hub.close()
    asyncio.run(body())
