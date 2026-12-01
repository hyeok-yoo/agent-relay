import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import policy, setup, settings, sync, util  # noqa: E402


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(os.environ["POLYCREW_HOME"])
        (self.home / "policy.json").unlink(missing_ok=True)
        shutil.rmtree(self.home / "shared", ignore_errors=True)

        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.paths = {
            "claude": self.tmp / "CLAUDE.md",
            "antigravity": self.tmp / "agy.md",
            "opencode": self.tmp / "AGENTS.md",
        }
        self.text = {
            "claude": "Claude's own instructions.\n",
            "antigravity": "Antigravity's own instructions.\n",
            "opencode": "OpenCode's own instructions.\n",
        }
        for agent, p in self.paths.items():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(self.text[agent], encoding="utf-8")
        self.write_policy({"sharing": {"paths": {a: str(p) for a, p in self.paths.items()}}})

    def write_policy(self, data):
        util.write_json(self.home / "policy.json", data)

    def read_policy_file(self):
        return util.read_json(self.home / "policy.json", {}) or {}

    def loaded(self):
        return policy.load_policy()

    def patch_targets(self):
        return mock.patch("polycrew.sync.target_path", side_effect=lambda a: self.paths[a])

    def test_done_false_for_empty_policy(self):
        self.write_policy({})
        with self.patch_targets():
            self.assertFalse(setup.done())

    def test_done_true_after_skip_apply(self):
        self.write_policy({})
        with self.patch_targets():
            setup.apply({"skip": True})
            self.assertTrue(setup.done())

    def test_done_only_when_legacy_sharing_is_switched_on(self):
        # The daemon writes the default policy (sharing all off) on first start: that alone is not "done".
        self.write_policy({"sharing": {"instructions": False, "memory": False, "history": False}})
        with self.patch_targets():
            self.assertFalse(setup.done())
        self.write_policy({"sharing": {"memory": True}})
        with self.patch_targets():
            self.assertTrue(setup.done())

    def test_skip_marks_done_and_skipped_without_sharing_changes(self):
        self.write_policy({})
        with self.patch_targets():
            res = setup.apply({"skip": True})
        self.assertTrue(res["ok"])
        self.assertTrue(res["skipped"])
        data = self.read_policy_file()
        self.assertTrue(data["setup"]["done"])
        self.assertTrue(data["setup"]["skipped"])
        sharing = self.loaded()["sharing"]
        self.assertFalse(sharing["instructions"])
        self.assertFalse(sharing["memory"])
        self.assertFalse(sharing["history"])

    def test_apply_instructions_creates_source_and_renders_targets(self):
        res = setup.apply({"instructions": {"on": True, "targets": ["claude", "antigravity"],
                                            "from": "claude"}})
        self.assertTrue(res["ok"])
        self.assertTrue(sync.source_path().exists())
        self.assertIn("Claude's own instructions.", sync.source_path().read_text(encoding="utf-8"))
        claude = self.paths["claude"].read_text(encoding="utf-8")
        agy = self.paths["antigravity"].read_text(encoding="utf-8")
        self.assertIn("Claude's own instructions.", claude)
        self.assertTrue(agy.startswith("---\ntrigger: always_on"))
        self.assertIn("Claude's own instructions.", agy)
        self.assertTrue(self.loaded()["sharing"]["instructions"])
        self.assertEqual(self.loaded()["sharing"]["instruction_targets"], ["claude", "antigravity"])

    def test_apply_instructions_single_target_raises(self):
        with self.assertRaises(settings.SettingError):
            setup.apply({"instructions": {"on": True, "targets": ["claude"], "from": "claude"}})

    def test_apply_instructions_bad_source_raises(self):
        with self.assertRaises(settings.SettingError):
            setup.apply({"instructions": {"on": True, "targets": ["claude", "antigravity"],
                                          "from": "opencode"}})

    def test_memory_on_with_dir(self):
        self.write_policy({})
        with self.patch_targets():
            setup.apply({"memory": {"on": True, "dir": "~/notes"}})
        sharing = self.loaded()["sharing"]
        self.assertTrue(sharing["memory"])
        self.assertEqual(sharing["memory_dir"], "~/notes")

    def test_memory_on_with_empty_dir_keeps_default(self):
        self.write_policy({})
        with self.patch_targets():
            setup.apply({"memory": {"on": True, "dir": ""}})
        sharing = self.loaded()["sharing"]
        self.assertTrue(sharing["memory"])
        self.assertEqual(sharing["memory_dir"], "")

    def test_history_toggle(self):
        self.write_policy({})
        with self.patch_targets():
            setup.apply({"history": {"on": True}})
            self.assertTrue(self.loaded()["sharing"]["history"])
            setup.apply({"history": {"on": False}})
            self.assertFalse(self.loaded()["sharing"]["history"])

    def test_peers_filtered_to_known(self):
        self.write_policy({})
        with self.patch_targets():
            setup.apply({"peers": ["gemini", "gpt", "claude"]})
        self.assertEqual(self.loaded()["peers"]["enabled"], ["gemini", "claude"])

    def test_state_agents_peers_and_instruction_files(self):
        home_files = {a: self.home / f"{a}.md" for a in sync.AGENTS}
        lengths = {}
        for agent, p in home_files.items():
            lengths[agent] = len(f"{agent} file text")
            p.write_text(f"{agent} file text", encoding="utf-8")

        home_str = str(self.home)
        orig_expand = os.path.expanduser

        def fake_expand(p):
            return home_str if p == "~" else orig_expand(p)

        which_map = {"claude": "/x/claude", "agy": "/x/agy", "opencode": None}
        with mock.patch("polycrew.setup.shutil.which", side_effect=lambda name: which_map.get(name)), \
                mock.patch("polycrew.setup.os.path.expanduser", side_effect=fake_expand), \
                mock.patch("polycrew.sync.target_path", side_effect=lambda a: home_files[a]):
            st = setup.state()

        self.assertEqual(st["agents"], {"claude": True, "antigravity": True, "opencode": False})
        self.assertEqual(st["peers"]["available"], {"gemini": True, "agy-claude": True,
                                                     "claude": True, "opencode": False})
        for agent in sync.AGENTS:
            row = st["instruction_files"][agent]
            self.assertTrue(row["path"].startswith("~"), row["path"])
            self.assertTrue(row["exists"], agent)
            self.assertEqual(row["chars"], lengths[agent], agent)

    def test_run_cli_non_tty_returns_one_and_changes_nothing(self):
        self.write_policy({})
        before = (self.home / "policy.json").read_bytes()
        with self.patch_targets(), \
                mock.patch("polycrew.setup.shutil.which", return_value=None), \
                mock.patch("builtins.input", side_effect=EOFError), \
                mock.patch("polycrew.setup.apply") as apply_mock:
            rc = setup.run_cli()  # no terminal input (EOF): cancelled, nothing written
        self.assertEqual(rc, 1)
        apply_mock.assert_not_called()
        self.assertFalse(sync.source_path().exists())
        self.assertEqual((self.home / "policy.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
