"""SQLite store: peer sessions, messages, jobs, scorecard, locks, key-value cache."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Any

from .util import db_path, lock_flag, norm_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, peer TEXT NOT NULL, claude_session TEXT, label TEXT, cwd TEXT,
  remote_id TEXT, model TEXT, created REAL, updated REAL, turns INTEGER DEFAULT 0,
  status TEXT DEFAULT 'idle', context_tokens INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_sessions_key ON sessions(peer, claude_session, label);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, text TEXT, ts REAL,
  job_id TEXT, meta TEXT);
CREATE INDEX IF NOT EXISTS ix_messages_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, session_id TEXT, peer TEXT, status TEXT, mode TEXT, level TEXT,
  model TEXT, prompt TEXT, result TEXT, error TEXT, changed TEXT, usage TEXT,
  created REAL, started REAL, finished REAL, outcome TEXT, outcome_note TEXT, category TEXT);
CREATE TABLE IF NOT EXISTS locks (
  path_norm TEXT, path_raw TEXT, job_id TEXT, owner TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, detail TEXT, reviewed INTEGER DEFAULT 0);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class Store:
    def __init__(self, path: str | None = None):
        self.path = str(path or db_path())
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.executescript(SCHEMA)
            for col in ("ctx_start INTEGER", "ctx_end INTEGER", "avoided INTEGER", "claude_cost INTEGER"):
                try:
                    self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col}")
                except sqlite3.OperationalError:
                    pass  # column already exists
            self.conn.commit()

    # -- generic -----------------------------------------------------------------------------------
    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def _all(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def _one(self, sql: str, args: tuple = ()) -> dict[str, Any] | None:
        rows = self._all(sql, args)
        return rows[0] if rows else None

    # -- kv ----------------------------------------------------------------------------------------
    def kv_get(self, key: str, max_age: float | None = None) -> Any:
        row = self._one("SELECT value, updated FROM kv WHERE key=?", (key,))
        if not row or (max_age is not None and time.time() - row["updated"] > max_age):
            return None
        return json.loads(row["value"])

    def kv_set(self, key: str, value: Any) -> None:
        self._exec("INSERT INTO kv(key,value,updated) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                   (key, json.dumps(value, ensure_ascii=False), time.time()))

    # -- sessions ----------------------------------------------------------------------------------
    def find_session(self, peer: str, claude_session: str, label: str, cwd: str, idle_hours: float) -> dict[str, Any] | None:
        """Same Claude session + label, or (after a Claude restart) same cwd + label used recently."""
        # The same label in another folder is another conversation (a resumed peer would work in the wrong place).
        # Leads without a session id (Antigravity, CLI) fall through to the cwd + recent rule.
        if claude_session:
            row = self._one("SELECT * FROM sessions WHERE peer=? AND claude_session=? AND label=? AND cwd=? AND status!='closed' "
                            "ORDER BY updated DESC LIMIT 1", (peer, claude_session, label, os.path.abspath(cwd)))
            if row:
                return row
        return self._one("SELECT * FROM sessions WHERE peer=? AND label=? AND cwd=? AND status!='closed' AND updated>? ORDER BY updated DESC LIMIT 1",
                         (peer, label, os.path.abspath(cwd), time.time() - idle_hours * 3600))

    def get_session(self, sid: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM sessions WHERE id=?", (sid,))

    def create_session(self, peer: str, claude_session: str, label: str, cwd: str, model: str) -> dict[str, Any]:
        sid, now = new_id("s"), time.time()
        self._exec("INSERT INTO sessions(id,peer,claude_session,label,cwd,model,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                   (sid, peer, claude_session, label, os.path.abspath(cwd), model, now, now))
        return self.get_session(sid)  # type: ignore[return-value]

    def update_session(self, sid: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE sessions SET {cols} WHERE id=?", (*fields.values(), sid))

    def slack_sessions(self) -> list[dict[str, Any]]:
        try:
            return self._all("SELECT claude_session FROM slack_threads WHERE claude_session IS NOT NULL")
        except sqlite3.OperationalError:
            return []  # Slack never configured

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM sessions ORDER BY updated DESC LIMIT ?", (limit,))

    # -- messages ----------------------------------------------------------------------------------
    def add_message(self, session_id: str, role: str, text: str, job_id: str = "", meta: dict | None = None) -> int:
        cur = self._exec("INSERT INTO messages(session_id,role,text,ts,job_id,meta) VALUES(?,?,?,?,?,?)",
                         (session_id, role, text, time.time(), job_id, json.dumps(meta or {}, ensure_ascii=False)))
        return int(cur.lastrowid or 0)

    def messages(self, session_id: str, after_id: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM messages WHERE session_id=? AND id>? ORDER BY id LIMIT ?", (session_id, after_id, limit))

    # -- housekeeping ------------------------------------------------------------------------------
    def close_idle(self, days: float) -> int:
        """Hide conversations unused for `days` (nothing is deleted)."""
        if days <= 0:
            return 0
        return self._exec("UPDATE sessions SET status='closed' WHERE status='idle' AND updated<?",
                          (time.time() - days * 86400,)).rowcount

    def expired_sessions(self, days: float) -> list[dict[str, Any]]:
        if days <= 0:
            return []
        return self._all("SELECT * FROM sessions WHERE status!='busy' AND updated<?", (time.time() - days * 86400,))

    def delete_session(self, sid: str) -> bool:
        """Remove a conversation's text. Job rows keep only numbers so the scorecard survives."""
        with self._lock:
            row = self.get_session(sid)
            if not row or row["status"] == "busy":
                return False
            self.conn.execute("DELETE FROM messages WHERE session_id=?", (sid,))
            self.conn.execute("UPDATE jobs SET prompt='', result=NULL, error=NULL, changed=NULL, outcome_note=NULL"
                              " WHERE session_id=?", (sid,))
            self.conn.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self.conn.commit()
            return True

    def job_ids(self, sid: str) -> list[str]:
        return [r["id"] for r in self._all("SELECT id FROM jobs WHERE session_id=?", (sid,))]

    def recover(self) -> int:
        """At daemon start nothing can be running: clear turns and locks a crash left behind."""
        self.release_locks()
        self._exec("UPDATE jobs SET status='error', error='daemon restarted', finished=? WHERE status IN ('queued','running')",
                   (time.time(),))
        return self._exec("UPDATE sessions SET status='idle' WHERE status='busy'").rowcount

    def checkpoint(self) -> None:
        with self._lock:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # -- jobs --------------------------------------------------------------------------------------
    def create_job(self, session_id: str, peer: str, mode: str, level: str, model: str, prompt: str, category: str) -> str:
        jid = new_id("j")
        self._exec("INSERT INTO jobs(id,session_id,peer,status,mode,level,model,prompt,created,category) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (jid, session_id, peer, "queued", mode, level, model, prompt, time.time(), category))
        return jid

    def update_job(self, jid: str, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self._exec(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))

    def get_job(self, jid: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM jobs WHERE id=?", (jid,))

    def count_jobs(self, peers: tuple[str, ...], since: float) -> int:
        marks = ",".join("?" * len(peers))
        row = self._one(f"SELECT COUNT(*) AS n FROM jobs WHERE peer IN ({marks}) AND created>=?", (*peers, since))
        return int(row["n"]) if row else 0

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM jobs ORDER BY created DESC LIMIT ?", (limit,))

    # Net saving per job. Errors are a pure loss; unrated work is unproven and kept apart (net_unrated).
    NET = ("CASE WHEN status='error' OR outcome='redo' THEN -claude_cost WHEN outcome IS NULL THEN 0"
           " WHEN outcome='fixed' THEN CAST(avoided*0.5 AS INTEGER)-claude_cost ELSE avoided-claude_cost END")
    UNRATED = "CASE WHEN status='done' AND outcome IS NULL THEN avoided-claude_cost ELSE 0 END"
    SETTLED = "(status='error' OR outcome IS NOT NULL)"

    @staticmethod
    def _period(since: float | None, until: float | None) -> tuple[str, tuple]:
        where, args = "status IN ('done','error') AND claude_cost IS NOT NULL", []
        if since:
            where += " AND COALESCE(finished, created)>=?"; args.append(float(since))
        if until:
            where += " AND COALESCE(finished, created)<?"; args.append(float(until))
        return where, tuple(args)

    def scorecard(self, since: float | None = None, until: float | None = None) -> list[dict[str, Any]]:
        """Per (peer, model, category): acceptance and the ESTIMATED Claude-quota net saving.

        net_total counts settled jobs only: ok -> avoided-cost, fixed -> avoided*0.5-cost, redo/error -> -cost.
        Unrated work is unproven, so its raw estimate is reported apart as net_unrated.
        """
        where, args = self._period(since, until)
        return self._all(
            "SELECT peer, model, COALESCE(category,'') AS category, COUNT(*) AS jobs,"
            f" SUM({self.SETTLED}) AS rated, SUM(outcome='ok') AS ok, SUM(outcome='fixed') AS fixed,"
            " SUM(outcome='redo') AS redo, SUM(status='error') AS errors,"
            " CAST(AVG(avoided) AS INTEGER) AS avg_avoided, CAST(AVG(claude_cost) AS INTEGER) AS avg_cost,"
            f" SUM({self.UNRATED}) AS net_unrated, SUM({self.NET}) AS net_total,"
            f" SUM(({self.NET})>0) AS net_positive"
            f" FROM jobs WHERE {where} GROUP BY peer, model, category ORDER BY peer, model, category", args)

    def savings_by_session(self, since: float | None = None, until: float | None = None) -> list[dict[str, Any]]:
        """Net saving per polycrew conversation (with its Claude session), for the dashboard's per-session view."""
        where, args = self._period(since, until)
        q = ("SELECT j.session_id, s.claude_session, s.peer, s.label, COUNT(*) AS jobs, SUM(j.settled) AS rated,"
             " SUM(j.unrated) AS net_unrated, SUM(j.net) AS net_total, MAX(j.at) AS last FROM"
             f" (SELECT session_id, {self.SETTLED} AS settled, {self.UNRATED} AS unrated, {self.NET} AS net,"
             f" COALESCE(finished, created) AS at FROM jobs WHERE {where}) j"
             " LEFT JOIN sessions s ON s.id=j.session_id GROUP BY j.session_id ORDER BY last DESC")
        return self._all(q, args)

    # -- locks -------------------------------------------------------------------------------------
    def add_locks(self, job_id: str, owner: str, paths: list[str], ttl: float) -> None:
        exp = time.time() + ttl
        lock_flag().touch()
        for p in paths:
            self._exec("INSERT INTO locks(path_norm,path_raw,job_id,owner,expires) VALUES(?,?,?,?,?)", (norm_path(p), p, job_id, owner, exp))

    def release_locks(self, job_id: str | None = None) -> int:
        with self._lock:
            if job_id:
                n = self._exec("DELETE FROM locks WHERE job_id=?", (job_id,)).rowcount
            else:
                n = self._exec("DELETE FROM locks").rowcount
            if not self.active_locks():
                lock_flag().unlink(missing_ok=True)
            return n

    def active_locks(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM locks WHERE expires>?", (time.time(),))

    @staticmethod
    def open_readonly_locks() -> list[tuple[str, str, str, str]]:
        """Fast path for the hook: no schema work, no writes."""
        p = db_path()
        if not p.exists():
            return []
        conn = sqlite3.connect(str(p), timeout=2)
        try:
            return [tuple(r) for r in conn.execute(
                "SELECT path_raw, path_norm, owner, job_id FROM locks WHERE expires>?", (time.time(),)).fetchall()]
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    # -- changes (model registry diffs awaiting Claude review) -------------------------------------
    def add_change(self, kind: str, detail: str) -> None:
        self._exec("INSERT INTO changes(ts,kind,detail) VALUES(?,?,?)", (time.time(), kind, detail))

    def pending_changes(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM changes WHERE reviewed=0 ORDER BY id")

    def mark_changes_reviewed(self) -> int:
        return self._exec("UPDATE changes SET reviewed=1 WHERE reviewed=0").rowcount
