"""Where a delegated conversation came from: project folder name and the Claude session's title."""

from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any

PROJECTS = pathlib.Path.home() / ".claude" / "projects"
DOWNLOADS = pathlib.Path(os.environ.get("POLYCREW_PROJECTS_ROOT", "").strip() or pathlib.Path.home() / "Downloads").expanduser()
SCRATCH_RE = re.compile(r"[\\/]temp[\\/]claude[\\/]", re.I)
TAIL = 400_000
_cache: dict[str, tuple[float, str]] = {}
_paths: dict[str, pathlib.Path] = {}


def project_of(cwd: str | None) -> dict[str, str]:
    """Group key and name. Anything under POLYCREW_PROJECTS_ROOT/<folder> (default ~/Downloads) belongs to that folder."""
    if not cwd:
        return {"key": "", "name": "No folder"}
    if SCRATCH_RE.search(cwd):
        return {"key": "scratch", "name": "Scratch folder"}
    p = pathlib.Path(cwd)
    try:
        parts = p.relative_to(DOWNLOADS).parts
        return ({"key": str(DOWNLOADS / parts[0]).lower(), "name": parts[0]} if parts
                else {"key": str(DOWNLOADS).lower(), "name": DOWNLOADS.name})
    except ValueError:
        return {"key": str(p).lower(), "name": p.name or str(p)}


def _transcript(sid: str) -> pathlib.Path | None:
    hit = _paths.get(sid)
    if hit and hit.exists():
        return hit
    for f in PROJECTS.glob(f"*/{sid}.jsonl"):
        _paths[sid] = f
        return f
    return None


def _first_prompt(text: str) -> str:
    for ln in text.splitlines():
        if '"type":"user"' not in ln.replace(" ", "")[:4000]:
            continue
        try:
            c: Any = (json.loads(ln).get("message") or {}).get("content")
        except ValueError:
            continue
        if isinstance(c, list):
            c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
        c = re.sub(r"<[^>]{1,60}>.*?</[^>]{1,60}>", " ", str(c or ""), flags=re.S)
        c = re.sub(r"\s+", " ", c).strip()
        if c:
            return c[:60]
    return ""


def title_of(sid: str | None) -> str:
    """Session title as shown in the Claude app; the first prompt when it has none. Empty if unknown."""
    if not sid or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", sid):
        return ""
    f = _transcript(sid)
    if not f:
        return ""
    try:
        st = f.stat()
        hit = _cache.get(sid)
        if hit and hit[0] == st.st_mtime:
            return hit[1]
        with open(f, "rb") as fh:
            head = fh.read(TAIL).decode("utf-8", "replace")
            fh.seek(max(0, st.st_size - TAIL))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    title = ""
    for ln in reversed((head + "\n" + tail).splitlines()):
        if '"custom-title"' in ln or '"ai-title"' in ln:
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            title = str(d.get("customTitle") or d.get("aiTitle") or d.get("title") or "").strip()
            if title:
                break
    title = title or (hit[1] if hit else "") or _first_prompt(head)
    _cache[sid] = (st.st_mtime, title)
    return title


def annotate(sessions: list[dict[str, Any]], slack_ids: set[str]) -> list[dict[str, Any]]:
    for s in sessions:
        sid = s.get("claude_session") or ""
        p = project_of(s.get("cwd"))
        s["project"], s["project_key"] = p["name"], p["key"]
        s["claude_title"] = title_of(sid)
        s["from_slack"] = sid in slack_ids
    return sessions
