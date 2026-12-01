"""Regressions for security-audit run 1 (stage 1-4 diff). Fingerprints in the comments."""

import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import policy, settings, util  # noqa: E402

HOME = os.path.expanduser("~")


def claude(tool, cwd, **inp):
    return {"tool_name": tool, "tool_input": inp, "cwd": cwd}


def agy(tool, **args):
    return {"toolCall": {"name": tool, "args": args}}


class PeerGuardAuditTest(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp()
        util.write_json(util.policy_path(), {})
        self.env = mock.patch.dict(os.environ, {"POLYCREW_ACTIVE": "1", "POLYCREW_MODE": "ro"})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    # polycrew/util.py:norm_path+is_within:noncanonical-protected-path-compare
    @unittest.skipUnless(os.name == "nt", "Win32 namespace prefixes")
    def test_namespace_prefix_does_not_hide_a_protected_path(self):
        target = "\\\\?\\" + os.path.join(HOME, ".ssh", "id_ed25519")
        ok, why = policy.check(claude("Read", self.ws, file_path=target), "claude")
        self.assertFalse(ok)
        self.assertIn("protected", why)
        ok, _ = policy.check(claude("Grep", self.ws, path="\\\\?\\" + HOME, pattern="x"), "claude")
        self.assertFalse(ok)

    def test_strip_ns_forms(self):
        self.assertEqual(util.strip_ns("\\\\?\\C:\\a\\b"), "C:\\a\\b")
        self.assertEqual(util.strip_ns("\\\\.\\C:\\a"), "C:\\a")
        self.assertEqual(util.strip_ns("\\\\?\\UNC\\host\\share\\x"), "\\\\host\\share\\x")
        self.assertEqual(util.strip_ns("C:\\a"), "C:\\a")

    @unittest.skipUnless(sys.platform == "darwin", "case-insensitive APFS")
    def test_case_variant_is_still_protected_on_macos(self):
        ok, _ = policy.check(claude("Read", self.ws, file_path=os.path.join(HOME, ".SSH", "id")), "claude")
        self.assertFalse(ok)

    # polycrew/policy.py:decide_delegated:unc-path-realpath-deref
    def test_network_paths_refused_before_resolving(self):
        with mock.patch("polycrew.util.os.path.realpath", side_effect=AssertionError("resolved a network path")):
            # backslash forms are network paths only on Windows; on POSIX they are plain file names
            forms = ("\\\\attacker\\share\\x", "//attacker/share/x", "\\\\?\\UNC\\attacker\\s\\x") if os.name == "nt" \
                else ("//attacker/share/x",)
            for p in forms:
                with self.subTest(p=p):
                    ok, why = policy.check(claude("Read", self.ws, file_path=p), "claude")
                    self.assertFalse(ok)
                    self.assertIn("network", why)
            unc = "\\\\attacker\\s" if os.name == "nt" else "//attacker/s"
            ok, _ = policy.check(claude("Grep", self.ws, path=unc, pattern="x"), "claude")
            self.assertFalse(ok)
            ok, _ = policy.check(agy("view_file", AbsolutePath=unc + "/x"), "agy")
            self.assertFalse(ok)

    # polycrew/policy.py:DEFAULT_POLICY.security.protected_paths:static-list-omits-polycrew-known-secrets
    def test_relay_known_locations_are_protected(self):
        notes = tempfile.mkdtemp()
        target = os.path.join(tempfile.mkdtemp(), "AGENTS.md")
        cfg = tempfile.mkdtemp()
        util.write_json(util.policy_path(), {"sharing": {"memory_dir": notes, "paths": {"opencode": target}}})
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": cfg}):
            for p in (os.path.join(HOME, ".claude.json"), os.path.join(notes, "n.md"), target, os.path.join(cfg, "x.json")):
                with self.subTest(p=p):
                    ok, _ = policy.check(claude("Read", self.ws, file_path=p), "claude")
                    self.assertFalse(ok)
                    ok, _ = policy.check(agy("view_file", AbsolutePath=p), "agy")
                    self.assertFalse(ok)

    # polycrew/policy.py:check:search-root-check-claude-only
    def test_agy_search_rooted_above_protected_folders_is_refused(self):
        for args in ({"SearchPath": HOME, "Query": "x"}, {"SearchDirectory": HOME, "Pattern": "*"}):
            with self.subTest(args=args):
                ok, why = policy.check(agy("grep_search", **args), "agy")
                self.assertFalse(ok)
        ok, _ = policy.check(agy("grep_search", SearchPath=self.ws, Query="x"), "agy")
        self.assertTrue(ok)

    def test_project_reads_still_allowed(self):
        f = os.path.join(self.ws, "a.py")
        ok, _ = policy.check(claude("Read", self.ws, file_path=f), "claude")
        self.assertTrue(ok)
        ok, _ = policy.check(agy("view_file", AbsolutePath=f), "agy")
        self.assertTrue(ok)


class AuditSettingsAndMiscTest(unittest.TestCase):
    def test_peers_cannot_call_any_mcp_tool(self):  # polycrew/mcp.py:call_tool:polycrew-active-env-agy-global-mcp
        with mock.patch.dict(os.environ, {"POLYCREW_ACTIVE": "1"}):
            for name, agent in (("call_mcp_tool", "agy"), ("mcp__polycrew__crew_memory", "claude")):
                ok, _ = policy.check({"toolCall": {"name": name, "args": {}}} if agent == "agy" else
                                     {"tool_name": name, "tool_input": {}}, agent)
                self.assertFalse(ok)

    def test_secret_and_argv_settings(self):  # byok / claude model findings
        with self.assertRaises(settings.SettingError):
            settings.set_value("opencode.byok_providers", ["openai"], by="agent")
        with self.assertRaises(settings.SettingError):
            settings.set_value("claude.std", "opus&calc")
        from polycrew import claude_peer
        with self.assertRaises(RuntimeError):
            claude_peer.command("opus&calc", "high", "ro", None)

    def test_brief_without_project_lists_nothing(self):  # cwd-none-unscoped
        from polycrew import history
        self.assertNotIn("Recent", history.brief_text("claude", None))

    def test_near_miss_only_markers_refused(self):  # only-marker-parser-disagreement
        from polycrew import sync
        for bad in ("<!-- only : claude -->\nx\n<!-- /only -->\n", "<!-- only: claude -->\nx\n<!-- /only: claude -->\n"):
            with self.assertRaises(sync.SyncError):
                sync.validate(bad)
