"""Routing policy (level -> model/effort) and the write guard used by hooks.

Levels are the only thing Claude picks: light | std | deep. Model ids and effort values live
here and in ~/.polycrew/policy.json, so a model change never touches Claude's instructions.
User rule (2026-11-24): high is the default everywhere; never run small models at low/medium.
"light" therefore means "big model at low effort", not "small model".
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sys
from typing import Any

from .util import (configure_stdio, is_network_path, is_within, norm_path, paths_overlap, policy_path,
                   read_json, write_json)

LEVELS = ("light", "std", "deep")
# Which agent leads (calls crew_ask). A peer that is the lead's own runtime is not offered to it.
LEADS = ("claude", "antigravity")
LEAD_NAME = {"claude": "Claude Code", "antigravity": "Antigravity"}
LEAD_OWN = {"claude": {"claude"}, "antigravity": {"gemini"}}
# The command each peer runs on. A peer whose command is missing is never offered, so any subset of the three
# agents works: Claude Code alone with opencode, Antigravity alone, and so on.
PEER_BIN = {"gemini": "agy", "agy-claude": "agy", "opencode": "opencode", "claude": "claude"}


def peer_installed(peer: str) -> bool:
    return shutil.which(PEER_BIN.get(peer, peer)) is not None

DEFAULT_POLICY: dict[str, Any] = {
    "peers": {"enabled": ["gemini", "agy-claude", "opencode", "claude"]},
    "models": {"on_change": "auto"},  # auto: the lead Claude reviews new models and re-routes by itself
    "gemini": {
        "light": "gemini-4-neon-low",
        "std": "gemini-4-neon-high",
        "deep": "gemini-4-neon-xhigh",
        "deep_fallback": "gemini-4-neon-high",
    },
    "claude": {                 # Claude Code run headless (`claude -p`) on your own Claude plan; for non-Claude leads
        "light": "sonnet",      # aliases follow the newest Sonnet/Opus without edits
        "std": "opus",
        "deep": "opus",
        "effort": {"light": "high", "std": "high", "deep": "xhigh"},
        "max_jobs_per_day": 20,
    },
    "agy-claude": {
        "light": "claude-sonnet-5-5-high",
        "std": "claude-opus-5-5-high",
        "deep": "claude-opus-5-5-high",
    },
    "opencode": {
        "models": [
            "opencode/hy4-flash-free",          # AA index 35 (2026-11-28) > DeepSeek 32
            "opencode/deepseek-v4.1-flash-free",
            "opencode/mimo-v2.6-flash-free",
            "nvidia/z-ai/glm-5.3-flash",
            "nvidia/moonshotai/kimi-k3.1-pro",
        ],
        # Models tried first for a level, before "models". BYOK providers (own API key, rate-limited, not
        # in the opencode free registry) skip the registry/free check.
        "level_models": {"deep": ["nvidia/moonshotai/kimi-k3.1-pro"]},
        "byok_providers": ["nvidia"],
        "variant": {"light": "high", "std": "high", "deep": "max"},
        "blocked_substrings": ["big-pickle", "tidepool", "seaglass", "iceman", "flint", "nemotron"],
    },
    "gates": {
        "agy_claude_min_weekly_pct": 50,
        "agy_claude_min_5h_pct": 30,
        "gemini_min_5h_pct": 10,
        "gemini_min_weekly_pct": 5,
    },
    "limits": {
        "max_prompt_chars": 20000,
        "max_return_chars": 6000,
        "idle_timeout_min": 10,     # cancel only after this long with no peer activity at all
        "max_job_min": 120,         # hard cap per job; 0 = none
        "session_idle_hours": 12,
    },
    "antigravity": {            # keep traffic on the personal Antigravity login low
        "max_jobs_per_day": 8,
        "quota_max_age_hours": 6,   # read only right before a delegation, never on a timer
        "claude_quota_max_age_hours": 1,
        "models_max_age_days": 7,
    },
    "security": {
        "agy_edit_commands": "harness",   # reject agy's own permission asks in edit jobs; see settings.py
        "opencode_edit_tests": False,
        "protected_paths": ["{polycrew_home}", "~/.claude", "~/.ssh", "~/.gemini", "~/.config/opencode",
                            "~/.local/share/opencode", "~/.aws", "~/.ai-shared"],
        "peer_env": [],
    },
    "sharing": {                # off until the user opts in (setup screen or `polycrew sync init`)
        "instructions": False,
        "instruction_targets": ["claude", "antigravity"],  # OpenCode free models may keep input: opt-in only
        "paths": {},
        "memory": False,         # shared notes folder, read/written through crew_memory
        "memory_dir": "",        # empty = ~/.polycrew/shared/memory
        "history": False,        # show the other agent's recent conversations at session start
    },
    "retention": {
        "close_idle_days": 7,   # hide from the list; nothing deleted
        "delete_days": 0,       # 0 = never delete automatically
    },
}


def load_policy() -> dict[str, Any]:
    pol = copy.deepcopy(DEFAULT_POLICY)
    user = read_json(policy_path(), {}) or {}
    for key, val in user.items():
        if isinstance(val, dict) and isinstance(pol.get(key), dict):
            pol[key].update(val)
        else:
            pol[key] = val
    return pol


def save_default_policy_if_missing() -> None:
    if not policy_path().exists():
        write_json(policy_path(), DEFAULT_POLICY)


def resolve_agy_model(peer: str, level: str, pol: dict[str, Any], available: set[str] | None) -> str:
    table = pol[peer]
    model = table.get(level) or table["std"]
    if available and model not in available:
        fb = table.get(f"{level}_fallback") or table["std"]
        if fb in available:
            return fb
    return model


def opencode_allowed(model: str, pol: dict[str, Any]) -> bool:
    """Allowlist first: a new free model (often a stealth one that trains on input) stays unusable until listed."""
    oc = pol["opencode"]
    return model in oc.get("models", []) and not any(s in model for s in oc.get("blocked_substrings", []))


# ---------------------------------------------------------------- guard ---------------------------

WRITE_TOOL_RE = re.compile(r"write|edit|replace|delete|remove|move|rename|create|patch|apply", re.I)
READ_TOOL_PREFIX = ("read", "view", "list", "grep", "find", "search", "get")
CLAUDE_WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

DESTRUCTIVE_CMD_RE = re.compile(
    r"\bgit\s+(push|commit|reset\s+--hard|clean\s+-\w*f|rebase|filter-branch)\b"
    r"|\brm\s+-\w*(rf|fr)\w*\b"
    r"|\bRemove-Item\b[^\n|;]*-Recurse"
    r"|\b(rd|rmdir)\s+/s\b|\bdel\s+/[sq]\b"
    r"|\bformat\s+[a-z]:"
    r"|\b(shutdown|Restart-Computer|Stop-Computer|diskpart)\b"
    r"|\breg\s+(add|delete)\b",
    re.I,
)
READONLY_WRITE_CMD_RE = re.compile(
    r"(?<![\d>=<-])>(?!\s*(?:&\d|nul\b|\$null|/dev/null))"
    r"|\b(Set-Content|Add-Content|Out-File|New-Item|Copy-Item|Move-Item|Rename-Item|Remove-Item)\b"
    r"|(^|[;&|]\s*)(mv|cp|mkdir|touch|rm|del)\s"
    r"|\bsed\s+-i\b"
    r"|\bgit\s+(add|stash|checkout|switch|merge|apply|restore)\b",
    re.I,
)


RO_COMMAND_RE = re.compile(
    r"^\s*(git\s+(status|log|diff|show|blame|ls-files|grep|rev-parse|branch)\b|ls|dir|cat|type|head|tail|wc|rg|grep|"
    r"findstr|Get-Content|gc|Get-ChildItem|gci|Select-String|sls|tree|pwd|Get-Location|where|which|"
    r"python\s+--version|node\s+--version)(\s|$)", re.I)
RO_COMMAND_BAD = re.compile(r"[>|;&`]|\$\(|--pre\b|--output\b|\s-o\s|-OutFile", re.I)


PATH_TOKEN_RE = re.compile(r"""[^\s"'`=<>|;&()]*[\\/~][^\s"'`<>|;&()]*""")


def _mentions_protected(text: str, protected: list[str]) -> str:
    """A protected path named in a shell command, in any spelling: raw text, or a path-like token that resolves
    (symlinks, macOS /var -> /private/var, Windows 8.3 short names, ~) into a protected folder."""
    from .util import protected_paths
    low = text.lower().replace("\\", "/")
    for p in protected + protected_paths(raw=True):
        if p.lower().replace("\\", "/") in low:
            return p
    for marker in (".polycrew", ".agent-relay", "/.claude/", "/.ssh/", ".claude.json"):
        if marker in low:
            return marker
    for tok in PATH_TOKEN_RE.findall(text):
        try:
            resolved = norm_path(os.path.expanduser(tok))
        except (OSError, ValueError):
            continue
        for p in protected:
            if is_within(resolved, p):
                return p
    return ""


def parse_payload(payload: dict[str, Any], agent: str) -> tuple[str, list[str], str, str]:
    """Return (tool_name, paths, shell_command, artifact_dir) from an agy or Claude hook payload."""
    paths: list[str] = []
    command = ""
    if agent == "agy":
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        name = str(tc.get("name") or "")
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        for key, val in args.items():
            k = key.lower()
            if isinstance(val, str) and val.strip() and (any(w in k for w in ("path", "dir", "root", "file", "uri"))):
                paths.append(val.strip())
        if name in ("run_command", "send_command_input"):
            command = str(args.get("CommandLine") or args.get("Input") or args.get("command") or args.get("input") or "")
        artifact = str(payload.get("artifactDirectoryPath") or "")
    else:
        name = str(payload.get("tool_name") or "")
        ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        for key in ("file_path", "notebook_path", "path"):  # path: Grep/Glob search roots
            v = ti.get(key)
            if isinstance(v, str) and v.strip():
                paths.append(v.strip())
        if name in ("Bash", "PowerShell"):
            command = str(ti.get("command") or "")
        artifact = ""
    cwd = str(payload.get("cwd") or "")
    paths = [os.path.expanduser(p) for p in paths]  # tools expand ~ themselves; the guard must see the same file
    paths = [p if os.path.isabs(p) or not cwd else os.path.join(cwd, p) for p in paths]
    return name, paths, command, artifact


def is_write_tool(name: str, agent: str) -> bool:
    if agent == "claude":
        return name in CLAUDE_WRITE_TOOLS
    low = name.lower()
    if low.startswith(READ_TOOL_PREFIX):
        return False
    return bool(WRITE_TOOL_RE.search(low))


def _touch(kind: str, value: str) -> None:
    log = os.environ.get("POLYCREW_TOUCH_LOG", "").strip()
    if log:
        try:
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"{kind}\t{value}\n")
        except Exception:
            pass


