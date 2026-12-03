#!/usr/bin/env bash
# Rook: make this machine a worker of a Rook hub that is already running (brief U1).
#
#   curl -fsSL https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.sh | bash -s -- HUB_URL --code CODE --ref REF
#   wget -qO- https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.sh | bash -s -- HUB_URL --code CODE --ref REF
#   deploy/install/install-worker.sh HUB_URL --code CODE    # from Rook's source: installs that tree
#
# It puts everything in one folder of its own (its own uv, Python 3.12, venv, the worker's source and
# its state), writes one unit, joins the hub and starts the worker. Nothing else on the machine is
# touched, so it runs beside a 0.4 or 0.5 worker. The worker is named as the machine is (its hostname).
# Run as root it writes a system unit; as a user, a systemd user unit (and turns linger on where it can);
# with no systemd it starts the worker in the background and says so.
#
#   HUB_URL         the hub's address as this machine reaches it, such as http://192.168.1.185:8740
#   --code CODE     a join token from the hub (token.create {"purpose": "join"}): approved at once.
#                   Without one the worker knocks and waits until someone approves it on the hub.
#   --ref REF       the Rook branch, tag or commit to install (default: the REF= line below).
#                   A script run from a Rook source tree installs that tree instead.
#   --dir DIR       where it lives (default ~/.rook-core; /opt/rook-core as root)
#   --name NAME     the unit's name (default rook-core-worker)
#   --uninstall     stop it and remove its unit and its folder (the hub keeps the worker's record)
#
# Run again, it updates: new code at --ref, same folder, same identity on the hub, no second join;
# HUB_URL may be left out then.
set -euo pipefail

# Everything is in main, so bash has read the whole script before any of it runs
# (under curl | bash its stdin is the script itself).
main() {

# REF: what a download installs, the house-agent branch until there is a tag. UV: the uv release it fetches.
REF="house-agent" UV_VERSION=0.12.24
HUB="" CODE="" ROOT="" NAME=rook-core-worker UNINSTALL=0
while [ $# -gt 0 ]; do
    case $1 in
        --code) CODE=${2-}; shift 2 ;;
        --ref) REF=${2-}; shift 2 ;;
        --dir) ROOT=${2-}; shift 2 ;;
        --name) NAME=${2-}; shift 2 ;;
        --uninstall) UNINSTALL=1; shift ;;
        -h|--help)   # the comment at the top; under curl | bash there is no file to read it from
            sed -n '2,25p' "${BASH_SOURCE[0]:-$0}" 2>/dev/null ||
                printf '%s\n' "install-worker.sh HUB_URL [--code CODE] [--ref REF] [--dir DIR] [--name NAME]" \
                    "install-worker.sh [--ref REF] [--dir DIR] [--name NAME]      (again: an update, same identity)" \
                    "install-worker.sh --uninstall [--dir DIR] [--name NAME]" \
                    "More: the top of deploy/install/install-worker.sh and docs/upgrade-from-0.5.md in Bake-Ware/rook."
            exit 0 ;;
        -*) printf 'install-worker.sh: unknown option %s\n' "$1" >&2; exit 2 ;;
        *) [ -z "$HUB" ] || { printf 'install-worker.sh: one hub address only (got %s and %s)\n' "$HUB" "$1" >&2; exit 2; }
           HUB=$1; shift ;;
    esac
done

HOME=${HOME:-$(getent passwd "$(id -u)" | cut -d: -f6)}
export HOME
ME=$(id -un) UID_NOW=$(id -u) HOST=$(uname -n)   # uname -n: the name the worker gives the hub; some images lack hostname
if [ -z "$ROOT" ]; then
    if [ "$UID_NOW" = 0 ]; then ROOT=/opt/rook-core; else ROOT=$HOME/.rook-core; fi
