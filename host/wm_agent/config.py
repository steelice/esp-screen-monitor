"""Config loading: ~/.config/work-monitor/config.toml over built-in defaults.

No secrets live here — the PR token comes from Keychain / `gh` (ARCHITECTURE.md §3.4).
"""
from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path

DEFAULT_PATH = Path("~/.config/work-monitor/config.toml").expanduser()

DEFAULTS: dict = {
    "serial": {
        "port": "",           # empty -> autodetect CH340 (1A86:7523)
        "baud": 115200,
    },
    "agent": {
        "state_dir": "~/.local/state/work-monitor",
        "scan_ms": 250,
        "debounce_ms": 150,
        "keepalive_s": 10,
    },
    "claude": {
        "working_stale_min": 30,   # FR-C9
        "idle_stale_min": 120,
        "max_chips": 3,
    },
    # account id (basename of CLAUDE_CONFIG_DIR, or "default") -> short label (FR-C11)
    "accounts": {},
    "prs": {
        "enabled": True,
        "provider": "github",      # via gh CLI; "stub" = demo data; "none" hides the block
        "poll_s": 120,
        "max_backoff_s": 600,
        "items": 3,
        "gh_hostname": "",         # GitHub Enterprise host for `gh api --hostname`; "" = github.com
        "query_mine": "is:pr is:open archived:false author:@me",
        "query_review": "is:pr is:open archived:false review-requested:@me",
    },
    # Next meeting in the header (FR-D1), from the EventKit helper's dump.
    "calendar": {
        "enabled": True,
        "calendars": [],           # calendar titles to use; [] = all but subscribed/birthdays
        "min_attendees": 2,        # the count includes you: 2 = someone else is invited
        "horizon_h": 12,           # count down to meetings starting within this many hours
    },
    # Wi-Fi link (docs/TRANSPORTS.md §2.2); used once paired (scripts/wifi.sh add).
    "wifi": {
        "enabled": True,
        "port": 7777,
        "retry_s": 5,              # connect attempts while there is no link
        "pairing_file": "~/.config/work-monitor/device.json",
    },
    # Bluetooth LE link (docs/TRANSPORTS.md §2.3) via the Swift bridge (host/ble);
    # tried after Wi-Fi, before USB, once a pairing key exists.
    "ble": {
        "enabled": True,
        "socket": "",              # "" = <agent.state_dir>/ble.sock (where the bridge listens)
        "retry_s": 15,             # after a failed attempt (board not around: the bridge scans 6 s)
        "hello_wait_s": 10,        # scan + connect + discovery, then the board's hello
    },
    # Slack Dock-badge warning in the header (FR-D2).
    "slack": {
        "enabled": True,
        "bundle_id": "com.tinyspeck.slackmacgap",
        "poll_s": 15,              # only while the board is connected
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | os.PathLike | None = None) -> dict:
    p = Path(path or os.environ.get("WM_CONFIG") or DEFAULT_PATH).expanduser()
    user = {}
    if p.exists():
        with p.open("rb") as f:
            user = tomllib.load(f)
    cfg = _merge(DEFAULTS, user)
    cfg["agent"]["state_dir"] = str(Path(cfg["agent"]["state_dir"]).expanduser())
    cfg["_path"] = str(p)
    return cfg
