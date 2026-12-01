"""Dashboard with made-up data on 127.0.0.1:47899. No daemon, no token, no real conversations.

/?empty=1 shows the first-run state. Posts are accepted and only change the in-memory data.
"""
import json
import pathlib
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = pathlib.Path(__file__).resolve().parent.parent / "relay" / "dashboard.html"
T = time.time()
EMPTY = False


def sess(i, peer, label, project, title, ago, status="idle", **k):
    return {"id": f"s{i}", "peer": peer, "label": label, "project": project, "project_key": project, "claude_title": title,
            "claude_session": f"c-{title}", "cwd": f"C:\\Users\\me\\Downloads\\{project}", "model": k.pop("model", "gemini-4-neon-high"),
            "updated": T - ago, "turns": 2, "status": status, "context_tokens": 48211, "from_slack": False, **k}


SESS = [
    sess(1, "gemini", "perf-floor3d", "HA", "Dashboard dark mode and card performance", 40, "busy"),
    sess(2, "gemini", "perf-cards", "HA", "Dashboard dark mode and card performance", 900),
    sess(3, "opencode", "unit-tests", "agent-relay", "Multi-agent task routing", 7000, model="deepseek-v4.1-flash-free"),
    sess(4, "agy-claude", "design-second-opinion", "agent-relay", "Multi-agent task routing", 90000, model="claude-opus-5-5-high"),
    sess(5, "gemini", "logs", "image-pipeline", "", 180000),
    sess(6, "opencode", "old-docs", "HA", "Clean up last month's docs", 800000, "closed"),
]
LONG = """**Assumptions**: Primary deployment uses `PLAN_A` (~12 rooms, 24 lights).

## Findings
1. **Per-frame allocation** in `floor3d-card.js:812`: new `THREE.Vector3` each frame.
   Reuse a module-level vector.
2. Shadow map updates every frame even when nothing moved
   - set `renderer.shadowMap.autoUpdate = false`
   - call `needsUpdate` on light change

| Item | Cost | Fix |
|---|---|---|
| Shadow pass | 6.1 ms | freeze |
| Raycast | 2.4 ms | throttle |

```js
renderer.shadowMap.autoUpdate = false;
const longLine = "this line is intentionally long so the code block has to scroll inside its own box instead of widening the page";
```

> Measured on a mid-range tablet.

See [floor3d-card.js](file:///C:/x/floor3d-card.js) and [three.js docs](https://threejs.org/docs).

""" + "\n\n".join(
    f"Paragraph {n}: the card re-renders whenever Home Assistant pushes a state, even for entities it does not draw."
    for n in range(14)) + "\n\nFILES: none\nOPEN: none\n<img src=x onerror=alert(1)>"
MSGS = {
    "s1": [(1, "claude", "Performance audit of a three.js Home Assistant card. READ: my-cards/floor3d.js. Report findings ranked by frame cost.", 500, "j1"),
           (2, "peer", LONG, 260, "j1"), (3, "user", "Skip the window lights and check again", 90, "j9"),
           (4, "claude", "Re-check finding 2 with `autoUpdate=false`.", 40, "j2")],
    "s2": [(10, "claude", "Review cards.css for layout thrash.", 1200, "j3"), (11, "peer", "None found.\n\nFILES: none\nOPEN: none", 900, "j3")],
    "s3": [(20, "claude", "Write tests for store.py", 7200, "j4"), (21, "system", "error: RuntimeError: FreeUsageLimitError", 7000, "j4")],
}


def job(i, s, peer, status, cat, outcome=None, ago=100, error=None):
    return {"id": i, "session_id": s, "peer": peer, "status": status, "category": cat, "outcome": outcome, "model": "m",
            "prompt": "Performance audit", "created": T - ago - 60, "started": T - ago - 60,
            "finished": None if status == "running" else T - ago, "avoided": 21000, "claude_cost": 2300,
            "usage": json.dumps({"total": 48211}), "error": error}


JOBS = [job("j2", "s1", "gemini", "running", "review", ago=-20), job("j1", "s1", "gemini", "done", "review", "ok", 260),
        job("j3", "s2", "gemini", "done", "read", "fixed", 900),
        job("j4", "s3", "opencode", "error", "test", None, 7000, "FreeUsageLimitError"),
        job("j5", "s4", "agy-claude", "done", "plan", "redo", 90000), job("j6", "gone", "gemini", "done", "read", None, 200000)]
LOCKS = [{"path_raw": "C:\\Users\\me\\Downloads\\agent-relay\\tests", "job_id": "j2", "owner": "opencode", "expires": T + 500}]


