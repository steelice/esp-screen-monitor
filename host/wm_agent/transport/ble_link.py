"""Bluetooth LE transport (docs/TRANSPORTS.md §2.3).

CoreBluetooth lives in the Swift bridge (host/ble, its own LaunchAgent and
Bluetooth permission). The agent sees a Unix socket: connecting starts a scan,
the board's hello arrives once the bridge has linked up, and EOF means the
board (or the bridge) is gone. Same lines and HMAC auth as Wi-Fi.
"""
from __future__ import annotations

import socket

from .tcp_link import TcpLink


class BleLink(TcpLink):
    kind = "ble"

    def __init__(self, sock: socket.socket, label: str) -> None:  # no TCP options on AF_UNIX
        self.sock = sock
        self.label = label
        sock.settimeout(2.0)  # sends only; the bridge reads its socket promptly

    def read(self) -> bytes:
        try:
            return super().read()
        except ConnectionError:
            raise ConnectionError("BLE bridge closed the link (board gone or not found)") from None


def connect(path: str, label: str) -> BleLink:
    """FileNotFoundError / ConnectionRefusedError: the bridge isn't running."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(1.0)
        s.connect(path)
    except OSError:
        s.close()
        raise
    return BleLink(s, label)
