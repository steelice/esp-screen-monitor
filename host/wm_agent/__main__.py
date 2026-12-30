"""wm-agent CLI (SPEC FR-A6).

    python -m wm_agent ports                  list serial ports, mark CH340
    python -m wm_agent send FIXTURE.json      send a fixture (times shifted to now), print replies
    python -m wm_agent send --probe           does opening the port reset the board?
    python -m wm_agent send --big             4000-byte line must ack, 4200-byte must err
    python -m wm_agent snapshot               print the snapshot the agent would send
    python -m wm_agent run [-v]               the daemon (launchd runs this)
    python -m wm_agent wifi add NAME|here|status|forget   Wi-Fi pairing over USB
    python -m wm_agent ble pair|status        BLE pairing key over USB, bridge status
    python -m wm_agent claude-install   [--claude-dir DIR] [--dry-run]
    python -m wm_agent claude-uninstall [--claude-dir DIR] [--dry-run]

Run from the host/ directory (or put it on PYTHONPATH). Needs Python >= 3.11 + pyserial.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__, snapshot
from .config import load_config

TIME_KEYS = {"now", "since", "reset", "at", "upd", "start", "end"}


def _shift_times(obj, delta: int):
    """Fixtures carry absolute times; move them so countdowns/ages look live."""
    if isinstance(obj, dict):
        return {k: (v + delta if k in TIME_KEYS and isinstance(v, int) and v > 0 else _shift_times(v, delta))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_shift_times(v, delta) for v in obj]
    return obj


def _serial():
    from .transport import serial_link  # imported lazily: `snapshot` works without pyserial
    return serial_link


def cmd_ports(args, cfg) -> int:
    from serial.tools import list_ports
    sl = _serial()
    for p in list_ports.comports():
        vidpid = f"{p.vid:04X}:{p.pid:04X}" if p.vid is not None else "----:----"
        mark = "  <- CH340 (device?)" if (p.vid, p.pid) == sl.CH340 else ""
        print(f"{p.device:40} {vidpid}  {p.description}{mark}")
    return 0


def _talk(s, sl, seconds: float, quiet_acks: bool = False) -> list[dict]:
    msgs = []
    for line in sl.read_lines(s, seconds):
        m = sl.parse(line)
        if not (quiet_acks and m and m.get("t") == "ack"):
            print(("<- " + line) if m else ("   device: " + line))
        if m:
            msgs.append(m)
    return msgs


def _show(s, sl, fx: dict, seq: int, seconds: float, quiet: bool) -> int:
    """Send a fixture (times shifted to now) and keep it alive for `seconds`,
    resending every 5 s so the device never reaches NO LINK."""
    end = time.monotonic() + seconds
    while True:
        live = _shift_times(fx, int(time.time()) - int(fx.get("now", time.time())))
        live["seq"] = seq
        seq += 1
        sl.send(s, live)
        _talk(s, sl, max(0.0, min(5.0, end - time.monotonic())), quiet_acks=quiet)
        if time.monotonic() >= end:
            return seq


def _boots(msgs: list[dict]) -> int | None:
    vals = [m.get("boots") for m in msgs if m.get("t") == "hello" and m.get("boots") is not None]
    return max(vals) if vals else None


def _connect(s, sl) -> list[dict]:
    """Same handshake as the agent: opening the port reboots the board on macOS,
    and bytes sent mid-boot arrive as a fragment — so wait for the boot hello
    first, and only ping if the board didn't reboot."""
    msgs = _talk(s, sl, 3.0)
    if not any(m.get("t") == "hello" for m in msgs):
        sl.send(s, {"v": 1, "t": "ping"})
        msgs += _talk(s, sl, 1.5)
    return msgs


