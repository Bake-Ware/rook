"""Plugin guidance (brief F1, part A; Bake, 15 Dec): what a plugin tells the agents that use it,
declared as data in its plugin.json and handed out by the hub itself, never by a model.

    "guidance": {"preface": "...", "debrief": "...", "caps": {"cap.name": "a hint"}, "worker": "a note"}

- `preface`: said to every agent the hub starts (brief F1, part B, agent.start), after the house rules.
- `debrief`: asked of such an agent once, when it is done.
- `caps`: a hint on a cap the plugin itself serves (a hub cap, a worker cap of its worker part, or a
  cap of one of its drivers). The door's caps tool shows it beside the cap, naming the plugin.
- `worker`: a note on the workers the plugin applies to. The door's workers tool shows it.

A preface, debrief or worker note applies to the workers that loaded the plugin's worker part, or
to every worker when the plugin has no worker section.

Every text is a setting of the plugin (library.Settings), made from the manifest as the plugin
loads, so an author cannot leave it out of the settings: the manifest's text is the setting's
default, and what a person saved is its chosen value. A cap hint or worker note is in use at once,
at its default. A preface or debrief is used only once it is chosen: saving it as it stands
approves it, and editing it approves the edit (Bake: the one approval here, and it holds back only
those words; the plugin works at once). A plugin update never changes a chosen text; the default
it was chosen against is kept beside it, so the settings say when the plugin's default has changed
since. No length cap and no other bound.

House rules are the hub owner's own (the hub setting `house_rules`, blank by default): given in
the MCP door's initialize instructions and at the head of every preface.
"""

import json

from .errors import HubError

PREFIX = "guidance."            # a guidance text's setting name is PREFIX + preface | debrief | worker | cap.<cap>
HELD = ("preface", "debrief")   # used only once chosen
DOCS = {
    "preface": "Said to every agent the hub starts on a worker this plugin applies to. Used once approved: "
               "save it as it is to approve it, or edit it.",
    "debrief": "Asked once of every agent the hub started on a worker this plugin applies to, when it is done. "
               "Used once approved: save it as it is to approve it, or edit it.",
    "worker": "A note on every worker this plugin applies to, shown with the worker at the door.",
    "cap": "A hint shown with cap {cap} at the door.",
}
_CHOSEN_AGAINST = "#default"    # beside a chosen text: the plugin's default when it was chosen


def check(manifest, path, fix):
    """The manifest's `guidance` section, if any, as the hub takes it; else HubError saying what to fix."""
    if "guidance" not in manifest:
        return
    section = manifest["guidance"]
    shape = (f"{path}: guidance must be an object of preface, debrief and worker (each text) and caps "
             "(an object of cap name to a hint, each text).")
    if not isinstance(section, dict) or set(section) - {"preface", "debrief", "worker", "caps"}:
        raise HubError("bad_manifest", shape, fix)
    if not all(isinstance(section[k], str) for k in ("preface", "debrief", "worker") if k in section):
        raise HubError("bad_manifest", shape, fix)
    caps = section.get("caps", {})
    if not isinstance(caps, dict) or not all(isinstance(k, str) and k and isinstance(v, str) for k, v in caps.items()):
        raise HubError("bad_manifest", shape, fix)


def texts(manifest):
    """The plugin's guidance as settings: {setting name: (kind, cap or None, the manifest's text)}."""
    section = manifest.get("guidance") or {}
    found = {PREFIX + kind: (kind, None, section[kind]) for kind in ("preface", "debrief", "worker") if kind in section}
    found.update({f"{PREFIX}cap.{cap}": ("cap", cap, hint) for cap, hint in (section.get("caps") or {}).items()})
    return found


def declare(declared, manifest):
    """Make each guidance text a setting of the loaded plugin (library.Plugin), with the manifest's text as
    its default. A setting the plugin's code declared under the same name is refused."""
    for name, (kind, cap, text) in texts(manifest).items():
        if name in declared.settings:
            raise HubError("bad_plugin", f"Plugin {declared.name} declares setting {name!r} in its code, a name its "
                                         "guidance takes.", f"Rename that setting; names starting {PREFIX} are guidance's.")
        declared.setting(name, DOCS[kind].format(cap=cap), default=text)
        declared.settings[name].update(guidance=kind, **({"cap": cap} if cap else {}))
    declared.worker_part = "worker" in manifest


# ------------------------------------------------------------------ chosen values

def _row(hub, plugin, name):
    with hub._lock:
        return hub._db.execute("SELECT value FROM plugin_settings WHERE plugin = ? AND scope = '' AND name = ?",
                               (plugin, name)).fetchone()


def state(hub, plugin, name, spec):
    """One guidance setting as the settings and plugin.list show it: its text in use (None for a preface or
    debrief not chosen yet), and whether it is chosen, pending approval, or chosen against an older default."""
    chosen, against = _row(hub, plugin, name), _row(hub, plugin, name + _CHOSEN_AGAINST)
    pending = chosen is None and spec["guidance"] in HELD
    value = json.loads(chosen["value"]) if chosen else None if pending else spec["default"]
    return {"guidance": spec["guidance"], **({"cap": spec["cap"]} if "cap" in spec else {}), "text": value,
            "default": spec["default"], "chosen": chosen is not None, "pending": pending,
            "default_changed": chosen is not None and against is not None and json.loads(against["value"]) != spec["default"]}


