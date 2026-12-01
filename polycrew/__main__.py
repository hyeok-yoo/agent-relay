"""CLI: polycrew daemon | mcp | guard | ask | wait | status | quota | collect | dashboard | install | doctor | brief."""

from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser

from .util import HAS_SLACK, configure_stdio, port, token


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    ap = argparse.ArgumentParser(prog="polycrew")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("daemon")
    mp = sub.add_parser("mcp")
    mp.add_argument("--lead", default="claude", choices=["claude", "antigravity"])
    g = sub.add_parser("guard")
    g.add_argument("--agent", choices=["claude", "agy"], required=True)
    a = sub.add_parser("ask")
    a.add_argument("prompt")
    a.add_argument("--peer", default="gemini", choices=["gemini", "opencode", "agy-claude", "claude"])
    a.add_argument("--lead", default="claude", choices=["claude", "antigravity"])
    a.add_argument("--cwd", default=os.getcwd())
    a.add_argument("--label", default="main")
    a.add_argument("--level", default="std", choices=["std", "deep", "light"])
    a.add_argument("--category", default="other")
    a.add_argument("--edit", action="store_true")
    a.add_argument("--scope", action="append", default=[])
    a.add_argument("--wait", type=int, default=600)
    a.add_argument("--fresh", action="store_true")
    w = sub.add_parser("wait")
    w.add_argument("job_id")
    w.add_argument("--timeout", type=int, default=3600)
    sub.add_parser("status")
    q = sub.add_parser("quota")
    q.add_argument("--refresh", action="store_true")
    sub.add_parser("collect")
    sub.add_parser("agy-unblock", help="clear the stop set after a Google suspension error")
    sub.add_parser("dashboard")
    sc = sub.add_parser("shortcut", help="create desktop and Start-menu icons that open the dashboard")
    sc.add_argument("--remove", action="store_true")
    i = sub.add_parser("install")
    i.add_argument("--remove", action="store_true", help="unregister polycrew (and v2) everywhere")
    sub.add_parser("doctor")
    sub.add_parser("setup", help="choose peers and what your agents share (same as the dashboard setup screen)")
    br = sub.add_parser("brief")
    br.add_argument("--lead", default="claude", choices=["claude", "antigravity"])
    sec = sub.add_parser("secret", help="store a secret from hidden terminal input (never paste keys into chat)")
    sec.add_argument("name", choices=(["slack"] if HAS_SLACK else []) + ["exaone", "nvidia", "aa"])
    au = sub.add_parser("autostart", help="start the daemon hidden at logon (Windows Startup / macOS LaunchAgent / Linux autostart)")
    au.add_argument("--remove", action="store_true")
    cf = sub.add_parser("config", help="show or change settings (polycrew config | config set KEY VALUE | config reset KEY)")
    cf.add_argument("action", nargs="?", default="show", choices=["show", "set", "reset", "json"])
    cf.add_argument("key", nargs="?")
    cf.add_argument("value", nargs="?")
    sy = sub.add_parser("sync", help="shared instructions: polycrew sync [status|init --from AGENT] [--use SIDE] [--dry-run]")
    sy.add_argument("action", nargs="?", default="run", choices=["run", "status", "init"])
    sy.add_argument("--from", dest="from_agent", choices=["claude", "antigravity", "opencode"])
    sy.add_argument("--use", choices=["source", "claude", "antigravity", "opencode"])
    sy.add_argument("--adopt", action="append", default=[], choices=["claude", "antigravity", "opencode"],
                    help="take over an existing file polycrew has not managed (backed up first)")
    sy.add_argument("--force", action="store_true")
    sy.add_argument("--dry-run", action="store_true")
    sy.add_argument("--quiet", action="store_true")
    me = sub.add_parser("memory", help="shared memory: polycrew memory [list|read NAME|search TEXT]")
    me.add_argument("action", nargs="?", default="list", choices=["list", "read", "search", "index"])
    me.add_argument("arg", nargs="?")
    me.add_argument("--lead", default="claude", choices=["claude", "antigravity"])
    hi = sub.add_parser("history", help="other agent's conversations: polycrew history [recent|read ID|search TEXT] --source S")
    hi.add_argument("action", nargs="?", default="recent", choices=["recent", "read", "search"])
    hi.add_argument("arg", nargs="?")
    hi.add_argument("--source", default="antigravity", choices=["claude", "antigravity"])
    hi.add_argument("--cwd")
    hi.add_argument("--last", type=int, default=6)
    u = sub.add_parser("unlock")
    u.add_argument("--job")
    sub.add_parser("stop")
    args = ap.parse_args(argv)

    if args.cmd == "daemon":
        from .daemon import serve
        return serve()
    if args.cmd == "mcp":
        from .mcp import serve as mcp_serve
        return mcp_serve(args.lead)
    if args.cmd == "guard":
        from .policy import run_guard
        return run_guard(args.agent)
    if args.cmd == "brief":
        return _brief(args.lead)
    if args.cmd == "install":
        from .installer import ConfigUnreadable, install
        try:
            for line in install(remove_only=args.remove):
                print(line)
        except ConfigUnreadable as exc:
            print(exc)
            return 1
        if not args.remove:
            from .setup import done
            from .util import entry_cmd
            if not done():
                print("\nNext: choose peers and what your agents may share. Nothing is shared until you do.\n"
                      f"  {entry_cmd()} dashboard   (setup screen opens on first visit)\n"
                      f"  {entry_cmd()} setup       (same questions in this terminal)")
        return 0
    if args.cmd in ("memory", "history", "sync", "config", "setup") and os.environ.get("POLYCREW_ACTIVE") == "1":
        print("error: not available inside a polycrew peer", file=sys.stderr)
        return 2
    if args.cmd == "sync":
        return _sync_cmd(args)
    if args.cmd == "setup":
        from .setup import run_cli
        return run_cli()
    if args.cmd == "memory":
        from . import memory
        try:
            if args.action == "index":
                print(memory.index_text(args.lead))
            elif args.action == "list":
                _print(memory.entries(args.lead))
            elif args.action == "read":
                _print(memory.read(args.arg or "", args.lead))
            else:
                _print(memory.search(args.arg or "", args.lead))
        except memory.MemoryError_ as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return 0
    if args.cmd == "history":
        from . import history
        try:
            if args.action == "recent":
                _print(history.recent(args.source, args.cwd, limit=10))
            elif args.action == "read":
                print(history.read(args.source, args.arg or "", last=args.last)["text"])
            else:
                _print(history.search(args.arg or "", args.source, args.cwd))
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        return 0
    if args.cmd == "config":
        from . import settings
        try:
            if args.action == "show":
                print(settings.as_text())
            elif args.action == "json":
                _print(settings.describe())
            elif args.action == "set":
                _print(settings.set_value(args.key or "", args.value))
            else:
                _print(settings.reset(args.key or ""))
        except settings.SettingError as exc:
            print(exc)
            return 1
        return 0
    if args.cmd == "autostart":
        return _autostart(args.remove)
    if args.cmd == "shortcut":
        from .shortcut import shortcut
        return shortcut(args.remove)
    if args.cmd == "agy-unblock":
        from .store import Store
        st = Store()
        print("cleared" if st.kv_get("agy_suspended") else "not blocked")
        st.kv_set("agy_suspended", None)
        return 0
    if args.cmd == "secret":
        return _secret(args.name)
    if args.cmd == "doctor":
        from .installer import doctor
        print("\n".join(doctor()))
        return 0

    from .daemon import api, ensure_daemon
    from .engine import PolycrewError
    try:
        if args.cmd == "stop":
            from .daemon import running
            import time as _t
            try:
                api("POST", "/api/shutdown", {})
            except Exception:
                print("daemon not running")
                return 0
            for _ in range(60):
                _t.sleep(0.5)
                if not running():
                    print("stopped")
                    return 0
            print("shutdown requested; daemon still answering after 30s")
            return 1
        ensure_daemon()
        if args.cmd == "ask":
            body = {"peer": args.peer, "prompt": args.prompt, "cwd": os.path.abspath(args.cwd), "label": args.label,
                    "level": args.level, "category": args.category, "edit": args.edit, "scope": args.scope,
                    "wait": args.wait, "fresh": args.fresh, "lead": args.lead,
                    "claude_session": os.environ.get("CLAUDE_CODE_SESSION_ID", "")}
            _print(api("POST", "/api/ask", body, timeout=args.wait + 60))
        elif args.cmd == "wait":
            left = args.timeout
            while True:
                step = min(left, 600)
                rep = api("GET", f"/api/job/{args.job_id}?wait={step}", timeout=step + 30)
                left -= step
                if rep.get("status") in ("done", "error") or left <= 0:
                    _print(rep)
                    return 0 if rep.get("status") == "done" else 1
        elif args.cmd == "status":
            _print(api("GET", "/api/status"))
        elif args.cmd == "quota":
            _print(api("POST", "/api/quota/refresh", {"by": "user"}, timeout=120) if args.refresh else api("GET", "/api/status")["quota"])
        elif args.cmd == "collect":
            _print(api("POST", "/api/collect", {}, timeout=300))
        elif args.cmd == "unlock":
            _print(api("POST", "/api/unlock", {"job_id": args.job}))
        elif args.cmd == "dashboard":
            url = f"http://127.0.0.1:{port()}/#c={api('POST', '/api/ticket', {})['code']}"
            from .shortcut import open_window
            if not open_window(url):
                webbrowser.open(url)
            print(f"http://127.0.0.1:{port()}/ (one-time sign-in code in the URL, valid 2 minutes)")
    except PolycrewError as exc:
        print(f"polycrew error: {exc}", file=sys.stderr)
        return 2
    return 0


