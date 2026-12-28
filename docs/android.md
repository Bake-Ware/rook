# The Android app

`android/` is the app, `systems.bake.rook.core`.

Build it with JDK 17 or newer and the Android SDK (platform 35): `cd android && ANDROID_HOME=~/Android/Sdk ./gradlew :app:assemblePhoneRelease`, which writes `app/build/outputs/apk/phone/release/app-phone-release.apk` (the TV build is below). It signs with the key named in `~/.rook-android/signing.properties` (`storeFile`, relative to that folder, `storePassword`, `keyAlias`, `keyPassword`), or with the debug key, saying so, when that file is missing. A hub hands the app out: put the APK at `<data>/app/rook.apk` and open `<hub>/app` (no login), which shows a QR code and a download button; each copy it hands out carries the hub's address, so the app opens that hub with nothing typed.

The phone's worker (`android/worker`) is this repo's own Python worker, built into the APK with Chaquopy from the tree being built: the build needs a Python 3.13 on `PATH` as `python3.13` (`uv python install 3.13` gives one; stop a running Gradle daemon first, `./gradlew --stop`, so it sees the new `PATH`) and network access, to fetch Python 3.13 for Android and the worker's packages named in `requirements.txt`. A debug build can start the worker by hand: `adb shell am start -n systems.bake.rook.core/systems.bake.rook.core.worker.DebugStart -e hub HUB_URL -e code JOIN_TOKEN`.

## The app on an Android TV

The same app, built for a TV box: `./gradlew :app:assembleTvRelease`, which writes `app/build/outputs/apk/tv/release/app-tv-release.apk` and needs a Python 3.11 on `PATH` as `python3.11`. It holds 32-bit ARM (`armeabi-v7a`, what many boxes run even on a 64-bit chip) and `arm64-v8a`, on Python 3.11, the last Python for Android with 32-bit. It leaves out what only a phone has: texts, calls, contacts, the calendar, location, `phone.*`, the clock, the QR scanner and the web view.

- `android/tv-setup.sh BOX APK` installs it over adb and turns on its accessibility service, notification access and display over other apps. The box needs network debugging on (developer options), and somebody to accept the prompt on the TV the first time. `adb -s BOX uninstall systems.bake.rook.core` undoes all of it.
- Its one screen shows the hub, where the worker is, its name on the hub and whether the accessibility service is on. The hub comes from the address stamped into the APK (`stamp_apk`, `hub/rook_hub/site.py`) or is typed there with the remote. Nobody signs in: the worker knocks, and you approve it on the hub's Workers page.
- `hid.key` presses the remote's keys by the names the `tv` plugin uses (the arrows and enter need Android 13), `ui.screen` says what the focus is on, and `power.off` and `power.on` are the power button. The TV follows its box over HDMI-CEC where both have it on.
- `notification.post` puts a small banner over whatever app is on. It takes no focus and stays until `notification.update` with state `gone`, or for `seconds`. It comes back after a restart. `ui.screen` leaves it out, so it is never taken for part of an app; `screen.capture` shows it.
- Working in an app and telling how it goes:

  ```
  notification.post {"id": "job", "text": "Finding the network settings"}
  app.launch        {"app": "com.android.tv.settings"}
  ui.wait           {"text": "Network & Internet"}
  ui.screen         {}                                    # what it says, and what has the focus
  hid.key           {"key": "up"}                         # until ui.screen says the focus is on it
  hid.key           {"key": "enter"}                      # then ui.screen again
  notification.post {"id": "job", "text": "In the network settings"}
  notification.update {"id": "job", "state": "gone"}
  ```

  Some TV apps draw their own screen (YouTube does) and `ui.screen` finds nothing in them: use `screen.capture`. Protected video is black in a capture.
- Voice chat: a button on the remote starts a call with Bake's voice server (the voice playground's `/ws`), over whatever app is on, and the same button or Back ends it. A banner says Listening, Thinking or Speaking, and other sound dips meanwhile. The server's address and the button are set on the app's screen. The microphone is open only during a call, and voice chat does nothing, and the remote's keys don't pass through Rook, until both are set. Not every button can be chosen: Android TV keeps the Assistant button to itself.
- `:probe:assembleDebug` builds a small separate app (`android/probe`, never part of the release) that logs which keys and which microphone a box's remote gives an app.
