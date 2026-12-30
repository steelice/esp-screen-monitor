"""Collectors (Claude, PRs, calendar, Slack), snapshot size discipline, settings.json merge."""
import json
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from wm_agent import claude_settings as cs
from wm_agent import snapshot
from wm_agent.collectors import calendar, claude, slack
from wm_agent.collectors.prs import PrCache, PrError, PrPoller, StubProvider, make_provider
from wm_agent.collectors.prs_github import GitHubProvider
from wm_agent.config import DEFAULTS, _merge

NOW = 1_800_000_000


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "sessions").mkdir()
        (self.root / "limits").mkdir()
        self.cfg = _merge(DEFAULTS, {"agent": {"state_dir": str(self.root)}})

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, sid, activity, age=0, cwd=None, account="default", detail="d"):
        (self.root / "sessions" / f"{sid}.activity.json").write_text(json.dumps({
            "sid": sid, "account": account, "cwd": cwd or f"/src/{sid}", "activity": activity,
            "detail": detail, "since": NOW - age - 60, "updated_at": NOW - age}))

    def limits(self, account, pct5, updated=NOW):
        (self.root / "limits" / f"{account}.json").write_text(json.dumps({
            "account": account, "five_hour": {"pct": pct5, "resets_at": NOW + 3600},
            "seven_day": {"pct": 10, "resets_at": "2027-01-15T10:00:00Z"}, "updated_at": updated}))

    def test_nothing(self):
        self.assertIsNone(claude.collect(self.cfg, NOW))

    def test_priority_focus_and_chips(self):
        self.session("idle1", "idle", age=5)
        self.session("work1", "working", age=50)
        self.session("work2", "working", age=10)
        self.session("wait1", "waiting", age=500)
        self.session("idle2", "idle", age=1)
        c = claude.collect(self.cfg, NOW)
        self.assertEqual(c["light"], "waiting")
        self.assertEqual(c["focus"]["project"], "wait1")
        self.assertEqual([s["project"] for s in c["sessions"]], ["work2", "work1", "idle2"])
        self.assertEqual(c["more"], 1)

    def test_staleness_and_purge(self):
        self.session("stuck", "working", age=31 * 60)       # > working_stale_min
        self.session("oldidle", "idle", age=3 * 3600)        # > idle_stale_min
        self.session("ancient", "idle", age=25 * 3600)       # purged
        self.session("ok", "idle", age=60)
        c = claude.collect(self.cfg, NOW)
        self.assertEqual((c["light"], c["focus"]["project"], c["sessions"]), ("idle", "ok", []))
        self.assertFalse((self.root / "sessions" / "ancient.activity.json").exists())
        self.assertTrue((self.root / "sessions" / "stuck.activity.json").exists())

    def test_focus_metrics_and_truncation(self):
        self.session("s1", "working", cwd="/x/" + "п" * 40, detail="D" * 200)
        (self.root / "sessions" / "s1.metrics.json").write_text(json.dumps(
            {"model": "Opus 5.5", "context_pct": 42.6, "cost_usd": 1.23456, "updated_at": NOW}))
        f = claude.collect(self.cfg, NOW)["focus"]
        self.assertEqual((f["model"], f["ctx"], f["cost"]), ("Opus 5.5", 43, 1.23))
        self.assertLessEqual(len(f["project"].encode()), 24)
        self.assertTrue(f["project"].endswith("…"))
        self.assertLessEqual(len(f["detail"].encode()), 64)

    def test_limits_follow_focus_account(self):
        self.limits("default", 80, updated=NOW)
        self.limits("claude-work", 20, updated=NOW - 100)
        self.session("w", "waiting", account="claude-work")
        self.session("i", "idle", account="default")
        lim = claude.collect(self.cfg, NOW)["limits"]
        self.assertEqual((lim["h5"]["pct"], lim["acct"]), (20.0, "work"))
        # ISO-8601 resets_at is normalized to epoch seconds
        self.assertEqual(lim["d7"]["reset"], int(datetime(2027, 1, 15, 10, tzinfo=timezone.utc).timestamp()))

    def test_single_account_has_no_label_unless_configured(self):
        self.limits("default", 50)
        self.assertNotIn("acct", claude.collect(self.cfg, NOW)["limits"])
        self.cfg["accounts"] = {"default": "max"}
        self.assertEqual(claude.collect(self.cfg, NOW)["limits"]["acct"], "max")

    def test_no_sessions_but_limits(self):
        self.limits("default", 50)
        c = claude.collect(self.cfg, NOW)
        self.assertEqual((c["light"], c["focus"], c["limits"]["h5"]["pct"]), ("off", None, 50.0))