def _secret(name: str) -> int:
    """Read a secret with hidden input, validate it, store it owner-only. Never echoes the value."""
    import getpass
    from .util import data_dir, owner_only, write_private
    sdir = data_dir() / "secrets"
    sdir.mkdir(parents=True, exist_ok=True)
    try:
        owner_only(sdir)  # files later replaced inside inherit this
    except OSError as exc:
        print(f"비밀값 폴더 권한을 잠그지 못했습니다: {exc}. 저장하지 않았습니다.")
        return 1
    if name == "slack":
        from .slack import setup_tokens
        return setup_tokens(sdir)
    val = getpass.getpass(f"{name} key (입력 내용은 표시되지 않음): ").strip()
    if len(val) < 16:
        print("값이 너무 짧습니다. 저장하지 않았습니다.")
        return 1
    path = sdir / f"{name}.key"
    write_private(path, val)
    print(f"저장했습니다: {path}")
    return 0


LAUNCH_LABEL = "io.github.hyeok-yoo.polycrew"


def _drop_old_autostart() -> None:
    """Remove the autostart entry written under the old name (agent-relay) so two daemons never race."""
    import pathlib
    import subprocess
    home = pathlib.Path.home()
    if sys.platform == "darwin":
        old = home / "Library" / "LaunchAgents" / "io.github.hyeok-yoo.agent-relay.plist"
        if old.exists():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(old)], capture_output=True)
    elif os.name != "nt":
        old = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "autostart" / "agent-relay.desktop"
    else:
        old = pathlib.Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/agent-relay.vbs"
    old.unlink(missing_ok=True)


