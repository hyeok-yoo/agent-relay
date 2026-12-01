"""Tests for shared memory notes and cross-agent conversation history."""

import contextlib
import io
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("POLYCREW_HOME", tempfile.mkdtemp(prefix="polycrew-test-"))

import polycrew.__main__ as cli  # noqa: E402
from polycrew import history, memory  # noqa: E402
from polycrew.util import write_json  # noqa: E402


class Isolation(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(os.environ["POLYCREW_HOME"])
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="polycrew-mh-"))
        self.memdir = self.tmp / "memory"
        self.memdir.mkdir(parents=True)
        os.environ.pop("POLYCREW_ACTIVE", None)
        self.write_policy(True, str(self.memdir), True)
        shutil.rmtree(self.home / "shared", ignore_errors=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_policy(self, mem=True, memdir="", hist=True):
        write_json(self.home / "policy.json", {"sharing": {
            "memory": mem, "memory_dir": memdir, "history": hist,
        }})

    def note(self, name):
        return self.memdir / f"{name}.md"


class MemoryTest(Isolation):
    def test_write_list_read_index(self):
        result = memory.write("deploy-checklist", "# Deploy\nDo the deploy steps.\n", "claude",
                              description="How to deploy")
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], "deploy-checklist")

        items = {e["name"]: e for e in memory.entries("claude")}
        self.assertIn("deploy-checklist", items)
        self.assertEqual(items["deploy-checklist"]["description"], "How to deploy")

        note = memory.read("deploy-checklist", "claude")
        self.assertIn("# Deploy", note["body"])
        self.assertIn("Do the deploy steps.", note["body"])
        self.assertEqual(note["sha"], result["sha"])

        self.assertIn("- deploy-checklist: How to deploy", memory.index_text("claude"))

    def test_update_requires_current_sha_and_preserves_frontmatter(self):
        raw = ("---\nname: profile\ndescription: Sample profile\nmetadata:\n  type: user\n---\n\n"
               "# Profile\noriginal body\n")
        self.note("profile").write_text(raw, encoding="utf-8", newline="\n")
        sha = memory.read("profile", "claude")["sha"]

        with self.assertRaises(memory.MemoryError_):
            memory.write("profile", "no sha body\n", "claude")
        with self.assertRaises(memory.MemoryError_) as caught:
            memory.write("profile", "stale body\n", "claude", sha="stale000000000000")
        self.assertIn("changed", str(caught.exception))

        result = memory.write("profile", "# Profile\nupdated body\n", "claude", sha=sha)
        self.assertTrue(result["ok"])
        text = self.note("profile").read_text(encoding="utf-8")
        self.assertIn("metadata:", text)
        self.assertIn("  type: user", text)
        self.assertIn("updated body", text)
        self.assertNotIn("original body", text)

    def test_frontmatter_free_note_and_description_fallback(self):
        self.note("plain").write_text("# Heading first\nsecond line\n", encoding="utf-8", newline="\n")
        self.assertEqual(memory.entries("claude")[0]["description"], "Heading first")

        memory.write("plain2", "second note line\n", "claude")
        text = self.note("plain2").read_text(encoding="utf-8")
        self.assertEqual(text, "second note line\n")
        self.assertFalse(text.startswith("---"))
        descriptions = {e["name"]: e["description"] for e in memory.entries("claude")}
        self.assertEqual(descriptions["plain2"], "second note line")

    def test_agents_visibility(self):
        memory.write("restricted", "alpha beta gamma\n", "claude", description="Restricted note",
                     agents=["antigravity"])
        self.assertNotIn("restricted", [e["name"] for e in memory.entries("claude")])
        self.assertIn("restricted", [e["name"] for e in memory.entries("antigravity")])

        with self.assertRaises(memory.MemoryError_):
            memory.read("restricted", "claude")
        self.assertIn("alpha beta gamma", memory.read("restricted", "antigravity")["body"])
        self.assertEqual(memory.search("alpha beta", "claude"), [])
        hits = memory.search("alpha beta", "antigravity")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["name"], "restricted")

    def test_secrets_refused(self):
        for name, body in (("sk", "token sk-" + "a" * 20), ("gh", "token ghp_" + "b" * 30)):
            with self.assertRaises(memory.MemoryError_):
                memory.write(name, body, "claude")
            self.assertFalse(self.note(name).exists())

    def test_bad_names_refused(self):
        for name in ("../x", ".hidden", "a/b", ""):
            with self.assertRaises(memory.MemoryError_):
                memory.write(name, "body\n", "claude")

    def test_delete_requires_sha_and_moves_to_trash(self):
        result = memory.write("to-delete", "body to trash\n", "claude")
        with self.assertRaises(memory.MemoryError_):
            memory.delete("to-delete", "claude", "stale000000000000")
        self.assertTrue(self.note("to-delete").exists())

        deleted = memory.delete("to-delete", "claude", result["sha"])
        self.assertTrue(deleted["trashed"])
        self.assertFalse(self.note("to-delete").exists())

        trash = self.home / "shared" / "memory-trash"
        trashed = list(trash.glob("*-to-delete.md"))
        self.assertEqual(len(trashed), 1)
        self.assertEqual(trashed[0].read_text(encoding="utf-8"), "body to trash\n")

        log = self.home / "shared" / "memory-log.jsonl"
        rows = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([r["action"] for r in rows[-2:]], ["create", "delete"])
        self.assertEqual(rows[-1]["name"], "to-delete")

    def test_memory_off_refuses_write(self):
        self.write_policy(False, str(self.memdir), True)
        with self.assertRaises(memory.MemoryError_):
            memory.write("off", "body\n", "claude")
        self.assertFalse(self.note("off").exists())

    def test_search_is_case_insensitive_with_line_number(self):
        memory.write("deploy-checklist", "# Deploy\nRun the DEPLOY script here\nlast line\n", "claude")
        hits = memory.search("deploy script", "claude")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["name"], "deploy-checklist")
        self.assertEqual(hits[0]["line"], 2)
        self.assertIn("DEPLOY script", hits[0]["text"])


