#!/usr/bin/env bash
# Build the calendar helper (.app bundle) and (re)load its LaunchAgent.
# Called by host/install.sh; safe to run alone — touches nothing in ~/.claude.
# First run: macOS asks once to give "Work Monitor Calendar" calendar access.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/share/work-monitor"
APP="$DEST/WorkMonitorCalendar.app"
LABEL="local.work-monitor.calendar"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

command -v swiftc >/dev/null 2>&1 || { echo "calendar: swiftc not found (xcode-select --install) — skipped"; exit 0; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
NEW="$tmp/WorkMonitorCalendar.app"
mkdir -p "$NEW/Contents/MacOS"
swiftc -O -swift-version 5 -o "$NEW/Contents/MacOS/wm-calendar" "$SRC/wm_calendar.swift"
cp "$SRC/Info.plist" "$NEW/Contents/Info.plist"
codesign --force --sign - "$NEW" 2>/dev/null  # ad-hoc; deterministic for the same code

# TCC keys the calendar grant to the code hash: changed code = a new permission
# prompt. Keep the installed bundle when the signed binary is byte-identical.
if [[ -d "$APP" ]] && cmp -s "$APP/Contents/MacOS/wm-calendar" "$NEW/Contents/MacOS/wm-calendar" \
   && cmp -s "$APP/Contents/Info.plist" "$NEW/Contents/Info.plist"; then
  echo "calendar: helper unchanged"
else
  mkdir -p "$DEST"
  rm -rf "$APP"
  mv "$NEW" "$APP"
  echo "calendar: helper built -> $APP"
fi

mkdir -p "$HOME/Library/Logs/work-monitor" "$HOME/Library/LaunchAgents"
sed "s#__HOME__#$HOME#g" "$SRC/../launchd/$LABEL.plist" > "$PLIST"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 50); do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 0.1; done
for i in 1 2 3 4 5; do
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && break
  [[ $i -eq 5 ]] && { echo "calendar: launchctl bootstrap failed" >&2; exit 1; }
  sleep 1
done
echo "calendar: running; log ~/Library/Logs/work-monitor/calendar.log"
