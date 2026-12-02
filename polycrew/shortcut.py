"""One-click dashboard: desktop and Start-menu icons that open it in its own browser window."""

from __future__ import annotations

import os
import pathlib
import struct
import subprocess
import sys
import zlib

from .util import data_dir

NAME = "에이전트 상황판"


def open_window(url: str) -> bool:
    """Open as an app window (no tabs or address bar) in Chrome, else Edge."""
    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Brave Browser"):
            if pathlib.Path(f"/Applications/{app}.app").exists() or (pathlib.Path.home() / f"Applications/{app}.app").exists():
                subprocess.Popen(["open", "-na", app, "--args", f"--app={url}", "--window-size=1400,900"], close_fds=True)
                return True
        return False
    if os.name != "nt":
        import shutil
        for exe in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            if shutil.which(exe):
                subprocess.Popen([exe, f"--app={url}", "--window-size=1400,900"], close_fds=True, start_new_session=True)
                return True
        return False
    roots = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
    for rel in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
        for root in filter(None, roots):
            exe = pathlib.Path(root) / rel
            if exe.exists():
                subprocess.Popen([str(exe), f"--app={url}", "--window-size=1400,900"], close_fds=True)
                return True
    return False


def _icon(path: pathlib.Path) -> None:
    """Two overlapping chat bubbles, 64x64, written as a PNG inside an .ico container."""
    n = 64

    def inside(x: int, y: int, x0: int, y0: int, x1: int, y1: int, r: int = 9) -> bool:
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            return False
        cx, cy = min(max(x, x0 + r), x1 - r), min(max(y, y0 + r), y1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    rows = bytearray()
    for y in range(n):
        rows.append(0)
        for x in range(n):
            if inside(x, y, 24, 28, 61, 55):
                px = (217, 119, 87, 255)
            elif inside(x, y, 21, 25, 64, 58):
                px = (0, 0, 0, 0)
            elif inside(x, y, 2, 8, 44, 38):
                px = (66, 120, 214, 255)
            else:
                px = (0, 0, 0, 0)
            rows.extend(px)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))
    path.write_bytes(struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", n, n, 0, 0, 1, 32, len(png), 22) + png)


def _posix_shortcut(remove: bool) -> int:
    """macOS: ~/Applications/<NAME>.app (a tiny shell-script bundle). Linux: a .desktop launcher."""
    import shutil
    entry = pathlib.Path(__file__).resolve().parent.parent / "polycrew_entry.py"
    run = f'#!/bin/sh\nexec "{sys.executable}" "{entry}" dashboard\n'
    if sys.platform == "darwin":
        app = pathlib.Path.home() / "Applications" / f"{NAME}.app"
        if remove:
            shutil.rmtree(app, ignore_errors=True)
            print(f"removed {app}")
            return 0
        macos = app / "Contents" / "MacOS"
        macos.mkdir(parents=True, exist_ok=True)
        import plistlib
        (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleIdentifier": "io.github.hyeok-yoo.polycrew.dashboard",
            "CFBundleExecutable": "run", "CFBundlePackageType": "APPL", "LSUIElement": True}))
        exe = macos / "run"
        exe.write_text(run, encoding="utf-8")
        exe.chmod(0o755)
        print(f"created {app}")
        return 0
    desk = pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local/share") / "applications" / "polycrew.desktop"
    if remove:
        desk.unlink(missing_ok=True)
        print(f"removed {desk}")
        return 0
    desk.parent.mkdir(parents=True, exist_ok=True)
    desk.write_text(f'[Desktop Entry]\nType=Application\nName={NAME}\nExec="{sys.executable}" "{entry}" dashboard\n'
                    "Terminal=false\nCategories=Development;\n", encoding="utf-8")
    print(f"created {desk}")
    return 0


def shortcut(remove: bool, only_existing: bool = False) -> int:
    """only_existing: rewrite icons that are already there, never add one the user deleted (used by repair)."""
    if os.name != "nt":
        return _posix_shortcut(remove)
    entry = pathlib.Path(__file__).resolve().parent.parent / "polycrew_entry.py"
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    ico = data_dir() / "dashboard.ico"
    if not remove:
        _icon(ico)
    env = {**os.environ, "RS_NAME": NAME, "RS_EXE": str(pyw if pyw.exists() else sys.executable),
           "RS_ARGS": f'"{entry}" dashboard', "RS_ICO": str(ico), "RS_DIR": str(entry.parent),
           "RS_REMOVE": "1" if remove else "", "RS_ONLY": "1" if only_existing else ""}
    ps = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$sh=New-Object -ComObject WScript.Shell
foreach($d in 'Desktop','Programs'){
  $p=Join-Path ([Environment]::GetFolderPath($d)) ($env:RS_NAME+'.lnk')
  if($env:RS_REMOVE){ if(Test-Path -LiteralPath $p){Remove-Item -LiteralPath $p; "removed $p"}; continue }
  if($env:RS_ONLY -and -not (Test-Path -LiteralPath $p)){ continue }
  $l=$sh.CreateShortcut($p); $l.TargetPath=$env:RS_EXE; $l.Arguments=$env:RS_ARGS
  $l.WorkingDirectory=$env:RS_DIR; $l.IconLocation=$env:RS_ICO; $l.Save(); "created $p"
}"""
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    print((r.stdout + r.stderr).strip())
    return r.returncode


OLD_ENTRY = "relay_entry.py"  # the launcher before the rename to polycrew (0.2); icons made then no longer open


def _win_folder(csidl: int) -> pathlib.Path | None:
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) != 0:
        return None
    return pathlib.Path(buf.value)


def _mentions_old(path: pathlib.Path) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return OLD_ENTRY.encode() in data or OLD_ENTRY.encode("utf-16-le") in data


def repair_stale() -> bool:
    """Rewrite dashboard icons that still start the old launcher. Cheap when there is nothing to fix: it only reads
    the icon files. Returns True when something was rewritten."""
    if os.name == "nt":
        icons = [d / f"{NAME}.lnk" for d in (_win_folder(0x10), _win_folder(0x02)) if d]  # Desktop, Start menu
        if not any(_mentions_old(p) for p in icons):
            return False
        return shortcut(False, only_existing=True) == 0
    if sys.platform == "darwin":
        if not _mentions_old(pathlib.Path.home() / "Applications" / f"{NAME}.app" / "Contents" / "MacOS" / "run"):
            return False
        return _posix_shortcut(False) == 0
    old = pathlib.Path(os.environ.get("XDG_DATA_HOME") or pathlib.Path.home() / ".local/share") / "applications" / "agent-relay.desktop"
    if not old.exists():
        return False
    old.unlink(missing_ok=True)
    return _posix_shortcut(False) == 0