class PrTest(unittest.TestCase):
    def test_stub_to_wire(self):
        c = PrCache()
        c.put_ok(StubProvider().fetch())
        w = c.to_wire(3)
        self.assertEqual((w["ok"], w["err"], w["mine"]["n"], w["review"]["n"]), (True, None, 2, 1))
        item = w["review"]["items"][0]
        self.assertEqual((item["repo"], item["num"]), ("stub", 1))
        self.assertIsInstance(item["upd"], int)
        self.assertNotIn("age", item)

    def test_wait_then_error_keeps_last_data(self):
        c = PrCache()
        self.assertEqual((c.to_wire()["ok"], c.to_wire()["err"]), (False, "wait"))
        c.put_ok(StubProvider().fetch())
        at = c.to_wire()["at"]
        c.put_err("net")
        w = c.to_wire()
        self.assertEqual((w["ok"], w["err"], w["at"], w["mine"]["n"]), (False, "net", at, 2))

    def test_wire_is_stable_between_polls(self):
        # no relative ages on the wire -> no spurious "changes" every second
        c = PrCache()
        c.put_ok(StubProvider().fetch())
        a = c.to_wire()
        time.sleep(1.1)
        self.assertEqual(a, c.to_wire())

    def test_poller_records_errors_and_stops(self):
        class Flaky:
            calls = 0

            def fetch(self):
                self.calls += 1
                raise PrError("net")

        cfg = _merge(DEFAULTS, {"prs": {"poll_s": 0.05, "max_backoff_s": 0.2}})
        cache, prov = PrCache(), Flaky()
        p = PrPoller(cfg, prov, cache, active=True)
        p.start()
        time.sleep(0.6)
        p.stop_evt.set()
        p.join(1)
        self.assertFalse(p.is_alive())
        self.assertEqual(cache.err, "net")
        self.assertLess(prov.calls, 8)  # backed off instead of hammering every 50 ms

    def test_poller_paused_while_unplugged(self):
        class Counting:
            calls = 0

            def fetch(self):
                self.calls += 1
                return StubProvider().fetch()

        cfg = _merge(DEFAULTS, {"prs": {"poll_s": 0.05}})
        prov = Counting()
        p = PrPoller(cfg, prov, PrCache())  # inactive: board not connected
        p.start()
        time.sleep(0.3)
        self.assertEqual(prov.calls, 0)
        p.active.set()  # board connected -> polls right away
        time.sleep(0.2)
        self.assertGreater(prov.calls, 0)
        p.stop_evt.set()
        p.join(1)
        self.assertFalse(p.is_alive())

    def test_make_provider(self):
        self.assertIsInstance(make_provider(DEFAULTS), GitHubProvider)
        self.assertIsInstance(make_provider(_merge(DEFAULTS, {"prs": {"provider": "stub"}})), StubProvider)
        self.assertIsNone(make_provider(_merge(DEFAULTS, {"prs": {"provider": "none"}})))
        with self.assertRaises(ValueError):
            make_provider(_merge(DEFAULTS, {"prs": {"provider": "bogus"}}))


def _gh_node(num, upd, repo="webapp", draft=False, decision="REVIEW_REQUIRED", merge="BLOCKED",
             opinions=()):
    return {"number": num, "title": f"PR {num}", "url": f"https://github.com/o/{repo}/pull/{num}",
            "isDraft": draft, "updatedAt": upd, "repository": {"name": repo},
            "reviewDecision": decision, "mergeStateStatus": merge,
            "latestOpinionatedReviews": {"nodes": [{"state": s} for s in opinions]}}


