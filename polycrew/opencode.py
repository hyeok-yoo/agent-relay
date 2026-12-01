"""OpenCode backend: one polycrew-owned `opencode serve` on localhost, sessions over its HTTP API.

The user watches the same sessions with `opencode attach http://127.0.0.1:<port>` (TUI) or the web UI.
Safety comes from per-session permission rules sent at creation (last matching rule wins):
read-only sessions cannot edit and may run only an allowlist of read commands; edit sessions may
edit only inside scope and run the allowlist plus test runners.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .util import data_dir, peer_env, protected_paths, user_env, write_private

OC_PORT = int(os.environ.get("POLYCREW_OPENCODE_PORT", "47812") or 47812)

READ_COMMANDS = ["git status*", "git log*", "git diff*", "git show*", "git blame*", "git ls-files*", "ls*", "dir*",
                 "cat *", "type *", "head *", "tail *", "wc *", "rg *", "grep *", "findstr *", "Get-Content *",
                 "Get-ChildItem*", "Select-String *", "tree*", "python --version", "node --version"]
TEST_COMMANDS = ["python -m pytest*", "python -m unittest*", "pytest*", "npm test*", "npm run test*", "npx vitest*", "go test*", "cargo test*"]


def _password() -> str:
    f = data_dir() / "opencode-password"
    if not f.exists():
        write_private(f, secrets.token_urlsafe(18))
    return f.read_text(encoding="utf-8").strip()


def permission_rules(mode: str, cwd: str, scope: list[str] | None) -> list[dict[str, str]]:
    rules = [
        {"permission": "*", "pattern": "*", "action": "deny"},
        {"permission": "read", "pattern": "*", "action": "allow"},
        {"permission": "glob", "pattern": "*", "action": "allow"},
        {"permission": "grep", "pattern": "*", "action": "allow"},
        {"permission": "list", "pattern": "*", "action": "allow"},
        {"permission": "webfetch", "pattern": "*", "action": "allow"},
        {"permission": "websearch", "pattern": "*", "action": "allow"},
        {"permission": "todowrite", "pattern": "*", "action": "allow"},
        {"permission": "todoread", "pattern": "*", "action": "allow"},
    ]
    from .policy import load_policy
    sec = load_policy()["security"]
    rules += [{"permission": "bash", "pattern": c, "action": "allow"} for c in READ_COMMANDS]
    if mode == "rw":
        if sec.get("opencode_edit_tests"):
            rules += [{"permission": "bash", "pattern": c, "action": "allow"} for c in TEST_COMMANDS]
        for s in scope or [cwd]:
            absol = os.path.abspath(os.path.join(cwd, s))
            rel = os.path.relpath(absol, cwd).replace("\\", "/")
            pats = {absol, absol.replace("\\", "/")}
            pats |= {rel} if rel != "." else {"*"}
            for p in list(pats):
                rules.append({"permission": "edit", "pattern": p, "action": "allow"})
                if not p.endswith("*") and os.path.isdir(absol):
                    rules.append({"permission": "edit", "pattern": p.rstrip("/\\") + "/**", "action": "allow"})
    # Later rules win. Read-only commands must not chain, redirect or use flags that write or execute
    # (rg --pre runs a program, git diff/log --output writes a file).
    rules += [{"permission": "bash", "pattern": p, "action": "deny"}
              for p in ("*>*", "*|*", "*;*", "*&*", "*`*", "*$(*", "*--pre*", "*--output*", "*-o *")]
    for base in protected_paths(raw=True):
        for form in {base, base.replace("\\", "/")}:
            for perm in ("read", "edit", "glob", "grep", "list"):
                rules += [{"permission": perm, "pattern": form, "action": "deny"},
                          {"permission": perm, "pattern": form.rstrip("/\\") + "/**", "action": "deny"}]
            rules.append({"permission": "bash", "pattern": f"*{form}*", "action": "deny"})
    return rules


class OpenCodeBackend:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.base = f"http://127.0.0.1:{OC_PORT}"
        self.auth = "Basic " + base64.b64encode(f"opencode:{_password()}".encode()).decode()

    # -- server lifecycle --------------------------------------------------------------------------
    def _port_open(self) -> bool:
        with socket.socket() as s:
            s.settimeout(0.5)
            return s.connect_ex(("127.0.0.1", OC_PORT)) == 0

    def ensure_server(self) -> None:
        with self._lock:
            if self._port_open():
                try:
                    self._http("GET", "/session/status", timeout=5)
                    return
                except Exception as exc:
                    raise RuntimeError(f"port {OC_PORT} is taken by something that is not our opencode server: {exc}")
            exe = shutil.which("opencode")
            if not exe:
                raise RuntimeError("opencode CLI not found on PATH (npm i -g opencode-ai)")
            env = peer_env()
            env["OPENCODE_SERVER_PASSWORD"] = _password()
            # Delegated sessions must not receive the user's personal CLAUDE.md or Claude skills.
            env["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
            from .policy import load_policy
            for prov in load_policy()["opencode"].get("byok_providers") or []:
                key = f"{prov.upper()}_API_KEY"
                if not env.get(key) and user_env(key):
                    env[key] = user_env(key)
            log = open(data_dir() / "opencode-serve.log", "ab")
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self.proc = subprocess.Popen([exe, "serve", "--port", str(OC_PORT), "--hostname", "127.0.0.1"],
                                         stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=env,
                                         cwd=str(data_dir()), creationflags=flags)
            for _ in range(60):
                time.sleep(0.5)
                if self._port_open():
                    return
            raise RuntimeError("opencode serve did not come up within 30s (see opencode-serve.log)")

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    # -- http --------------------------------------------------------------------------------------
    def _http(self, method: str, path: str, body: Any = None, directory: str = "", timeout: float = 60) -> Any:
        if directory:
            path += ("&" if "?" in path else "?") + "directory=" + urllib.parse.quote(directory)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Authorization": self.auth, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(f"opencode {method} {path.split('?')[0]} -> {exc.code}: {detail}") from None
        return json.loads(raw) if raw.strip() else None

    # -- sessions ----------------------------------------------------------------------------------
    def create_session(self, cwd: str, title: str, mode: str, scope: list[str] | None) -> str:
        self.ensure_server()
        res = self._http("POST", "/session", {"title": title, "permission": permission_rules(mode, cwd, scope)},
                         directory=cwd)
        return res["id"]

    def delete_session(self, sid: str, cwd: str) -> None:
        self.ensure_server()
        self._http("DELETE", f"/session/{sid}", directory=cwd, timeout=15)

    def session_mode(self, sid: str, cwd: str) -> str | None:
        """Mode a polycrew session was created with (from its title tag), or None if it is gone."""
        try:
            info = self._http("GET", f"/session/{sid}", directory=cwd, timeout=10) or {}
        except Exception:
            return None
        title = str(info.get("title") or "")
        return "rw" if title.endswith("[rw]") else "ro" if title.endswith("[ro]") else "unknown"

    def session_exists(self, sid: str, cwd: str) -> bool:
        return self.session_mode(sid, cwd) is not None

    def _watch_events(self, sid: str, cwd: str, stop: threading.Event, watch: Any,
                      emit: Callable[[str, dict[str, Any]], None]) -> None:
        """Follow opencode's SSE stream for this session: liveness for the idle timeout, activity for the dashboard."""
        roles: dict[str, str] = {}
        seen: dict[str, int] = {}
        try:
            req = urllib.request.Request(self.base + "/event?directory=" + urllib.parse.quote(cwd),
                                         headers={"Authorization": self.auth, "Accept": "text/event-stream"})
            with urllib.request.urlopen(req, timeout=30) as r:
                for raw in r:
                    if stop.is_set():
                        return
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:])
                    except ValueError:
                        continue
                    props = ev.get("properties") or {}
                    if ev.get("type") == "message.updated":
                        info = props.get("info") or {}
                        if info.get("sessionID") == sid:
                            roles[str(info.get("id"))] = str(info.get("role"))
                        continue
                    if ev.get("type") != "message.part.updated":
                        continue
                    part = props.get("part") or {}
                    if part.get("sessionID") != sid or roles.get(str(part.get("messageID"))) == "user":
                        continue
                    watch.touch()
                    ptype, pid = part.get("type"), str(part.get("id"))
                    if ptype in ("text", "reasoning"):
                        full = str(part.get("text") or "")
                        delta = props.get("delta") if isinstance(props.get("delta"), str) else full[seen.get(pid, 0):]
                        seen[pid] = len(full)
                        if delta:
                            emit("text" if ptype == "text" else "thought", {"text": delta})
                    elif ptype == "tool":
                        st = part.get("state") or {}
                        inp = st.get("input") if isinstance(st.get("input"), dict) else {}
                        paths = [str(inp[k]) for k in ("filePath", "path", "file_path") if isinstance(inp.get(k), str)]
                        emit("tool", {"tool_id": str(part.get("callID") or pid), "title": str(st.get("title") or part.get("tool") or ""),
                                      "tool_kind": str(part.get("tool") or ""), "status": str(st.get("status") or ""),
                                      "paths": paths, "command": str(inp.get("command") or "")[:500]})
                    elif ptype == "step-start":
                        emit("thought", {"text": ""})
        except Exception:
            return  # activity is best effort; the job itself does not depend on it

    def run(self, remote_id: str | None, cwd: str, model: str, variant: str, prompt: str, watch: Any,
            mode: str = "ro", scope: list[str] | None = None, title: str = "polycrew",
            on_event: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
        self.ensure_server()
        # Permission rules are fixed per session: reuse a session only when it was created for this same mode,
        # so a read-only turn never inherits an earlier edit job's write permissions.
        if remote_id and (mode == "rw" or self.session_mode(remote_id, cwd) != "ro"):
            remote_id = None
        sid = remote_id or self.create_session(cwd, f"{title} [{mode}]", mode, scope)
        provider, _, model_id = model.partition("/")
        body: dict[str, Any] = {"model": {"providerID": provider, "modelID": model_id},
                                "parts": [{"type": "text", "text": prompt}]}
        if variant:
            body["variant"] = variant
        stop = threading.Event()
        threading.Thread(target=self._watch_events, args=(sid, cwd, stop, watch, on_event or (lambda k, d: None)),
                         daemon=True, name=f"oc-events-{sid[:8]}").start()
        box: dict[str, Any] = {}

        def post() -> None:
            try:
                box["res"] = self._http("POST", f"/session/{sid}/message", body, directory=cwd, timeout=24 * 3600)
            except Exception as exc:  # noqa: BLE001
                box["err"] = exc

        th = threading.Thread(target=post, daemon=True)
        th.start()
        try:
            while th.is_alive():
                th.join(2)
                why = watch.expired()
                if why and th.is_alive():
                    with contextlib.suppress(Exception):
                        self._http("POST", f"/session/{sid}/abort", {}, directory=cwd, timeout=15)
                    raise TimeoutError(why)
        finally:
            stop.set()
        if "err" in box:
            raise box["err"]
        res = box.get("res") or {}
        parts = res.get("parts") or []
        text = "".join(p.get("text", "") for p in parts if p.get("type") == "text").strip()
        tools = [{"name": p.get("tool"), "status": (p.get("state") or {}).get("status"),
                  "title": (p.get("state") or {}).get("title")} for p in parts if p.get("type") == "tool"]
        info = res.get("info") or {}
        err = info.get("error")
        if err and not text:
            raise RuntimeError(f"opencode error: {json.dumps(err, ensure_ascii=False)[:400]}")
        return {"text": text, "remote_id": sid, "usage": info.get("tokens") or {}, "tools": tools,
                "context_used": int((info.get("tokens") or {}).get("input") or 0)
                + int(((info.get("tokens") or {}).get("cache") or {}).get("read") or 0)}


def list_models() -> dict[str, dict[str, Any]]:
    """`opencode models opencode --verbose` — zero tokens. Returns {id: {variants, free, context}}."""
    exe = shutil.which("opencode")
    if not exe:
        return {}
    try:
        out = subprocess.run([exe, "models", "opencode", "--verbose"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=120,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0).stdout
    except Exception:
        return {}
    models: dict[str, dict[str, Any]] = {}
    dec = json.JSONDecoder()
    i = 0
    while True:
        j = out.find("\n{", i)
        if j < 0:
            break
        name = out[out.rfind("\n", 0, j) + 1:j].strip()
        try:
            obj, end = dec.raw_decode(out, j + 1)
        except ValueError:
            i = j + 2
            continue
        cost = obj.get("cost") or {}
        models[name] = {"variants": sorted((obj.get("variants") or {}).keys()),
                        "free": not cost.get("input") and not cost.get("output"),
                        "context": (obj.get("limit") or {}).get("context"),
                        "status": obj.get("status"), "release": obj.get("release_date")}
        i = end
    return models
