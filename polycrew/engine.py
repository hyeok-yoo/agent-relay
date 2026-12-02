"""Job engine: session binding, level->model resolution, quota gates, locks, change reports."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import threading
import time
import traceback
from typing import Any

from . import acp, claude_peer, limits, opencode, savings
from .policy import (LEAD_NAME, LEAD_OWN, LEADS, LEVELS, PEER_BIN, load_policy, opencode_allowed, peer_installed,
                     resolve_agy_model)
from .store import Store
from .util import Watch, data_dir, is_within, norm_path, paths_overlap, redact, user_env

PEERS = ("gemini", "agy-claude", "opencode", "claude")
CATEGORIES = ("review", "research", "read", "code", "test", "docs", "plan", "other")

PEER_HEADER = (
    "[polycrew] You are a sub-agent of {lead} (the lead). Protocol: terse English, findings first, no preamble, "
    "no questions back (state assumptions). End every reply with two lines: `FILES: <files you changed or none>` "
    "and `OPEN: <unresolved issues or none>`.")


class PolycrewError(RuntimeError):
    pass


def _max_s(a: dict[str, Any], pol: dict[str, Any]) -> float:
    """Hard cap in seconds (0 = none). An explicit per-call timeout still wins."""
    if a.get("timeout"):
        return float(a["timeout"])
    return float(pol["limits"].get("max_job_min") or 0) * 60


def _git_status(cwd: str) -> set[str] | None:
    try:
        r = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20,
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return {ln[3:].strip() for ln in r.stdout.splitlines() if len(ln) > 3}


class Engine:
    def __init__(self, store: Store | None = None):
        self.store = store or Store()
        self.agy = acp.AgyBackend()
        self.oc = opencode.OpenCodeBackend()
        self.cc = claude_peer.ClaudeBackend()
        self._session_locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._agy_lock = threading.Lock()  # one Antigravity turn at a time
        self.events: list[dict[str, Any]] = []  # recent events for the dashboard live feed
        self._act: dict[str, dict[str, Any]] = {}  # job id -> live activity (thoughts, tools, plan, text)
        self._act_lock = threading.Lock()
        self.listeners: list[Any] = []  # callables(ev, job, session), e.g. the Slack mirror

    # -- helpers -----------------------------------------------------------------------------------
    def _slock(self, sid: str) -> threading.Lock:
        with self._guard:
            return self._session_locks.setdefault(sid, threading.Lock())

    # -- live activity -----------------------------------------------------------------------------
    def _flush(self, a: dict[str, Any]) -> None:
        buf = a.get("buf")
        if buf and buf["text"]:
            a["seq"] += 1
            a["items"].append({"seq": a["seq"], "ts": buf["ts"], "kind": buf["kind"], "text": buf["text"]})
        a["buf"] = None

    def record(self, jid: str, kind: str, data: dict[str, Any]) -> None:
        """One activity item from a running peer. Text/thought chunks are merged until the kind changes."""
        with self._act_lock:
            a = self._act.setdefault(jid, {"seq": 0, "items": [], "buf": None, "last": 0.0})
            now = time.time()
            a["last"] = now
            if kind in ("thought", "text"):
                txt = str(data.get("text") or "")
                buf = a.get("buf")
                if buf and buf["kind"] == kind:
                    buf["text"] += txt
                else:
                    self._flush(a)
                    a["buf"] = {"kind": kind, "text": txt, "ts": now}
                return
            self._flush(a)
            a["seq"] += 1
            a["items"].append({"seq": a["seq"], "ts": now, "kind": kind, **data})
            del a["items"][:-3000]
            if len(self._act) > 40:
                for old in list(self._act)[:-40]:
                    self._act.pop(old, None)

    def activity(self, jid: str, after: int = 0) -> dict[str, Any]:
        j = self.store.get_job(jid)
        if not j:
            raise PolycrewError(f"unknown job {jid}")
        with self._act_lock:
            a = self._act.get(jid) or {"seq": 0, "items": [], "buf": None}
            self._flush(a)
            items = [x for x in a["items"] if x["seq"] > after]
            last = a["seq"]
        if not items and not after and j["status"] in ("done", "error"):
            # Daemon restarted since the job ran: rebuild a coarse view from what was stored.
            for m in self.store.messages(j["session_id"]):
                if m.get("job_id") != jid or m["role"] != "peer":
                    continue
                meta = m.get("meta") if isinstance(m.get("meta"), dict) else {}
                for i, t in enumerate(meta.get("tools") or [], 1):
                    items.append({"seq": i, "ts": m.get("ts") or 0, "kind": "tool", "tool_id": str(i),
                                  "title": t.get("title") or t.get("name") or "", "tool_kind": t.get("kind") or "",
                                  "status": t.get("status") or "", "paths": t.get("paths") or ([t["path"]] if t.get("path") else []),
                                  "command": t.get("command") or ""})
            last = len(items)
        return {"job_id": jid, "status": j["status"], "started": j.get("started"), "items": items, "last_seq": last}

    def _event(self, kind: str, **data: Any) -> None:
        ev = {"ts": time.time(), "kind": kind, **data}
        self.events.append(ev)
        del self.events[:-300]
        if kind in ("job_start", "job_done", "job_error") and self.listeners:
            job = self.store.get_job(data.get("job", ""))
            sess = self.store.get_session(data.get("session", ""))
            for cb in self.listeners:
                threading.Thread(target=cb, args=(ev, job, sess), daemon=True).start()

    def delete_session(self, sid: str) -> dict[str, Any]:
        sess = self.store.get_session(sid)
        if not sess:
            raise PolycrewError("no such conversation")
        jobs = self.store.job_ids(sid)
        if not self.store.delete_session(sid):
            raise PolycrewError("conversation is busy")
        for jid in jobs:
            (data_dir() / "outputs" / f"{jid}.touch").unlink(missing_ok=True)
        remote = "kept"  # Antigravity keeps its own copy; agy has no delete call we rely on
        if sess["peer"] == "opencode" and sess.get("remote_id"):
            try:
                self.oc.delete_session(sess["remote_id"], sess.get("cwd") or "")
                remote = "deleted"
            except Exception as exc:  # noqa: BLE001
                remote = f"failed: {type(exc).__name__}"
        return {"ok": True, "jobs": len(jobs), "remote": remote}

    def housekeep(self) -> dict[str, int]:
        keep = load_policy().get("retention") or {}
        closed = self.store.close_idle(float(keep.get("close_idle_days") or 0))
        deleted = 0
        for s in self.store.expired_sessions(float(keep.get("delete_days") or 0)):
            try:
                self.delete_session(s["id"])
                deleted += 1
            except PolycrewError:
                pass
        self.store.checkpoint()
        return {"closed": closed, "deleted": deleted}

    def other_limits(self, max_age: float = 600, force: bool = False) -> dict[str, Any]:
        """Claude Code and OpenCode figures for the dashboard. Never used for gating."""
        if force or self.store.kv_get("limits_opencode", max_age=min(max_age, 60)) is None:
            self.store.kv_set("limits_opencode", limits.read_opencode_usage())
        cc = self.store.kv_get("limits_claude") or {}
        if not cc.get("disable") and (force or self.store.kv_get("limits_claude", max_age=max_age) is None):
            new = limits.read_claude_usage()
            if new.get("error") and not new.get("disable") and cc.get("windows"):
                new = {**cc, "error": new["error"]}  # keep the last good figures, flagged stale
            elif not new.get("error"):
                new = {"windows": new, "read_at": time.time()}
            self.store.kv_set("limits_claude", new)
        return {"claude_code": self.store.kv_get("limits_claude") or {}, "opencode": self.store.kv_get("limits_opencode") or {}}

    def quota(self, max_age: float = 600, force: bool = False) -> dict[str, Any]:
        q = None if force else self.store.kv_get("quota", max_age=max_age)
        if q is None:
            last = self.store.kv_get("quota") or {}
            if self.store.kv_get("agy_suspended") or (not force and self.store.kv_get("quota_tried", max_age=600)):
                return last
            self.store.kv_set("quota_tried", True)
            try:
                q = acp.read_quota()
            except acp.AgySuspended as exc:
                self._suspend(str(exc))
                return last
            if q:
                self.store.kv_set("quota", q)
            else:
                q = last
        return q

    def _suspend(self, message: str) -> None:
        self.store.kv_set("agy_suspended", {"at": time.time(), "message": message})
        agy = getattr(self, "agy", None)
        if agy:
            agy.close()

    def agy_usage(self, pol: dict[str, Any] | None = None) -> dict[str, Any]:
        day = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        return {"today": self.store.count_jobs(("gemini", "agy-claude"), day),
                "max": int((pol or load_policy())["antigravity"]["max_jobs_per_day"]),
                "suspended": self.store.kv_get("agy_suspended")}

    def _check_suspended(self) -> None:
        s = self.store.kv_get("agy_suspended")
        if s:
            raise PolycrewError("Antigravity calls are stopped: Google returned an account-suspension error "
                             f"({s.get('message')}). Do not retry. Tell the user; they alone may clear it with "
                             "`polycrew_entry.py agy-unblock` after their access is restored.")

    def _gate(self, peer: str, pol: dict[str, Any]) -> None:
        g = pol["gates"]
        if peer == "opencode":
            return
        if peer == "claude":
            if not claude_peer.available():
                raise PolycrewError("claude peer refused: the claude CLI is not on PATH.")
            cap = int((pol.get("claude") or {}).get("max_jobs_per_day", 20))
            day = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))  # since local midnight, like Antigravity
            if self.store.count_jobs(("claude",), day) >= cap:
                raise PolycrewError(f"claude peer refused: daily cap {cap} reached (claude.max_jobs_per_day).")
            return
        self._check_suspended()
        use = self.agy_usage(pol)
        if use["today"] >= use["max"]:
            raise PolycrewError(f"{peer} refused: {use['today']}/{use['max']} Antigravity jobs used today. "
                             "Do it yourself or use opencode.")
        hours = float(pol["antigravity"]["claude_quota_max_age_hours" if peer == "agy-claude" else "quota_max_age_hours"])
        q = self.quota(max_age=hours * 3600)
        self._check_suspended()
        pool = "claude" if peer == "agy-claude" else "gemini"
        p = q.get(pool) or {}
        weekly = (p.get("weekly") or {}).get("pct")
        five = (p.get("5h") or {}).get("pct")
        if peer == "agy-claude":
            if weekly is None or weekly < g["agy_claude_min_weekly_pct"]:
                raise PolycrewError(f"agy-claude refused: Claude pool weekly {weekly}% < {g['agy_claude_min_weekly_pct']}% (emergency-only rule).")
            if five is not None and five < g["agy_claude_min_5h_pct"]:
                raise PolycrewError(f"agy-claude refused: Claude pool 5h {five}% < {g['agy_claude_min_5h_pct']}%.")
        else:
            if five is not None and five < g["gemini_min_5h_pct"]:
                raise PolycrewError(f"gemini refused: Gemini 5h quota {five}% (resets {(p.get('5h') or {}).get('reset')}). Use opencode or wait.")
            if weekly is not None and weekly < g["gemini_min_weekly_pct"]:
                raise PolycrewError(f"gemini refused: Gemini weekly quota {weekly}%.")

    def _resolve(self, peer: str, level: str, pol: dict[str, Any]) -> tuple[str, str]:
        """Return (model, variant). Variant only applies to opencode; agy encodes effort in the model id."""
        if peer == "claude":
            c = pol.get("claude") or {}
            return str(c.get(level) or c.get("std") or "opus"), str((c.get("effort") or {}).get(level) or "high")
        if peer in ("gemini", "agy-claude"):
            avail = set(self.store.kv_get("agy_models") or [])
            return resolve_agy_model(peer, level, pol, avail or None), ""
        reg = self.store.kv_get("opencode_models") or {}
        oc = pol["opencode"]
        byok = set(oc.get("byok_providers") or [])
        order = list(dict.fromkeys((oc.get("level_models") or {}).get(level, []) + oc["models"]))
        for m in order:
            if not opencode_allowed(m, pol):
                continue
            if m.partition("/")[0] in byok:
                if not user_env(f"{m.partition('/')[0].upper()}_API_KEY"):
                    continue
                return m, ""
            if reg and (m not in reg or not reg[m].get("free")):
                continue
            variants = (reg.get(m) or {}).get("variants") or []
            want = pol["opencode"]["variant"].get(level, "high")
            if variants and want not in variants:
                want = "high" if "high" in variants else (variants[-1] if variants else "")
            return m, want
        raise PolycrewError("no allowed OpenCode model is currently available (free registry check / BYOK key missing)")

    # -- public API --------------------------------------------------------------------------------
    def submit(self, a: dict[str, Any]) -> dict[str, Any]:
        pol = load_policy()
        peer = str(a.get("peer") or "gemini")
        if peer not in PEERS:
            raise PolycrewError(f"peer must be one of {PEERS}")
        lead = str(a.get("lead") or "claude")
        if lead not in LEADS:
            raise PolycrewError(f"lead must be one of {LEADS}")
        if peer in LEAD_OWN[lead]:
            raise PolycrewError(f"{peer} is {LEAD_NAME[lead]} itself; use your own subagents or another peer.")
        if peer not in (pol.get("peers") or {}).get("enabled", PEERS):
            raise PolycrewError(f"{peer} is disabled in settings (peers.enabled). Do it yourself or use an enabled peer.")
        if not peer_installed(peer):
            raise PolycrewError(f"{peer} needs the `{PEER_BIN[peer]}` command, which is not installed on this machine. "
                                "Do it yourself or use another peer.")
        level = str(a.get("level") or "std")
        if level not in LEVELS:
            raise PolycrewError(f"level must be one of {LEVELS}")
        prompt = str(a.get("prompt") or "").strip()
        cwd = str(a.get("cwd") or "").strip()
        if not prompt or not cwd or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            raise PolycrewError("prompt and an existing absolute cwd are required")
        if len(prompt) > pol["limits"]["max_prompt_chars"]:
            raise PolycrewError(f"prompt is {len(prompt)} chars; limit {pol['limits']['max_prompt_chars']}. Pass file paths instead of contents.")
        mode = "rw" if a.get("edit") else "ro"
        scope = [str(s) for s in (a.get("scope") or [])] if mode == "rw" else []
        if mode == "rw" and not scope:
            raise PolycrewError("edit=true needs an explicit scope (files/dirs relative to cwd)")
        root = norm_path(cwd)
        for s in scope:
            if os.pathsep in s or not is_within(norm_path(os.path.join(cwd, s)), root):
                raise PolycrewError(f"scope entry {s!r} must be a file or folder inside cwd")
        label = str(a.get("label") or "main").strip()[:60]
        category = str(a.get("category") or "other")
        claude_session = str(a.get("claude_session") or "")
        if mode == "rw":
            want = [norm_path(os.path.join(cwd, s)) for s in scope]
            for lk in self.store.active_locks():
                if any(paths_overlap(w, lk["path_norm"]) for w in want):
                    raise PolycrewError(f"{lk['path_raw']} is being edited by job {lk['job_id']} ({lk['owner']}); "
                                     "wait for it or pick a scope that does not overlap.")
        self._gate(peer, pol)
        model, variant = self._resolve(peer, level, pol)
        if a.get("model"):
            model = str(a["model"])
            if model.startswith("-") or not re.fullmatch(r"[A-Za-z0-9._:/@\[\]#-]+", model):
                raise PolycrewError(f"model {model!r} is not a valid model id")
            if peer == "opencode" and not opencode_allowed(model, pol):
                raise PolycrewError(f"{model} is not allowed (not on the opencode allowlist, or trains on or logs your data)")

        sess = None if a.get("fresh") else self.store.find_session(peer, claude_session, label, cwd,
                                                                   pol["limits"]["session_idle_hours"])
        if sess is None:
            sess = self.store.create_session(peer, claude_session, label, cwd, model)
        elif sess.get("claude_session") != claude_session and claude_session:
            self.store.update_session(sess["id"], claude_session=claude_session)

        jid = self.store.create_job(sess["id"], peer, mode, level, model, prompt, category)
        t = threading.Thread(target=self._run_job, name=f"job-{jid}", daemon=True,
                             args=(jid, sess, peer, mode, scope, model, variant, prompt, cwd, _max_s(a, pol), pol),
                             kwargs={"lead": lead})
        t.start()
        return {"job_id": jid, "session_id": sess["id"], "peer": peer, "model": model + (f"#{variant}" if variant else ""),
                "label": label, "new_session": sess["turns"] == 0}

    def _run_job(self, jid: str, sess: dict[str, Any], peer: str, mode: str, scope: list[str], model: str,
                 variant: str, prompt: str, cwd: str, timeout: float, pol: dict[str, Any],
                 author: str = "claude", lead: str = "claude") -> None:
        sid = sess["id"]
        sess = self.store.get_session(sid) or sess  # fresh remote_id/turns if a queued turn ran first
        # one turn at a time per conversation, and one Antigravity turn at a time overall
        with self._slock(sid), (contextlib.nullcontext() if peer in ("opencode", "claude") else self._agy_lock):
            self.store.update_job(jid, status="running", started=time.time())
            self.store.update_session(sid, status="busy")
            self._event("job_start", job=jid, session=sid, peer=peer)
            abs_scope = [os.path.abspath(os.path.join(cwd, s)) for s in scope]
            if mode == "rw":
                # lock owner must differ from the interactive agent name, or that agent could edit the scope
                self.store.add_locks(jid, "claude-peer" if peer == "claude" else peer, abs_scope,
                                     ttl=(timeout or 24 * 3600) + 120)
            touch = str(data_dir() / "outputs" / f"{jid}.touch")
            os.makedirs(os.path.dirname(touch), exist_ok=True)
            before = _git_status(cwd) if mode == "rw" else None
            first = (sess.get("turns") or 0) == 0
            text = prompt
            if first:
                text = PEER_HEADER.replace("{lead}", LEAD_NAME.get(lead, lead)) + f"\n\n{prompt}"
            if mode == "rw":
                text += f"\n\n[polycrew] EDIT MODE. You may modify only: {'; '.join(scope)}. No git commit/push."
            if author == "claude":
                self.store.add_message(sid, "claude", prompt, jid, {"mode": mode, "model": model, "lead": lead})
            watch = Watch(float(pol["limits"]["idle_timeout_min"]) * 60, timeout)
            act = lambda k, d: self.record(jid, k, d)  # noqa: E731
            try:
                if peer == "claude":
                    out = self.cc.run(sess.get("remote_id"), cwd, model, variant, text, watch, mode, abs_scope, touch,
                                      on_event=act)
                elif peer == "opencode":
                    out = self.oc.run(sess.get("remote_id"), cwd, model, variant, text, watch, mode, scope,
                                      title=f"polycrew:{sess.get('label')}", on_event=act)
                else:
                    self._check_suspended()
                    out = self.agy.run(sess.get("remote_id"), cwd, model, text, watch, mode, abs_scope, touch,
                                       on_event=act)
                if peer not in ("opencode", "claude") and len(out.get("text") or "") < 600:  # long replies may quote such text
                    acp.check_suspended(out.get("text") or "")
                changed = self._changes(cwd, before, touch, out.get("tools") or [], scope)
                result = redact(out.get("text") or "")
                self.store.add_message(sid, "peer", result, jid, {"usage": out.get("usage"), "tools": out.get("tools")})
                ctx_end = int(out.get("context_used") or 0)
                fresh_remote = not sess.get("remote_id") or out.get("remote_id") != sess.get("remote_id")
                ctx_start = savings.baseline(self.store, peer) if fresh_remote else int(sess.get("context_tokens") or 0)
                est_fields: dict[str, Any] = {}
                if author == "claude":
                    delivered = result[:pol["limits"]["max_return_chars"]]
                    est = savings.estimate(text, delivered, ctx_start, ctx_end, written=prompt)
                    est_fields = {"ctx_start": ctx_start, "ctx_end": ctx_end, "avoided": est["avoided"],
                                  "claude_cost": est["claude_cost"]}
                    if fresh_remote and ctx_end:
                        savings.learn_baseline(self.store, peer, ctx_end - savings.est_tokens(text)
                                               - savings.est_tokens(result))
                self.store.update_session(sid, remote_id=out.get("remote_id"), turns=(sess.get("turns") or 0) + 1,
                                          status="idle", model=model, context_tokens=ctx_end)
                self.store.update_job(jid, status="done", finished=time.time(), result=result,
                                      changed=json.dumps(changed, ensure_ascii=False),
                                      usage=json.dumps(out.get("usage") or {}), **est_fields)
                self._event("job_done", job=jid, session=sid)
            except Exception as exc:  # noqa: BLE001 - report every failure to Claude
                msg = f"{type(exc).__name__}: {exc}"
                if peer not in ("opencode", "claude") and not isinstance(exc, PolycrewError) and acp.SUSPENDED_RE.search(msg):
                    self._suspend(" ".join(str(exc).split())[:300])
                self.store.add_message(sid, "system", f"error: {msg}", jid)
                self.store.update_session(sid, status="idle")
                # Claude still wrote the prompt and reads the error: a failed delegation is a pure loss.
                err_cost = {"avoided": 0, "claude_cost": savings.cost(prompt, msg[:2000])} if author == "claude" else {}
                self.store.update_job(jid, status="error", finished=time.time(), error=redact(msg)[:2000], **err_cost)
                self._event("job_error", job=jid, session=sid, error=msg[:300])
                with open(data_dir() / "engine-errors.log", "a", encoding="utf-8") as f:
                    f.write(f"--- {time.ctime()} {jid}\n{traceback.format_exc()}\n")
            finally:
                if mode == "rw":
                    self.store.release_locks(jid)

    @staticmethod
    def _changes(cwd: str, before: set[str] | None, touch: str, tools: list[dict[str, Any]], scope: list[str]) -> dict[str, Any]:
        written: set[str] = set()
        commands: list[str] = []
        if os.path.exists(touch):
            for ln in open(touch, encoding="utf-8", errors="replace"):
                kind, _, val = ln.rstrip("\n").partition("\t")
                (written.add if kind == "W" else commands.append)(val)  # type: ignore[arg-type]
        for t in tools:
            if t.get("kind") == "edit" and t.get("path") and t.get("status") == "completed" and os.path.exists(t["path"]):
                written.add(t["path"])
        after = _git_status(cwd) if before is not None else None
        git_changed = sorted(after - before) if (after is not None and before is not None) else []
        scope_abs = [norm_path(os.path.join(cwd, s)) for s in scope]
        outside = [p for p in git_changed if scope_abs and not any(
            is_within(norm_path(os.path.join(cwd, p)), s) for s in scope_abs)]
        return {"written": sorted(written), "git_new_changes": git_changed, "outside_scope": outside,
                "commands": commands[:20]}

    def wait(self, jid: str, timeout: float) -> dict[str, Any]:
        end = time.time() + timeout
        while time.time() < end:
            j = self.store.get_job(jid)
            if not j:
                raise PolycrewError(f"unknown job {jid}")
            if j["status"] in ("done", "error"):
                return self.report(j)
            time.sleep(0.5)
        j = self.store.get_job(jid) or {}
        return {"job_id": jid, "status": j.get("status", "unknown"), "note": "still running; call wait again"}

    def report(self, j: dict[str, Any]) -> dict[str, Any]:
        pol = load_policy()
        out: dict[str, Any] = {"job_id": j["id"], "status": j["status"], "peer": j["peer"], "model": j["model"],
                               "session_id": j["session_id"]}
        if j["status"] == "error":
            out["error"] = j["error"]
            return out
        result = j.get("result") or ""
        cap = pol["limits"]["max_return_chars"]
        if len(result) > cap:
            path = data_dir() / "outputs" / f"{j['id']}.md"
            path.write_text(result, encoding="utf-8")
            result = result[:cap] + f"\n...[truncated {len(result) - cap} chars; full text: {path}]"
        out["result"] = result
        if j.get("changed"):
            ch = json.loads(j["changed"])
            if any(ch.values()):
                out["changes"] = ch
        # Messages the user typed into this conversation from the dashboard since Claude's last turn.
        msgs = self.store.messages(j["session_id"])
        claude_ids = [m["id"] for m in msgs if m["role"] == "claude"]
        prev_claude = claude_ids[-2] if len(claude_ids) >= 2 else 0
        notes = [m["text"] for m in msgs if m["role"] == "user" and m["id"] > prev_claude]
        if notes:
            out["user_interjections"] = notes[-5:]
        if j.get("claude_cost") is not None:
            net = int(j.get("avoided") or 0) - int(j["claude_cost"])
            out["saving_estimate"] = {"avoided_tokens": j.get("avoided"), "claude_cost": j["claude_cost"], "net": net}
            if net <= 0:
                out["saving_note"] = ("Estimated net <= 0: this delegation likely cost your quota more than it saved. "
                                      "Do similar tasks yourself.")
        out["rate_hint"] = "After checking the result, call crew_rate(job_id, outcome=ok|fixed|redo)."
        return out

    def rate(self, jid: str, outcome: str, note: str = "") -> dict[str, Any]:
        if outcome not in ("ok", "fixed", "redo"):
            raise PolycrewError("outcome must be ok, fixed or redo")
        if not self.store.get_job(jid):
            raise PolycrewError(f"unknown job {jid}")
        self.store.update_job(jid, outcome=outcome, outcome_note=note[:500])
        return {"ok": True}

    def interject(self, sid: str, text: str) -> dict[str, Any]:
        """User typed into a conversation from the dashboard: run one turn as the user."""
        sess = self.store.get_session(sid)
        if not sess:
            raise PolycrewError(f"unknown session {sid}")
        pol = load_policy()
        self.store.add_message(sid, "user", text)
        model, variant = sess["model"], ""
        if sess["peer"] in ("opencode", "claude"):
            _, variant = self._resolve(sess["peer"], "std", pol)
        prompt = f"[polycrew] Message from the human user (not the lead agent): {text}"
        jid = self.store.create_job(sid, sess["peer"], "ro", "std", model, prompt, "other")
        threading.Thread(target=self._run_job, daemon=True,
                         args=(jid, sess, sess["peer"], "ro", [], model, variant, prompt, sess["cwd"],
                               _max_s({}, pol), pol, "user")).start()
        return {"job_id": jid}

    def close(self) -> None:
        self.cc.close()
        self.agy.close()
        self.oc.close()