def chosen(hub, plugin, name, spec, value):
    """A guidance setting was set (setting.set): keep the plugin's default as it was then, so a later
    plugin update can be shown as a changed default. A forgotten one (None) forgets that too."""
    with hub._lock, hub._db:
        if value is None:
            hub._db.execute("DELETE FROM plugin_settings WHERE plugin = ? AND scope = '' AND name = ?",
                            (plugin, name + _CHOSEN_AGAINST))
        else:
            hub._db.execute("INSERT INTO plugin_settings (plugin, scope, name, value, set_at) VALUES (?, '', ?, ?, ?) "
                            "ON CONFLICT (plugin, scope, name) DO UPDATE SET value = excluded.value, set_at = excluded.set_at",
                            (plugin, name + _CHOSEN_AGAINST, json.dumps(spec["default"]), hub.clock()))


def listing(hub, plugin):
    """Plugin `plugin`'s guidance, for plugin.list: [state + {"key"}], or [] when it has none."""
    return [dict(state(hub, plugin, name, spec), key=name) for name, spec in _guided(hub, plugin)]


def _guided(hub, plugin):
    declared = hub.plugins.declared.get(plugin)
    if declared is None or plugin not in hub.plugins.loaded:
        return []
    return [(name, spec) for name, spec in declared.settings.items() if "guidance" in spec]


# ----------------------------------------------------------------- what applies where

def _applies(hub, plugin, worker):
    """Whether `plugin`'s preface, debrief and worker note apply to `worker` (a record from list_workers):
    it has no worker section, or the worker loaded its worker part."""
    if not getattr(hub.plugins.declared.get(plugin), "worker_part", False):
        return True
    return any(p["name"] == plugin and "error" not in p for p in worker.get("plugins") or [])


def _in_use(hub, kind, worker=None):
    """[(plugin, text)] of every loaded plugin's guidance of `kind` in use (approved, for a preface or debrief),
    applying to `worker` when one is given, in install order."""
    found = []
    for plugin in _install_order(hub):
        for name, spec in _guided(hub, plugin):
            if spec["guidance"] == kind and (worker is None or _applies(hub, plugin, worker)):
                text = state(hub, plugin, name, spec)["text"]
                if text and text.strip():
                    found.append((plugin, text))
    return found


def _install_order(hub):
    with hub._lock:
        return [r[0] for r in hub._db.execute("SELECT name FROM plugins ORDER BY installed_at, rowid")]


def house_rules(hub):
    """The hub owner's house rules (the hub setting house_rules), or "" when blank."""
    with hub._lock:
        row = hub._db.execute("SELECT value FROM settings WHERE key = 'house_rules'").fetchone()
    return row[0] if row else ""


def set_house_rules(hub, value, actor):
    """Set the house rules, as setting.set takes them: text; blank or null clears them. Journaled (L1)."""
    if value is not None and not isinstance(value, str):
        raise HubError("bad_message", "house_rules is text.", "Give the house rules as text, or \"\" to clear them.")
    with hub._lock, hub._db:
        who = hub.auth.actor(**actor)
        if value and value.strip():
            hub._db.execute("INSERT INTO settings (key, value) VALUES ('house_rules', ?) "
                            "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (value,))
        else:
            hub._db.execute("DELETE FROM settings WHERE key = 'house_rules'")
        hub._journal("auth", who, None, {"house_rules": "set" if value and value.strip() else "cleared"})
    return house_rules(hub)


def preface(hub, worker):
    """The preface of an agent the hub starts on `worker` (a record from list_workers): the house rules,
    then every approved preface that applies there, in install order. "" when there is none."""
    parts = [house_rules(hub)] + [text for _, text in _in_use(hub, "preface", worker)]
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def debriefs(hub, worker):
    """Every approved debrief that applies to `worker`: [(plugin, text)], in install order."""
    return _in_use(hub, "debrief", worker)


def notes(hub, worker):
    """The worker notes that apply to `worker`: [{"plugin", "text"}]."""
    return [{"plugin": plugin, "text": text} for plugin, text in _in_use(hub, "worker", worker)]


def hints(hub, worker=None, device=None):
    """{cap: {"plugin", "text"}}: each hint in use on a cap its own plugin serves. With neither argument, the
    hub's caps; with `worker` (a record from list_workers), the caps its plugins' worker parts reported; with
    `device` (a record from devices.list_devices), its driver's caps. A hint on a cap the plugin does not serve
    there is not shown."""
    found = {}
    for plugin, name, spec in ((p, n, s) for p in hub.plugins.loaded for n, s in _guided(hub, p)):
        if spec["guidance"] != "cap":
            continue
        cap = spec["cap"]
        if worker is not None:
            serves = any(p["name"] == plugin and cap in (p.get("caps") or []) for p in worker.get("plugins") or [])
        elif device is not None:
            driver = hub.plugins.drivers.get(device["driver"])
            serves = driver is not None and driver[0] == plugin and cap in driver[1].caps
        else:
            serves = hub.plugins.caps.get(cap, (None,))[0] == plugin
        text = state(hub, plugin, name, spec)["text"]
        if serves and text and text.strip():
            found[cap] = {"plugin": plugin, "text": text}
    return found
