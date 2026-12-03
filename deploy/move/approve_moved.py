#!/usr/bin/env python3
"""Approve the workers of a live 0.5 hub as they knock on a new hub with the keys they have (brief M2).

    ROOK_TOKEN=... python3 approve_moved.py HUB_URL --workers workers.json [--watch]

workers.json is the live hub's own file, <live hub data>/workers.json, or what its cap update.status
answers: public keys and names, nothing secret. ROOK_TOKEN is a client token of the new hub; whoever owns it owns the workers. Every knock whose
key is in that file is approved with worker.approve; any other knock is left as it is and named. Printed:
who was approved, and which of the file's workers have not come yet. --watch goes on, looking again every
5 seconds, until every worker in the file is here; stop it with Ctrl-C. Standard library only.

While watching nothing else ends it (brief M4: at the first flip test one request with no timeout never
returned, and the sweep sat silent for 20 minutes). A request the hub does not answer within --timeout
seconds, or that fails, is printed, and the next look tries again. Every line starts with the UTC time. A
line is printed whenever the knocking or approved workers change, and a heartbeat line every minute, so a
log silent for longer than that means the sweep itself is stuck: `kill -USR1 <pid>` prints where it is.
"""

import argparse
import base64
import faulthandler
import json
import os
import signal
import sys
import time
import urllib.request

parser = argparse.ArgumentParser(description="Approve a live hub's workers as they knock on a new hub.")
parser.add_argument("hub_url")
parser.add_argument("--workers", required=True, help="the live hub's workers.json")
parser.add_argument("--watch", action="store_true", help="go on until every worker in the file is here")
parser.add_argument("--every", type=float, default=5.0, help="seconds between looks while watching (5)")
parser.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for one answer from the hub (30)")
parser.add_argument("--beat", type=float, default=60.0, help="seconds between heartbeat lines while watching (60)")
args = parser.parse_args()
TOKEN = os.environ.get("ROOK_TOKEN") or sys.exit("approve_moved: set ROOK_TOKEN to a client token of the new hub.")
faulthandler.register(signal.SIGUSR1)          # kill -USR1 <pid>: where every thread is, on stderr


class Refused(Exception):
    """The hub answered, with an error."""


def why(e):
    return f"{type(e).__name__}: {e}"


def say(line):
    print(time.strftime("%H:%M:%SZ", time.gmtime()), line, flush=True)


def tool(name, arguments):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    request = urllib.request.Request(args.hub_url.rstrip("/") + "/mcp", json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "User-Agent": "rook-approve-moved"})
    with urllib.request.urlopen(request, timeout=args.timeout) as response:
        reply = json.load(response)
    if "error" in reply:
        raise Refused(reply["error"].get("message"))
    text = reply["result"]["content"][0]["text"]
    if reply["result"].get("isError"):
        raise Refused(text)
    return json.loads(text)


def new_key(key):
    """A live hub's key text, `ed25519:<base64>`, as the new hub has it: 64 hex."""
    kind, _, text = key.rpartition(":")
    return base64.b64decode(text + "=" * (-len(text) % 4)).hex() if kind == "ed25519" else key


with open(args.workers) as f:
    listed = json.load(f)
listed = listed.get("result", listed) if isinstance(listed, dict) else listed
listed = listed["workers"] if isinstance(listed, dict) else listed
moving = {new_key(w["key"]): w["name"] for w in listed if w.get("key")}
approved, named = {}, set()          # approved: key -> its name on the live hub


def look():
    """One look: approve the file's knocks. Returns (who knocks now, unapproved; the file's names not here yet)."""
    knocking = {}
    for knock in tool("workers", {})["knocking"]:
        key = knock["key"]
        if key in moving:
            try:
                done = tool("call", {"worker": "hub", "cap": "worker.approve", "args": {"key": key},
                                     "why": f"{moving[key]} moved here from the live hub with its own key."})
            except Exception as e:
                if not args.watch:
                    raise
                say(f"approving {knock['name']} ({moving[key]} on the live hub) failed: {why(e)}; trying again next look")
                knocking[key] = knock["name"]
                continue
            approved[key] = moving[key]
            say(f"approved {knock['name']} ({moving[key]} on the live hub): {json.dumps(done)}")
        else:
            knocking[key] = f"{knock['name']} (not in the file)"
            if key not in named:
                named.add(key)
                say(f"not in the file, left knocking: {knock['name']} {key}")
    here = {w.get("name") for w in tool("workers", {})["workers"]}
    return knocking, sorted(name for key, name in moving.items() if key not in approved and name not in here)


def names(items):
    return ", ".join(sorted(items)) or "none"


seen, beat, answered = None, time.monotonic(), "never"
while True:
    try:
        knocking, waiting = look()
    except Exception as e:
        if not args.watch:
            sys.exit(f"approve_moved: {why(e)}")
        say(f"no good answer from the hub: {why(e)}; looking again in {args.every:g} s")
    else:
        answered = time.strftime("%H:%M:%SZ", time.gmtime())
        if not waiting or not args.watch:
            say(f"{len(approved)} approved now; not here yet: {', '.join(waiting) or 'none'}")
            break
        now = (sorted(knocking.values()), sorted(approved.values()))
        if now != seen:
            seen = now
            say(f"knocking: {names(knocking.values())}. approved: {names(approved.values())}. "
                f"not here yet: {len(waiting)}")
    if time.monotonic() - beat >= args.beat:
        beat = time.monotonic()
        say(f"watching: {len(approved)} of the file's {len(moving)} approved by this sweep, "
            f"last answer from the hub {answered}")
    time.sleep(args.every)
