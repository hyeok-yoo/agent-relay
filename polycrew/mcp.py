"""MCP stdio server for the lead agent (Claude Code or Antigravity, set by `polycrew mcp --lead`). Thin daemon client."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

from . import __version__
from .daemon import api, ensure_daemon
from .engine import PolycrewError
from .policy import LEAD_NAME, LEAD_OWN, load_policy, peer_installed
from .util import HAS_SLACK, entry_cmd

VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}

ASK_TEMPLATE = (
    "Hand a task to another agent over a PERSISTENT conversation: same `label` = same conversation, which remembers "
    "earlier turns (no need to repeat context). Goals: save your own quota and get an independent view from other models. "
    "DEFAULT IS TO DO THE WORK YOURSELF. Each call has a fixed cost (~18k input tokens on the peer, ~1 min for a new "
    "conversation, plus your own prompt-writing and result-reading). Delegate only when (1) you would otherwise "
    "pull roughly 30k+ tokens of local files/logs/docs into your own context, (2) an independent view of a LARGE "
    "plan or diff is genuinely needed (never for small changes), or (3) your own quota is nearly exhausted. If unsure, "
    "do it yourself. Antigravity peers (gemini, agy-claude) share a daily job cap and run one at a time: put everything "
    "into ONE prompt and reuse the same label instead of sending several small jobs. Do NOT delegate because another model seems smarter; route by this table and by crew_status' "
    "scorecard.\n"
    "{peers}"
    "Keep for yourself: design decisions, work needing this conversation's context, final review, secrets/NDA, "
    "destructive or irreversible actions.\n"
    "level: std (default; high effort) | deep (hardest multi-step only; xhigh/max) | light (trivial bulk; big model "
    "at low effort). Write prompts in terse English; pass file paths, not file contents.\n"
    "edit=true requires scope; scope paths are locked against your own edits while the job runs; check `git diff` "
    "after. wait = seconds to block (default 300). For long jobs pass wait=0, then run `"
    f"{entry_cmd()} wait <job_id>` as a background Bash command and keep working."
)



def _models(pol: dict[str, Any], peer: str) -> str:
    p = pol.get(peer) or {}
    return ", ".join(f"{lv}={p[lv]}" for lv in ("light", "std", "deep") if p.get(lv)) or "unconfigured"


LEAD = "claude"  # set by serve(): which agent this MCP server answers to


def offered(pol: dict[str, Any], lead: str) -> list[str]:
    """Peers crew_ask may name: enabled in settings (an empty list means none, as in the engine), not the lead
    itself, and installed on this machine."""
    enabled = (pol.get("peers") or {}).get("enabled", ["gemini", "agy-claude", "opencode", "claude"]) or []
    return [p for p in ("gemini", "claude", "opencode", "agy-claude")
            if p in enabled and p not in LEAD_OWN.get(lead, set()) and peer_installed(p)]


def peer_lines(pol: dict[str, Any], lead: str = "claude") -> str:
    """Peer table built from the live policy, so model changes accepted via crew_registry show up without edits."""
    oc = pol.get("opencode") or {}
    deep_oc = ", ".join((oc.get("level_models") or {}).get("deep") or []) or "same chain"
    gates = pol.get("gates") or {}
    c = pol.get("claude") or {}
    agy_claude = (f"EMERGENCY ONLY when your own Claude quota is nearly gone; polycrew refuses unless that pool has "
                  f">={gates.get('agy_claude_min_weekly_pct', 50)}% weekly left.") if lead == "claude" else (
        "a Claude-family second opinion on your own Antigravity quota (same pool as you); polycrew refuses below "
        f"{gates.get('agy_claude_min_weekly_pct', 50)}% weekly left.")
    lines = {
        "gemini": (f"peer=gemini (Antigravity; {_models(pol, 'gemini')}; long context, web): read/summarize big files, "
                   "logs, docs; image/PDF reading (NOT ordinary web search: do that yourself); independent review of "
                   "your plan or diff.\n"),
        "claude": (f"peer=claude (Claude Code on the user's Claude plan; light={c.get('light')}, std={c.get('std')}, "
                   f"deep={c.get('deep')}; daily cap {c.get('max_jobs_per_day', 20)}): independent review from another "
                   "model family, careful code changes, hard debugging. File tools only (Read/Grep/Glob; Edit/Write "
                   "with edit=true).\n"),
        "opencode": (f"peer=opencode (std/light fallback chain: {', '.join(oc.get('models') or []) or 'unconfigured'}; "
                     f"deep: {deep_oc}; free tiers may retain data): mechanical work with a clear spec - tests, "
                     "boilerplate, repetitive refactors, docs. Never secrets or NDA material.\n"),
        "agy-claude": f"peer=agy-claude (Claude on the Antigravity quota; {_models(pol, 'agy-claude')}): {agy_claude}\n",
    }
    return "".join(lines[p] for p in offered(pol, lead))


def ask_desc() -> str:
    try:
        pol = load_policy()
    except Exception:  # noqa: BLE001 - a broken policy file must not break tools/list
        pol = {}
    return ASK_TEMPLATE.replace("{peers}", peer_lines(pol, LEAD))


def ask_tool() -> dict[str, Any] | None:
    """crew_ask with only the peers usable here, or None when there are none (memory and history still work)."""
    try:
        pol = load_policy()
    except Exception:  # noqa: BLE001
        pol = {}
    peers = offered(pol, LEAD)
    if not peers:
        return None
    t = json.loads(json.dumps(TOOLS[0]))
    t["description"] = ask_desc()
    t["inputSchema"]["properties"]["peer"]["enum"] = peers
    return t


TOOLS: list[dict[str, Any]] = [
    {"name": "crew_ask", "description": "", "inputSchema": {"type": "object", "properties": {
        "peer": {"type": "string", "enum": ["gemini", "claude", "opencode", "agy-claude"]},
        "prompt": {"type": "string"},
        "cwd": {"type": "string", "description": "Absolute workspace path."},
        "label": {"type": "string", "description": "Conversation name, e.g. 'review-auth'. Default 'main'."},
        "category": {"type": "string", "enum": ["review", "research", "read", "code", "test", "docs", "plan", "other"]},
        "level": {"type": "string", "enum": ["std", "deep", "light"], "default": "std"},
        "edit": {"type": "boolean", "default": False},
        "scope": {"type": "array", "items": {"type": "string"}, "description": "edit=true: files/dirs relative to cwd."},
        "wait": {"type": "integer", "default": 300},
        "fresh": {"type": "boolean", "default": False, "description": "Start a new conversation for this label."},
        "model": {"type": "string", "description": "Explicit model id override (rare)."},
    }, "required": ["peer", "prompt", "cwd"]}},
    {"name": "crew_wait", "description": "Get a job's result, blocking up to `wait` seconds.",
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}, "wait": {"type": "integer", "default": 300}},
                     "required": ["job_id"]}},
    {"name": "crew_rate", "description": (
        "Record how a delegated result held up after you checked it: ok (used as-is), fixed (needed your edits), "
        "redo (unusable). Feeds the per-model scorecard that routing decisions must rely on. Costs ~nothing; always do it."),
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"},
                                                      "outcome": {"type": "string", "enum": ["ok", "fixed", "redo"]},
                                                      "note": {"type": "string"}}, "required": ["job_id", "outcome"]}},
    {"name": "crew_status", "description": (
        "Quota left (Antigravity Gemini/Claude pools), running jobs, conversations, locks, pending model changes, and "
        "the scorecard. Scorecard per peer/model/category: acceptance (ok/fixed/redo) and ESTIMATED lead-quota "
        "savings (avg_avoided = tokens you did not have to read, avg_cost = your cost of delegating, net_total = "
        "sum after rework over RATED jobs only, net_unrated = unproven rest; negative means delegating that kind of task wasted your quota - stop doing it)."),
     "inputSchema": {"type": "object", "properties": {"refresh_quota": {"type": "boolean", "default": False}}}},
    {"name": "crew_approve", "description": (
        "INTERNAL permission-prompt handler for phone (Slack) sessions, wired via --permission-prompt-tool. "
        "Never call this yourself."),
     "inputSchema": {"type": "object", "properties": {"tool_name": {"type": "string"}, "input": {"type": "object"},
                                                      "tool_use_id": {"type": "string"}}, "required": ["tool_name", "input"]}},
    {"name": "crew_config", "description": (
        "Read or change polycrew settings (quota gates, daily caps, timeouts, model per level, safety). "
        "action=get lists every setting with its current value, default and meaning; set changes one (validated); "
        "reset restores the default. Change settings only when the user asks or after crew_registry shows a better "
        "model; say what you changed and why. sharing.*, security.*, peers.*, opencode.byok_providers, opencode.blocked_substrings and retention.delete_days are the user's to change: you cannot set them."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["get", "set", "reset"], "default": "get"},
         "key": {"type": "string", "description": "Dotted key, e.g. gates.gemini_min_5h_pct or gemini.std."},
         "value": {"description": "New value for set (number, bool, string, or array for list settings)."}}}},
    {"name": "crew_sync", "description": (
        "Shared instructions across agents (Claude Code, Antigravity, OpenCode). action=status shows each agent's "
        "file state (in-sync / edited / stale / conflict); sync carries the one edited side to the others; "
        "use=<source|agent> resolves a conflict by keeping that side. Put agent-specific text in "
        "<!-- only: claude --> ... <!-- /only --> blocks of the shared source."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["status", "sync"], "default": "status"},
         "use": {"type": "string", "enum": ["source", "claude", "antigravity", "opencode"]},
         "adopt": {"type": "array", "items": {"type": "string", "enum": ["claude", "antigravity", "opencode"]},
                   "description": "Take over these agents' existing unmanaged files (backed up first). Only when the user agrees."},
         "dry_run": {"type": "boolean", "default": False}}}},
    {"name": "crew_memory", "description": (
        "Shared memory with your other agents: one note per topic. list = index; read name -> body + sha; "
        "search query; write name body [description] [agents] (pass sha from read to update an existing note; "
        "a changed sha means another agent edited it: read again and merge); delete name sha (goes to trash). "
        "Save durable facts about the user, their preferences and their projects, not task logs. Never secrets."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["list", "read", "search", "write", "delete"], "default": "list"},
         "name": {"type": "string"}, "query": {"type": "string"}, "body": {"type": "string"},
         "description": {"type": "string", "description": "One line shown in the index."},
         "agents": {"type": "array", "items": {"type": "string", "enum": ["claude", "antigravity", "opencode"]},
                    "description": "Limit who sees the note; omit for all."},
         "sha": {"type": "string"}}}},
    {"name": "crew_history", "description": (
        "Your conversations with the OTHER agent (Claude Code or Antigravity). recent = latest ones in this "
        "project (pass cwd); read source id [last] = the last exchanges of one conversation; search query. Use it "
        "when the user refers to work done in the other agent or you continue the same project."),
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["recent", "read", "search"], "default": "recent"},
         "source": {"type": "string", "enum": ["claude", "antigravity"], "description": "Default: the other agent."},
         "id": {"type": "string"}, "query": {"type": "string"}, "cwd": {"type": "string"},
         "last": {"type": "integer", "default": 6}}}},
    {"name": "crew_registry", "description": "Model registry and detected changes (new/removed models, free-model churn, score moves). Use mark_reviewed=true after reviewing.",
     "inputSchema": {"type": "object", "properties": {"mark_reviewed": {"type": "boolean", "default": False}}}},
]


def _compact_status(s: dict[str, Any], score: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "quota": s.get("quota"), "quota_age_s": s.get("quota_age_s"),
        "running": [{k: j.get(k) for k in ("id", "peer", "model", "status", "mode")} for j in s.get("running", [])],
        "sessions": [{k: x.get(k) for k in ("id", "peer", "label", "model", "turns", "status", "context_tokens")}
                     for x in s.get("sessions", [])[:12] if x.get("status") != "closed"],
        "locks": [{k: x.get(k) for k in ("path_raw", "job_id", "owner")} for x in s.get("locks", [])],
        "pending_model_changes": s.get("pending_changes"), "scorecard": score,
    }


def memory_tool(a: dict[str, Any], lead: str) -> Any:
    from . import memory
    if not memory.config()["enabled"]:
        raise PolycrewError("shared memory is off (setting sharing.memory); the user turns it on")
    act = a.get("action") or "list"
    try:
        if act == "list":
            return memory.entries(lead)
        if act == "read":
            return memory.read(str(a.get("name") or ""), lead)
        if act == "search":
            return memory.search(str(a.get("query") or ""), lead)
        if act == "write":
            return memory.write(str(a.get("name") or ""), str(a.get("body") or ""), lead, a.get("description"),
                                a.get("agents"), a.get("sha"))
        if act == "delete":
            return memory.delete(str(a.get("name") or ""), lead, str(a.get("sha") or ""))
    except memory.MemoryError_ as exc:
        raise PolycrewError(str(exc)) from None
    raise PolycrewError(f"unknown action {act}")


def history_tool(a: dict[str, Any], lead: str) -> Any:
    from . import history
    if not (load_policy().get("sharing") or {}).get("history"):
        raise PolycrewError("conversation sharing is off (setting sharing.history); the user turns it on")
    src = str(a.get("source") or ("antigravity" if lead == "claude" else "claude"))
    act = a.get("action") or "recent"
    try:
        if act == "recent":
            return history.recent(src, a.get("cwd") or None, limit=10)
        if act == "read":
            return history.read(src, str(a.get("id") or ""), last=int(a.get("last") or 6))
        if act == "search":
            return history.search(str(a.get("query") or ""), src, a.get("cwd") or None)
    except ValueError as exc:
        raise PolycrewError(str(exc)) from None
    raise PolycrewError(f"unknown action {act}")


def call_tool(name: str, a: dict[str, Any]) -> Any:
    if os.environ.get("POLYCREW_ACTIVE") == "1":
        raise PolycrewError("nested delegation is not allowed (this agent is itself a polycrew sub-agent)")
    if name == "crew_memory":
        return memory_tool(a, LEAD)
    if name == "crew_history":
        return history_tool(a, LEAD)
    if name == "crew_sync":
        from . import sync
        if (a.get("action") or "status") == "status":
            return sync.status()
        return sync.sync(use=a.get("use"), adopt=a.get("adopt"), dry_run=bool(a.get("dry_run")))
    ensure_daemon()
    if name == "crew_ask":
        a = dict(a)
        a["claude_session"] = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("POLYCREW_LEAD_SESSION") or ""
        a["lead"] = LEAD
        wait = int(a.get("wait") if a.get("wait") is not None else 300)
        a["wait"] = wait
        return api("POST", "/api/ask", a, timeout=wait + 60)
    if name == "crew_wait":
        w = int(a.get("wait") or 300)
        from urllib.parse import quote
        return api("GET", f"/api/job/{quote(str(a['job_id']), safe='')}?wait={w}", timeout=w + 30)
    if name == "crew_rate":
        return api("POST", "/api/rate", a)
    if name == "crew_approve":
        sid = os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
        return api("POST", "/api/approval", {"claude_session": sid, "tool_name": a.get("tool_name"),
                                             "input": a.get("input") or {}, "timeout": 600}, timeout=660)
    if name == "crew_status":
        if a.get("refresh_quota"):
            api("POST", "/api/quota/refresh", {}, timeout=120)
        return _compact_status(api("GET", "/api/status"), api("GET", "/api/scorecard"))
    if name == "crew_config":
        act = a.get("action") or "get"
        if act == "get":
            from . import settings
            return settings.as_text()
        return api("POST", "/api/config" + ("/reset" if act == "reset" else ""),
                   {"key": a.get("key"), "value": a.get("value"), "by": "agent"})
    if name == "crew_registry":
        reg = api("GET", "/api/registry")
        if a.get("mark_reviewed"):
            api("POST", "/api/changes/reviewed", {})
        oc = reg.get("opencode_models") or {}
        pol = load_policy()
        scores = reg.get("scores") or {}
        current = {f"{p}.{lv}": (pol.get(p) or {}).get(lv) for p in ("gemini", "agy-claude", "claude")
                   for lv in ("light", "std", "deep")}
        current["opencode.models"] = pol["opencode"]["models"]
        return {"current_routing": current,
                "agy_models": reg.get("agy_models"),
                "opencode_free": {k: v.get("variants") for k, v in oc.items() if v.get("free")},
                "pending_changes": reg.get("pending_changes"),
                "scores": {k: v for k, v in scores.items()
                           if any(k.split("/")[-1].split("-high")[0] in str(m) for m in current.values()) or len(scores) <= 40},
                "scorecard": api("GET", "/api/scorecard"),
                "how_to_decide": (
                    "Move a routing slot to a new model only if it is available above, is at least as strong on the public "
                    "scores (or is the same family's successor), and the scorecard gives no reason to doubt it. Keep effort "
                    "suffixes consistent with the slot (light=low effort of a big model, std=high, deep=highest). Apply with "
                    "crew_config action=set key=<slot> value=<model id>; for OpenCode edit opencode.models order. Never "
                    "add a free model that may train on input unless the user agreed. Then call crew_registry "
                    "mark_reviewed=true and tell the user in one line what you changed and why (or that nothing changed).")}
    raise PolycrewError(f"unknown tool {name}")


def _send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve(lead: str = "claude") -> int:
    global LEAD
    LEAD = lead if lead in LEAD_NAME else "claude"
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        rid, method = msg.get("id"), str(msg.get("method") or "")
        params = msg.get("params") or {}
        if rid is None:
            continue
        try:
            if method == "initialize":
                v = params.get("protocolVersion")
                _send({"jsonrpc": "2.0", "id": rid, "result": {
                    "protocolVersion": v if v in VERSIONS else "2025-06-18",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "polycrew", "version": __version__}}})
            elif method == "ping":
                _send({"jsonrpc": "2.0", "id": rid, "result": {}})
            elif method == "tools/list":
                ask = ask_tool()
                _send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [*([ask] if ask else []), *(
                    t for t in TOOLS[1:] if HAS_SLACK or t["name"] != "crew_approve")]}})
            elif method == "tools/call":
                try:
                    out = call_tool(str(params.get("name")), params.get("arguments") or {})
                    text, err = json.dumps(out, ensure_ascii=False, indent=1), False
                except PolycrewError as exc:
                    text, err = f"polycrew error: {exc}", True
                except Exception as exc:  # noqa: BLE001
                    text, err = f"polycrew internal error: {type(exc).__name__}: {exc}", True
                _send({"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": err}})
            else:
                _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method}"}})
        except Exception as exc:  # noqa: BLE001
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(exc)}})
    return 0