def decide_delegated(agent: str, name: str, paths: list[str], command: str, artifact: str) -> tuple[bool, str]:
    """Rules inside a polycrew-spawned peer process (POLYCREW_ACTIVE=1)."""
    from .util import protected_paths
    mode = os.environ.get("POLYCREW_MODE", "ro")
    scope = [norm_path(p) for p in os.environ.get("POLYCREW_SCOPE", "").split(os.pathsep) if p.strip()]
    art = norm_path(artifact) if artifact else ""
    for p in paths:  # before any resolving: resolving a network path would contact the host
        if is_network_path(p):
            return False, f"Blocked by polycrew: network paths ({p}) are not allowed. Work with local files."
    protected = protected_paths()
    norm = [norm_path(p) for p in paths]
    for p in norm:
        if any(is_within(p, x) for x in protected):
            return False, f"Blocked by polycrew: {p} is a protected path (secrets / agent configs). Do not access it."
        if not is_write_tool(name, agent) and any(is_within(x, p) and x != p for x in protected):
            # a folder that contains a protected one: listing or searching it would reach inside
            return False, (f"Blocked by polycrew: {p} contains a protected path. "
                           "Work inside the project folder instead.")
    if command:
        hit = _mentions_protected(command, protected)
        if hit:
            return False, f"Blocked by polycrew: command touches a protected path ({hit})."
        if DESTRUCTIVE_CMD_RE.search(command):
            return False, "Blocked by polycrew: destructive command (git commit/push/reset, recursive delete...) is not allowed."
        if mode == "ro":
            if name == "send_command_input" or not RO_COMMAND_RE.search(command) or RO_COMMAND_BAD.search(command) \
                    or READONLY_WRITE_CMD_RE.search(command):
                return False, ("Blocked by polycrew: read-only task; only simple read commands (git status/log/diff, "
                               "ls, cat, rg...) without pipes or redirects are allowed. Use your file tools or answer in text.")
            return True, ""
        _touch("C", command.replace("\n", " ")[:300])
        return True, ""
    if not is_write_tool(name, agent):
        return True, ""
    if norm and art and all(is_within(p, art) for p in norm):
        return True, ""
    if mode != "rw":
        return False, "Blocked by polycrew: read-only task; file writes are not allowed. Answer in text."
    if not norm:
        return False, f"Blocked by polycrew: cannot tell which file {name} writes, so it cannot be scope-checked."
    for p in norm:
        if not any(is_within(p, s) for s in scope):
            return False, f"Blocked by polycrew: {p} is outside scope ({'; '.join(scope)}). Report needed changes in text."
    for p in paths:
        _touch("W", p)
    return True, ""


