"""Which Wi-Fi this Mac is on — for `wifi here` (docs/TRANSPORTS.md §3).

Since macOS 14.4 command-line tools get "<redacted>" instead of the network
name unless they hold Location Services. `sudo ipconfig setverbose 1` (once)
makes `ipconfig getsummary` show it again. Visible either way: the current
network's channel/band and security, and the list of known networks — enough
to ask the user one quick question instead of making them type the name.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

REDACTED = "<redacted>"


def _out(run, argv: list[str], timeout: float = 10) -> str:
    try:
        r = run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def device(run=subprocess.run) -> str:
    """BSD name of the Wi-Fi interface (en0 on every recent Mac)."""
    m = re.search(r"Hardware Port: Wi-Fi\nDevice: (\S+)",
                  _out(run, ["/usr/sbin/networksetup", "-listallhardwareports"]))
    return m.group(1) if m else "en0"


def current(run=subprocess.run) -> dict | None:
    """{"dev", "ssid" (None = hidden by macOS), "channel", "band" ("2.4"/"5"/"6"/None),
    "security", "open", "enterprise"}; None = this Mac isn't on Wi-Fi."""
    dev = device(run)
    ssid = None
    m = re.search(r"^\s*SSID : (.+)$", _out(run, ["/usr/sbin/ipconfig", "getsummary", dev]), re.M)
    if m and m.group(1).strip() != REDACTED:
        ssid = m.group(1).strip()
    try:
        sp = json.loads(_out(run, ["/usr/sbin/system_profiler", "SPAirPortDataType", "-json"], 60) or "{}")
    except ValueError:
        sp = {}
    cur = None
    for block in sp.get("SPAirPortDataType", []):
        for itf in block.get("spairport_airport_interfaces", []):
            if itf.get("_name") == dev:
                cur = itf.get("spairport_current_network_information")
    if not cur:
        return None if not ssid else {"dev": dev, "ssid": ssid, "channel": "", "band": None,
                                      "security": "", "open": None, "enterprise": False}
    if ssid is None and cur.get("_name") not in (None, "", REDACTED):
        ssid = cur["_name"]
    channel = str(cur.get("spairport_network_channel") or "")
    band = next((b for b, tag in (("2.4", "2GHz"), ("5", "5GHz"), ("6", "6GHz")) if tag in channel), None)
    # macOS 27 reports some modes without the leading "s" ("pairport_security_mode_wpa3_transition")
    sec = re.sub(r"^s?pairport_security_mode_", "", str(cur.get("spairport_security_mode") or ""))
    return {"dev": dev, "ssid": ssid, "channel": channel, "band": band, "security": sec,
            "open": sec == "none" if sec else None, "enterprise": "enterprise" in sec}


def known(dev: str, run=subprocess.run) -> list[str]:
    """Known networks, most preferred first (names stay visible)."""
    out = _out(run, ["/usr/sbin/networksetup", "-listpreferredwirelessnetworks", dev])
    return [ln.strip() for ln in out.splitlines()[1:] if ln.strip()]


def ask(names: list[str], run=subprocess.run) -> str | None:
    """The user picks the current network: a numbered list in a terminal, a
    system list dialog without one (e.g. run via `!` from Claude Code)."""
    names = names[:9]
    if sys.stdin.isatty():
        print("macOS hides the current network's name from scripts. Which one is this Mac on?")
        for i, n in enumerate(names, 1):
            print(f"  {i}. {n}")
        try:
            a = input(f"number or name{' [1]' if names else ''}: ").strip()
        except EOFError:
            return None
        if not a:
            return names[0] if names else None
        if a.isdigit() and 1 <= int(a) <= len(names):
            return names[int(a) - 1]
        return a
    if names:
        script = ['on run argv',
                  'set r to choose from list argv with title "Work Monitor" '
                  'with prompt "Which Wi-Fi is this Mac on?" default items {item 1 of argv}',
                  'if r is false then return ""',
                  'return item 1 of r',
                  'end run']
    else:
        script = ['on run argv',
                  'text returned of (display dialog "Wi-Fi network name" default answer "" '
                  'with title "Work Monitor")',
                  'end run']
    out = _out(run, ["/usr/bin/osascript", *sum((["-e", s] for s in script), []), *names], 300)
    return out.strip() or None
