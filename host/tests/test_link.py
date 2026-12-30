"""Agent main loop against a fake device on a pseudo-terminal — no hardware needed."""
import json
import os
import select
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from wm_agent import agent as agent_mod
from wm_agent import pairing
from wm_agent.agent import Agent
from wm_agent.config import DEFAULTS, _merge

# No gh calls, no lsappinfo, no real Wi-Fi pairing: the loop tests must not
# depend on this Mac's state.
HERMETIC = _merge(DEFAULTS, {"prs": {"provider": "stub"}, "slack": {"enabled": False},
                             "wifi": {"enabled": False}, "ble": {"enabled": False}})


class FakeDevice:
    def __init__(self):
        self.master, slave = os.openpty()
        self.path = os.ttyname(slave)
        self.buf = b""

    def read_msg(self, timeout=3.0) -> dict:
        end = time.monotonic() + timeout
        while b"\n" not in self.buf:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError("no message from agent")
            r, _, _ = select.select([self.master], [], [], left)
            if r:
                self.buf += os.read(self.master, 4096)
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def say(self, obj_or_line):
        line = obj_or_line if isinstance(obj_or_line, str) else json.dumps(obj_or_line)
        os.write(self.master, (line + "\n").encode())


class LinkTest(unittest.TestCase):
    def test_handshake_change_and_keepalive(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "sessions").mkdir()
        act = root / "sessions" / "s1.activity.json"

        def session(activity):
            act.write_text(json.dumps({"sid": "s1", "account": "default", "cwd": "/src/api",
                                       "activity": activity, "detail": "x", "since": int(time.time()),
                                       "updated_at": int(time.time())}))

        session("working")
        dev = FakeDevice()
        cfg = _merge(HERMETIC, {"serial": {"port": dev.path},
                                "agent": {"state_dir": str(root), "scan_ms": 50, "keepalive_s": 1}})
        agent = Agent(cfg)
        th = threading.Thread(target=agent.run, daemon=True)
        th.start()
        self.addCleanup(lambda: (agent.request_stop(), th.join(2)))

        # Board reboots on open: the agent must stay silent until the boot hello.
        time.sleep(0.5)
        with self.assertRaises(TimeoutError):
            dev.read_msg(timeout=0.3)
        dev.say("work-monitor fw 0.0.1 boot #3")  # plain log line must be tolerated
        dev.say({"t": "hello", "proto": 1, "fw": "test", "boots": 3})
        first = dev.read_msg()  # hello -> snapshot right away, no ping needed
        self.assertEqual((first["t"], first["claude"]["light"]), ("state", "working"))

        dev.say({"t": "hello", "proto": 1, "fw": "test", "boots": 4})  # later reboot -> resend
        again = dev.read_msg()
        self.assertGreater(again["seq"], first["seq"])
        dev.say({"t": "ack", "seq": again["seq"], "ms": 5})

        session("waiting")
        t0 = time.monotonic()
        while True:
            m = dev.read_msg()
            if m["claude"]["light"] == "waiting":
                break
        self.assertLess(time.monotonic() - t0, 1.0)  # NFR-1: change reaches the device fast

        ka = dev.read_msg(timeout=2.5)  # nothing changes -> keepalive within keepalive_s
        self.assertEqual((ka["t"], ka["claude"]["light"]), ("state", "waiting"))
        self.assertGreater(ka["now"], 1_700_000_000)

    def test_no_boot_hello_falls_back_to_ping(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dev = FakeDevice()
        cfg = _merge(HERMETIC, {"serial": {"port": dev.path}, "agent": {"state_dir": tmp.name}})
        agent_mod.HELLO_WAIT_S, saved = 0.3, agent_mod.HELLO_WAIT_S
        self.addCleanup(lambda: setattr(agent_mod, "HELLO_WAIT_S", saved))
        agent = Agent(cfg)
        th = threading.Thread(target=agent.run, daemon=True)
        th.start()
        self.addCleanup(lambda: (agent.request_stop(), th.join(2)))
        self.assertEqual(dev.read_msg()["t"], "ping")
        snap = dev.read_msg()
        self.assertEqual((snap["t"], snap["claude"]), ("state", None))

    def test_meeting_and_slack_reach_device(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        now = int(time.time())
        (Path(tmp.name) / "calendar.json").write_text(json.dumps({"access": "granted", "events": [
            {"title": "Standup", "start": now + 600, "end": now + 1500, "all_day": False,
             "calendar": "me@example.com", "cal_type": "caldav", "status": "accepted",
             "attendees": 6, "free": False}]}))
        dev = FakeDevice()
        cfg = _merge(DEFAULTS, {"serial": {"port": dev.path}, "agent": {"state_dir": tmp.name},
                                "prs": {"provider": "none"}, "wifi": {"enabled": False}})
        badges = iter([4] + [0] * 100)
        with mock.patch.object(agent_mod.slack, "badge", lambda _bid: next(badges)):
            agent = Agent(cfg)
            th = threading.Thread(target=agent.run, daemon=True)
            th.start()
            self.addCleanup(lambda: (agent.request_stop(), th.join(2)))
            time.sleep(0.5)  # let it open the port first, or the hello is lost
            dev.say({"t": "hello", "proto": 1})
            snap = dev.read_msg()
        self.assertEqual(snap["cal"], {"title": "Standup", "start": now + 600, "end": now + 1500})
        self.assertEqual(snap["slack"], {"n": 4})

    def test_meeting_switch_happens_at_the_boundary(self):
        """Back-to-back meetings: the next one must arrive when the first ends,
        not up to FULL_SCAN_S (30 s) later."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        now = int(time.time())
        ev = lambda title, s, e: {"title": title, "start": s, "end": e, "all_day": False,
                                  "calendar": "me", "cal_type": "caldav", "status": "accepted",
                                  "attendees": 3, "free": False}
        (Path(tmp.name) / "calendar.json").write_text(json.dumps({"access": "granted", "events": [
            ev("First", now - 600, now + 2), ev("Second", now + 2, now + 900)]}))
        dev = FakeDevice()
        cfg = _merge(HERMETIC, {"serial": {"port": dev.path}, "agent": {"state_dir": tmp.name}})
        agent = Agent(cfg)
        th = threading.Thread(target=agent.run, daemon=True)
        th.start()
        self.addCleanup(lambda: (agent.request_stop(), th.join(2)))
        time.sleep(0.5)
        dev.say({"t": "hello", "proto": 1})
        self.assertEqual(dev.read_msg()["cal"]["title"], "First")
        while (m := dev.read_msg(timeout=4))["cal"]["title"] != "Second":
            pass
        self.assertLess(time.time() - (now + 2), 1.0)


class FakeWifiBoard:
    """The board's TCP side: greets with a nonce, checks the HMAC auth, acks
    snapshots, and slams the door on a wrong key (like link_wifi.cpp).
    With `unix`, it plays the BLE bridge + board instead (link "ble")."""
    NONCE = "0123456789abcdef"

    def __init__(self, token: str, ack: bool = True, unix: str | None = None, found: bool = True,
                 hello: dict | None = None):
        self.token, self.states, self.rejected = token, [], threading.Event()
        self.hello = hello or {}  # extra hello fields (the two-radio build's "radio" etc.)
        self.ack = ack  # False: the board went silent (powered off, out of range)
        self.found = found  # False: the bridge's scan finds no board and hangs up
        self.link = "ble" if unix else "wifi"
        self.got_state, self.closed, self.accepted = threading.Event(), threading.Event(), threading.Event()
        if unix:
            self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.srv.bind(unix)
        else:
            self.srv = socket.socket()
            self.srv.bind(("127.0.0.1", 0))
            self.port = self.srv.getsockname()[1]
        self.srv.listen(2)
        threading.Thread(target=self._run, daemon=True).start()

    def _send(self, conn, obj):
        conn.sendall((json.dumps(obj) + "\n").encode())

    def close(self):
        self.srv.close()

    def _run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            self.accepted.set()
            with conn:
                if self.found:
                    self._serve(conn)
                    return

    def _serve(self, conn):
        self._send(conn, {"t": "hello", "proto": 1, "link": self.link, "nonce": self.NONCE, **self.hello})
        authed, buf = False, b""
        while True:
            data = conn.recv(65536)
            if not data:
                self.closed.set()
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                m = json.loads(line)
                if m["t"] == "auth":
                    authed = m["mac"] == pairing.answer(self.token, self.NONCE)
                    if not authed:
                        self._send(conn, {"t": "err", "code": "auth", "msg": "bad pairing key"})
                        self.rejected.set()
                        return
                elif m["t"] == "state":
                    self.states.append(m)
                    if self.ack:
                        self._send(conn, {"t": "ack", "seq": m["seq"], "ms": 1})
                    self.got_state.set()


class WifiLinkTest(unittest.TestCase):
    def start_agent(self, board_token: str, agent_token: str, ack: bool = True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        board = FakeWifiBoard(board_token, ack)
        pfile = Path(tmp.name) / "device.json"
        self.addCleanup(board.close)
        pairing.save(pfile, {"host": "", "ip": "127.0.0.1", "port": board.port, "token": agent_token})
        cfg = _merge(HERMETIC, {"serial": {"port": "/dev/no-such-port"}, "agent": {"state_dir": tmp.name},
                                "wifi": {"enabled": True, "pairing_file": str(pfile)}})
        agent = Agent(cfg)
        th = threading.Thread(target=agent.run, daemon=True)
        th.start()
        self.addCleanup(lambda: (agent.request_stop(), th.join(2)))
        return agent, board

    def test_paired_agent_uses_wifi_and_authenticates(self):
        agent, board = self.start_agent("k" * 32, "k" * 32)
        self.assertTrue(board.got_state.wait(3))
        self.assertEqual(board.states[0]["t"], "state")
        self.assertEqual(agent.link.kind, "wifi")

    def test_silent_board_is_dropped_in_seconds(self):
        """No ack over TCP = the board is gone: drop after WIFI_ACK_TIMEOUT_S,
        not after 3 keepalives (30 s) like on USB."""
        agent, board = self.start_agent("k" * 32, "k" * 32, ack=False)
        self.assertTrue(board.got_state.wait(3))
        t0 = time.monotonic()
        self.assertTrue(board.closed.wait(6))
        self.assertLess(time.monotonic() - t0, agent_mod.WIFI_ACK_TIMEOUT_S + 1.0)

    def test_wrong_key_is_rejected_and_backed_off(self):
        agent, board = self.start_agent("k" * 32, "x" * 32)
        self.assertTrue(board.rejected.wait(3))
        time.sleep(0.3)
        self.assertEqual(board.states, [])
        self.assertGreater(agent.next_wifi - time.monotonic(), 30)  # AUTH_BACKOFF_S, not retry_s

    def test_net_message_refreshes_the_ip(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pfile = Path(tmp.name) / "device.json"
        pairing.save(pfile, {"host": "work-monitor-0230.local", "ip": "10.0.0.5", "port": 7777, "token": "t" * 32})
        agent = Agent(_merge(HERMETIC, {"agent": {"state_dir": tmp.name}, "wifi": {"pairing_file": str(pfile)}}))
        agent._on_line(json.dumps({"t": "net", "host": "work-monitor-0230", "ip": "192.168.1.80", "ssid": "x"}))
        self.assertEqual(pairing.load(pfile)["ip"], "192.168.1.80")
        self.assertEqual(oct(pfile.stat().st_mode & 0o777), "0o600")

    def test_hello_wifi_block_refreshes_the_ip(self):
        # On BLE the board's `net` line never reaches the agent; its hello carries the same fields.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pfile = Path(tmp.name) / "device.json"
        pairing.save(pfile, {"host": "work-monitor-0230.local", "ip": "", "port": 7777, "token": "t" * 32})
        agent = Agent(_merge(HERMETIC, {"agent": {"state_dir": tmp.name}, "wifi": {"pairing_file": str(pfile)}}))
        agent._on_line(json.dumps({"t": "hello", "proto": 1, "link": "ble", "wifi": {
            "nets": 3, "host": "work-monitor-0230", "ssid": "x", "ip": "10.80.1.9", "rssi": -60, "ip_ms": 4000}}))
        self.assertEqual(pairing.load(pfile)["ip"], "10.80.1.9")


class BleLinkTest(unittest.TestCase):
    def setUp(self):
        # AF_UNIX paths are short on macOS (104 bytes): a temp dir under /tmp, not $TMPDIR.
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pfile = self.root / "device.json"

    def start_agent(self, board: FakeWifiBoard, serial_port: str = "/dev/no-such-port", **ble):
        self.addCleanup(board.close)
        cfg = _merge(HERMETIC, {"serial": {"port": serial_port}, "agent": {"state_dir": str(self.root)},
                                "wifi": {"pairing_file": str(self.pfile)},
                                "ble": {"enabled": True, **ble}})
        agent = Agent(cfg)
        th = threading.Thread(target=agent.run, daemon=True)
        th.start()
        self.addCleanup(lambda: (agent.request_stop(), th.join(2)))
        return agent

    def test_ble_only_pairing_links_over_the_bridge(self):
        """Key + name, no Wi-Fi address: BLE is used, with the same HMAC auth."""
        pairing.save(self.pfile, {"name": "work-monitor-0230", "token": "k" * 32})
        board = FakeWifiBoard("k" * 32, unix=str(self.root / "ble.sock"))
        agent = self.start_agent(board)
        self.assertTrue(board.got_state.wait(3))
        self.assertEqual(agent.link.kind, "ble")

    def test_board_not_found_falls_back_to_usb_and_backs_off(self):
        pairing.save(self.pfile, {"name": "work-monitor-0230", "token": "k" * 32})
        board = FakeWifiBoard("k" * 32, unix=str(self.root / "ble.sock"), found=False)
        dev = FakeDevice()
        agent = self.start_agent(board, serial_port=dev.path, retry_s=60)
        self.assertTrue(board.accepted.wait(3))
        self.wait_usb(agent)
        self.assertEqual(agent.ble_fails, 1)
        self.assertGreater(agent.next_ble - time.monotonic(), 50)  # retry_s: USB isn't starved

    def test_slow_scan_does_not_starve_usb(self):
        """A scan that runs out the whole hello wait (board away) must still let
        USB in next: the retry pause counts from the failure, not the start."""
        pairing.save(self.pfile, {"name": "work-monitor-0230", "token": "k" * 32})
        path = str(self.root / "ble.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)  # accepts, never says hello
        srv.bind(path)
        srv.listen(4)
        self.addCleanup(srv.close)
        dev = FakeDevice()
        agent = self.start_agent(FakeWifiBoard("k" * 32), serial_port=dev.path, hello_wait_s=2.5, retry_s=3)
        self.wait_usb(agent, 2.5 + agent_mod.REOPEN_S + 2)
        self.assertEqual(agent.ble_fails, 1)

    def wait_usb(self, agent, within: float = agent_mod.REOPEN_S + 2):
        deadline = time.monotonic() + within
        while time.monotonic() < deadline and (agent.link is None or agent.link.kind != "usb"):
            time.sleep(0.05)
        self.assertEqual(getattr(agent.link, "kind", None), "usb")

    def test_board_on_bluetooth_is_tried_before_wifi(self):
        """The two-radio build said it runs BLE: the next connect skips the
        Wi-Fi attempt (a TCP timeout on the old address) and goes to BLE."""
        dead = socket.socket()  # a closed port: a Wi-Fi attempt would fail and set next_wifi
        dead.bind(("127.0.0.1", 0))
        port = dead.getsockname()[1]
        dead.close()
        pairing.save(self.pfile, {"name": "work-monitor-0230", "ip": "127.0.0.1", "port": port,
                                  "token": "k" * 32, "radio": "ble"})
        board = FakeWifiBoard("k" * 32, unix=str(self.root / "ble.sock"),
                              hello={"wifi": {"nets": 1}, "ble": {"name": "work-monitor-0230"}, "radio": "ble"})
        self.addCleanup(board.close)
        cfg = _merge(HERMETIC, {"agent": {"state_dir": str(self.root)}, "serial": {"port": "/dev/no-such-port"},
                                "wifi": {"enabled": True, "pairing_file": str(self.pfile)}, "ble": {"enabled": True}})
        agent = Agent(cfg)
        agent._open()
        self.addCleanup(lambda: agent.link and agent.link.close())
        self.assertEqual((agent.radio, agent.next_wifi), ("ble", 0.0))
        self.assertEqual(agent.link.kind, "ble")

    def test_hello_radio_is_remembered(self):
        pairing.save(self.pfile, {"name": "work-monitor-0230", "token": "k" * 32})
        board = FakeWifiBoard("k" * 32, unix=str(self.root / "ble.sock"),
                              hello={"wifi": {"nets": 1}, "ble": {"name": "work-monitor-0230"}, "radio": "ble"})
        agent = self.start_agent(board)
        self.assertTrue(board.got_state.wait(3))
        self.assertEqual((agent.radio, pairing.load(self.pfile)["radio"]), ("ble", "ble"))

    def test_no_bridge_no_attempt(self):
        """Bridge not installed (no socket) or no pairing: straight to USB."""
        pairing.save(self.pfile, {"name": "work-monitor-0230", "token": "k" * 32})
        dev = FakeDevice()
        cfg = _merge(HERMETIC, {"serial": {"port": dev.path}, "agent": {"state_dir": str(self.root)},
                                "wifi": {"pairing_file": str(self.pfile)}, "ble": {"enabled": True}})
        agent = Agent(cfg)
        agent._open()
        self.addCleanup(lambda: agent.link and agent.link.close())
        self.assertEqual((agent.link.kind, agent.ble_fails), ("usb", 0))


class MacWifiTest(unittest.TestCase):
    """`wifi here` on macOS 14.4+: the name is "<redacted>", band/security aren't."""

    @staticmethod
    def fake(ssid_line: str, sec: str = "spairport_security_mode_none"):
        sp = {"SPAirPortDataType": [{"spairport_airport_interfaces": [
            {"_name": "en0", "spairport_current_network_information": {
                "_name": "<redacted>", "spairport_network_channel": "44 (5GHz, 20MHz)",
                "spairport_security_mode": sec}},
            {"_name": "awdl0"}]}]}
        out = {"networksetup -listallhardwareports": "Hardware Port: Wi-Fi\nDevice: en0\nEthernet Address: x\n",
               "ipconfig getsummary": f"<dictionary> {{\n  InterfaceType : WiFi\n  {ssid_line}\n}}\n",
               "system_profiler SPAirPortDataType": json.dumps(sp),
               "networksetup -listpreferredwirelessnetworks": "Preferred networks on en0:\n\tHotel Guest\n\tHome\n"}

        def run(argv, **kw):
            key = next(k for k in out if " ".join(argv).startswith("/usr/sbin/" + k))
            return subprocess.CompletedProcess(argv, 0, out[key], "")
        return run

    def test_redacted_name_but_band_and_security_visible(self):
        from wm_agent import macwifi
        cur = macwifi.current(self.fake("SSID : <redacted>"))
        self.assertEqual((cur["ssid"], cur["band"], cur["open"], cur["enterprise"]), (None, "5", True, False))
        self.assertEqual(macwifi.known("en0", self.fake("")), ["Hotel Guest", "Home"])

    def test_name_visible_after_setverbose(self):
        from wm_agent import macwifi
        cur = macwifi.current(self.fake("SSID : Home Net", "spairport_security_mode_wpa2_personal"))
        self.assertEqual((cur["ssid"], cur["open"]), ("Home Net", False))

    def test_security_without_leading_s(self):
        # Seen on macOS 27 for WPA3 transition networks.
        from wm_agent import macwifi
        cur = macwifi.current(self.fake("SSID : <redacted>", "pairport_security_mode_wpa3_transition"))
        self.assertEqual((cur["security"], cur["open"], cur["enterprise"]), ("wpa3_transition", False, False))


class PairingTest(unittest.TestCase):
    def test_answer_is_hmac_sha256_hex(self):
        # Fixed vector: what mbedtls_md_hmac(SHA256, key="key", msg="nonce") gives on the board.
        self.assertEqual(pairing.answer("key", "nonce"),
                         "70b679792b5c61aa28ed9db27d5d9b9d43c3afde0804ce1524823f13e2945ece")
        self.assertEqual(len(pairing.new_token()), 32)

    def test_load_needs_token_and_address(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "d.json"
            self.assertIsNone(pairing.load(p))
            p.write_text(json.dumps({"host": "x.local"}))
            self.assertIsNone(pairing.load(p))
            p.write_text(json.dumps({"host": "x.local", "token": "t"}))
            self.assertEqual(pairing.load(p)["host"], "x.local")
            p.write_text(json.dumps({"name": "work-monitor-0230", "token": "t"}))  # BLE only
            self.assertEqual(pairing.load(p)["name"], "work-monitor-0230")

    def test_password_never_needs_a_tty(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv[0])
            if argv[0].endswith("security"):
                return subprocess.CompletedProcess(argv, 44, "", "not found")
            return subprocess.CompletedProcess(argv, 0, "s3cret pass\n", "")

        self.assertEqual(pairing.wifi_password("Home", run=fake_run), "s3cret pass")
        self.assertEqual(calls, ["/usr/bin/security", "/usr/bin/osascript"])  # Keychain, then dialog


if __name__ == "__main__":
    unittest.main()


class StopTest(unittest.TestCase):
    def test_stop_is_immediate_even_mid_wait(self):
        """SIGTERM from launchd must not wait out a 10 s keepalive select()."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dev = FakeDevice()
        cfg = _merge(HERMETIC, {"serial": {"port": dev.path},
                                "agent": {"state_dir": tmp.name, "keepalive_s": 30}})
        agent = Agent(cfg)
        th = threading.Thread(target=agent.run, daemon=True)
        th.start()
        dev.say({"t": "hello", "proto": 1})
        dev.read_msg()       # first snapshot; now the loop sleeps toward a 30 s keepalive
        time.sleep(0.3)
        t0 = time.monotonic()
        agent.request_stop()
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertLess(time.monotonic() - t0, 0.5)
