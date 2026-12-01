"""Regressions for the Claude Code peer and Antigravity-as-lead review findings."""

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import engine, policy, store  # noqa: E402
from polycrew.util import norm_path  # noqa: E402


def claude_call(tool, cwd, **inp):
    return {"tool_name": tool, "tool_input": inp, "cwd": cwd}


class PeerGuardTest(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"POLYCREW_ACTIVE": "1", "POLYCREW_MODE": "ro"})
        self.env.start()
        self.home = os.path.expanduser("~")

    def tearDown(self):
        self.env.stop()

    def test_tilde_paths_are_expanded_before_checking(self):
        ok, why = policy.check(claude_call("Read", self.ws, file_path="~/.ssh/id_rsa"), "claude")
        self.assertFalse(ok)
        self.assertIn("protected", why)

    def test_tilde_write_cannot_land_in_scope_by_accident(self):
        with mock.patch.dict(os.environ, {"POLYCREW_MODE": "rw", "POLYCREW_SCOPE": self.ws}):
            ok, _ = policy.check(claude_call("Write", self.ws, file_path="~/.claude/settings.json"), "claude")
        self.assertFalse(ok)

    def test_search_rooted_above_a_protected_path_is_refused(self):
        for tool in ("Grep", "Glob"):
            with self.subTest(tool=tool):
                ok, why = policy.check(claude_call(tool, self.ws, path=self.home, pattern="token"), "claude")
                self.assertFalse(ok)
                self.assertIn("protected", why)

    def test_search_defaults_to_cwd_and_home_cwd_is_refused(self):
        ok, _ = policy.check(claude_call("Grep", self.home, pattern="token"), "claude")
        self.assertFalse(ok)
        ok, _ = policy.check(claude_call("Grep", self.ws, pattern="token"), "claude")
        self.assertTrue(ok)

    def test_glob_patterns_may_not_climb_out(self):
        for pat in ("../../.ssh/*", "~/.ssh/*", "/etc/*", "C:/Users/*", "a/../../b"):
            with self.subTest(pat=pat):
                ok, _ = policy.check(claude_call("Glob", self.ws, pattern=pat), "claude")
                self.assertFalse(ok)
        ok, _ = policy.check(claude_call("Glob", self.ws, pattern="src/**/*.py"), "claude")
        self.assertTrue(ok)

    def test_grep_regex_with_dots_is_fine(self):
        ok, _ = policy.check(claude_call("Grep", self.ws, pattern=r"\.\./x|foo"), "claude")
        self.assertTrue(ok)


class SessionReuseTest(unittest.TestCase):
    def test_label_in_another_folder_is_a_new_conversation(self):
        st = store.Store()
        a, b = tempfile.mkdtemp(), tempfile.mkdtemp()
        s = st.create_session("claude", "", "main", a, "opus")
        self.assertEqual(st.find_session("claude", "", "main", a, 12)["id"], s["id"])
        self.assertIsNone(st.find_session("claude", "", "main", b, 12))
        s2 = st.create_session("gemini", "lead-1", "main", a, "m")
        self.assertIsNone(st.find_session("gemini", "lead-1", "main", b, 12))
        self.assertEqual(st.find_session("gemini", "lead-1", "main", a, 12)["id"], s2["id"])


class BriefInPeerTest(unittest.TestCase):
    def test_brief_is_silent_inside_a_relay_peer(self):
        from polycrew import __main__ as cli
        with mock.patch.dict(os.environ, {"POLYCREW_ACTIVE": "1"}), mock.patch("polycrew.sync.sync") as sy, \
                mock.patch("builtins.print") as pr:
            self.assertEqual(cli._brief("antigravity"), 0)
        sy.assert_not_called()
        pr.assert_not_called()


class SubmitTest(unittest.TestCase):
    def setUp(self):
        self.e = engine.Engine()
        self.ws = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.ws, "src"))

    def _submit(self, **kw):
        a = {"peer": "opencode", "prompt": "x", "cwd": self.ws, "lead": "claude", **kw}
        with mock.patch.object(engine.Engine, "_gate"), \
                mock.patch.object(engine.Engine, "_resolve", return_value=("m", "")), \
                mock.patch("polycrew.engine.threading.Thread"):
            return self.e.submit(a)

    def test_overlapping_edit_scope_is_refused(self):
        self.e.store.add_locks("j_other", "gemini", [os.path.join(self.ws, "src")], ttl=600)
        try:
            with self.assertRaises(engine.PolycrewError):
                self._submit(edit=True, scope=["src/a.py"])
        finally:
            self.e.store.release_locks("j_other")

    def test_model_override_must_look_like_a_model_id(self):
        for bad in ("--dangerously-skip-permissions", "a b", "x;y"):
            with self.subTest(bad=bad), self.assertRaises(engine.PolycrewError):
                self._submit(peer="claude", lead="antigravity", model=bad)


if __name__ == "__main__":
    unittest.main()
