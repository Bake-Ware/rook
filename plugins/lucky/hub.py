"""lucky: a talking desk cat as a device (D1, D2): say something in his voice, have him call out until
he is found, a song, volume, how he is. Bake, 25 December 2026: "I want to join as a target".

The cat's own bridge program runs on one machine and has a small HTTP door on that machine's 127.0.0.1,
with a key of its own. This driver asks for the network primitive net.http (D3) by a route pinned to that
machine (D4). The device's config holds port and key, the key as secret:<name> in the vault (D7, X2).

One direction only: Rook calls the cat. Nothing here gives him, his bridge or his model a way into Rook,
with one exception (Bake, 26 December 2026): when somebody tells him that they want to die, are being hurt
or are in danger, his bridge sends an alert to ALERT, one path of the hub, and the hub's owner gets it on
the phone, loud, at any hour. The body is sealed (SecretBox) with a key that is good for this and nothing
else: no token, no user, no cap. Whoever has it can make that one phone ring with a text under this plugin's
own titles. The words go through and are not kept: they are arguments of notification.post, which the
journal does not hold, and are in no answer, event, log or error here. The bridge keeps an alert until the
phone has it and asks again; the hub holds only how many pieces of which alert the phone has, in memory.

The rules for the children's sake (word filter, length, quiet hours, his turn to speak, muted) are the
bridge's own and stay there; this driver passes its answers on.

lucky.pair, a hub cap, makes either key: it goes into the vault and from there into a file on the machine
the bridge runs on, and is shown nowhere."""

import asyncio
import json
import secrets
import time

from nacl.exceptions import CryptoError
from nacl.secret import SecretBox

from rook_hub.library import Error, Settings

SECRET = "lucky-door"
KEYS = {"door": SECRET, "alert": "lucky-alert"}
ALERT = "/lucky/alert"
TITLES = {False: "Lucky: please check on the kids now", True: "Lucky: what was said after that"}
NO_WORDS = "Lucky has an urgent message about the kids, please open Rook or call home."
LARGEST, MOST, LONGEST = 64 * 1024, 20, 4000   # bytes of a request, pieces of an alert, characters of a piece
STALE = 3600                                    # seconds; an old request caught on its way is worth nothing
PATIENCE = 25                                   # seconds for the phone; the bridge asks again
NEXT = {
    "offline": "lucky.find makes him call out as soon as he is back; lucky.status says since when he is away.",
    "muted": "Ask someone near him to tap him.",
    "volume_0": "Call lucky.set with a volume, then again.",
    "quiet_hours": "Wait until they are over, or call again with at_night: true if it really matters now.",
    "not_for_children": "Put it another way: small children hear it.",
    "busy": "Call again in a few minutes; lucky.status says whether he is busy.",
    "tapped": "Someone is with him and stopped him. Leave it at that unless it matters.",
    "unknown_song": "lucky.status lists his songs.",
    "no_key": "The vault's key is not the bridge's: call lucky.pair again.",
}


async def _ask(device, path, args=None):
    """One request to the door. Returns its answer without "ok", or raises what was in the way."""
    port, key = device.config.get("port"), device.config.get("key")
    if not port or not key:
        raise Error("bad_device", f"{device.name}: its config needs port and key.",
                    f"Add it again with device.add and config {{\"port\": 8951, \"key\": \"secret:{SECRET}\"}}.")
    answer = await device.http(f"http://127.0.0.1:{port}{path}", method="GET" if args is None else "POST",
                               headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                               body=None if args is None else json.dumps(args))
    try:
        said = json.loads(answer.get("body") or "")
        ok = said.pop("ok")
    except (ValueError, KeyError, AttributeError, TypeError):
        raise Error("cat_failed", f"{device.name}: something that is not his bridge answered ({answer['status']}).",
                    "Check the port in the device's config and the bridge on that machine.") from None
    if not ok:
        code = said.get("code", "cat_failed")
        spoke = f" He had said {said['seconds']} of {said['of']} seconds." if said.get("seconds") else ""
        raise Error(code, f"{device.name}: {said.get('why', 'he could not.')}{spoke}",
                    NEXT.get(code, "lucky.status says how he is; then call again."))
    return said


def _args(required=(), **properties):
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


AT_NIGHT = {"type": "boolean", "description": "true: also in his quiet hours (the night)."}
CAPS = {
    "lucky.say": ("/say", "He says it out loud in his own voice, when it is his turn (not into a child's sentence, "
                          "his own answer or a song), and answers once it has sounded, or why it did not.",
                  _args(["text"],
                        text={"type": "string", "description": "At most 300 characters; small children hear it, and "
                              "his word filter looks at it. [laugh], [chuckle], [sigh] and [gasp] are sounds he makes."},
                        first={"type": "string", "enum": ["bell", "meow"], "description": "A sound before the words."},
                        at_night=AT_NIGHT)),
    "lucky.find": ("/find", "He is lost: he calls out every 15 seconds until somebody taps him or says stop; if he is "
                            "offline, as soon as he is back (within 3 hours). Answers at once; lucky.status follows it.",
                   _args(minutes={"type": "number", "description": "How long he calls; 10 unless given."},
                         stop={"type": "boolean", "description": "true: end the search."}, at_night=AT_NIGHT)),
    "lucky.play": ("/play", "He sings one of his songs (lucky.status lists them), or stops singing.",
                   _args(song={"type": "string", "description": "Its title."},
                         stop={"type": "boolean", "description": "true: stop the song he is singing."},
                         at_night=AT_NIGHT)),
    "lucky.set": ("/set", "His volume, or put him to rest or wake him. A muted cat is unmuted by a tap only.",
                  _args(volume={"type": "integer", "description": "0 to 100; he never goes below 30."},
                        state={"type": "string", "enum": ["asleep", "awake"], "description":
                               "asleep: he listens for his name only; awake: for a minute he listens without it."})),
}


