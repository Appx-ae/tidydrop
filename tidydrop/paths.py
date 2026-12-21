# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""Where the app keeps its own files, where the user's Downloads folder is,
and small helpers for opening things with the operating system."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import APP_NAME

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TRASH_NAME = "Recycle Bin" if sys.platform == "win32" else "Trash"
FROZEN = bool(getattr(sys, "frozen", False))
INSTANCE_PORT = 47653  # local-only socket: stops a second copy running, and lets the installer ask the app to quit
WINDOW_PORT = 47654    # held while the Settings window is open, so an update doesn't close it
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def app_data_dir() -> Path:
    """Folder for settings, rules, the activity log and app state."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    folder = base / APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def default_downloads_dir() -> Path:
    if sys.platform == "win32":
        found = _windows_known_downloads()
        if found:
            return found
    return Path.home() / "Downloads"


def _windows_known_downloads() -> Path | None:
    """Ask Windows for the real Downloads folder (users can move it to another drive)."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        folder_id = GUID.from_buffer_copy(uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}").bytes_le)
        out = ctypes.c_wchar_p()
        result = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(folder_id), 0, None, ctypes.byref(out)
        )
        if result != 0:
            return None
        try:
            return Path(out.value)
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)
    except Exception:
        return None


def same_path(a: Path | str, b: Path | str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def bundled_text(name: str) -> str:
    """A text file that ships with the app: next to the code when built (PyInstaller), else in the project."""
    for base in (Path(getattr(sys, "_MEIPASS", "")), PROJECT_ROOT):
        path = base / name
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    return ""


def hold_window_port() -> None:
    """Settings window: show that it is open. The system frees the port when the process ends."""
    def hold() -> None:
        while True:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind(("127.0.0.1", WINDOW_PORT))
                sock.listen(1)
                threading.Event().wait()
            except OSError:  # another Settings window has it: take over when that one closes
                sock.close()
                time.sleep(2)

    threading.Thread(target=hold, daemon=True, name="window-port").start()


def window_open() -> bool:
    """Is a Settings window open (in its own process)?"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", WINDOW_PORT))
            return False
        except OSError:
            return True


def open_in_system(path: Path) -> None:
    """Open a file or folder the way a double-click would."""
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 - opening the user's own folder/file
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def self_command(*args: str) -> list[str]:
    """Command line that starts this app again (used for the Settings window)."""
    if FROZEN:
        return [sys.executable, *args]
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")  # no black console window
    return [str(exe), "-m", "tidydrop", *args]


def mac_bundle(executable: str | None = None) -> Path | None:
    """'/Applications/TidyDrop.app' when running from inside a Mac app bundle."""
    exe = Path(executable or sys.executable)
    bundle = exe.parents[2] if len(exe.parents) > 2 else None
    if bundle and bundle.suffix == ".app" and exe.parent.name == "MacOS":
        return bundle
    return None


def launch_command(*args: str) -> list[str]:
    """How to start another copy of the app (the Settings window).

    On a Mac it goes through Launch Services ('open'), like a click in Finder.
    Started directly as a child process, macOS (14 and later) won't let the new
    window take focus, so clicks in it get lost until it finally activates."""
    bundle = mac_bundle() if sys.platform == "darwin" and FROZEN else None
    if bundle:
        return ["/usr/bin/open", "-n", "-a", str(bundle), "--args", *args]
    return self_command(*args)


def launch_self(*args: str) -> None:
    subprocess.Popen(launch_command(*args), cwd=None if FROZEN else str(PROJECT_ROOT))