class FakeRun:
    """Stands in for subprocess.run: records the argv, returns a canned result."""

    def __init__(self, stdout="", stderr="", rc=0, exc=None):
        self.stdout, self.stderr, self.rc, self.exc = stdout, stderr, rc, exc
        self.argv = None

    def __call__(self, argv, **kw):
        self.argv, self.kw = argv, kw
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.rc, self.stdout, self.stderr)


@mock.patch("wm_agent.collectors.prs_github.shutil.which", lambda _: "/opt/homebrew/bin/gh")
class GitHubProviderTest(unittest.TestCase):
    OK = json.dumps({"data": {
        "mine": {"issueCount": 7, "nodes": [_gh_node(343, "2026-11-14T11:27:05Z"),
                                            _gh_node(17351, "2026-11-18T16:22:34Z"),
                                            _gh_node(364, "2026-11-15T22:57:34Z", "admin-dashboard", True)]},
        "review": {"issueCount": 6, "nodes": [None, {}, _gh_node(1234, "2026-11-18T18:28:51Z")]},
    }})

    def provider(self, run, **prs):
        return GitHubProvider(_merge(DEFAULTS, {"prs": {"provider": "github", **prs}}), run=run)

    def test_parses_counts_items_and_sorts_freshest_first(self):
        r = self.provider(FakeRun(self.OK)).fetch()
        self.assertEqual((r.mine_n, r.review_n), (7, 6))
        self.assertEqual([i.num for i in r.mine], [17351, 364, 343])
        self.assertTrue(r.mine[1].draft)
        self.assertEqual(r.mine[1].repo, "admin-dashboard")
        self.assertEqual(r.mine[0].updated_at, datetime(2026, 11, 18, 16, 22, 34, tzinfo=timezone.utc).timestamp())
        self.assertEqual([i.num for i in r.review], [1234])  # null / non-PR nodes skipped

    def test_command_adds_sort_hostname_and_count(self):
        run = FakeRun(self.OK)
        self.provider(run, gh_hostname="ghe.example.com", items=2,
                      query_review="is:pr review-requested:@me sort:created-asc").fetch()
        argv = run.argv
        self.assertEqual(argv[:5], ["/opt/homebrew/bin/gh", "api", "graphql", "--hostname", "ghe.example.com"])
        self.assertIn("mine=is:pr is:open archived:false author:@me sort:updated-desc", argv)
        self.assertIn("review=is:pr review-requested:@me sort:created-asc", argv)  # explicit sort kept
        self.assertIn("n=2", argv)
        self.assertIn("scan=30", argv)  # all my PRs for the ready count, not just the list
        self.assertEqual(run.kw["env"]["GH_PROMPT_DISABLED"], "1")
        self.assertEqual(run.kw["timeout"], 20)

    def test_ready_count(self):
        T = "2026-11-18T10:00:00Z"
        nodes = [
            _gh_node(1, T, decision="APPROVED", merge="CLEAN"),            # ready
            _gh_node(2, T, decision="APPROVED", merge="HAS_HOOKS"),        # ready
            _gh_node(3, T, decision="APPROVED", merge="UNSTABLE"),         # a check is red
            _gh_node(4, T, decision="APPROVED", merge="DIRTY"),            # conflict
            _gh_node(5, T, decision="APPROVED", merge="CLEAN", draft=True),
            _gh_node(6, T, decision="CHANGES_REQUESTED", merge="CLEAN"),
            _gh_node(7, T, decision=None, merge="CLEAN", opinions=["APPROVED"]),  # no required reviews
            _gh_node(8, T, decision=None, merge="CLEAN", opinions=["APPROVED", "CHANGES_REQUESTED"]),
            _gh_node(9, T, decision=None, merge="CLEAN"),                  # nobody approved
            _gh_node(10, T, decision="APPROVED", merge="UNKNOWN"),         # not computed yet
        ]
        out = lambda ns: json.dumps({"data": {"mine": {"issueCount": len(ns), "nodes": ns},
                                              "review": {"issueCount": 0, "nodes": []}}})
        p = self.provider(FakeRun(out(nodes)))
        r = p.fetch()
        self.assertEqual(r.mine_ready, 3)
        self.assertEqual(len(r.mine), 3)  # the list is still cut to `items`
        # Next poll: #1 goes UNKNOWN (base moved) and keeps "ready"; #10 resolves to CLEAN.
        nodes[0]["mergeStateStatus"], nodes[9]["mergeStateStatus"] = "UNKNOWN", "CLEAN"
        p._run = FakeRun(out(nodes))
        self.assertEqual(p.fetch().mine_ready, 4)
        p._run = FakeRun(out(nodes[1:]))  # #1 merged: gone, not remembered
        self.assertEqual(p.fetch().mine_ready, 3)

    def test_errors_map_to_screen_badges(self):
        cases = [
            ("gh: Bad credentials (HTTP 401)", "auth"),  # gh 2.96 with a revoked token
            ("HTTP 401: Bad credentials (https://api.github.com/graphql)\nTry authenticating with:  gh auth login", "auth"),
            ("To get started with GitHub CLI, please run:  gh auth login", "auth"),
            ("HTTP 403: API rate limit exceeded for user ID 1.", "rate"),
            ("gh: API rate limit already exceeded for user ID 1.", "rate"),
            ('error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com', "net"),
            ("Post \"https://api.github.com/graphql\": dial tcp: lookup api.github.com: no such host", "net"),
            ("gh: Something went wrong while executing your query.", "other"),
        ]
        for stderr, kind in cases:
            with self.subTest(kind=kind, stderr=stderr[:30]):
                with self.assertRaises(PrError) as cm:
                    self.provider(FakeRun(stderr=stderr, rc=1)).fetch()
                self.assertEqual(cm.exception.kind, kind)
                self.assertLessEqual(len(kind), 7)  # goes on screen

    def test_timeout_garbage_and_missing_gh(self):
        with self.assertRaises(PrError) as cm:
            self.provider(FakeRun(exc=subprocess.TimeoutExpired("gh", 20))).fetch()
        self.assertEqual(cm.exception.kind, "net")
        with self.assertRaises(PrError) as cm:
            self.provider(FakeRun("<html>oops</html>")).fetch()
        self.assertEqual(cm.exception.kind, "other")
        with mock.patch("wm_agent.collectors.prs_github.shutil.which", lambda _: None):
            with self.assertRaises(PrError) as cm:
                self.provider(FakeRun(self.OK)).fetch()
        self.assertEqual(cm.exception.kind, "no gh")

    def test_wire_format(self):
        c = PrCache()
        c.put_ok(self.provider(FakeRun(self.OK)).fetch())
        w = c.to_wire(3)
        self.assertEqual((w["ok"], w["mine"]["n"], w["mine"]["ready"], w["review"]["n"]), (True, 7, 0, 6))
        upd = int(datetime(2026, 11, 18, 18, 28, 51, tzinfo=timezone.utc).timestamp())
        self.assertEqual(w["review"]["items"][0], {"repo": "webapp", "num": 1234, "title": "PR 1234",
                                                   "upd": upd, "draft": False})


