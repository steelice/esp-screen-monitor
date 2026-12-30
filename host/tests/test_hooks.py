"""Hook + statusline tee, exercised as real subprocesses (as Claude Code runs them)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"


def run(script, payload, state, extra_env=None, args=()):
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
    env.update(WM_STATE_DIR=str(state), **(extra_env or {}))
    return subprocess.run([sys.executable, str(HOOKS / script), *args], input=json.dumps(payload),
                          capture_output=True, text=True, env=env, timeout=10)


class HookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def act(self, sid="s1"):
        return json.loads((self.state / "sessions" / f"{sid}.activity.json").read_text())

    def hook(self, event, **kw):
        p = run("wm_hook.py", {"hook_event_name": event, "session_id": "s1", "cwd": "/src/api", **kw}, self.state)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")  # stdout would be injected into Claude's context for some events

    def test_tool_details(self):
        cases = [
            ("Bash", {"command": "pio run\n-e x", "description": "Build firmware"}, "Bash: Build firmware"),
            ("Bash", {"command": "pio run -e x\nsecond"}, "Bash: pio run -e x"),
            ("Edit", {"file_path": "/a/b/ui.cpp"}, "Edit: ui.cpp"),
            ("Grep", {"pattern": "LINE_MAX"}, "Grep: LINE_MAX"),
            ("Agent", {"description": "Fetch pinout"}, "Agent: Fetch pinout"),
            ("WebFetch", {"url": "https://www.lcdwiki.com/x"}, "WebFetch: www.lcdwiki.com"),
            ("mcp__github__create_pr", {}, "github/create_pr"),
            ("TodoWrite", {}, "TodoWrite"),
        ]
        for tool, inp, want in cases:
            self.hook("PreToolUse", tool_name=tool, tool_input=inp)
            self.assertEqual(self.act()["detail"], want, tool)
            self.assertEqual(self.act()["activity"], "working")

    def test_lifecycle(self):
        self.hook("SessionStart")
        a = self.act()
        self.assertEqual((a["activity"], a["detail"], a["account"], a["cwd"]), ("idle", "started", "default", "/src/api"))
        self.hook("UserPromptSubmit")
        self.assertEqual(self.act()["activity"], "working")
        self.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf build"})
        self.assertEqual((self.act()["activity"], self.act()["detail"]), ("waiting", "approve: Bash: rm -rf build"))
        self.hook("PostToolUse", tool_name="Bash")
        self.assertEqual((self.act()["activity"], self.act()["detail"]), ("working", "approve: Bash: rm -rf build"))
        self.hook("Stop")
        self.assertEqual((self.act()["activity"], self.act()["detail"]), ("idle", "done"))
        self.hook("SessionEnd")
        self.assertFalse((self.state / "sessions" / "s1.activity.json").exists())

    def test_idle_nudge_is_not_red(self):
        self.hook("Stop")
        self.hook("Notification", message="Claude is waiting for your input")
        self.assertEqual((self.act()["activity"], self.act()["detail"]), ("idle", "done"))
        self.hook("Notification", message="Claude needs your permission to use Bash")
        self.assertEqual(self.act()["activity"], "waiting")

    def test_since_kept_while_activity_unchanged(self):
        self.hook("UserPromptSubmit")
        since = self.act()["since"]
        self.hook("PreToolUse", tool_name="Read", tool_input={"file_path": "/x/y.py"})
        self.assertEqual(self.act()["since"], since)

    def test_account_from_config_dir(self):
        p = run("wm_hook.py", {"hook_event_name": "Stop", "session_id": "s2"}, self.state,
                {"CLAUDE_CONFIG_DIR": "~/.claude-Work"})
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.act("s2")["account"], "claude-work")

    def test_garbage_never_fails(self):
        for raw in ("", "not json", "[1,2]", '{"hook_event_name": "Bogus"}'):
            p = subprocess.run([sys.executable, str(HOOKS / "wm_hook.py")], input=raw, text=True,
                               capture_output=True, env={**os.environ, "WM_STATE_DIR": str(self.state)})
            self.assertEqual(p.returncode, 0, raw)


class StatuslineTest(unittest.TestCase):
    PAYLOAD = {
        "session_id": "s1",
        "model": {"display_name": "Opus 5.5"},
        "context_window": {"used_percentage": 42.6},
        "cost": {"total_cost_usd": 1.23456},
        "rate_limits": {"five_hour": {"used_percentage": 24, "resets_at": 1763480000},
                        "seven_day": {"used_percentage": 41.04, "resets_at": 1763900000}},
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.chain = self.state / "chain.sh"

    def tearDown(self):
        self.tmp.cleanup()

    def test_records_and_chains(self):
        # The chain sees the exact same stdin and its output is what Claude Code shows.
        self.chain.write_text('# header\nprintf "GSD:%s" "$(wc -c | tr -d " ")"\n')
        p = run("wm_statusline.py", self.PAYLOAD, self.state, args=("--chain", str(self.chain)))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, f"GSD:{len(json.dumps(self.PAYLOAD))}")
        m = json.loads((self.state / "sessions" / "s1.metrics.json").read_text())
        self.assertEqual((m["model"], m["context_pct"], m["cost_usd"]), ("Opus 5.5", 42.6, 1.2346))
        lim = json.loads((self.state / "limits" / "default.json").read_text())
        self.assertEqual(lim["five_hour"], {"pct": 24.0, "resets_at": 1763480000})
        self.assertEqual(lim["seven_day"]["pct"], 41.0)

    def test_limits_survive_payload_without_them(self):
        run("wm_statusline.py", self.PAYLOAD, self.state, args=("--chain", "/nonexistent"))
        p = run("wm_statusline.py", {"session_id": "s1", "model": {"display_name": "X"}}, self.state,
                args=("--chain", "/nonexistent"))
        self.assertEqual(p.stdout, "[X]\n")  # fallback line when there is no chain
        lim = json.loads((self.state / "limits" / "default.json").read_text())
        self.assertEqual(lim["five_hour"]["pct"], 24.0)

    def test_broken_chain_falls_back(self):
        self.chain.write_text("exit 3\n")
        p = run("wm_statusline.py", self.PAYLOAD, self.state, args=("--chain", str(self.chain)))
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "[Opus 5.5]  ctx 43%  5h 24%  7d 41%\n")


if __name__ == "__main__":
    unittest.main()
