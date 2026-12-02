"""Register polycrew with Claude Code and Antigravity; remove claude-agy-bridge (v2) entries."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
from typing import Any

from .util import lock_flag

ROOT = pathlib.Path(__file__).resolve().parent.parent
ENTRY = ROOT / "polycrew_entry.py"
CLAUDE_GUARD_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
AGY_GUARD_MATCHER = ".*"  # every tool: reads are checked too (protected paths) inside polycrew-spawned peers
AGY_HOOK_GROUP = "polycrew-guard"
AGY_BRIEF_GROUP = "polycrew-brief"
V2_MARKERS = ("claude_agy_bridge", "peer_lock_guard")
MARKER = "polycrew_entry.py"
LEGACY_MARKERS = ("relay_entry.py",)  # agent-relay, before the rename to polycrew


class ConfigUnreadable(RuntimeError):
    pass


def _read(path: pathlib.Path) -> dict[str, Any]:
    """A missing file is empty; an existing file that does not parse aborts the install instead of being replaced."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        return {}
    try:
        d = json.loads(text)
    except ValueError as exc:
        raise ConfigUnreadable(f"{path} is not valid JSON ({exc}); fix or move it, then run install again. "
                               "Nothing was changed.") from None
    if not isinstance(d, dict):
        raise ConfigUnreadable(f"{path} is not a JSON object; nothing was changed.")
    return d


