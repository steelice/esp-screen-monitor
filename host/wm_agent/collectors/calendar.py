"""Next meeting for the header (SPEC FR-D1, ARCHITECTURE.md §3.7).

Reads <state>/calendar.json, which the EventKit helper (host/calendar) dumps
as-is; deciding what counts as a meeting lives here (fat agent). All times on
the wire are absolute: the device computes the countdown / time left itself.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..snapshot import truncate_utf8

FILE = "calendar.json"
TITLE_MAX = 40  # bytes; the device fits it to the header width anyway
_ACCEPTED = ("accepted", "organizer")


def path(cfg: dict) -> Path:
    return Path(cfg["agent"]["state_dir"]) / FILE


def load(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def clean_title(s: str) -> str:
    """Drop what the u8g2 fonts can't draw (emoji, variation selectors)."""
    s = "".join(ch for ch in s if ord(ch) <= 0xFFFF and not 0xFE00 <= ord(ch) <= 0xFE0F
                and not 0xD800 <= ord(ch) <= 0xDFFF)
    return re.sub(r"\s+", " ", s).strip() or "meeting"


def is_meeting(e: dict, c: dict) -> bool:
    if e.get("all_day") or e.get("free") or e.get("status") == "declined":
        return False
    cals = c["calendars"]
    if cals and e.get("calendar") not in cals:
        return False
    if not cals and e.get("cal_type") in ("subscription", "birthday"):
        return False
    # The count includes you: a solo block (focus time, lunch) has 0 or 1.
    if (e.get("attendees") or 0) < c["min_attendees"]:
        return False
    return True


def _meetings(events: list, c: dict) -> list[tuple[int, int, dict]]:
    out = []
    for e in events:
        try:
            start, end = int(e["start"]), int(e["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > start and is_meeting(e, c):
            out.append((start, end, e))
    return out


def pick(events: list, cfg: dict, now: float) -> dict | None:
    """The meeting to show. One in progress wins (the device draws a progress
    bar and the time left); otherwise the earliest that starts within the
    horizon (countdown). Overlaps, rare: an accepted one beats a tentative
    one, then the one that started last — so a meeting inside a long block
    (offsite, hackathon) takes over and the block comes back after it."""
    c = cfg["calendar"]
    ms = _meetings(events, c)
    live = [(s, en, e) for s, en, e in ms if s <= now < en]
    if live:
        s, en, e = min(live, key=lambda m: (m[2].get("status") not in _ACCEPTED, -m[0]))
    else:
        hi = now + c["horizon_h"] * 3600
        soon = [(s, en, e) for s, en, e in ms if now < s <= hi]
        if not soon:
            return None
        s, en, e = min(soon, key=lambda m: (m[0], m[2].get("status") not in _ACCEPTED))
    return {"title": truncate_utf8(clean_title(str(e.get("title") or "")), TITLE_MAX),
            "start": s, "end": en}


def next_change(events: list, cfg: dict, now: float) -> float | None:
    """Earliest moment after `now` when pick() may answer differently (a start,
    an end, or a start entering the horizon), so the agent can wake right then
    instead of up to FULL_SCAN_S late."""
    c = cfg["calendar"]
    horizon = c["horizon_h"] * 3600
    ts = [t for s, en, _ in _meetings(events, c) for t in (s, en, s - horizon) if t > now]
    return min(ts) if ts else None


def collect(cfg: dict, now: float) -> tuple[dict | None, float | None]:
    """-> (PROTOCOL.md §4.4 block or None, next_change). None when disabled,
    no access or nothing ahead."""
    if not cfg["calendar"]["enabled"]:
        return None, None
    d = load(path(cfg))
    if not d or d.get("access") != "granted":
        return None, None
    events = d.get("events") or []
    return pick(events, cfg, now), next_change(events, cfg, now)