class SnapshotTest(unittest.TestCase):
    def test_truncate_utf8_boundary(self):
        s = snapshot.truncate_utf8("Терраформ: модуль VPC", 12)
        self.assertLessEqual(len(s.encode()), 12)
        self.assertTrue(s.endswith("…"))
        self.assertEqual(snapshot.truncate_utf8("short", 12), "short")

    def test_fit_drops_items_then_sessions(self):
        big = {"items": [{"title": "x" * 2500}]}
        snap = snapshot.build(1, {"sessions": [{"p": 1}], "more": 0},
                              {"mine": dict(big, n=1), "review": {"n": 1, "items": [{"title": "y" * 2500}]}})
        out = snapshot.fit(snap)
        self.assertLessEqual(len(snapshot.encode(out)), snapshot.MAX_LINE)
        self.assertEqual(out["prs"]["mine"]["items"], [])
        self.assertEqual(len(out["prs"]["review"]["items"]), 1)

    def test_fixtures_are_valid_and_small(self):
        for p in (Path(__file__).resolve().parent.parent / "fixtures").glob("*.json"):
            d = json.loads(p.read_text())
            self.assertEqual((d["v"], d["t"]), (1, "state"), p.name)
            self.assertLess(len(snapshot.encode(d)), snapshot.MAX_LINE, p.name)
            for lst in ("mine", "review"):
                for it in ((d.get("prs") or {}).get(lst) or {}).get("items", []):
                    self.assertEqual(set(it), {"repo", "num", "title", "upd", "draft"}, p.name)
            if d.get("cal") is not None:
                self.assertEqual(set(d["cal"]), {"title", "start", "end"}, p.name)
            if d.get("slack") is not None:
                self.assertGreater(d["slack"]["n"], 0, p.name)

    def test_content_key_sees_header_extras(self):
        a = snapshot.build(0, None, None, NOW)
        b = snapshot.build(0, None, None, NOW, slack={"n": 2})
        c = snapshot.build(0, None, None, NOW, cal={"title": "x", "start": NOW, "end": NOW + 60})
        self.assertEqual(len({snapshot.content_key(s) for s in (a, b, c)}), 3)


