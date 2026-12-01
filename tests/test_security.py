"""Regression tests for the pre-release security review and the settings layer."""

import os
import pathlib
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import opencode, policy, settings, util  # noqa: E402
from polycrew.engine import Engine, PolycrewError  # noqa: E402


def agy(name, args):
    return {"toolCall": {"name": name, "args": args}, "artifactDirectoryPath": ""}


class GuardHardeningTest(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp()
        os.environ.update({"POLYCREW_ACTIVE": "1", "POLYCREW_MODE": "ro"})

    def tearDown(self):
        for k in ("POLYCREW_ACTIVE", "POLYCREW_MODE", "POLYCREW_SCOPE"):
            os.environ.pop(k, None)

    def test_readonly_rejects_code_execution_and_writes(self):
        for cmd in ('python -c "open(\'x\',\'w\').write(\'y\')"', "rg --pre python -e . x", "git diff --output=C:/x",
                    "cat a > b", "echo x 1>C:\\p", "type a | python", "copy a b", "curl -o x http://e"):
            ok, _ = policy.check(agy("run_command", {"CommandLine": cmd}), "agy")
            self.assertFalse(ok, cmd)
        ok, _ = policy.check(agy("send_command_input", {"Input": "Set-Content x y"}), "agy")
        self.assertFalse(ok)
        for cmd in ("git status", "git log -5 --oneline", "rg -n foo src"):
            ok, _ = policy.check(agy("run_command", {"CommandLine": cmd}), "agy")
            self.assertTrue(ok, cmd)

    def test_protected_paths_blocked_for_reads_and_commands(self):
        token = str(util.data_dir() / "token")
        ok, _ = policy.check(agy("read_file", {"Path": token}), "agy")
        self.assertFalse(ok)
        ok, _ = policy.check(agy("view_file", {"AbsolutePath": os.path.expanduser("~/.ssh/id_ed25519")}), "agy")
        self.assertFalse(ok)
        ok, _ = policy.check(agy("run_command", {"CommandLine": f"cat {token}"}), "agy")
        self.assertFalse(ok)

    @unittest.skipIf(os.name == "nt", "symlinks need extra privileges on Windows")
    def test_protected_path_through_symlink(self):
        link = os.path.join(self.ws, "innocent")
        os.symlink(str(util.data_dir()), link)
        ok, _ = policy.check(agy("run_command", {"CommandLine": f"cat {link}/token"}), "agy")
        self.assertFalse(ok)
        ok, _ = policy.check(agy("read_file", {"Path": os.path.join(link, "token")}), "agy")
        self.assertFalse(ok)

    def test_rw_write_without_path_is_denied(self):
        os.environ.update({"POLYCREW_MODE": "rw", "POLYCREW_SCOPE": self.ws})
        ok, _ = policy.check(agy("multi_replace", {"Edits": [{"x": 1}]}), "agy")
        self.assertFalse(ok)

    def test_guard_fails_closed_inside_peer(self):
        import io
        from contextlib import redirect_stdout
        old = sys.stdin
        sys.stdin = io.StringIO("{not json")
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                policy.run_guard("agy")
        finally:
            sys.stdin = old
        self.assertIn('"deny"', buf.getvalue())


class OpenCodeRulesHardeningTest(unittest.TestCase):
    def test_deny_rules_come_after_allows(self):
        rules = opencode.permission_rules("ro", tempfile.mkdtemp(), None)
        bash = [r for r in rules if r["permission"] == "bash"]
        last_allow = max(i for i, r in enumerate(bash) if r["action"] == "allow")
        first_deny = min(i for i, r in enumerate(bash) if r["action"] == "deny")
        self.assertLess(last_allow, first_deny)
        self.assertTrue(any(r["pattern"] == "*--pre*" for r in bash))
        self.assertFalse(any("pytest" in r["pattern"] for r in bash))  # tests are opt-in

    def test_protected_paths_denied(self):
        rules = opencode.permission_rules("rw", tempfile.mkdtemp(), ["."])
        home = str(util.data_dir())
        self.assertTrue(any(r["permission"] == "read" and r["action"] == "deny" and r["pattern"].startswith(home)
                            for r in rules))


class SettingsTest(unittest.TestCase):
    def test_validation_and_roundtrip(self):
        with self.assertRaises(settings.SettingError):
            settings.set_value("gates.gemini_min_5h_pct", 150)
        with self.assertRaises(settings.SettingError):
            settings.set_value("no.such_key", 1)
        with self.assertRaises(settings.SettingError):
            settings.set_value("security.agy_edit_commands", "yolo")
        settings.set_value("gates.gemini_min_5h_pct", "25")
        settings.set_value("opencode.variant.deep", "high")
        pol = policy.load_policy()
        self.assertEqual(pol["gates"]["gemini_min_5h_pct"], 25)
        self.assertEqual(pol["opencode"]["variant"]["deep"], "high")
        self.assertEqual(pol["opencode"]["variant"]["std"], "high")  # sibling kept
        self.assertEqual(pol["gates"]["agy_claude_min_weekly_pct"], 50)
        settings.reset("gates.gemini_min_5h_pct")
        settings.reset("opencode.variant.deep")
        self.assertEqual(policy.load_policy()["gates"]["gemini_min_5h_pct"], 10)

    def test_every_schema_key_has_a_default(self):
        for s in settings.describe()["settings"]:
            self.assertIsNotNone(s["default"], s["key"])


class WatchAndScopeTest(unittest.TestCase):
    def test_watch_idle_vs_total(self):
        w = util.Watch(idle_s=0.2, max_s=0)
        time.sleep(0.25)
        self.assertIn("no peer activity", w.expired() or "")
        w.touch()
        self.assertIsNone(w.expired())
        w2 = util.Watch(idle_s=0, max_s=0.1)
        time.sleep(0.15)
        self.assertIn("in total", w2.expired() or "")

    def test_scope_must_stay_inside_cwd(self):
        e = Engine()
        ws = tempfile.mkdtemp()
        for bad in ("..", "C:\\" if os.name == "nt" else "/", "a" + os.pathsep + ".."):
            with self.assertRaises(PolycrewError):
                e.submit({"peer": "opencode", "prompt": "x", "cwd": ws, "edit": True, "scope": [bad]})

    def test_activity_merges_chunks(self):
        e = Engine()
        jid = e.store.create_job(e.store.create_session("gemini", "", "t", tempfile.mkdtemp(), "m")["id"],
                                 "gemini", "ro", "std", "m", "p", "other")
        e.record(jid, "thought", {"text": "a"})
        e.record(jid, "thought", {"text": "b"})
        e.record(jid, "tool", {"tool_id": "1", "title": "read", "tool_kind": "read", "status": "pending",
                               "paths": [], "command": ""})
        e.record(jid, "text", {"text": "done"})
        act = e.activity(jid)
        self.assertEqual([i["kind"] for i in act["items"]], ["thought", "tool", "text"])
        self.assertEqual(act["items"][0]["text"], "ab")
        self.assertEqual(e.activity(jid, act["last_seq"])["items"], [])


class RedactTest(unittest.TestCase):
    def test_more_formats(self):
        s = util.redact("xapp-1-A0B1C2D3E4-123 github_pat_" + "a" * 30 + " AKIAABCDEFGHIJKLMNOP api_key=" + "z" * 20)
        self.assertNotIn("xapp-1-A0B1", s)
        self.assertNotIn("github_pat_aaaa", s)
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", s)
        self.assertNotIn("z" * 20, s)


if __name__ == "__main__":
    unittest.main()
