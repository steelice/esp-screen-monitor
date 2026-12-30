"""PR provider interface, stub provider, poller thread and last-result cache
(ARCHITECTURE.md §3.4, SPEC FR-P*).

Providers raise PrError(kind) on failure; the cache keeps the last good result
so the display can keep showing it with an error badge and a growing age.
All times on the wire are absolute (`at`, `upd`) so a snapshot only changes
when the data does — the device computes ages itself.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from ..snapshot import truncate_utf8

log = logging.getLogger("wm")


@dataclass
class PrItem:
    repo: str
    num: int
    title: str
    updated_at: float
    draft: bool = False
    url: str = ""  # not sent to the device; kept for "open on tap" (backlog)


@dataclass
class PrResult:
    mine_n: int
    review_n: int
    mine: list[PrItem] = field(default_factory=list)
    review: list[PrItem] = field(default_factory=list)
    mine_ready: int | None = None  # of mine: approved and mergeable (FR-P8); None = unknown


class PrError(Exception):
    def __init__(self, kind: str, msg: str = ""):
        super().__init__(msg or kind)
        self.kind = kind  # auth | net | rate | other (<= 7 chars: it goes on screen)


class Provider(Protocol):
    def fetch(self) -> PrResult: ...


class StubProvider:
    """Placeholder until the `gh` provider lands (Q1): obviously fake data, so
    the PR half of the screen can be built and shown off without GitHub."""

    def __init__(self) -> None:
        t0 = time.time()
        self.result = PrResult(
            mine_n=2, review_n=1,
            mine=[PrItem("stub", 2, "Demo data: set prs.provider = \"github\"", t0 - 3 * 3600),
                  PrItem("stub", 3, "Draft: wire up gh api graphql", t0 - 2 * 86400, draft=True)],
            review=[PrItem("stub", 1, "Waiting for the gh provider", t0 - 40 * 60)],
            mine_ready=1,
        )

    def fetch(self) -> PrResult:
        return self.result


def make_provider(cfg: dict) -> Provider | None:
    p = cfg["prs"]
    if not p.get("enabled", True) or p.get("provider") in (None, "", "none"):
        return None
    if p["provider"] == "stub":
        return StubProvider()
    if p["provider"] == "github":
        from .prs_github import GitHubProvider
        return GitHubProvider(cfg)
    raise ValueError(f"unknown prs.provider: {p['provider']!r}")


class PrCache:
    """Thread-safe holder written by the poller thread, read by the main loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.result: PrResult | None = None
        self.ok_at: float | None = None
        self.err: str | None = None
        self.version = 0  # bumped on every update: the agent's cheap "did PRs change?" check

    def put_ok(self, r: PrResult) -> None:
        with self._lock:
            self.result, self.ok_at, self.err = r, time.time(), None
            self.version += 1

    def put_err(self, kind: str) -> None:
        with self._lock:
            self.err = kind
            self.version += 1

    def to_wire(self, n_items: int = 3) -> dict:
        """PROTOCOL.md §4.3."""
        with self._lock:
            r, ok_at, err = self.result, self.ok_at, self.err

        def items(lst: list[PrItem]) -> list[dict]:
            return [{"repo": truncate_utf8(i.repo, 20), "num": i.num, "title": truncate_utf8(i.title, 80),
                     "upd": int(i.updated_at), "draft": i.draft} for i in lst[:n_items]]

        if r is None and err is None:
            err = "wait"  # first poll still running
        return {
            "ok": err is None,
            "at": int(ok_at) if ok_at else None,
            "err": err,
            "mine": {"n": r.mine_n if r else None, "ready": r.mine_ready if r else None,
                     "items": items(r.mine) if r else []},
            "review": {"n": r.review_n if r else None, "items": items(r.review) if r else []},
        }


class PrPoller(threading.Thread):
    """Polls the provider every poll_s while `active` is set (the board is
    connected) — no point spending network and battery on PRs nobody sees.
    On errors backs off exponentially up to max_backoff_s (FR-P5). Network
    calls block, hence a thread of its own."""

    def __init__(self, cfg: dict, provider: Provider, cache: PrCache, active: bool = False) -> None:
        super().__init__(name="pr-poller", daemon=True)
        self.provider, self.cache = provider, cache
        self.poll_s = cfg["prs"]["poll_s"]
        self.max_backoff_s = cfg["prs"]["max_backoff_s"]
        self.stop_evt = threading.Event()
        self.active = threading.Event()
        if active:
            self.active.set()

    def run(self) -> None:
        delay, last, healthy = self.poll_s, float("-inf"), False
        while not self.stop_evt.is_set():
            self.active.wait()  # paused while unplugged; zero wakeups (stop sets it too)
            if self.stop_evt.is_set():
                break
            left = last + delay - time.monotonic()
            if left > 0:
                self.stop_evt.wait(left)  # a poll that comes due while unplugged waits for `active`
                continue
            last = time.monotonic()
            try:
                r = self.provider.fetch()
                self.cache.put_ok(r)
                if not healthy:  # first success and recoveries only: one line, not one per poll
                    log.info("PR poll ok: mine=%d review=%d", r.mine_n, r.review_n)
                healthy = True
                delay = self.poll_s
            except PrError as e:
                log.warning("PR poll failed: %s (%s)", e.kind, e)
                self.cache.put_err(e.kind)
                healthy, delay = False, min(self.max_backoff_s, delay * 2)
            except Exception:
                log.exception("PR provider crashed")
                self.cache.put_err("other")
                healthy, delay = False, min(self.max_backoff_s, delay * 2)