fi
ROOT=${ROOT%/}
case $ROOT in /*) ;; *) printf 'install-worker.sh: --dir is a full path, such as %s/.rook-core\n' "$HOME" >&2; exit 2 ;; esac
case $NAME in *[!a-z0-9-]*|"") printf 'install-worker.sh: --name is lowercase letters, digits and -\n' >&2; exit 2 ;; esac
case $HUB in
    ""|http://?*|https://?*) ;;
    *) printf 'install-worker.sh: %s is not a hub address; give it as http://HOST:PORT\n' "$HUB" >&2; exit 2 ;;
esac
HUB=${HUB%/}

say() { printf '  %s\n' "$*"; }
step() { printf '%s\n' "$*"; }
die() {
    printf 'Rook worker install stopped: %s\n' "$1" >&2
    if [ -n "${2:-}" ] && [ -s "$2" ]; then printf '  last lines of %s:\n' "$2" >&2; tail -5 "$2" | sed 's/^/    /' >&2; fi
    exit 1
}

SRC=$ROOT/src VENV=$ROOT/venv PY=$ROOT/venv/bin/python UV=$ROOT/bin/uv STATE=$ROOT/worker
FACTS=$ROOT/install.json LOG=$ROOT/install.log PIDFILE=$ROOT/worker.pid
MARK="# Made by Rook's worker installer (deploy/install/install-worker.sh) for $ROOT; --uninstall removes it."
fact() { sed -n "s/^ *\"$1\": \"\(.*\)\",*\$/\1/p" "$FACTS" 2>/dev/null | head -1; }

# How this machine keeps the worker running: a system unit (root), a user unit (a user with a
# systemd user manager), or none (no systemd: a background process).
if [ -d /run/systemd/system ] && command -v systemctl >/dev/null; then
    if [ "$UID_NOW" = 0 ]; then
        MODE=system
    else
        [ -n "${XDG_RUNTIME_DIR:-}" ] || [ ! -d "/run/user/$UID_NOW" ] || export XDG_RUNTIME_DIR=/run/user/$UID_NOW
        if systemctl --user show-environment >/dev/null 2>&1; then MODE=user; else MODE=none; fi
    fi
else
    MODE=none
fi
if [ "$MODE" = system ]; then
    UNIT_DIR=/etc/systemd/system SCTL=(systemctl) WANTED=multi-user.target
else
    UNIT_DIR=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user SCTL=(systemctl --user) WANTED=default.target
fi
UNIT=$UNIT_DIR/$NAME.service

ours_running() {   # the pids of this install's worker processes (its state folder is in their command line)
    local p line
    for p in /proc/[0-9]*; do
        line=$( { tr '\0' ' ' <"$p/cmdline"; } 2>/dev/null) || continue     # a process may end mid-scan
        case $line in *" -m rook_worker "*" --state $STATE "*) echo "${p#/proc/}" ;; esac
    done
    return 0
}
stop_worker() {
    local pid
    if [ -f "$UNIT" ] && grep -qxF "$MARK" "$UNIT"; then "${SCTL[@]}" stop "$NAME" >/dev/null 2>&1 || true; fi
    for pid in $(ours_running); do
        kill -TERM "$pid" 2>/dev/null || true
        while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
    done
    rm -f "$PIDFILE"
}

# -- uninstall ----------------------------------------------------------------------
if [ $UNINSTALL = 1 ]; then
    if [ -e "$ROOT" ] && [ ! -f "$FACTS" ]; then
        die "$ROOT was not made by this installer (it has no install.json); nothing was removed."
    fi
    stop_worker
    for f in "/etc/systemd/system/$NAME.service" "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$NAME.service"; do
        if [ -f "$f" ] && grep -qxF "$MARK" "$f"; then
            case $f in
                /etc/*) systemctl disable --now "$NAME" >/dev/null 2>&1 || true; rm -f "$f"; systemctl daemon-reload || true ;;
                *) systemctl --user disable --now "$NAME" >/dev/null 2>&1 || true; rm -f "$f"; systemctl --user daemon-reload 2>/dev/null || true ;;
            esac
            say "Removed the unit $f."
        fi
    done
    moniker=$(sed -n 's/.*"moniker": *"\([^"]*\)".*/\1/p' "$STATE/identity.json" 2>/dev/null || true)
    hub=$(fact hub)
    rm -rf "$ROOT"
    step "Rook worker removed: its unit and $ROOT are gone."
    [ -z "$moniker" ] || say "The hub ($hub) keeps its record of $moniker, offline; worker.revoke there ends it for good."
    exit 0
fi

# -- what this machine has ------------------------------------------------------------
step "Rook worker for $HOST"
[ "$(uname -s)" = Linux ] || die "this installer is for Linux; this machine runs $(uname -s)."
case $(uname -m) in
    x86_64|amd64) TRIPLE=x86_64-unknown-linux-gnu ;;
    aarch64|arm64) TRIPLE=aarch64-unknown-linux-gnu ;;
    *) die "this installer covers x86_64 and aarch64; this machine is $(uname -m)." ;;