def decide_interactive(agent: str, name: str, paths: list[str]) -> tuple[bool, str]:
    """In the user's own sessions: refuse edits to paths a running delegated edit job has locked."""
    if not paths or not is_write_tool(name, agent):
        return True, ""
    from .store import Store  # local import keeps the guard light when no DB exists

    locks = Store.open_readonly_locks()
    for p in paths:
        pn = norm_path(p)
        for raw, lock_norm, owner, job_id in locks:
            if owner != agent and (is_within(pn, lock_norm) or is_within(lock_norm, pn)):
                return False, (f"{raw} is locked by delegated job {job_id} ({owner}). "
                               "Work on other files or wait; `polycrew unlock` releases a dead lock.")
    return True, ""


SEARCH_TOOLS = {"Grep", "Glob"}
BAD_PATTERN_RE = re.compile(r"(^|[\\/])\.\.([\\/]|$)|^[~/\\]|^[A-Za-z]:")


def check_search(payload: dict[str, Any]) -> tuple[bool, str]:
    """Grep/Glob read everything under a root: refuse roots that contain a protected path, and patterns that
    climb out of the root."""
    from .util import protected_paths
    ti = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = str(payload.get("cwd") or os.getcwd())
    root = os.path.expanduser(str(ti.get("path") or cwd))
    if is_network_path(root):
        return False, "Blocked by polycrew: network paths are not allowed. Search local files."
    root = norm_path(root if os.path.isabs(root) else os.path.join(cwd, root))
    for x in protected_paths():
        if paths_overlap(root, x):
            return False, (f"Blocked by polycrew: searching {root} would reach a protected path ({x}). "
                           "Search inside the project folder instead.")
    for key in ("pattern", "glob"):
        v = ti.get(key)
        if key == "pattern" and payload.get("tool_name") == "Grep":
            continue  # Grep's pattern is a regex, not a path
        if isinstance(v, str) and BAD_PATTERN_RE.search(v.strip()):
            return False, "Blocked by polycrew: file patterns must stay relative to the search folder (no .., ~ or absolute paths)."
    return True, ""


