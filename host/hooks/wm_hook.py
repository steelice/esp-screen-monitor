#!/usr/bin/env python3
"""Claude Code hook -> <state>/sessions/<sid>.activity.json

One command for every event; the event comes from stdin `hook_event_name`
(ARCHITECTURE.md §3.1). Contract (FR-H2): stdlib only, no network, fast,
ALWAYS exit 0 — Claude Code must never notice this hook exists.
Kept Python 3.8-compatible on purpose.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

STATE_DIR = os.path.expanduser(os.environ.get("WM_STATE_DIR") or "~/.local/state/work-monitor")
SESS_DIR = os.path.join(STATE_DIR, "sessions")

KEEP = object()  # "leave detail as it was"

# event -> (activity, detail); None detail = derive from the payload
EVENTS = {
    "SessionStart": ("idle", "started"),
    "UserPromptSubmit": ("working", "thinking…"),
    "PreToolUse": ("working", None),
    "PostToolUse": ("working", KEEP),
    "PermissionRequest": ("waiting", None),
    "Notification": ("waiting", None),
    "Stop": ("idle", "done"),
    "StopFailure": ("idle", "error"),
}

# The 60 s "Claude is waiting for your input" nudge is idleness, not a question
# (FR-C8) — keep red for real attention requests only.
IDLE_HINTS = ("waiting for your input", "is idle", "been idle")

# Same state + detail: only refresh updated_at this often (PostToolUse bursts).
TOUCH_EVERY_S = 5

FILE_TOOLS = ("Edit", "MultiEdit", "Write", "Read", "NotebookEdit")


def account_id(env=os.environ) -> str:
    d = env.get("CLAUDE_CONFIG_DIR")
    if not d:
        return "default"
    p = os.path.normpath(os.path.expanduser(d))
    if p == os.path.normpath(os.path.expanduser("~/.claude")):
        return "default"
    base = os.path.basename(p).lstrip(".").lower()
    return re.sub(r"[^a-z0-9_-]", "_", base) or "default"


def _first_line(s) -> str:
    s = (s or "").strip()
    return s.splitlines()[0] if s else ""


def tool_detail(name: str, inp) -> str:
    inp = inp if isinstance(inp, dict) else {}
    if name.startswith("mcp__"):
        parts = name.split("__")
        return "/".join(parts[1:3]) if len(parts) >= 3 else name
    if name == "Bash":
        arg = inp.get("description") or _first_line(inp.get("command"))
    elif name in FILE_TOOLS:
        arg = os.path.basename(inp.get("file_path") or inp.get("notebook_path") or "")
    elif name in ("Grep", "Glob"):
        arg = inp.get("pattern") or ""
    elif name in ("Task", "Agent"):
        arg = inp.get("description") or ""
    elif name == "WebFetch":
        m = re.match(r"^[a-z]+://([^/]+)", inp.get("url") or "")
        arg = m.group(1) if m else ""
    elif name == "WebSearch":
        arg = inp.get("query") or ""
    else:
        arg = ""
    arg = _first_line(str(arg))[:120]  # the agent truncates for the wire; this just bounds the file
    return "{}: {}".format(name, arg) if arg else name


def classify(payload: dict):
    """-> ("end", None) | (activity, detail|KEEP) | None to ignore."""
    ev = payload.get("hook_event_name") or ""
    if ev == "SessionEnd":
        return "end", None
    if ev not in EVENTS:
        return None
    activity, detail = EVENTS[ev]
    tool = payload.get("tool_name") or ""
    if ev == "PreToolUse":
        detail = tool_detail(tool, payload.get("tool_input"))
    elif ev == "PermissionRequest":
        detail = "approve: " + tool_detail(tool, payload.get("tool_input")) if tool else "approve"
    elif ev == "Notification":
        msg = _first_line(str(payload.get("message") or ""))
        if any(h in msg.lower() for h in IDLE_HINTS):
            activity, detail = "idle", KEEP
        else:
            detail = msg[:120] or "needs input"
    return activity, detail


def _load(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def _atomic_write(path: str, obj: dict) -> None:
    tmp = "{}.{}.tmp".format(path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def handle(payload: dict, now: float | None = None, env=os.environ) -> None:
    now = int(time.time() if now is None else now)
    sid = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("session_id") or "")) or "unknown"
    act_path = os.path.join(SESS_DIR, sid + ".activity.json")

    res = classify(payload)
    if res is None:
        return
    activity, detail = res
    if activity == "end":
        for suffix in (".activity.json", ".metrics.json"):
            try:
                os.remove(os.path.join(SESS_DIR, sid + suffix))
            except OSError:
                pass
        return

    old = _load(act_path)
    if detail is KEEP:
        detail = old.get("detail", "")
    same = old.get("activity") == activity and old.get("detail") == detail
    if same and now - int(old.get("updated_at") or 0) < TOUCH_EVERY_S:
        return  # nothing new; skip the write

    os.makedirs(SESS_DIR, exist_ok=True)
    _atomic_write(act_path, {
        "sid": sid,
        "account": account_id(env),
        "cwd": payload.get("cwd") or old.get("cwd") or os.getcwd(),
        "activity": activity,
        "detail": detail,
        "event": payload.get("hook_event_name"),
        "since": int(old.get("since") or now) if old.get("activity") == activity else now,
        "updated_at": now,
    })


def main() -> None:
    try:
        raw = "" if sys.stdin.isatty() else sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            handle(payload)
    except Exception:
        pass  # never fail a hook


if __name__ == "__main__":
    main()
    sys.exit(0)