def _ev(title, start, mins=30, **kw):
    e = {"title": title, "start": start, "end": start + mins * 60, "all_day": False,
         "calendar": "me@example.com", "cal_type": "caldav", "status": "accepted",
         "attendees": 5, "free": False}
    e.update(kw)
    return e


class CalendarTest(unittest.TestCase):
    def pick(self, events, now=NOW, **cal):
        return calendar.pick(events, _merge(DEFAULTS, {"calendar": cal}), now)

    def test_skips_non_meetings_and_takes_the_earliest(self):
        events = [
            _ev("Holiday", NOW - 3600, 24 * 60, all_day=True, cal_type="subscription", attendees=0),
            _ev("Declined", NOW + 300, status="declined"),
            _ev("Focus time", NOW + 400, attendees=1),          # just me
            _ev("OOO note", NOW + 500, free=True),
            _ev("Planning", NOW + 1800),
            _ev("Standup", NOW + 900),
        ]
        self.assertEqual(self.pick(events), {"title": "Standup", "start": NOW + 900, "end": NOW + 900 + 1800})

    def test_in_progress_until_it_ends_then_next(self):
        events = [_ev("Standup", NOW - 600, 15), _ev("Retro", NOW + 3600)]
        self.assertEqual(self.pick(events)["title"], "Standup")                # 10 of 15 min in
        self.assertEqual(self.pick(events, now=NOW + 299)["title"], "Standup")
        self.assertEqual(self.pick(events, now=NOW + 300)["title"], "Retro")   # ended: next one

    def test_overlaps(self):
        offsite = _ev("Offsite", NOW - 3600, 8 * 60)
        sync = _ev("Sync", NOW - 300, 30)
        self.assertEqual(self.pick([offsite, sync])["title"], "Sync")            # started last wins
        self.assertEqual(self.pick([offsite, sync], now=NOW + 1500)["title"], "Offsite")  # and hands back
        maybe = _ev("Maybe", NOW - 60, 30, status="tentative")
        self.assertEqual(self.pick([sync, maybe])["title"], "Sync")              # accepted beats tentative
        self.assertEqual(self.pick([_ev("Next", NOW + 600), sync])["title"], "Sync")  # live beats upcoming

    def test_next_change_is_the_nearest_boundary(self):
        events = [_ev("Standup", NOW - 600, 15), _ev("Retro", NOW + 3600),
                  _ev("Tomorrow", NOW + 20 * 3600), _ev("Solo", NOW + 60, attendees=1)]
        nc = lambda now: calendar.next_change(events, _merge(DEFAULTS, {}), now)
        self.assertEqual(nc(NOW), NOW + 300)                     # Standup ends (Solo ignored)
        self.assertEqual(nc(NOW + 300), NOW + 3600)              # Retro starts
        self.assertEqual(nc(NOW + 3600), NOW + 3600 + 1800)      # Retro ends
        self.assertEqual(nc(NOW + 5400), NOW + 8 * 3600)         # Tomorrow enters the 12 h horizon
        self.assertIsNone(nc(NOW + 21 * 3600))

    def test_horizon_calendars_and_ties(self):
        far = [_ev("Tomorrow", NOW + 13 * 3600)]
        self.assertIsNone(self.pick(far))
        self.assertEqual(self.pick(far, horizon_h=24)["title"], "Tomorrow")
        other = [_ev("Colleague's", NOW + 600, calendar="boss@example.com"), _ev("Mine", NOW + 1200)]
        self.assertEqual(self.pick(other, calendars=["me@example.com"])["title"], "Mine")
        tie = [_ev("Maybe", NOW + 600, status="tentative"), _ev("Sure", NOW + 600)]
        self.assertEqual(self.pick(tie)["title"], "Sure")

    def test_title_is_cleaned_and_bounded(self):
        t = self.pick([_ev("🎉  Ретро спринта ✅️ " + "x" * 80, NOW + 600)])["title"]
        self.assertTrue(t.startswith("Ретро спринта ✅ x"), t)   # BMP symbol kept, emoji/VS16 dropped
        self.assertLessEqual(len(t.encode()), calendar.TITLE_MAX)

    def test_collect_needs_access_and_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _merge(DEFAULTS, {"agent": {"state_dir": tmp}})
            self.assertEqual(calendar.collect(cfg, NOW), (None, None))    # no file yet
            p = Path(tmp) / calendar.FILE
            p.write_text(json.dumps({"access": "denied", "events": [_ev("X", NOW + 60)]}))
            self.assertEqual(calendar.collect(cfg, NOW), (None, None))
            p.write_text(json.dumps({"access": "granted", "events": [_ev("X", NOW + 60)]}))
            cal, change = calendar.collect(cfg, NOW)
            self.assertEqual((cal["title"], change), ("X", NOW + 60))
            self.assertEqual(calendar.collect(_merge(cfg, {"calendar": {"enabled": False}}), NOW), (None, None))


