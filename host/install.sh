#!/usr/bin/env bash
# Install the work-monitor agent + Claude Code hooks on this Mac (SPEC FR-A1, FR-H4).
#   host/install.sh                                 # account in ~/.claude
#   host/install.sh --claude-dir ~/.claude-work     # repeat once per Claude account
# Safe to re-run: code is replaced, config is kept, settings.json merge is idempotent.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/share/work-monitor"
CONF="$HOME/.config/work-monitor"
LOGS="$HOME/Library/Logs/work-monitor"
LABEL="local.work-monitor.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

CLAUDE_DIRS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --claude-dir) CLAUDE_DIRS+=("$2"); shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ ${#CLAUDE_DIRS[@]} -eq 0 ]] && CLAUDE_DIRS=("$HOME/.claude")

# Python >= 3.11 (tomllib). macOS /usr/bin/python3 is often 3.9, so look around.
PY=""
for c in "${PYTHON:-}" python3.14 python3.13 python3.12 python3.11 /opt/homebrew/bin/python3 python3; do
  [[ -n "$c" ]] && command -v "$c" >/dev/null 2>&1 || continue
  if "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
[[ -n "$PY" ]] || { echo "need Python >= 3.11 (brew install python)" >&2; exit 1; }
echo "python: $PY"

mkdir -p "$DEST" "$CONF" "$LOGS" "$HOME/Library/LaunchAgents"
rm -rf "$DEST/wm_agent" "$DEST/hooks"
cp -R "$SRC/wm_agent" "$SRC/hooks" "$DEST/"
find "$DEST/wm_agent" "$DEST/hooks" -name __pycache__ -prune -exec rm -rf {} +

[[ -x "$DEST/venv/bin/python" ]] || "$PY" -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install -q --disable-pip-version-check -r "$SRC/requirements.txt"

if [[ ! -f "$CONF/config.toml" ]]; then
  cp "$SRC/config.example.toml" "$CONF/config.toml"
  chmod 600 "$CONF/config.toml"
  echo "config: $CONF/config.toml (new)"
fi

for d in "${CLAUDE_DIRS[@]}"; do
  (cd "$DEST" && venv/bin/python -m wm_agent claude-install --claude-dir "$d")
done

sed "s#__HOME__#$HOME#g" "$SRC/launchd/$LABEL.plist" > "$PLIST"
# bootout is asynchronous: bootstrapping before the old instance is gone fails
# with "Bootstrap failed: 5: Input/output error". Wait for it, then retry a bit.
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 50); do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break; sleep 0.1; done
for i in 1 2 3 4 5; do
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && break
  [[ $i -eq 5 ]] && { echo "launchctl bootstrap failed" >&2; exit 1; }
  sleep 1
done

# Next meeting in the header: EventKit helper with its own LaunchAgent (FR-D1).
"$SRC/calendar/install.sh" || echo "calendar helper failed (see above); everything else is installed" >&2

# Bluetooth LE link: CoreBluetooth bridge with its own LaunchAgent (TRANSPORTS §2.3).
"$SRC/ble/install.sh" || echo "BLE bridge failed (see above); everything else is installed" >&2

echo "installed. agent log: $LOGS/agent.log"
echo "check: (cd $DEST && venv/bin/python -m wm_agent snapshot)"
