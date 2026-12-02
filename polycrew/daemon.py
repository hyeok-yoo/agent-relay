"""Local daemon: HTTP JSON API + dashboard on 127.0.0.1, shared by every Claude session."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__, collector, origin, sync
from .engine import Engine, PolycrewError
from .policy import load_policy, save_default_policy_if_missing
from .util import HAS_SLACK, data_dir, entry_cmd, port, token

DASHBOARD = pathlib.Path(__file__).with_name("dashboard.html")


class Handler(BaseHTTPRequestHandler):
    engine: Engine
    seen = 0.0  # last time a dashboard asked for status
    tickets: dict[str, float] = {}  # one-time dashboard codes -> expiry
    server_version = f"polycrew/{__version__}"

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet
        pass

    # -- helpers -----------------------------------------------------------------------------------
    def _send(self, code: int, obj: Any, ctype: str = "application/json") -> None:
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "charset" not in ctype else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; frame-ancestors 'none'")
            self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")  # blocks DNS-rebinding pages

    def _authed(self) -> bool:
        return self._host_ok() and hmac.compare_digest(self.headers.get("X-Polycrew-Token") or "", token())

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        if n > 2_000_000:
            raise PolycrewError("request body too large")
        data = json.loads(self.rfile.read(n).decode("utf-8"))
        return data if isinstance(data, dict) else {}

    def _qs(self) -> dict[str, str]:
        from urllib.parse import parse_qs, urlparse
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def _route(self) -> str:
        return self.path.split("?")[0].rstrip("/") or "/"

    # -- verbs -------------------------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        r = self._route()
        if r == "/":
            return self._send(200, DASHBOARD.read_bytes().replace(b"__POLYCREW_ENTRY__", json.dumps(entry_cmd())[1:-1].encode()), "text/html; charset=utf-8")
        if r == "/api/claim":
            # Exchange a one-time dashboard ticket for the token. The ticket travels in a launch URL (visible in
            # process lists on macOS/Linux); the token itself never does.
            code = self._qs().get("code", "")
            exp = Handler.tickets.pop(code, 0) if code else 0
            if exp < time.time():
                return self._send(403, {"error": "ticket expired or already used; open the dashboard again"})
            return self._send(200, {"token": token()})
        if r == "/api/hello":
            nonce = self._qs().get("nonce", "")[:128]
            return self._send(200, {"proof": proof(nonce), "pid": os.getpid()})
        if not self._authed():
            return self._send(401, {"error": "missing or wrong X-Polycrew-Token"})
        try:
            self._send(200, self._get(r, self._qs()))
        except PolycrewError as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authed():
            return self._send(401, {"error": "missing or wrong X-Polycrew-Token"})
        try:
            self._send(200, self._post(self._route(), self._body()))
        except PolycrewError as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            with open(data_dir() / "engine-errors.log", "a", encoding="utf-8") as f:
                f.write(f"--- {time.ctime()} POST {self.path}\n{traceback.format_exc()}\n")
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _get(self, r: str, q: dict[str, str]) -> Any:
        e, st = self.engine, self.engine.store
        if r == "/api/health":
            return {"ok": True, "version": __version__, "pid": os.getpid()}
        if r == "/api/status":
            Handler.seen = time.time()
            jobs = [_slim(j) for j in st.list_jobs(60)]
            slack_ids = {r["claude_session"] for r in st.slack_sessions()}
            pol = load_policy()
            return {"version": __version__, "quota": st.kv_get("quota") or {},
                    "quota_age_s": _age(st, "quota"), "running": [j for j in jobs if j["status"] in ("queued", "running")],
                    "recent_jobs": jobs, "sessions": origin.annotate(st.list_sessions(200), slack_ids),
                    "locks": st.active_locks(), "gates": pol.get("gates"), "agy": e.agy_usage(pol), "retention": pol.get("retention"),
                    "limits": {"claude_code": st.kv_get("limits_claude") or {}, "opencode": st.kv_get("limits_opencode") or {}},
                    "pending_changes": len(st.pending_changes()), "registry_age_s": _age(st, "agy_models")}
        if r.startswith("/api/job/") and r.count("/") == 3:
            jid = r.split("/")[3]
            return e.wait(jid, float(q.get("wait") or 0))
        if r.startswith("/api/session/") and r.endswith("/messages"):
            return st.messages(r.split("/")[3], int(q.get("after") or 0))
        if r == "/api/scorecard":
            return st.scorecard(_f(q.get("since")), _f(q.get("until")))
        if r == "/api/savings":
            since, until = _f(q.get("since")), _f(q.get("until"))
            return {"by_session": st.savings_by_session(), "period": st.scorecard(since, until), "since": since, "until": until}
        if r == "/api/registry":
            return {"agy_models": st.kv_get("agy_models"), "opencode_models": st.kv_get("opencode_models"),
                    "scores": st.kv_get("scores"), "pending_changes": st.pending_changes(),
                    "collected": st.kv_get("collected_at")}
        if r.startswith("/api/job/") and r.endswith("/activity"):
            return e.activity(r.split("/")[3], int(q.get("after") or 0))
        if r == "/api/config":
            from . import settings
            return settings.describe()
        if r == "/api/sync":
            return sync.status()
        if r == "/api/setup":
            from . import setup
            return setup.state()
        if r == "/api/events":
            after = float(q.get("after") or 0)
            return [ev for ev in e.events if ev["ts"] > after]
        raise PolycrewError(f"unknown route {r}")

    def _post(self, r: str, b: dict[str, Any]) -> Any:
        e, st = self.engine, self.engine.store
        if r == "/api/ask":
            info = e.submit(b)
            wait = float(b.get("wait") if b.get("wait") is not None else 0)
            if wait > 0:
                rep = e.wait(info["job_id"], wait)
                rep.update({k: v for k, v in info.items() if k not in rep})
                return rep
            return {**info, "status": "queued"}
        if r == "/api/approval":
            bridge = getattr(Handler, "slack", None)
            if bridge is None:
                return {"behavior": "deny", "message": "No approval bridge is running; nobody can approve."}
            return bridge.request_approval(str(b.get("claude_session") or ""), str(b.get("tool_name") or ""),
                                           b.get("input") or {}, timeout=float(b.get("timeout") or 600))
        if r == "/api/rate":
            return e.rate(str(b.get("job_id")), str(b.get("outcome")), str(b.get("note") or ""))
        if r.startswith("/api/session/") and r.endswith("/say"):
            return e.interject(r.split("/")[3], str(b.get("text") or ""))
        if r.startswith("/api/session/") and r.endswith("/close"):
            st.update_session(r.split("/")[3], status="closed")
            return {"ok": True}
        if r.startswith("/api/session/") and r.endswith("/delete"):
            return e.delete_session(r.split("/")[3])
        if r == "/api/unlock":
            return {"released": st.release_locks(b.get("job_id"))}
        if r == "/api/quota/refresh":
            e.other_limits(force=True)
            # only a person pressing the dashboard button forces a read; Claude gets a figure up to 1 h old
            return e.quota(force=True) if b.get("by") == "user" else e.quota(max_age=3600)
        if r == "/api/collect":
            return collector.collect(st, force=True)
        if r == "/api/ticket":
            import secrets as _s
            now = time.time()
            for c in [c for c, x in Handler.tickets.items() if x < now]:
                Handler.tickets.pop(c, None)
            code = _s.token_urlsafe(18)
            Handler.tickets[code] = now + 120
            return {"code": code}
        if r in ("/api/config", "/api/config/reset"):
            from . import settings
            try:
                by = "agent" if b.get("by") == "agent" else "user"
                if r.endswith("reset"):
                    return settings.reset(str(b.get("key") or ""), by=by)
                return settings.set_value(str(b.get("key") or ""), b.get("value"), by=by)
            except settings.SettingError as exc:
                raise PolycrewError(str(exc)) from None
        if r == "/api/setup":
            from . import settings, setup
            try:
                return setup.apply(b)
            except (settings.SettingError, sync.SyncError) as exc:
                raise PolycrewError(str(exc)) from None
        if r == "/api/sync":
            try:
                return sync.sync(use=(str(b["use"]) if b.get("use") else None),
                                 adopt=[str(x) for x in (b.get("adopt") or [])])
            except sync.SyncError as exc:
                raise PolycrewError(str(exc)) from None
        if r == "/api/changes/reviewed":
            return {"marked": st.mark_changes_reviewed()}
        if r == "/api/shutdown":
            def _stop() -> None:
                time.sleep(0.3)
                try:
                    e.close()  # also stops agy acp and opencode serve so no orphan keeps old settings
                finally:
                    os._exit(0)
            threading.Thread(target=_stop, daemon=True).start()
            return {"ok": True}
        raise PolycrewError(f"unknown route {r}")


SLIM = ("id", "session_id", "peer", "status", "mode", "level", "model", "category", "created", "started", "finished",
        "outcome", "outcome_note", "avoided", "claude_cost", "ctx_end", "usage")


def _slim(j: dict[str, Any]) -> dict[str, Any]:
    """Polled every few seconds: full prompts and results stay in the conversation, not here."""
    return {**{k: j.get(k) for k in SLIM}, "prompt": (j.get("prompt") or "")[:240], "error": (j.get("error") or "")[:400] or None}


def _f(v: str | None) -> float | None:
    try:
        return float(v) if v else None
    except ValueError:
        return None


def _age(st: Any, key: str) -> float | None:
    row = st._one("SELECT updated FROM kv WHERE key=?", (key,))
    return round(time.time() - row["updated"]) if row else None


def _background(engine: Engine) -> None:
    """Zero-token upkeep. Never polls Antigravity quota: that is read right before a delegation or on request."""
    last_keep = 0.0
    while True:
        if time.time() - last_keep > 21600:
            last_keep = time.time()
            try:
                engine.housekeep()
            except Exception:
                pass
        try:
            collector.collect(engine.store, force=False)
        except Exception:
            pass
        try:
            sync.sync()  # cheap when nothing changed: reads three small files
        except Exception:
            pass
        watched = time.time() - Handler.seen < 300
        if watched:  # only while someone has the dashboard open
            try:
                engine.other_limits(max_age=600)
            except Exception:
                pass
        time.sleep(60)


def _repair_shortcuts() -> None:
    """Dashboard icons made before the rename point at a launcher that no longer exists; fix them in place."""
    try:
        from .shortcut import repair_stale
        if repair_stale():
            print("polycrew daemon: rewrote dashboard icons that still pointed at relay_entry.py", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - never let an icon stop the daemon
        print(f"polycrew daemon: icon repair skipped ({exc})", file=sys.stderr)


def serve() -> int:
    save_default_policy_if_missing()
    engine = Engine()
    Handler.engine = engine
    try:
        ThreadingHTTPServer.allow_reuse_address = False  # never share the port with a squatter
        httpd = ThreadingHTTPServer(("127.0.0.1", port()), Handler, bind_and_activate=False)
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            httpd.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        httpd.server_bind()
        httpd.server_activate()
    except OSError as exc:
        print(f"polycrew daemon: port {port()} unavailable ({exc}); another daemon is probably running.", file=sys.stderr)
        return 1
    (data_dir() / "daemon.pid").write_text(str(os.getpid()), encoding="utf-8")
    engine.store.recover()  # only after the port is ours: a second daemon must not clear live jobs
    threading.Thread(target=_background, args=(engine,), daemon=True).start()
    threading.Thread(target=_repair_shortcuts, daemon=True).start()
    cfg = None
    if HAS_SLACK:
        from . import slack
        cfg = slack.load_config()
    if cfg:
        bridge = slack.SlackBridge(cfg, engine.store, lambda: {
            "quota": engine.store.kv_get("quota") or {},
            "running": [j for j in engine.store.list_jobs(20) if j["status"] in ("queued", "running")]})
        Handler.slack = bridge  # type: ignore[attr-defined]
        engine.listeners.append(bridge.on_crew_event)
        threading.Thread(target=bridge.run_forever, name="slack", daemon=True).start()
    try:
        httpd.serve_forever()
    finally:
        engine.close()
    return 0


# -- client side -----------------------------------------------------------------------------------

def proof(nonce: str) -> str:
    return hmac.new(token().encode(), b"polycrew-hello:" + nonce.encode(), hashlib.sha256).hexdigest()


_VERIFIED: dict[str, int] = {}


def _verify_peer() -> bool:
    """Before sending the token, check that whatever listens on the port knows it (blocks port squatting)."""
    import secrets as _s
    nonce = _s.token_hex(16)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port()}/api/hello?nonce={nonce}", timeout=3) as r:
            res = json.loads(r.read().decode("utf-8"))
    except Exception:
        return False
    ok = hmac.compare_digest(str(res.get("proof") or ""), proof(nonce))
    if ok:
        _VERIFIED["pid"] = int(res.get("pid") or 0)
    return ok


def api(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 30) -> Any:
    if not _VERIFIED and not _verify_peer():
        raise PolycrewError(f"nothing trustworthy answers on 127.0.0.1:{port()} (daemon down, or another program holds "
                         "the port); token not sent")
    data = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(f"http://127.0.0.1:{port()}{path}", data=data, method=method,
                                 headers={"X-Polycrew-Token": token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error")
        except Exception:
            detail = str(exc)
        raise PolycrewError(detail) from None
    except Exception:
        _VERIFIED.clear()  # daemon went away: verify again before the next token-bearing call
        raise


def running() -> bool:
    _VERIFIED.clear()
    return _verify_peer()


def ensure_daemon() -> None:
    if running():
        return
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
    for k in [k for k in env if k.startswith("POLYCREW_") and k not in ("POLYCREW_HOME", "POLYCREW_PORT", "POLYCREW_OPENCODE_PORT")]:
        env.pop(k)
    exe = sys.executable
    if os.name == "nt":
        w = pathlib.Path(exe).with_name("pythonw.exe")
        exe = str(w) if w.exists() else exe
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    else:
        flags = 0
    log_p = data_dir() / "daemon.log"
    log = open(log_p, "wb" if log_p.exists() and log_p.stat().st_size > 1_000_000 else "ab")
    # POSIX: a new session so closing the terminal / Claude Code (SIGHUP to its group) does not kill the daemon.
    subprocess.Popen([exe, "-m", "polycrew", "daemon"], cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log,
                     stderr=log, creationflags=flags, close_fds=True, start_new_session=os.name != "nt")
    for _ in range(40):
        time.sleep(0.25)
        if running():
            return
    raise PolycrewError("polycrew daemon failed to start (see ~/.polycrew/daemon.log)")
