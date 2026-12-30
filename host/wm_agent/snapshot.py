"""Snapshot assembly and size discipline (PROTOCOL.md §4–5)."""
from __future__ import annotations

import json
import time

from . import PROTO

MAX_LINE = 4000  # bytes, leaves headroom under the device's 4096 incl. '\n'


def truncate_utf8(s: str | None, max_bytes: int) -> str | None:
    """Cut on a character boundary and append '…' if anything was dropped."""
    if s is None:
        return None
    b = s.encode("utf-8")
    if len(b) <= max_bytes:
        return s
    ell = "…".encode("utf-8")
    return b[: max_bytes - len(ell)].decode("utf-8", "ignore") + "…"


def local_tz_offset(now: float) -> int:
    return time.localtime(now).tm_gmtoff


def build(seq: int, claude: dict | None, prs: dict | None, now: float | None = None,
          cal: dict | None = None, slack: dict | None = None) -> dict:
    now = time.time() if now is None else now
    return {
        "v": PROTO,
        "t": "state",
        "seq": seq,
        "now": int(now),
        "tz": local_tz_offset(now),
        "claude": claude,
        "prs": prs,
        "cal": cal,
        "slack": slack,
    }


def encode(snap: dict) -> bytes:
    return (json.dumps(snap, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def fit(snap: dict, limit: int = MAX_LINE) -> dict:
    """Drop optional detail until the line fits (PROTOCOL.md §5)."""
    if len(encode(snap)) <= limit:
        return snap
    prs = snap.get("prs") or {}
    for key in ("mine", "review"):
        if isinstance(prs.get(key), dict):
            prs[key]["items"] = []
            if len(encode(snap)) <= limit:
                return snap
    claude = snap.get("claude") or {}
    if claude.get("sessions"):
        claude["more"] = claude.get("more", 0) + len(claude["sessions"])
        claude["sessions"] = []
    return snap


def content_key(snap: dict) -> str:
    """Identity of a snapshot ignoring now/seq — used to detect real changes."""
    return json.dumps({k: snap.get(k) for k in ("claude", "prs", "cal", "slack")}, sort_keys=True)
