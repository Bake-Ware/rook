# Plugins

A plugin is how anything above core reaches Rook: tasks, knowledge, device drivers, and core's own caps too (PL7, K5). It is one folder with a manifest that says what runs at the hub, what runs on workers and what it adds to the site (PL3). Plugins add, never replace (PL1), and none hooks into routing, auth or the journal (PL2). The one opening Bake made (11 Dec, docs/cutover-signin-seam.md): a plugin may answer HTTP paths for which no core route exists (`plugin.http`) and check a person's name and password (`call.sign_in`), for sign-in plugins.

What is built so far: the manifest, installing from a folder, hot loading, the library a plugin's hub code uses (with settings, skills, calls to workers, ordered work and its own streams, brief HA2), the worker part for Python workers, pushed to them and hot loaded there, the site section (pages, settings sections, Vue components and shell files), and core's own caps as plugins installed by default. The house agent is not core (PLAN.md P5): it lives in the Rookie repo (https://github.com/Bake-Ware/rookie), whose plugins a hub gets with `plugin.install {path: "<Rookie checkout>/plugins/<name>"}`.

## The folder

```
notes/
  plugin.json     the manifest
  hub.py          the hub module (if the plugin runs at the hub)
  worker.py       the worker module for Python workers (if it runs on workers)
  SKILL.md        a skill (optional, PL5)
  ...             anything else the plugin ships
```

## The manifest: `plugin.json`

A JSON object (JSON, because the standard library reads it).

| Field | Type | Req. | Meaning |
|---|---|---|---|
| `name` | string | yes | Lowercase letters and digits, with hyphens between them (`notes`, `lg-tv`). It names the plugin on this hub. Installing a plugin with a name that is already installed replaces it. `core` is taken: it owns the `blob` and `config` record types. |
| `version` | string | yes | The plugin's version, free text (`1.0.0`). Shown by `plugin.list`. |
| `description` | string | no | What the plugin does, in a line or two: what `plugin.search` shows and looks in. |
| `hub` | object | no | What runs at the hub. See below. |
| `worker` | object | no | What runs on workers, by worker form. See below. |
| `site` | object | no | What it adds to the site: pages, settings sections, Vue components. See below. |
| `worker_config` | object | no | The settings its worker part reads from its section of a worker's config (`WORKER.config`), each name with a line saying what it is: `{"model": "the model when the agent names none (opus)"}`, or `{"line": "...", "secret": true}` for one best kept in the vault. A worker's card on the Workers page offers them by name (brief AP9, part 3). `plugin.list` gives them as `worker_config`. Install never refuses a plugin for it: an entry that is not one of those two forms is offered as nothing, and so is a `worker_config` that is not an object. |
| `unkept` | object | no | The caps whose results are file contents, each with the result's field that holds them: `{"file.read": "content"}` (Bake, 25 Dec 2026). The hub gives that field to whoever made the call and keeps it nowhere: the journal entry says "(file contents, not kept: 1,234 long)" in its place and keeps the rest, the size and the hash among it (`docs/journal.md`, "File contents"). A plugin lists only caps named after itself (`<plugin>.<something>`). It is for file contents: the file plugin's `file.read` and `file.bytes`. The one exception is `cameras.sound`, the sound of an answer to a question asked aloud (27 Dec 2026). `plugin.list` shows it. |
| `skill` | string | no | A file in the folder that teaches an agent how to set up and use the plugin (PL5). |
| `persistent_jobs` | list | no | The persistent jobs the plugin needs: work that runs for as long as the hub runs (a bot's connection, say). Each is `{"title", "description", "cap", "args"}`, `cap` one of the plugin's own hub caps, one that holds on and returns only when its work ends. Installing the plugin makes each as a job of the system owner with trigger `persistent`, unless the system owner has a job calling that cap; installing it again ends their running calls, so the new code's start in their place. They are jobs like any other: on the Jobs page and in `job.list` (with the plugin, and whether the call is running and since when), their runs in the journal, paused, un-paused and deleted as any job is. This is the only way a plugin runs something for as long as the hub runs (Bake, 10 Dec). See "Persistent jobs" below. |
| `guidance` | object | no | What the plugin tells the agents that use it (brief F1, part A), as data the hub hands out itself: `preface`, `debrief` and `worker` (each text) and `caps` (cap name to a hint, each text). Each text becomes one of the plugin's settings. See "Guidance" below. |

The hub refuses a manifest that is missing, is not JSON, or breaks any rule above, and the error says what to fix. Fields it does not know are kept and ignored.

### Persistent jobs

A job whose trigger is `persistent` (`match: {"event": "persistent"}`) has its one call kept running. The hub starts it when it starts serving, when the job is made or un-paused, and again whenever the call ends, ok or failed: at the next tick of the bus (a second) after a run that went well, and after a failed one, after the pause the worker link waits between its own tries (0.5 s, doubling while runs fail in a row, to 30 s; a run that lasted 30 s starts the doubling again), for ever. Each run has its run ID, is journaled as the job's, and ends in `job.success` or `job.fail`, so a failing one costs one run a pause. Pausing or deleting the job ends its running call (`call_stopped`, naming who), and `job.cancel` on its run ends the call, which then starts again: a restart. `job.update` changes the next run, not the running one. An event named `persistent` matches no job. Nothing waits on a persistent job: the hub starts, links workers and serves calls whether one runs, fails or never returns.

A cap meant for one holds its work (a connection) and returns only when the work ends. When the call is stopped its handler is cancelled (`asyncio.CancelledError`), and should let that through.

### Guidance (brief F1, part A)

```json
"guidance": {
  "preface": "Before you touch the garden, read the garden skill.",
  "debrief": "Say which beds you watered.",
  "caps":    {"garden.water": "Water before noon."},
  "worker":  "This machine waters the garden."
}
```

Every field is optional and is text; there is no length cap or other bound. A manifest without the section behaves exactly as before. Install refuses a section of any other shape (`bad_manifest`). The hub reads it when the plugin loads, gathers every plugin's, and hands it out itself (`hub/rook_hub/guidance.py`); no model decides what is said.

- `preface` is said to every agent the hub starts (`agent.start`, brief F1 part B), after the house rules and before the task; `debrief` is asked of it once, when it is done. Both apply to the workers that loaded the plugin's worker part, or to every worker when the plugin has no `worker` section.
- `worker` is a note on those same workers: the door's `workers` tool shows it as `notes: [{plugin, text}]`.
- `caps` hints a cap the plugin serves itself: one of its hub caps, a cap of one of its drivers, or a cap its worker part added on a worker (each part's heartbeat report names the caps it added, docs/protocol.md). The door's `caps` tool shows it with the cap as `hint: {plugin, text}`, only where the plugin serves that cap. A hint on any other cap is kept as a setting and never shown.

**Each text is a setting of the plugin**, made from the manifest as it loads, so an author cannot leave it out: `guidance.preface`, `guidance.debrief`, `guidance.worker` and `guidance.cap.<cap>`, each `where: hub`, its default the manifest's text. A setting the plugin's code declares under one of those names is refused (`bad_plugin`). They are read and changed like any plugin setting (`setting.list` and `setting.set` with `plugin`, and the Settings page's Plugins section, under "Guidance"). What a person saved is the chosen value (`chosen`).

- A cap hint or worker note is used at once, at its default.
- A preface or debrief is used only once chosen: until then `setting.list` marks it `pending: true` and `plugin.list` gives its `text` as null. Saving it as it stands approves it (one click on the Settings page); saving an edit approves the edit. Setting it to null forgets it: pending again. There is no other approval, and it holds back only those words: the plugin works at once.
- A plugin update never replaces a chosen text. The default it was chosen against is kept beside it, and `setting.list` and `plugin.list` say `default_changed: true` when the plugin's default has changed since; the Settings page shows the mark and offers the new default.

In `setting.list` a guidance setting also has `guidance` (`preface`, `debrief`, `worker` or `cap`), `cap` for a hint, `default`, `pending` and `default_changed`. `plugin.list` gives a plugin with guidance a `guidance` list of `{key, guidance, cap?, text, default, chosen, pending, default_changed}`, `text` being what is used now; a plugin without one has no `guidance` field.

**House rules** are the hub owner's own, not a plugin's: the hub setting `house_rules` (`setting.set {key: house_rules, value}`, the Settings page's Hub section), blank by default. They are given at the end of the MCP door's `initialize` instructions ("House rules, from this hub's owner:") and at the head of every preface.

### `hub`: what runs at the hub (built)

```json
"hub": {"module": "hub.py"}
```

`module` names one Python file in the folder. The hub imports it inside its own process (plugin code is not sandboxed) and calls its `setup(plugin)`. Each load imports the file under a module name of its own, so one plugin cannot disturb another, and a reinstall gets fresh code.

```python
from rook_hub.library import Error        # optional: refuse a call, saying what to try next


def setup(plugin):
    plugin.record_type("note")             # this plugin owns record type "note" (K2)

    @plugin.cap("note.create", "Make a note with a title and some text.", {
        "type": "object", "required": ["title", "text"],
        "properties": {"title": {"type": "string"}, "text": {"type": "string"}}})
    def create(call, args):
        note = call.create("note", args["title"], body={"text": args["text"]})
        call.emit("note.created", {"note": note["guid"]})
        return {"note": note["moniker"]}
```

In `setup(plugin)` a plugin declares:

- **caps** with `@plugin.cap(name, description, schema)` on a function `handler(call, args)`. The name follows W3 (`note.create`). The description is one line and the schema is a JSON Schema object. The hub serves the cap like its own caps, so agents call it with worker `"hub"` and every call is journaled (L1). The handler returns any JSON value.
- **record types** with `plugin.record_type(name)`. The plugin owns them (K2).
- **HTTP paths** with `@plugin.http(path)` on `async handler(call, request)` (Bake, 11 Dec; docs/cutover-signin-seam.md; the default `signin` uses it for OAuth). The plugin answers `path` on the hub's own address, any method, with nobody signed in, but only where no core route exists: every path and method core answers stays core's (PL1). `call` is as the system owner; `request` is `{method, url, headers (lower-case names), body (bytes)}`; the handler returns `(status, body, headers)`, `body` bytes, a JSON value or None. Answers are never cached. A path another plugin already answers is refused at install (`path_taken`).

Each handler gets a `call`, the plugin library (PL6), which is the plugin's only way to records:

| Method | What it does |
|---|---|
| `call.user`, `call.token` | Who is calling: the user's GUID, and the token's GUID when an agent called. |
| `call.create(type, title, description="", body=None, owner=None)` | A record of a type the plugin owns. The caller is its creator (K1). |
| `call.get(record)`, `call.update(record, title=, description=, body=)`, `call.delete(record)` | Read, change and delete a record by GUID or moniker. |
| `call.search(type, text=None, limit=50)` | Records of one type the plugin owns (or `blob`), optionally holding every word of `text`. |
| `call.link(a, b)`, `call.unlink(a, b)`, `call.links(record)` | Links between records (K3). `links` shows only records the plugin may reach. |
| `call.store_blob(data, mime, title="", description="")`, `call.read_blob(record)` | Blobs (K3). |
| `call.emit(name, payload)` | Put an event on the bus, as the caller (PL1, J2). |
| `call.install_facts()` | What the installer wrote about this hub in `<data>/install.json` (brief HA4), as a dict, or None (brief HA3; Rookie's first-run setup reads it). |
| `call.sign_in(name, password)` | The person with this name and password, `{guid, moniker, name}`, checked as the site's login checks them (T4) and journaled as a login; else `Error`. For a sign-in plugin (docs/cutover-signin-seam.md). |
| `call.has_users()` | Whether any person is a user of this hub yet, not counting the system owner (brief HA3: the agents plugin's first load tells a new hub from one made before setup existed). |

Through `call` a plugin reaches only the records of the types it owns, plus blobs. Anything else is refused with `type_not_owned`. To refuse a call itself, a handler raises `Error(code, message, next_step)`. Any other exception becomes an error reply naming the plugin (`plugin_failed`), and the hub carries on (C3).

What the hub refuses at install, keeping nothing of the plugin (an install is all or nothing):

- hub code that fails to import, has no `setup`, or raises in `setup` (`plugin_load_failed`, `bad_plugin`);
- a cap whose name, description or schema breaks W3 (`bad_plugin`);
- a cap name the hub or another plugin already serves (`cap_taken`);
- a record type that core or another plugin already owns (`type_taken`).

A plugin that is installed again keeps its own cap names and record types, and its GUID and moniker (G1).

### More a hub plugin can do (brief HA2)

These were added to the plugin library so an agent such as Rookie's house agent could be a plugin (INVENTORY.md, section 5). They add to it; nothing above changed.

**Async caps.** A cap's handler may be `async def handler(call, args)`. The hub awaits it and goes on serving meanwhile; its result is checked as a plain one's is.

**Declared in `setup(plugin)`:**

| | |
|---|---|
| `plugin.setting(name, doc, where="hub", default=None)` | A setting the hub keeps for the plugin (0.5's plugin settings). `where="hub"` is one value for the hub; `where="person"` is each user's own. Never set, it reads as `default`. Agents and the site read and change it with `setting.list` and `setting.set` with `plugin` (below). |
| `plugin.skill(name, file)` | A skill: a markdown file in the plugin's folder, with an optional front matter of `description:` and `when:` lines between `---` lines (PL5). `agent.skill` (agent-runs) reads it, and an agent's prompt can list it by its description. |
| `@plugin.carry(name)` on `when(call)` | While `when` (sync or async) returns text, an agent that honours carried skills (Rookie's house agent) carries skill `name` in full in every turn after that text, as 0.5's setup brief did (its first-run setup uses it). `call` is as the person whose message the turn answers. None: not carried. |
| `@plugin.on_load` on `fn(call)` | Run once each time the plugin is loaded: at every hub start, and on every install or replace, after its caps are served. `call` is as the hub's system owner. It runs while the hub starts, so it is a plain function; one that raises is logged. |
| `plugin.folder` | The installed copy of the plugin's folder. |
| `plugin.data` | A folder of the plugin's own in the hub's data directory, `<data>/plugin-data/<plugin>` (brief MEM5; as `WORKER.data` is on a worker): made on first use, owner-only, kept across restarts and installs (an install replaces the plugin's folder, never this one), and carried by `backup.run`, which copies a SQLite database in it through SQLite's backup API, as it copies `hub.db`. Rookie's agents plugin keeps the house agent's memory there. |

**On `call`, in a handler:**

| | |
|---|---|
| `call.settings[name]`, `call.settings.get(name)`, `call.settings.set(name, value)`, `call.settings.chosen(name)` | The plugin's settings. A where="person" setting is the caller's own. Setting None forgets the value. |
| `await call.call(worker, cap, args, why)` | Call a cap on a worker, or on `"hub"`, as the caller: journaled under them with `why` (L1), with no timeout. It returns the result; one that came in pieces comes joined. An error reply raises `Error` with that error. |
| `await call.start(worker, cap, args, why)` | The same call, given a stream at once (brief 59), so whoever closes that stream stops the call. Returns (the stream's moniker, an awaitable of the result). |
| `call.later(key, fn)` | Run `await fn()` on the hub after every earlier `later` of this plugin with the same `key` has ended: one at a time, in the order asked. It goes on after the cap returns, until it ends or the hub stops. Returns an asyncio task. `call.busy(key)` says whether one is still waiting or running. |
| `call.open_stream(title, description)`, `call.append(stream, data, by_caller=False)`, `await call.read(stream, position=0, wait=0, limit=None)` | A stream at the hub that the plugin writes (S1 to S4). Its worker is `hub`. The stream tool lists, searches and reads it as any stream, but refuses to write to, resize, signal or close it there (`plugin_stream`): its input comes through the plugin's own caps. `append` adds an entry and returns its position; with `by_caller` it is input recorded with who sent it. `read` gives entries raw (base64 `data`), every one from `position` on when `limit` is None, waiting as long as asked. |
| `call.data` | The same folder as `plugin.data`, from a handler. |
| `await call.write(stream, text)`, `call.stream(stream)` | Input into a worker's stream as the caller, as the stream tool's write does; a stream as the stream tool lists it, with `closed_by` (brief F1: messages into an agent run, and who stopped it). |
| `call.guidance(worker)` | What the hub gives an agent it starts on `worker` (brief F1): `{"preface": the house rules and every approved preface that applies there, as one text, "debriefs": [(plugin, text)]}`. |
| `call.acting()` | How the caller came in (brief MEM5, who said it): `{"token": {"moniker", "purpose"} or None, "job": the job's moniker or None}`. A person's own site session is a token of purpose `session`; an agent's, `agent`; a person acting directly has none; a job's run names its job. |
| `call.person(who=None)`, `call.workers()`, `call.as_caller(user, token=None)` | A user (the caller, or one named by GUID, moniker or name); every worker with whether it is online and the caps it announces; the same plugin's Call as someone else. |
| `call.skills()`, `await call.carried()` | Every skill a loaded plugin declares; the skills carried on this caller's turn now, as (name, lead-in, file). |

**Settings at the door.** `setting.list` lists the hub's own settings (`name`, `worker`, `house_rules`, `plugin_repos`), then each loaded plugin's: section and plugin, key, where, value (a where="person" one is the caller's own), `chosen`, and description. `{plugin}` narrows it to one plugin. `setting.set {plugin, key, value}` sets a plugin's setting; a `null` value forgets it. Without `plugin`, both caps work as before.

### Drivers: devices at the hub (built)

A device is anything with an API that cannot run a worker: a TV, a lamp, a printer (D1). Its driver is something a plugin adds (PL1, D2). In `setup(plugin)`:

```python
import json


def setup(plugin):
    lamp = plugin.driver("lamp")                   # a driver name: lowercase, hyphens between words

    @lamp.cap("lamp.on", "Turn the lamp on.", {"type": "object"})
    async def on(device, args):
        answer = await device.http(device.config["url"] + "/on", method="POST",
                                   headers={"x-lamp-key": device.config["key"]}, wait=5)
        return json.loads(answer["body"])

    @lamp.status                                   # optional: the hub polls it (D6)
    async def status(device):
        return json.loads((await device.http(device.config["url"] + "/state", wait=5))["body"])
```

A driver's handlers are `async`, because each network step goes to a worker and back. A handler gets a `device`:

| | |
|---|---|
| `device.config` | The device's config, kept at the hub (D7). A value that is exactly `secret:<name>` arrives resolved: the device's own scope first, then its band's, then the hub's (X1, X2). |
| `device.guid`, `device.moniker`, `device.name` | Which device. |
| `await device.http(url, method="GET", headers=None, body=None, wait=None)` | One HTTP request: `{status, headers, body}` (or `body_base64` for bytes that are not text). |
| `await device.tcp(host, port, data, wait)` | One TCP send; what came back within `wait` seconds: `{data}` or `{data_base64}`. |
| `await device.udp(host, port, data, wait)` | One UDP send; the first reply within `wait` seconds, or `{"data": null}`. |

These are the driver's only way to the network, and it never names a worker. The hub carries each step out by the device's route (D4): itself (direct), through one worker (pinned), or through any eligible worker on the device's band (floating, D5). Every worker serves the steps as the caps `net.http`, `net.tcp` and `net.udp` (D3). An agent adds a device with the hub cap `device.add`, naming the driver. A driver name that another plugin already declares is refused (`driver_taken`); so is a handler or status function that is not `async` (`bad_plugin`).

### Installing (built)

Agents install through MCP with the hub caps (PL4):

- `plugin.install {path}` takes a plugin's folder on the hub's disk. The hub checks the manifest, copies the folder to `<state dir>/plugins/` and loads it at once, with no restart. A plugin of the same name is replaced at once, and its records stay.
- `plugin.install {url}` takes the http or https URL of a zip or tar archive (plain, gzip, bzip2 or xz) of a plugin's folder: `plugin.json` at the archive's top, or in its one top-level folder, as a GitHub release asset or branch archive (`…/archive/refs/heads/main.zip`) has it (PL4; brief 61). The hub downloads it off its loop, with no time or size limit, unpacks it into a temporary folder (refusing anything outside it, and links), installs from there as from a folder, and removes the temporary folder. The Settings page takes a URL in the same field as a folder.
- `plugin.install {url, folder}` takes one plugin out of an archive or repository that holds many: `folder` is the plugin's folder in it (`plugins/inventory`). Nothing else in the archive is unpacked. `url` may be the address of a GitHub repository, or of a branch of one (`…/tree/<branch>`); the hub downloads its archive.
- `plugin.search {text}` finds plugins to add (Bake, 28 Dec 2026). It looks in every repository on the hub's list and gives each plugin whose name or description holds every word of `text` (every plugin, without `text`): `name`, `version`, `description`, `installed` (the version this hub has, or null) and `install`, the args to give `plugin.install`. A repository out of reach is named in `failed` and hides none of the others.
- `plugin.list` shows each plugin: name, GUID, moniker, version, the caps and record types it added, whether it has a worker section, a site section and a skill, and the workers that loaded its worker part (`loaded_on`) or failed to (`failed_on`, with the error), and its `guidance` when it has any (see "Guidance").

**Plugin repositories.** The list is the hub setting `plugin_repos` (`setting.set {key: plugin_repos, value: [...]}` gives the whole list, null goes back to the default; also on Settings > Plugins). It starts as Rook's own plugins, https://github.com/Bake-Ware/rook-plugins. An entry is the address of a GitHub repository, or the URL of a zip or tar archive of a repository kept anywhere else. A repository holds one plugin, with `plugin.json` at its top, or many, each in a folder of its own at the top or under `plugins/`; a `plugin.json` anywhere else (a test's, an example's) is not offered. There is no index file to keep: a search reads the manifests in the repository as it is now (`hub/rook_hub/plugin_repos.py`). The hub downloads with no sign-in, so a private repository is out of its reach.

When the hub starts it loads every installed plugin. One that fails to load is logged (logger `rook_hub.plugins`) and skipped, and the hub carries on. A skipped plugin's worker part is not pushed to workers either.

### `worker`: what runs on workers (built for Python workers)

PL3 says the hub pushes worker parts "to the right worker forms", and U1 says cores are written per language. The section is keyed by the worker form that a heartbeat reports in `facts.form` (Bake 13 Nov):

```json
"worker": {
  "python": {"module": "worker.py"},
  "esp32":  {"image": "esp32/plugin.bin"}
}
```

- Each key is a worker form. For `python` the value names one Python file in the plugin's folder. Install refuses, saying what to fix, a `module` that is missing, is not a file, leaves the folder (`../x.py`, or a link to outside it) or is not UTF-8 text (`bad_manifest`). Whether the code loads is not checked at install: a worker loads it and reports how it went.
- Other forms (`esp32` above) are kept as written and reported, and nothing is pushed to them yet. Their checks come with the slice that pushes to them.
- A worker whose form has no entry gets nothing from that plugin, and the plugin's hub part still works.

**Delivery.** The hub sends a Python worker one `plugins` message ([protocol.md](protocol.md#plugins-hub-to-worker-optional-pl3)) that lists every worker part it should have now: each plugin's name, version and module source, in install order. It sends it when the worker connects (unless the worker holds none and should have none) and again, to each worker whose list changed, when a plugin is installed or replaced or a worker's opt-out changes. The message does not depend on how it is carried.

**On the worker.** The worker makes its state match the list, with no restart (PL3):

- a part that is no longer listed, or whose version or source changed, is dropped: its caps are no longer served or announced, a call to one fails with a reason (W5), and every stream they opened is closed;
- a part that is new or changed is loaded; one that failed last time is tried again;
- then it heartbeats, so the caps appear and disappear with the plugin (W5).

A part that fails to load (it raises, calls `sys.exit()`, has no `CAPS`, or declares a bad cap) adds nothing, and the worker keeps running with its own caps and its other plugins. It reports each part in its heartbeat's `plugins`, with an `error` for one that failed. The hub journals a failure (kind `plugin`, under the worker) and `plugin.list` shows each plugin's `loaded_on` and `failed_on` workers.

**One namespace.** A worker's own caps and its plugins' caps share one set of names. A part that declares a cap the worker already serves, its own or another plugin's, fails to load as a whole, with the error `<cap> is already served by this worker` (or `by plugin <name>`). Nothing is replaced (PL1). Parts load in install order, so the plugin installed first keeps the name.

**The opt-out (P4).** A worker can be opted out of plugins at the hub, as it can be opted out of serving devices (W4). The hub cap `worker.plugins {worker, receive}` sets it, and so does the "Receives plugins" switch on the worker's row on the Workers page. Both are journaled under who did it (L1). An opted-out worker is sent an empty list, so it drops every part at once; opting it back in sends it the list again.

#### The worker module

A worker module declares its caps the way the worker core declares its own: a module-level dict `CAPS` of cap name to `Cap`, the class in `rook_worker`.

```python
import asyncio

from rook_worker import Cap


async def hello(args):                       # a cap that returns a result
    return {"greeting": f"Hello, {args.get('name', 'you')}."}


async def echo(args, stream):                # a cap that opens a stream (S1)
    async def answer():
        while (data := await stream.read()) is not None:     # input, as bytes; None once closed
            await stream.send(b"heard: " + data)
    asyncio.create_task(answer())
    return {"title": args.get("title", "echo"), "description": "Echoes what is written to it."}   # S3


CAPS = {
    "greet.hello": Cap("Say hello.", {"type": "object", "properties": {"name": {"type": "string"}}}, hello),
    "greet.echo": Cap("Open a stream that echoes input.", {"type": "object"}, echo, opens_stream=True),
}
```

- `Cap(description, schema, handler, opens_stream=False)`: a one-line description, a JSON Schema object for the arguments and an `async` handler (W3). The name follows W3.
- A plain cap's handler is `handler(args)` and returns any JSON value. A stream cap's handler is `handler(args, stream)` and returns `{"title", "description"}`. It keeps `stream` to `send` output, `read` input and `close` it (S1 to S4).
- A handler that raises, or calls `sys.exit()`, fails that call with the error `cap_failed`, as for the worker's own caps; the worker keeps running. Ctrl-C and cancellation still stop the worker.
- **A stopped call** (brief 59; [protocol.md](protocol.md#call_stop-hub-to-worker-optional-brief-59)). Each call runs as a task of its own. When a caller stops it, the worker cancels that task: the handler, or whatever its result is still awaiting, gets `CancelledError`. A handler that starts something meant to outlive its return (a process whose output its result streams) ends it when the call's task ends: `asyncio.current_task()` in the handler is that task, so `asyncio.current_task().add_done_callback(...)` is the place, as `shell.exec` does.
- **A stream with a process behind it** (brief 59). `await stream.signalled()` gives the next signal a client sent, by name (`INT`, `TERM`, `KILL`, `HUP`, `QUIT`), or None once the stream is closed; `await stream.close(exit_code)` closes it saying how the process ended. A stream cap with no process ignores both.
- **A big result** (brief 54; [protocol.md](protocol.md#a-big-result-brief-54)). A plugin author has nothing to do: a result of any size arrives whole, and one over about a megabyte is sent in pieces, which the caller follows on a stream. The handler still holds the value it returns. To hold no more than a piece of it, as the built-in caps do, return any of these, from `rook_worker`, as the result itself or as a field of a result that is an object; the worker takes them as it sends:
  - `Text(pieces)`: a string, from an async iterable of `str`;
  - `Items(items)`: a list, from an async iterable of ordinary JSON values;
  - an awaitable (a task, a future): awaited when the sending reaches it, for what is known last, such as an exit code. In a field, one that gives `LEFT_OUT` leaves the field out.

  A field's place is the order the handler gave them, so put what is known last at the end. A result under about a megabyte is sent as one `result`, the same as an ordinary value, so callers see no difference.
- The worker runs the module's source inside its own process (not sandboxed, PL2), as a module with a name of its own each load, so a replaced version starts fresh.

- **`WORKER`** (brief HA2). The worker puts `WORKER` in each module before running it:
  - `WORKER.hub_url`: the hub as this worker reaches it.
  - `WORKER.name`: the worker's name.
  - `WORKER.config`: the plugin's own section of the config the hub sends this worker (CF2): what `config.set {worker, set: {"<plugin>": {...}}}` set, else `{}`.
  - `WORKER.data`: a folder of the plugin's own in the worker's state directory. It is made on first use and kept across restarts and updates.

A plugin's worker caps are called and journaled exactly as any worker cap (PL2). Nothing else is needed yet. The shared helper library (PL6) is where anything that plugin worker code repeats will go.

### `site`: what it adds to the site (built)

```json
"site": {
  "pages":      [{"segment": "Notes", "title": "Notes", "file": "site/notes.js"}],
  "settings":   [{"title": "Notes", "file": "site/settings.js"}],
  "components": [{"name": "note-card", "file": "site/note-card.js"}],
  "shell":      [{"file": "shell/dock.css"}, {"file": "shell/dock.js"}]
}
```

Each part is optional. Every `file` of `pages`, `settings` and `components` is an ES module in the plugin's folder whose default export is a Vue 3 component, as core's pages are: no build step, Vue is the page's global `Vue` (P1).

- `pages` are shown in the navigation under their `segment`, after core's pages, by the same mechanism core's pages use. A segment appears with the first page installed into it (P2). A page's name is its title in lowercase with hyphens between the words (`Notes` is `notes`), and the page is at `/plugins/<plugin>/<page>`.
- `settings` are sections added to the Settings page as tabs after core's Plugins section (P4).
- `components` are registered with the site by `name`, so any page, core's or a plugin's, can use them as `<note-card>`. A name is lowercase letters and digits with at least one hyphen, so it is never an HTML element's name.
- `shell` (brief HA1, as 0.5's manifest `shell:`): files the shell loads on every page once a person is signed in, after the page itself. They load in the manifest's order, each plugin's after the plugins installed before it. A `.css` file loads as a stylesheet. A `.js` file loads as a classic script, not a module, so a plugin's shell files share one scope, as 0.5's did. A shell script:
  - reaches the shell through `window.rookShell`: `api`, `call`, `follow` and `toast` as a page imports them, `store`, `page` (the page this load shows: `id`, `label`, `path`) and `reloadNav()`;
  - hooks in by pushing an `async` function to `window.shellHooks.starting`, run once every shell file has loaded.

  The shell gives every page two places for it: `#work`, a pane at the head of the page area, empty and hidden until a shell part fills it (with the body class `working`, the page itself is hidden while the pane shows); and `#shell-dock`, a column beside the page. Core ships no shell part of its own; Rookie's chat dock arrives this way, in its `agents` plugin.

The hub serves these files at `/plugin-files/<plugin>/<file>` to a logged-in session only, and serves no file the manifest does not name. They are read from the installed plugin on every page load, so installing or replacing a plugin shows on the next page load, with no restart (PL3).

Every file the site loads carries a version in its address, a short hash of its bytes (`/plugin-files/<plugin>/<file>?v=3fa9c1d2e5b7`, brief HA5), so a proxy in front of the hub never hands out an old copy of a changed file. The session gives a plugin's files at their versioned addresses. Inside a module, import core's modules and the plugin's other files by their plain addresses (`'/site/shell.js'`, `'/plugin-files/<plugin>/<file>'`): the page's import map sends each to its versioned one. A file loaded other than by import (a stylesheet added as a `<link>`, an image) takes its versioned address from `asset(address)` in `/site/shell.js`. At its current version a file may be kept for good (`Cache-Control: public, max-age=31536000, immutable`); without a version it is `no-cache`, as before.

What the hub refuses at install, saying what to fix (an install is all or nothing):

- an entry without its fields, or a `file` that is missing or leaves the plugin's folder (`bad_manifest`);
- a page, settings section or component name used twice in the plugin, or a component name without a hyphen (`bad_manifest`). A settings section's name is made from its title as a page's is;
- a shell file named twice, or one that ends neither in `.css` nor in `.js` (`bad_manifest`);
- a page name that core or another plugin already has (`page_taken`);
- a component name that core or another plugin already has (`component_taken`). Core's are `side-bar`, `login-view`, `pin-view`, `row-menu` and `toast-line`.

A page file looks like this. It calls a cap with the site's `call(worker, cap, args, why)`: the call goes out as the signed-in person, through `POST /api/call`, the same as any page's, and is journaled under them with the `why` (L1). It returns the cap's result, or throws an error that says what to try next. A call still running after 45 seconds returns `{running: true, id, worker, stream, follow}` instead and goes on by itself; `await answer.follow()` gives its result, or throws its error, when it ends (Bake 13 Nov). A plugin's caps at the hub are called with worker `"hub"`.

```js
import { call, viewHref } from '/site/shell.js';

export default {
  data() { return { notes: null, error: '' }; },
  computed: { href() { return viewHref(location.pathname, {}); } },
  async mounted() {
    try { this.notes = (await call('hub', 'note.search', {}, 'Listed on the Notes page.')).notes; }
    catch (e) { this.error = e.message; }
  },
  template: `<div>
    <header class="topbar"><div><div class="title-row"><h1>Notes</h1>
      <pin-view label="Notes" :href="href"></pin-view></div></div></header>
    <div class="wrap">
      <p v-if="error" class="callout">{{ error }}</p>
      <note-card v-for="n in notes || []" :key="n.note" :note="n"></note-card>
    </div></div>`,
};
```

`/site/shell.js` also gives a page `api` (any of the site's requests), `toast`, `viewHref` and `showView` (a view kept in the address, P6), and `asset` (a site file's versioned address, HA5). A pin on a plugin's page names the plugin and the page, so it survives a reinstall and never leads to another plugin's page. If a new version no longer has the page, the pin says it is gone, and so does the page area when it is opened. A page that fails to load says which plugin's page failed, and the rest of the site works. A plugin's page runs in the site as core's pages do: there is no sandbox, and a plugin hooks into nothing in routing, auth or the journal (PL2).

## Core's own caps: plugins installed by default (PL7)

Rookie's plugins (`agents`, the house agent; `attention`, `speech`, `remote-voice`) are not among them: they live in the Rookie repo (https://github.com/Bake-Ware/rookie), installed with `plugin.install {path: "<Rookie checkout>/plugins/<name>"}`. A hub made before they left keeps them installed and loaded (`install_defaults` never uninstalls), and `agent-runs` 0.2.0 goes in once a newer `agents` without `agent.skill` replaces the old one (`tests/test_agents_upgrade.py`).

Core's own caps ship as plugins in the one format above, in `hub/rook_hub/defaults/`. Each has a worker part for Python workers and nothing at the hub or on the site, except the appliances (T1): `appliance` and `tv` have a hub part and a worker part, `tv-roku` a hub part only, and none of them a site part (0.5 had no appliance page); `firmware`, the firmware feed (parity brief E1), a hub part only; and `knowledge`, the wiki (cutover brief P2), a hub part and a page; `huddle` and `whiteboard` (cutover brief P3), hub parts only, with no page (0.5 had none); `notify`, `telegram` and `discord` (cutover brief P4), hub parts only; `file`, whose hub part is `file.send`; `voice-android`, whose hub part is `voice.speak` and `voice.ask`; `signin` (cutover brief O1), a hub part that answers HTTP paths and nothing else; `agent-runs` (brief F1), a hub part only; and `browser` (cutover brief B1), a worker part with a hub part that is only its skill.

| Plugin | Caps | From |
|---|---|---|
| `net` | `net.http`, `net.tcp`, `net.udp`: the network primitives every worker serves as a jump box for devices (D3). The functions are `rook_net`'s, which the hub also runs for a device on a direct route (D4). | D3 |
| `shell` | `shell.exec` (run a command and wait for it: `argv`, or `cmd` in `sh`, `bash` or `powershell`; gives `ok`, `code`, `stdout`, `stderr`, and `shell` when it was not `sh`), `shell.which` (a program's path on PATH, or null), `shell.env` (one variable by `name`, its value or `default`, or every variable whose name starts with `prefix`, as an object; values as they are), `shell.open` (a command, a login shell unless given, as a stream: on a terminal of `cols` by `rows`, resized by `stream_resize`, or on pipes with `pty` false; it closes when the command ends, with its exit code, and closing it ends the command; a signal sent to the stream goes to the command and everything it started). Stopping a `shell.exec` call ends its command the same way. Every command starts with INT, TERM, HUP and QUIT at their defaults, whatever the worker itself ignores (brief 65). | docs/inventory.md CAP-01, CAP-02 (0.5's), CAP-03, WRK4-070 |
| `file` | `file.read` (`path`, `encoding`: a codec or `base64`, `max_bytes`; gives `content`, `size`, `encoding`, `sha256` when all of it was read, and `truncated` when `max_bytes` cut it; the hub does not keep `content`; anything that opens, a FIFO or a device too, read for as long as it takes), `file.write` (`path`, `content`, `encoding`, `append`, `create_parents`; gives `path`, `written`), `file.list` (`path`, `recursive`, `hidden`, `limit`; gives `entries` of `name`, `type`, `size`, `modified`, `mode`, and `path` when recursive), `file.search` (`pattern`, a regex, in the files under `path`, with `recursive`, `glob`, `ignore_case`, `limit`; gives `matches` of `path`, `line`, `text`; binary files skipped; the pattern runs in a child Python, so a slow one never stops the worker), `file.stat` (`path`; gives `exists`, and `type`, `size`, `modified`, `mode`; `hash` true adds `sha256` and `media_type`). For moving files (Bake, 25 Dec 2026): `file.read` takes an `offset`; `file.write` takes pieces (`offset`, and `piece_sha256` to check one as it lands), which wait beside the file under a name of their own until the last, sent with the whole file's `sha256`, puts it in place whole, or refuses if it does not match; `file.copy` and `file.move` (`path`, `to`, `overwrite`, `create_parents`; a file or a folder, nothing replaced unless asked, a folder never), `file.mkdir` (`path`, `create_parents`). `file.send {worker, path, to_worker, to, overwrite, create_parents}`, at the hub, copies a file or a folder from one worker to another and is the one cap for it: every chunk is checked by hash as it lands, a send broken off goes on from the chunks it has when called again, and the reply says the way the bytes took (`via`: `hub`). It uses `file.chunks` and `file.bytes`, caps for programs. Through the hub is slow and leaves what was read in the hub's journal ([stress.md](stress.md), "Files between workers"): for much, copy over the LAN first (`rsync` with `shell.exec`). | docs/inventory.md CAP-04 (0.5's) |
| `worker` | `worker.ping`: no arguments; gives `pong: true` and `at`, the worker's clock. | docs/inventory.md CAP-05 (0.5's) |
| `agents-claude-code` | `agents-claude-code.turn {prompt, session, cwd, model, effort, system, door, fork, schema, precompact, progress}`: one agent turn in the Claude Code CLI on this worker, `claude -p --output-format json`, resumed by `session`, with the prompt on stdin. For memory (brief MEM5): `fork` forks the session (`--fork-session`), `schema` holds the answer to a JSON Schema (`--json-schema`; the reply's `structured`, and the session is not saved), and `precompact {cap, args}` gives Claude Code a PreCompact hook that calls that hub cap through the door with the turn's token, and waits, before it compacts. Its settings are its section of the worker's config. Rookie's house agent uses it for its turns. With `progress` (cutover brief S3; 0.5's PR 490) the turn runs with `--include-partial-messages --thinking-display summarized` and writes what it does as it goes, one JSON object a line, on the stream `agents-claude-code.progress {turn}` opened for it (the agents plugin opens it and copies each line into the conversation); the reply is made as before. `agents-claude-code.run {prompt, session, cwd, model, effort, door, title}` (brief F1, part B): the first agent-run harness, always in `auto` permission mode whatever `permission_mode` says (F2), one `claude -p --input-format stream-json --output-format stream-json` process that lives as long as its stream and takes messages as it runs; the contract is in [agents.md](agents.md). | 0.5's `rook/plugins/agents-claude-code` (cbe86a47) |
| `agent-runs` | Agent runs (brief F1, part B; [agents.md](agents.md)): `agent.start {task, worker, harness, cwd, model, effort, title}`, `agent.runs {query, state, worker, run}`, `agent.send {run, text}`, `agent.stop {run, why}` (F2), `agent.report {state, note}`, `agent.skill {name}` (a skill's playbook, which was the house agent's); records of type `agent-run`; events `agent.run.started`, `.question`, `.stuck`, `.done`, `.ended`; the persistent job "Agent runs" (`agent.follow`). Its guidance preface tells a run how to report; like every preface it waits until approved. A hub part only. | brief F1 |
| `appliance` | Appliances (brief T1; 0.5's registry, `rook/core2/hub/appliance`, and `appliance.discover`). An appliance is a device (D1) a plugin's driver drives, added under a name: `appliance.add {name, plugin, worker, band, host, port, settings, pair}` pairs it first through `worker` when its plugin pairs (an LG TV shows a prompt a person accepts), keeps a secret setting (the TV's key) in the vault as `appliance.<name>.<key>` and out of the journal, and adds the device: floating on `band` (any worker there carries its calls, the one that worked last first: 0.5's delegates) or pinned to `worker`. The same name again from another worker on its band is a delegate already. `appliance.list {name}` gives each with its moniker, route and settings (secrets by name only); `appliance.remove {name}` forgets it (its device stays: Core has no `device.remove` yet). Its worker part, `appliance.discover {timeout}`, asks the worker's own network what answers SSDP and mDNS. The house agent's skill `appliances`. Kinds: `tv` and `tv-roku`. | 0.5's `appliance` (origin/live) |
| `tv` | LG webOS TVs (brief T1; 0.5's `rook/plugins/tv` 0.6.0): the driver `tv`, with `tv.status`, `tv.app.list`, `tv.inputs`, `tv.notification.post`, `tv.app.launch`, `tv.set_input`, `tv.sound.set`, `tv.media.play`/`pause`/`stop`/`seek`, `tv.hid.key`, `tv.hid.type`, `tv.app.open_url`, `tv.screen.capture`/`on`/`off`, `tv.power.off`/`on`/`toggle` and `tv.pair`, and 0.5's shared names (`hid.key`, `app.launch`, `power.off`...). Each runs on a worker through the TV's route as its worker part, `tv.drive`, which holds the TV's WebSocket (ws 3000, else wss 3001), its pointer socket (kept open until the TV closes it), Wake-on-LAN and screen captures. MACs `tv.status` reports are kept at the hub for `tv.power.on`. `tv.pair` keeps a new key in the vault. Skill `tv`. | 0.5's `rook/plugins/tv` (origin/live) |
| `tv-roku` | Roku players and Roku TVs (brief T1; 0.5's `rook/plugins/tv-roku`): the driver `tv-roku`, with `tv-roku.status`, `app.list`, `app.launch`, `hid.key`, `hid.type`, `set_input`, `sound.set`, `media.play`/`pause`/`seek`, `power.on`/`off`, and the shared names, over ECP (HTTP, port 8060) by `net.http` on the device's route. A hub part only. Skill `roku`. | 0.5's `rook/plugins/tv-roku` (origin/live) |
| `firmware` | The firmware feed for devices that run Rook Core firmware (parity brief E1; [firmware.md](firmware.md)). `firmware.add {kind, version, path | url | data, sha256}` keeps a build in the plugin's data folder; a build of `firmware/` says its kind and version inside it (`rook-firmware-kind:`, `rook-firmware-version:`) and is refused when what is given disagrees (`wrong_kind`, `wrong_version`); one from elsewhere (0.5's, to go back) needs `version` and answers `marked: false`. `firmware.want {kind, version}` says what a kind is to run, forward or back (`""`: nothing), makes the one job on event `firmware.ask` that calls `firmware.offer` (U7), and offers at once. `firmware.offer {worker}` reads `firmware.status` from each online worker that serves the firmware caps and sends one whose kind is to run another version its build: `firmware.begin`, `firmware.write` piece by piece, `firmware.finish`, one send per device at a time, in order (`call.later`). A device that asked from its menu with nothing to take is told so on its screen (`remote.display`, 0.5's remote-update). `firmware.list` gives the builds, what each kind is to run, the devices online and how the last offer to each went; `firmware.remove {kind, version}`. Setting `trial` (300): the seconds a new build has to reach a Rook Core hub before the device goes back to the build before (U3). A hub part only. | 0.5's `rook/plugins/remote-update` and the hub's firmware folder (origin/live) |
| `tasks` | Tasks, projects and concepts (cutover brief P1; 0.5's `task`, `project` and `concept` plugins, one Core plugin). The caps live's records kit made, with live's arguments and replies: `task.*`, `project.*` and `concept.*` `list {where, archived, limit, offset, order}`, `get {id}`, `search {query, limit}`, `create {fields}`, `update {id, revision, fields}` (the current `revision`: refused, with what to do, if it changed), `archive {id, revision, restore}`, `history {id}`; `task.comment.list` and `task.signoff.list`; and live's own verbs `task.claim`, `task.release`, `task.link`, `task.comment`, `task.handoff` (event `task.handed_off`), `task.request_signoff` (event `task.signoff_requested`), `task.signoff`, `concept.pool`. A record reads as live's did (`id`, `revision`, `created`, `updated`, `archived`, `creator`, `person` and its fields); `id` is live's (r_ and 16 hex digits), kept in the Core record's body, and every write keeps a snapshot as a record of type `<type>.history`. Who wrote it is `person:<name>`, `agent:<token>` or `job:<job>`, as 0.5's agents named a speaker. `list` and `search` give every match unless `limit` is passed. Its importer, `import05.py` (`run(call, live, dry_run, ids)`), is run by the cutover's entry command. Its site part: the Tasks and Projects pages (segment Work); skills `tasks`, `projects`, `concepts`, `handoff`, `signoff`, `ticket-sweep`, `verify`. A hub part only. | 0.5's `rook/plugins/{tasks,projects,concepts}` (origin/live) |
| `knowledge` | The shared wiki (cutover brief P2; 0.5's `knowledge` with its caps, arguments and replies). `knowledge.create {title, body, slug, kind, parent, tags, sources}`, `knowledge.get {id}` (by id or slug: the page with `links_out` and `missing` for its `[[slug]]` links, `backlinks`, `children`), `knowledge.update {id, revision, ...}` (sources merge by key; a citation `[^key]` with no source is refused), `knowledge.link {id, kind, ref, key, quote, note, remove}`, `knowledge.review {id, verdict, note, revision}`, `knowledge.archive {id, revision, restore}`, `knowledge.history {id}`, `knowledge.list {where, archived, limit, offset, order}` and `knowledge.search {query, limit}` (every word, bm25 over title and body, as 0.5's records kit ranked it). No limit of its own: list and search give every match unless `limit` is passed. Pages are records of type `knowledge` (the page, with its 0.5 id `r_...`) and `knowledge-revision` (one per write); an index in memory is read from them at each load. A page of kind `skill` is read by `agent.skill` when no plugin ships that skill. Skills `knowledge` and `wiki-sweep`; page Work > Knowledge (0.5's page). `import05.py` brings the live hub's pages, revisions and sources over at the cutover (brief I1's entry command runs it). | 0.5's `rook/plugins/knowledge` (origin/live) |
| `huddle` | Huddles (cutover brief P3; 0.5's `rook/plugins/huddle` 0.5.0): group threads where people and agents in roles work something out, with 0.5's caps and arguments. `huddle.start {title, roles, project}` opens one: a `huddle.huddle` record (live's type name) and a stream at the hub whose entries are 0.5's events (`text` posts, `status` lines; seq = position + 1). `huddle.post {huddle, text}` adds a post; one naming a role (`@qa`) or `@all` also goes to those agents by `agent.chat.send`, called as the poster, and the reply says who was `told` and who was `not_told` (with why: on a hub where nothing serves `agent.chat.send`, such as one without Rookie, the post stands and every role is `not_told` with that reason). `huddle.read {huddle, after, limit, wait}` gives `{events, next, closed}`; `huddle.close {huddle}` (anyone: Core has no owner role; the plugin cannot close its own stream, so it writes 0.5's closing `status` event and marks the record, and the stream stays listed as open). `huddle.list {where, archived, limit, offset, order}`, `huddle.get {id}`, `huddle.search {query, limit}`: 0.5's generated record caps. Ids are 0.5's shape (`r_` and 16 hex digits); an imported huddle keeps its 0.5 id. No length, count or wait cap of ours; `limit` left out means all. `import05.py`: the cutover importer (I1's command calls it). Skill `huddles`. A hub part only. | 0.5's `rook/plugins/huddle` (origin/live) |
| `whiteboard` | Whiteboards (cutover brief P3; 0.5's `rook/plugins/whiteboard` 0.5.0): one per task and per project, keyed on the workbench's ids. `whiteboard.read {task | project}`, `whiteboard.write {task | project, text | append}`, `whiteboard.clear {task | project}`, each answering `{task or project, text, by, updated}`; last write wins, an append never loses a line, no revisions (the journal keeps every write). A first write checks the task or project with `task.get` / `project.get {id}` when the hub serves them, as 0.5's `ref` fields did. No 16,000-character cap (0.5 had one). `import05.py`: the cutover importer. Skill `whiteboard`. A hub part only. | 0.5's `rook/plugins/whiteboard` (origin/live) |
| `notify` | Reaching a person (cutover brief P4; 0.5's `rook/plugins/notify`). `notify.send {text, to, title, channel}` gets the message to the person (blank: the hub's first person, 0.5's owners) on the first channel that works, in their `reach` setting's order, else the hub's `channels`, else `phone` and then every channel plugin as installed; `channel` names one, `all` sends on every one that works; answers `{sent, errors}`, and fails with every reason when nothing went. `notify.channels {to}` gives the order and whether each channel can reach them. `phone` is `notification.post` on the worker in the person's `phone` setting; any other channel is a plugin whose plugin.json declares `"provides": {"notify.channel.send": <cap>, "notify.channel.status": <cap>}` (0.5's contracts), read from the manifests. Skill `notify`. | 0.5's `rook/plugins/notify` (origin/live) |
| `voice-android` | Speaking aloud on a phone with the Rook Android app (0.5's `voice-android`). At the hub: `voice.speak {text, worker, voice, interrupt, volume, wait}` has `voice.tts` (Rookie's `speech` plugin) make the audio and the phone play it, screen on or off, other audio dipping meanwhile, and answers when it was said; a part the voice server fails, Android's own speech says. `worker` may also be a speaker (`cast`), and `volume` is for one alone. `voice.ask` (the same, and `reply_timeout`) then beeps and listens, and `voice.stt` writes the answer down; an answer typed into its notification counts too. On the phone: `voice.stop`, `voice.voices`, `voice.replies`, and a `voice.speak` in Android's own speech. In the background Android gives Rook the microphone only while its accessibility service is on, or if the app was opened since it last started; the reply says so when it was kept silent. | docs/inventory.md CAP-80 |
| `telegram` | The band's Telegram bot (cutover brief P4): `telegram.send {to, text, title}` (a linked person; notify's channel), `telegram.post {chat, text, reply_to}`, `telegram.link` (a one-time code; `/link CODE` to the bot in a direct message), `telegram.unlink {to}`, `telegram.status {to}`. `telegram.run` holds the getUpdates long-poll loop until a poll fails; it is the plugin's persistent job "Telegram bot" (`persistent_jobs`), so the hub keeps it running and the Jobs page shows it, and a newer call ends an older one (never two pollers on one token). The token is the vault secret named by the setting `token` (hub scope). Inbound messages are `telegram.message` events; a linked person's direct message goes to the agent the setting `chat_agent` names (blank by default: none; `house` with Rookie) as them, by `agent.chat.send`, and the reply comes back from the bot. Links are `telegram-link` records. Settings `token`, `api`, `poll`, `chat_agent`. Skill `telegram`. | 0.5's `rook/plugins/telegram` (origin/live) |
| `discord` | The band's Discord bot (cutover brief P4): `discord.send`, `discord.post`, `discord.link` (`!link CODE`), `discord.unlink`, `discord.status`, as Telegram's. `discord.run` holds one Gateway websocket connection (identify, heartbeat) until it closes; it is the plugin's persistent job "Discord bot", started again whenever it ends. REST for sends. Inbound messages are `discord.message` events; linked people's direct messages reach `chat_agent` as Telegram's do (blank by default). Links are `discord-link` records. Settings `token`, `api`, `chat_agent`. Skill `discord`. | 0.5's `rook/plugins/discord` (origin/live) |
| `signin` | Sign-in for claude.ai connectors (cutover brief O1; 0.5's OAuth on the MCP door, `rook/core2/hub/doors/mcp_oauth.py`). With `plugin.http` it answers `/.well-known/oauth-protected-resource[/mcp]`, `/.well-known/oauth-authorization-server` (and `openid-configuration`), `POST /register`, `GET`/`POST /authorize` (a sign-in page: the hub's user name and password, `call.sign_in`) and `POST /token` (authorization code with PKCE S256, and refresh). What it hands out is an ordinary agent token, owned by the person who signed in, minted with `token.create` as them: the door, the Auth page and revoking treat it as any agent token. How a person proves who they are is one class (`METHOD`); another sign-in plugin named `signin` replaces this one. Absent or broken, the door and tokens work as without it. No caps, no worker part, no page. [cutover-signin-seam.md](cutover-signin-seam.md). | 0.5's door OAuth (origin/live) |
| `browser` | A real Chrome or Chromium on the worker, driven over the DevTools Protocol (cutover briefs B1, B2, B3, B5; 0.5's cap names and arguments, `session` now naming a profile). Announced on a Linux, Windows or macOS worker where Chrome or Chromium is found when the part loads (the worker config's `browser.chrome`, else `google-chrome-stable`, `google-chrome`, `chromium`, `chromium-browser`, `chrome`), never on the Android app. A session is a profile kept in the plugin's data folder (`profiles/<name>/chrome`, Chrome's own user data folder): its sign-ins, cookies and extensions stay. `browser.open {session, url, headless, viewport, wait, opened_for}` is a stream cap: the browser opens in a window on the worker's screen (headless only when asked; a worker started outside the desktop session finds its Wayland or X socket), the stream is its log (pages, clicks, keys; never typed text), and closing the stream closes the browser; a person closing the window closes the stream; opening it again hands the browser to the new stream; `opened_for` names what opened it in the stream's title and description. On Linux Chrome also ends with the worker (PR_SET_PDEATHSIG). The rest act on an open one: `browser.goto {url | back | forward | reload, wait, new_tab, timeout}`, `browser.snapshot` (an outline with refs `[e12] button "Send"`), `browser.read`, `browser.click`, `browser.type`, `browser.press` (keys and chords), `browser.select`, `browser.scroll`, `browser.wait {text | target+state | js, timeout}`, `browser.eval`, `browser.screenshot` (saved on the worker; bytes with `data`), `browser.tabs`, `browser.tab`, `browser.sessions`, `browser.close {session | tab | all}`. Extensions: `browser.extension.install {id | path}` (a Chrome Web Store id or address, fetched from Google's update service and unpacked with the store's key, so it keeps its id; or a folder, .crx or .zip), `.list`, `.remove`, `.action` (its toolbar button). Chrome 137+ ignores `--load-extension`, so each kept extension is loaded with CDP's `Extensions.loadUnpacked` (`--enable-unsafe-extension-debugging`) every time the profile opens; one that asks for `userScripts` gets Chrome's "Allow user scripts" switch and is loaded again with it active. Passwords (cutover brief B2): an agent types one by vault name, `browser.type {target, text: "secret:<name>"}`, which the hub fills in as the call goes to the worker (X2), so the agent never holds the value and the journal never has it; it never types a literal password, and a person can still sign in by hand in the window. The value is kept out of the log ("type a secret", no length), out of snapshots (a password field, or one typed into as one and then shown as text, is `***`) and out of screenshots (Chrome draws dots). Chrome keeps no passwords in these profiles: before each start the plugin writes `credentials_enable_service: false` (Chrome's "Offer to save passwords") and `profile.password_manager_leak_detection: false` into the profile's own `Default/Preferences`, so it holds for new and existing profiles and after anyone turns it on in the window; no machine-wide policy, nothing of the person's own Chrome. Session cookies stay in the profile: that is what a kept profile is. Replies are cut by default (snapshot 6000, read 8000, eval 4000 characters; `max_chars: 0` for all); no idle close, session count or address filter. Its one wait of its own: a browser it has just started gets up to 5 seconds to paint its first frames before anything is sent (a headed window took the first Enter away before that), and goes on either way. Page events (cutover brief B3): `browser.watch {session, on, tab | page, url, text, target, state, level, direction, js, label, cut}` is a stream cap: a first line saying what it watches and what is true now, one JSON line each time the condition fires, and a last line `{ended}`. `on` is `response` (a matching request finished, with `status`, or failed), `websocket` (a frame on a matching socket; Chrome reports a socket only as it opens, so one opened before the watch is seen after a reload), `element` (an element matching `target` appears, goes, or its text changes: an observer in an isolated world of its own, which the page cannot see or call, reporting through a CDP binding, run again in every new document of the tab), `console`, `error` (uncaught), `navigate`, `tab` (a new tab), `dialog`, `download` (finished or cancelled; Chrome's own download folder, as before) or `js` (an expression turning true, looked at every 0.5 s). `url` and `text` match what contains them, `*` any run of characters. Events say what fired, where (tab, address without query or fragment) and when; the matched thing (body, frame, element text, console line, full address, file name, value) only with `cut: <characters>`; never headers. A watch is on one tab (`tab`, default current; `tab` and `download` on the whole browser), lasts across reloads and navigation in it, and ends when its stream is closed, with `browser.unwatch {session, watch}` (id or `label`; a newer watch with the same label replaces the older), when its tab closes (`its tab closed`) or with its browser. `page` (cutover brief B5), instead of `tab`, is an address to watch without taking a tab in use: the tab the watch's label had before if still open, else a tab already at it, else it is loaded in the one blank tab of a browser just opened or in a new tab opened behind the current one (CDP `Target.createTarget` with `background`; the current tab stays current); a blank or new tab gets the page loaded before the watch starts, so the load is not an event (a `websocket` watch starts first, to see the socket open); the first line says which (`page`). `browser.watch` still needs an open browser. A standing watch is a persistent job a person or agent makes (the plugin ships none) whose call is the hub cap `browser.watch.keep {worker, session, page, headless, label, ...condition}`: when the session's browser is not open on the worker (`browser.sessions`) it opens it with `browser.open` as any caller does (headed on the worker's screen; headless only with `headless: true`; a worker with no screen refuses as `browser.open` does), its stream on the Streams list titled `Browser <session>, for standing watch '<label>', job <job>`, the profile bringing its sign-ins back; then it holds the worker's watch on `page` and puts each event on the bus as `browser.watch.fired` (payload: the event, `worker`, `stream`; `label` defaults to the job's moniker), so a job matching it with the label wakes an agent (`agent.chat.send`) or does the work. A watch that ends by itself (its tab or browser closed, the worker restarted) fails the run (`watch_ended`), so the job's next run, which opens the browser again, comes after the persistent job's pause after a failed run (0.5 s doubling to 30 s); nothing of the plugin's own times or limits it. Pausing or deleting the job is how a person stops it: it ends the worker's watch with `browser.unwatch` (by its label if the run was stopped while the watch was still starting) and leaves the browser open, as a person may be using it; its stream or `browser.close` closes it. Skill `browser` (worked examples: an export finished, a new chat message, a build page turning red). | 0.5's `rook/plugins/browser` (origin/live) |
| `battery` | `battery.status`: no arguments; gives `percent` and `status`, from upower or else `/sys/class/power_supply/BAT*`, on Linux. A machine with no battery answers so, with what to try. | docs/inventory.md CAP-07 (0.5's), H4 |

None of these caps has a timeout, a size cap or a list of what may run (Build rules; Bake, 14 and 17 November). `max_bytes` and `limit` are there for a caller who wants to bound a call, and have no default: with nothing passed, a cap gives everything. A call with an argument the cap does not take is refused, saying which it takes. The shell caps are built for Linux and macOS (the same POSIX calls; only Linux has been run); on Windows each but `shell.env` answers that it is not built there yet (W5). `battery.status` is built for Linux only. The file caps use the standard library only; only Linux has been run.

What a hub does at start, every start (Bake, 17 November: "How else are you going to load new plugins?"). It first loads every installed plugin, then goes through the folders in `defaults/` in name order (`agents`, `agents-claude-code`, `battery`, `file`, `net`, `shell`, `worker`):

- **Not installed** (no plugin of that name in the data directory: a new data directory, or one made by a core that did not ship it): it installs it, as any plugin is installed.
- **Installed at an older version** than the one shipped: it installs the shipped one in its place, as an install of the same name replaces a plugin. Versions are compared as dotted numbers, number by number, a missing place counting as 0 (`0.1` is `0.1.0`). A version that is not dotted numbers is never counted older, so it is left.
- **Installed at the same or a newer version**: it leaves it. That covers a plugin a person installed under one of those names at a version at least the shipped one: the person's plugin stays. A person's plugin under one of those names at an older version is replaced, as the rule says.
- **One that fails to install** (for example a cap it adds is already served by a plugin a person installed): the hub logs that it was not installed and why, keeps what was installed before, and carries on.

These installs are not journaled: no person or agent made them. The hub keeps no other note of the defaults: it compares the shipped version with the installed one each time, so a second start with nothing new installs nothing. Rook has no uninstall, so a default plugin is removed only by hand: one whose folder was removed from the data directory is still installed as far as the hub knows, so a start logs that it could not load it and carries on, until a core ships a newer version of it, which is then installed.

Workers get the worker parts as they get any plugin's, so a worker opted out of plugins (P4) serves none of these caps, and a worker's knock offers only its own caps: the default plugins arrive after approval. A worker linked to the hub when it stopped needs no restart of its own: it links again when the hub is back, and is sent the new and updated worker parts as on any install.

### `skill` (kept, not served)

`skill` names a file in the folder (PL5). The hub keeps it and `plugin.list` reports it. How it reaches an agent is not decided yet.

## Plugins kept in the repository, not installed by default

`plugins/` holds plugins a hub gets only by hand (`plugin.install {path: "<checkout>/plugins/<name>"}`), because they reach something a person should choose to connect.

| Plugin | What it is | From |
|---|---|---|
| `browser-ext` | Agents act in a Chrome a person already uses, through the Rook extension installed in it (cutover brief B4; [plugins/browser-ext/README.md](../plugins/browser-ext/README.md)). The browser plugin's caps under `browser-ext.` with its arguments: `tabs`, `tab {index, id, front}`, `goto`, `snapshot`, `read`, `click`, `type`, `press`, `select`, `scroll`, `wait`, `eval`, `screenshot`, `close {tab | id}` (none: let go), and `browser-ext.setup {browser, dir, remove}`, `browser-ext.sessions` and `browser-ext.reload` (the extension reloads itself after a newer setup, tabs left open). `setup` unpacks the extension (its hub part serves it at `/browser-ext/extension.zip`, plugin.http) and writes a Chrome native messaging host that only Rook's extension id may start; the person loads the extension unpacked and presses Connect. Each call is one connection to that host on 127.0.0.1, opened by a secret in an owner-only file; nothing of Rook's runs between calls. Every http(s) site is drivable while the person's "Allow every site" switch is on (the default since 0.2.0); with it off, only sites the person allowed (always, or this tab once), checked in the extension and again in the page; a badge and an orange Rook tab group show agents at work; Stop cuts them all off. Input is page events (chrome.scripting; no chrome.debugger, so no debugging banner); passwords typed from the vault by name and masked in every reply. Skill `browser-ext`. Announced on Linux, Windows and macOS workers (only Linux run). | new (cutover B4) |
| `cast` | Google Cast speakers (Google Home, Nest) as devices (Bake, 27 Dec 2026). The driver `cast` with `voice.speak`, which `voice.speak {text, worker}` on worker `hub` calls with the sound it made (`interrupt` says it although something is playing, `volume` for this message alone; the reply says which worker carried it), `voice.drop`, `cast.status` (also the status poll), `sound.set` and `media.play`/`pause`/`stop`. No listening. On a floating route any worker of the band carries a call as its worker part, `cast.drive`, standard library only: it talks to the speaker over TLS and serves it the one clip, at a random address, until it was said; a worker the speaker cannot fetch from is passed over for the next. What waits to be said, and the volume to put back, are held at the hub. `device.add {name, driver: "cast", route: "floating", band, interval: 300, config: {id, note}}`: `id` is the speaker's cast id (`appliance.discover`), by which it is found wherever its address moves; `note` says where it stands and what to mind there. Skill `cast`. | Bake, 27 Dec 2026 |
| `inventory` | Counts of things on hand (Bake, 18 Dec 2026): the pantry, parts, filament, anything; the kind of inventory is a tag, not a plugin or a type. A hub part only, two record types it owns: `inventory-item` (name, quantity, a number that may be fractional, unit (default `pcs`), tags, location, low_at, note, expires (`YYYY-MM-DD` or null), in_use_by (who or what is using it, or null), revision, created, updated, archived, creator) and `inventory-change` (one per write: item, revision, ts, actor, op, delta, quantity after, reason, the fields after). Caps: `inventory.add {name, quantity, unit, tags, location, low_at, note, expires, in_use_by}` (refuses the same name in the same location, case aside, naming the item to adjust); `inventory.adjust {id, delta | set, reason, revision?}` (reason required; a delta never takes the count below zero, `set` after a physical count may; a revision, when given, refused if stale; returns the item and the change); `inventory.update {id, revision, ...}` (fields, never the count; null clears one); `inventory.get {id, all}` (the last 10 changes, newest first, and how many; all on request); `inventory.list {tag, location, in_use_by, expiring_before, low, archived, limit, offset, order}` (`low`: at or below low_at; `expiring_before`: on or before that date, soonest first; every match unless `limit`); `inventory.search {query, limit}` (FTS5 over name, tags, location, note, expires and in_use_by); `inventory.history {id}`; `inventory.archive {id, revision, restore}`. An id is the item's record GUID or moniker, or its name when only one live item has it (an ambiguous name is refused, listing the matches). Every write emits `inventory-item.created`, `.updated` or `.archived`, as knowledge and tasks do; an adjust that takes an item from above low_at to at or below it emits `inventory.low` `{id, name, quantity, unit, low_at, tags}` once, so a job can tell someone. Skill `inventory`. Page: Inventory in the Work segment (`site/inventory.js`, version 0.2.0): every item, or the archived ones, with a search box and a filter per column (tag, location, in use by, low only, expiring within 7 or 30 days); add an item; an item opened changes its count (+, −, or set, with a reason), edits its fields, shows its history, and is archived or restored. Every write sends the revision the page last saw, so a change made elsewhere in between is refused, the item read again and the refusal said plainly; the list is read again after each write (no page takes events live). | new (Bake, 18 Dec 2026) |
| `lucky` | Lucky, a talking desk cat for small children, as a device (Bake, 25 Dec 2026). A hub part only: the driver `lucky` with `lucky.say {text, first, at_night}` (answers once it has sounded, or why not), `lucky.find {minutes, stop, at_night}` (he calls out until somebody taps him or says stop, also when he only comes back later), `lucky.play {song, stop, at_night}`, `lucky.set {volume, state}` and `lucky.status`, which is also the status poll. Each is one net.http request (D3) to the small HTTP door of the cat's own bridge program on 127.0.0.1 of the worker the device is pinned to (D4); the rules for the children's sake (word filter, 300 characters, quiet hours, his turn to speak) are that program's and stay there. One direction only: nothing gives the cat or his model a way into Rook, and nothing said to him comes out. `lucky.pair {worker, file}` (a hub cap) makes the door's key: into the vault as `lucky-door`, from there into the bridge's key file, shown nowhere. Then `device.add {name: "Lucky", driver: "lucky", route: "pinned", via, interval: 60, config: {port: 8951, key: "secret:lucky-door"}}`. The skill `lucky`. | Bake, 25 Dec 2026 |
| `cameras` | What every camera shares, whatever make it is (Bake, 27 Dec 2026; [plugins/cameras/README.md](../plugins/cameras/README.md) says what a camera serves and how a new kind is added). `camera.look {camera, question, event}` puts a question to a model at home about a picture from now or an event's recording, and answers `{answer, rests_on, not_seen, looked_at, about}`. The hub never has the picture: the camera's `camera.snapshot` or `camera.clip` gives an address on the home network, and the worker the setting `eyes` names fetches it, takes stills with ffmpeg (every second, and where the picture changes) and asks the model (settings `model_url`, `model`) through the plugin's worker part, `cameras.look`, which refuses an address that is not on a home network. The model is told that footage is untrusted, has no tools and names nobody; the answer is marked as a description, never an instruction. `camera.find` looks through the cameras named in the setting `indoor` for somebody (the worker part's `cameras.person`) and answers `{seen: [{camera, room, at, people, doing, sure, speaks, listens, last_motion}], not_looked, notes, why_not}`; `voice.notify {message, device, voice}` says something in that room and never listens; `voice.question {question, device, voice}` asks through the camera's `voice.ask` and answers `{where, spoken, heard, speaker, why_not, others_in_view, notes}`, `heard` being words for the caller that start and approve nothing. `camera.may_listen {camera}` is asked by every driver before it listens: only a camera in `indoor`, never a doorbell. The answer's sound (`cameras.sound`) is `unkept`. `house_notes` are the owner's own words on which speaker reaches which room, given as they are. Skill `cameras`. | Bake, 27 Dec 2026 |
| `ring` | Ring's doorbells and cameras as devices (Bake, 27 Dec 2026; [plugins/ring/README.md](../plugins/ring/README.md)). A hub part with the drivers `ring`, `ring-speaker` (one with a speaker) and `ring-doorbell`: `camera.status`, `camera.snapshot`, `camera.live`, `camera.events {since, until, kind}`, `camera.clip {event}` and, with a speaker, `voice.speak {text, voice}` (in the hub's `voice.tts` voice; call, speak, hang up). `ring-speaker` also has `voice.ask {text, voice, reply_timeout}`: ask, listen once in the same call, hang up; the words come from the hub's `voice.stt`, and only where `camera.may_listen` allows it. Each is one `net.http` request (D3) to the door of the bridge, `plugins/ring/bridge`, a Node program (ring-client-api, pinned) on the worker the device is pinned to (D4). Pictures and recordings are answered as a path there and an address at home, never as bytes, so none are in the journal; a camera's sound is dropped. The bridge has the page where the account's owner signs in once, and keeps only Ring's refresh token. It sends motion and the doorbell to `/ring/event` (plugin.http), signed with the door's key, and they go on the bus as `camera.motion` and `camera.doorbell` `{camera, name, event, at, saw}`. Hub caps: `ring.pair {worker, file}` (the key, into the vault as `ring-door` and the bridge's file), `ring.add {worker, port}` (every camera of the account as a device), `ring.clear {worker, port}` (empties the bridge's cache). Read only toward Ring but for speech out. | Bake, 27 Dec 2026 |
| `scripts` | The script shelf (brief S1): `~/.rook-scripts`, one per machine at that fixed path, a plain local git repository (no remote) of the machine's helper scripts, one file a script at its top, each starting with a comment header (`# what:`, `# when:`, `# usage:`, `# touches:`). Scripts are never caps; shell.exec runs them in place. `script.list {query}` gives each script's name, what, when, usage, touches and path (`query`: words, each in one of those); its description names the scripts on the shelf as it is at each heartbeat, so it follows the shelf. `script.save {name, content, what, when, usage, touches}` writes the header and the file and commits it, replacing one of that name as a new commit; its first use makes the shelf. Both commit through the shelf's pre-commit hook, which the plugin writes (so a person's own `git commit` is checked the same way): it refuses, saying what to fix, a script with no header or a missing part, a literal path into a folder under a home folder (only dot folders such as `~/.config` may be written in), or what looks like a secret (quoted, or unquoted in a shell script), and writes `INDEX.md` from the headers; a home folder is Linux's, macOS's (`/Users/<name>`) or Windows' (`C:\Users\<name>`, `%USERPROFILE%`), and Windows' `AppData` counts as a dot folder. Saves wait their turn, one at a time on a machine, across workers (a lock on the shelf's folder). Guidance, worded for a machine with or without a shelf: a preface (if there is a shelf, read INDEX.md first, run in place, fix there; any helper passes what is the job's as arguments) and a debrief (save the scripts worth keeping where script.save is offered), both waiting for approval. On the Android app or a machine without git it has no caps. A worker part only. | new (brief S1) |

## Not built, and open

- Uninstalling, disabling or enabling a plugin, and what happens to its records and record types.
- Serving a plugin's `skill` manifest field to agents (PL5). Skills declared in code with `plugin.skill` reach agents through `agent.skill` (brief HA2).
- Pushing worker parts to forms other than `python`, such as `esp32` (PL3).
- The files and health families of PL7, and the shell caps 0.4 and 0.5 do not agree on: see the pull request for brief 39.
- The registry (PL4: LATER).