def iso(s):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T + s))


STATUS = {
    "version": "0.1.0", "quota_age_s": 130, "agy": {"today": 3, "max": 8, "suspended": None}, "pending_changes": 1, "retention": {"close_idle_days": 7, "delete_days": 30},
    "gates": {"agy_claude_min_weekly_pct": 50, "agy_claude_min_5h_pct": 30, "gemini_min_5h_pct": 10, "gemini_min_weekly_pct": 5},
    "quota": {"gemini": {"5h": {"pct": 91, "reset": iso(4700)}, "weekly": {"pct": 24, "reset": iso(500000)}},
              "claude": {"5h": {"pct": 100, "reset": iso(17000)}, "weekly": {"pct": 42, "reset": iso(590000)}}},
    "limits": {"claude_code": {"read_at": T - 200, "windows": {
        "5h": {"label": "5h", "pct": 74, "reset": iso(2900)}, "weekly": {"label": "Weekly", "pct": 79, "reset": iso(450000)},
        "weekly:Fable": {"label": "Fable weekly", "pct": 100, "reset": iso(450000)}}},
        "opencode": {"requests": 12, "tokens": 181849, "limited_at": None}}}


def score(peer, cat, jobs, rated, ok, net, avoided, cost):
    return {"peer": peer, "model": "m", "category": cat, "jobs": jobs, "rated": rated, "ok": ok, "net_total": net,
            "avg_avoided": avoided, "avg_cost": cost}


SCORE = [score("gemini", "review", 6, 5, 4, 41200, 9800, 1900), score("gemini", "read", 3, 2, 1, 12400, 6000, 1500),
         score("opencode", "test", 2, 2, 1, 900, 2100, 1500), score("opencode", "docs", 1, 1, 0, -2300, 0, 2300)]


import os, sys, tempfile  # noqa: E401,E402
os.environ.setdefault("RELAY_HOME", tempfile.mkdtemp(prefix="relay-preview-"))
sys.path.insert(0, str(PAGE.parent.parent))
from relay import settings  # noqa: E402

ACT_START = time.time()
SCRIPT = [
    ("thought", {"text": "Reading floor3d.js to find where the render loop allocates.\nThe card re-creates materials every frame?"}),
    ("tool", {"tool_id": "t1", "title": "Read floor3d.js", "tool_kind": "read", "status": "completed",
              "paths": ["C:\\Users\\me\\Downloads\\my-cards\\floor3d.js"], "command": ""}),
    ("plan", {"entries": [{"content": "Profile render loop", "status": "completed"},
                          {"content": "Check material reuse", "status": "in_progress"},
                          {"content": "Rank findings by frame cost", "status": "pending"}]}),
    ("tool", {"tool_id": "t2", "title": "Search for new THREE.MeshStandardMaterial", "tool_kind": "search",
              "status": "in_progress", "paths": [], "command": ""}),
    ("tool", {"tool_id": "t3", "title": "Run git log", "tool_kind": "execute", "status": "completed", "paths": [],
              "command": "git log -5 --oneline -- floor3d.js"}),
    ("thought", {"text": "Materials are cached; the real cost is shadow map resize on every state update."}),
    ("text", {"text": "1. Shadow map is resized on every hass update (floor3d.js:812): ~6 ms/frame.\n"}),
]


STEP = float(os.environ.get("PREVIEW_STEP", "2"))  # seconds between scripted activity items (demo recording: 1.3)


