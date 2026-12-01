"""Regressions for the shared-memory / history review findings."""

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

from polycrew import history, memory, settings, util  # noqa: E402

SECRET = "sk-" + "a" * 24


class MemoryGuardTest(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        util.write_json(util.policy_path(), {"sharing": {"memory": True, "memory_dir": str(self.dir), "history": True}})

    def put(self, name, text):
        (self.dir / f"{name}.md").write_text(text, encoding="utf-8")

    def test_block_list_agents_are_understood(self):
        self.put("n", "---\nname: n\nagents:\n  - antigravity\n---\nbody\n")
        self.assertEqual([e["name"] for e in memory.entries("claude")], [])
        self.assertEqual([e["name"] for e in memory.entries("antigravity")], ["n"])

    def test_scalar_agents_are_exact_names(self):
        self.put("n", "---\nagents: not-claude\n---\nbody\n")
        self.assertEqual(memory.entries("claude"), [])

    def test_agents_param_must_be_a_list_of_leads(self):
        for bad in ("claude", ["gpt"], [1]):
            with self.subTest(bad=bad), self.assertRaises(memory.MemoryError_):
                memory.write("x", "b", "claude", agents=bad)

    def test_hidden_note_is_not_revealed_by_write_or_delete_errors(self):
        self.put("h", "---\nagents: [antigravity]\n---\nbody\n")
        for call in (lambda: memory.write("h", "b", "claude"), lambda: memory.delete("h", "claude", "x")):
            with self.assertRaises(memory.MemoryError_) as cm:
                call()
            self.assertIn("no note", str(cm.exception))

    def test_reserved_and_index_names_refused(self):
        for bad in ("CON", "nul", "com1", "LPT9", "MEMORY", "memory.md"):
            with self.subTest(bad=bad), self.assertRaises(memory.MemoryError_):
                memory.write(bad, "b", "claude")

    @unittest.skipIf(os.name == "nt", "symlinks need admin rights on Windows")
    def test_symlinks_are_not_followed(self):
        outside = pathlib.Path(tempfile.mkdtemp()) / "x.md"
        outside.write_text("secret plan", encoding="utf-8")
        (self.dir / "link.md").symlink_to(outside)
        self.assertEqual(memory.entries("claude"), [])
        with self.assertRaises(memory.MemoryError_):
            memory.read("link", "claude")

    def test_reads_are_redacted(self):
        self.put("k", f"token is {SECRET}\n")
        self.assertNotIn(SECRET, memory.read("k", "claude")["body"])
        self.assertNotIn(SECRET, json.dumps(memory.search("token", "claude")))

    def test_description_is_one_line_and_cannot_inject_keys(self):
        memory.write("d", "body", "claude", description="first\nagents: [antigravity]\n---")
        meta, _ = memory.parse((self.dir / "d.md").read_text(encoding="utf-8"))
        self.assertIsNone(memory._agents(meta))
        self.assertNotIn("\n", meta["description"])

    def test_leading_rule_is_not_frontmatter(self):
        self.put("r", "---\nsome intro text here\n---\nmore\n")
        meta, body = memory.parse((self.dir / "r.md").read_text(encoding="utf-8"))
        self.assertEqual(meta, {})
        self.assertIn("some intro text here", body)

    def test_update_keeps_nested_unmanaged_keys_and_drops_old_managed_ones(self):
        self.put("m", "---\nname: m\ndescription: old\nmetadata:\n  type: user\n---\nbody\n")
        sha = memory.read("m", "claude")["sha"]
        memory.write("m", "new body", "claude", description="new", sha=sha)
        text = (self.dir / "m.md").read_text(encoding="utf-8")
        self.assertIn("metadata:\n  type: user", text)
        self.assertEqual(text.count("description:"), 1)
        self.assertIn("description: new", text)

    def test_non_utf8_note_does_not_break_the_index(self):
        (self.dir / "cp.md").write_bytes("한글 메모".encode("cp949"))
        self.assertEqual(len(memory.entries("claude")), 1)

    def test_peers_cannot_write(self):
        with mock.patch.dict(os.environ, {"POLYCREW_ACTIVE": "1"}), self.assertRaises(memory.MemoryError_):
            memory.write("p", "b", "claude")


class SettingsConsentTest(unittest.TestCase):
    def test_agents_cannot_change_sharing_or_security(self):
        for key, val in (("sharing.memory", True), ("sharing.history", True), ("security.peer_env", "AWS_SECRET")):
            with self.subTest(key=key), self.assertRaises(settings.SettingError):
                settings.set_value(key, val, by="agent")

    def test_user_can_and_memory_dir_can_be_reset_to_empty(self):
        settings.set_value("sharing.memory_dir", "~/notes")
        settings.reset("sharing.memory_dir")
        self.assertEqual((settings.load_policy().get("sharing") or {}).get("memory_dir"), "")


class HistoryScopeTest(unittest.TestCase):
    def test_parent_folder_only_counts_when_it_is_a_repo(self):
        parent = tempfile.mkdtemp()
        proj = os.path.join(parent, "proj")
        os.makedirs(proj)
        self.assertTrue(history._same_project(os.path.join(proj, "sub"), proj))
        self.assertFalse(history._same_project(parent, proj))
        os.makedirs(os.path.join(parent, ".git"))
        self.assertTrue(history._same_project(parent, proj))

    def test_titles_are_redacted(self):
        self.assertNotIn(SECRET, history._short(f"use {SECRET} please"))

    def test_short_ids_refused(self):
        with self.assertRaises(ValueError):
            history.read("claude", "abcd")


class UriTest(unittest.TestCase):
    def test_windows_unc_and_posix_uris(self):
        self.assertEqual(util.uri_to_path("file:///C:/a%20b"), "C:/a b")
        self.assertEqual(util.uri_to_path("file://C:/a"), "C:/a")
        self.assertEqual(util.uri_to_path("file://srv/share/x"), "//srv/share/x")
        self.assertEqual(util.uri_to_path("file:///home/u"), "/home/u")


if __name__ == "__main__":
    unittest.main()
