"""Tests for shared instruction rendering and syncing."""

import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import sync, util  # noqa: E402

SRC = (
    "Shared intro line.\n"
    "<!-- only: claude -->\n"
    "Claude-only guidance.\n"
    "<!-- /only -->\n"
    "Common middle line.\n"
    "<!-- only: antigravity, opencode -->\n"
    "Other agents guidance.\n"
    "<!-- /only -->\n"
    "Shared outro line.\n"
)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.home = pathlib.Path(os.environ["POLYCREW_HOME"])
        self.paths = {
            "claude": self.tmp / "claude" / "CLAUDE.md",
            "antigravity": self.tmp / "agy" / "rules.md",
            "opencode": self.tmp / "oc" / "AGENTS.md",
        }
        self.write_policy(instructions=True, targets=list(sync.AGENTS))
        shutil.rmtree(self.home / "shared", ignore_errors=True)

    def write_policy(self, instructions=True, targets=None):
        if targets is None:
            targets = list(sync.AGENTS)
        util.write_json(self.home / "policy.json", {"sharing": {
            "instructions": instructions,
            "instruction_targets": targets,
            "paths": {a: str(p) for a, p in self.paths.items()},
        }})

    def write_source(self, text):
        p = sync.source_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def append(self, path, text):
        with path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(text)

    def test_render_only_blocks_and_frontmatter(self):
        src = "Intro.\n<!-- only: claude -->X<!-- /only -->\nEnd.\n"
        claude = sync.render(src, "claude")
        self.assertIn("X", claude)
        self.assertIn("<!-- only: claude -->X<!-- /only -->", claude)
        self.assertNotIn("polycrew:hidden", claude)

        oc = sync.render(src, "opencode")
        self.assertRegex(oc, r"<!-- polycrew:hidden 0 .*-->")
        self.assertNotIn("<!-- only: claude -->X<!-- /only -->", oc)

        agy = sync.render(src, "antigravity")
        self.assertTrue(agy.startswith("---\ntrigger: always_on\n---"))

    def test_unrender_roundtrip_all_agents(self):
        for agent in sync.AGENTS:
            with self.subTest(agent=agent):
                self.assertEqual(sync.unrender(sync.render(SRC, agent), SRC, agent), SRC)

    def test_unrender_appends_hidden_block_when_placeholder_deleted(self):
        rendered = sync.render(SRC, "opencode")
        placeholder = re.search(r"<!-- polycrew:hidden 0 .*?-->\n", rendered).group(0)
        edited = rendered.replace(placeholder, "")
        out = sync.unrender(edited, SRC, "opencode")
        self.assertIn("<!-- only: claude -->", out)
        self.assertIn("Claude-only guidance.", out)
        self.assertIn("Other agents guidance.", out)

    def test_init_from_claude_and_force(self):
        self.paths["claude"].parent.mkdir(parents=True, exist_ok=True)
        self.paths["claude"].write_text("Existing Claude instructions.\n", encoding="utf-8")
        res = sync.init(from_agent="claude")
        self.assertTrue(res["ok"])
        self.assertEqual(res["from"], "claude")
        self.assertTrue(sync.source_path().exists())
        self.assertIn("Existing Claude instructions.", sync.source_path().read_text(encoding="utf-8"))
        with self.assertRaises(sync.SyncError):
            sync.init(from_agent="claude")
        self.assertTrue(sync.init(from_agent="claude", force=True)["ok"])

    def test_first_sync_writes_all_targets_and_backs_up_unmanaged(self):
        self.write_source(SRC)
        sync._save_state({"targets": {}, "adopt_all": True})  # what init() leaves behind
        self.paths["opencode"].parent.mkdir(parents=True, exist_ok=True)
        self.paths["opencode"].write_text("Pre-existing OpenCode file.\n", encoding="utf-8")

        res = sync.sync()
        self.assertTrue(res["ok"])
        for agent in sync.AGENTS:
            self.assertTrue(self.paths[agent].exists(), agent)
            self.assertIn("Shared intro line.", self.paths[agent].read_text(encoding="utf-8"))

        self.assertEqual(list(self.paths["opencode"].parent.glob("*.polycrew-*")), [])  # nothing left next to it
        baks = list((sync.shared_dir() / "backups").glob("*-opencode.md"))
        self.assertEqual(len(baks), 1)
        self.assertIn("Pre-existing OpenCode file.", baks[0].read_text(encoding="utf-8"))

    def test_edit_antigravity_propagates_from_target(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])

        line = "Added by Antigravity.\n"
        self.append(self.paths["antigravity"], line)
        res = sync.sync()
        self.assertTrue(res["ok"])
        self.assertEqual(res["from"], "antigravity")

        src_after = sync.source_path().read_text(encoding="utf-8")
        self.assertIn(line.strip(), src_after)
        self.assertIn("<!-- only: claude -->", src_after)
        self.assertIn("Claude-only guidance.", src_after)
        for agent in ("claude", "opencode"):
            self.assertIn(line.strip(), self.paths[agent].read_text(encoding="utf-8"))

    def test_edit_source_propagates_to_all_targets(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])

        line = "Added to the source.\n"
        self.append(sync.source_path(), line)
        res = sync.sync()
        self.assertTrue(res["ok"])
        self.assertEqual(res["from"], "source")
        for agent in sync.AGENTS:
            self.assertIn(line.strip(), self.paths[agent].read_text(encoding="utf-8"))

    def test_conflict_then_resolve_with_use(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])

        before_src = sync.source_path().read_text(encoding="utf-8")
        self.append(self.paths["claude"], "Claude edit.\n")
        self.append(self.paths["opencode"], "OpenCode edit.\n")
        edited = {a: self.paths[a].read_text(encoding="utf-8") for a in sync.AGENTS}

        res = sync.sync()
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflict"], ["claude", "opencode"])
        self.assertEqual(sync.source_path().read_text(encoding="utf-8"), before_src)
        for agent in sync.AGENTS:
            self.assertEqual(self.paths[agent].read_text(encoding="utf-8"), edited[agent])

        res2 = sync.sync(use="claude")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["from"], "claude")
        oc = self.paths["opencode"].read_text(encoding="utf-8")
        self.assertIn("Claude edit.", oc)
        self.assertNotIn("OpenCode edit.", oc)

    def test_disabled_sharing_writes_nothing(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])
        before_src = sync.source_path().read_text(encoding="utf-8")
        before = {a: self.paths[a].read_text(encoding="utf-8") for a in sync.AGENTS}

        self.write_policy(instructions=False)
        res = sync.sync()
        self.assertTrue(res["ok"])
        self.assertFalse(res["enabled"])
        self.assertEqual(res["changed"], [])
        self.assertEqual(sync.source_path().read_text(encoding="utf-8"), before_src)
        for agent in sync.AGENTS:
            self.assertEqual(self.paths[agent].read_text(encoding="utf-8"), before[agent])

    def test_status_states(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])
        states = {row["agent"]: row["state"] for row in sync.status()["targets"]}
        for agent in sync.AGENTS:
            self.assertEqual(states[agent], "in-sync", agent)

        self.append(self.paths["antigravity"], "Fresh edit.\n")
        states = {row["agent"]: row["state"] for row in sync.status()["targets"]}
        self.assertEqual(states["antigravity"], "edited")

        self.write_policy(targets=["claude", "antigravity"])
        states = {row["agent"]: row["state"] for row in sync.status()["targets"]}
        self.assertEqual(states["opencode"], "off")

    def test_crlf_and_bom_target_edit_is_noop(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])
        before_src = sync.source_path().read_text(encoding="utf-8")

        p = self.paths["opencode"]
        text = p.read_text(encoding="utf-8")
        p.write_text("\ufeff" + text.replace("\n", "\r\n"), encoding="utf-8", newline="")

        res = sync.sync()
        self.assertTrue(res["ok"])
        self.assertEqual(res["changed"], [])
        self.assertEqual(sync.source_path().read_text(encoding="utf-8"), before_src)

    # ---- regressions from the cross-model review

    def synced(self):
        self.write_source(SRC)
        self.assertTrue(sync.sync()["ok"])

    def test_editing_a_visible_only_block_does_not_resurrect_it(self):
        self.synced()
        p = self.paths["claude"]
        p.write_text(p.read_text(encoding="utf-8").replace("Claude-only guidance.", "Changed guidance."), encoding="utf-8")
        self.assertTrue(sync.sync()["ok"])
        src = sync.source_path().read_text(encoding="utf-8")
        self.assertIn("Changed guidance.", src)
        self.assertNotIn("Claude-only guidance.", src)
        self.assertIn("Other agents guidance.", src)

    def test_use_resolves_against_the_render_base_not_the_edited_source(self):
        self.synced()
        # source drops the claude block (shifts block indexes) while claude's file is edited too
        self.write_source(SRC.replace("<!-- only: claude -->\nClaude-only guidance.\n<!-- /only -->\n", ""))
        self.append(self.paths["claude"], "Claude edit.\n")
        self.assertFalse(sync.sync()["ok"])
        self.assertTrue(sync.sync(use="claude")["ok"])
        src = sync.source_path().read_text(encoding="utf-8")
        self.assertIn("Other agents guidance.", src)  # the hidden block survived the index shift
        self.assertIn("Claude edit.", src)

    def test_big_deletion_is_held_until_confirmed(self):
        self.synced()
        before = self.paths["opencode"].read_text(encoding="utf-8")
        self.paths["antigravity"].write_text("", encoding="utf-8")
        r = sync.sync()
        self.assertFalse(r["ok"])
        self.assertEqual(r["held"]["side"], "antigravity")
        self.assertEqual(self.paths["opencode"].read_text(encoding="utf-8"), before)
        self.assertTrue(sync.sync(use="antigravity")["ok"])

    def test_later_unmanaged_file_is_not_taken_over_without_adopt(self):
        self.write_policy(targets=["claude"])
        self.synced()
        self.paths["opencode"].parent.mkdir(parents=True, exist_ok=True)
        self.paths["opencode"].write_text("My own OpenCode rules.\n", encoding="utf-8")
        self.write_policy(targets=["claude", "opencode"])
        r = sync.sync()
        self.assertEqual([s["side"] for s in r["skipped"]], ["opencode"])
        self.assertEqual(self.paths["opencode"].read_text(encoding="utf-8"), "My own OpenCode rules.\n")
        self.assertTrue(sync.sync(adopt=["opencode"])["ok"])
        self.assertIn("Shared intro line.", self.paths["opencode"].read_text(encoding="utf-8"))

    def test_bad_blocks_are_refused(self):
        bad_sources = (
            "<!-- only: claude -->\nx\n",
            "<!-- only: claude -->\n<!-- only: opencode -->\n<!-- /only -->\n<!-- /only -->\n",
            "<!-- only: Claude, gpt -->\nx\n<!-- /only -->\n",
            "x\n<!-- /only -->\n",
        )
        for bad in bad_sources:
            with self.subTest(bad=bad), self.assertRaises(sync.SyncError):
                sync.validate(bad)
        sync.validate("<!-- only: Claude -->\nx\n<!-- /only -->\n")  # case-insensitive names are fine

    def test_use_does_nothing_while_sharing_is_off(self):
        self.synced()
        self.append(self.paths["claude"], "Claude edit.\n")
        self.write_policy(instructions=False)
        self.assertFalse(sync.sync(use="claude")["enabled"])
        self.assertNotIn("Claude edit.", self.paths["opencode"].read_text(encoding="utf-8"))

    def test_init_force_forgets_old_renders(self):
        self.paths["claude"].parent.mkdir(parents=True, exist_ok=True)
        self.paths["claude"].write_text(SRC, encoding="utf-8")
        sync.init("claude")
        self.assertTrue(sync.sync()["ok"])
        self.append(self.paths["opencode"], "Stale opencode edit.\n")
        sync.init("claude", force=True)
        self.assertTrue(sync.sync()["ok"])
        self.assertNotIn("Stale opencode edit.", sync.source_path().read_text(encoding="utf-8"))
        self.assertNotIn("Stale opencode edit.", self.paths["opencode"].read_text(encoding="utf-8"))

    def test_header_removed_by_hand_keeps_leading_rule(self):
        text = "---\nnot frontmatter\n---\nbody\n"
        self.assertEqual(sync.strip_header(text), text)

if __name__ == "__main__":
    unittest.main()
