#!/usr/bin/env python3
"""Approve the workers of a live 0.5 hub as they knock on a new hub with the keys they have (brief M2).

    ROOK_TOKEN=... python3 approve_moved.py HUB_URL --workers workers.json [--watch]

workers.json is the live hub's own file, <live hub data>/workers.json, or what its cap update.status
answers: public keys and names, nothing secret. ROOK_TOKEN is a client token of the new hub; whoever owns it owns the workers. Every knock whose
key is in that file is approved with worker.approve; any other knock is left as it is and named. Printed:
who was approved, and which of the file's workers have not come yet. --watch goes on, looking again every
5 seconds, until every worker in the file is here; stop it with Ctrl-C. Standard library only.
"""

import argparse
import base64
import json
import os
import sys
import time
import urllib.request

parser = argparse.ArgumentParser(description="Approve a live hub's workers as they knock on a new hub.")
parser.add_argument("hub_url")
parser.add_argument("--workers", required=True, help="the live hub's workers.json")
parser.add_argument("--watch", action="store_true", help="go on until every worker in the file is here")
args = parser.parse_args()
TOKEN = os.environ.get("ROOK_TOKEN") or sys.exit("approve_moved: set ROOK_TOKEN to a client token of the new hub.")


def tool(name, arguments):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    request = urllib.request.Request(args.hub_url.rstrip("/") + "/mcp", json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream", "User-Agent": "rook-approve-moved"})
    with urllib.request.urlopen(request) as response:
        reply = json.load(response)
    if "error" in reply:
        sys.exit(f"approve_moved: {reply['error'].get('message')}")
    text = reply["result"]["content"][0]["text"]
    if reply["result"].get("isError"):
        sys.exit(f"approve_moved: {text}")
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
approved, named = set(), set()
while True:
    for knock in tool("workers", {})["knocking"]:
        if knock["key"] in moving:
            done = tool("call", {"worker": "hub", "cap": "worker.approve", "args": {"key": knock["key"]},
                                 "why": f"{moving[knock['key']]} moved here from the live hub with its own key."})
            print(f"approved {knock['name']} ({moving[knock['key']]} on the live hub): {json.dumps(done)}", flush=True)
            approved.add(knock["key"])
        elif knock["key"] not in named:
            named.add(knock["key"])
            print(f"not in the file, left knocking: {knock['name']} {knock['key']}", flush=True)
    here = {w.get("name") for w in tool("workers", {})["workers"]}
    waiting = sorted(name for key, name in moving.items() if key not in approved and name not in here)
    if not waiting or not args.watch:
        print(f"{len(approved)} approved now; not here yet: {', '.join(waiting) or 'none'}", flush=True)
        break
    time.sleep(5)
