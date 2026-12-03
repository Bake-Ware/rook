# Upgrading 0.5 workers to the new hub (for an agent)

A machine of the old band (0.5) becomes a worker of the new hub with one command, which you run through
the old worker's `shell.exec`. The old worker keeps running, untouched, until Bake says to retire it.
The command is `deploy/install/install-worker.sh` (brief U1).

Two connections are used below: **old** is the old band's MCP (its `shell.exec` reaches the machine),
**new** is the new hub's MCP door. `HUB` is the new hub's address *as that machine reaches it*
(`http://192.168.1.185:8740`, or its public `https://` name). `REF` is the Rook commit to install; use one
commit for every machine:

```
git ls-remote https://github.com/Bake-Ware/rook refs/heads/house-agent     # first column = REF
```

## What it does

- Everything lives in one folder: `~/.rook-core` for a user, `/opt/rook-core` for root. Its own uv
  (pinned), Python 3.12, venv, the worker's source at `REF`, the worker's state (`worker/`) and
  `install.json`. No system Python, pip, git or package manager is used. About 160 MB.
- One unit, `rook-core-worker`: a system unit as root, a user unit otherwise (it turns linger on where
  it may). With no systemd (or no user manager) it starts the worker in the background, says so, and
  writes `start.sh` to start it again after a reboot.
- It joins with the code in the foreground until the worker is **linked**, so success proves this machine
  reaches the hub. Then it starts the unit.
- The worker is named as the machine is (`uname -n`), the name the old worker usually has.
- It never touches `/opt/rook05`, `~/.rook05`, `~/.rook-band-worker`, their units or their state.
- Run again, it updates in place: new code at `REF`, same identity, no second join, `HUB` may be left out.
- It refuses a folder or unit it did not make, and another hub for a worker that already has an identity.

## One machine

**1. Check it (old).** `shell.exec` on the old worker, `timeout: 120`:

```
H=HUB; uname -sm; (. /etc/os-release; echo "$PRETTY_NAME"); echo "user $(id -un)"; [ -d /run/systemd/system ] && echo systemd || echo "no systemd"; for t in curl wget python3 tar gzip; do printf "%s=%s " $t "$(command -v $t || echo -)"; done; echo; df -Pm "${HOME:-/root}" /opt | awk 'NR>1{print "free MB " $6 ": " $4}'; for u in https://raw.githubusercontent.com/ https://github.com/ https://pypi.org/simple/pynacl/ "$H/"; do printf "%s %s\n" "$(curl -s -o /dev/null -w "%{http_code}" "$u")" "$u"; done; ls -d /opt/rook-core ~/.rook-core 2>/dev/null; systemctl list-units --all --no-legend "rook*" 2>/dev/null; true
```

Go on when: `Linux x86_64` or `Linux aarch64`; curl, wget or python3 is there; tar and gzip are there;
about 300 MB free; every URL gives a code other than `000` (any code means reachable); no
`rook-core` folder or unit yet (if there is one, this is a re-run: skip to step 3).

**2. Mint a join code (new).** One per machine, just before step 3. It works once, for 10 minutes, and
the worker it joins is owned by the person your token belongs to:

```
call worker=hub cap=token.create args={"purpose": "join"} why="join <machine> to the new hub"
```

Take `token` from the reply.

**3. Install (old).** `shell.exec` on the old worker, `timeout: 900` (0.5's default is 30 seconds, which
cuts the install off):

```
curl -fsSL https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.sh | bash -s -- HUB --code TOKEN --ref REF
```

No curl: `wget -qO- URL | bash -s -- ...`. Neither, but python3:
`python3 -c 'import sys,urllib.request;sys.stdout.buffer.write(urllib.request.urlopen(sys.argv[1]).read())' URL | bash -s -- ...`

It worked only if the last line of stdout starts with `Done:`
(`Done: deb12 is a worker of HUB as calm-deft-plum (Rook ...)`). The exit code alone is not enough:
a missing curl gives exit 0 with `curl: command not found` on stderr.

**4. See it (new).**

```
workers                                     # a worker with the machine's name, online, with that moniker
call worker=<moniker> cap=worker.ping args={} why="check the new worker"
call worker=<moniker> cap=shell.exec args={"cmd": "hostname; id -un; pwd"} why="check the new worker"
```

`worker.ping` answers `{"pong": true, ...}`; `shell.exec` answers `ok: true` with the machine's name, the
user it runs as and its home.

## A whole band

