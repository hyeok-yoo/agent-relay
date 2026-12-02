"""Paths, small helpers, secret redaction."""

from __future__ import annotations

import json
import os
import pathlib
import re
import threading
import secrets
import sys
from typing import Any

DEFAULT_PORT = 47811


def user_env(name: str) -> str:
    """Env var, falling back to the Windows per-user registry value.

    The daemon is often spawned by an MCP process that started before the user set the variable,
    so os.environ alone would miss a freshly added API key until every Claude session restarts.
    """
    val = os.environ.get(name, "")
    if val or os.name != "nt":
        return val
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0] or "")
    except OSError:
        return ""


ENTRY = pathlib.Path(__file__).resolve().parent.parent / "polycrew_entry.py"
HAS_SLACK = pathlib.Path(__file__).with_name("slack.py").exists()  # private add-on, not in the public repo


def owner_only(path: pathlib.Path) -> None:
    """Restrict a file or directory to the current user. Raises if that cannot be done."""
    if os.name == "nt":
        import subprocess
        user = os.environ.get("USERNAME") or ""
        r = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(OI)(CI)F" if path.is_dir()
                            else f"{user}:F"], capture_output=True)
        if r.returncode != 0:
            raise OSError(f"icacls failed on {path}: {r.stderr.decode(errors='replace').strip()}")
    else:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)


def write_private(path: pathlib.Path, text: str) -> None:
    """Create or replace a file readable only by the current user (POSIX: mode 0600 from creation)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def console_python() -> str:
    """Interpreter for hook commands. pythonw.exe (used for the hidden daemon) has no stdout, so a guard started
    with it could never deliver a deny; always use the console python next to it."""
    import sys
    exe = pathlib.Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return sys.executable


def uri_to_path(uri: str) -> str:
    """file:// URI to a local path: keeps Windows drive letters (file:///C:/x, file://C:/x) and UNC hosts."""
    import urllib.parse
    u = urllib.parse.urlparse(uri)
    if u.scheme != "file":
        return uri
    path = urllib.parse.unquote(u.path)
    host = urllib.parse.unquote(u.netloc)
    if re.match(r"^[A-Za-z]:$", host):
        return host + path
    if host and host != "localhost":
        return f"//{host}{path}"
    return path[1:] if re.match(r"^/[A-Za-z]:", path) else path


def entry_cmd() -> str:
    """Shell command prefix that runs this install's launcher."""
    return f'python "{ENTRY.as_posix()}"'


class Watch:
    """Job liveness: expires after `idle_s` with no peer activity, or after `max_s` in total (0 = off)."""

    def __init__(self, idle_s: float, max_s: float) -> None:
        import time
        self._time = time.time
        self.start = self.last = time.time()
        self.idle_s, self.max_s = idle_s, max_s

    def touch(self) -> None:
        self.last = self._time()

    def expired(self) -> str | None:
        now = self._time()
        if self.max_s and now - self.start > self.max_s:
            return f"stopped: job exceeded {self.max_s / 60:.0f} min in total (setting limits.max_job_min)"
        if self.idle_s and now - self.last > self.idle_s:
            return f"stopped: no peer activity for {self.idle_s / 60:.0f} min (setting limits.idle_timeout_min)"
        return None

    def remaining(self) -> float:
        """Seconds a blocking call may wait before the next liveness check is due."""
        return 5.0


def _link_legacy(legacy: pathlib.Path, target: pathlib.Path) -> None:
    """Leave ~/.agent-relay pointing at ~/.polycrew, so paths users wrote into their own configs before the rename
    (e.g. an opencode `{file:~/.agent-relay/secrets/...}` key) keep working. Best effort."""
    try:
        if os.name == "nt":  # a junction needs no admin rights or developer mode, unlike a symlink
            import subprocess
            subprocess.run(["cmd", "/c", "mklink", "/J", str(legacy), str(target)], capture_output=True, timeout=10)
        else:
            os.symlink(target, legacy, target_is_directory=True)
    except Exception:  # noqa: BLE001 - the move already succeeded; a missing link only affects hand-made configs
        pass


def data_dir() -> pathlib.Path:
    override = os.environ.get("POLYCREW_HOME", "").strip()
    p = pathlib.Path(override).expanduser() if override else pathlib.Path.home() / ".polycrew"
    legacy = pathlib.Path.home() / ".agent-relay"  # this project was called agent-relay before 0.2
    if not override and not p.exists() and legacy.is_dir():
        try:
            os.replace(legacy, p)
        except OSError:
            return legacy  # in use by an old process; moved on the next start
        _link_legacy(legacy, p)
    if not p.exists():
        p.mkdir(parents=True)
        try:
            owner_only(p)
        except OSError:
            pass  # best effort; the token file below is still created private
    return p


BASE_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "USERPROFILE",
    "HOMEDRIVE", "HOMEPATH", "HOME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "USERNAME", "USER", "LOGNAME", "USERDOMAIN",
    "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "LANG", "LC_ALL", "LC_CTYPE", "TERM",
    "SHELL", "PYTHONIOENCODING", "PYTHONUTF8", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE",
    "NODE_EXTRA_CA_CERTS", "POLYCREW_HOME", "POLYCREW_PORT", "POLYCREW_PROJECTS_ROOT",
}
ENV_PREFIXES = ("ANTIGRAVITY_", "AGY_", "OPENCODE_")


def peer_env() -> dict[str, str]:
    """Environment for peer processes: system basics only, never the user's API keys or tokens."""
    from .policy import load_policy
    extra = set((load_policy().get("security") or {}).get("peer_env") or [])
    return {k: v for k, v in os.environ.items()
            if k in BASE_ENV or k.upper() in BASE_ENV or k in extra or k.upper().startswith(ENV_PREFIXES)}