MCP_TOOL_NAMES = {"call_mcp_tool", "list_resources", "read_resource", "mcp_call", "use_mcp_tool"}


def is_mcp_tool(name: str) -> bool:
    low = name.lower()
    return low in MCP_TOOL_NAMES or low.startswith("mcp__") or low.startswith("mcp_")


def check(payload: dict[str, Any], agent: str) -> tuple[bool, str]:
    name, paths, command, artifact = parse_payload(payload, agent)
    if os.environ.get("POLYCREW_ACTIVE") == "1" and is_mcp_tool(name):
        # A peer inherits the user's MCP servers (polycrew itself, smart-home, mail...). None of them are for it.
        return False, "Blocked by polycrew: MCP tools are not available to polycrew sub-agents. Use your file tools."
    if os.environ.get("POLYCREW_ACTIVE") == "1" and agent == "claude" and name in SEARCH_TOOLS:
        ok, why = check_search(payload)
        if not ok:
            return ok, why
    if os.environ.get("POLYCREW_ACTIVE") == "1":
        return decide_delegated(agent, name, paths, command, artifact)
    return decide_interactive(agent, name, paths)


def run_guard(agent: str) -> int:
    """Hook entry point. In the user's own sessions it fails open on internal errors so a bug never bricks an
    editor; inside a polycrew-spawned peer (POLYCREW_ACTIVE=1) it fails closed."""
    configure_stdio()
    allowed, reason = True, ""
    try:
        raw = sys.stdin.read() if sys.stdin and not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            allowed, reason = check(payload, agent)
    except Exception as exc:  # noqa: BLE001
        delegated = os.environ.get("POLYCREW_ACTIVE") == "1"
        allowed, reason = (not delegated), (f"Blocked by polycrew: guard error ({type(exc).__name__})" if delegated else "")
    if agent == "agy":
        print(json.dumps({"decision": "allow"} if allowed else {"decision": "deny", "reason": reason}, ensure_ascii=False))
    elif not allowed:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}, ensure_ascii=False))
    return 0
