"""Regressions for the setup / consent review findings."""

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

from polycrew import policy, settings, setup, sync, util  # noqa: E402


class SetupGuardTest(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(os.environ["POLYCREW_HOME"])
        shutil.rmtree(self.home / "shared", ignore_errors=True)
        util.policy_path().unlink(missing_ok=True)
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.paths = {a: self.tmp / f"{a}.md" for a in sync.AGENTS}
        self.paths["claude"].write_text("# Rules\nbe terse\n", encoding="utf-8")
        self.tp = mock.patch("polycrew.sync.target_path", side_effect=lambda a, home=None: self.paths[a])
        self.tp.start()

    def tearDown(self):
        self.tp.stop()

    def test_fresh_default_policy_still_shows_setup(self):
        policy.save_default_policy_if_missing()
        self.assertFalse(setup.done())

    def test_failed_save_puts_everything_back(self):
        util.write_json(util.policy_path(), {"limits": {"idle_timeout_min": 7}})
        before = util.policy_path().read_bytes()
        choice = {"peers": ["opencode"], "instructions": {"on": True, "targets": ["claude", "antigravity"], "from": "claude"},
                  "history": {"on": True}}
        with mock.patch("polycrew.sync.sync", return_value={"ok": False, "error": "boom"}):
            with self.assertRaises(settings.SettingError):
                setup.apply(choice)
        self.assertEqual(util.policy_path().read_bytes(), before)
        self.assertFalse(sync.source_path().exists())
        self.assertFalse(setup.done())

    def test_invalid_choice_writes_nothing(self):
        for bad in ({"instructions": {"on": True, "targets": ["claude"], "from": "claude"}},
                    {"instructions": {"on": True, "targets": ["claude", "antigravity"], "from": "antigravity"}}):
            with self.subTest(bad=bad), self.assertRaises(settings.SettingError):
                setup.apply(bad)
        self.assertFalse(util.policy_path().exists())

    def test_share_nothing_turns_existing_sharing_off(self):
        util.write_json(util.policy_path(), {"sharing": {"memory": True, "history": True}})
        r = setup.apply({"skip": True})
        self.assertTrue(r["skipped"])
        s = policy.load_policy()["sharing"]
        self.assertFalse(s["memory"] or s["history"] or s["instructions"])
        self.assertTrue(setup.done())

    def test_agents_cannot_change_peers(self):
        with self.assertRaises(settings.SettingError):
            settings.set_value("peers.enabled", ["opencode"], by="agent")

    def test_concurrent_json_writes_use_separate_temp_files(self):
        import threading
        errs = []

        def w(i):
            try:
                for _ in range(20):
                    util.write_json(self.tmp / "x.json", {"i": i})
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=w, args=(i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(list(self.tmp.glob("x.json.*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