1. List the old band's Linux workers (old `workers`). Leave out phones, ESP32 remotes and other firmware
   workers, and any machine already on the new hub (new `workers`, same name, online). Windows machines
   have their own steps: [Windows](#windows).
2. Pick one `REF`. Run step 1 on all of them; sort by what it shows (systemd or not, root or not, arch).
3. Per machine: step 2, then step 3, then step 4. Several machines can run at once; each needs its own
   code. A first install took 9 to 31 seconds in testing (downloads included); a run again, 3 to 6.
4. Keep a list: machine, moniker on the new hub, `Done:` line or the error. Hand Bake the failures.

## When it goes wrong

The installer stops with `Rook worker install stopped: <why>` on stderr and, where there is one, the
last lines of its log. Everything it made stays, so after a fix you run the same command again.

| It says | Do |
|---|---|
| `curl: command not found` (exit 0, no `Done:`) | use the wget or python3 form, or as root `apt-get install -y curl ca-certificates` (Debian, Ubuntu) / `pacman -S --noconfirm curl` (Arch) |
| `it needs curl, wget or python3 to download with` | as above |
| `it needs tar` / `it needs gzip` | install it with the package manager, run again |
| `couldn't download Rook REF from codeload.github.com` | no network to GitHub from that machine, or a wrong `REF` |
| `couldn't download uv` / `uv couldn't bring Python 3.12` | no network to github.com (release downloads) |
| `the worker's packages didn't install` | no network to pypi.org / files.pythonhosted.org (PyNaCl, websockets) or github.com (Telesthete) |
| `cannot reach the hub at HUB` | the address, the port, or a firewall between that machine and the hub; try another `HUB` (LAN address or public name) |
| `did not answer as a Rook hub` | `HUB` is a web server but not the hub: wrong port or path |
| `the hub refused the join token ... expired` / `already used` / `not a token this hub minted` | mint a new code (step 2), run step 3 again |
| `this worker belongs to the hub at X` | it already joined another hub; `--uninstall` first, or a second worker with `--dir` and `--name` |
| `... is there already and this installer did not make it` | a folder or unit of that name made by hand (kaiju's `~/.rook-core` is one): leave it, or use `--dir` and `--name` |
| `this installer covers x86_64 and aarch64` / `is for Linux` / `uses musl` | not covered (see below) |
| `Linger is off and couldn't be turned on` | it runs only while that user has a session; as root: `loginctl enable-linger USER`, then nothing else is needed |
| `No systemd here ... the worker runs in the background` | it works now; after a reboot it is down until `start.sh` (path in the line) runs again: run it, or the install command again |
| the old `shell.exec` timed out | the install was cut off part way; run it again with `timeout: 900` |
| it stays at `Linking to` or `Joining` | the worker waits for the hub as long as it takes; check the hub is up and `HUB` is right, then run again |
| new `workers` shows two records with this name, one offline | the machine was uninstalled and installed again, so it got a new identity; `call worker=hub cap=worker.revoke args={"worker": "<old moniker>"}` if Bake wants it gone |

Install without a code (no `--code`): the worker knocks and waits. New `workers` lists it under
`knocking` with its name and key; `call worker=hub cap=worker.approve args={"key": "<key>"}` approves it.
If a machine lost its folder and knocks again, `knocking` shows `likely_rekey_of`; `worker.attach
{"key", "worker"}` gives it its old identity back.

## Later updates

The same command with a newer `REF` and no `HUB`/`--code`. Through the **old** worker: as in step 3.
Through the **new** worker itself, detach it, because the install stops the worker that runs it:

```
systemd-run --collect --unit rook-core-update -p StandardOutput=append:/tmp/rook-core-update.log \
    -p StandardError=append:/tmp/rook-core-update.log sh -c 'curl -fsSL URL | bash -s -- --ref REF'          # root
systemd-run --user --collect --unit rook-core-update -p StandardOutput=append:/tmp/rook-core-update.log \
    -p StandardError=append:/tmp/rook-core-update.log sh -c 'curl -fsSL URL | bash -s -- --ref REF'          # user
setsid nohup sh -c 'curl -fsSL URL | bash -s -- --ref REF' >>/tmp/rook-core-update.log 2>&1 </dev/null &   # no systemd
```

Then read `/tmp/rook-core-update.log` for `Done:`, and check step 4. Never `journalctl` (or `systemctl status`,
which reads the journal) on bakenetus or bakenetcanada: those micro VMs stall on it, and bakenetus carries the live
hub and the relay (on 2 Dec it took the band down twice). There, the log file above and `systemctl show <unit> -p
ActiveState,SubState,MainPID,NRestarts` are what to look at.

## Not covered

- macOS, ESP32 and other firmware workers: no installer here. Windows: [below](#windows).
- Android: the app, from the new hub's `/app` page.
- 32-bit ARM boards (`armv7l`), musl systems (Alpine), and machines with no network to GitHub and PyPI.

## Uninstall, and retiring the old worker

Uninstall the new worker (old or new `shell.exec`; through the new worker it ends that call):

```
curl -fsSL https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.sh | bash -s -- --uninstall
```

It removes its unit and its folder, nothing else. The new hub keeps the record, offline.

Retire the old worker **only when Bake says so**, through the **new** worker's `shell.exec` (stopping it
ends the old band's shell). Find its unit, then stop and disable it; leave its folder until he says to
delete it:

```
systemctl list-units --all --no-legend 'rook*'; systemctl --user list-units --all --no-legend 'rook*'
systemctl disable --now rook05-worker            # root (folder /opt/rook05)
systemctl --user disable --now rook05-worker     # user (folder ~/.rook05)
```

0.4's unit is `rook-band-worker` (folder `~/.rook-band-worker`). Never stop `rook-core-worker`. Removing
the old worker from the old hub is Bake's call.

## Windows

A Windows machine of the old band (its worker is a `rook-worker-*.exe` or 0.4's Python worker, run by a
scheduled task) becomes a worker of the new hub with `deploy/install/install-worker.ps1` (brief W1), run
through the old worker's `shell.exec`. The old worker keeps running, untouched. Windows 10 or 11, x64.

What it does, beside the Linux list above:

- One folder: `%USERPROFILE%\.rook-core` (as SYSTEM, `%ProgramData%\rook-core`), readable only by that
  account, SYSTEM and Administrators. Its own uv, Python 3.12, venv, the source at `REF`, `boot\rook_windows.py`
  (the part that starts and keeps the worker), the state (`worker\`), `install.json`, `install.log`,
  `worker.log`. No system Python is used or needed. About 100 MB (97 MB on the test machine).
- One scheduled task, `rook-core-worker`, running `pythonw boot\rook_windows.py supervise`, which keeps one
  worker running (started again 5 s after it ends; the task starts the supervisor again within a minute if it
  ends) with no window. **Elevated** (an administrator's
  elevated shell, as 0.5's worker usually is, or SYSTEM) it starts at boot with no one signed in, as that
  account, elevated. **Not elevated** it starts when that user signs in, and the install says so.
- The worker's commands run with no console window. `shell.exec` runs `cmd` in PowerShell (PowerShell 7
  where it is installed, else Windows PowerShell, as 0.5 did) unless `shell` says `cmd` (cmd.exe, in UTF-8)
  or `sh`/`bash` (where Git for Windows brings them; not WSL's); `shell.open` gives a real terminal
  (ConPTY, Windows 10 1809 or later) or pipes.
- It moves itself to the version its hub wants (`setting.set worker`), and back, as Linux workers do:
  each version in `worker\versions\<version>` with a venv of its own, made by the install's uv.

**1. Check it (old).** `shell.exec` on the old Windows worker, `timeout: 120`. Its `cmd` runs in PowerShell
on 0.5 (pass `shell: "powershell"` if the old worker takes it):

```
$h='HUB'; [Environment]::OSVersion.VersionString; $env:PROCESSOR_ARCHITECTURE; whoami; ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators'); (Get-Command tar.exe).Source; (Get-PSDrive C).Free/1MB; foreach ($u in 'https://raw.githubusercontent.com/','https://github.com/','https://pypi.org/simple/pynacl/',"$h/worker/version") { try { $r = Invoke-WebRequest -UseBasicParsing $u -Method Head; "$($r.StatusCode) $u" } catch { "$($_.Exception.Response.StatusCode.value__) $u $($_.Exception.Message)" } }; Get-ScheduledTask rook* | Select TaskName,State; Test-Path $env:USERPROFILE\.rook-core
```

Go on when: Windows 10 or 11 (`Microsoft Windows NT 10.0.x`), `AMD64`, `tar.exe` found, a few hundred MB
free, each URL answers with a status code (any code means reachable; an empty one with a message means
not), no `rook-core-worker` task and no `.rook-core` yet (if there is one, this is a re-run: skip to step 3).
`True` on the elevated line means it will start at boot.

**2. Mint a join code (new).** As for Linux.

**3. Install (old).** `shell.exec` on the old worker, `timeout: 900`, PowerShell:

```
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.ps1))) HUB -Code TOKEN -Ref REF
```

Where the old worker runs `cmd` in cmd.exe, wrap it:
`powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.ps1))) HUB -Code TOKEN -Ref REF"`

