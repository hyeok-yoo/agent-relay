"""Shared instructions: one source file, rendered into every agent's own instruction file.

The source lives in ~/.polycrew/shared/instructions.md. Each enabled agent gets a rendered copy in the
place it already reads (Claude Code: ~/.claude/CLAUDE.md, Antigravity: a plugin rules file, OpenCode:
~/.config/opencode/AGENTS.md). No agent is special: an edit made in any one of those files, or in the
source, is carried to all the others on the next sync. Two different edits at once are a conflict and
nothing is overwritten until one side is chosen.

Agent-specific text goes in marked blocks:

    <!-- only: claude -->
    ...visible to Claude Code only...
    <!-- /only -->

`only:` takes a comma-separated list. Blocks hidden from an agent are replaced in its file by a one-line
placeholder comment, so an edit made there can be folded back without losing the other agents' blocks.

Safety rules, because these are the user's own instructions:
- every file polycrew overwrites is copied to ~/.polycrew/shared/backups/ first;
- a file polycrew never wrote is taken over only on the first sync after `init`, or when asked (adopt);
- a file that changes while a sync runs is left alone and reported;
- an edit that deletes most of the text is not carried over without confirmation (use=<side>).
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import secrets
import time
from typing import Any

from .policy import load_policy
from .util import data_dir, read_json, write_json

AGENTS = ("claude", "antigravity", "opencode")
LABEL = {"claude": "Claude Code", "antigravity": "Antigravity", "opencode": "OpenCode"}
AGY_FRONT = "---\ntrigger: always_on\n---\n\n"
HEADER = ("<!-- polycrew: shared instructions. Edit this file or {src}; polycrew copies the change to your "
          "other agents. Placeholder lines stand for parts that only other agents see. -->\n\n")
FRONT_RE = re.compile(r"\A---\ntrigger:[^\n]*\n---\n\n?")
HEADER_RE = re.compile(r"\A(?:---\ntrigger:[^\n]*\n---\n\n?)?<!--\s*(?:polycrew|agent-relay):.*?-->\n*", re.S)
OPEN_RE = re.compile(r"<!--\s*only:\s*([^>]*?)\s*-->", re.I)
CLOSE_RE = re.compile(r"<!--\s*/only\s*-->", re.I)
BLOCK_RE = re.compile(r"<!--\s*only:\s*([^>]*?)\s*-->\n?(.*?)<!--\s*/only\s*-->\n?", re.S | re.I)
HIDDEN_RE = re.compile(r"<!-- polycrew:hidden (\d+)[^>\n]*-->\n?")
BIG_DELETE = 0.5  # an edit leaving less than this share of the text needs use=<side>
KEEP_BACKUPS = 40


class SyncError(RuntimeError):
    pass


# ---------- paths and settings

def shared_dir() -> pathlib.Path:
    d = data_dir() / "shared"
    d.mkdir(parents=True, exist_ok=True)
    return d


def source_path() -> pathlib.Path:
    return shared_dir() / "instructions.md"


def _base_path(sha: str) -> pathlib.Path:
    """Snapshot of the source a target was rendered from, so its placeholders can be resolved later."""
    d = shared_dir() / "bases"
    d.mkdir(exist_ok=True)
    return d / f"{sha[:32]}.md"


def _base_for(rec: dict[str, Any] | None, fallback: str) -> str:
    sha = (rec or {}).get("source_sha")
    return (_read(_base_path(sha)) if sha else None) or fallback


def _prune_bases(st: dict[str, Any]) -> None:
    keep = {f"{s[:32]}.md" for s in [st.get("source_sha")] + [r.get("source_sha") for r in st["targets"].values()] if s}
    for p in (shared_dir() / "bases").glob("*.md"):
        if p.name not in keep:
            try:
                p.unlink()
            except OSError:
                pass


def _state_path() -> pathlib.Path:
    return shared_dir() / "state.json"


def agy_rules_path(home: pathlib.Path | None = None) -> pathlib.Path:
    home = home or pathlib.Path.home()
    legacy = home / ".gemini" / "config" / "plugins" / "claude-code-sync"
    if legacy.is_dir():  # an existing hand-made sync plugin: replace its copy instead of adding a second one
        return legacy / "rules" / "claude.md"
    old = home / ".gemini" / "config" / "plugins" / "agent-relay"  # name before 0.2
    if old.is_dir():
        return old / "rules" / "instructions.md"
    return home / ".gemini" / "config" / "plugins" / "polycrew" / "rules" / "instructions.md"


def target_path(agent: str, home: pathlib.Path | None = None) -> pathlib.Path:
    home = home or pathlib.Path.home()
    override = ((load_policy().get("sharing") or {}).get("paths") or {}).get(agent)
    if override:
        return pathlib.Path(os.path.expanduser(override))
    if agent == "claude":
        return home / ".claude" / "CLAUDE.md"
    if agent == "antigravity":
        return agy_rules_path(home)
    if agent == "opencode":
        return home / ".config" / "opencode" / "AGENTS.md"
    raise SyncError(f"unknown agent {agent!r}")


def config() -> dict[str, Any]:
    s = load_policy().get("sharing") or {}
    targets = [a for a in (s.get("instruction_targets") or []) if a in AGENTS]
    return {"enabled": bool(s.get("instructions")), "targets": targets}


# ---------- text helpers

def _read(p: pathlib.Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    except FileNotFoundError:
        return None


def _sha(text: str | None) -> str | None:
    return None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def _backup(name: str, p: pathlib.Path) -> str | None:
    if not p.exists():
        return None
    d = shared_dir() / "backups"
    d.mkdir(exist_ok=True)
    bak = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}-{name}.md"
    bak.write_bytes(p.read_bytes())
    for old in sorted(d.glob("*.md"))[:-KEEP_BACKUPS]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(bak)


def _write(p: pathlib.Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.polycrew-{os.getpid()}-{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()


def _agents_of(spec: str) -> set[str]:
    who = {a.strip().lower() for a in spec.split(",") if a.strip()}
    bad = who - set(AGENTS)
    if bad or not who:
        raise SyncError(f"`only:` block names unknown agent(s) {sorted(bad) or spec!r}; use {', '.join(AGENTS)}")
    return who


def validate(source: str) -> None:
    """Refuse unclosed, nested or stray `only:` markers instead of guessing their extent."""
    depth = 0
    for m in re.finditer(r"<!--\s*(/?)only\b[^>]*-->", source, re.I):
        line = source.count("\n", 0, m.start()) + 1
        if m.group(1):
            if not CLOSE_RE.fullmatch(m.group(0)):
                raise SyncError(f"line {line}: write the closing marker exactly as <!-- /only -->")
            depth -= 1
        else:
            opener = OPEN_RE.fullmatch(m.group(0))
            if not opener:  # a near miss would not be hidden by render(): refuse instead of leaking the block
                raise SyncError(f"line {line}: write the marker exactly as <!-- only: claude, antigravity -->")
            _agents_of(opener.group(1))
            depth += 1
        if depth not in (0, 1):
            line = source.count("\n", 0, m.start()) + 1
            raise SyncError(f"line {line}: `only:` blocks must not nest and every <!-- /only --> needs an opener")
    if depth:
        raise SyncError("an `<!-- only: ... -->` block is never closed with <!-- /only -->")


def blocks(source: str) -> list[tuple[set[str], str]]:
    """Each `only:` block in source order: (agents, full block text including markers)."""
    return [(_agents_of(m.group(1)), m.group(0)) for m in BLOCK_RE.finditer(source)]


def render(source: str, agent: str) -> str:
    validate(source)
    n = -1

    def one(m: re.Match[str]) -> str:
        nonlocal n
        n += 1
        who = _agents_of(m.group(1))
        if agent in who:
            return m.group(0)
        return f"<!-- polycrew:hidden {n} ({', '.join(sorted(who))} only, kept in the shared source) -->\n"

    body = BLOCK_RE.sub(one, source)
    head = HEADER.format(src="~/.polycrew/shared/instructions.md")
    return (AGY_FRONT if agent == "antigravity" else "") + head + body


def strip_header(text: str) -> str:
    body = HEADER_RE.sub("", text, count=1)
    if body == text:  # header removed by hand: drop only polycrew's own Antigravity frontmatter
        body = FRONT_RE.sub("", text, count=1)
    return body


def unrender(text: str, base: str, agent: str) -> str:
    """Fold `agent`'s file back into source form, against the source it was rendered from (`base`)."""
    body = strip_header(text)
    hidden = {i: b for i, (who, b) in enumerate(blocks(base)) if agent not in who}
    used: set[int] = set()

    def put(m: re.Match[str]) -> str:
        i = int(m.group(1))
        if i not in hidden or i in used:
            return ""
        used.add(i)
        return hidden[i]

    body = HIDDEN_RE.sub(put, body)
    # A placeholder deleted in this agent's file must not delete a block this agent never saw.
    lost = [b for i, b in hidden.items() if i not in used]
    if lost:
        body = body.rstrip("\n") + "\n\n" + "".join(lost)
    return body


