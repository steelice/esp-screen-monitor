"""GitHub PR provider via the `gh` CLI (Q1, ARCHITECTURE.md §3.4).

One `gh api graphql` call fetches both counters and the top items. `gh` owns
authentication (its own keychain entry; `gh auth login` once), so the agent
never touches a token (NFR-3). Scope, drafts and "only me vs my teams" are
plain search qualifiers in the configured query strings (FR-P1, FR-P2, FR-P7).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime

from .prs import PrError, PrItem, PrResult

GH_TIMEOUT_S = 20

# My PRs are scanned wider than the list shows: the ready count (FR-P8) needs
# all of them. latestOpinionatedReviews covers bases without required reviews,
# where reviewDecision stays null even after an approval.
QUERY = """
query($mine: String!, $review: String!, $n: Int!, $scan: Int!) {
  mine:   search(query: $mine,   type: ISSUE, first: $scan) { issueCount nodes { ...pr ...merge } }
  review: search(query: $review, type: ISSUE, first: $n)    { issueCount nodes { ...pr } }
}
fragment pr on PullRequest {
  number title url isDraft updatedAt repository { name }
}
fragment merge on PullRequest {
  reviewDecision mergeStateStatus
  latestOpinionatedReviews(first: 10) { nodes { state } }
}
"""
SCAN = 30

# GitHub's own merge verdict, reviews and required checks included: CLEAN is the
# green merge button, HAS_HOOKS the same plus server hooks. UNSTABLE (some check
# red), BEHIND, BLOCKED and DIRTY (conflict) are not "ready".
READY_STATES = ("CLEAN", "HAS_HOOKS")

# gh has no distinct exit codes for these, so stderr decides; first match wins
# (rate before auth: GitHub reports rate limits as HTTP 403).
_ERROR_HINTS = (
    ("rate", ("rate limit", "rate_limited", "abuse detection")),
    ("auth", ("http 401", "bad credentials", "authentication", "gh auth login",
              "not logged in", "saml")),
    ("net", ("error connecting", "no such host", "could not resolve", "dial tcp",
             "timeout", "connection refused", "connection reset", "network is unreachable",
             "tls handshake", "http 502", "http 503", "http 504")),
)

# No prompts, no update checks (an extra network call per poll), plain output.
_GH_ENV = {"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
           "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}


def classify(stderr: str) -> str:
    low = stderr.lower()
    for kind, hints in _ERROR_HINTS:
        if any(h in low for h in hints):
            return kind
    return "other"


def with_sort(query: str) -> str:
    """Search defaults to best-match order; FR-P3 wants the freshest first."""
    return query if re.search(r"(^|\s)sort:", query) else f"{query} sort:updated-desc"


def _ts(s) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _items(block: dict) -> list[PrItem]:
    out = []
    for n in block.get("nodes") or []:
        if not n or "number" not in n:
            continue  # null (no access to the repo) or a non-PR hit
        out.append(PrItem(repo=(n.get("repository") or {}).get("name") or "?",
                          num=int(n["number"]), title=n.get("title") or "",
                          updated_at=_ts(n.get("updatedAt")), draft=bool(n.get("isDraft")),
                          url=n.get("url") or ""))
    out.sort(key=lambda i: i.updated_at, reverse=True)  # in case the query sorts otherwise
    return out


def ready_verdict(n: dict) -> bool | None:
    """Not a draft, approved, mergeable (FR-P8). None = GitHub is still computing
    mergeability (it does so lazily, e.g. after every push to the base)."""
    if n.get("isDraft"):
        return False
    decision = n.get("reviewDecision")
    if decision is None:
        states = {r.get("state") for r in (n.get("latestOpinionatedReviews") or {}).get("nodes") or [] if r}
        approved = "APPROVED" in states and "CHANGES_REQUESTED" not in states
    else:
        approved = decision == "APPROVED"
    if not approved:
        return False
    state = n.get("mergeStateStatus")
    return None if state in (None, "UNKNOWN") else state in READY_STATES


class GitHubProvider:
    def __init__(self, cfg: dict, run=subprocess.run) -> None:
        self.cfg = cfg["prs"]
        self._run = run  # injectable for tests
        self._ready: dict[str, bool] = {}  # PR url -> last known verdict

    def count_ready(self, block: dict) -> int:
        """An UNKNOWN keeps the PR's previous verdict, so a merge into main
        doesn't blink the counter to 0 for one poll."""
        seen = {}
        for n in block.get("nodes") or []:
            if not n or "number" not in n:
                continue
            key = n.get("url") or f"{(n.get('repository') or {}).get('name')}#{n['number']}"
            v = ready_verdict(n)
            seen[key] = self._ready.get(key, False) if v is None else v
        self._ready = seen  # merged / closed PRs drop out
        return sum(seen.values())

    def command(self, gh: str) -> list[str]:
        cmd = [gh, "api", "graphql"]
        if self.cfg.get("gh_hostname"):
            cmd += ["--hostname", self.cfg["gh_hostname"]]
        return cmd + ["-f", f"query={QUERY}",
                      "-f", f"mine={with_sort(self.cfg['query_mine'])}",
                      "-f", f"review={with_sort(self.cfg['query_review'])}",
                      "-F", f"n={int(self.cfg['items'])}",
                      "-F", f"scan={max(SCAN, int(self.cfg['items']))}"]

    def fetch(self) -> PrResult:
        gh = shutil.which("gh")
        if not gh:
            raise PrError("no gh", "gh CLI not found in PATH")
        try:
            out = self._run(self.command(gh), capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=GH_TIMEOUT_S,
                            env={**os.environ, **_GH_ENV})
        except subprocess.TimeoutExpired:
            raise PrError("net", f"gh timed out after {GH_TIMEOUT_S} s") from None
        except OSError as e:
            raise PrError("no gh", str(e)) from None
        if out.returncode != 0:
            msg = (out.stderr or out.stdout or "").strip()
            raise PrError(classify(msg), " | ".join(msg.splitlines())[:300] or f"gh exit {out.returncode}")
        try:
            data = json.loads(out.stdout)["data"]
            mine, review = data["mine"], data["review"]
            return PrResult(mine_n=int(mine["issueCount"]), review_n=int(review["issueCount"]),
                            mine=_items(mine)[:int(self.cfg["items"])], review=_items(review),
                            mine_ready=self.count_ready(mine))
        except (ValueError, KeyError, TypeError) as e:
            raise PrError("other", f"unexpected gh output: {e!r}") from None
