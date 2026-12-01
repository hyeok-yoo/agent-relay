"""Antigravity backend over ACP (Agent Client Protocol, JSON-RPC on stdio of `agy acp`).

One shared read-only process serves every advisory session; each edit job gets its own process
whose environment carries the write scope, because agy hooks read the guard policy from env.
Conversations are stored by agy on disk, so a session can be loaded into either process.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

from .util import peer_env, data_dir

ACP_PROTOCOL = 1


class AcpError(RuntimeError):
    pass


class AgySuspended(AcpError):
    """Google disabled Antigravity for this account. Every further call must stop."""


SUSPENDED_RE = re.compile(r"disabled in this account|violation of (?:the )?Terms of Service|"
                          r"Eligibility check failed:? PERMISSION_DENIED", re.I)


def check_suspended(text: str) -> None:
    if SUSPENDED_RE.search(text or ""):
        raise AgySuspended(" ".join(text.split())[:300])


class AcpProcess:
    def __init__(self, env_extra: dict[str, str], name: str):
        exe = shutil.which("agy")
        if not exe:
            raise AcpError("agy CLI not found on PATH")
        env = peer_env()
        env.update(env_extra)
        log = open(data_dir() / f"acp-{name}.log", "ab")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen([exe, "acp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                     cwd=str(data_dir()), env=env, bufsize=0, creationflags=flags)
        self.name = name
        self.mode = env_extra.get("POLYCREW_MODE", "ro")
        self._wlock = threading.Lock()
        self._next = 0
        self._pending: dict[int, dict[str, Any]] = {}
        self._listeners: dict[str, Callable[[dict[str, Any]], None]] = {}
        self.loaded: set[str] = set()
        self.session_models: dict[str, str] = {}
        self.session_modes: dict[str, str] = {}
        threading.Thread(target=self._reader, daemon=True, name=f"acp-{name}").start()
        self.request("initialize", {"protocolVersion": ACP_PROTOCOL, "clientCapabilities": {
            "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}, timeout=60)

    # -- plumbing ----------------------------------------------------------------------------------
    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    def _write(self, obj: dict[str, Any]) -> None:
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self._wlock:
            assert self.proc.stdin is not None
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def _reader(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if "method" in msg and "id" in msg:
                self._on_agent_request(msg)
            elif "method" in msg:
                if msg["method"] == "session/update":
                    sid = (msg.get("params") or {}).get("sessionId", "")
                    cb = self._listeners.get(sid)
                    if cb:
                        try:
                            cb(msg["params"].get("update") or {})
                        except Exception:
                            pass
            elif "id" in msg:
                slot = self._pending.get(msg["id"])
                if slot:
                    slot["msg"] = msg
                    slot["ev"].set()
        for slot in list(self._pending.values()):  # process died: wake every waiter
            slot["msg"] = {"error": {"message": "agy acp process exited"}}
            slot["ev"].set()

    def _on_agent_request(self, msg: dict[str, Any]) -> None:
        method, params = msg["method"], msg.get("params") or {}
        if method == "session/request_permission":
            tool = params.get("toolCall") or {}
            kind = str(tool.get("kind") or "")
            allow = kind in ("read", "search", "fetch", "think")
            if self.mode == "rw" and not allow:
                from .policy import load_policy
                # Edits are scope-checked by the guard hook. Anything else agy itself asks about (commands, deletes,
                # moves) is rejected unless the user chose to trust every request (security.agy_edit_commands).
                allow = kind == "edit" or load_policy()["security"].get("agy_edit_commands") == "allow"
            opts = params.get("options") or []
            want = "allow" if allow else "reject"
            pick = next((o.get("optionId") for o in opts if str(o.get("kind", "")).startswith(want + "_once")), None) \
                or next((o.get("optionId") for o in opts if str(o.get("kind", "")).startswith(want)), None)
            outcome = {"outcome": "selected", "optionId": pick} if pick else {"outcome": "cancelled"}
            self._write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})
        else:
            self._write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"{method} not supported by polycrew"}})

    def request(self, method: str, params: dict[str, Any], timeout: float = 120, watch: Any = None) -> dict[str, Any]:
        self._next += 1
        rid = self._next
        slot = {"ev": threading.Event(), "msg": None}
        self._pending[rid] = slot
        try:
            self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            if watch is not None:
                while not slot["ev"].wait(2):
                    why = watch.expired()
                    if why:
                        raise TimeoutError(why)
            elif not slot["ev"].wait(timeout):
                raise TimeoutError(f"{method} timed out after {timeout:.0f}s")
            msg = slot["msg"] or {}
            if "error" in msg:
                raise AcpError(f"{method}: {msg['error'].get('message', msg['error'])}")
            return msg.get("result") or {}
        finally:
            self._pending.pop(rid, None)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    # -- sessions ----------------------------------------------------------------------------------
    def open_session(self, remote_id: str | None, cwd: str) -> str:
        if remote_id and remote_id in self.loaded:
            return remote_id
        if remote_id:
            try:
                self.request("session/load", {"sessionId": remote_id, "cwd": cwd, "mcpServers": []}, timeout=90)
                self.loaded.add(remote_id)
                return remote_id
            except (AcpError, TimeoutError):
                pass  # conversation gone: fall through to a fresh one
        res = self.request("session/new", {"cwd": cwd, "mcpServers": []}, timeout=90)
        sid = res["sessionId"]
        self.loaded.add(sid)
        cur = (res.get("models") or {}).get("currentModelId")
        if cur:
            self.session_models[sid] = cur
        return sid

    def set_model(self, sid: str, model: str) -> None:
        if self.session_models.get(sid) != model:
            self.request("session/set_model", {"sessionId": sid, "modelId": model}, timeout=30)
            self.session_models[sid] = model

    def set_mode(self, sid: str, mode: str) -> None:
        if self.session_modes.get(sid) != mode:
            self.request("session/set_mode", {"sessionId": sid, "modeId": mode}, timeout=30)
            self.session_modes[sid] = mode

    def prompt(self, sid: str, text: str, watch: Any,
               on_event: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
        chunks: list[str] = []
        tools: dict[str, dict[str, Any]] = {}
        ctx = {"used": 0}
        emit = on_event or (lambda k, d: None)

        def listener(u: dict[str, Any]) -> None:
            watch.touch()
            kind = u.get("sessionUpdate")
            if kind in ("agent_message_chunk", "agent_thought_chunk"):
                c = u.get("content") or {}
                if c.get("type") == "text" and c.get("text"):
                    if kind == "agent_message_chunk":
                        chunks.append(c["text"])
                    emit("text" if kind == "agent_message_chunk" else "thought", {"text": c["text"]})
            elif kind in ("tool_call", "tool_call_update"):
                tid = u.get("toolCallId", "")
                t = tools.setdefault(tid, {})
                for k in ("name", "title", "kind", "status"):
                    if u.get(k):
                        t[k] = u[k]
                paths, command = tool_details(u)
                if paths:
                    t["path"] = paths[0]
                    t["paths"] = paths
                if command:
                    t["command"] = command
                emit("tool", {"tool_id": tid, "title": t.get("title") or t.get("name") or "", "tool_kind": t.get("kind") or "",
                              "status": t.get("status") or "pending", "paths": t.get("paths") or [],
                              "command": t.get("command") or ""})
            elif kind == "plan":
                emit("plan", {"entries": [{"content": str(x.get("content") or ""), "status": str(x.get("status") or "")}
                                          for x in u.get("entries") or []]})
            elif kind == "usage_update":
                ctx["used"] = int(u.get("used") or u.get("usedTokens") or ctx["used"] or 0)

        self._listeners[sid] = listener
        try:
            try:
                res = self.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]},
                                   watch=watch)
            except TimeoutError:
                self.notify("session/cancel", {"sessionId": sid})
                raise
        finally:
            self._listeners.pop(sid, None)
        return {"text": "".join(chunks).strip(), "stop": res.get("stopReason"), "usage": res.get("usage") or {},
                "tools": list(tools.values()), "context_used": ctx["used"]}


PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "path", "file_path", "filePath", "DirectoryPath", "SearchPath")
CMD_KEYS = ("CommandLine", "command", "cmd", "Command")


def tool_details(u: dict[str, Any]) -> tuple[list[str], str]:
    """Paths and command text from an ACP tool update (standard `locations`/`rawInput`, plus agy's `args`)."""
    paths = [str(x.get("path")) for x in u.get("locations") or [] if isinstance(x, dict) and x.get("path")]
    command = ""
    for src in (u.get("rawInput"), u.get("args")):
        if not isinstance(src, dict):
            continue
        for k in PATH_KEYS:
            v = src.get(k)
            if isinstance(v, str) and v and v not in paths:
                paths.append(v)
        for k in CMD_KEYS:
            v = src.get(k)
            if isinstance(v, str) and v and not command:
                command = v[:500]
    return paths[:10], command


class AgyBackend:
    """Owns the shared read-only process and spawns per-job edit processes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ro: AcpProcess | None = None
        self.models: set[str] = set()

    def ro(self) -> AcpProcess:
        with self._lock:
            if self._ro is None or not self._ro.alive():
                self._ro = AcpProcess({"POLYCREW_ACTIVE": "1", "PEER_BRIDGE_DEPTH": "1", "POLYCREW_MODE": "ro"}, "ro")
            return self._ro

    def run(self, remote_id: str | None, cwd: str, model: str, prompt: str, watch: Any, mode: str = "ro",
            scope: list[str] | None = None, touch_log: str = "",
            on_event: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
        if mode == "rw":
            env = {"POLYCREW_ACTIVE": "1", "PEER_BRIDGE_DEPTH": "1", "POLYCREW_MODE": "rw", "POLYCREW_SCOPE": os.pathsep.join(scope or [cwd]),
                   "POLYCREW_TOUCH_LOG": touch_log}
            proc = AcpProcess(env, f"rw-{int(time.time())}")
            try:
                return self._turn(proc, remote_id, cwd, model, prompt, watch, "accept-edits", on_event)
            finally:
                proc.close()
        return self._turn(self.ro(), remote_id, cwd, model, prompt, watch, "default", on_event)

    @staticmethod
    def _turn(proc: AcpProcess, remote_id: str | None, cwd: str, model: str, prompt: str, watch: Any,
              acp_mode: str, on_event: Callable[[str, dict[str, Any]], None] | None) -> dict[str, Any]:
        sid = proc.open_session(remote_id, cwd)
        proc.set_model(sid, model)
        try:
            proc.set_mode(sid, acp_mode)
        except (AcpError, TimeoutError):
            pass
        out = proc.prompt(sid, prompt, watch, on_event)
        out["remote_id"] = sid
        return out

    def close(self) -> None:
        if self._ro:
            self._ro.close()


def list_models() -> list[str]:
    """`agy models` — zero model tokens."""
    exe = shutil.which("agy")
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=90, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        out = r.stdout
    except Exception:
        return []
    check_suspended(out + (getattr(r, "stderr", "") or ""))
    return [ln.split("\t")[0].strip() for ln in out.splitlines() if "\t" in ln and ln.split("\t")[0].strip()]


def read_quota() -> dict[str, Any]:
    """`agy -p "/quota"` — a local slash command, no model call. Returns {pool: {window: {pct, reset}}}."""
    exe = shutil.which("agy")
    if not exe:
        return {}
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"
    try:
        r = subprocess.run([exe, "-p", "/quota"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=90, env=env, cwd=str(data_dir()),
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        out = r.stdout
    except Exception:
        return {}
    check_suspended(out + (getattr(r, "stderr", "") or ""))
    pools: dict[str, Any] = {}
    for ln in out.splitlines():
        parts = [p.strip() for p in ln.split("\t")]
        if len(parts) >= 4 and parts[2].endswith("%"):
            pool = "claude" if "claude" in parts[0].lower() else "gemini"
            window = "weekly" if "weekly" in parts[1].lower() else "5h"
            try:
                pools.setdefault(pool, {})[window] = {"pct": float(parts[2].rstrip("%")), "reset": parts[3]}
            except ValueError:
                pass
    return pools
