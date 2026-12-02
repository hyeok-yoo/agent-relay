import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["POLYCREW_HOME"] = tempfile.mkdtemp(prefix="polycrew-test-")

from polycrew import acp, opencode, policy  # noqa: E402
from polycrew.store import Store  # noqa: E402


def agy_payload(name, args, artifact=""):
    return {"toolCall": {"name": name, "args": args}, "artifactDirectoryPath": artifact}


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp()
        os.environ["POLYCREW_ACTIVE"] = "1"

    def tearDown(self):
        for k in ("POLYCREW_ACTIVE", "POLYCREW_MODE", "POLYCREW_SCOPE"):
            os.environ.pop(k, None)

    def test_readonly_blocks_write_and_shell_write(self):
        os.environ["POLYCREW_MODE"] = "ro"
        ok, _ = policy.check(agy_payload("write_file", {"Path": os.path.join(self.ws, "a.txt")}), "agy")
        self.assertFalse(ok)
        ok, _ = policy.check(agy_payload("run_command", {"CommandLine": "echo hi > a.txt"}), "agy")
        self.assertFalse(ok)
        ok, _ = policy.check(agy_payload("run_command", {"CommandLine": "git log -3"}), "agy")
        self.assertTrue(ok)
        ok, _ = policy.check(agy_payload("read_file", {"Path": os.path.join(self.ws, "a.txt")}), "agy")
        self.assertTrue(ok)

    def test_readonly_allows_own_artifact_dir(self):
        os.environ["POLYCREW_MODE"] = "ro"
        art = os.path.join(self.ws, "brain", "conv1")
        ok, _ = policy.check(agy_payload("write_file", {"Path": os.path.join(art, "plan.md")}, art), "agy")
        self.assertTrue(ok)

    def test_rw_scope(self):
        os.environ["POLYCREW_MODE"] = "rw"
        os.environ["POLYCREW_SCOPE"] = os.path.join(self.ws, "tests")
        ok, _ = policy.check(agy_payload("write_file", {"Path": os.path.join(self.ws, "tests", "t.py")}), "agy")
        self.assertTrue(ok)
        ok, reason = policy.check(agy_payload("edit_file", {"Path": os.path.join(self.ws, "src", "a.py")}), "agy")
        self.assertFalse(ok)
        self.assertIn("outside scope", reason)

    def test_destructive_always_blocked(self):
        os.environ["POLYCREW_MODE"] = "rw"
        os.environ["POLYCREW_SCOPE"] = self.ws
        for cmd in ("git push origin main", "git commit -m x", "rm -rf build", "Remove-Item x -Recurse -Force"):
            ok, _ = policy.check(agy_payload("run_command", {"CommandLine": cmd}), "agy")
            self.assertFalse(ok, cmd)

    def test_interactive_lock(self):
        os.environ.pop("POLYCREW_ACTIVE")
        st = Store()
        target = os.path.join(self.ws, "src")
        st.add_locks("j_test", "gemini", [target], ttl=60)
        ok, reason = policy.check({"tool_name": "Edit", "tool_input": {"file_path": os.path.join(target, "a.py")}}, "claude")
        self.assertFalse(ok)
        self.assertIn("locked", reason)
        ok, _ = policy.check({"tool_name": "Edit", "tool_input": {"file_path": os.path.join(self.ws, "b.py")}}, "claude")
        self.assertTrue(ok)
        st.release_locks("j_test")
        ok, _ = policy.check({"tool_name": "Edit", "tool_input": {"file_path": os.path.join(target, "a.py")}}, "claude")
        self.assertTrue(ok)


class PolicyTest(unittest.TestCase):
    def test_no_small_model_low_effort(self):
        pol = policy.DEFAULT_POLICY
        for level in policy.LEVELS:
            m = pol["gemini"][level]
            self.assertNotIn("hydrogen", m)
            self.assertFalse(m.endswith("-medium"))
        self.assertTrue(all(v in ("high", "max") for v in pol["opencode"]["variant"].values()))
        self.assertTrue(pol["agy-claude"]["light"].endswith("-high"))

    def test_resolve_fallback(self):
        pol = policy.DEFAULT_POLICY
        avail = {"gemini-4-neon-high", "gemini-4-neon-low"}
        self.assertEqual(policy.resolve_agy_model("gemini", "deep", pol, avail), "gemini-4-neon-high")
        self.assertEqual(policy.resolve_agy_model("gemini", "std", pol, avail), "gemini-4-neon-high")

    def test_blocked_free_models(self):
        pol = policy.DEFAULT_POLICY
        self.assertFalse(policy.opencode_allowed("opencode/big-pickle", pol))
        self.assertFalse(policy.opencode_allowed("opencode/nemotron-3.5-lightning-free", pol))
        self.assertTrue(policy.opencode_allowed("opencode/deepseek-v4.1-flash-free", pol))
        self.assertFalse(policy.opencode_allowed("opencode/seaglass-alpha-free", pol))
        self.assertFalse(policy.opencode_allowed("opencode/some-new-stealth-free", pol))  # unlisted