class HistoryTest(Isolation):
    def setUp(self):
        super().setUp()
        self.fake_home = pathlib.Path(tempfile.mkdtemp(prefix="polycrew-fakehome-"))
        patcher = mock.patch.object(history, "_home", return_value=self.fake_home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: shutil.rmtree(self.fake_home, ignore_errors=True))
        self.proj = self.tmp / "proj"
        self.proj.mkdir()
        self.other = self.tmp / "other"
        self.other.mkdir()

    def claude_user(self, cwd, text):
        return {"type": "user", "cwd": cwd, "message": {"content": text}}

    def claude_agent(self, text):
        return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}

    def write_claude(self, cid, messages):
        p = self.fake_home / ".claude" / "projects" / "p1" / f"{cid}.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(m) + "\n" for m in messages), encoding="utf-8")
        return p

    def agy_user(self, text):
        return {"type": "USER_INPUT",
                "content": f"<USER_REQUEST>{text}</USER_REQUEST><ADDITIONAL_METADATA>t</ADDITIONAL_METADATA>"}

    def agy_agent(self, text):
        return {"type": "PLANNER_RESPONSE", "content": text}

    def write_agy(self, cid, messages, title=None, folders=()):
        root = self.fake_home / ".gemini" / "antigravity"
        p = root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(m) + "\n" for m in messages), encoding="utf-8")
        if title is not None:
            db = root / "conversation_summaries.db"
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE IF NOT EXISTS conversation_summaries "
                        "(conversation_id TEXT, title TEXT, preview TEXT, workspace_uris TEXT)")
            con.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                        (cid, title, "", json.dumps([f.as_uri() for f in folders])))
            con.commit()
            con.close()
        return p

    def test_claude_recent_filters_by_cwd_reminder_and_relay_mark(self):
        cid = "claude-sample-001"
        self.write_claude(cid, [
            self.claude_user(str(self.proj), "hello world <system-reminder>x</system-reminder>"),
            self.claude_agent("hi there"),
        ])
        items = history.recent("claude", str(self.proj))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], cid)
        self.assertEqual(items[0]["title"], "hello world")
        self.assertEqual(history.recent("claude", str(self.other)), [])

        self.write_claude("polycrew-sample-002", [
            self.claude_user(str(self.proj), "[polycrew] peer job <system-reminder>y</system-reminder>"),
            self.claude_agent("ok"),
        ])
        self.assertEqual([i["id"] for i in history.recent("claude", str(self.proj))], [cid])

    def test_antigravity_recent_uses_db_title_and_workspace_uri(self):
        cid = "agy-sample-001"
        self.write_agy(cid, [self.agy_user("fix bug"), self.agy_agent("done")],
                       title="Sample bug fix", folders=[self.proj])
        items = history.recent("antigravity", str(self.proj))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], cid)
        self.assertEqual(items[0]["title"], "Sample bug fix")
        self.assertEqual(history.recent("antigravity", str(self.other)), [])

        self.write_agy("agy-polycrew-002", [self.agy_user("[polycrew] peer job"), self.agy_agent("ok")],
                       title="Peer job title", folders=[self.proj])
        self.assertEqual([i["id"] for i in history.recent("antigravity", str(self.proj))], [cid])

    def test_read_blocks_last_exchanges_and_redacts(self):
        cid = "agy-read-001"
        self.write_agy(cid, [
            self.agy_user("first question"),
            self.agy_agent("first answer"),
            self.agy_user("secret sk-" + "c" * 20 + " here"),
            self.agy_agent("second answer"),
        ])
        full = history.read("antigravity", cid)
        self.assertIn("## User", full["text"])
        self.assertIn("## Agent", full["text"])
        self.assertIn("first question", full["text"])
        self.assertEqual(full["exchanges"], 2)

        one = history.read("antigravity", cid, last=1)
        self.assertIn("## User", one["text"])
        self.assertIn("## Agent", one["text"])
        self.assertIn("second answer", one["text"])
        self.assertNotIn("first question", one["text"])
        self.assertNotIn("first answer", one["text"])
        self.assertIn("sk-[REDACTED]", one["text"])
        self.assertNotIn("c" * 20, one["text"])

        with self.assertRaises(ValueError):
            history.read("antigravity", "../x")

    def test_search_finds_agent_reply(self):
        cid = "agy-search-001"
        self.write_agy(cid, [
            self.agy_user("please check the notes"),
            self.agy_agent("the DEPLOY SCRIPT is in the runbook"),
        ])
        hits = history.search("deploy script", "antigravity")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], cid)
        self.assertEqual(hits[0]["role"], "agent")
        self.assertIn("DEPLOY SCRIPT", hits[0]["snippet"])

    def test_brief_text_header(self):
        self.write_agy("agy-brief-001", [self.agy_user("fix bug"), self.agy_agent("done")],
                       title="Sample bug fix", folders=[self.proj])
        text = history.brief_text("antigravity", str(self.proj))
        self.assertTrue(text.startswith("Recent Antigravity conversations in this project"), text)


class PayloadCwdTest(unittest.TestCase):
    def test_payload_cwd(self):
        self.assertEqual(cli._payload_cwd({"cwd": "/a"}), "/a")
        self.assertEqual(cli._payload_cwd({"workspaceUris": ["file:///C:/x%20y"]}), "C:/x y")
        self.assertIsNone(cli._payload_cwd({}))


class BriefTest(Isolation):
    def setUp(self):
        super().setUp()
        fake_home = pathlib.Path(tempfile.mkdtemp(prefix="polycrew-briefhome-"))
        patcher = mock.patch.object(history, "_home", return_value=fake_home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: shutil.rmtree(fake_home, ignore_errors=True))

    def test_brief_antigravity_emits_note_in_inject_steps(self):
        memory.write("brief-note", "# Brief\nremember this\n", "claude", description="Shown in brief")
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("{}")), \
             mock.patch("polycrew.sync.sync", return_value={"ok": True}), \
             contextlib.redirect_stdout(out):
            code = cli._brief("antigravity")
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        message = payload["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("brief-note", message)
        self.assertIn("Shown in brief", message)


if __name__ == "__main__":
    unittest.main()