def _write(path: pathlib.Path, data: dict[str, Any]) -> None:
    import time
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(f"{path.name}.polycrew-bak-{time.strftime('%Y%m%d-%H%M%S')}"))
    tmp = path.with_name(path.name + ".polycrew-tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _py() -> str:
    from .util import console_python
    return console_python()


def _cmd(*args: str) -> str:
    q = lambda s: f'"{s}"' if " " in s else s  # noqa: E731
    return " ".join([q(_py()), q(str(ENTRY)), *args])


def _bash_cmd(*args: str) -> str:
    """Claude Code runs hooks through Git Bash on Windows: unquoted backslashes vanish, so quote and use slashes."""
    q = lambda p: '"' + str(p).replace("\\", "/") + '"'  # noqa: E731
    return " ".join([q(_py()), q(ENTRY), *args])


def _guard_cmd() -> str:
    """Skip Python unless a delegated edit job currently holds a lock."""
    return f'[ ! -e "{str(lock_flag()).replace(chr(92), "/")}" ] || ' + _bash_cmd("guard", "--agent", "claude")


def _mcp_entry(lead: str = "claude") -> dict[str, Any]:
    return {"command": _py(), "args": [str(ENTRY), "mcp", "--lead", lead]}


def _is_v2(entry: Any) -> bool:
    s = json.dumps(entry)
    return any(m in s for m in V2_MARKERS)


def _is_ours(entry: Any) -> bool:
    s = json.dumps(entry)
    return MARKER in s or any(m in s for m in LEGACY_MARKERS)


def claude_paths() -> tuple[pathlib.Path, pathlib.Path]:
    home = pathlib.Path.home()
    return home / ".claude.json", home / ".claude" / "settings.json"


def agy_paths() -> tuple[pathlib.Path, pathlib.Path]:
    home = pathlib.Path.home()
    sync = home / ".gemini" / "config" / "plugins" / "claude-code-sync"
    if (sync / "mcp_config.json").exists() or (sync / "hooks.json").exists():
        return sync / "mcp_config.json", sync / "hooks.json"
    return home / ".gemini" / "antigravity" / "mcp_config.json", home / ".gemini" / "config" / "hooks.json"


def _clean_hook_list(entries: list[Any], add: dict[str, Any] | None) -> list[Any]:
    out = [e for e in entries if not _is_v2(e) and not _is_ours(e)]
    if add:
        out.append(add)
    return out


def install(remove_only: bool = False) -> list[str]:
    done: list[str] = []
    from .util import data_dir
    if not remove_only and data_dir().name == ".agent-relay":  # hooks would point at the old folder
        raise ConfigUnreadable("~/.agent-relay (the old name) is still in use, so it could not move to ~/.polycrew. "
                               "Quit Claude Code, Antigravity and any old relay process, then run install again. "
                               "Nothing was changed.")
    cj, settings_p = claude_paths()
    data = _read(cj)
    servers = data.setdefault("mcpServers", {})
    if servers.pop("peer-bridge", None) is not None:
        done.append("removed Claude MCP peer-bridge (v2)")
    if _is_ours(servers.get("relay")):
        servers.pop("relay")
        done.append("removed Claude MCP relay (old name)")
    if remove_only:
        servers.pop("polycrew", None)
    else:
        servers["polycrew"] = _mcp_entry()
        done.append(f"Claude MCP polycrew -> {cj}")
    _write(cj, data)

    s = _read(settings_p)
    hooks = s.setdefault("hooks", {})
    pre_add = None if remove_only else {"matcher": CLAUDE_GUARD_MATCHER, "hooks": [
        {"type": "command", "command": _guard_cmd(), "timeout": 5}]}
    hooks["PreToolUse"] = _clean_hook_list(hooks.get("PreToolUse") or [], pre_add)
    start_add = None if remove_only else {"hooks": [{"type": "command", "command": _bash_cmd("brief"), "timeout": 10}]}
    hooks["SessionStart"] = _clean_hook_list(hooks.get("SessionStart") or [], start_add)
    for k in [k for k, v in hooks.items() if v == []]:
        hooks.pop(k)
    _write(settings_p, s)
    done.append(f"Claude hooks (PreToolUse guard, SessionStart brief) -> {settings_p}")

    mp, hp = agy_paths()
    md = _read(mp)
    ms = md.setdefault("mcpServers", {})
    if ms.pop("peer-bridge", None) is not None:
        done.append("removed Antigravity MCP peer-bridge (v2)")
    if _is_ours(ms.get("relay")):
        ms.pop("relay")
        done.append("removed Antigravity MCP relay (old name)")
    if remove_only:
        ms.pop("polycrew", None)
    else:
        ms["polycrew"] = _mcp_entry("antigravity")
        done.append(f"Antigravity MCP polycrew -> {mp}")
    _write(mp, md)

    hd = _read(hp)
    entry = None if remove_only else {"matcher": AGY_GUARD_MATCHER, "hooks": [
        {"type": "command", "command": _cmd("guard", "--agent", "agy"), "timeout": 5}]}
    brief = None if remove_only else {"type": "command", "command": _cmd("brief", "--lead", "antigravity"), "timeout": 10}
    if isinstance(hd.get("hooks"), dict):
        hd["hooks"]["PreToolUse"] = _clean_hook_list(hd["hooks"].get("PreToolUse") or [], entry)
        hd["hooks"]["SessionStart"] = _clean_hook_list(hd["hooks"].get("SessionStart") or [],
                                                       {"hooks": [brief]} if brief else None)
        for k in [k for k, v in hd["hooks"].items() if v == []]:
            hd["hooks"].pop(k)
    else:
        for g in [g for g, v in hd.items() if _is_v2(v) or _is_ours(v)]:
            hd.pop(g)
        if entry:
            hd[AGY_HOOK_GROUP] = {"PreToolUse": [entry]}
        if brief:
            hd[AGY_BRIEF_GROUP] = {"SessionStart": [brief]}
    _write(hp, hd)
    done.append(f"Antigravity hooks (guard, SessionStart brief) -> {hp}")
    return done


def git_bash() -> pathlib.Path | None:
    """The shell Claude Code runs hooks with: Git Bash on Windows, the system shell elsewhere."""
    if os.name != "nt":
        found = shutil.which("bash") or shutil.which("sh")
        return pathlib.Path(found) if found else None
    git = shutil.which("git")
    for d in (pathlib.Path(git).resolve().parents if git else []):
        if (d / "bin" / "bash.exe").exists() and (d / "usr").exists():
            return d / "bin" / "bash.exe"
    return None


def _run_hook(label: str, cmd: str) -> str:
    import subprocess
    bash = git_bash()
    if not bash:
        return f"[WARN] Claude {label} hook not run (Git Bash not found)"
    r = subprocess.run([str(bash), "-c", cmd.split("] || ")[-1]], input="{}", capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30)
    return f"[{'OK' if r.returncode == 0 else 'FAIL'}] Claude {label} hook runs (exit {r.returncode}) {r.stderr.strip()[:160]}"


def doctor() -> list[str]:
    import shutil as sh
    lines = []
    from .policy import PEER_BIN
    for exe in ("agy", "opencode", "claude"):  # each is optional: a missing one only switches its peers off
        if sh.which(exe):
            lines.append(f"[OK] {exe} on PATH")
        else:
            off = ", ".join(p for p, b in PEER_BIN.items() if b == exe)
            lines.append(f"[--] {exe} not installed (optional; peer {off} not offered)")
    lines.append(f"[{'OK' if sh.which('git') else 'MISSING'}] git on PATH")
    if sh.which("claude"):  # an agent that is not installed has nothing to check
        cj, sp = claude_paths()
        lines.append(f"[{'OK' if 'polycrew' in (_read(cj).get('mcpServers') or {}) else 'MISSING'}] Claude MCP polycrew")
        pre = ((_read(sp).get("hooks") or {}).get("PreToolUse") or [])
        lines.append(f"[{'OK' if any(_is_ours(e) for e in pre) else 'MISSING'}] Claude guard hook")
        for label, entries in (("guard", pre), ("brief", (_read(sp).get("hooks") or {}).get("SessionStart") or [])):
            for cmd in [x["command"] for e in entries if _is_ours(e) for x in e.get("hooks", [])]:
                lines.append(_run_hook(label, cmd))  # being registered is not enough: run it the way Claude Code does
        lines.append(f"[{'WARN' if any(_is_v2(e) for e in pre) else 'OK'}] no v2 hook left in Claude settings")
    py = sys.version_info
    lines.append(f"[{'OK' if py >= (3, 11) else 'FAIL'}] Python {py.major}.{py.minor} ({sys.platform}, {__import__('platform').machine()})")
    if sh.which("agy"):
        mp, hp = agy_paths()
        gem = pathlib.Path.home() / ".gemini"
        if not gem.exists():
            lines.append(f"[WARN] {gem} not found: Antigravity has not run on this machine yet, or keeps its config elsewhere")
        lines.append(f"[{'OK' if _is_ours(_read(hp)) else 'MISSING'}] Antigravity guard hook ({hp})")
        agy_mcp = (_read(mp).get("mcpServers") or {}).get("polycrew") or {}
        lines.append(f"[{'OK' if 'antigravity' in (agy_mcp.get('args') or []) else 'MISSING'}] Antigravity MCP polycrew as lead ({mp})")
        lines.append(f"[{'OK' if '--lead antigravity' in json.dumps(_read(hp)) else 'MISSING'}] Antigravity SessionStart brief hook")
        lines.append(f"[{'WARN' if _is_v2(_read(hp)) else 'OK'}] no v2 hook left in Antigravity hooks")
    for oc in (pathlib.Path.home() / ".config" / "opencode" / n for n in ("opencode.json", "opencode.jsonc")):
        try:
            if ".agent-relay" in oc.read_text(encoding="utf-8-sig"):
                lines.append(f"[WARN] {oc} still points at ~/.agent-relay (renamed to ~/.polycrew): update that path")
        except OSError:
            pass
    return lines
