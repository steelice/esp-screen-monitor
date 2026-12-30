#!/usr/bin/env bash
# Flash the firmware while the host agent is installed: the agent holds the
# serial port, so stop it, upload, and start it again (SPEC FR-A7).
# Builds = links (docs/TRANSPORTS.md §1); saved networks and the pairing key
# survive a switch (NVS isn't touched).
#   scripts/flash.sh            -> default_envs in platformio.ini (= all)
#   scripts/flash.sh all        -> USB + Wi-Fi or Bluetooth LE, one per boot (e32r32p-wifi-ble;
#                                  switch with scripts/radio.sh wifi|ble, no reflash)
#   scripts/flash.sh wifi|ble|usb, or a full env name (e32r32p-ble, ...)
set -euo pipefail

case "${1:-}" in
  all)  ENV=e32r32p-wifi-ble ;;
  wifi) ENV=e32r32p-wifi ;;
  ble)  ENV=e32r32p-ble ;;
  usb)  ENV=e32r32p ;;
  *)    ENV="${1:-}" ;;  # empty = default_envs
esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PIO="${PIO:-$HOME/.platformio/penv/bin/pio}"
CTL="$ROOT/scripts/agent.sh"

was_running=0
if launchctl print "gui/$(id -u)/local.work-monitor.agent" >/dev/null 2>&1; then
  was_running=1
  "$CTL" stop
fi
restart() { [[ $was_running -eq 1 ]] && "$CTL" start || true; }
trap restart EXIT

"$PIO" run -d "$ROOT/firmware" ${ENV:+-e "$ENV"} -t upload
