# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""Entry point: background app with tray icon, the Windows installer, and a
few command-line modes."""
from __future__ import annotations

import argparse
import logging
import socket
import subprocess
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from . import APP_NAME, ORIGIN, __version__, about_line, whatsnew
from .config import ConfigError, default_config, load_config
from .journal import Journal
from .paths import FROZEN, INSTANCE_PORT, app_data_dir, launch_self
from .state import State

log = logging.getLogger("tidydrop")


def _say(text: str) -> None:
    if sys.stdout is not None:  # no console when started without one
        print(text)


def _setup_logging(folder: Path, verbose: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(folder / "organizer.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    if sys.stderr is not None:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        root.addHandler(stream)
    for noisy in ("watchdog", "PIL", "pypdf"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="tidydrop", description=f"{APP_NAME} - keeps Downloads tidy.")
    parser.add_argument("--settings", action="store_true", help="open the Settings window")
    parser.add_argument("--tab", choices=["overview", "live", "activity", "cleanup", "rules", "general", "ai", "about"],
                        help="with --settings: the page to open on")
    parser.add_argument("--once", action="store_true", help="organize files already in Downloads, then exit")
    parser.add_argument("--dry-run", action="store_true", help="with --once: only show what would happen")
    parser.add_argument("--no-tray", action="store_true", help="run without a tray icon (Ctrl+C to stop)")
    parser.add_argument("--undo", action="store_true", help="undo the last action, then exit")
    parser.add_argument("--config-dir", type=Path, help="use another folder for settings, rules and logs")
    parser.add_argument("--install", action="store_true", help="show the installer (Windows app only)")
    parser.add_argument("--uninstall", action="store_true", help="remove the installed app (Windows app only)")
    parser.add_argument("--quiet", action="store_true", help="with --install / --uninstall: no windows or questions")
    parser.add_argument("--check-updates", action="store_true",
                        help="check GitHub for a newer version and exit (exit code 0 = reachable)")
    parser.add_argument("--verbose", action="store_true", help="more detail in the log")
    parser.add_argument("--version", action="version", version=about_line())
    return parser.parse_args(argv)


def _single_instance() -> socket.socket | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", INSTANCE_PORT))
        sock.listen(2)
        return sock
    except OSError:
        sock.close()
        return None


def _serve_commands(sock: socket.socket, quit_hooks: list[Callable[[], None]]) -> None:
    """The installer sends 'quit' here before replacing the app during an update."""
    while True:
        try:
            conn, _addr = sock.accept()
        except OSError:
            return  # socket closed - app is stopping
        with conn:
            try:
                conn.settimeout(2)
                data = conn.recv(16)
            except OSError:
                continue
        if data.startswith(b"quit"):
            log.info("Asked to quit (installer/uninstaller)")
            for hook in list(quit_hooks):
                try:
                    hook()
                except Exception:
                    log.debug("quit hook failed", exc_info=True)


def _should_offer_login(state: State) -> bool:
    from . import autostart

    return not state.last_run and not autostart.is_enabled()


def _mac_login_prompt() -> None:
    """Packaged Mac app, first start: offer 'start at login' (like the Windows installer does).

    Runs in the background AFTER the menu-bar icon is up, so the app never
    waits on this question (it used to, and looked like it didn't open)."""
    from . import autostart

    script = (f'display dialog "{APP_NAME} is running - its icon is in the menu bar at the top of the screen.'
              f'\\n\\nStart it automatically when you log in?" buttons {{"Not now", "Start at login"}} '
              f'default button "Start at login" with title "{APP_NAME}" giving up after 300')
    try:
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=330)
        if "Start at login" in out.stdout:
            autostart.enable()
            log.info("Start at login turned on")
    except (OSError, subprocess.SubprocessError):
        log.debug("Login prompt failed", exc_info=True)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    folder = (args.config_dir or app_data_dir()).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    whatsnew.begin(folder)  # first, because it looks at what an earlier version left here
    _setup_logging(folder, args.verbose)

    # ---- Windows app: install / uninstall
    if sys.platform == "win32" and FROZEN:
        from . import installer

        if args.uninstall:
            return installer.run_uninstaller(args.quiet)
        if args.install and args.quiet:  # automatic update
            return installer.run_silent_update()
        other_mode = args.once or args.undo or args.settings or args.no_tray or args.config_dir or args.check_updates
        if args.install or (not installer.running_installed_copy() and not other_mode):
            return installer.run_installer()
        installer.cleanup_after_update()
    elif args.install or args.uninstall:
        _say("Install/uninstall is part of the packaged Windows app. On a Mac, drag the app to Applications.")
        return 1

    if args.check_updates:
        from . import signing, updater

        try:
            signing.self_test()  # signature checking really works in this build
            update = updater.check()
        except Exception as exc:
            log.error("Update check failed: %s", exc)
            _say(f"ERROR: {exc}")
            return 2
        _say(f"OK: GitHub reachable, signature checks work. This is v{__version__}; "
             + (f"v{update.version} is available." if update else "it is the latest."))
        return 0

    if args.settings:
        from .settings_ui import run_settings

        run_settings(folder, args.tab)
        return 0

    problem = None
    try:
        cfg = load_config(folder)
    except ConfigError as exc:
        if args.once or args.undo or args.no_tray:
            _say(f"Problem in your settings or rules: {exc}")
            return 2
        problem = str(exc)
        log.error("Using built-in rules: %s", exc)
        cfg = default_config(folder)

    from .organizer import Organizer

    state = State(folder / "state.json")
    org = Organizer(cfg, Journal(folder / "activity.jsonl"), state)

    if args.undo:
        _say(org.undo())
        return 0

    if args.once:
        if args.dry_run:
            cfg.settings["dry_run"] = True
        org.dupes.build()
        messages = org.organize_existing()
        _say("\n".join(messages) if messages else "Nothing to organize.")
        return 0

    guard = _single_instance()
    if guard is None:
        log.info("Already running - opening Settings instead")
        if not args.no_tray:
            launch_self("--settings", "--config-dir", str(folder))
        return 0

    offer_login = sys.platform == "darwin" and FROZEN and not args.no_tray and _should_offer_login(state)

    from .watcher import Watcher

    stop = threading.Event()
    quit_hooks: list[Callable[[], None]] = [stop.set]
    threading.Thread(target=_serve_commands, args=(guard, quit_hooks), daemon=True, name="commands").start()

    from . import updater

    updated_to = updater.consume_marker(folder)
    updates = updater.BackgroundUpdater(folder, lambda: org.cfg.settings, org.notify, moving=org.lock, state=state)
    updates.start()

    watcher = Watcher(org, folder)
    watcher.start()
    log.info("%s %s started (%s)", APP_NAME, __version__, ORIGIN)
    if updated_to:
        log.info("Updated to %s", updated_to)
    if offer_login:
        timer = threading.Timer(4, _mac_login_prompt)  # after the menu-bar icon has appeared
        timer.daemon = True
        timer.start()
    try:
        if args.no_tray:
            _say(f"Watching {cfg.watch_folder} - press Ctrl+C to stop.")
            while not stop.wait(1):
                pass
        else:
            from .tray import run_tray

            run_tray(org, watcher, folder, startup_problem=problem, quit_hooks=quit_hooks,
                     updates=updates, updated_to=updated_to)
    except KeyboardInterrupt:
        pass
    finally:
        updates.stop()
        watcher.stop()
        org.lock.acquire(timeout=45)  # never quit in the middle of moving a file
        guard.close()
        log.info("%s stopped", APP_NAME)
    return 0
