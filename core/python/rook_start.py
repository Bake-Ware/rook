"""Start a worker: `python -m rook_worker HUB_URL` (R1, the part before an installer).

The hub URL, as the hub prints it when it starts, is the only input. The worker keeps its state in
`~/.rook-worker` (W7, R5): the keys it generates on the first start and the identity the hub mints
when a person or agent approves it. It knocks under this machine's hostname with the caps it has
and waits for approval (R2, R4), saying so; then it links and serves (H1) until Ctrl-C or SIGTERM,
and exits with code 0. Started again, it reuses that state and links at once: no second knock.

`--code TOKEN` (0.5's `enroll --code`) knocks with a join token from the hub (`worker.join-token`, or
`token.create purpose join`): the knock is approved at once, owned by whoever minted it, with no one
approving (R3). A worker already approved has no knock to make, and the code is not used.

`--state DIR` keeps the state in DIR instead of `~/.rook-worker`, for a second worker on one machine
under the same user, as the installer's (deploy/install/install.sh, brief HA4).

`--name NAME` is the worker's name, the hostname unless given. `--versions DIR` is this machine's folder
of worker versions (`versions` in the state unless given): on Linux the worker moves itself to the version
its hub wants, and a start that is for another version becomes that one (brief M2; rook_switch.py).

What happens is printed as one plain line each, from the worker's `rook_worker` log. A hub that
cannot be reached, a URL that is not a hub, and a key the hub refuses end the command with one
line saying what happened and what to do, and exit code 1; once approved, a hub that cannot be
reached is waited for, as the worker's loop decides (link design 3.2), with one line saying why.
"""

import argparse
import asyncio
import http.client
import logging
import pathlib
import signal
import socket
import sys
import urllib.error
import urllib.parse

from nacl.exceptions import BadSignatureError

import rook_switch
import rook_worker
from rook_protocol import ProtocolError


def state_dir():
    """Where this machine's worker keeps its keys and identity: no directory 0.4 or 0.5 used."""
    return pathlib.Path.home() / ".rook-worker"


async def serve(worker):
    for signum in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(signum, worker.stop)
    try:
        await worker.run()
    finally:
        if worker.switch is not None:
            worker.switch.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m rook_worker", description="Start a Rook worker on this machine.")
    parser.add_argument("hub_url", metavar="HUB_URL", help="the hub's address, as the hub prints it when it starts")
    parser.add_argument("--code", metavar="TOKEN",
                        help="a join token from the hub: this worker is approved at once, with no one approving")
    parser.add_argument("--state", metavar="DIR",
                        help="where this worker keeps its keys and identity (default ~/.rook-worker)")
    parser.add_argument("--name", help="the worker's name (default: this machine's hostname)")
    parser.add_argument("--versions", metavar="DIR", help="where this machine's worker versions are (default: versions in the state)")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    url = args.hub_url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"rook worker: {url} is not a hub address. Give the address the hub prints, such as http://127.0.0.1:8700/."

    out = logging.StreamHandler(sys.stdout)
    out.setFormatter(logging.Formatter("%(message)s"))
    rook_worker.log.addHandler(out)
    rook_worker.log.setLevel(logging.INFO)
    rook_worker.log.propagate = False
    logging.getLogger("telesthete").setLevel(logging.ERROR)   # its warnings repeat what those lines say

    state = pathlib.Path(args.state).expanduser() if args.state else state_dir()
    version, switch = rook_worker.VERSION, None
    if sys.platform == "linux":
        version = rook_switch.own_version()
        switch = rook_switch.Switch(url, args.versions or state / "versions", version, state,
                                    args.name or socket.gethostname())
        if switch.elsewhere():
            print(f"This machine's worker is version {switch.next}: starting it.", flush=True)
            switch.go()
    worker = rook_worker.Worker(state, url, name=args.name, token=args.code, version=version, switch=switch)
    print(f"Rook worker {worker.name}, state in {state}", flush=True)
    if worker.identity is None:
        print(f"  Knocking at {worker.hub_url} with the key in {state / 'key'}"
              f"{' and a join token' if args.code else ''}.", flush=True)
    else:
        print(f"  Approved before as {worker.identity['moniker']}: linking to {worker.hub_url}.", flush=True)
    try:
        asyncio.run(serve(worker))
    except rook_worker.Refused as e:
        if e.message["code"].startswith("token_"):
            return (f"rook worker: the hub refused the join token. {e.message['message']} "
                    "Mint a new join token on the hub (worker.join-token), then start again with it.")
        return (f"rook worker: the hub refused this worker's key. {e.message['message']} {e.message['next']} "
                f"This worker's keys and identity are in {state}.")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        return (f"rook worker: cannot reach the hub at {worker.hub_url} ({rook_worker.unreachable(e)}). "
                "Check the address and that the hub is running, then start again.")
    except (ProtocolError, http.client.HTTPException):
        return (f"rook worker: {worker.hub_url} did not answer as a Rook hub. "
                "Check the address: it is the one the hub prints when it starts.")
    except BadSignatureError:
        return (f"rook worker: the approval from {worker.hub_url} does not verify under the hub's own key, so it "
                "was not kept. Check that the address is your hub, then start again.")
    if switch is not None and switch.next is not None:
        switch.go()
    print("Stopped.", flush=True)
    return 0