def cmd_send(args, cfg) -> int:
    sl = _serial()
    port = sl.find_port(args.port or cfg["serial"]["port"])
    if not port:
        print("no CH340 port found; pass --port", file=sys.stderr)
        return 1
    print(f"port {port}")

    if args.probe:
        seen = []
        for attempt in (1, 2):
            with sl.open_port(port) as s:
                b = _boots(_connect(s, sl))
                print(f"open #{attempt}: boots={b}")
                seen.append(b)
        if None in seen:
            print("RESULT: no hello received — check firmware/port")
            return 1
        print("RESULT: opening the port RESETS the board" if seen[1] > seen[0]
              else "RESULT: opening the port does NOT reset the board")
        return 0

    with sl.open_port(port) as s:
        _connect(s, sl)
        if args.big:
            for size, expect in ((4000, "ack"), (4200, "err")):
                snap = snapshot.build(seq=size, claude=None, prs=None)
                base = len(snapshot.encode(snap))
                snap["pad"] = "x" * (size - base - len(',"pad":""'))
                n = sl.send(s, snap)
                got = [m.get("t") for m in _talk(s, sl, 2.0)]
                print(f"sent {n} bytes, expect {expect}: {'OK' if expect in got else 'FAIL'} {got}")
            return 0
        fixtures = []
        for path in args.fixtures or []:
            with open(path, encoding="utf-8") as f:
                fixtures.append((path, json.load(f)))
        end, seq = time.monotonic() + args.hold, 1
        while fixtures:
            for path, fx in fixtures:
                print(f"-> {path}", flush=True)
                seq = _show(s, sl, fx, seq, args.wait, quiet=args.hold > 0)
            if time.monotonic() >= end:
                break
    return 0


