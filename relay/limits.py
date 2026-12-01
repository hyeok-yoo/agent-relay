"""Usage limits shown on the dashboard besides Antigravity's. Nothing here calls a model.

Claude Code: `claude -p "/usage"` is a local slash command (0 turns, 0 tokens). It is started without a shell,
because Git Bash rewrites "/usage" into a path and then it becomes a real, billed prompt. If a run ever reports
turns or cost, the probe disables itself.
OpenCode: free models publish no remaining-quota figure, so only what this PC used is counted from opencode.db.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import time
from typing import Any

from .util import data_dir

LINE_RE = re.compile(r"^Current (session|week)(?: \(([^)]*)\))?:\s*(\d+(?:\.\d+)?)% used(?:.*?resets (.+?))?\s*$", re.M)
RESET_RE = re.compile(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{1,2})(?::(\d{2}))?(am|pm)")
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}


def parse_reset(text: str, now: dt.datetime | None = None) -> str | None:
    """'Nov 25, 1:49am (Asia/Seoul)' -> local ISO time. Claude prints it in this PC's time zone."""
    m = RESET_RE.search(text or "")
    if not m:
        return None
    now = now or dt.datetime.now().astimezone()
    hour = int(m[3]) % 12 + (12 if m[5] == "pm" else 0)
    t = dt.datetime(now.year, MONTHS[m[1]], int(m[2]), hour, int(m[4] or 0), tzinfo=now.tzinfo)
    if t < now - dt.timedelta(days=180):  # printed without a year, around New Year
        t = t.replace(year=t.year + 1)
    return t.isoformat()


def parse_usage(text: str, now: dt.datetime | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kind, scope, used, reset in LINE_RE.findall(text or ""):
        if kind == "session":
            key, label = "5h", "5h"
        elif scope in ("", "all models"):
            key, label = "weekly", "Weekly"
        else:
            key, label = f"weekly:{scope}", f"{scope} weekly"
        out[key] = {"label": label, "pct": round(100 - float(used), 1), "reset": parse_reset(reset, now)}
    return out


def read_claude_usage() -> dict[str, Any]:
    """{window: {pct remaining, reset}} or {"error": ..., "disable": True} when the probe must stop."""
    exe = shutil.which("claude")
    if not exe:
        return {"error": "claude not found"}
    probe = data_dir() / "usage-probe"  # empty cwd: no project CLAUDE.md
    probe.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_CODE_", "CLAUDECODE"))}
    try:
        r = subprocess.run([exe, "-p", "/usage", "--output-format", "json", "--no-session-persistence",
                            "--strict-mcp-config", "--settings", '{"disableAllHooks":true}'],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                           stdin=subprocess.DEVNULL, cwd=str(probe), env=env,
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        d = json.loads(r.stdout)
    except Exception as exc:  # noqa: BLE001
        return {"error": type(exc).__name__}
    if d.get("num_turns") or d.get("total_cost_usd"):
        return {"error": "usage probe reached a model; disabled", "disable": True}
    return parse_usage(str(d.get("result") or "")) or {"error": "unrecognized /usage output"}


def opencode_db() -> pathlib.Path:
    base = os.environ.get("XDG_DATA_HOME", "").strip()
    return (pathlib.Path(base) if base else pathlib.Path.home() / ".local" / "share") / "opencode" / "opencode.db"


def read_opencode_usage(path: pathlib.Path | None = None, hours: float = 24) -> dict[str, Any]:
    """Requests and tokens to free (cost 0) models on this PC in the last `hours`, plus the last limit error."""
    p = path or opencode_db()
    if not p.exists():
        return {"error": "no opencode.db"}
    since = int((time.time() - hours * 3600) * 1000)
    models: dict[str, dict[str, int]] = {}
    limited: float | None = None
    try:
        conn = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            rows = conn.execute("SELECT time_created, data FROM message WHERE time_created>?", (since,)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"error": type(exc).__name__}
    for created, raw in rows:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if d.get("role") != "assistant" or d.get("providerID") != "opencode":
            continue
        if d.get("error") and re.search(r"FreeUsageLimit|usage exceeded|rate.?limit|\b429\b", json.dumps(d["error"]), re.I):
            limited = max(limited or 0, created / 1000)
        m = models.setdefault(str(d.get("modelID") or "?"), {"requests": 0, "tokens": 0})
        m["requests"] += 1
        m["tokens"] += int((d.get("tokens") or {}).get("total") or 0)
    return {"hours": hours, "requests": sum(m["requests"] for m in models.values()),
            "tokens": sum(m["tokens"] for m in models.values()), "models": models, "limited_at": limited}