class StoreTest(unittest.TestCase):
    def test_session_binding(self):
        st = Store()
        cwd = tempfile.mkdtemp()
        s = st.create_session("gemini", "claudeA", "review", cwd, "gemini-4-neon-high")
        self.assertEqual(st.find_session("gemini", "claudeA", "review", cwd, 12)["id"], s["id"])
        # Claude restarted (new session id): same cwd + label within idle window still binds
        self.assertEqual(st.find_session("gemini", "claudeB", "review", cwd, 12)["id"], s["id"])
        self.assertIsNone(st.find_session("gemini", "claudeB", "other", cwd, 12))
        self.assertIsNone(st.find_session("opencode", "claudeA", "review", cwd, 12))

    def test_scorecard(self):
        st = Store()
        s = st.create_session("opencode", "c", "t", tempfile.mkdtemp(), "m")
        # (outcome, avoided, cost): ok saves 9000, fixed saves 5000*0.5-1000=1500, redo wastes 1000
        for outcome, avoided, cost in (("ok", 10000, 1000), ("fixed", 5000, 1000), ("redo", 8000, 1000)):
            j = st.create_job(s["id"], "opencode", "ro", "std", "m", "p", "test")
            st.update_job(j, status="done", outcome=outcome, avoided=avoided, claude_cost=cost)
        row = [r for r in st.scorecard() if r["peer"] == "opencode" and r["model"] == "m"][0]
        self.assertEqual((row["rated"], row["ok"], row["fixed"], row["redo"]), (3, 1, 1, 1))
        self.assertEqual(row["net_total"], 9000 + 1500 - 1000)
        self.assertEqual(row["net_positive"], 2)
        j = st.create_job(s["id"], "opencode", "ro", "std", "m", "p", "test")
        st.update_job(j, status="done", avoided=50000, claude_cost=1000)  # unrated: not counted as a saving
        row = [r for r in st.scorecard() if r["peer"] == "opencode" and r["model"] == "m"][0]
        self.assertEqual((row["net_total"], row["net_unrated"]), (9500, 49000))
        j = st.create_job(s["id"], "opencode", "ro", "std", "m", "p", "test")
        st.update_job(j, status="error", avoided=0, claude_cost=700)  # failed delegation: pure loss
        row = [r for r in st.scorecard() if r["peer"] == "opencode" and r["model"] == "m"][0]
        self.assertEqual((row["net_total"], row["errors"], row["rated"]), (8800, 1, 4))
        by = {r["session_id"]: r for r in st.savings_by_session()}
        self.assertEqual((by[s["id"]]["net_total"], by[s["id"]]["claude_session"]), (8800, "c"))
        self.assertEqual(st.scorecard(since=time.time() + 60), [])
        self.assertEqual(st.savings_by_session(until=1), [])


class SavingsTest(unittest.TestCase):
    def test_estimate(self):
        from polycrew import savings
        prompt = "x" * 700  # ~200 tokens -> cost 200*5 + reply + 400
        e = savings.estimate(prompt, "y" * 350, ctx_start=18000, ctx_end=48300)
        self.assertEqual(e["claude_cost"], 200 * 5 + 100 + 400)
        self.assertEqual(e["avoided"], 48300 - 18000 - 200 - 100)
        self.assertGreater(e["net"], 0)
        tiny = savings.estimate("fix typo in README line 3", "done", ctx_start=18000, ctx_end=18100)
        self.assertLess(tiny["net"], 0)  # small task: delegating costs more than it saves
        self.assertEqual(savings.effective_net(10000, 1000, "redo"), -1000)
        self.assertEqual(savings.effective_net(10000, 1000, "fixed"), 4000)
        self.assertEqual(savings.effective_net(10000, 1000, None, "error"), -1000)
        hdr = savings.estimate("H" * 3500 + "p" * 350, "", 0, 50000, written="p" * 350)
        self.assertEqual(hdr["claude_cost"], 100 * 5 + 400)  # polycrew's own header is not Claude's output

    def test_baseline_only_moves_down(self):
        from polycrew import savings
        st = Store()
        start = savings.baseline(st, "gemini")
        savings.learn_baseline(st, "gemini", start + 5000)
        self.assertEqual(savings.baseline(st, "gemini"), start)
        savings.learn_baseline(st, "gemini", start - 2000)
        self.assertEqual(savings.baseline(st, "gemini"), start - 2000)


class OpenCodeRulesTest(unittest.TestCase):
    def test_readonly_rules_deny_edit(self):
        rules = opencode.permission_rules("ro", "C:\\ws", None)
        self.assertEqual(rules[0], {"permission": "*", "pattern": "*", "action": "deny"})
        self.assertFalse(any(r["permission"] == "edit" and r["action"] == "allow" for r in rules))

    def test_rw_rules_scope(self):
        ws = tempfile.mkdtemp()
        os.makedirs(os.path.join(ws, "tests"))
        rules = opencode.permission_rules("rw", ws, ["tests"])
        pats = {r["pattern"] for r in rules if r["permission"] == "edit"}
        self.assertIn("tests", pats)
        self.assertIn("tests/**", pats)
        self.assertNotIn("*", pats)


