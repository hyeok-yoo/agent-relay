"""Regression tests for Claude Code as a peer and lead-specific routing surfaces."""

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

from polycrew import claude_peer, installer, mcp, policy, util  # noqa: E402
from polycrew.engine import Engine, PolycrewError  # noqa: E402

FAKE_CLAUDE = "/fake/claude"


def line(**kw):
    return json.dumps(kw).encode("utf-8") + b"\n"


class QuietWatch:
    def touch(self):
        pass

    def expired(self):
        return False


class ClaudeCommandTest(unittest.TestCase):
    def _cmd(self, mode, effort="", remote_id=None):
        with mock.patch("polycrew.claude_peer.shutil.which", return_value=FAKE_CLAUDE):
            return claude_peer.command("opus", effort, mode, remote_id)

    def test_ro_tools_and_permission_mode(self):
        cmd = self._cmd("ro")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "Read,Grep,Glob")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "dontAsk")

    def test_rw_tools_and_permission_mode(self):
        cmd = self._cmd("rw")
        tools = cmd[cmd.index("--tools") + 1].split(",")
        self.assertIn("Edit", tools)
        self.assertIn("Write", tools)
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1], "acceptEdits")

    def test_hardening_flags_always_present(self):
        for mode in ("ro", "rw"):
            cmd = self._cmd(mode)
            self.assertEqual(cmd[0], FAKE_CLAUDE)
            self.assertIn("--strict-mcp-config", cmd)
            i = cmd.index("--setting-sources")
            self.assertEqual(cmd[i + 1], "")
            self.assertIn("--settings", cmd)

    def test_resume_and_effort_are_optional(self):
        base = self._cmd("ro")
        self.assertNotIn("--resume", base)
        self.assertNotIn("--effort", base)
        with_id = self._cmd("ro", remote_id="S1")
        self.assertEqual(with_id[with_id.index("--resume") + 1], "S1")
        with_effort = self._cmd("ro", effort="high")
        self.assertEqual(with_effort[with_effort.index("--effort") + 1], "high")
        both = self._cmd("rw", effort="xhigh", remote_id="S1")
        self.assertEqual((both[-2], both[-1]), ("--resume", "S1"))
        self.assertIn("--effort", both)


class GuardSettingsTest(unittest.TestCase):
    def test_hook_is_unconditional_and_never_uses_pythonw(self):
        d = pathlib.Path(tempfile.mkdtemp(prefix="polycrew-py-"))
        pyw, py = d / "pythonw.exe", d / "python.exe"
        pyw.write_bytes(b"")
        py.write_bytes(b"")
        with mock.patch.object(sys, "executable", str(pyw)):
            self.assertEqual(util.console_python(), str(py))
            guard = json.loads(claude_peer.guard_settings())
        pre = guard["hooks"]["PreToolUse"]
        self.assertEqual(len(pre), 1)
        self.assertEqual(pre[0]["matcher"], ".*")
        hooks = pre[0]["hooks"]
        self.assertEqual(len(hooks), 1)
        self.assertEqual(hooks[0]["type"], "command")
        cmd = hooks[0]["command"]
        self.assertIn("guard --agent claude", cmd)
        self.assertFalse(cmd.startswith("[ "))
        self.assertNotIn("pythonw.exe", cmd)
        self.assertTrue(cmd.startswith('"' + str(py).replace("\\", "/") + '"'))


