#!/usr/bin/env bash
# Pair the board with Wi-Fi over USB (docs/TRANSPORTS.md §3):
#   scripts/wifi.sh here                 # the network this Mac is on now (new place);
#                                        # a board running Bluetooth is switched to Wi-Fi
#   scripts/wifi.sh add "Network name"   # password: Keychain or a hidden dialog
#   scripts/wifi.sh status
#   scripts/wifi.sh forget
# The agent holds the serial port, so stop it, run the command, start it again.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$HOME/.local/share/work-monitor/venv/bin/python}"
CTL="$ROOT/scripts/agent.sh"

was_running=0
if launchctl print "gui/$(id -u)/local.work-monitor.agent" >/dev/null 2>&1; then
  was_running=1
  "$CTL" stop
fi
restart() { [[ $was_running -eq 1 ]] && "$CTL" start || true; }
trap restart EXIT

cd "$ROOT/host" && "$PY" -m wm_agent wifi "$@"
