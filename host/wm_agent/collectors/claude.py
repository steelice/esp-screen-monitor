"""Claude block: state files written by hooks/wm_hook.py and hooks/wm_statusline.py.

Inputs (ARCHITECTURE.md §3.1–3.3), under cfg["agent"]["state_dir"]:
    sessions/<sid>.activity.json   {sid, account, cwd, activity, detail, event, since, updated_at}
    sessions/<sid>.metrics.json    {sid, account, model, context_pct, cost_usd, updated_at}
    limits/<account>.json          {account, five_hour{pct,resets_at}, seven_day{...}, updated_at}

Output: the `claude` object of PROTOCOL.md §4.2, or None when nothing is known.

Rules (SPEC FR-C1, C2, C7, C9, C11):
    alive    = activity files younger than working_stale_min (working/waiting)
               or idle_stale_min (idle); anything older than 24 h is deleted
    priority = waiting 3 > working 2 > idle 1
    light    = activity of the top session, or "off"
    focus    = max by (priority, updated_at), merged with its metrics file
    sessions = the rest in the same order, capped at max_chips; overflow -> more
    limits   = file of the focus session's account (else the freshest one)
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from ..snapshot import truncate_utf8

PRIORITY = {"waiting": 3, "working": 2, "idle": 1}
PURGE_AFTER_S = 24 * 3600


def _load(p: Path) -> dict:
    try:
        with p.open(encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _epoch(v) -> int | None:
    """resets_at may arrive as epoch s, epoch ms or ISO-8601 — normalize to s."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v / 1000) if v > 1e12 else int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _project(cwd: str | None) -> str:
    return truncate_utf8(os.path.basename(os.path.normpath(cwd)) if cwd else "?", 24)


def _alive_sessions(sdir: Path, cfg: dict, now: float) -> list[dict]:
    work_s = cfg["claude"]["working_stale_min"] * 60
    idle_s = cfg["claude"]["idle_stale_min"] * 60
    alive = []
    for p in sdir.glob("*.json"):
        d = _load(p)
        try:
            mtime = p.stat().st_mtime
        except OSError:  # removed by SessionEnd between glob and stat
            continue
        age = now - float(d.get("updated_at") or mtime)
        if age > PURGE_AFTER_S:
            p.unlink(missing_ok=True)
            continue
        if not p.name.endswith(".activity.json"):
            continue
        act = d.get("activity")
        if act not in PRIORITY:
            continue
        if age > (idle_s if act == "idle" else work_s):
            continue
        alive.append(d)
    alive.sort(key=lambda d: (PRIORITY[d["activity"]], d.get("updated_at") or 0), reverse=True)
    return alive


def _limits(ldir: Path, account: str | None, labels: dict) -> dict | None:
    files = {p.stem: _load(p) for p in ldir.glob("*.json")} if ldir.is_dir() else {}
    files = {k: v for k, v in files.items() if v}
    if not files:
        return None
    if account not in files:
        account = max(files, key=lambda k: files[k].get("updated_at") or 0)
    d = files[account]

    def win(key):
        w = d.get(key) or {}
        if w.get("pct") is None:
            return None
        return {"pct": round(float(w["pct"]), 1), "reset": _epoch(w.get("resets_at"))}

    out = {"h5": win("five_hour"), "d7": win("seven_day"), "at": int(d.get("updated_at") or 0)}
    # Unlabeled: "claude-work" -> "work" so it fits the 8-byte wire limit.
    label = labels.get(account) or (account.removeprefix("claude-") if len(files) > 1 else "")
    if label:
        out["acct"] = truncate_utf8(label, 8)
    return out


def collect(cfg: dict, now: float) -> dict | None:
    root = Path(cfg["agent"]["state_dir"])
    sdir = root / "sessions"
    alive = _alive_sessions(sdir, cfg, now) if sdir.is_dir() else []
    focus_d = alive[0] if alive else None
    limits = _limits(root / "limits", focus_d.get("account") if focus_d else None,
                     cfg.get("accounts") or {})
    if not alive and limits is None:
        return None

    focus = None
    if focus_d:
        m = _load(sdir / f"{focus_d.get('sid')}.metrics.json")
        ctx, cost = m.get("context_pct"), m.get("cost_usd")
        focus = {
            "sid": str(focus_d.get("sid") or "")[:6],
            "project": _project(focus_d.get("cwd")),
            "activity": focus_d["activity"],
            "detail": truncate_utf8(focus_d.get("detail") or "", 64),
            "since": int(focus_d.get("since") or focus_d.get("updated_at") or now),
            "model": truncate_utf8(m.get("model"), 24),
            "ctx": None if ctx is None else int(round(float(ctx))),
            "cost": None if cost is None else round(float(cost), 2),
        }

    rest = alive[1:]
    cap = cfg["claude"]["max_chips"]
    return {
        "light": focus_d["activity"] if focus_d else "off",
        "focus": focus,
        "sessions": [{"sid": str(d.get("sid") or "")[:6], "project": _project(d.get("cwd")),
                      "activity": d["activity"]} for d in rest[:cap]],
        "more": max(0, len(rest) - cap),
        "limits": limits,
    }
