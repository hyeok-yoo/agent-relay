import datetime as dt
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

from polycrew import limits, origin  # noqa: E402

KST = dt.timezone(dt.timedelta(hours=9))
SAMPLE = """You are currently using your subscription to power your Claude Code usage

Current session: 25% used · resets Nov 25, 1:49am (Asia/Seoul)
Current week (all models): 21% used · resets Nov 30, 7:59am (Asia/Seoul)
Current week (Fable): 0% used · resets Nov 30, 8am (Asia/Seoul)

What's contributing to your usage?
  92%  Check which models your subagents use
"""


class ClaudeUsageTest(unittest.TestCase):
    now = dt.datetime(2026, 11, 25, 1, 0, tzinfo=KST)

    def test_parse(self):
        u = limits.parse_usage(SAMPLE, self.now)
        self.assertEqual(set(u), {"5h", "weekly", "weekly:Fable"})
        self.assertEqual((u["5h"]["pct"], u["weekly"]["pct"], u["weekly:Fable"]["pct"]), (75, 79, 100))
        self.assertEqual(u["5h"]["reset"], "2026-11-25T01:49:00+09:00")
        self.assertEqual(u["weekly:Fable"]["reset"], "2026-11-30T08:00:00+09:00")

    def test_year_rollover_and_noon(self):
        now = dt.datetime(2026, 12, 31, 23, 0, tzinfo=KST)
        self.assertEqual(limits.parse_reset("Jan 1, 12:30am (Asia/Seoul)", now), "2027-01-01T00:30:00+09:00")
        self.assertEqual(limits.parse_reset("Dec 31, 12pm", now), "2026-12-31T12:00:00+09:00")
        self.assertIsNone(limits.parse_reset("soon"))

    def test_probe_disables_itself_if_it_reaches_a_model(self):
        import subprocess
        orig = subprocess.run
        out = json.dumps({"num_turns": 1, "total_cost_usd": 0.5, "result": "hello"})
        subprocess.run = lambda *a, **k: type("R", (), {"stdout": out})()
        try:
            from unittest import mock
            with mock.patch("polycrew.limits.shutil.which", return_value="claude"):  # CI machines have no claude CLI
                r = limits.read_claude_usage()
        finally:
            subprocess.run = orig
        self.assertTrue(r["disable"])


class OpenCodeUsageTest(unittest.TestCase):
    def test_counts_only_recent_assistant_messages(self):
        p = pathlib.Path(tempfile.mkdtemp()) / "o.db"
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE message(id TEXT, time_created INTEGER, data TEXT)")
        now = int(time.time() * 1000)
        a = {"role": "assistant", "providerID": "opencode", "modelID": "m-free", "tokens": {"total": 100}}
        for created, d in ((now, a), (now, {**a, "error": {"name": "FreeUsageLimitError"}}), (now - 2 * 86400_000, a),
                           (now, {"role": "user"}), (now, {**a, "providerID": "exaone"})):
            c.execute("INSERT INTO message VALUES('x',?,?)", (created, json.dumps(d)))
        c.commit()
        c.close()
        u = limits.read_opencode_usage(p)
        self.assertEqual((u["requests"], u["tokens"]), (2, 200))
        self.assertAlmostEqual(u["limited_at"], now / 1000, delta=1)


class OriginTest(unittest.TestCase):
    def test_project_names(self):
        d = origin.DOWNLOADS
        self.assertEqual(origin.project_of(str(d / "HA" / "sub"))["name"], "HA")
        self.assertEqual(origin.project_of(str(d / "HA"))["key"], origin.project_of(str(d / "HA" / "x"))["key"])
        self.assertEqual(origin.project_of(str(d))["name"], "Downloads")
        self.assertEqual(origin.project_of(r"C:\Users\x\AppData\Local\Temp\claude\1\2\scratchpad\ws")["key"], "scratch")

    def test_title_prefers_latest_custom_title_then_prompt(self):
        root = pathlib.Path(tempfile.mkdtemp())
        (root / "p").mkdir()
        sid, sid2 = "aaaaaaaa-1111", "bbbbbbbb-2222"
        (root / "p" / f"{sid}.jsonl").write_text("\n".join(json.dumps(x) for x in (
            {"type": "ai-title", "aiTitle": "old"}, {"type": "custom-title", "customTitle": "새 제목"})), encoding="utf-8")
        (root / "p" / f"{sid2}.jsonl").write_text(json.dumps(
            {"type": "user", "message": {"content": [{"type": "text", "text": "<x>meta</x> 고쳐 줘"}]}}, ensure_ascii=False), encoding="utf-8")
        orig, origin.PROJECTS = origin.PROJECTS, root
        try:
            self.assertEqual(origin.title_of(sid), "새 제목")
            self.assertEqual(origin.title_of(sid2), "고쳐 줘")
            self.assertEqual(origin.title_of("../../etc"), "")
        finally:
            origin.PROJECTS = orig


if __name__ == "__main__":
    unittest.main()
