import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import acp, collector, opencode, policy  # noqa: E402
from polycrew.engine import Engine, PolycrewError  # noqa: E402
from polycrew.store import Store  # noqa: E402

BAN = "Eligibility check failed: PERMISSION_DENIED (code 403): This service has been disabled in this account for violation of Terms of Service."
GOOD = {"gemini": {"weekly": {"pct": 90.0}, "5h": {"pct": 90.0}}, "claude": {"weekly": {"pct": 90.0}, "5h": {"pct": 90.0}}}


REAL_READ = acp.read_quota


class FakeAgy:
    def __init__(self, reply="ok " * 10):
        self.reply, self.calls, self.active, self.peak, self.closed = reply, 0, 0, 0, 0

    def run(self, *a, **k):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        time.sleep(0.05)
        self.active -= 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"text": self.reply, "remote_id": "r", "usage": {}, "tools": [], "context_used": 100}

    def close(self):
        self.closed += 1


class TrafficTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch("polycrew.engine.peer_installed", return_value=True)  # CI has no agy; FakeAgy stands in
        p.start()
        self.addCleanup(p.stop)
        self.cwd = tempfile.mkdtemp()
        self.e = Engine.__new__(Engine)
        self.e.store = Store(os.path.join(self.cwd, "t.db"))
        self.e.agy, self.e.oc = FakeAgy(), None
        self.e._session_locks, self.e._guard, self.e._agy_lock = {}, threading.Lock(), threading.Lock()
        self.e.events, self.e.listeners = [], []
        self.e.store.kv_set("quota", GOOD)
        self.reads = 0
        acp.read_quota = self._read

    def tearDown(self):
        acp.read_quota = REAL_READ
        self.e.store.conn.close()

    def _read(self):
        self.reads += 1
        return GOOD

    def ask(self, label="a", peer="gemini"):
        return self.e.submit({"peer": peer, "prompt": "p", "cwd": self.cwd, "label": label})["job_id"]

    def age_quota(self, hours):
        self.e.store._exec("UPDATE kv SET updated=? WHERE key='quota'", (time.time() - hours * 3600,))

    def test_quota_is_read_only_when_older_than_policy(self):
        self.age_quota(5)
        self.e._gate("gemini", policy.load_policy())
        self.assertEqual(self.reads, 0)
        self.age_quota(7)
        self.e._gate("gemini", policy.load_policy())
        self.e._gate("gemini", policy.load_policy())
        self.assertEqual(self.reads, 1)

    def test_failed_read_is_not_repeated_at_once(self):
        acp.read_quota = lambda: (setattr(self, "reads", self.reads + 1), {})[1]
        self.age_quota(7)
        for _ in range(3):
            self.e._gate("gemini", policy.load_policy())
        self.assertEqual(self.reads, 1)

    def test_daily_cap_covers_both_agy_peers_but_not_opencode(self):
        s = self.e.store.create_session("gemini", "c", "x", self.cwd, "m")
        for n in range(policy.DEFAULT_POLICY["antigravity"]["max_jobs_per_day"]):
            self.e.store.create_job(s["id"], "gemini" if n % 2 else "agy-claude", "ro", "std", "m", "p", "read")
        for peer in ("gemini", "agy-claude"):
            with self.assertRaisesRegex(PolycrewError, "used today"):
                self.e._gate(peer, policy.load_policy())
        self.e._gate("opencode", policy.load_policy())

    def test_one_agy_turn_at_a_time(self):
        ids = [self.ask(f"l{n}") for n in range(4)]
        for j in ids:
            self.assertEqual(self.e.wait(j, 10)["status"], "done")
        self.assertEqual((self.e.agy.calls, self.e.agy.peak), (4, 1))

    def test_suspension_error_stops_everything(self):
        for reply in (RuntimeError(BAN), BAN):
            with self.subTest(type(reply).__name__):
                self.e.agy.reply = reply
                self.assertEqual(self.e.wait(self.ask(), 10)["status"], "error")
                self.assertTrue(self.e.store.kv_get("agy_suspended"))
                self.assertEqual(self.e.agy.closed, 1)
                with self.assertRaisesRegex(PolycrewError, "Do not retry"):
                    self.ask()
                self.assertEqual(self.e.agy.calls, 1)
                self.e.quota(force=True)
                self.assertEqual(self.reads, 0)
                self.tearDown()
                self.setUp()

    def test_long_reply_quoting_the_error_is_not_a_suspension(self):
        self.e.agy.reply = "Review of terms. " * 60 + BAN
        self.assertEqual(self.e.wait(self.ask(), 10)["status"], "done")
        self.assertFalse(self.e.store.kv_get("agy_suspended"))

    def test_collector_reads_models_weekly_and_never_quota(self):
        n = {"models": 0}
        om, oo = acp.list_models, opencode.list_models
        acp.list_models = lambda: (n.__setitem__("models", n["models"] + 1), ["m"])[1]
        opencode.list_models = lambda: {}
        try:
            st = self.e.store
            collector.collect(st, force=False)
            for days, expect in ((2, 1), (8, 2)):
                st.kv_set("collected_at", 0)
                st._exec("UPDATE kv SET updated=? WHERE key='agy_models'", (time.time() - days * 86400,))
                collector.collect(st, force=False)
                self.assertEqual(n["models"], expect)
        finally:
            acp.list_models, opencode.list_models = om, oo
        self.assertEqual(self.reads, 0)


if __name__ == "__main__":
    unittest.main()