class SlackTest(unittest.TestCase):
    def test_parse_badge(self):
        self.assertEqual(slack.parse('"StatusLabel"={ "label"="6" }\n'), 6)
        self.assertEqual(slack.parse('"StatusLabel"={ "label"="99+" }'), 99)
        self.assertEqual(slack.parse('"StatusLabel"={ "label"="•" }'), 0)  # unread channels only
        self.assertIsNone(slack.parse(""))                                  # no badge / not running
        self.assertEqual((slack.to_wire(3), slack.to_wire(0), slack.to_wire(None)), ({"n": 3}, None, None))


class ClaudeSettingsTest(unittest.TestCase):
    ORIG_SL = '"$(for n in a b; do [ -x "$n" ] && printf %s "$n"; done)" "/x/gsd-statusline.js"'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.settings, self.chain = d / "settings.json", d / "chain.sh"
        self.original = {
            "model": "opus",
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/x/cc-status"}]}],
                      "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/x/rtk.sh"}]}]},
            "statusLine": {"type": "command", "command": self.ORIG_SL, "padding": 0},
        }
        self.settings.write_text(json.dumps(self.original))

    def tearDown(self):
        self.tmp.cleanup()

    def install(self):
        return cs.install(self.settings, "/venv/python", "/share/hooks", self.chain)

    def test_install_merges_and_is_idempotent(self):
        self.install()
        s = json.loads(self.settings.read_text())
        self.assertEqual(s["hooks"]["Stop"][0]["hooks"][0]["command"], "/x/cc-status")  # foreign kept first
        self.assertIn("wm_hook.py", s["hooks"]["Stop"][1]["hooks"][0]["command"])
        self.assertEqual(set(cs.EVENTS) - set(s["hooks"]), set())
        self.assertIn("wm_statusline.py", s["statusLine"]["command"])
        self.assertEqual(s["statusLine"]["padding"], 0)
        self.assertIn(self.ORIG_SL, self.chain.read_text())
        self.assertEqual(self.install(), [])  # second run: no changes, chain file untouched
        self.assertIn(self.ORIG_SL, self.chain.read_text())

    def test_uninstall_restores_original(self):
        self.install()
        cs.uninstall(self.settings, self.chain)
        self.assertEqual(json.loads(self.settings.read_text()), self.original)

    def test_backups_never_overwrite_each_other(self):
        self.install()
        cs.uninstall(self.settings, self.chain)  # same second -> must get a distinct name
        backups = sorted(self.settings.parent.glob("settings.json.bak-*"))
        self.assertEqual(len(backups), 2)
        self.assertIn(json.loads(self.settings.read_text()), [json.loads(b.read_text()) for b in backups])


if __name__ == "__main__":
    unittest.main()
