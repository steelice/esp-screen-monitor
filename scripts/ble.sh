#!/usr/bin/env bash
# Bluetooth LE link (docs/TRANSPORTS.md §2.3):
#   scripts/ble.sh status    bridge (host/ble), its permission, pairing
#   scripts/ble.sh pair      put the pairing key on the board over USB
#                            (BLE-only build; with Wi-Fi, `wifi.sh add` already did it)
#   scripts/ble.sh log       follow the bridge log
# pair needs the serial port, so the agent is stopped and started around it.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$HOME/.local/share/work-monitor/venv/bin/python}"
CTL="$ROOT/scripts/agent.sh"
LOG="$HOME/Library/Logs/work-monitor/ble.log"
LABEL="local.work-monitor.ble"

case "${1:-status}" in
  status)
    if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
      echo "bridge: loaded"
    else
      echo "bridge: not loaded (host/ble/install.sh)"
    fi
    if [[ -f "$LOG" ]]; then
      grep -E "authorization|bluetooth " "$LOG" | tail -1 | sed 's/^/  last state: /'
      tail -3 "$LOG" | sed 's/^/  /'
    fi
    cd "$ROOT/host" && "$PY" -m wm_agent ble status
    grep -aE "link up|BLE link" "$HOME/Library/Logs/work-monitor/agent.log" 2>/dev/null | tail -1 | sed 's/^/agent: /'
    ;;
  pair)
    was_running=0
    if launchctl print "gui/$(id -u)/local.work-monitor.agent" >/dev/null 2>&1; then
      was_running=1
      "$CTL" stop
    fi
    restart() { [[ $was_running -eq 1 ]] && "$CTL" start || true; }
    trap restart EXIT
    cd "$ROOT/host" && "$PY" -m wm_agent ble pair "${@:2}"
    ;;
  log) tail -f "$LOG" ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