def _autostart(remove: bool) -> int:
    import pathlib
    entry = pathlib.Path(__file__).resolve().parent.parent / "polycrew_entry.py"
    _drop_old_autostart()
    if sys.platform == "darwin":
        import plistlib
        import subprocess
        from .util import data_dir
        plist = pathlib.Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_LABEL}.plist"
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", domain, str(plist)], capture_output=True)
        if remove:
            plist.unlink(missing_ok=True)
            print(f"removed {plist}")
            return 0
        plist.parent.mkdir(parents=True, exist_ok=True)
        log = str(data_dir() / "daemon.log")
        plist.write_bytes(plistlib.dumps({
            "Label": LAUNCH_LABEL, "ProgramArguments": [sys.executable, str(entry), "daemon"], "RunAtLoad": True,
            "KeepAlive": False, "ProcessType": "Background", "StandardOutPath": log, "StandardErrorPath": log}))
        r = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
        print(f"written {plist}" + ("" if r.returncode == 0 else f" (launchctl: {r.stderr.strip()}; it starts at next login)"))
        return 0
    if os.name != "nt":
        desk = pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config") / "autostart" / "polycrew.desktop"
        if remove:
            desk.unlink(missing_ok=True)
            print(f"removed {desk}")
            return 0
        desk.parent.mkdir(parents=True, exist_ok=True)
        desk.write_text(f'[Desktop Entry]\nType=Application\nName=polycrew daemon\nExec="{sys.executable}" "{entry}" daemon\n'
                        "NoDisplay=true\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")
        print(f"written {desk}")
        return 0
    startup = pathlib.Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
    vbs = startup / "polycrew.vbs"
    if remove:
        vbs.unlink(missing_ok=True)
        print(f"removed {vbs}")
        return 0
    entry = pathlib.Path(__file__).resolve().parent.parent / "polycrew_entry.py"
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else sys.executable)
    vbs.write_text(f'CreateObject("WScript.Shell").Run """{exe}"" ""{entry}"" daemon", 0, False\r\n', encoding="utf-8")
    print(f"written {vbs}")
    return 0