esac
if ldd --version 2>&1 | grep -qi musl; then die "this installer needs a glibc Linux (Debian, Ubuntu, Arch); this one uses musl."; fi
for t in tar gzip; do command -v $t >/dev/null || die "it needs $t; install it with the package manager and run this again."; done
if command -v curl >/dev/null; then FETCH=curl
elif command -v wget >/dev/null; then FETCH=wget
elif command -v python3 >/dev/null; then FETCH=python3
else die "it needs curl, wget or python3 to download with; install curl (apt-get install -y curl ca-certificates) and run this again."
fi
STALL=10    # seconds a download may stay silent before it fails: HTTP_TIMEOUT in core/python/rook_worker.py (M6)
fetch() {   # fetch URL FILE: FILE only once the whole download is there; silent for $STALL seconds, it fails
    rm -f "$2.part"
    case $FETCH in
        curl) curl -fsSL --retry 2 --connect-timeout "$STALL" --speed-time "$STALL" --speed-limit 1 -o "$2.part" "$1" ;;
        wget) wget -q -O "$2.part" "$1" ;;
        python3) python3 -c 'import shutil, sys, urllib.request
with urllib.request.urlopen(sys.argv[1], timeout=float(sys.argv[3])) as r, open(sys.argv[2], "wb") as f:
    shutil.copyfileobj(r, f)' "$1" "$2.part" "$STALL" ;;
    esac || { rm -f "$2.part"; return 1; }
    mv "$2.part" "$2"
}

AGAIN=0
if [ -f "$FACTS" ]; then
    AGAIN=1
    was=$(fact hub)
    [ -n "$HUB" ] || HUB=$was
    if [ -s "$STATE/identity.json" ] && [ "$HUB" != "$was" ]; then
        die "this worker belongs to the hub at $was; to join $HUB, uninstall it first (--uninstall) or install a second one with --dir and --name."
    fi
elif [ -e "$ROOT" ] && [ -n "$(ls -A "$ROOT" 2>/dev/null)" ]; then
    die "$ROOT is there already and this installer did not make it; pick another --dir."
fi
[ -n "$HUB" ] || die "give the hub's address, such as: install-worker.sh http://192.168.1.185:8740 --code CODE"
if [ -f "$UNIT" ] && ! grep -qxF "$MARK" "$UNIT"; then die "a unit called $NAME is there already and this installer did not make it; pick another --name."; fi

mkdir -p "$ROOT"
chmod 700 "$ROOT"
: > "$LOG"
if [ $AGAIN = 1 ]; then
    say "Installed here before: updating $ROOT$([ -s "$STATE/identity.json" ] && echo ", same identity")"
else
    say "Installing in $ROOT"
    # Marks the folder as this installer's at once, so a run that stops part way can be run again or
    # uninstalled; the full facts replace it once the packages are in.
    printf '{\n "by": "deploy/install/install-worker.sh",\n "hub": "%s",\n "folder": "%s"\n}\n' "$HUB" "$ROOT" > "$FACTS"
fi

# -- the worker's source ---------------------------------------------------------------
# A script in a Rook source tree installs that tree (a checkout: its commit); only a script with no
# source beside it (curl | bash) downloads Bake-Ware/rook at REF.
here=$( (cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd) 2>/dev/null || true)
top=""
if [ -n "$here" ] && [ -f "$here/../../core/python/rook_worker.py" ]; then top=$(cd "$here/../.." && pwd); fi
rm -rf "$SRC.new"
mkdir -p "$SRC.new"
parts=(core protocol requirements.txt)
if [ -n "$top" ] && command -v git >/dev/null && [ "$(git -C "$top" rev-parse --show-toplevel 2>/dev/null)" = "$top" ]; then
    version=$(git -C "$top" rev-parse HEAD)
    say "Code: this checkout, commit ${version:0:8}"
    git -C "$top" archive "$version" "${parts[@]}" | tar -x -C "$SRC.new"
elif [ -n "$top" ]; then
    version="folder $top"
    say "Code: this folder, $top"
    tar -C "$top" --exclude=__pycache__ -cf - "${parts[@]}" | tar -x -C "$SRC.new" || die "couldn't copy Rook from $top"
