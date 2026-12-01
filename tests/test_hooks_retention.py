import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import installer, policy  # noqa: E402
from polycrew.store import Store  # noqa: E402
from polycrew.util import lock_flag  # noqa: E402


def bash():
    p = installer.git_bash()
    return str(p) if p else None


@unittest.skipUnless(os.name == "nt" and bash(), "needs Git Bash")
class HookCommandTest(unittest.TestCase):
    """Runs the exact command string Claude Code gets. Registered-but-broken must fail here."""

    def run_hook(self, cmd, payload):
        return subprocess.run([bash(), "-c", cmd], input=payload, capture_output=True, text=True, encoding="utf-8")

    def test_guard_denies_locked_file_and_is_silent_otherwise(self):
        ws = tempfile.mkdtemp()
        target = os.path.join(ws, "a.py")
        payload = '{"tool_name":"Edit","tool_input":{"file_path":"%s"}}' % target.replace("\\", "\\\\")
        st = Store()
        st.release_locks()
        cmd = installer._guard_cmd()
        r = self.run_hook(cmd, payload)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        st.add_locks("j_x", "opencode", [ws], ttl=60)
        self.assertTrue(lock_flag().exists())
        r = self.run_hook(cmd, payload)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"permissionDecision": "deny"', r.stdout)
        st.release_locks("j_x")
        self.assertFalse(lock_flag().exists())

    def test_brief_runs(self):
        r = self.run_hook(installer._bash_cmd("brief"), "{}")
        self.assertEqual(r.returncode, 0, r.stderr)


class RetentionTest(unittest.TestCase):
    def _session(self, st, age_days, status="idle"):
        s = st.create_session("gemini", "c", f"ret{age_days}{status}", tempfile.mkdtemp(), "m")
        j = st.create_job(s["id"], "gemini", "ro", "std", "m", "secret prompt", "read")
        st.update_job(j, status="done", result="text", outcome="ok", avoided=9000, claude_cost=1000)
        st.add_message(s["id"], "claude", "hello", j)
        st._exec("UPDATE sessions SET updated=?, status=? WHERE id=?", (time.time() - age_days * 86400, status, s["id"]))
        return s["id"], j

    def test_close_idle_deletes_nothing(self):
        st = Store()
        old, _ = self._session(st, 8)
        new, _ = self._session(st, 1)
        st.close_idle(7)
        self.assertEqual(st.get_session(old)["status"], "closed")
        self.assertEqual(st.get_session(new)["status"], "idle")
        self.assertEqual(len(st.messages(old)), 1)
        self.assertEqual(st.close_idle(0), 0)

    def test_delete_keeps_scorecard_numbers(self):
        st = Store()
        sid, j = self._session(st, 40)
        busy, _ = self._session(st, 41, "busy")
        ids = {s["id"] for s in st.expired_sessions(30)}
        self.assertIn(sid, ids)
        self.assertNotIn(busy, ids)
        self.assertEqual(st.expired_sessions(0), [])
        self.assertFalse(st.delete_session(busy))
        self.assertTrue(st.delete_session(sid))
        self.assertIsNone(st.get_session(sid))
        self.assertEqual(st.messages(sid), [])
        job = st.get_job(j)
        self.assertEqual((job["prompt"], job["result"], job["avoided"], job["outcome"]), ("", None, 9000, "ok"))

    def test_auto_delete_is_off_by_default(self):
        self.assertEqual(policy.DEFAULT_POLICY["retention"]["delete_days"], 0)

    def test_recover(self):
        st = Store()
        sid, j = self._session(st, 0, "busy")
        st.update_job(j, status="running")
        st.recover()
        self.assertEqual(st.get_session(sid)["status"], "idle")
        self.assertEqual(st.get_job(j)["status"], "error")


if __name__ == "__main__":
    unittest.main()