def _sync_cmd(args: argparse.Namespace) -> int:
    from . import sync
    try:
        if args.action == "status":
            _print(sync.status())
            return 0
        if args.action == "init":
            if not args.from_agent:
                print("polycrew sync init --from claude|antigravity|opencode", file=sys.stderr)
                return 2
            _print(sync.init(args.from_agent, force=args.force))
            return 0
        r = sync.sync(use=args.use, adopt=args.adopt, dry_run=args.dry_run)
    except sync.SyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not args.quiet or not r.get("ok") or r.get("changed"):
        _print(r)
    return 0 if r.get("ok") else 1


def _brief(lead: str = "claude") -> int:
    """SessionStart hook: one line of context only when something needs attention. Never starts the daemon."""
    if os.environ.get("POLYCREW_ACTIVE") == "1":
        return 0  # a peer polycrew itself started: no lead instructions, no syncing
    notes = []
    try:
        from . import sync
        r = sync.sync()
        if r.get("held"):
            notes.append(f"A shared-instructions edit in {r['held']['side']} removes most of the text, so it was not "
                         "copied to the other agents. Ask the user whether that was intended (crew_sync use=...).")
        elif r.get("conflict"):
            notes.append(f"Shared instructions were edited in {', '.join(r['conflict'])} at once; nothing was "
                         "overwritten. Tell the user and ask which side to keep (crew_sync use=...).")
        elif r.get("changed"):
            notes.append(f"Shared instructions updated from {r.get('from') or 'source'} "
                         f"({', '.join(c['side'] for c in r['changed'])}); changes apply from the next session.")
    except Exception:
        pass
    try:
        from .store import Store
        from .util import db_path
        st = Store() if db_path().exists() else None
        pending = st.pending_changes() if st else []
        q = (st.kv_get("quota") if st else None) or {}
        from .policy import load_policy
        on_change = (load_policy().get("models") or {}).get("on_change", "auto")
        if pending and on_change == "auto":
            notes.append(f"{len(pending)} model change(s) detected. Before other delegation work, call crew_registry, decide "
                         "per its how_to_decide whether any routing slot should move to a new model, apply with crew_config, "
                         "mark_reviewed=true, and tell the user in one line what changed.")
        elif pending and on_change == "ask":
            notes.append(f"{len(pending)} model-registry change(s) pending review (crew_registry). Mention once to the user; "
                         "review only if they agree.")
        gem5 = ((q.get("gemini") or {}).get("5h") or {}).get("pct")
        if gem5 is not None and gem5 < 15:
            notes.append(f"Gemini 5h quota at {gem5}%: prefer opencode for delegation." if lead == "claude" else
                         f"Your Gemini 5h quota is at {gem5}%: hand big reads to the claude or opencode peer via crew_ask.")
    except Exception:
        pass
    payload = _hook_payload()
    if lead == "antigravity" and payload:
        try:  # key names only (no values): shows whether Antigravity passes the workspace folder
            from .util import data_dir
            (data_dir() / "agy-hook-keys.json").write_text(json.dumps(sorted(payload)), encoding="utf-8")
        except Exception:
            pass
    blocks = []
    try:
        from . import memory
        if memory.config()["enabled"]:
            blocks.append(memory.index_text(lead))
    except Exception:
        pass
    try:
        from .policy import load_policy
        if (load_policy().get("sharing") or {}).get("history"):
            from . import history
            other = "antigravity" if lead == "claude" else "claude"
            cwd = _payload_cwd(payload)
            if not cwd and lead == "antigravity":
                cwd = history.agy_workspace(payload.get("conversationId"))
            exclude = str(payload.get("session_id") or payload.get("conversationId") or "") or None
            blocks.append(history.brief_text(other, cwd, exclude=exclude))
    except Exception:
        pass
    text = "\n\n".join(x for x in (["[polycrew] " + " ".join(notes)] if notes else []) + blocks if x)
    if not text:
        return 0
    if lead == "antigravity":  # Antigravity injects SessionStart output only in this shape
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}, ensure_ascii=False))
    else:
        print(text)
    return 0


def _hook_payload() -> dict:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        d = json.loads(raw) if raw.strip() else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _payload_cwd(p: dict) -> str | None:
    """Project folder from a SessionStart payload (Claude: cwd; Antigravity: a workspace URI if present)."""
    from .util import uri_to_path
    for k in ("cwd", "workspaceRoot", "workspace_root"):
        if isinstance(p.get(k), str) and p[k]:
            return p[k]
    for k in ("workspaceUris", "workspace_uris", "workspaces"):
        v = p.get(k)
        if isinstance(v, list) and v and isinstance(v[0], str):
            return uri_to_path(v[0])
    return None


if __name__ == "__main__":
    sys.exit(main())
