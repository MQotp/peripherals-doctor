"""Carry on after a restart: remember what was pending, start with the OS once, then clean up.

The app registers itself only for the current user (no admin rights needed):
- Windows: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
- Linux:   ~/.config/autostart/peripherals-doctor.desktop
- macOS:   ~/Library/LaunchAgents/io.github.peripherals-doctor.plist
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from .baseline import data_dir
from .platforms.base import run

APP_ID = "PeripheralsDoctor"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_DESKTOP = Path.home() / ".config" / "autostart" / "peripherals-doctor.desktop"
_PLIST = Path.home() / "Library" / "LaunchAgents" / "io.github.peripherals-doctor.plist"


def state_path() -> Path:
    return data_dir() / "resume.json"


def launch_command(args: list[str] | None = None) -> list[str]:
    """How to start this app again (frozen exe or Python module), with ``args`` (default --resume)."""
    args = ["--resume"] if args is None else args
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    exe = sys.executable
    if sys.platform == "win32" and exe.lower().endswith("python.exe"):
        pyw = exe[:-10] + "pythonw.exe"
        exe = pyw if os.path.exists(pyw) else exe
    return [exe, "-m", "peripherals_doctor", *args]


def save_state(device_ids: list[str], reasons: list[str]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "created": datetime.now().astimezone().isoformat(timespec="seconds"),
                                "device_ids": device_ids, "reasons": reasons}, indent=1), encoding="utf-8")


def load_state() -> dict | None:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("version") == 1 else None
    except (OSError, ValueError):
        return None


def clear_state() -> None:
    try:
        state_path().unlink()
    except OSError:
        pass


def register_startup(args: list[str] | None = None) -> bool:
    """Start with the OS for this user: ``--resume`` once after a restart, or ``--tray`` every time."""
    cmd = launch_command(args)
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, APP_ID, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
        elif sys.platform == "darwin":
            from xml.sax.saxutils import escape
            args = "".join(f"<string>{escape(a)}</string>" for a in cmd)
            _PLIST.parent.mkdir(parents=True, exist_ok=True)
            _PLIST.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
                "<key>Label</key><string>io.github.peripherals-doctor</string>"
                f"<key>ProgramArguments</key><array>{args}</array><key>RunAtLoad</key><true/></dict></plist>\n",
                encoding="utf-8")
        else:
            _DESKTOP.parent.mkdir(parents=True, exist_ok=True)
            _DESKTOP.write_text("[Desktop Entry]\nType=Application\nName=Peripherals Doctor\n"
                                f"Exec={' '.join(shlex.quote(a) for a in cmd)}\nX-GNOME-Autostart-enabled=true\n",
                                encoding="utf-8")
        return True
    except OSError:
        return False


def is_registered() -> bool:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
                winreg.QueryValueEx(k, APP_ID)
                return True
        except OSError:
            return False
    return (_PLIST if sys.platform == "darwin" else _DESKTOP).exists()


def startup_args() -> list[str] | None:
    """The arguments the Startup entry starts the app with, or None when there is no entry."""
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as k:
                text = str(winreg.QueryValueEx(k, APP_ID)[0])
        elif sys.platform == "darwin":
            text = _PLIST.read_text(encoding="utf-8")
        else:
            text = _DESKTOP.read_text(encoding="utf-8")
    except OSError:
        return None
    return [a for a in ("--tray", "--resume") if a in text]


def unregister_startup() -> None:
    try:
        if sys.platform == "win32":
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP_ID)
        else:
            (_PLIST if sys.platform == "darwin" else _DESKTOP).unlink()
    except OSError:
        pass


def restart_computer() -> tuple[bool, str]:
    """Ask the OS to restart. Only ever called after the user clicked 'Restart now'."""
    if sys.platform == "win32":
        code, out, err = run(["shutdown.exe", "/r", "/t", "15", "/c",
                              "Peripherals Doctor: restarting to finish driver updates"])
    elif sys.platform == "darwin":
        code, out, err = run(["osascript", "-e", 'tell application "System Events" to restart'])
    else:
        code, out, err = run(["systemctl", "reboot"])
    return code == 0, (err or out).strip()