def protected_paths(raw: bool = False) -> list[str]:
    """Absolute paths peers must never touch (security.protected_paths). raw=True keeps the original case
    (for tools that match patterns case-sensitively); otherwise normalised for is_within()."""
    from .policy import load_policy
    pol = load_policy()
    items = [str(i) for i in (pol.get("security") or {}).get("protected_paths") or []]
    # Places polycrew itself knows hold agent configs or shared data, whatever the list says:
    items.append("~/.claude.json")  # Claude Code user config (MCP entries, tokens)
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        items.append(os.environ["CLAUDE_CONFIG_DIR"])
    sharing = pol.get("sharing") or {}
    if str(sharing.get("memory_dir") or "").strip():
        items.append(str(sharing["memory_dir"]))
    items += [str(v) for v in (sharing.get("paths") or {}).values() if v]
    out = []
    for item in items:
        p = os.path.abspath(os.path.expanduser(item.replace("{polycrew_home}", str(data_dir())).replace("{relay_home}", str(data_dir()))))
        q = p if raw else norm_path(p)
        if q not in out:
            out.append(q)
    return out


def db_path() -> pathlib.Path:
    d = data_dir()
    p = d / "polycrew.db"
    legacy = d / "relay.db"  # name before 0.2; keep jobs, sessions and the scorecard across the rename
    if not p.exists() and legacy.exists():
        try:
            for suffix in ("", "-wal", "-shm"):
                src = d / f"relay.db{suffix}"
                if src.exists():
                    os.replace(src, d / f"polycrew.db{suffix}")
        except OSError:
            return legacy  # held open by an old process; moved on the next start
    return p


def port() -> int:
    try:
        return int(os.environ.get("POLYCREW_PORT", "") or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def token() -> str:
    """Per-install secret required by the daemon API (blocks other local apps and web pages)."""
    f = data_dir() / "token"
    if not f.exists():
        write_private(f, secrets.token_urlsafe(24))
    return f.read_text(encoding="utf-8").strip()


def lock_flag() -> pathlib.Path:
    """Exists only while a delegated edit job holds locks; the Claude hook skips Python without it."""
    return data_dir() / "edit-lock"


def policy_path() -> pathlib.Path:
    return data_dir() / "policy.json"


def configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def read_json(path: pathlib.Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # concurrent writers never share a temp file
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: another writer is replacing the same file right now
                if attempt == 19:
                    raise
                import time
                time.sleep(0.05)
    finally:
        if tmp.exists():
            tmp.unlink()


_NS_PREFIX_RE = re.compile(r"^[\\/]{2}[?.][\\/](UNC[\\/])?", re.I)


def strip_ns(path: str) -> str:
    r"""Drop a Win32 namespace prefix (\\?\C:\x -> C:\x, \\?\UNC\h\s -> \\h\s) so every spelling compares alike."""
    m = _NS_PREFIX_RE.match(path)
    if not m:
        return path
    rest = path[m.end():]
    return "\\\\" + rest if m.group(1) else rest


def is_network_path(path: str) -> bool:
    """UNC or //host paths. Resolving them would make this process contact the host, so callers refuse them first."""
    p = strip_ns(str(path).strip())
    return p.startswith(("\\\\", "//")) or bool(re.match(r"^[a-z][a-z0-9+.-]*://", p, re.I))


def norm_path(path: str) -> str:
    """Absolute, case-normalised, with symlinks/junctions resolved so a link inside scope cannot point outside it.
    Namespace prefixes are stripped first, and case is folded on macOS (case-insensitive volumes by default)."""
    path = strip_ns(str(path))
    try:
        out = os.path.normcase(os.path.realpath(path))
    except (OSError, ValueError):
        out = os.path.normcase(os.path.abspath(path))
    return out.lower() if sys.platform == "darwin" else out


def is_within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def paths_overlap(a: str, b: str) -> bool:
    return is_within(a, b) or is_within(b, a)


_REDACT = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]{12,}"), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "sk-[REDACTED]"),
    (re.compile(r"\bnvapi-[A-Za-z0-9_\-]{20,}"), "nvapi-[REDACTED]"),
    (re.compile(r"\bxox[abeprs]-[A-Za-z0-9\-.]{10,}"), "xox-[REDACTED]"),
    (re.compile(r"\bxapp-[A-Za-z0-9\-]{10,}"), "xapp-[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "github_pat_[REDACTED]"),
    (re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"), "AKIA[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "[JWT_REDACTED]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[PRIVATE_KEY_REDACTED]"),
    (re.compile(r"hooks\.slack\.com/services/[A-Za-z0-9/]+"), "hooks.slack.com/services/[REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|x-api-key|password|secret|token)(\s*[:=]\s*)[\"']?[A-Za-z0-9._\-]{16,}"), r"\1\2[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "gh_[REDACTED]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*basic\s+)[A-Za-z0-9+/=]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\b([a-z][a-z0-9+.-]{1,15}://[^\s:/@]+:)[^\s@/]{3,}@"), r"\1[REDACTED]@"),
    (re.compile(r"\bprivate_[A-Za-z0-9_\-]{10,}"), "private_[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), "AIza[REDACTED]"),
    (re.compile(r"\b\d{8,12}:[A-Za-z0-9_\-]{30,}"), "[TG_TOKEN_REDACTED]"),
]


def redact(text: str) -> str:
    out = text or ""
    try:
        tok = (data_dir() / "token").read_text(encoding="utf-8").strip()
        if tok:
            out = out.replace(tok, "[POLYCREW_TOKEN_REDACTED]")
    except OSError:
        pass
    for pat, repl in _REDACT:
        out = pat.sub(repl, out)
    return out