def _agent_running(cfg) -> bool:
    import fcntl
    try:
        with open(Path(cfg["agent"]["state_dir"]) / "agent.lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_UN)
    except BlockingIOError:
        return True
    except OSError:
        pass
    return False


def _usb_board(cfg, args, script: str):
    """-> (port path, None) or (None, exit code): the agent must not hold the port."""
    sl = _serial()
    if _agent_running(cfg):
        print(f"the agent holds the serial port; use {script} (it stops/starts the agent)", file=sys.stderr)
        return None, 1
    port = sl.find_port(args.port or cfg["serial"]["port"])
    if not port:
        print("no CH340 port found: plug the board in over USB (or pass --port)", file=sys.stderr)
        return None, 1
    return port, None


def _hello(s, sl) -> dict | None:
    msgs = _connect(s, sl)
    hello = next((m for m in reversed(msgs) if m.get("t") == "hello"), None)
    if hello is None:
        print("no hello from the board", file=sys.stderr)
    return hello


def _board_name(hello: dict) -> str:
    return (hello.get("ble") or {}).get("name") or (hello.get("wifi") or {}).get("host") or ""


def _probe_wifi(ip: str, port: int, timeout: float = 3.0) -> str | None:
    """Can this Mac reach the board over Wi-Fi? None = yes (it said hello),
    else why not. The board drops this client as soon as we close."""
    import socket
    try:
        with socket.create_connection((ip, port), timeout=timeout) as c:
            c.settimeout(timeout)
            data = b""
            while b"\n" not in data:
                chunk = c.recv(1024)
                if not chunk:
                    return "closed without a hello"
                data += chunk
        return None if json.loads(data.split(b"\n")[0]).get("t") == "hello" else "not the board"
    except (OSError, ValueError) as e:
        return str(e) or type(e).__name__


def _here(args) -> tuple[str, str] | int:
    """Name + password of the network this Mac is on -> (ssid, psk) or an exit code."""
    from . import macwifi, pairing
    cur = macwifi.current()
    if cur is None and not args.ssid:
        print("this Mac isn't on Wi-Fi", file=sys.stderr)
        return 1
    cur = cur or {"ssid": None, "channel": "", "band": None, "open": None, "enterprise": False, "dev": "en0"}
    ssid = args.ssid or cur["ssid"]
    if not ssid:
        ssid = macwifi.ask(macwifi.known(cur["dev"]))
        if not ssid:
            print("cancelled", file=sys.stderr)
            return 1
        print("(to skip this question: `sudo ipconfig setverbose 1` once lets scripts see the name)")
    here = cur["ssid"] in (None, ssid)  # what we know about security/band is about *this* network
    print(f"network: {ssid!r}" + (f", channel {cur['channel']}, security {cur['security'] or '?'}"
                                  if here and cur["channel"] else ""))
    if here and cur["enterprise"]:
        print("this is WPA-Enterprise (login + password): the board can't join it — use USB or BLE",
              file=sys.stderr)
        return 1
    if here and cur["band"] in ("5", "6"):
        print(f"note: this Mac is on {cur['band']} GHz; the board is 2.4 GHz only. Fine if the network also"
              " has 2.4 GHz under the same name (most do), otherwise the board won't see it.")
    if here and cur["open"]:
        print("open network: no password (if it has a login page, the board can't pass it,"
              " but it doesn't need the internet — only this Mac)")
        return ssid, ""
    print(f"Wi-Fi password for {ssid!r}: from the Keychain (macOS may ask), else a dialog...")
    psk = pairing.wifi_password(ssid)
    if psk is None:
        print("cancelled", file=sys.stderr)
        return 1
    return ssid, psk


def _both_radios(hello: dict) -> bool:
    """The e32r32p-wifi-ble build: both radios, one per boot (`cmd radio`)."""
    return "wifi" in hello and "ble" in hello and "radio" in hello


def _join(s, sl, cmd: dict, switch: bool, seconds: float = 30) -> dict | int | None:
    """Send `cmd`; with `switch`, follow its ok with `radio wifi` (the board
    restarts into Wi-Fi). -> the board's `net` message, None = not up in
    `seconds`, 1 = a command was refused."""
    sl.send(s, cmd)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for m in _talk(s, sl, 1.0, quiet_acks=True):
            if m.get("t") == "cmd":
                if not m.get("ok"):
                    print(f"board refused {m.get('cmd')}: {m.get('err')}", file=sys.stderr)
                    return 1
                if switch and m.get("cmd") != "radio":
                    sl.send(s, {"v": 1, "t": "cmd", "cmd": "radio", "mode": "wifi"})
                    switch = False
            elif m.get("t") == "net" and m.get("ip"):
                return m
    return None


def _finish_wifi(cfg, pfile, pair: dict, hello: dict, net: dict | None, token: str, ssid: str | None) -> int:
    """Save the pairing, then check this Mac can reach the board over Wi-Fi."""
    from . import pairing
    w = hello.get("wifi") or {}
    ssid = ssid or (net or {}).get("ssid")
    host = f"{(net or {}).get('host') or w.get('host')}.local"
    pairing.save(pfile, {**pair, "name": _board_name(hello), "host": host, "ip": (net or {}).get("ip", ""),
                         "port": cfg["wifi"]["port"], "token": token, **({"ssid": ssid} if ssid else {}),
                         **({"radio": "wifi"} if _both_radios(hello) else {})})
    if net is None:
        what = repr(ssid) if ssid else "any saved network"
        print(f"the board did not join {what} within 30 s (wrong password? 5 GHz-only? not around?);"
              f" it keeps trying. Pairing kept in {pfile}", file=sys.stderr)
        return 1
    print(f"paired: {host} ({net['ssid']}, {net['ip']}, rssi {net.get('rssi')}). Pairing in {pfile}")
    why = _probe_wifi(net["ip"], cfg["wifi"]["port"])
    if why is None:
        print("this Mac reaches the board over Wi-Fi: the agent will use it")
        return 0
    print(f"but this Mac can't reach it over Wi-Fi ({why}). Usual reasons: the network isolates"
          " clients (hotel / guest / office Wi-Fi), or the terminal app has no Local Network"
          " permission. " + ("Switch the board to Bluetooth: scripts/radio.sh ble (the network stays saved)."
                             if _both_radios(hello) else "The agent stays on BLE / USB."), file=sys.stderr)
    return 3


def _put_key(s, sl, pfile, pair: dict, hello: dict) -> str | None:
    """Pairing key on the board over USB (one key for both radios) -> the key."""
    from . import pairing
    token = pair.get("token") or pairing.new_token()
    sl.send(s, {"v": 1, "t": "cmd", "cmd": "pair", "token": token})
    reply = next((m for m in _talk(s, sl, 2.0) if m.get("t") == "cmd"), None)
    if not reply or not reply.get("ok"):
        print(f"board refused the key: {(reply or {}).get('err', 'no reply')}", file=sys.stderr)
        return None
    pairing.save(pfile, {**pair, "name": _board_name(hello), "token": token})
    return token


def cmd_wifi(args, cfg) -> int:
    """Pair over USB (docs/TRANSPORTS.md §3). The agent holds the port: use
    scripts/wifi.sh, which stops and restarts it."""
    from . import pairing
    sl = _serial()
    port, rc = _usb_board(cfg, args, "scripts/wifi.sh")
    if port is None:
        return rc
    pfile = pairing.path(cfg)
    pair = pairing.load(pfile) or {}

    if args.action == "add" and not args.ssid:
        print("usage: wifi add <network name>   (or: wifi here)", file=sys.stderr)
        return 2
    if args.action == "here":
        got = _here(args)
        if isinstance(got, int):
            return got
        ssid, psk = got
    elif args.action == "add":
        ssid = args.ssid
        print(f"Wi-Fi password for {ssid!r}: from the Keychain (macOS may ask), else a dialog...")
        psk = pairing.wifi_password(ssid)
        if psk is None:
            print("cancelled", file=sys.stderr)
            return 1
    token = pair.get("token") or pairing.new_token()

    with sl.open_port(port) as s:
        hello = _hello(s, sl)
        if hello is None:
            return 1
        if "wifi" not in hello:
            print(f"this firmware ({hello.get('fw')}) has no Wi-Fi: scripts/flash.sh all (or wifi)",
                  file=sys.stderr)
            return 1
        w = hello["wifi"]
        if args.action == "status":
            up = f"on {w.get('ssid')} ip {w.get('ip')} rssi {w.get('rssi')}" if w.get("ip") else "not connected"
            print(f"board: {w.get('host')}.local, saved networks {w.get('nets')}, {up}")
            if "ble" in hello:
                print(f"bluetooth: {hello['ble'].get('name')}, key on board: {hello.get('paired')}")
            if _both_radios(hello):
                print(f"radio: {hello['radio']} (switch: scripts/radio.sh wifi|ble)")
            shown = {k: v for k, v in pair.items() if k != "token"}
            print(f"pairing ({pfile}): {shown if pair else 'none'}")
            return 0
        if args.action == "forget":
            sl.send(s, {"v": 1, "t": "cmd", "cmd": "wifi_forget"})
            ok = any(m.get("t") == "cmd" and m.get("ok") for m in _talk(s, sl, 2.0))
            pfile.unlink(missing_ok=True)
            print("forgotten on the board and here" if ok else "board did not confirm; local pairing removed")
            return 0 if ok else 1
        if args.action == "here" and w.get("ssid") == ssid and w.get("ip"):
            print(f"the board is already on {ssid!r} ({w['ip']})")

        # A Bluetooth boot of the two-radio build only saves the network; then switch.
        switch = _both_radios(hello) and hello["radio"] != "wifi"
        print("sent; " + ("switching the board to Wi-Fi (it restarts); " if switch else "")
              + f"waiting for {ssid!r} to come up (up to 30 s)...", flush=True)
        net = _join(s, sl, {"v": 1, "t": "cmd", "cmd": "wifi_add", "ssid": ssid, "psk": psk, "token": token},
                    switch)
        if net == 1:
            return 1
    return _finish_wifi(cfg, pfile, pair, hello, net, token, ssid)


def cmd_ble(args, cfg) -> int:
    """Bluetooth LE: `pair` puts the pairing key on the board over USB (BLE-only
    builds; with Wi-Fi, `wifi add` already does it). `status` needs no board."""
    from . import pairing
    from .agent import ble_socket
    pfile = pairing.path(cfg)
    pair = pairing.load(pfile) or {}
    if args.action == "status":
        sock = ble_socket(cfg)
        print(f"bridge socket: {sock} ({'present' if Path(sock).exists() else 'missing: host/ble/install.sh'})")
        print(f"pairing ({pfile}): " + (f"key yes, board {pair.get('name') or '?'}" if pair.get("token")
                                        else "none: scripts/ble.sh pair"))
        print(f"agent: BLE {'on' if cfg['ble']['enabled'] else 'off ([ble] enabled = false)'}")
        return 0
    sl = _serial()
    port, rc = _usb_board(cfg, args, "scripts/ble.sh")
    if port is None:
        return rc
    with sl.open_port(port) as s:
        hello = _hello(s, sl)
        if hello is None:
            return 1
        if "ble" not in hello:
            print(f"this firmware ({hello.get('fw')}) has no Bluetooth: scripts/flash.sh all (or ble)",
                  file=sys.stderr)
            return 1
        if _put_key(s, sl, pfile, pair, hello) is None:
            return 1
    print(f"paired: {_board_name(hello)} (same key for Wi-Fi and BLE). Pairing in {pfile}")
    if hello.get("radio") == "wifi" and _both_radios(hello):
        print("the board runs Wi-Fi now; for Bluetooth: scripts/radio.sh ble")
    return 0


def cmd_radio(args, cfg) -> int:
    """Which radio the two-radio build (e32r32p-wifi-ble) runs: one per boot,
    so the other one's memory stays free (docs/TRANSPORTS.md §1). Over USB;
    scripts/radio.sh stops and restarts the agent around it."""
    from . import pairing
    from .agent import ble_socket
    sl = _serial()
    port, rc = _usb_board(cfg, args, "scripts/radio.sh")
    if port is None:
        return rc
    pfile = pairing.path(cfg)
    pair = pairing.load(pfile) or {}
    with sl.open_port(port) as s:
        hello = _hello(s, sl)
        if hello is None:
            return 1
        cur = hello.get("radio")
        if args.mode == "status":
            w = hello.get("wifi") or {}
            print(f"radio: {cur or 'none (USB only)'}" + (", switchable: scripts/radio.sh wifi|ble"
                                                            if _both_radios(hello) else ""))
            if w:
                up = f"on {w.get('ssid')} ({w.get('ip')})" if w.get("ip") else "not connected"
                print(f"wifi: {w.get('nets')} saved network(s), {up}")
            print(f"pairing key on board: {hello.get('paired')}, here: {'yes' if pair.get('token') else 'no'}")
            print(f"heap: {hello.get('heap')} free, {hello.get('heap_min')} at least since boot")
            return 0
        if not _both_radios(hello):
            print(f"this firmware ({hello.get('fw')}) has only {cur or 'USB'}: scripts/flash.sh all"
                  " (both radios, one at a time)", file=sys.stderr)
            return 1
        if args.mode == "wifi":
            if not hello["wifi"].get("nets"):
                print("no Wi-Fi network saved on the board: scripts/wifi.sh here (it switches to Wi-Fi too)",
                      file=sys.stderr)
                return 1
            token = pair.get("token")
            if not token or not hello.get("paired"):
                token = _put_key(s, sl, pfile, pair, hello)
                if token is None:
                    return 1
                pair = pairing.load(pfile) or {}
            if cur == "wifi":
                print("the board already runs Wi-Fi")
                w = hello["wifi"]
                net = {"ssid": w.get("ssid"), "ip": w.get("ip"), "host": w.get("host"), "rssi": w.get("rssi")}
                net = net if w.get("ip") else _join(s, sl, {"v": 1, "t": "ping"}, False)
            else:
                print("switching to Wi-Fi (the board restarts), waiting for a saved network (up to 30 s)...",
                      flush=True)
                net = _join(s, sl, {"v": 1, "t": "cmd", "cmd": "radio", "mode": "wifi"}, False)
            if net == 1:
                return 1
            return _finish_wifi(cfg, pfile, pair, hello, net, token, None)

        # ble
        if not pair.get("token") or not hello.get("paired"):
            if _put_key(s, sl, pfile, pair, hello) is None:
                return 1
        if cur == "ble":
            print("the board already runs Bluetooth")
        else:
            print("switching to Bluetooth (the board restarts)...", flush=True)
            sl.send(s, {"v": 1, "t": "cmd", "cmd": "radio", "mode": "ble"})
            back, end = None, time.monotonic() + 10
            while back is None and time.monotonic() < end:
                for m in _talk(s, sl, 1.0, quiet_acks=True):
                    if m.get("t") == "cmd" and not m.get("ok"):
                        print(f"board refused: {m.get('err')}", file=sys.stderr)
                        return 1
                    if m.get("t") == "hello":
                        back = m
            if not back or back.get("radio") != "ble":
                print("the board did not come back on Bluetooth", file=sys.stderr)
                return 1
            print(f"the board runs Bluetooth as {_board_name(back)} ({back.get('heap')} bytes free)")
        pairing.save(pfile, {**(pairing.load(pfile) or {}), "radio": "ble"})  # the agent tries BLE first
    sock = Path(ble_socket(cfg))
    if not sock.exists():
        print(f"but the Bluetooth bridge isn't running here ({sock} missing): host/install.sh", file=sys.stderr)
        return 1
    print("the agent will find it over Bluetooth (needs it within ~10 m)")
    return 0


def cmd_snapshot(args, cfg) -> int:
    from .collectors import calendar, claude, slack
    from .collectors.prs import PrCache, PrError, make_provider
    now = time.time()
    prs, provider = None, make_provider(cfg)
    if provider is not None:  # one synchronous poll instead of the agent's thread
        cache = PrCache()
        try:
            cache.put_ok(provider.fetch())
        except PrError as e:
            cache.put_err(e.kind)
        prs = cache.to_wire(cfg["prs"]["items"])
    badge = slack.badge(cfg["slack"]["bundle_id"]) if cfg["slack"]["enabled"] else None
    snap = snapshot.build(seq=0, claude=claude.collect(cfg, now), prs=prs, now=now,
                          cal=calendar.collect(cfg, now)[0], slack=slack.to_wire(badge))
    print(json.dumps(snapshot.fit(snap), ensure_ascii=False, indent=2))
    return 0


def cmd_run(args, cfg) -> int:
    from . import agent
    return agent.run(cfg, verbose=args.verbose)


def _settings_path(args) -> Path:
    if args.settings:
        return Path(args.settings).expanduser()
    return Path(args.claude_dir or "~/.claude").expanduser() / "settings.json"


def cmd_claude_install(args, cfg) -> int:
    from . import claude_settings as cs
    home = cs.DEFAULT_HOME
    changes = cs.install(_settings_path(args), python=args.python or str(home / "venv/bin/python"),
                         hooks_dir=args.hooks_dir or str(home / "hooks"),
                         chain_file=Path(args.chain).expanduser() if args.chain else cs.DEFAULT_CHAIN,
                         dry_run=args.dry_run)
    print(f"{_settings_path(args)}: " + ("; ".join(changes) if changes else "already installed"))
    return 0


def cmd_claude_uninstall(args, cfg) -> int:
    from . import claude_settings as cs
    changes = cs.uninstall(_settings_path(args),
                           chain_file=Path(args.chain).expanduser() if args.chain else cs.DEFAULT_CHAIN,
                           dry_run=args.dry_run)
    print(f"{_settings_path(args)}: " + ("; ".join(changes) if changes else "nothing to remove"))
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(line_buffering=True)  # keep prints in order with stderr in logs/pipes
    ap = argparse.ArgumentParser(prog="wm-agent", description=f"Work Monitor host agent {__version__}")
    ap.add_argument("--config", help="config.toml path (default ~/.config/work-monitor/config.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ports")
    sp = sub.add_parser("send")
    sp.add_argument("fixtures", nargs="*")
    sp.add_argument("--port", default="")
    sp.add_argument("--probe", action="store_true")
    sp.add_argument("--big", action="store_true")
    sp.add_argument("--wait", type=float, default=2.0, help="seconds each fixture stays on screen")
    sp.add_argument("--hold", type=float, default=0, help="keep cycling the fixtures for this many seconds")
    sub.add_parser("snapshot")
    wp = sub.add_parser("wifi", help="pair the board with a Wi-Fi network over USB")
    wp.add_argument("action", choices=("add", "here", "status", "forget"))
    wp.add_argument("ssid", nargs="?", help="network name (add; here: skip detection)")
    wp.add_argument("--port", default="")
    bp = sub.add_parser("ble", help="Bluetooth LE: pairing key over USB, bridge status")
    bp.add_argument("action", choices=("pair", "status"))
    bp.add_argument("--port", default="")
    rdp = sub.add_parser("radio", help="two-radio firmware: run Wi-Fi or Bluetooth (over USB)")
    rdp.add_argument("mode", nargs="?", default="status", choices=("wifi", "ble", "status"))
    rdp.add_argument("--port", default="")
    rp = sub.add_parser("run")
    rp.add_argument("-v", "--verbose", action="store_true")
    for name in ("claude-install", "claude-uninstall"):
        cp = sub.add_parser(name)
        cp.add_argument("--claude-dir", help="Claude config dir (default ~/.claude); one per account")
        cp.add_argument("--settings", help="explicit settings.json path (overrides --claude-dir)")
        cp.add_argument("--chain", help="statusline chain file (default ~/.config/work-monitor/statusline-chain.sh)")
        cp.add_argument("--dry-run", action="store_true")
        if name == "claude-install":
            cp.add_argument("--python", help="interpreter for the hooks (default: agent venv)")
            cp.add_argument("--hooks-dir", help="installed hooks dir (default ~/.local/share/work-monitor/hooks)")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    return {"ports": cmd_ports, "send": cmd_send, "snapshot": cmd_snapshot, "run": cmd_run, "wifi": cmd_wifi, "ble": cmd_ble, "radio": cmd_radio,
            "claude-install": cmd_claude_install,
            "claude-uninstall": cmd_claude_uninstall}[args.cmd](args, cfg)


if __name__ == "__main__":
    sys.exit(main())
