# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""How the app starts its own Settings window."""
import sys

from tidydrop import paths

MAC_EXE = "/Applications/TidyDrop.app/Contents/MacOS/TidyDrop"


def test_mac_bundle_found_from_inside_the_app():
    assert paths.mac_bundle(MAC_EXE).as_posix() == "/Applications/TidyDrop.app"
    assert paths.mac_bundle("/usr/local/bin/python3") is None
    assert paths.mac_bundle("/Users/x/project/.venv/bin/python") is None


def test_packaged_mac_app_opens_settings_through_launch_services(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "executable", MAC_EXE)
    monkeypatch.setattr(paths, "FROZEN", True)
    command = paths.launch_command("--settings", "--config-dir", "/Users/x/Library/Application Support/TidyDrop")
    assert command[:3] == ["/usr/bin/open", "-n", "-a"]
    assert command[3].replace("\\", "/") == "/Applications/TidyDrop.app"  # backslashes only when tested on Windows
    assert command[4:] == ["--args", "--settings", "--config-dir", "/Users/x/Library/Application Support/TidyDrop"]


def test_windows_and_dev_start_the_program_directly(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", r"C:\Users\x\AppData\Local\Programs\TidyDrop\TidyDrop.exe")
    monkeypatch.setattr(paths, "FROZEN", True)
    assert paths.launch_command("--settings") == [sys.executable, "--settings"]