else
    say "Code: Bake-Ware/rook $REF"
    fetch "https://codeload.github.com/Bake-Ware/rook/tar.gz/$REF" "$ROOT/src.tar.gz" 2>>"$LOG" ||
        die "couldn't download Rook $REF from codeload.github.com (is there network to GitHub, and is $REF a branch, tag or commit of Bake-Ware/rook?)" "$LOG"
    version=$( (gzip -dc "$ROOT/src.tar.gz" | head -c 4096 | grep -ao 'comment=[0-9a-f]\{40\}' | head -1 | cut -d= -f2) 2>/dev/null || true)
    version=${version:-$REF}
    say "  commit ${version:0:8}"
    tar -xzf "$ROOT/src.tar.gz" -C "$SRC.new" --strip-components=1 --wildcards "*/core" "*/protocol" "*/requirements.txt" 2>>"$LOG" ||
        die "the download of Rook $REF isn't a Rook source tree" "$LOG"
    rm -f "$ROOT/src.tar.gz"
fi
[ -f "$SRC.new/core/python/rook_worker.py" ] || die "that Rook source has no worker (core/python/rook_worker.py)"
echo "$version" > "$SRC.new/.rook-version"

# -- uv, Python 3.12 and the worker's packages, all inside the folder --------------------
export UV_PYTHON_INSTALL_DIR=$ROOT/python UV_CACHE_DIR=$ROOT/cache UV_PYTHON_PREFERENCE=only-managed
export UV_NO_CONFIG=1 UV_LINK_MODE=copy UV_NO_PROGRESS=1
uv_is() { [ -x "$1" ] && [ "$("$1" --version 2>/dev/null | cut -d' ' -f2)" = "$UV_VERSION" ]; }
mkdir -p "$ROOT/bin"
if uv_is "$UV"; then
    :
elif uv_is "$(command -v uv || true)"; then
    say "uv $UV_VERSION: a copy of this machine's"
    cp "$(command -v uv)" "$UV"
else
    say "uv $UV_VERSION (the tool that brings Python and the packages) ..."
    fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$TRIPLE.tar.gz" "$ROOT/uv.tar.gz" 2>>"$LOG" ||
        die "couldn't download uv from github.com (is there network to GitHub?)" "$LOG"
    tar -xzf "$ROOT/uv.tar.gz" -C "$ROOT/bin" --strip-components=1 "uv-$TRIPLE/uv" >>"$LOG" 2>&1 || die "uv's download didn't unpack" "$LOG"
    rm -f "$ROOT/uv.tar.gz"
fi
if ! "$PY" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' 2>/dev/null; then
    say "Python 3.12 ..."
    rm -rf "$VENV"
    "$UV" venv -q --python 3.12 "$VENV" >>"$LOG" 2>&1 || die "uv couldn't bring Python 3.12 (network to github.com?)" "$LOG"
fi
# The worker's lines of requirements.txt (PyNaCl, websockets, Telesthete at its pinned commit); Telesthete
# comes as GitHub's archive of that commit, so no git is needed.
sed -n -E -e '/^(PyNaCl|websockets)[<>=!~ ]/Ip' \
    -e 's#^telesthete @ git\+https://github\.com/([^/]+)/([^@]+)\.git@([0-9a-fA-F]+).*#telesthete @ https://github.com/\1/\2/archive/\3.tar.gz#p' \
    "$SRC.new/requirements.txt" > "$ROOT/requirements-worker.txt"
grep -q '^telesthete @ https://' "$ROOT/requirements-worker.txt" || die "Rook's requirements.txt has no Telesthete pin this installer reads"
say "The worker's packages: $(cut -d' ' -f1 "$ROOT/requirements-worker.txt" | sed 's/[<>=].*//' | tr '\n' ' ')..."
"$UV" pip install -q --python "$PY" -r "$ROOT/requirements-worker.txt" >>"$LOG" 2>&1 ||
    die "the worker's packages didn't install (network to pypi.org and github.com?)" "$LOG"
rm -rf "$ROOT/cache"
WPATH=$SRC/protocol/python:$SRC/core/python

# -- swap in the new code, write the unit ---------------------------------------------------
stop_worker
rm -rf "$SRC"
mv "$SRC.new" "$SRC"
rm -f "$STATE/versions/current"     # an update by hand: the unit runs this code, not a version it moved to (rook_switch.py)
RUN=("$PY" -m rook_worker "$HUB" --state "$STATE")
WPATH_ENV="PATH=$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
if [ "$MODE" != none ]; then
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT" <<EOF
$MARK
[Unit]
Description=Rook worker $HOST for the hub $HUB
Wants=network-online.target
After=network-online.target

[Service]
WorkingDirectory=$HOME
Environment=HOME=$HOME
Environment=PYTHONPATH=$WPATH
Environment=$WPATH_ENV
ExecStart=${RUN[*]}
Restart=always
RestartSec=5

