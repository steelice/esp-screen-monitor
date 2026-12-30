#!/usr/bin/env bash
# Which radio the two-radio firmware (scripts/flash.sh all) runs — one per
# boot, so the other one's memory stays free (docs/TRANSPORTS.md §1):
#   scripts/radio.sh             what runs now
#   scripts/radio.sh wifi        Wi-Fi: saved networks (add one: scripts/wifi.sh here)
#   scripts/radio.sh ble         Bluetooth LE: no network needed (hotel, client isolation, train)
# Over USB: the agent holds the port, so it's stopped and started around it.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$HOME/.local/share/work-monitor/venv/bin/python}"
CTL="$ROOT/scripts/agent.sh"

case "${1:-status}" in
  wifi|ble|status) ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac

was_running=0
if launchctl print "gui/$(id -u)/local.work-monitor.agent" >/dev/null 2>&1; then
  was_running=1
  "$CTL" stop
fi
restart() { [[ $was_running -eq 1 ]] && "$CTL" start || true; }
trap restart EXIT

cd "$ROOT/host" && "$PY" -m wm_agent radio "$@"
