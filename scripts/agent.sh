#!/usr/bin/env bash
# Control the work-monitor agent (LaunchAgent local.work-monitor.agent).
#   scripts/agent.sh status    running? pid, CPU, memory, last log lines (default)
#   scripts/agent.sh stop      stop now; it comes back at next login
#   scripts/agent.sh start     start (after stop)
#   scripts/agent.sh restart   restart, e.g. after editing ~/.config/work-monitor/config.toml
#   scripts/agent.sh disable   stop and don't start at login until 'enable'
#   scripts/agent.sh enable    undo 'disable' and start
#   scripts/agent.sh log       follow the log
set -euo pipefail

LABEL="local.work-monitor.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
LOG="$HOME/Library/Logs/work-monitor/agent.log"

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

stop() {
  loaded || { echo "already stopped"; return; }
  launchctl bootout "$DOMAIN/$LABEL" || true
  for _ in $(seq 50); do loaded || break; sleep 0.1; done  # bootout is asynchronous
  echo "stopped"
}

start() {
  [[ -f "$PLIST" ]] || { echo "not installed: run host/install.sh" >&2; exit 1; }
  loaded && { echo "already running"; return; }
  for i in 1 2 3 4 5; do
    launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && { echo "started"; return; }
    sleep 1
  done
  echo "launchctl bootstrap failed (disabled? try: $0 enable)" >&2
  exit 1
}

case "${1:-status}" in
  status)
    if loaded; then
      pid=$(launchctl print "$DOMAIN/$LABEL" | awk '/^\tpid =/{print $3}')
      if [[ -n "$pid" ]]; then
        ps -o pid=,%cpu=,rss=,etime= -p "$pid" | awk '{printf "running: pid %s, cpu %s%%, mem %.0f MB, up %s\n", $1, $2, $3/1024, $4}'
      else
        echo "loaded but not running (crash-looping? see the log)"
      fi
    else
      echo "stopped"
    fi
    # The calendar helper runs on its own (host/calendar/install.sh); just report it.
    CAL_LOG="$HOME/Library/Logs/work-monitor/calendar.log"
    if launchctl print "$DOMAIN/local.work-monitor.calendar" >/dev/null 2>&1; then
      echo "calendar helper: loaded; $( [[ -f "$CAL_LOG" ]] && tail -1 "$CAL_LOG" )"
    else
      echo "calendar helper: not loaded (host/calendar/install.sh)"
    fi
    BLE_LOG="$HOME/Library/Logs/work-monitor/ble.log"
    if launchctl print "$DOMAIN/local.work-monitor.ble" >/dev/null 2>&1; then
      echo "ble bridge: loaded; $( [[ -f "$BLE_LOG" ]] && tail -1 "$BLE_LOG" )"
    else
      echo "ble bridge: not loaded (host/ble/install.sh)"
    fi
    [[ -f "$LOG" ]] && tail -3 "$LOG"
    ;;
  stop)    stop ;;
  start)   start ;;
  restart) loaded && launchctl kickstart -k "$DOMAIN/$LABEL" && echo "restarted" || start ;;
  disable) stop; launchctl disable "$DOMAIN/$LABEL"; echo "disabled: won't start at login (undo: $0 enable)" ;;
  enable)  launchctl enable "$DOMAIN/$LABEL"; start ;;
  log)     tail -f "$LOG" ;;
  *) sed -n '2,10p' "$0"; exit 2 ;;
esac