[Install]
WantedBy=$WANTED
EOF
    "${SCTL[@]}" daemon-reload
fi

"$PY" - "$FACTS" "$version" "$ROOT" "$HUB" "$NAME" "$MODE" "$HOST" "$ME" <<'EOF'
import json, sys, time
path, version, root, hub, name, mode, machine, user = sys.argv[1:]
json.dump({"by": "deploy/install/install-worker.sh", "when": time.strftime("%Y-%m-%d %H:%M %Z"),
           "version": version, "hub": hub, "folder": root, "state": f"{root}/worker", "machine": machine,
           "user": user, "mode": mode, "unit": name if mode != "none" else None}, open(path, "w"), indent=1)
EOF

# -- join (or link again) in the foreground once: proves this machine reaches the hub -------------
if [ -s "$STATE/identity.json" ] || [ -n "$CODE" ]; then
    if [ -s "$STATE/identity.json" ]; then say "Linking to $HUB (approved before) ..."; else say "Joining $HUB with the join code ..."; fi
    out=$ROOT/.join.out
    (cd "$HOME" && PYTHONPATH=$WPATH exec "${RUN[@]}" ${CODE:+--code "$CODE"}) </dev/null >"$out" 2>&1 &
    joining=$!
    CODE=""
    shown=0
    until grep -q '^Linked to ' "$out"; do
        if ! kill -0 "$joining" 2>/dev/null; then
            wait "$joining" 2>/dev/null || true
            cat "$out" >>"$LOG"
            die "this machine didn't link to the hub: $(tail -1 "$out")" "$out"
        fi
        n=$(wc -l <"$out")
        if [ "$n" -gt "$shown" ]; then sed -n "$((shown + 1)),${n}p" "$out" | sed 's/^/    /'; shown=$n; fi
        sleep 0.5
    done
    sed -n "$((shown + 1)),\$p" "$out" | sed 's/^/    /'
    kill -TERM "$joining" 2>/dev/null || true
    wait "$joining" 2>/dev/null || true
    cat "$out" >>"$LOG"
    rm -f "$out"
fi

# -- start it for good ------------------------------------------------------------------------
case $MODE in
    system|user)
        "${SCTL[@]}" enable --now "$NAME" >>"$LOG" 2>&1 || die "systemd didn't start $NAME" "$LOG"
        if [ "$MODE" = system ]; then logs="journalctl -u $NAME"; else logs="journalctl --user -u $NAME"; fi
        say "Started: the $MODE unit $NAME ($UNIT), on at boot. Its log: $logs"
        if [ "$MODE" = user ] && [ "$(loginctl show-user "$ME" -p Linger --value 2>/dev/null)" != yes ]; then
            if loginctl enable-linger "$ME" >>"$LOG" 2>&1; then
                say "Linger is on for $ME, so it runs without anyone logged in."
            else
                say "Linger is off and couldn't be turned on: it stops when $ME's last session ends and starts at their"
                say "next login. As root: loginctl enable-linger $ME"
            fi
        fi ;;
    none)
        cat > "$ROOT/start.sh" <<EOF
#!/bin/sh
$MARK
cd "$HOME" || exit 1
rm -f "$PIDFILE"
PYTHONPATH=$WPATH $WPATH_ENV setsid nohup sh -c 'echo \$\$ > "$PIDFILE"; exec "\$@"' sh ${RUN[*]} >>"$ROOT/worker.log" 2>&1 </dev/null &
EOF
        chmod +x "$ROOT/start.sh"
        # Nothing the worker runs may keep this script's output open: through shell.exec the call would never end.
        "$ROOT/start.sh" </dev/null >>"$LOG" 2>&1
        until [ -s "$PIDFILE" ]; do sleep 0.2; done
        say "No systemd here$([ -d /run/systemd/system ] && echo " for $ME (no user manager)"), so no unit: the worker runs in the background"
        say "(pid $(cat "$PIDFILE"), log $ROOT/worker.log). It does not start again after a reboot; start it with $ROOT/start.sh" ;;
esac

if [ -s "$STATE/identity.json" ]; then
    moniker=$(sed -n 's/.*"moniker": *"\([^"]*\)".*/\1/p' "$STATE/identity.json")
    step "Done: $HOST is a worker of $HUB as $moniker (Rook ${version:0:12})."
else
    step "Done: $HOST is knocking at $HUB and waits there until it is approved: the hub's workers tool"
    say "lists it as pending under the name $HOST; approve it with worker.approve and the key shown there."
fi
}

main "$@"
