"""wm-agent daemon — ARCHITECTURE.md §3.4.

Event-driven single-threaded loop, built to cost ~nothing on a laptop battery:
  * board plugged in: block in select() on the serial fd until data arrives or
    the next deadline (scan / debounce / keepalive / hello wait); every scan_ms
    only stat() the files in the two state dirs and re-read them when a name,
    mtime or size changed (or every FULL_SCAN_S, for the time-based staleness
    rules);
  * board unplugged: no scanning, no PR polling; wake every REOPEN_S to look
    for the port (one IOKit enumeration, ~0.5 ms).
The PR poller (phase 3) is its own thread because network calls block.
The calendar comes from a file the EventKit helper rewrites (same stat()
check); the Slack badge is one `lsappinfo` call (~1 ms) every slack.poll_s.
Links (docs/TRANSPORTS.md): once paired, Wi-Fi (TCP) first, then Bluetooth LE
(a Unix socket to the Swift bridge), then USB; all look the same to the loop
(fileno / read / send / close).
"""
from __future__ import annotations

import copy
import errno
import fcntl
import logging
import logging.handlers
import os
import select
import signal
import sys
import time
from pathlib import Path

from . import PROTO, __version__, pairing, snapshot
from .collectors import calendar, claude, slack
from .collectors.prs import PrCache, PrPoller, make_provider
from .transport import ble_link, tcp_link
from .transport import serial_link as sl

log = logging.getLogger("wm")

LOG_DIR = Path(os.environ.get("WM_LOG_DIR") or "~/Library/Logs/work-monitor").expanduser()
REOPEN_S = 2.0
FULL_SCAN_S = 30.0    # re-read state files even without changes (staleness rules are time-based)
MAX_UNACKED = 3       # snapshots without an ack before the port is reopened
RX_GUARD = 64 * 1024  # drop garbage that never contains a newline
# Opening the port resets the board on macOS (HARDWARE.md §3.6): anything sent
# during its boot arrives as a fragment. So after opening, stay quiet until the
# boot `hello`; only if none comes (board didn't reset) poke it with a ping.
HELLO_WAIT_S = 3.0
AUTH_BACKOFF_S = 60.0  # board rejected our pairing key: don't hammer it
# TCP delivers or fails, and the board acks within ~0.1 s (+0.3 s modem sleep):
# no ack this long after a snapshot = the board is gone. USB keeps the
# MAX_UNACKED rule (a UART can drop an ack).
WIFI_ACK_TIMEOUT_S = 3.0
BLE_ACK_TIMEOUT_S = 5.0  # a 2.5 KB snapshot alone takes ~0.3-1 s over BLE


def setup_logging(verbose: bool) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(LOG_DIR / "agent.log", maxBytes=1_000_000, backupCount=3)
    ]
    if sys.stderr.isatty():
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")


