"""Slack unread warning for the header (SPEC FR-D2, ARCHITECTURE.md §3.7).

No token, no Slack app approval: the number on Slack's Dock icon, read via
LaunchServices (`lsappinfo`, ~1 ms). Slack puts DMs + mentions there; a "•"
means unread channels only, which is not worth a warning.
"""
from __future__ import annotations

import re
import subprocess

LSAPPINFO = "/usr/bin/lsappinfo"


def parse(out: str) -> int | None:
    """lsappinfo output -> badge count; 0 = only a dot; None = no badge / not running."""
    m = re.search(r'"label"="([^"]*)"', out)
    if not m:
        return None
    n = re.match(r"\s*(\d+)", m.group(1))  # "6", "99+"
    return int(n.group(1)) if n else 0


def badge(bundle_id: str) -> int | None:
    try:
        out = subprocess.run([LSAPPINFO, "info", "-only", "StatusLabel", "-app", bundle_id],
                             capture_output=True, text=True, timeout=2, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse(out.stdout)


def to_wire(n: int | None) -> dict | None:
    """PROTOCOL.md §4.5."""
    return {"n": n} if n else None
