#!/usr/bin/env bash
# Install the TV build on an Android TV box and turn on what it needs, over adb: Google TV may not show
# the switches for an app installed from a file. The box needs its developer options' network debugging on,
# and somebody to accept this computer's debugging prompt on the TV the first time.
# Usage: tv-setup.sh BOX APK      (BOX: its address, such as 192.168.1.50 or 192.168.1.50:5555, or an adb serial)
# Undo:  adb -s BOX uninstall systems.bake.rook.core      (the switches go with the app)
set -euo pipefail
[ $# = 2 ] || { sed -n '2,6s/^# //p' "$0" >&2; exit 2; }
box=$1 apk=$2 app=systems.bake.rook.core
if [[ $box == *.* ]]; then
  [[ $box == *:* ]] || box=$box:5555
  adb connect "$box"
fi
on() { adb -s "$box" shell "$@" < /dev/null; }

adb -s "$box" install -r "$apk"
on pm grant $app android.permission.POST_NOTIFICATIONS
on pm grant $app android.permission.RECORD_AUDIO      # voice chat: open only during a call
on appops set $app SYSTEM_ALERT_WINDOW allow
on cmd notification allow_listener $app/$app.worker.NotificationListener
# The accessibility services already on stay on.
hands=$app/$app.worker.Hands
now=$(on settings get secure enabled_accessibility_services | tr -d '\r')
case ":$now:" in
  *":$hands:"*) ;;
  :null:|::) on settings put secure enabled_accessibility_services "$hands" ;;
  *) on settings put secure enabled_accessibility_services "'$now:$hands'" ;;
esac
on settings put secure accessibility_enabled 1
on am start -n $app/.MainActivity
