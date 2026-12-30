"""Wi-Fi transport: the same JSON lines over TCP (docs/TRANSPORTS.md §2.2).

The agent connects to the board (no inbound port on the laptop). The board is
found by its mDNS name, which macOS resolves natively via getaddrinfo, or by
the IP it reported over USB.
"""
from __future__ import annotations

import json
import select
import socket
import threading

CONNECT_TIMEOUT_S = 1.5
SEND_TIMEOUT_S = 2.0


class TcpLink:
    kind = "wifi"

    def __init__(self, sock: socket.socket, label: str) -> None:
        self.sock = sock
        self.label = label
        sock.settimeout(SEND_TIMEOUT_S)  # sends; reads only happen after select() says so
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

    def fileno(self) -> int:
        return self.sock.fileno()

    def read(self) -> bytes:
        r, _, _ = select.select([self.sock], [], [], 0)
        if not r:
            return b""
        data = self.sock.recv(4096)
        if not data:
            raise ConnectionError("closed by the board")
        return data

    def send(self, obj: dict) -> int:
        data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self.sock.sendall(data)
        return len(data)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def resolve(host: str, timeout: float = 2.0) -> str | None:
    """IPv4 of `host` (e.g. work-monitor-0230.local), or None. getaddrinfo can
    block for seconds on a missing .local name, so it runs in a thread and is
    abandoned after `timeout`."""
    out: list[str] = []

    def work() -> None:
        try:
            infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
            if infos:
                out.append(infos[0][4][0])
        except OSError:
            pass

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(timeout)
    return out[0] if out else None


def connect(ip: str, port: int, label: str, timeout: float = CONNECT_TIMEOUT_S) -> TcpLink:
    sock = socket.create_connection((ip, port), timeout=timeout)
    return TcpLink(sock, label)
