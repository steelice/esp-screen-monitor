#!/usr/bin/env python3
"""Claude Code statusLine tee — FR-H3, ARCHITECTURE.md §3.2.

    wm_statusline.py [--chain FILE]

1. read the statusline JSON from stdin once;
2. write <state>/sessions/<sid>.metrics.json (model, context %, cost) and
   <state>/limits/<account>.json (rate_limits — only when present);
3. run the ORIGINAL statusline, stored verbatim in
   ~/.config/work-monitor/statusline-chain.sh (or --chain FILE), with the same
   stdin via /bin/sh, and print its output; if there is none or it fails,
   print a compact fallback line.
Never raises; Python 3.8-compatible.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wm_hook import STATE_DIR, SESS_DIR, _atomic_write, _load, account_id  # noqa: E402

LIMITS_DIR = os.path.join(STATE_DIR, "limits")
CHAIN_FILE = os.path.expanduser(
    os.environ.get("WM_STATUSLINE_CHAIN") or "~/.config/work-monitor/statusline-chain.sh")
CHAIN_TIMEOUT_S = 3


def _num(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def record(d: dict, now: float | None = None, env=os.environ) -> None:
    now = int(time.time() if now is None else now)
    acct = account_id(env)
    sid = "".join(c for c in str(d.get("session_id") or "") if c.isalnum() or c in "-_")

    if sid:
        cw = d.get("context_window") or {}
        ctx = _num(cw.get("used_percentage"))
        cost = _num((d.get("cost") or {}).get("total_cost_usd"))
        os.makedirs(SESS_DIR, exist_ok=True)
        _atomic_write(os.path.join(SESS_DIR, sid + ".metrics.json"), {
            "sid": sid,
            "account": acct,
            "model": (d.get("model") or {}).get("display_name"),
            "context_pct": None if ctx is None else round(ctx, 1),
            "cost_usd": None if cost is None else round(cost, 4),
            "updated_at": now,
        })

    rl = d.get("rate_limits") or {}
    windows = {}
    for key in ("five_hour", "seven_day"):
        w = rl.get(key) or {}
        pct = _num(w.get("used_percentage"))
        if pct is not None:
            windows[key] = {"pct": round(pct, 1), "resets_at": w.get("resets_at")}
    if windows:  # keep last known values between messages without rate_limits
        path = os.path.join(LIMITS_DIR, acct + ".json")
        state = _load(path)
        state.update(windows)
        state.update({"account": acct, "updated_at": now})
        os.makedirs(LIMITS_DIR, exist_ok=True)
        _atomic_write(path, state)


def run_chain(raw: str, chain_file: str):
    if not os.path.isfile(chain_file):
        return None
    try:
        out = subprocess.run(["/bin/sh", chain_file], input=raw, capture_output=True,
                             text=True, timeout=CHAIN_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0 and not out.stdout.strip():
        return None
    return out.stdout


def fallback_line(d: dict) -> str:
    def pct(v):
        v = _num(v)
        return "--" if v is None else str(int(round(v)))
    parts = ["[{}]".format((d.get("model") or {}).get("display_name") or "?")]
    cw = (d.get("context_window") or {}).get("used_percentage")
    if cw is not None:
        parts.append("ctx {}%".format(pct(cw)))
    rl = d.get("rate_limits") or {}
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        p = (rl.get(key) or {}).get("used_percentage")
        if p is not None:
            parts.append("{} {}%".format(label, pct(p)))
    return "  ".join(parts) + "\n"


def main(argv) -> None:
    chain_file = CHAIN_FILE
    if len(argv) >= 3 and argv[1] == "--chain":
        chain_file = os.path.expanduser(argv[2])
    raw = "" if sys.stdin.isatty() else sys.stdin.read()
    try:
        d = json.loads(raw) if raw.strip() else {}
        d = d if isinstance(d, dict) else {}
    except ValueError:
        d = {}
    try:
        record(d)
    except Exception:
        pass
    out = run_chain(raw, chain_file)
    sys.stdout.write(out if out is not None else fallback_line(d))


if __name__ == "__main__":
    main(sys.argv)