def _opened(call, body):
    """The alert in a sealed request, or None: not sealed with the key, or no key was ever made."""
    try:
        key = call._hub.vault.substitute(f"secret:{KEYS['alert']}", "hub")
        got = json.loads(SecretBox(bytes.fromhex(key)).decrypt(body))
        parts = got["parts"]
        good = (isinstance(parts, list) and 0 < len(parts) <= MOST
                and all(isinstance(p, str) and 0 < len(p) <= LONGEST for p in parts) and isinstance(got["id"], str)
                and type(got["from"]) is int and 0 <= got["from"] < len(parts)
                and isinstance(got["sent"], (int, float)))
        return got if good else None
    except (Error, CryptoError, ValueError, KeyError, TypeError):
        return None


async def _tell(call, there, got):
    """The pieces the phone doesn't have yet, the first one loud. Raises what was in the way."""
    worker = Settings(call._hub, "notify", call.user)["phone"]
    if not worker:
        raise Error("no_phone", "The hub's owner has set no phone (notify's phone setting).", "")
    title = ("TEST " if got.get("test") else "") + TITLES[bool(got.get("after"))]
    parts, key = got["parts"], got["id"]
    for n in range(max(got["from"], there.get(key, 0)), len(parts)):
        await call.call(worker, "notification.post", {
            "title": title + (f" ({n + 1} of {len(parts)})" if len(parts) > 1 else ""), "text": parts[n],
            "channel": "digest" if n else "urgent"}, "An alert from Lucky, the talking cat, for the phone.")
        there[key] = n + 1
        while len(there) > 200:
            del there[next(iter(there))]


def setup(plugin):
    lucky = plugin.driver("lucky")
    there = {}                                  # alert: how many of its pieces the phone has

    @plugin.http(ALERT)
    async def alert(call, request):
        """Any other request than a sealed alert is answered as if there were nothing here."""
        right = request["method"] == "POST" and len(request["body"]) <= LARGEST
        got = _opened(call, request["body"]) if right else None
        if got is None:
            return 404, {"why": "not found"}, {}
        if abs(time.time() - got["sent"]) > STALE:
            return 409, {"why": "stale"}, {}
        owner = next((u for u in call._hub.auth.list_users() if not u.get("revoked_at")), None)
        if owner is None:
            return 503, {"why": "nobody"}, {}
        call, why, telegram = call.as_caller(owner["guid"]), None, False
        try:
            async with asyncio.timeout(PATIENCE):
                await _tell(call, there, got)
        except TimeoutError:
            why = "timeout"
        except Error as e:
            why = e.message["code"]             # its text could hold anything the phone said
        if why and got.get("telegram") is True:
            try:
                async with asyncio.timeout(10):
                    await call.call("hub", "notify.send", {
                        "text": ("TEST. " if got.get("test") else "") + NO_WORDS, "channel": "telegram"},
                        "Lucky has an alert and the phone can't be reached.")
                telegram = True
            except (TimeoutError, Error):
                pass
        return 200, {"posted": there.get(got["id"], 0), "telegram": telegram, "why": why}, {}

    def serve(cap, path, description, schema):
        @lucky.cap(cap, description, schema)
        async def run(device, args):
            return await _ask(device, path, args)

    for cap, (path, description, schema) in CAPS.items():
        serve(cap, path, description, schema)

    @lucky.cap("lucky.status", "How he is: online or since when not, muted, volume, what he does, battery, signal and "
                               "firmware if he tells them, the search, and his songs. Never what anyone said.", _args())
    async def status_cap(device, args):
        return await _ask(device, "/status")

    @lucky.status
    async def status(device):
        return await _ask(device, "/status")

    @plugin.cap("lucky.pair", "Make a new key, for the cat's door (the hub to him) or for his alerts (his one message "
                              "to the owner's phone): into the vault as " + " or ".join(KEYS.values()) + ", and from "
                              "there into a key file of his bridge. Shown nowhere.",
                _args(["worker", "file"],
                      worker={"type": "string", "description": "The Linux worker his bridge runs on."},
                      file={"type": "string", "description": "The bridge's key file there, by its whole path."},
                      which={"type": "string", "enum": list(KEYS), "description": "door unless given."}))
    async def pair(call, args):
        name = KEYS[args.get("which", "door")]
        why = f"Pair the cat ({name}): a new key, from the vault into his bridge's key file."
        await call.call("hub", "secret.set", {"scope": "hub", "name": name, "value": secrets.token_hex(32)}, why)
        done = await call.call(args["worker"], "shell.exec",
                               {"argv": ["sh", "-c", 'umask 077 && cat > "$1.new" && mv "$1.new" "$1"', "sh", args["file"]],
                                "stdin": f"secret:{name}"}, why)
        if not done.get("ok"):
            raise Error("pair_failed", f"The key is in the vault, but {args['file']} was not written (exit code "
                                       f"{done.get('code')}).", "Check the path and the worker, then call lucky.pair again.")
        return {"paired": True, "key": f"secret:{name}", "file": args["file"]}

    plugin.skill("lucky", "skills/lucky.md")
