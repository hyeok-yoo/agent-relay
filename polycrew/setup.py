"""First-run setup: which peers polycrew may use and what each agent may see. Nothing is shared until the user says so.

Used by the dashboard's setup screen (GET/POST /api/setup) and by `polycrew setup` in a terminal. Every change goes
through settings.set_value as the user, so the same validation applies as anywhere else. A save is all or
nothing: inputs are checked first, and on any failure the policy file and a newly created shared source are
put back.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Any

from . import settings, sync
from .policy import load_policy
from .util import policy_path, read_json, write_json

AGENT_BIN = {"claude": "claude", "antigravity": "agy", "opencode": "opencode"}
PEER_NEEDS = {"gemini": "antigravity", "agy-claude": "antigravity", "claude": "claude", "opencode": "opencode"}
SHARING_OFF = {"instructions": False, "memory": False, "history": False}


def _user_policy() -> dict[str, Any]:
    return read_json(policy_path(), {}) or {}


def done() -> bool:
    user = _user_policy()
    if (user.get("setup") or {}).get("done"):
        return True
    # Installs from before the setup screen that already switched something on by hand. (The daemon writes the
    # default policy, sharing all off, on first start: that alone must not count.)
    s = user.get("sharing") or {}
    return any(bool(s.get(k)) for k in SHARING_OFF)


def _tilde(p: str) -> str:
    home = os.path.expanduser("~")
    return "~" + p[len(home):] if p.lower().startswith(home.lower()) else p


def state() -> dict[str, Any]:
    pol = load_policy()
    agents = {a: bool(shutil.which(b)) for a, b in AGENT_BIN.items()}
    files = {}
    for a in sync.AGENTS:
        p = sync.target_path(a)
        try:
            n: int | None = len(p.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError):
            n = None
        files[a] = {"path": _tilde(str(p)), "exists": n is not None, "chars": n}
    s = pol.get("sharing") or {}
    return {
        "done": done(),
        "agents": agents,
        "peers": {"enabled": (pol.get("peers") or {}).get("enabled") or [],
                  "available": {p: agents[need] for p, need in PEER_NEEDS.items()}},
        "instruction_files": files,
        "shared_source_exists": sync.source_path().exists(),
        "sharing": {"instructions": bool(s.get("instructions")), "instruction_targets": s.get("instruction_targets") or [],
                    "memory": bool(s.get("memory")), "memory_dir": s.get("memory_dir") or "",
                    "history": bool(s.get("history"))},
        "memory_dir_default": "~/.polycrew/shared/memory",
    }


def _mark_done(skipped: bool) -> None:
    user = _user_policy()
    user["setup"] = {"done": True, "at": round(time.time()), "skipped": skipped}
    write_json(policy_path(), user)


def _validate(choice: dict[str, Any]) -> None:
    ins = choice.get("instructions") or {}
    if ins.get("on"):
        targets = [a for a in (ins.get("targets") or []) if a in sync.AGENTS]
        if len(targets) < 2:
            raise settings.SettingError("shared instructions need at least two agents")
        if not sync.source_path().exists():
            src = ins.get("from")
            if src not in targets:
                raise settings.SettingError("pick which agent's current instructions to start from")
            if not sync.target_path(str(src)).exists():
                raise settings.SettingError(f"{src} has no instruction file yet to start from")


def apply(choice: dict[str, Any]) -> dict[str, Any]:
    """choice = {skip} (share nothing) or {peers, instructions: {on, from, targets}, memory: {on, dir}, history: {on}}."""
    if choice.get("skip"):
        choice = {"instructions": {"on": False}, "memory": {"on": False}, "history": {"on": False}, "_skipped": True}
    _validate(choice)
    pp = policy_path()
    before = pp.read_bytes() if pp.exists() else None
    had_source = sync.source_path().exists()
    try:
        return _apply(choice)
    except Exception:
        if before is None:
            pp.unlink(missing_ok=True)
        else:
            pp.write_bytes(before)
        if not had_source:  # a source created by this save goes too, so the user can pick again
            for f in (sync.source_path(), sync.shared_dir() / "state.json"):
                f.unlink(missing_ok=True)
        raise


def _apply(choice: dict[str, Any]) -> dict[str, Any]:
    changed: list[str] = []

    def put(key: str, value: Any) -> None:
        settings.set_value(key, value)  # as the user; validation errors propagate
        changed.append(key)

    if isinstance(choice.get("peers"), list):
        put("peers.enabled", [p for p in choice["peers"] if p in PEER_NEEDS])

    ins = choice.get("instructions") or {}
    sync_result = None
    if ins.get("on"):
        targets = [a for a in (ins.get("targets") or []) if a in sync.AGENTS]
        if not sync.source_path().exists():
            sync.init(str(ins.get("from")))
        put("sharing.instruction_targets", targets)
        put("sharing.instructions", True)
        sync_result = sync.sync()
        if not sync_result.get("ok"):
            raise settings.SettingError(f"shared instructions: {sync_result.get('error') or 'sync failed'}")
    elif "instructions" in choice:
        put("sharing.instructions", False)

    if "memory" in choice:
        mem = choice.get("memory") or {}
        if mem.get("on") and mem.get("dir") is not None:
            put("sharing.memory_dir", str(mem.get("dir") or ""))
        put("sharing.memory", bool(mem.get("on")))
    if "history" in choice:
        put("sharing.history", bool((choice.get("history") or {}).get("on")))

    _mark_done(bool(choice.get("_skipped")))
    return {"ok": True, "changed": changed, "sync": sync_result, "skipped": bool(choice.get("_skipped"))}


# ---------- terminal version

DISCLOSE = {
    "instructions": "Each agent's provider then receives the shared file with every session (Claude Code's goes to "
                    "Anthropic, Antigravity's to Google). Each file is backed up before polycrew first writes it.",
    "memory": "Your lead agents can read and write the notes, and a list of note names and one-line descriptions is "
              "shown to them at every session start. Their providers' terms apply to what they read.",
    "history": "At session start each agent sees titles of your recent conversations with the other one in the same "
               "project, and can read any of your conversations with it on request.",
}


def run_cli() -> int:
    """`polycrew setup` in a terminal: the same questions as the dashboard screen."""
    st = state()
    print("polycrew setup. Nothing is shared until you say yes.\n")
    for a, ok in st["agents"].items():
        print(f"  {'found' if ok else 'not found':9}  {a}")

    def ask(q: str, default: bool = False) -> bool:
        ans = input(f"{q} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        return default if not ans else ans.startswith("y")

    try:
        notes = {"opencode": " (free models may keep what they're sent)", "claude": " (uses your Claude plan)",
                 "agy-claude": " (uses your Antigravity quota)", "gemini": " (uses your Antigravity quota)"}
        avail = [p for p, ok in st["peers"]["available"].items() if ok]
        print()
        peers = [p for p in avail if ask(f"Let polycrew hand work to '{p}'{notes.get(p, '')}?", p in st["peers"]["enabled"])]
        choice: dict[str, Any] = {"peers": peers, "instructions": {"on": False}}
        present = [a for a in sync.AGENTS if st["agents"][a]]
        if len(present) >= 2 and ask(f"\nKeep one shared set of instructions across your agents?\n  {DISCLOSE['instructions']}\n "):
            targets = [a for a in present if a != "opencode" or
                       ask("  Include OpenCode? Free OpenCode models may keep what they're sent.", False)]
            have = [a for a in targets if st["instruction_files"][a]["exists"]]
            if len(targets) < 2:
                print("  Shared instructions need at least two agents; skipping.")
            elif st["shared_source_exists"]:
                choice["instructions"] = {"on": True, "targets": targets}
            elif not have:
                print("  None of these agents has an instruction file yet; skipping.")
            else:
                src = have[0]
                if len(have) > 1:
                    while True:
                        src = input(f"  Start from which agent's current file? {have} [{have[0]}] ").strip().lower() or have[0]
                        if src in have:
                            break
                choice["instructions"] = {"on": True, "targets": targets, "from": src}
        if ask(f"\nShare a memory folder between your agents?\n  {DISCLOSE['memory']}\n "):
            d = input(f"  Folder [{st['memory_dir_default']}]: ").strip()
            choice["memory"] = {"on": True, "dir": d}
        else:
            choice["memory"] = {"on": False}
        choice["history"] = {"on": ask(f"\nShare conversation history between your agents?\n  {DISCLOSE['history']}\n ")}
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled; nothing changed. You can also finish setup in the dashboard (polycrew dashboard).")
        return 1
    try:
        r = apply(choice)
    except (settings.SettingError, sync.SyncError) as e:
        print(f"error: {e} (nothing changed)")
        return 2
    print(f"\nSaved: {', '.join(r['changed']) or 'nothing changed'}. Change any of it later in the dashboard settings.")
    return 0
