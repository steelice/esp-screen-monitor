#!/usr/bin/env bash
# Build the BLE bridge (.app bundle) and (re)load its LaunchAgent.
# Called by host/install.sh; safe to run alone — touches nothing in ~/.claude.
# First run: macOS asks once to give "Work Monitor Bluetooth" Bluetooth access.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/share/work-monitor"
APP="$DEST/WorkMonitorBLE.app"
LABEL="local.work-monitor.ble"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

command -v swiftc >/dev/null 2>&1 || { echo "ble: swiftc not found (xcode-select --install) — skipped"; exit 0; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
NEW="$tmp/WorkMonitorBLE.app"
mkdir -p "$NEW/Contents/MacOS"
swiftc -O -swift-version 5 -o "$NEW/Contents/MacOS/wm-ble" "$SRC/wm_ble.swift"
cp "$SRC/Info.plist" "$NEW/Contents/Info.plist"
codesign --force --sign - "$NEW" 2>/dev/null  # ad-hoc; deterministic for the same code

# TCC keys the Bluetooth grant to the code hash: changed code = a new permission
# prompt. Keep the installed bundle when the signed binary is byte-identical.
if [[ -d "$APP" ]] && cmp -s "$APP/Contents/MacOS/wm-ble" "$NEW/Contents/MacOS/wm-ble" \
   && cmp -s "$APP/Contents/Info.plist" "$NEW/Contents/Info.plist"; then
  echo "ble: helper unchanged"
else
  mkdir -p "$DEST"
  rm -rf "$APP"
  mv "$NEW" "$APP"
  echo "ble: helper built -> $APP"
fi

mkdir -p "$HOME/Library/Logs/work-monitor" "$HOME/Library/LaunchAgents"
sed "s#__HOME__#$HOME#g" "$SRC/../launchd/$LABEL.plist" > "$PLIST"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 50); do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 0.1; done
for i in 1 2 3 4 5; do
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && break
  [[ $i -eq 5 ]] && { echo "ble: launchctl bootstrap failed" >&2; exit 1; }
  sleep 1
done
echo "ble: running; log ~/Library/Logs/work-monitor/ble.log"
