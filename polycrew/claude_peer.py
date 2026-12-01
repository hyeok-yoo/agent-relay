"""Claude Code as a peer: one headless `claude -p` process per turn, resumed by session id.

Used when another agent (e.g. Antigravity) leads and wants Claude's view or hands it work. The peer:
- loads none of the user's Claude settings (`--setting-sources ""`): no personal hooks or plugins run;
- gets polycrew's own guard as its only hook, unconditionally and failing closed, so scope and protected paths hold;
- has no MCP servers (no nested delegation) and only file tools: Read/Grep/Glob, plus Edit/Write in edit jobs;
- inherits only the stripped peer environment (no API keys or tokens from the user's shell).
Settings and the empty MCP config are passed as files, not inline JSON, so a `claude.cmd` wrapper on Windows
cannot mangle them.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
from typing import Any, Callable

from .util import ENTRY, console_python, data_dir, peer_env

RO_TOOLS = "Read,Grep,Glob"
RW_TOOLS = "Read,Grep,Glob,Edit,Write"
KEEP_ENV = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
MAX_LINE = 8 * 1024 * 1024  # one stream-json line; bigger lines (huge tool results) are skipped


def available() -> bool:
    return shutil.which("claude") is not None


def guard_settings() -> str:
    q = lambda p: '"' + str(p).replace("\\", "/") + '"'  # noqa: E731 - hooks run through Git Bash on Windows
    # Exit code 2 blocks the tool in Claude Code; any other failure would let it through, so a guard that
    # crashes before answering still denies.
    cmd = " ".join([q(console_python()), q(ENTRY), "guard", "--agent", "claude"]) + " || exit 2"
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": ".*", "hooks": [
        {"type": "command", "command": cmd, "timeout": 30}]}]}})


def command(model: str, effort: str, mode: str, remote_id: str | None,
            settings: str | None = None, mcp_config: str | None = None) -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]#-]*", model or "") or (effort and not effort.isalpha()):
        raise RuntimeError(f"refusing model/effort {model!r}/{effort!r}: not a model id")
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("claude CLI not found on PATH")
    cmd = [exe, "-p", "--output-format", "stream-json", "--verbose",
           "--model", model, "--tools", RW_TOOLS if mode == "rw" else RO_TOOLS,
           "--permission-mode", "acceptEdits" if mode == "rw" else "dontAsk",
           "--strict-mcp-config", "--mcp-config", mcp_config or '{"mcpServers":{}}',
           "--setting-sources", "", "--settings", settings or guard_settings()]
    if effort:
        cmd += ["--effort", effort]
    if remote_id:
        cmd += ["--resume", remote_id]
    return cmd


def _tool_event(block: dict[str, Any]) -> dict[str, Any]:
    name = str(block.get("name") or "")
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    paths = [str(inp[k]) for k in ("file_path", "notebook_path", "path") if isinstance(inp.get(k), str) and inp.get(k)]
    kind = "edit" if name in EDIT_TOOLS else "search" if name in ("Grep", "Glob") else "read"
    title = name + (f" {inp.get('pattern')}" if inp.get("pattern") else "")
    return {"tool_id": str(block.get("id") or ""), "title": title, "tool_kind": kind, "name": name,
            "status": "pending", "paths": paths, "command": ""}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill claude and anything it started (hooks), so no grandchild keeps the output pipe open."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
        proc.wait(10)
    except Exception:  # noqa: BLE001
        pass


class ClaudeBackend:
    def __init__(self) -> None:
        self._live: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            live = list(self._live)
        for p in live:
            _kill_tree(p)

    def run(self, remote_id: str | None, cwd: str, model: str, effort: str, text: str, watch: Any, mode: str,
            abs_scope: list[str], touch: str,
            on_event: Callable[[str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
        emit = on_event or (lambda k, d: None)
        env = peer_env()
        env.update({k: os.environ[k] for k in KEEP_ENV if os.environ.get(k)})
        env.update({"POLYCREW_ACTIVE": "1", "PEER_BRIDGE_DEPTH": "1", "POLYCREW_MODE": mode})
        if mode == "rw":
            env.update({"POLYCREW_SCOPE": os.pathsep.join(abs_scope or [cwd]), "POLYCREW_TOUCH_LOG": touch})

        tmp = data_dir() / "claude-peer"
        tmp.mkdir(exist_ok=True)
        tag = secrets.token_hex(6)
        settings_p, mcp_p = tmp / f"settings-{tag}.json", tmp / f"mcp-{tag}.json"
        settings_p.write_text(guard_settings(), encoding="utf-8")
        mcp_p.write_text('{"mcpServers":{}}', encoding="utf-8")

        state: dict[str, Any] = {"session": remote_id, "result": None, "texts": [], "ctx": 0}
        tools: dict[str, dict[str, Any]] = {}
        proc: subprocess.Popen | None = None
        log = open(data_dir() / "claude-peer.log", "ab")
        try:
            kw: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
            proc = subprocess.Popen(command(model, effort, mode, remote_id, str(settings_p), str(mcp_p)),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, cwd=cwd, env=env, **kw)
            with self._lock:
                self._live.add(proc)
            p = proc

            def feed() -> None:  # separate thread: a large prompt must not block reading claude's output
                try:
                    p.stdin.write(text.encode("utf-8"))  # type: ignore[union-attr]
                    p.stdin.close()  # type: ignore[union-attr]
                except OSError:
                    pass

            def reader() -> None:
                for raw in iter(lambda: p.stdout.readline(MAX_LINE), b""):  # type: ignore[union-attr]
                    watch.touch()
                    if not raw.endswith(b"\n") and len(raw) >= MAX_LINE:
                        continue  # oversized line: skip the rest of it on the next reads
                    try:
                        d = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(d, dict):
                        continue
                    self._handle(d, state, tools, emit)

            threading.Thread(target=feed, daemon=True).start()
            th = threading.Thread(target=reader, daemon=True)
            th.start()
            while th.is_alive():
                th.join(1.0)
                why = watch.expired()
                if why:
                    _kill_tree(proc)
                    th.join(5)
                    raise TimeoutError(why)
            proc.wait(30)
        finally:
            if proc is not None:
                _kill_tree(proc)
                with self._lock:
                    self._live.discard(proc)
            log.close()
            for f in (settings_p, mcp_p):
                try:
                    f.unlink()
                except OSError:
                    pass

        res = state["result"] or {}
        if not res:
            raise RuntimeError(f"claude exited with code {proc.returncode} and no result (see claude-peer.log)")
        if res.get("is_error") or res.get("subtype", "success") != "success":
            raise RuntimeError(f"claude: {str(res.get('result') or res.get('subtype'))[:500]}")
        text_out = str(res.get("result") or (state["texts"][-1] if state["texts"] else "")).strip()
        return {"text": text_out, "remote_id": state["session"], "usage": res.get("usage") or {},
                "tools": list(tools.values()), "context_used": state["ctx"],
                "cost_usd": res.get("total_cost_usd")}

    @staticmethod
    def _handle(d: dict[str, Any], state: dict[str, Any], tools: dict[str, dict[str, Any]],
                emit: Callable[[str, dict[str, Any]], None]) -> None:
        t = d.get("type")
        if d.get("session_id"):
            state["session"] = d["session_id"]
        if t == "assistant":
            msg = d.get("message") if isinstance(d.get("message"), dict) else {}
            u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
            used = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            if used:
                state["ctx"] = used
            for b in msg.get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text" and b.get("text"):
                    state["texts"].append(b["text"])
                    emit("text", {"text": b["text"]})
                elif b.get("type") == "thinking" and b.get("thinking"):
                    emit("thought", {"text": b["thinking"]})
                elif b.get("type") == "tool_use":
                    ev = _tool_event(b)
                    tools[ev["tool_id"]] = {"name": ev["name"], "title": ev["title"], "kind": ev["tool_kind"],
                                            "status": "pending", "path": (ev["paths"] or [""])[0], "paths": ev["paths"]}
                    emit("tool", ev)
        elif t == "user":
            msg = d.get("message") if isinstance(d.get("message"), dict) else {}
            for b in msg.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    tid = str(b.get("tool_use_id") or "")
                    t0 = tools.get(tid)
                    if t0:
                        t0["status"] = "failed" if b.get("is_error") else "completed"
                        emit("tool", {"tool_id": tid, "title": t0["title"], "tool_kind": t0["kind"],
                                      "status": t0["status"], "paths": t0["paths"], "command": ""})
        elif t == "result":
            state["result"] = d
