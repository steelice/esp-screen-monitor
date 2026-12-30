#!/usr/bin/env bash
# Remove the work-monitor agent and its Claude Code hooks; restore the original
# statusLine. Keeps ~/.config/work-monitor (config) and the state dir.
#   host/uninstall.sh [--claude-dir DIR]...
set -euo pipefail

DEST="$HOME/.local/share/work-monitor"
LABEL="local.work-monitor.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

CLAUDE_DIRS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --claude-dir) CLAUDE_DIRS+=("$2"); shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ ${#CLAUDE_DIRS[@]} -eq 0 ]] && CLAUDE_DIRS=("$HOME/.claude")

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"

CAL="local.work-monitor.calendar"
launchctl bootout "gui/$(id -u)/$CAL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$CAL.plist" "$HOME/.local/state/work-monitor/calendar.json"
tccutil reset Calendar "$CAL" >/dev/null 2>&1 || true  # drop the granted calendar access too

BLE="local.work-monitor.ble"
launchctl bootout "gui/$(id -u)/$BLE" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$BLE.plist" "$HOME/.local/state/work-monitor/ble.sock"
tccutil reset BluetoothAlways "$BLE" >/dev/null 2>&1 || true

# Settings first: it needs the installed code + venv.
if [[ -x "$DEST/venv/bin/python" ]]; then
  for d in "${CLAUDE_DIRS[@]}"; do
    (cd "$DEST" && venv/bin/python -m wm_agent claude-uninstall --claude-dir "$d")
  done
fi

rm -rf "$DEST"
echo "uninstalled (config kept in ~/.config/work-monitor)"