class ClaudeBackendTest(unittest.TestCase):
    def _run(self, lines, returncode=0):
        events = []
        proc = mock.MagicMock()
        proc.stdin = mock.MagicMock()
        proc.stdout = io.BytesIO(b"".join(lines))
        proc.returncode = returncode
        with mock.patch("polycrew.claude_peer.shutil.which", return_value=FAKE_CLAUDE), \
             mock.patch("polycrew.claude_peer.subprocess.Popen", return_value=proc) as popen:
            out = claude_peer.ClaudeBackend().run(
                None, tempfile.mkdtemp(), "opus", "high", "do it", QuietWatch(), "rw", [], "touch.log",
                on_event=lambda kind, data: events.append((kind, data)))
        return out, events, popen

    def test_stream_json_result_usage_tools_and_events(self):
        lines = [
            line(type="system", subtype="init", session_id="S1"),
            line(type="assistant", message={"content": [
                {"type": "thinking", "thinking": "plan"},
                {"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": "x"}},
                {"type": "text", "text": "hi"}],
                "usage": {"input_tokens": 1, "cache_read_input_tokens": 100}}),
            line(type="user", message={"content": [
                {"type": "tool_result", "tool_use_id": "t1", "is_error": False, "content": "ok"}]}),
            line(type="result", is_error=False, result="done", session_id="S1", usage={}),
        ]
        out, events, popen = self._run(lines)
        self.assertTrue(popen.called)
        self.assertEqual(out["text"], "done")
        self.assertEqual(out["remote_id"], "S1")
        self.assertEqual(out["context_used"], 101)
        tool = out["tools"][0]
        self.assertEqual(tool["kind"], "edit")
        self.assertEqual(tool["status"], "completed")
        self.assertEqual(tool["path"], "x")
        kinds = [kind for kind, _ in events]
        for kind in ("thought", "tool", "text"):
            self.assertIn(kind, kinds)
        self.assertEqual([(kind, data.get("status")) for kind, data in events if kind == "tool"],
                         [("tool", "pending"), ("tool", "completed")])

    def test_is_error_result_raises(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run([line(type="result", is_error=True, result="boom")])
        self.assertIn("boom", str(ctx.exception))

    def test_missing_result_raises(self):
        with self.assertRaises(RuntimeError) as ctx:
            self._run([line(type="system", session_id="S1")], returncode=7)
        self.assertIn("no result", str(ctx.exception))


class McpLeadSurfaceTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch("polycrew.mcp.peer_installed", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def test_uninstalled_peers_are_not_offered(self):
        pol = policy.load_policy()
        only_oc = lambda peer: peer == "opencode"  # noqa: E731
        with mock.patch("polycrew.mcp.peer_installed", side_effect=only_oc):
            self.assertEqual(mcp.offered(pol, "claude"), ["opencode"])
            self.assertEqual(mcp.offered(pol, "antigravity"), ["opencode"])
        with mock.patch("polycrew.mcp.peer_installed", return_value=False), \
                mock.patch("polycrew.mcp.load_policy", return_value=policy.DEFAULT_POLICY):
            self.assertEqual(mcp.offered(pol, "claude"), [])
            self.assertIsNone(mcp.ask_tool())  # no peer here: crew_ask is left out of tools/list

    def test_empty_enabled_list_means_none(self):
        pol = dict(policy.load_policy(), peers={"enabled": []})
        self.assertEqual(mcp.offered(pol, "claude"), [])

    def test_offered_respects_lead_and_peers_enabled(self):
        pol = policy.load_policy()
        claude = mcp.offered(pol, "claude")
        agy = mcp.offered(pol, "antigravity")
        self.assertNotIn("claude", claude)
        self.assertIn("gemini", claude)
        self.assertNotIn("gemini", agy)
        self.assertIn("claude", agy)
        limited = dict(pol, peers={"enabled": ["opencode"]})
        self.assertEqual(mcp.offered(limited, "claude"), ["opencode"])

    def test_peer_lines_follow_lead(self):
        pol = policy.load_policy()
        c = mcp.peer_lines(pol, "claude")
        a = mcp.peer_lines(pol, "antigravity")
        self.assertNotIn("peer=claude", c)
        self.assertIn("peer=gemini", c)
        self.assertNotIn("peer=gemini", a)
        self.assertIn("peer=claude", a)

    def test_ask_tool_enum_follows_lead(self):
        old = mcp.LEAD
        try:
            with mock.patch("polycrew.mcp.load_policy", return_value=policy.DEFAULT_POLICY):
                mcp.LEAD = "claude"
                enum_c = mcp.ask_tool()["inputSchema"]["properties"]["peer"]["enum"]
                mcp.LEAD = "antigravity"
                enum_a = mcp.ask_tool()["inputSchema"]["properties"]["peer"]["enum"]
            self.assertNotIn("claude", enum_c)
            self.assertIn("gemini", enum_c)
            self.assertNotIn("gemini", enum_a)
            self.assertIn("claude", enum_a)
        finally:
            mcp.LEAD = old


class EngineLeadTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch("polycrew.engine.peer_installed", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.ws = tempfile.mkdtemp()
        self.engine = Engine()
        self.patches = [
            mock.patch("polycrew.engine.load_policy", return_value=policy.DEFAULT_POLICY),
            mock.patch.object(Engine, "_gate", return_value=None),
            mock.patch.object(Engine, "_resolve", return_value=("opus", "high")),
            mock.patch("polycrew.engine.threading.Thread"),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(self._stop)

    def _stop(self):
        for p in reversed(self.patches):
            p.stop()

    def _submit(self, peer, lead):
        return self.engine.submit({"peer": peer, "lead": lead, "prompt": "review x", "cwd": self.ws})

    def test_self_delegation_rejected(self):
        with self.assertRaises(PolycrewError) as ctx:
            self._submit("claude", "claude")
        self.assertIn("itself", str(ctx.exception))

    def test_antigravity_own_peer_rejected(self):
        with self.assertRaises(PolycrewError):
            self._submit("gemini", "antigravity")

    def test_uninstalled_peer_rejected_before_a_job_starts(self):
        with mock.patch("polycrew.engine.peer_installed", return_value=False):
            with self.assertRaises(PolycrewError) as ctx:
                self._submit("opencode", "claude")
        self.assertIn("not installed", str(ctx.exception))

    def test_unknown_lead_rejected(self):
        with self.assertRaises(PolycrewError) as ctx:
            self._submit("opencode", "unknown")
        self.assertIn("lead", str(ctx.exception))

    def test_claude_peer_available_to_antigravity_lead(self):
        out = self._submit("claude", "antigravity")
        self.assertEqual((out["peer"], out["model"]), ("claude", "opus#high"))  # model#effort


class ResolveClaudeTest(unittest.TestCase):
    def test_level_maps_to_model_and_effort(self):
        e = Engine.__new__(Engine)
        pol = policy.load_policy()
        for level in policy.LEVELS:
            self.assertEqual(e._resolve("claude", level, pol),
                             (pol["claude"][level], pol["claude"]["effort"][level]))

    def test_missing_level_falls_back_to_std(self):
        e = Engine.__new__(Engine)
        self.assertEqual(e._resolve("claude", "deep", {"claude": {"std": "opus", "effort": {"std": "high"}}}),
                         ("opus", "high"))


class InstallerTest(unittest.TestCase):
    def test_mcp_entry_ends_with_lead(self):
        self.assertEqual(installer._mcp_entry("antigravity")["args"][-3:], ["mcp", "--lead", "antigravity"])
        self.assertEqual(installer._mcp_entry()["args"][-3:], ["mcp", "--lead", "claude"])

    def test_install_writes_agy_brief_hook(self):
        d = pathlib.Path(tempfile.mkdtemp(prefix="polycrew-install-"))
        cj, cs, mp, hp = (d / "claude.json", d / "claude_settings.json", d / "mcp_config.json", d / "hooks.json")
        with mock.patch.object(installer, "claude_paths", return_value=(cj, cs)), \
             mock.patch.object(installer, "agy_paths", return_value=(mp, hp)):
            installer.install()
        hooks = json.dumps(json.loads(hp.read_text(encoding="utf-8")))
        self.assertIn("brief --lead antigravity", hooks)
        self.assertIn("guard --agent agy", hooks)
        conf = json.loads(mp.read_text(encoding="utf-8"))
        self.assertEqual(conf["mcpServers"]["polycrew"]["args"][-3:], ["mcp", "--lead", "antigravity"])


if __name__ == "__main__":
    unittest.main()
