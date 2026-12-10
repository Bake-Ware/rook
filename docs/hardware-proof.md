# Hardware proof: Windows, ESP32 remotes, TVs on the new hub (cutover brief H1)

PRs 483 (TVs and appliances), 484 (the Rook remote and the firmware feed) and 485 (Windows worker) were proven on
stand-ins. This is what ran on Bake's real devices through the new hub (rook05.bakeforge.com, house-agent 07c6bf5d), on
10 Dec 2026 from 07:44 CT, and what is still not proven. Only harmless calls: reads, a search, a Roku onboarding
(a Roku does not pair, so nothing shows on it). Nothing was powered, switched, flashed, woken, restarted or re-paired.
Nothing changed on the live hub. No worker moved between hubs.

## The table

| Device | What ran | Result | Not proven, and why |
| --- | --- | --- | --- |
| Hisense 43" Roku TV (192.168.1.195) | `appliance.discover` on kaiju (bold-rugged-robin, on the new hub). `appliance.add {name: hisense-roku-tv, plugin: tv-roku, worker: bold-rugged-robin, host: 192.168.1.195}`: it is now device `ready-woolly-rocket`, pinned to kaiju. Then `tv-roku.status` and `tv-roku.app.list` on `ready-woolly-rocket`. | **Proven.** Status went hub → device route → kaiju's `net.http` → the TV: `reachable: true, power: Ready, on: false, is_tv: true, app: Roku Dynamic Menu, device_name: 43" Hisense Roku TV, model: Hisense•Roku TV`. `tv-roku.app.list` was refused by the TV with ECP 403, and the driver said how to allow it (as 0.5 did). | Control caps (keys, launch, channel list) need the TV's own setting: Settings > System > Advanced system settings > Control by mobile apps > Network access: Default or Permissive. Not changed: that is on the TV. The live hub has no Roku, so nothing moves for it. |
| LG office-tv (192.168.1.98, OLED, webOS) | `appliance.discover` on kaiju through the new hub. | **Discovery proven**: it answers SSDP as `urn:lge-com:service:webos-second-screen:1` and names itself "office tv". kaiju's ARP entry for .98 matches the MAC in the live registry. | Status, model and input reads: **not proven**. They need the TV's pairing key, which is in the live vault only (`appliance.office-tv.client_key`); the new vault holds none. Pairing afresh would show "allow this device?" on the TV, which is not a harmless call. Unblocked by I1's secret import, then the onboarding below. |
| LG living-room-tv (192.168.1.134) | Same discovery. | Did not answer SSDP or mDNS; kaiju's ARP entry for .134 is stale and matches its registry MAC. Probably off (standby). | Not proven: off, and no key on the new hub. Same steps as office-tv, with the TV on. |
| LG bedroom-tv (192.168.1.149) | Same discovery. | Did not answer; stale ARP entry matches its registry MAC. Probably off. | Not proven: off, and no key on the new hub. Same steps. |
| LG OLED65CXAUA "LG webOS TV AADE" (192.168.1.114) | Same discovery. | Answers SSDP as a webOS TV. Its MAC matches no TV in the live registry. | Not proven and not onboarded: it is in neither hub's registry and has no key anywhere. Adding it means pairing at the TV with someone there: Bake's call. |
| Windows laptop FA-102-LAP00296 (worker `sunny-grand-pine`, Windows 11, put on Rook Core 3 Dec) | `workers` on the new hub; a watch that runs `shell.exec {cmd: "echo rook-core-h1-proof"}` and `file.stat {path: "."}` on it once it comes online. | **Offline** on the new hub since 9 Dec 14:05:47 CT (last heartbeat), and its 0.5 worker on the live hub went quiet at the same minute (14:05:45 CT): the machine went to sleep, off, or off the network. | Not proven. Bake: open the laptop and sign in to Windows as bakerjam on a network that reaches rook05.bakeforge.com. The Rook Core worker is a sign-in task (`rook-core-worker`), so it starts at sign-in, not at boot. tachi (the other Windows machine) has no Rook Core worker (offline on the live hub since 29 Nov). |
| ESP32 remote `remote` (ESP32-S3, 11 buttons, 0.3.1+remote.0.3.1) | `workers` on both hubs (read). `firmware.list` on the new hub. | Live hub only, offline since 24 Nov 15:41 UTC. Not on the new hub. The new hub's feed is empty (`builds: [], wanted: {}`), so it has nothing newer to offer: no flash. | Not proven. Bake: power it (charge it) within the house Wi-Fi. Moving it to the new hub is the one update the 0.5 hub pushes before the flip (docs/firmware.md, "From 0.5"): a move between hubs, so not done here. |
| `gamepad` (ESP32-S3, 0.11.1+remote.0.11.1) | Same reads. | Live hub only, offline since 16 Nov 04:52 UTC. | Not proven. No Rook Core build exists for it (PR 484 did not build gamepad), so it goes dark at the flip until one does. |
| `onn-remote` (ESP32-C3 Bluetooth bridge, 0.12.10+remote.0.12.10) | Same reads. | Live hub only, offline since 9 Dec 21:03 UTC. | Not proven. No Rook Core build for the C3 bridge (not in 484): goes dark at the flip. |
| `atom` (ATOM Echo, ESP32-PICO-D4, 0.1.2+atom.0.1.0) | Same reads. | Live hub only, offline since 2 Dec 05:39 UTC. | Not proven. No Rook Core build for the ATOM Echo (not in 484): goes dark at the flip. |

## The TVs at the cutover: the step no brief owns yet

The live hub's three LG TVs reach the TVs through `cachyrig-net`, the 0.5 Rust net worker, which does not move
(docs/switchover.md, Not covered). On the new hub, kaiju's worker reaches them (proven above by discovery, and for a
whole call by the Roku). Brief I1 imports the vault, so `appliance.<tv>.client_key` arrives under the same names, but
no brief imports the appliance registry itself. After I1's secret import, each TV moves without its prompt (the path
tests/test_appliances.py step 10 proves on a stand-in: the key is checked by reference, nobody is at the TV):

    call worker=hub cap=appliance.add args={
      "name": "office-tv", "plugin": "tv", "worker": "bold-rugged-robin", "host": "192.168.1.98",
      "settings": {"client_key": "appliance.office-tv.client_key", "mac": "<its mac from the live appliance.list>"},
      "pair": {"key": "secret:appliance.office-tv.client_key"}}

and the same for living-room-tv (192.168.1.134) and bedroom-tv (192.168.1.149), each while the TV is on (pairing
checks the key at the TV). Then `tv.status` on each new moniker is the read this brief could not do. Agents call a
TV by its moniker on Rook Core; 0.5 also took the appliance's name (Rook Core core takes a GUID or moniker only).
