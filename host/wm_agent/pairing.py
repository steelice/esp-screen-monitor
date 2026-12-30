"""Wi-Fi pairing with the board (docs/TRANSPORTS.md §3–4).

~/.config/work-monitor/device.json (0600): {"name", "host", "ip", "port", "token", "ssid", "radio"}.
The token is a shared 128-bit key: the board sends a nonce in its Wi-Fi / BLE
hello, the agent answers HMAC-SHA256(token, nonce); the token never goes over
the air. "name" is the board's BLE name (= mDNS host without ".local");
Wi-Fi needs "host" or "ip", BLE only the token. "radio" is the one the
two-radio build last reported ("wifi" / "ble"): the agent tries it first.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import subprocess
from pathlib import Path

DEFAULT_FILE = Path("~/.config/work-monitor/device.json").expanduser()


def path(cfg: dict) -> Path:
    return Path(cfg["wifi"]["pairing_file"]).expanduser()


def load(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("token") and (d.get("host") or d.get("ip") or d.get("name")) else None


def save(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
        f.write("\n")
    tmp.replace(p)


def new_token() -> str:
    return secrets.token_hex(16)


def answer(token: str, nonce: str) -> str:
    return hmac.new(token.encode(), nonce.encode(), hashlib.sha256).hexdigest()


def wifi_password(ssid: str, run=subprocess.run) -> str | None:
    """From the Keychain (macOS asks the user to allow it), else a hidden
    dialog. Never printed; None = the user cancelled."""
    try:
        r = run(["/usr/bin/security", "find-generic-password", "-D", "AirPort network password",
                 "-a", ssid, "-w"], capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.rstrip("\n")
    except (OSError, subprocess.TimeoutExpired):
        pass
    script = ['on run argv',
              'text returned of (display dialog ("Wi-Fi password for " & item 1 of argv) '
              'default answer "" with hidden answer with title "Work Monitor")',
              'end run']
    try:
        r = run(["/usr/bin/osascript", *sum((["-e", s] for s in script), []), ssid],
                capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None
