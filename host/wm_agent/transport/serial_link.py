"""USB-serial transport (ARCHITECTURE.md §3.4, PROTOCOL.md §1, HARDWARE.md §3.6)."""
from __future__ import annotations

import json
import time
from collections.abc import Iterator

import serial
from serial.tools import list_ports

CH340 = (0x1A86, 0x7523)


def ch340_ports() -> list[str]:
    return [p.device for p in list_ports.comports() if (p.vid, p.pid) == CH340]


def find_port(explicit: str = "") -> str | None:
    if explicit:
        return explicit
    found = ch340_ports()
    return found[0] if found else None


def open_port(path: str, baud: int = 115200) -> serial.Serial:
    s = serial.Serial()
    s.port = path
    s.baudrate = baud
    s.timeout = 0.1
    s.write_timeout = 2
    # Set before open(): pyserial applies these on open, which keeps the CH340
    # auto-reset circuit (DTR/RTS -> EN/IO0) from pulsing the ESP32.
    s.dtr = False
    s.rts = False
    s.open()
    return s


class SerialLink:
    """The agent's view of a link; TcpLink (tcp_link.py) has the same shape.
    serial.SerialException is an OSError, so callers catch OSError for both."""
    kind = "usb"

    def __init__(self, s: serial.Serial) -> None:
        self.s = s
        self.label = s.port

    def fileno(self) -> int:
        return self.s.fileno()

    def read(self) -> bytes:
        n = self.s.in_waiting
        return self.s.read(n) if n else b""

    def send(self, obj: dict) -> int:
        return send(self.s, obj)

    def close(self) -> None:
        try:
            self.s.close()
        except (serial.SerialException, OSError):
            pass


def send(s: serial.Serial, obj: dict) -> int:
    data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    s.write(data)
    s.flush()
    return len(data)


def read_lines(s: serial.Serial, seconds: float) -> Iterator[str]:
    """Yield device lines (protocol JSON or plain log) for up to `seconds`."""
    end = time.monotonic() + seconds
    buf = b""
    while time.monotonic() < end:
        chunk = s.read(512)
        if not chunk:
            continue
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.decode("utf-8", "replace").rstrip("\r")


def parse(line: str) -> dict | None:
    """Protocol messages start with '{'; anything else is a device log line."""
    if not line.startswith("{"):
        return None
    try:
        return json.loads(line)
    except ValueError:
        return None