def activity(jid, after):
    if jid != "j2":
        items = [{"seq": 1, "ts": T - 300, "kind": "tool", "tool_id": "x", "title": "Read store.py", "tool_kind": "read",
                  "status": "completed", "paths": ["store.py"], "command": ""}]
        return {"job_id": jid, "status": "done", "started": T - 400, "items": [i for i in items if i["seq"] > after], "last_seq": 1}
    n = min(len(SCRIPT), int((time.time() - ACT_START) / STEP) + 1)
    items = [{"seq": i + 1, "ts": ACT_START + i * STEP, "kind": k, **d} for i, (k, d) in enumerate(SCRIPT[:n])]
    return {"job_id": jid, "status": "running", "started": ACT_START - 20, "items": [i for i in items if i["seq"] > after],
            "last_seq": n}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, obj, ctype="application/json"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        global EMPTY, ACT_START
        r, _, q = self.path.partition("?")
        if r == "/__reset":  # demo recording: restart the scripted activity from the first item
            ACT_START = time.time()
            return self.out({"ok": True})
        if r == "/":
            EMPTY = "empty" in q
            page = PAGE.read_bytes()
            mark = b'  TOKEN = store.get("token", "");'
            assert mark in page
            return self.out(page.replace(mark, b'  TOKEN = "preview";'), "text/html")
        if r == "/api/status":
            if EMPTY:
                return self.out({"version": "0.1.0", "sessions": [], "running": [], "recent_jobs": [], "locks": [], "quota": {}, "limits": {}})
            return self.out({**STATUS, "sessions": SESS, "recent_jobs": JOBS, "locks": LOCKS,
                             "running": [j for j in JOBS if j["status"] == "running"]})
        if r.endswith("/messages"):
            after = int(q.split("after=")[-1] or 0)
            return self.out([{"id": i, "role": ro, "text": tx, "ts": T - ago, "job_id": j,
                              "meta": json.dumps({"tools": [1, 2, 3]}) if ro == "peer" else "{}"}
                             for i, ro, tx, ago, j in MSGS.get(r.split("/")[3], []) if i > after])
        if r == "/api/scorecard":
            return self.out([] if EMPTY else SCORE)
        if r == "/api/savings":
            by = [{"session_id": "s1", "jobs": 2, "rated": 1, "net_total": 41200, "net_unrated": 8000},
                  {"session_id": "s2", "jobs": 1, "rated": 1, "net_total": 12400, "net_unrated": 0},
                  {"session_id": "s3", "jobs": 3, "rated": 3, "net_total": -1400, "net_unrated": 0},
                  {"session_id": "s5", "jobs": 1, "rated": 0, "net_total": 0, "net_unrated": 9000}]
            return self.out({"by_session": [] if EMPTY else by, "period": [] if EMPTY or "since=" in q and "until=" in q else SCORE})
        if r.endswith("/activity"):
            return self.out(activity(r.split("/")[3], int((q.split("after=")[-1] if "after=" in q else "0") or 0)))
        if r == "/api/config":
            # Never show the real profile path (it contains the OS user name) in screenshots or recordings.
            return self.out({**settings.describe(), "path": "~/.agent-relay/policy.json"})
        if r == "/api/setup":  # sample first run; PREVIEW_SETUP=1 shows the setup screen
            return self.out({"done": not os.environ.get("PREVIEW_SETUP"), "agents": {"claude": True, "antigravity": True, "opencode": True},
                             "peers": {"enabled": ["gemini", "agy-claude", "opencode", "claude"], "available": {"gemini": True, "claude": True, "opencode": True, "agy-claude": True}},
                             "instruction_files": {"claude": {"path": "~/.claude/CLAUDE.md", "exists": True, "chars": 4210},
                                                   "antigravity": {"path": "~/.gemini/.../rules.md", "exists": False, "chars": None},
                                                   "opencode": {"path": "~/.config/opencode/AGENTS.md", "exists": False, "chars": None}},
                             "shared_source_exists": False, "memory_dir_default": "~/.agent-relay/shared/memory",
                             "sharing": {"instructions": False, "instruction_targets": [], "memory": False, "memory_dir": "", "history": False}})
        if r == "/api/sync":  # sample state, home-relative paths only
            return self.out({"enabled": True, "source": "~/.agent-relay/shared/instructions.md", "conflict": None, "held": None,
                             "targets": [{"agent": "claude", "label": "Claude Code", "state": "in-sync"},
                                         {"agent": "antigravity", "label": "Antigravity", "state": "edited"},
                                         {"agent": "opencode", "label": "OpenCode", "state": "unmanaged"}]})
        return self.out({"pending_changes": [] if EMPTY else [
            {"kind": "new_model", "detail": "new model available: gemini-4.1-neon-high", "ts": T - 4000}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path.startswith("/api/setup"):
            return self.out({"ok": True, "changed": []})
        if self.path.startswith("/api/config"):
            try:
                res = settings.reset(body["key"]) if self.path.endswith("reset") else settings.set_value(body["key"], body.get("value"))
            except settings.SettingError as exc:
                b = json.dumps({"error": str(exc)}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                return self.wfile.write(b)
            return self.out(res)
        p = self.path.split("/")
        if self.path.endswith("/close"):
            next(s for s in SESS if s["id"] == p[3])["status"] = "closed"
        elif self.path.endswith("/delete"):
            SESS[:] = [s for s in SESS if s["id"] != p[3]]
        elif self.path == "/api/unlock":
            LOCKS.clear()
        self.out({"ok": True})


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT") or 47899)), H).serve_forever()