def acquire_lock(state_dir: str):
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    f = open(Path(state_dir) / "agent.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    f.write(str(os.getpid()))
    f.flush()
    return f  # keep the handle alive for the lifetime of the process


def _dir_sig(p: Path) -> tuple:
    """(name, mtime, size) of every file — a few stat() calls, far cheaper than
    parsing JSON. Catches renames AND in-place rewrites."""
    try:
        out = []
        with os.scandir(p) as it:
            for e in it:
                try:
                    st = e.stat()
                    out.append((e.name, st.st_mtime_ns, st.st_size))
                except OSError:  # vanished between readdir and stat
                    pass
        return tuple(sorted(out))
    except OSError:
        return ()


def ble_socket(cfg: dict) -> str:
    """Where the Swift bridge (host/ble) listens."""
    b = cfg["ble"]
    return str(Path(b["socket"]).expanduser()) if b["socket"] else str(Path(cfg["agent"]["state_dir"]) / "ble.sock")


def _file_sig(p: Path) -> tuple:
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


class Agent:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        root = Path(cfg["agent"]["state_dir"])
        self.watch_dirs = (root / "sessions", root / "limits")
        self.cal_file = calendar.path(cfg)
        self.cal_change: float | None = None  # wall time when the meeting to show may change
        self.slack_n: int | None = None  # last Dock badge; None = no badge / not running
        self.pair_file = pairing.path(cfg)
        self.pair: dict | None = None    # pairing used by the current Wi-Fi link
        self.next_wifi = 0.0
        self.lnp_hinted = False
        self.unacked_since: float | None = None  # monotonic time of the oldest unacked snapshot
        self.wifi_fails, self.wifi_err = 0, ""    # since the last Wi-Fi link (for one summary line)
        self.next_ble = 0.0
        self.ble_fails, self.ble_err = 0, ""      # same for BLE: a missing board is routine, not news
        # The two-radio build runs one radio per boot (hello "radio"; scripts/radio.sh
        # also writes it to the pairing): try that one first, not after a Wi-Fi timeout.
        self.radio = (pairing.load(self.pair_file) or {}).get("radio")
        self.down_at: float | None = None
        self.link: sl.SerialLink | tcp_link.TcpLink | None = None
        self.rx = b""
        self.seq = 0
        self.snap: dict | None = None
        self.last_key: str | None = None
        self.last_sig: tuple | None = None    # dir mtimes + PR cache version at the last rebuild
        self.next_full = 0.0
        self.changed_at: float | None = None  # monotonic; pending change not yet sent
        self.last_sent = 0.0
        self.unacked = 0
        self.hello_deadline: float | None = None  # set while waiting for the boot hello
        self.next_open = 0.0
        self.quiet_logged = False  # "no port" / "open failed" logged once per episode
        self.stop = False
        # Self-pipe: lets a signal handler (or a test) cut a long select() short.
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)
        self.prs_cache = PrCache()
        self.poller: PrPoller | None = None
        try:
            self.pr_provider = make_provider(cfg)
        except ValueError as e:
            log.error("%s — PR block disabled", e)
            self.pr_provider = None

    # ------------------------------------------------------------------ link
    def _open(self) -> None:
        """Radios first when paired: the serial port stays closed, so the board
        isn't reset and a charging cable changes nothing. Wi-Fi, BLE, then USB;
        BLE first when the board said it runs Bluetooth."""
        radios = (self._open_ble, self._open_wifi) if self.radio == "ble" else (self._open_wifi, self._open_ble)
        if any(open_() for open_ in radios):
            return
        path = sl.find_port(self.cfg["serial"]["port"])
        if not path:
            if not self.quiet_logged:
                log.info("no device: no USB port (CH340 1A86:7523)%s; checking every %.0f s",
                         "" if self.pair is None and pairing.load(self.pair_file) is None
                         else ", board not reachable over Wi-Fi/BLE", REOPEN_S)
                self.quiet_logged = True
            return
        try:
            s = sl.open_port(path, self.cfg["serial"]["baud"])
        except OSError as e:  # serial.SerialException is an OSError
            if not self.quiet_logged:
                log.warning("open %s failed: %s (retrying every %.0f s)", path, e, REOPEN_S)
                self.quiet_logged = True
            return
        self._attach(sl.SerialLink(s))

    def _open_wifi(self) -> bool:
        w = self.cfg["wifi"]
        t = time.monotonic()
        if not w["enabled"] or t < self.next_wifi:
            return False
        self.next_wifi = t + w["retry_s"]
        p = pairing.load(self.pair_file)
        if p is None or not (p.get("host") or p.get("ip")):  # paired for BLE only
            return False
        host, ip = p.get("host") or "", p.get("ip") or ""
        candidates = [ip] if ip else []
        if host:
            candidates.append(None)  # resolve the mDNS name if the cached IP fails
        for cand in candidates:
            if cand is None:
                cand = tcp_link.resolve(host)
                if not cand or cand == ip:
                    break
            try:
                link = tcp_link.connect(cand, int(p.get("port") or w["port"]), f"{cand} ({host or '?'})")
            except OSError as e:
                self.wifi_err = f"{cand}: {e}"
                # macOS 15 Local Network privacy covers LaunchAgents; a denial looks like
                # "No route to host" to a LAN address. Say so once instead of failing silently.
                if e.errno == errno.EHOSTUNREACH and not self.lnp_hinted:
                    self.lnp_hinted = True
                    log.warning("Wi-Fi %s: %s — if the board is up, allow Local Network for Python: "
                                "System Settings → Privacy & Security → Local Network", cand, e)
                continue
            if cand != p.get("ip"):
                p["ip"] = cand
                pairing.save(self.pair_file, p)
            if self.wifi_fails:
                gap = f"{time.monotonic() - self.down_at:.0f} s without a link, " if self.down_at else ""
                log.info("Wi-Fi back: %s%d failed attempts (last: %s)", gap, self.wifi_fails, self.wifi_err)
            self.wifi_fails, self.wifi_err = 0, ""
            self.pair = p
            self._attach(link)
            return True
        self.wifi_fails += 1
        return False

    def _open_ble(self) -> bool:
        """Connecting to the bridge starts a scan; the link is real only once
        the board's hello arrives (hello_wait_s). Without the bridge (not
        installed) or a pairing key this is a no-op."""
        b = self.cfg["ble"]
        t = time.monotonic()
        if not b["enabled"] or t < self.next_ble:
            return False
        p = pairing.load(self.pair_file)
        path = ble_socket(self.cfg)
        if p is None or not os.path.exists(path):
            return False
        self.next_ble = t + b["retry_s"]
        try:
            link = ble_link.connect(path, p.get("name") or "board")
        except OSError as e:  # bridge not running (stale socket file)
            self.ble_fails, self.ble_err = self.ble_fails + 1, f"bridge: {e}"
            return False
        self.pair = p
        self._attach(link, hello_wait=b["hello_wait_s"])
        return True

    def _attach(self, link, hello_wait: float | None = None) -> None:
        self.link = link
        self.rx, self.unacked, self.unacked_since = b"", 0, None
        self.hello_deadline = time.monotonic() + (hello_wait or HELLO_WAIT_S)
        if link.kind == "ble":  # only a scan until the hello: that's when it counts as a link
            log.debug("BLE: asking the bridge for the board")
        else:
            self._linked()
            log.info("link up: %s %s (waiting for hello)", link.kind, link.label)

    def _linked(self) -> None:
        self.quiet_logged = False
        self.down_at = None

    def _close(self, why: str, level: int = logging.WARNING) -> None:
        if self.link is not None:
            attempt = self.link.kind == "ble" and self.hello_deadline is not None
            if attempt:  # the bridge didn't find the board: routine, counted, not logged
                self.ble_fails, self.ble_err = self.ble_fails + 1, why
                # From the failure, not the start: an attempt lasts up to hello_wait_s,
                # and USB must get its turn before BLE is tried again.
                self.next_ble = time.monotonic() + self.cfg["ble"]["retry_s"]
                log.debug("BLE: no board (%s)", why)
            else:
                log.log(level, "link down (%s): %s", self.link.kind, why)
                self.down_at = time.monotonic()
            self.link.close()
        self.link = None
        self.hello_deadline = None
        self.unacked_since = None
        self.next_open = time.monotonic() + REOPEN_S
        if self.poller:
            self.poller.active.clear()  # nobody to show PRs to: stop polling

    def _link_ready(self, why: str) -> None:
        """Board is listening: refresh everything and send it."""
        self.hello_deadline = None
        if self.poller:
            self.poller.active.set()
        self.last_sig = None  # force a full re-read; we skipped scanning while unplugged
        if self.cfg["slack"]["enabled"]:
            self._poll_slack()
        self._rebuild()
        self._send_snapshot(why)

    def _write(self, obj: dict) -> bool:
        if self.link is None:
            return False
        try:
            self.link.send(obj)
            return True
        except OSError as e:
            self._close(f"write: {e}")
            return False

    def _read(self) -> None:
        if self.link is None:
            return
        try:
            chunk = self.link.read()
        except OSError as e:  # unplugged / slept / board closed the socket
            self._close(f"read: {e}")
            return
        if not chunk:
            return
        self.rx += chunk
        while b"\n" in self.rx:
            raw, self.rx = self.rx.split(b"\n", 1)
            self._on_line(raw.decode("utf-8", "replace").rstrip("\r"))
        if len(self.rx) > RX_GUARD:
            self.rx = b""

    def _on_line(self, line: str) -> None:
        m = sl.parse(line)
        if m is None:
            if line.strip():
                log.info("device: %s", line)
            return
        t = m.get("t")
        if t == "hello":
            w = m.get("wifi") or {}
            log.info("device hello: link=%s%s fw=%s proto=%s board=%s boots=%s rst=%s up=%ss heap=%s/min %s bat=%smV/%s%% cable=%s%s",
                     m.get("link", "usb"), f" radio={m['radio']}" if m.get("radio") else "", m.get("fw"), m.get("proto"), m.get("board"), m.get("boots"),
                     m.get("rst"), m.get("up"), m.get("heap"), m.get("heap_min"), m.get("bat_mv"),
                     m.get("bat_pct"), m.get("usb_pwr"),
                     f" wifi={w.get('ssid')}/{w.get('ip')} after {w['ip_ms']}ms rssi={w.get('rssi')}"
                     if w.get("ip_ms") else "")
            if m.get("proto") != PROTO:
                log.error("protocol mismatch: device %s, agent %s", m.get("proto"), PROTO)
            if self.link is not None and self.link.kind == "ble" and self.hello_deadline is not None:
                if self.ble_fails:
                    log.info("BLE link: %d attempts without the board before this (last: %s)",
                             self.ble_fails, self.ble_err)
                self.ble_fails, self.ble_err = 0, ""
                self._linked()
                log.info("link up: ble %s", self.link.label)
            self._learn_name(m)
            if w.get("ip"):  # also over BLE: the next Wi-Fi attempt needs no mDNS
                self._learn_ip(w)
            if m.get("nonce") is not None:  # radio link: prove we hold the pairing key first
                if not self.pair:
                    self._close("radio hello but no pairing")
                    return
                if not self._write({"v": PROTO, "t": "auth",
                                    "mac": pairing.answer(self.pair["token"], str(m["nonce"]))}):
                    return
            self._link_ready("hello")
        elif t == "ack":
            self.unacked, self.unacked_since = 0, None
            log.debug("ack seq=%s ms=%s", m.get("seq"), m.get("ms"))
        elif t == "net":
            self._on_net(m)
        elif t == "err":
            if m.get("code") == "auth" and self.link is not None and self.link.kind != "usb":
                log.error("the board rejected the pairing key over %s; re-pair over USB: "
                          "scripts/ble.sh pair (or scripts/wifi.sh add <network>)", self.link.kind)
                if self.link.kind == "wifi":
                    self.next_wifi = time.monotonic() + AUTH_BACKOFF_S
                else:
                    self.next_ble = time.monotonic() + AUTH_BACKOFF_S
                self._close("pairing rejected")
                return
            log.warning("device err: %s", m)

    def _learn_name(self, hello: dict) -> None:
        """Pairings made before BLE existed lack the board's name: fill it in.
        Also remember which radio the board runs (for the next connect)."""
        name = (hello.get("ble") or {}).get("name")
        radio = hello.get("radio") if "wifi" in hello and "ble" in hello else None
        if radio:
            self.radio = radio
        p = pairing.load(self.pair_file) if name or radio else None
        if p and ((name and not p.get("name")) or (radio and p.get("radio") != radio)):
            p.update({k: v for k, v in (("name", p.get("name") or name), ("radio", radio)) if v})
            pairing.save(self.pair_file, p)

    def _on_net(self, m: dict) -> None:
        """The board (on USB) joined Wi-Fi: keep the pairing's IP fresh, so the
        next Wi-Fi connect doesn't depend on mDNS."""
        log.info("board on Wi-Fi: %s ip %s (%s.local)", m.get("ssid"), m.get("ip"), m.get("host"))
        self._learn_ip(m)

    def _learn_ip(self, m: dict) -> None:
        """m: a `net` message or hello["wifi"] (same fields)."""
        p = pairing.load(self.pair_file)
        if p and m.get("ip") and p.get("host") in ("", None, f"{m.get('host')}.local") and p.get("ip") != m["ip"]:
            p["ip"] = m["ip"]
            pairing.save(self.pair_file, p)

    def _ack_timeout(self) -> float | None:
        """Radio links deliver or fail, so silence = the board is gone. USB keeps
        the MAX_UNACKED rule (a UART can drop an ack)."""
        kind = self.link.kind if self.link is not None else "usb"
        return {"wifi": WIFI_ACK_TIMEOUT_S, "ble": BLE_ACK_TIMEOUT_S}.get(kind)

    def request_stop(self) -> None:
        self.stop = True
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass

    def _wait(self, timeout: float) -> None:
        """Sleep until serial data arrives, a stop is requested, or `timeout` passes."""
        fds = [self.wake_r]
        if self.link is not None:
            try:
                fds.append(self.link.fileno())
            except (OSError, ValueError):
                pass
        try:
            ready, _, _ = select.select(fds, [], [], max(0.0, timeout))
        except (OSError, ValueError):  # port fd vanished; the next read reports it properly
            time.sleep(min(max(0.0, timeout), 0.1))
            return
        if self.wake_r in ready:
            try:
                os.read(self.wake_r, 64)
            except OSError:
                pass

    # ------------------------------------------------------------------ data
    def _signature(self) -> tuple:
        return (tuple(_dir_sig(d) for d in self.watch_dirs)
                + (_file_sig(self.cal_file), self.prs_cache.version))

    def _poll_slack(self) -> bool:
        """-> True if the badge changed."""
        n = slack.badge(self.cfg["slack"]["bundle_id"])
        if n == self.slack_n:
            return False
        self.slack_n = n
        return True

    def _rebuild(self) -> None:
        now = time.time()
        self.last_sig = self._signature()
        self.next_full = time.monotonic() + FULL_SCAN_S
        try:
            c = claude.collect(self.cfg, now)
        except Exception:
            log.exception("claude collector failed; keeping last block")
            c = self.snap.get("claude") if self.snap else None
        prs = self.prs_cache.to_wire(self.cfg["prs"]["items"]) if self.pr_provider else None
        try:  # time-based: the loop also wakes at cal_change (a meeting starts/ends)
            cal, self.cal_change = calendar.collect(self.cfg, now)
        except Exception:
            log.exception("calendar collector failed")
            cal, self.cal_change = None, None
        self.snap = snapshot.build(0, c, prs, now, cal=cal, slack=slack.to_wire(self.slack_n))
        key = snapshot.content_key(self.snap)
        if key != self.last_key:
            self.last_key = key
            if self.changed_at is None:
                self.changed_at = time.monotonic()
            log.debug("content changed: light=%s", (c or {}).get("light"))

    def _send_snapshot(self, why: str) -> None:
        if self.snap is None:
            self._rebuild()
        now = time.time()
        self.seq += 1
        snap = copy.deepcopy(self.snap)
        snap.update(seq=self.seq, now=int(now), tz=snapshot.local_tz_offset(now))
        if self._write(snapshot.fit(snap)):
            self.last_sent = time.monotonic()
            self.changed_at = None
            if self.unacked == 0:
                self.unacked_since = self.last_sent
            self.unacked += 1
            log.debug("sent seq=%d (%s)", self.seq, why)
            if self.unacked > MAX_UNACKED:
                self._close(f"{self.unacked - 1} snapshots without ack")

    # ------------------------------------------------------------------ loop
    def run(self) -> None:
        a = self.cfg["agent"]
        scan_s, debounce_s, keepalive_s = a["scan_ms"] / 1000, a["debounce_ms"] / 1000, a["keepalive_s"]
        if self.pr_provider is not None:
            self.poller = PrPoller(self.cfg, self.pr_provider, self.prs_cache)
            self.poller.start()
        slack_s = self.cfg["slack"]["poll_s"] if self.cfg["slack"]["enabled"] else None
        next_scan = next_slack = 0.0
        while not self.stop:
            t = time.monotonic()

            if self.link is None:  # no link: only look for the board
                if t >= self.next_open:
                    self.next_open = t + REOPEN_S
                    self._open()
                if self.link is None:
                    self._wait(self.next_open - time.monotonic())
                    continue

            self._read()
            if self.link is None:
                continue

            if self.hello_deadline is not None:  # board is booting: stay silent
                if t >= self.hello_deadline:
                    if self.link.kind != "usb":  # a radio link always greets a new client
                        self._close(f"no hello over {self.link.kind}")
                    elif self._write({"v": PROTO, "t": "ping"}):  # no boot hello: poke it
                        self._link_ready("connect")
                else:
                    self._wait(self.hello_deadline - t)
                continue

            ack_s = self._ack_timeout()
            if ack_s and self.unacked_since is not None and t - self.unacked_since >= ack_s:
                self._close(f"no ack for {ack_s:.0f} s (board off or out of range?)")
                continue

            if t >= next_scan:
                next_scan = t + scan_s
                if self._signature() != self.last_sig or t >= self.next_full:
                    self._rebuild()
            if self.cal_change is not None and time.time() >= self.cal_change:
                self._rebuild()  # a meeting started or ended: switch right away
            if slack_s and t >= next_slack:
                next_slack = t + slack_s
                if self._poll_slack():
                    self._rebuild()
            if self.changed_at is not None and t - self.changed_at >= debounce_s:
                self._send_snapshot("change")
            elif t - self.last_sent >= keepalive_s:
                self._send_snapshot("keepalive")

            deadlines = [next_scan, self.last_sent + keepalive_s]
            if slack_s:
                deadlines.append(next_slack)
            if self.cal_change is not None:
                deadlines.append(time.monotonic() + self.cal_change - time.time())
            if self._ack_timeout() and self.unacked_since is not None:
                deadlines.append(self.unacked_since + self._ack_timeout())
            if self.changed_at is not None:
                deadlines.append(self.changed_at + debounce_s)
            self._wait(min(deadlines) - time.monotonic())

        if self.poller:
            self.poller.stop_evt.set()
            self.poller.active.set()  # unblock its wait so it sees stop_evt
        self._close("stopping", logging.INFO)


def run(cfg: dict, verbose: bool = False) -> int:
    setup_logging(verbose)
    lock = acquire_lock(cfg["agent"]["state_dir"])
    if lock is None:
        log.error("another wm-agent is already running (lock in %s)", cfg["agent"]["state_dir"])
        return 1
    agent = Agent(cfg)

    def _stop(signum, _frame):
        log.info("signal %d", signum)
        agent.request_stop()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("wm-agent %s starting (config %s)", __version__, cfg.get("_path"))
    agent.run()
    log.info("stopped")
    return 0