It worked only if the last line of stdout starts with `Done:`
(`Done: DESKTOP-4 is a worker of HUB as calm-deft-plum (Rook ...)`); it stops with
`Rook worker install stopped: <why>` on stderr otherwise.

**4. See it (new).** As for Linux, with a Windows command:

```
call worker=<moniker> cap=shell.exec args={"cmd": "hostname; whoami; $PSVersionTable.PSVersion.ToString()"} why="check the new worker"
call worker=<moniker> cap=shell.exec args={"cmd": "ver", "shell": "cmd"} why="check the new worker"
```

**When it goes wrong (Windows).** Everything it made stays, so after a fix the same command runs again.

| It says | Do |
|---|---|
| `couldn't download Rook REF` / `couldn't download uv` / `uv couldn't bring Python 3.12` / `packages didn't install` | as for Linux: network to GitHub, PyPI, or a wrong `REF`; `install.log` in the folder has the rest |
| `that Rook source has no Windows worker` | `REF` is older than this installer: use a newer one |
| `it needs tar.exe` | Windows 10 older than 1803: not covered |
| `covers Windows on x64` | ARM64 Windows: not covered (PyNaCl has no ARM64 Windows wheel) |
| `this worker belongs to the hub at X` / `is there already` / `a scheduled task called ... is there already` | as for Linux; `-Dir` and `-Name` for a second one |
| `Starting it: as a sign-in task ...` and then nothing | not elevated, and that user is not signed in: the task starts at their sign-in. Run the install elevated to start it at boot |
| `this machine didn't link to the hub: ...` | the last line says why (the hub's address, a refused code): as for Linux |
| the old `shell.exec` timed out | run it again with `timeout: 900` |

**Later updates (Windows).** The same command with a newer `REF`, no `HUB`, no `-Code`. Through the old
worker, as in step 3. Through the **new** worker itself it works too: the install sees it runs under the
worker it would stop, hands itself to a one-shot scheduled task, `rook-core-worker-update`, and answers at
once with `Detached:` and the log to read, `%TEMP%\rook-core-worker-update.log` of the worker's account:

```
call worker=<moniker> cap=shell.exec args={"cmd": "& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Bake-Ware/rook/REF/deploy/install/install-worker.ps1))) -Ref REF"} why="update the worker"
call worker=<moniker> cap=shell.exec args={"cmd": "Get-Content $env:TEMP\rook-core-worker-update.log -Tail 5"} why="see the update"
```

After a hub deploy, `setting.set worker this` moves linked Windows workers too, with no install.

**Uninstall (Windows).** `... install-worker.ps1))) -Uninstall`, through the old worker (or the new one,
which detaches as above). It removes its task and its folder, nothing else; its last line starts with
`Rook worker removed:`.

**Retiring the old Windows worker** is Bake's call, through the **new** worker's `shell.exec`. Find its task,
then disable and stop it; leave its folder:

```
Get-ScheduledTask | Where-Object { $_.TaskName -match 'rook' } | Select TaskName,State,TaskPath
Disable-ScheduledTask -TaskName <its task>; Stop-ScheduledTask -TaskName <its task>
```

Never touch `rook-core-worker`.

**Not on Windows.** Temperature in health (Windows shows it only to administrators, through WMI, and most
machines have none there); GPU busy and VRAM only for NVIDIA (nvidia-smi), as AMD's come from Linux's
/sys; signals are what Windows has: `KILL` ends the command and everything it started, `INT` is Ctrl-C (typed,
on a terminal), `TERM`, `HUP` and `QUIT` are Ctrl-Break, which a program may handle or not.

**PowerShell's own ways.** Windows PowerShell 5.1 can drop output it is still laying out as a table (and the
errors after it) when the command ends with `exit`: end with `| Out-String` before `exit`, or leave `exit`
out (the code is then 0, or 1 after an error). cmd.exe expands `%VAR%` when it reads the line, so a
variable `set` on the same line is not seen there. A Python run by the command writes to a pipe in the
machine's code page unless told otherwise (`-X utf8`, or `env: {"PYTHONUTF8": "1"}`).
