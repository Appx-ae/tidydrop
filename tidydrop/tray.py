# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""The icon by the clock (Windows) / in the menu bar (macOS) and its menu."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from . import APP_NAME, __version__, autostart
from .config import load_settings, rules_path, save_settings, ensure_rules_file
from .icons import make_icon
from .organizer import Organizer
from .paths import launch_self, open_in_system
from .watcher import Watcher

log = logging.getLogger(__name__)


def _mac_notify(title: str, message: str) -> None:
    script = (f"display notification {json.dumps(message, ensure_ascii=False)} "
              f"with title {json.dumps(title, ensure_ascii=False)}")
    subprocess.run(["osascript", "-e", script], capture_output=True)


def run_tray(org: Organizer, watcher: Watcher, config_folder: Path, startup_problem: str | None = None,
             quit_hooks: list | None = None, updates=None, updated_to: str | None = None) -> None:
    import pystray
    from pystray import Menu, MenuItem as Item

    icon = pystray.Icon("tidydrop", make_icon(64), APP_NAME)
    if quit_hooks is not None:
        quit_hooks.append(icon.stop)  # lets the installer close the app before an update

    def notify(title: str, message: str) -> None:
        if not org.cfg.settings.get("notifications", True):
            return
        try:
            if sys.platform == "darwin":
                _mac_notify(title, message)
            else:
                icon.notify(message, title)
        except Exception:
            log.debug("Notification failed", exc_info=True)

    org.notifier = notify
    watcher.notify = notify

    def refresh() -> None:
        icon.icon = make_icon(64, paused=watcher.paused)
        state = "paused" if watcher.paused else f"watching {org.cfg.watch_folder.name}"
        icon.title = f"{APP_NAME} - {state}"
        icon.update_menu()

    watcher.on_pause_change = refresh  # paused or resumed from the Settings window
    if updates is not None:
        updates.on_change = refresh

    def toggle_pause(_icon, _item) -> None:
        watcher.paused = not watcher.paused
        refresh()

    def toggle_preview(_icon, _item) -> None:
        settings = load_settings(config_folder)
        settings["dry_run"] = not settings.get("dry_run")
        save_settings(settings, config_folder)
        org.cfg.settings["dry_run"] = settings["dry_run"]
        notify(APP_NAME, "Preview mode on - files will NOT be moved. See where they would go in Settings > Activity log."
               if settings["dry_run"] else "Preview mode off - files are organized again.")

    def open_cleanup(_icon=None, _item=None) -> None:
        # Preview first, then the user decides (never a blind bulk move).
        launch_self("--settings", "--config-dir", str(config_folder), "--tab", "cleanup")

    def undo_last(_icon, _item) -> None:
        notify("Undo", org.undo())

    def open_downloads(_icon, _item) -> None:
        open_in_system(org.cfg.organize_root)

    def open_settings(_icon, _item) -> None:
        launch_self("--settings", "--config-dir", str(config_folder))

    def edit_rules(_icon, _item) -> None:
        ensure_rules_file(config_folder)
        open_in_system(rules_path(config_folder))

    def toggle_autostart(_icon, _item) -> None:
        try:
            if autostart.is_enabled():
                autostart.disable()
            else:
                autostart.enable()
        except OSError as exc:
            notify(APP_NAME, f"Could not change start at login: {exc}")
        icon.update_menu()

    def open_about(_icon, _item) -> None:
        launch_self("--settings", "--config-dir", str(config_folder), "--tab", "about")

    def check_updates(_icon, _item) -> None:
        if updates is not None:
            notify(APP_NAME, "Checking for updates...")
            threading.Thread(target=updates.check_now, args=(True,), daemon=True).start()

    def update_now(_icon, _item) -> None:
        threading.Thread(target=updates.menu_clicked, daemon=True).start()

    def quit_app(_icon, _item) -> None:
        icon.stop()

    icon.menu = Menu(
        Item(lambda _item: updates.menu_label if updates else "", update_now,
             visible=lambda _item: bool(updates and updates.menu_label)),
        Item(lambda _item: f"Watching: {org.cfg.watch_folder}", None, enabled=False),
        Menu.SEPARATOR,
        Item("Settings and activity log...", open_settings, default=True),
        Item("Clean up my Downloads...", open_cleanup),
        Item("Undo last action", undo_last),
        Item("Open Downloads", open_downloads),
        Item("Edit rules...", edit_rules),
        Menu.SEPARATOR,
        Item("Pause", toggle_pause, checked=lambda _item: watcher.paused),
        Item("Preview mode (don't move anything)", toggle_preview,
             checked=lambda _item: bool(org.cfg.settings.get("dry_run"))),
        Item("Start at login", toggle_autostart, checked=lambda _item: autostart.is_enabled(),
             visible=autostart.is_supported()),
        Menu.SEPARATOR,
        Item(lambda _item: f"Check for updates (v{__version__})", check_updates, visible=updates is not None),
        Item("About TidyDrop", open_about),
        Item("Quit", quit_app),
    )

    first_run = org.state.last_run == 0

    pretend = os.environ.get("TIDYDROP_FAKE_UPDATE", "").split(":")  # e.g. ready:9.9.9, only from source
    if updates is not None and len(pretend) == 2:
        threading.Timer(2, updates.pretend, pretend).start()

    def setup(_icon) -> None:
        _icon.visible = True
        refresh()
        if startup_problem:
            notify("Rules file has a mistake", f"Using the built-in rules for now. {startup_problem}"[:250])
        elif updated_to:
            notify(f"{APP_NAME} updated to v{updated_to}", "Everything is set up as before. Open Settings to see what is new.")
        elif first_run:
            where = "menu bar" if sys.platform == "darwin" else "icon by the clock"
            loose = len(org.loose_files())
            if loose >= 10:
                # A messy folder already: offer the guided cleanup (preview first, nothing moves yet).
                notify(f"{loose} files are already in your Downloads",
                       "TidyDrop opened a preview of how it would sort them. Nothing moves until you say so.")
                open_cleanup()
            else:
                notify(APP_NAME, f"Running. New downloads will be sorted automatically. Click the {where} for options.")

    icon.run(setup=setup)