class GateTest(unittest.TestCase):
    def _engine_with_quota(self, q):
        from polycrew.engine import Engine
        e = Engine.__new__(Engine)
        e.store = Store()
        e.store.kv_set("quota", q)
        return e

    def test_agy_claude_refused_below_half(self):
        from polycrew.engine import PolycrewError
        e = self._engine_with_quota({"claude": {"weekly": {"pct": 40.0}, "5h": {"pct": 90.0}},
                                     "gemini": {"weekly": {"pct": 90.0}, "5h": {"pct": 90.0}}})
        with self.assertRaises(PolycrewError):
            e._gate("agy-claude", policy.load_policy())
        e._gate("gemini", policy.load_policy())  # gemini still fine
        e._gate("opencode", policy.load_policy())

    def test_gemini_refused_when_5h_low(self):
        from polycrew.engine import PolycrewError
        e = self._engine_with_quota({"gemini": {"weekly": {"pct": 90.0}, "5h": {"pct": 3.0, "reset": "x"}}})
        with self.assertRaises(PolycrewError):
            e._gate("gemini", policy.load_policy())


class ByokResolveTest(unittest.TestCase):
    def _engine(self):
        from polycrew.engine import Engine
        e = Engine.__new__(Engine)
        e.store = Store()
        e.store.kv_set("opencode_models", {"opencode/deepseek-v4.1-flash-free": {"free": True, "variants": ["high", "max"]}})
        return e

    def test_deep_prefers_nim_with_key(self):
        os.environ["NVIDIA_API_KEY"] = "x"
        try:
            self.assertEqual(self._engine()._resolve("opencode", "deep", policy.load_policy()),
                             ("nvidia/moonshotai/kimi-k3.1-pro", ""))
            self.assertEqual(self._engine()._resolve("opencode", "std", policy.load_policy())[0],
                             "opencode/deepseek-v4.1-flash-free")
        finally:
            os.environ.pop("NVIDIA_API_KEY", None)

    def test_deep_falls_back_without_key(self):
        from unittest import mock
        with mock.patch("polycrew.engine.user_env", return_value=""):
            self.assertEqual(self._engine()._resolve("opencode", "deep", policy.load_policy()),
                             ("opencode/deepseek-v4.1-flash-free", "max"))


class ParserTest(unittest.TestCase):
    def test_quota_parse(self):
        sample = ("Gemini Models\tWeekly Limit Remaining\t99%\t2026-12-01T06:13:20Z\n"
                  "Gemini Models\tFive Hour Limit Remaining\t42%\t2026-11-24T17:02:33Z\n"
                  "Claude and GPT models\tWeekly Limit Remaining\t100%\t2026-12-01T12:10:50Z\n")
        import subprocess
        orig = subprocess.run
        subprocess.run = lambda *a, **k: type("R", (), {"stdout": sample})()
        try:
            with mock.patch("polycrew.acp.shutil.which", return_value="agy"):  # CI machines have no agy installed
                q = acp.read_quota()
        finally:
            subprocess.run = orig
        self.assertEqual(q["gemini"]["5h"]["pct"], 42.0)
        self.assertEqual(q["claude"]["weekly"]["pct"], 100.0)


class StaleShortcutTest(unittest.TestCase):
    def test_old_launcher_detected_in_ascii_and_utf16(self):
        from polycrew import shortcut
        d = pathlib.Path(tempfile.mkdtemp())
        old_a, old_w, new = d / "a", d / "w", d / "n"
        old_a.write_bytes(b'#!/bin/sh' + bytes([10]) + b'exec python "/x/relay_entry.py" dashboard')
        old_w.write_bytes(bytes([0, 1, 2]) + '"C:/x/relay_entry.py" dashboard'.encode("utf-16-le"))  # .lnk StringData
        new.write_bytes('"C:/x/polycrew_entry.py" dashboard'.encode("utf-16-le"))
        self.assertTrue(shortcut._mentions_old(old_a))
        self.assertTrue(shortcut._mentions_old(old_w))
        self.assertFalse(shortcut._mentions_old(new))
        self.assertFalse(shortcut._mentions_old(d / "missing"))

    def test_repair_is_a_no_op_without_stale_icons(self):
        from polycrew import shortcut
        with mock.patch.object(shortcut, "_mentions_old", return_value=False), \
                mock.patch.object(shortcut, "shortcut") as sc, mock.patch.object(shortcut, "_posix_shortcut") as ps, \
                mock.patch.dict(os.environ, {"XDG_DATA_HOME": tempfile.mkdtemp()}):
            self.assertFalse(shortcut.repair_stale())
        sc.assert_not_called()
        ps.assert_not_called()


if __name__ == "__main__":
    unittest.main()