# ---------- state and lock

def _state() -> dict[str, Any]:
    st = read_json(_state_path(), {}) or {}
    st.setdefault("targets", {})
    return st


def _save_state(st: dict[str, Any]) -> None:
    write_json(_state_path(), st)


class _Lock:
    """Cross-process lock: the daemon loop and SessionStart hooks may sync at the same moment."""

    def __init__(self, stale_s: float = 60.0, wait_s: float = 5.0):
        self.p = shared_dir() / ".lock"
        self.stale_s, self.wait_s = stale_s, wait_s
        self.me = f"{os.getpid()}-{secrets.token_hex(4)}"

    def __enter__(self) -> "_Lock":
        end = time.time() + self.wait_s
        while True:
            try:
                fd = os.open(self.p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, self.me.encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.p.stat().st_mtime > self.stale_s:
                        self.p.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > end:
                    raise SyncError("another sync is running") from None
                time.sleep(0.1)

    def __exit__(self, *exc: object) -> None:
        try:
            if self.p.read_text() == self.me:  # never remove a lock someone else took after ours went stale
                self.p.unlink()
        except (FileNotFoundError, OSError):
            pass


# ---------- public operations

def _managed(st: dict[str, Any], a: str, p: pathlib.Path) -> dict[str, Any] | None:
    rec = st["targets"].get(a)
    return rec if rec and rec.get("path") == str(p) else None


def status() -> dict[str, Any]:
    cfg = config()
    src = _read(source_path())
    st = _state()
    rows = []
    for a in AGENTS:
        p = target_path(a)
        cur = _read(p)
        rec = _managed(st, a, p)
        if a not in cfg["targets"]:
            state = "off"
        elif src is None:
            state = "no-source"
        elif cur is None:
            state = "missing"
        elif not rec:
            state = "unmanaged"  # exists, never written by polycrew at this path: take over with adopt
        elif _sha(cur) != rec.get("sha"):
            state = "edited"
        elif rec.get("source_sha") != _sha(src):
            state = "stale"
        else:
            state = "in-sync"
        rows.append({"agent": a, "label": LABEL[a], "path": str(p), "state": state, "synced_at": rec and rec.get("at")})
    src_edited = src is not None and st.get("source_sha") not in (None, _sha(src))
    return {"enabled": cfg["enabled"], "source": str(source_path()), "source_exists": src is not None,
            "source_edited": src_edited, "conflict": st.get("conflict"), "held": st.get("held"), "targets": rows}


def init(from_agent: str, force: bool = False) -> dict[str, Any]:
    """Create the shared source from one agent's existing file. Does not enable sharing by itself.

    The next sync takes over every target file (each backed up first)."""
    if from_agent not in AGENTS:
        raise SyncError(f"from must be one of {AGENTS}")
    with _Lock():
        sp = source_path()
        if sp.exists() and not force:
            raise SyncError(f"{sp} already exists (pass force to replace it)")
        text = _read(target_path(from_agent))
        if text is None:
            raise SyncError(f"{target_path(from_agent)} does not exist")
        body = strip_header(text)
        validate(body)
        _backup("source", sp)
        _write(sp, body)
        st = {"targets": {}, "adopt_all": True}  # forget earlier renders: nothing may fold back over this
        _save_state(st)
        _prune_bases(st)
    return {"ok": True, "source": str(sp), "from": from_agent, "chars": len(body)}


def sync(use: str | None = None, adopt: list[str] | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Carry the single edited side (source or one agent file) to all others.

    use = 'source' or an agent resolves a conflict (or confirms a big deletion) by taking that side.
    adopt = agents whose existing, never-managed file may be replaced (backed up first).
    """
    if not config()["enabled"]:
        return {"ok": True, "enabled": False, "changed": []}
    with _Lock():
        return _sync(use, set(adopt or []), dry_run)


def _sync(use: str | None, adopt: set[str], dry_run: bool) -> dict[str, Any]:
    cfg = config()
    targets = cfg["targets"]
    sp = source_path()
    src = _read(sp)
    if src is None:
        return {"ok": False, "error": "no shared source yet: run `polycrew sync init --from <agent>`"}
    st = _state()
    paths = {a: target_path(a) for a in targets}
    cur = {a: _read(paths[a]) for a in targets}

    edits: dict[str, str] = {}  # side -> candidate new source
    if st.get("source_sha") and _sha(src) != st["source_sha"]:
        edits["source"] = src
    for a in targets:
        rec = _managed(st, a, paths[a])
        if cur[a] is not None and rec and _sha(cur[a]) != rec.get("sha"):
            edits[a] = unrender(cur[a], _base_for(rec, src), a)

    if use:
        if use != "source" and use not in targets:
            raise SyncError(f"use must be 'source' or one of {targets}")
        if use != "source" and cur.get(use) is None:
            raise SyncError(f"{paths[use]} does not exist")
        new_src = src if use == "source" else edits.get(use) or unrender(
            cur[use], _base_for(_managed(st, use, paths[use]), src), use)
        origin: str | None = use
    else:
        distinct = set(edits.values())
        if len(distinct) > 1:
            st["conflict"] = sorted(edits)
            if not dry_run:
                _save_state(st)
            return {"ok": False, "conflict": sorted(edits),
                    "error": "edited in more than one place: pick the side to keep with use=<side>"}
        new_src = distinct.pop() if distinct else src
        origin = sorted(edits)[0] if edits else None
        if origin and len(new_src.strip()) < BIG_DELETE * len(src.strip()):
            st["held"] = {"side": origin, "chars": len(new_src), "was": len(src)}
            if not dry_run:
                _save_state(st)
            return {"ok": False, "held": st["held"],
                    "error": f"the edit in {origin} removes most of the instructions; confirm with use={origin}"}
    try:
        validate(new_src)
    except SyncError as e:
        return {"ok": False, "error": f"{origin or 'source'}: {e}"}

    first = bool(st.get("adopt_all"))
    changed: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    if dry_run:
        return {"ok": True, "enabled": True, "from": origin, "dry_run": True,
                "would_write": (["source"] if new_src != src else []) +
                [a for a in targets if cur[a] != render(new_src, a)]}

    # Write the source first; targets follow. State is saved after each write so a failure midway
    # leaves an accurate record of what was written.
    try:
        if new_src != src:
            if _read(sp) != src:
                return {"ok": False, "error": "the shared source changed during sync; try again"}
            _backup("source", sp)
            _write(sp, new_src)
            changed.append({"side": "source", "path": str(sp)})
        new_sha = _sha(new_src) or ""
        _write(_base_path(new_sha), new_src)
        st["source_sha"] = new_sha
        now = round(time.time())
        for a in targets:
            p, want = paths[a], render(new_src, a)
            rec = _managed(st, a, p)
            if cur[a] is not None and not rec and cur[a] != want and not (first or a in adopt):
                skipped.append({"side": a, "reason": "existing file not managed by polycrew; adopt it to take over"})
                continue
            if cur[a] != want:
                if _read(p) != cur[a]:  # written by someone else while we were working
                    skipped.append({"side": a, "reason": "changed during sync; will retry"})
                    continue
                bak = _backup(a, p)
                _write(p, want)
                changed.append({"side": a, "path": str(p), "backup": bak})
            st["targets"][a] = {"path": str(p), "sha": _sha(want), "source_sha": new_sha, "at": now}
        st.pop("adopt_all", None)
        st.pop("conflict", None)
        st.pop("held", None)
    finally:
        _save_state(st)
        _prune_bases(st)
    return {"ok": True, "enabled": True, "from": origin, "changed": changed, "skipped": skipped}
