# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""The Settings & Activity window, drawn with the system's own web view
(WKWebView on macOS, Edge WebView2 on Windows) through pywebview.

Frontend only: every button calls the existing backend modules - nothing
about how files are organized, stored or logged changes here.
"""
from __future__ import annotations

import copy
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import (APP_NAME, COPYRIGHT, LICENSE_ID, LICENSE_NAME, LICENSE_URL, ORIGIN, PROJECT_URL, RELEASES_URL,
               __version__, autostart)
from .ai import PCBRIDGE_LINK, PCBRIDGE_URL, OllamaClient, pcbridge_status
from .organizer import LOCAL_KEEP_ALIVE
from .config import DEFAULT_SETTINGS, ConfigError, ensure_rules_file, load_config, load_settings, save_settings
from .journal import Journal
from .metadata import FileInfo
from .naming import build_filename, sanitize_filename
from .paths import FROZEN, INSTANCE_PORT, PROJECT_ROOT, TRASH_NAME, default_downloads_dir, open_in_system
from .state import State

log = logging.getLogger(__name__)

SAMPLE_TEXT = ("Adobe Inc. INVOICE  Invoice number: IN-58213  Date: 20 Nov 2026  Bill to: Acme Ltd  "
               "Creative Cloud All Apps - monthly plan  Total: $54.99  Amount paid: $54.99")
BOOL_KEYS = ("rename", "auto_extract", "trash_archive_after_extract", "notifications", "weekly_summary",
             "process_missed_on_start", "dry_run", "auto_update")


def _home_short(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


def _app_running() -> bool:
    """Is the background app up? (It listens on a local-only port.)"""
    try:
        with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=0.3):
            return True
    except OSError:
        return False


def _reveal(path: Path) -> None:
    if sys.platform == "win32" and path.exists():
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif sys.platform == "darwin" and path.exists():
        subprocess.Popen(["open", "-R", str(path)])
    else:
        open_in_system(path.parent if path.parent.exists() else Path.home())


class SettingsApi:
    """Methods JavaScript can call as window.pywebview.api.<name>(...)."""

    def __init__(self, folder: Path):
        self._folder = folder
        self._journal = Journal(folder / "activity.jsonl")
        self._state = State(folder / "state.json")
        self._window = None
        self._progress = {"phase": "idle", "done": 0, "total": 0}
        self._initial_tab: str | None = None

    # ------------------------------------------------------------ reading
    def _settings(self) -> tuple[dict, str | None]:
        try:
            return load_settings(self._folder), None
        except ConfigError as exc:
            return copy.deepcopy(DEFAULT_SETTINGS), str(exc)

    @staticmethod
    def _roots(settings: dict) -> tuple[Path, Path]:
        watch_text = str(settings.get("watch_folder") or "").strip()
        watch = Path(watch_text).expanduser() if watch_text else default_downloads_dir()
        into = str(settings.get("organize_into") or "").strip()
        return watch, (Path(into).expanduser() if into else watch)

    def get_state(self) -> dict:
        settings, problem = self._settings()
        watch, _root = self._roots(settings)
        return {
            "settings": settings,
            "settingsProblem": problem,
            "appName": APP_NAME,
            "version": __version__,
            "platform": sys.platform,
            "trashName": TRASH_NAME,
            "defaultDownloads": str(default_downloads_dir()),
            "watchDisplay": _home_short(watch),
            "running": _app_running(),
            "autostartSupported": autostart.is_supported(),
            "autostartEnabled": autostart.is_enabled(),
            "activity": self.get_activity(),
            "initialTab": self._initial_tab,
            "lastCleanup": self.last_cleanup(),
        }

    def get_activity(self, limit: int = 300) -> list[dict]:
        settings, _ = self._settings()
        _watch, root = self._roots(settings)

        def rel(path: Path) -> str:
            try:
                text = path.relative_to(root).as_posix()
                return "" if text == "." else text
            except ValueError:
                return _home_short(path)

        out = []
        for action in reversed(self._journal.actions()[-limit:]):
            rule = str(action.get("rule") or "")
            new_name, folder, target = "", "", ""
            for op in action.get("ops", []):
                if op.get("op") in ("move", "extract") and op.get("dst"):
                    dst = Path(op["dst"])
                    new_name = dst.name + ("/" if op["op"] == "extract" else "")
                    folder = rel(dst.parent) or root.name
                    target = str(dst)
                    break
            kind = {"Duplicate": "duplicate", "Unzipped": "unzipped", "Expired": "expired"}.get(rule, "moved")
            if not new_name:
                new_name = f"Moved to the {TRASH_NAME}"
            out.append({
                "id": action.get("id"),
                "ts": action.get("ts", 0),
                "file": action.get("file", ""),
                "newName": new_name,
                "folder": folder,
                "rule": rule,
                "kind": kind,
                "summary": action.get("summary", ""),
                "undone": bool(action.get("undone")),
                "canUndo": bool(action.get("ops")) and not action.get("undone"),
                "canReveal": bool(target) and Path(target).exists(),
            })
        return out

    def preview_name(self, template: str, date_format: str, rename: bool) -> dict:
        """How 'scan0001.pdf' would be named with these settings (uses the real renamer)."""
        if not rename:
            return {"ok": True, "name": "scan0001.pdf"}
        info = FileInfo(path=Path("scan0001.pdf"), size=0, mtime=time.time(), category="Documents",
                        doc_title="Adobe Creative Cloud Invoice")
        try:
            return {"ok": True, "name": build_filename(info, template or "{date} {title} {extra}",
                                                       date_format or "%Y-%m-%d")}
        except Exception as exc:
            return {"ok": False, "name": sanitize_filename("scan0001.pdf"), "error": str(exc)}

    # ------------------------------------------------------------ saving
    def save_settings(self, payload: dict) -> dict:
        settings, _ = self._settings()
        new = copy.deepcopy(settings)
        try:
            for key in BOOL_KEYS:
                if key in payload:
                    new[key] = bool(payload[key])
            for key in ("watch_folder", "organize_into"):
                if key in payload:
                    new[key] = str(payload[key] or "").strip()
            new["name_template"] = str(payload.get("name_template") or "").strip() or DEFAULT_SETTINGS["name_template"]
            new["date_format"] = str(payload.get("date_format") or "").strip() or DEFAULT_SETTINGS["date_format"]
            datetime.now().strftime(new["date_format"])
            if any(ch in datetime.now().strftime(new["date_format"]) for ch in "/\\:"):
                return {"ok": False, "error": "The date format can't contain / \\ or : (not allowed in file names)."}
            new["settle_seconds"] = min(120, max(1, int(payload.get("settle_seconds", new["settle_seconds"]))))
            new["installer_expire_days"] = min(3650, max(0, int(payload.get("installer_expire_days",
                                                                            new["installer_expire_days"]))))
            if payload.get("duplicates") in ("trash", "keep"):
                new["duplicates"] = payload["duplicates"]
            ai = payload.get("ai") or {}
            new["ai"] = {
                **new.get("ai", {}),
                "enabled": bool(ai.get("enabled", new["ai"]["enabled"])),
                "url": str(ai.get("url") or "").strip() or DEFAULT_SETTINGS["ai"]["url"],
                "model": str(ai.get("model") or "").strip() or DEFAULT_SETTINGS["ai"]["model"],
                "timeout_seconds": min(600, max(5, int(ai.get("timeout_seconds", new["ai"]["timeout_seconds"])))),
                "pictures_and_videos": bool(ai.get("pictures_and_videos",
                                                   new["ai"].get("pictures_and_videos", True))),
                "use_pc_bridge": bool(ai.get("use_pc_bridge", new["ai"].get("use_pc_bridge", True))),
                "pc_model": str(ai.get("pc_model") or "").strip() or new["ai"].get("pc_model") or "gemma3:12b",
                "mac_fallback": bool(ai.get("mac_fallback", new["ai"].get("mac_fallback", False))),
            }
        except (TypeError, ValueError) as exc:
            return {"ok": False, "error": f"Please check the number and date fields ({exc})."}
        for key, label in (("watch_folder", "Folder to watch"), ("organize_into", "Sort into")):
            if new[key] and not Path(new[key]).expanduser().is_dir():
                return {"ok": False, "error": f"{label}: this folder doesn't exist: {new[key]}"}
        save_settings(new, self._folder)
        # Only touch the login entry when the switch actually changed (never rewrite a working entry).
        if autostart.is_supported() and "start_at_login" in payload \
                and bool(payload["start_at_login"]) != autostart.is_enabled():
            try:
                autostart.set_enabled(bool(payload["start_at_login"]))
            except OSError as exc:
                return {"ok": True, "warning": f"Saved, but 'start at login' could not be changed: {exc}"}
        return {"ok": True}

    def browse_folder(self, initial: str = "") -> str:
        import webview

        start = initial if initial and Path(initial).expanduser().is_dir() else str(default_downloads_dir())
        kind = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
        chosen = self._window.create_file_dialog(kind, directory=start) if self._window else None
        if not chosen:
            return ""
        return chosen[0] if isinstance(chosen, (list, tuple)) else str(chosen)

    # ------------------------------------------------------------ AI
    def list_models(self, url: str) -> dict:
        try:
            return {"ok": True, "models": OllamaClient(url or DEFAULT_SETTINGS["ai"]["url"]).list_models()}
        except Exception as exc:
            return {"ok": False, "models": [], "error": str(exc)}

    def pcbridge_state(self) -> dict:
        """Is PC Bridge (the Mac app) installed and paired, and is the PC on?"""
        status = pcbridge_status(refresh=True)
        settings, _ = self._settings()
        waiting = 0
        try:
            waiting = len(State(self._folder / "state.json").get("ai_pending") or [])
        except Exception:
            pass
        return {"detected": status is not None, "online": bool(status and status["pc_online"]),
                "pcName": (status or {}).get("pc_name", ""), "waiting": waiting, "url": PCBRIDGE_URL,
                "platform": sys.platform, "using": bool((settings.get("ai") or {}).get("use_pc_bridge", True))}

    def test_ai_sample(self, url: str, model: str, timeout: int = 180) -> dict:
        url = url or DEFAULT_SETTINGS["ai"]["url"]
        via_pc = url.rstrip("/") == PCBRIDGE_URL
        client = OllamaClient(url, model or DEFAULT_SETTINGS["ai"]["model"], max(5, int(timeout or 180)),
                              keep_alive=None if via_pc else LOCAL_KEEP_ALIVE)
        try:
            models = client.list_models()
        except Exception:
            if via_pc:
                return {"ok": False, "reason": "pcoff", "error": "Your PC is off, or PC Bridge can't reach it right now."}
            return {"ok": False, "reason": "offline", "error": f"Ollama isn't running at {url}."}
        if client.model not in models and f"{client.model}:latest" not in models:
            return {"ok": False, "reason": "missing", "models": models,
                    "error": f"The model '{client.model}' isn't downloaded yet."}
        started = time.perf_counter()
        title = client.suggest_title("scan0001.pdf", "adobe.com", "Documents", SAMPLE_TEXT)
        ms = int((time.perf_counter() - started) * 1000)
        if not title:
            return {"ok": False, "reason": "noanswer", "ms": ms, "error": "The model didn't return a usable name."}
        info = FileInfo(path=Path("scan0001.pdf"), size=0, mtime=time.time(), category="Documents")
        settings, _ = self._settings()
        name = build_filename(info, settings.get("name_template") or "{date} {title} {extra}",
                              settings.get("date_format") or "%Y-%m-%d", title)
        return {"ok": True, "title": title, "name": name, "ms": ms, "vision": client.can_see_images()}

    # ------------------------------------------------------------ "Clean up my Downloads"
    def cleanup_progress(self) -> dict:
        return dict(self._progress)

    def _set_progress(self, phase: str, done: int, total: int) -> None:
        self._progress = {"phase": phase, "done": done, "total": total}

    def scan_downloads(self) -> dict:
        """Preview: what would happen to every loose file. Moves nothing."""
        try:
            org = self._organizer()
        except ConfigError as exc:
            return {"ok": False, "error": f"Fix rules.yaml first: {exc}"}
        self._set_progress("indexing", 0, 0)
        org.dupes.build()
        plan = org.plan_existing(lambda d, t: self._set_progress("scanning", d, t))
        self._set_progress("idle", 0, 0)
        settings, _ = self._settings()
        watch, _root = self._roots(settings)
        return {"ok": True, "items": plan, "folder": _home_short(watch),
                "aiNote": bool((settings.get("ai") or {}).get("enabled"))}

    def apply_cleanup(self, paths: list) -> dict:
        try:
            org = self._organizer()
        except ConfigError as exc:
            return {"ok": False, "error": f"Fix rules.yaml first: {exc}"}
        org.dupes.build()
        self._set_progress("cleaning", 0, len(paths))
        summary = org.cleanup_existing([str(p) for p in paths],
                                       lambda d, t: self._set_progress("cleaning", d, t))
        self._set_progress("idle", 0, 0)
        return {"ok": True, **summary}

    def undo_cleanup(self, batch: str) -> dict:
        try:
            return {"ok": True, "message": self._organizer().undo_batch(batch)}
        except ConfigError as exc:
            return {"ok": False, "message": f"Fix rules.yaml first: {exc}"}

    def last_cleanup(self) -> dict | None:
        """The most recent cleanup that can still be undone (for the Undo button)."""
        batches: dict[str, dict] = {}
        for action in self._journal.actions():
            batch = action.get("batch")
            if batch and not action.get("undone"):
                info = batches.setdefault(batch, {"batch": batch, "count": 0, "ts": action.get("ts", 0)})
                info["count"] += 1
                info["ts"] = max(info["ts"], action.get("ts", 0))
        return max(batches.values(), key=lambda b: b["ts"]) if batches else None

    # ------------------------------------------------------------ updates
    def check_updates(self) -> dict:
        from . import updater

        try:
            update = updater.check()
        except Exception as exc:
            log.info("Update check failed: %s", exc)
            return {"ok": False, "current": __version__, "error": updater.friendly_error(exc)}
        return {"ok": True, "current": __version__, "available": bool(update),
                "latest": update.version if update else __version__,
                "canInstall": FROZEN and sys.platform in ("win32", "darwin"), "page": updater.RELEASES_PAGE}

    def install_update(self) -> dict:
        from . import updater

        try:
            update = updater.check()
            if not update:
                return {"ok": False, "error": f"You already have the latest version (v{__version__})."}
            updater.apply(update, self._folder)
        except Exception as exc:
            log.info("Update failed: %s", exc)
            return {"ok": False, "error": updater.friendly_error(exc)}
        if self._window:  # the update closes and restarts TidyDrop; this window must go too
            threading.Timer(2.0, self._window.destroy).start()
        return {"ok": True, "version": update.version}

    def open_releases(self) -> None:
        import webbrowser

        from . import updater

        webbrowser.open(updater.RELEASES_PAGE)

    # ------------------------------------------------------------ undo / open
    def _organizer(self):
        from .organizer import Organizer

        return Organizer(load_config(self._folder), self._journal, self._state)

    def undo_entry(self, entry_id: str) -> dict:
        try:
            return {"ok": True, "message": self._organizer().undo(entry_id)}
        except ConfigError as exc:
            return {"ok": False, "message": f"Fix rules.yaml first: {exc}"}
        except OSError as exc:
            return {"ok": False, "message": str(exc)}

    def undo_last(self) -> dict:
        return self.undo_entry(None)

    def reveal_entry(self, entry_id: str) -> None:
        for action in self._journal.actions():
            if action.get("id") == entry_id:
                for op in action.get("ops", []):
                    if op.get("dst"):
                        _reveal(Path(op["dst"]))
                        return

    def open_rules_file(self) -> None:
        open_in_system(ensure_rules_file(self._folder))

    def open_folder(self, path: str = "") -> None:
        settings, _ = self._settings()
        target = Path(path).expanduser() if path else self._roots(settings)[1]
        open_in_system(target if target.exists() else self._folder)

    def open_app_folder(self) -> None:
        open_in_system(self._folder)

    # ------------------------------------------------------------ about
    def about(self) -> dict:
        def bundled(name: str) -> str:
            # Inside the built app LICENSE/NOTICE sit next to the code (PyInstaller); from source, in the project.
            for base in (Path(getattr(sys, "_MEIPASS", "")), PROJECT_ROOT):
                path = base / name
                if path.is_file():
                    return path.read_text(encoding="utf-8", errors="replace")
            return ""
        return {
            "version": __version__, "licenseId": LICENSE_ID, "licenseName": LICENSE_NAME,
            "copyright": COPYRIGHT, "projectUrl": PROJECT_URL, "releasesUrl": RELEASES_URL,
            "licenseUrl": LICENSE_URL, "origin": ORIGIN,
            "licenseText": bundled("LICENSE"), "noticeText": bundled("NOTICE"),
        }

    def open_link(self, which: str) -> None:
        """Only the official project links can be opened from the page."""
        import webbrowser

        url = {"project": PROJECT_URL, "releases": RELEASES_URL, "license": LICENSE_URL,
               "pcbridge": PCBRIDGE_LINK}.get(which)
        if url:
            webbrowser.open(url)


def _mac_bring_to_front() -> None:
    """Make the Settings window the active, focused window, so the first click works."""
    try:
        import AppKit
        from PyObjCTools import AppHelper
    except Exception:
        return

    def activate() -> None:
        app = AppKit.NSApplication.sharedApplication()
        try:
            if hasattr(app, "activate"):  # macOS 14+: the old 'ignoring other apps' request is ignored
                app.activate()
            app.activateIgnoringOtherApps_(True)
            for win in app.windows():
                if win.isVisible():
                    win.makeKeyAndOrderFront_(None)
        except Exception:
            log.debug("Could not bring the Settings window to the front", exc_info=True)

    AppHelper.callAfter(activate)


def run_web_settings(folder: Path, tab: str | None = None) -> bool:
    """Show the window. Returns False if the system web view can't be used."""
    try:
        import webview
    except Exception as exc:
        log.info("pywebview not available: %s", exc)
        return False

    api = SettingsApi(folder)
    api._initial_tab = tab if tab in ("activity", "cleanup", "general", "ai", "about") else None
    try:
        window = webview.create_window(
            f"{APP_NAME} Settings", html=PAGE, js_api=api,
            width=920, height=640, min_size=(760, 560),
            # Windows: start in front for a moment. Not on a Mac, where a floating window
            # of an app that isn't active yet swallows clicks; it is activated instead.
            background_color="#04060b", on_top=sys.platform == "win32", text_select=False,
        )
    except Exception as exc:
        log.warning("Could not create the Settings window: %s", exc)
        return False
    api._window = window

    def release_on_top() -> None:
        time.sleep(0.8)
        try:
            window.on_top = False
        except Exception:
            pass

    if sys.platform == "win32":
        window.events.shown += lambda *a: threading.Thread(target=release_on_top, daemon=True).start()
    elif sys.platform == "darwin":
        window.events.shown += lambda *a: _mac_bring_to_front()
    try:
        webview.start(private_mode=True)
    except Exception as exc:
        log.warning("The system web view failed to start (%s) - using the classic window", exc)
        return False
    return True


# ---------------------------------------------------------------------------------------------
# The page. Offline: no external fonts, scripts or images.
# ---------------------------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="TidyDrop __VERSION__">
<meta name="tidydrop-origin" content="__ORIGIN__">
<meta name="license" content="__LICENSE_ID__">
<meta name="copyright" content="__COPYRIGHT__ (__PROJECT_URL__)">
<title>TidyDrop Settings</title>
<style>
:root{
  --bg:#04060b; --panel:#070b15; --line:rgba(185,206,245,.10); --line2:rgba(185,206,245,.14);
  --text:#e9eefb; --soft:#b8c3dc; --muted:#8693b1; --dim:#5f6b89;
  --teal:#2ed3b7; --teal-d:rgba(46,211,183,.14); --cyan:#72ceff; --amber:#f5a623; --rose:#ff5e7e;
  --ui:"SF Pro Display",-apple-system,BlinkMacSystemFont,"Segoe UI Variable Display","Segoe UI",sans-serif;
  --mono:"SF Mono","JetBrains Mono",ui-monospace,Menlo,Consolas,monospace;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:13px/1.45 var(--ui);
  -webkit-font-smoothing:antialiased;overflow:hidden;user-select:none}
svg{flex:none}
.app{display:grid;grid-template-columns:210px 1fr;height:100vh}
/* ---------- sidebar ---------- */
.side{background:linear-gradient(180deg,#0b101e 0%,#070a13 100%);border-right:1px solid var(--line);
  display:flex;flex-direction:column;padding:18px 12px 14px}
.brand{display:flex;align-items:center;gap:10px;padding:2px 8px 18px}
.mark{width:30px;height:30px;border-radius:9px;display:grid;place-items:center;
  background:linear-gradient(180deg,#121a2e,#080c17);border:1px solid var(--line2);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.10),0 0 18px rgba(46,211,183,.12)}
.brand b{font-size:15px;letter-spacing:.2px}
.ver{font:500 12px var(--mono);color:var(--muted);border:1px solid var(--line2);border-radius:6px;padding:0 6px;margin-left:auto}
.nav{display:flex;flex-direction:column;gap:4px}
.nav button{all:unset;cursor:pointer;display:flex;align-items:center;gap:10px;padding:9px 10px;border-radius:9px;
  color:var(--soft);font-size:13px;border:1px solid transparent;transition:background .15s,color .15s,border-color .15s}
.nav button:hover{background:rgba(185,206,245,.05);color:var(--text)}
.nav button.on{background:linear-gradient(180deg,rgba(46,211,183,.13),rgba(46,211,183,.05));
  border-color:rgba(46,211,183,.30);color:#fff;box-shadow:inset 0 1px 0 rgba(255,255,255,.06)}
.nav button.on svg{color:var(--teal)}
.nav .tag{margin-left:auto;font:600 12px var(--mono);color:var(--teal);background:var(--teal-d);
  border:1px solid rgba(46,211,183,.28);border-radius:999px;padding:0 7px;line-height:18px}
.nav .count{margin-left:auto;font:500 12px var(--mono);color:var(--soft);border:1px solid var(--line2);
  border-radius:999px;padding:0 7px;line-height:18px}
.safe{margin-top:auto;border:1px solid var(--line2);border-radius:12px;padding:12px;
  background:linear-gradient(180deg,rgba(17,25,45,.7),rgba(10,15,28,.8));box-shadow:inset 0 1px 0 rgba(255,255,255,.07)}
.safe .k{font:600 12px var(--mono);letter-spacing:.8px;color:var(--dim)}
.safe .t{font-weight:600;margin:4px 0 2px}
.safe .z{color:var(--teal);font-size:12px;display:flex;align-items:center;gap:6px}
/* ---------- main ---------- */
.main{display:flex;flex-direction:column;min-width:0;min-height:0;height:100vh;
  background:radial-gradient(560px 280px at 88% 0%,rgba(46,211,183,.10),transparent 70%),#070b15}
.top{display:flex;align-items:center;gap:10px;padding:14px 22px;border-bottom:1px solid var(--line)}
.status{display:flex;align-items:center;gap:8px;font:600 12px var(--mono);letter-spacing:.6px;
  padding:6px 12px;border-radius:999px;border:1px solid var(--line2);background:rgba(10,15,28,.7)}
.dot{width:8px;height:8px;border-radius:50%;background:var(--teal);box-shadow:0 0 0 0 rgba(46,211,183,.6);
  animation:pulse 2s infinite}
.status.amber{color:var(--amber);border-color:rgba(245,166,35,.35)} .status.amber .dot{background:var(--amber);animation:none}
.status.rose{color:var(--rose);border-color:rgba(255,94,126,.35)} .status.rose .dot{background:var(--rose);animation:none}
.status.teal{color:var(--teal);border-color:rgba(46,211,183,.32)}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(46,211,183,.55)}70%{box-shadow:0 0 0 8px rgba(46,211,183,0)}100%{box-shadow:0 0 0 0 rgba(46,211,183,0)}}
.grow{flex:1}
.btn{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:7px;padding:7px 12px;border-radius:9px;
  font-size:13px;color:var(--soft);border:1px solid var(--line2);
  background:linear-gradient(180deg,rgba(23,32,55,.85),rgba(12,18,32,.9));box-shadow:inset 0 1px 0 rgba(255,255,255,.08);
  transition:color .15s,border-color .15s,filter .15s}
.btn:hover{color:#fff;border-color:rgba(185,206,245,.26)}
.btn:active{filter:brightness(.9)}
.btn.primary{color:#04110e;font-weight:600;border-color:rgba(46,211,183,.6);
  background:linear-gradient(180deg,#45e6c9,#22b79d);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 6px 18px rgba(46,211,183,.18)}
.btn.primary:hover{color:#000}
.btn.primary.idle{color:var(--soft);font-weight:500;border-color:var(--line2);
  background:linear-gradient(180deg,rgba(23,32,55,.85),rgba(12,18,32,.9));box-shadow:inset 0 1px 0 rgba(255,255,255,.08)}
.btn.small{padding:5px 10px;font-size:12px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:-4px 0 10px}
.chips:empty{display:none}
.chip{font:12px var(--mono);padding:4px 9px;border-radius:999px;border:1px solid var(--line);background:transparent;color:var(--muted);cursor:pointer}
.chip:hover{color:var(--text);border-color:var(--teal)}
.chip.on{color:var(--teal);border-color:var(--teal)}
.btn[disabled]{opacity:.45;pointer-events:none}
.content{flex:1;min-height:0;overflow:auto;padding:20px 22px 28px}
.side{height:100vh;min-height:0;overflow:auto}
.content::-webkit-scrollbar{width:10px}.content::-webkit-scrollbar-thumb{background:rgba(185,206,245,.12);border-radius:10px;border:3px solid transparent;background-clip:padding-box}
.page{display:none;animation:fade .2s ease}.page.on{display:block}
@keyframes fade{from{opacity:0;transform:translateY(3px)}to{opacity:1;transform:none}}
h1{font-size:19px;margin:0;letter-spacing:.1px}
.sub{color:var(--muted);margin:4px 0 0}
.head{display:flex;align-items:flex-end;gap:10px;margin-bottom:16px}
/* ---------- cards ---------- */
.card{position:relative;border-radius:14px;border:1px solid var(--line2);padding:16px 18px;margin-bottom:14px;
  background:linear-gradient(180deg,rgba(17,25,45,.88) 0%,rgba(10,15,28,.94) 100%);box-shadow:inset 0 1px 0 rgba(255,255,255,.11)}
.card::after{content:"";position:absolute;left:18px;right:18px;top:-1px;height:1.5px;border-radius:2px;
  background:linear-gradient(90deg,transparent,#2ed3b7,transparent);opacity:.75}
.card h2{font-size:13px;margin:0 0 2px;letter-spacing:.2px}
.card .hint{color:var(--muted);font-size:12px;margin:0 0 12px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.grid2 .card{margin-bottom:0}
@media (max-width:860px){.grid2{grid-template-columns:1fr}}
.field{display:grid;grid-template-columns:150px 1fr auto;align-items:center;gap:10px;margin:10px 0}
.field label{color:var(--soft)}
.input{all:unset;box-sizing:border-box;width:100%;font:12.5px var(--mono);color:var(--text);padding:8px 11px;border-radius:9px;
  background:#060a14;border:1px solid var(--line2);box-shadow:inset 0 1px 2px rgba(0,0,0,.4);user-select:text;transition:border-color .15s}
.input:focus{border-color:rgba(46,211,183,.55);box-shadow:0 0 0 3px rgba(46,211,183,.12)}
.input::placeholder{color:var(--dim)}
.input.num{width:76px;text-align:center}
select.input{appearance:none;cursor:pointer;padding-right:30px;
  background:#060a14 url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%238693b1' stroke-width='1.75' stroke-linecap='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E") no-repeat right 10px center}
select.input option{background:#0b101e;color:var(--text)}
.row{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}
.row .txt{flex:1;min-width:0}
.row .txt div{color:var(--text)}
.row .txt small{display:block;color:var(--muted);font-size:12px;margin-top:1px;overflow-wrap:anywhere}
.inline{display:flex;align-items:center;gap:8px;color:var(--soft)}
/* switch */
.sw{all:unset;cursor:pointer;position:relative;width:38px;height:22px;border-radius:999px;flex:none;
  background:#141c30;border:1px solid var(--line2);transition:background .2s,border-color .2s}
.sw::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:#7f8aa6;
  box-shadow:0 1px 3px rgba(0,0,0,.5);transition:transform .22s cubic-bezier(.3,.7,.2,1),background .2s}
.sw[aria-checked="true"]{background:linear-gradient(180deg,#2ed3b7,#1fa892);border-color:rgba(46,211,183,.7)}
.sw[aria-checked="true"]::after{transform:translateX(16px);background:#fff}
.sw.amber[aria-checked="true"]{background:linear-gradient(180deg,#f5a623,#c98510);border-color:rgba(245,166,35,.7)}
.sw[disabled]{opacity:.4;pointer-events:none}
.banner{display:flex;align-items:center;gap:10px;margin-top:12px;padding:10px 12px;border-radius:10px;
  background:rgba(46,211,183,.06);border:1px solid rgba(46,211,183,.22);font:12.5px var(--mono);overflow:hidden}
.banner .k{color:var(--teal);font-weight:600;letter-spacing:.6px;flex:none}
.banner .from{color:var(--dim);text-decoration:line-through;flex:none}
.banner .to{color:#fff;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.arrow{color:var(--teal);flex:none}
.pill{display:inline-flex;align-items:center;gap:6px;font:600 12px var(--mono);letter-spacing:.6px;border-radius:999px;padding:3px 10px}
.pill.teal{color:var(--teal);background:var(--teal-d);border:1px solid rgba(46,211,183,.32)}
.mono{font-family:var(--mono)}
.callout{display:flex;gap:10px;padding:12px 14px;border-radius:10px;margin-top:12px;font-size:12.5px;line-height:1.5}
.callout.warn{background:rgba(245,166,35,.07);border:1px solid rgba(245,166,35,.28);color:#f7d49a}
.callout.err{background:rgba(255,94,126,.07);border:1px solid rgba(255,94,126,.28);color:#ffc0cd}
.callout code{font:12px var(--mono);color:#fff;background:rgba(255,255,255,.06);padding:1px 6px;border-radius:5px}
/* ---------- activity ---------- */
.list{display:flex;flex-direction:column;gap:8px}
.item{display:flex;align-items:center;gap:14px;padding:12px 14px;border-radius:12px;border:1px solid var(--line2);
  background:linear-gradient(180deg,rgba(15,22,40,.85),rgba(9,13,25,.92));box-shadow:inset 0 1px 0 rgba(255,255,255,.07);
  transition:border-color .15s}
.item:hover{border-color:rgba(185,206,245,.24)}
.item .body{flex:1;min-width:0}
.names{display:flex;align-items:center;gap:8px;min-width:0}
.names .old{font:12.5px var(--mono);color:var(--dim);text-decoration:line-through;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:42%}
.names .new{font-weight:600;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta{display:flex;align-items:center;gap:12px;margin-top:5px;font:12px var(--mono);color:var(--muted);flex-wrap:wrap}
.meta .path{color:var(--cyan)}
.badge{letter-spacing:.5px;color:var(--soft);text-transform:uppercase}
.badge.dup{color:var(--amber)} .badge.exp{color:var(--rose)} .badge.zip{color:var(--teal)}
.item.undone{opacity:.5}
.item .acts{display:flex;gap:6px}
.empty{text-align:center;padding:46px 20px}
.empty .ic{width:54px;height:54px;margin:0 auto 14px;border-radius:14px;display:grid;place-items:center;
  border:1px solid var(--line2);background:linear-gradient(180deg,#121a2e,#080c17);color:var(--teal)}
.empty h3{margin:0 0 6px;font-size:15px}
.empty p{color:var(--muted);margin:0 auto;max-width:420px}
/* ---------- AI ---------- */
.ai-head{display:flex;align-items:center;gap:14px}
.ai-head .ic{width:42px;height:42px;border-radius:12px;display:grid;place-items:center;color:var(--teal);
  border:1px solid rgba(46,211,183,.3);background:radial-gradient(circle at 50% 30%,rgba(46,211,183,.18),rgba(8,12,23,.9))}
.ai-head .small{font:12px var(--mono);color:var(--muted);letter-spacing:.5px;margin-top:6px}
.result{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:12px;margin-top:12px}
.result .box{border-radius:10px;border:1px solid var(--line2);background:#060a14;padding:10px 12px;min-width:0}
.result .box .k{font:600 12px var(--mono);color:var(--dim);letter-spacing:.6px}
.result .box .v{font:12.5px var(--mono);margin-top:4px;overflow-wrap:anywhere}
.result .box.after{border-color:rgba(46,211,183,.35)} .result .box.after .v{color:#fff;font-weight:600}
.timing{font:12px var(--mono);color:var(--muted);margin-top:8px}
.loading{display:inline-flex;gap:4px;align-items:center}
.loading i{width:6px;height:6px;border-radius:50%;background:var(--teal);animation:blink 1s infinite}
.loading i:nth-child(2){animation-delay:.15s}.loading i:nth-child(3){animation-delay:.3s}
@keyframes blink{0%,100%{opacity:.25}50%{opacity:1}}
/* ---------- clean up ---------- */
.bar-track{height:6px;border-radius:6px;background:#0a1020;border:1px solid var(--line);margin-top:12px;overflow:hidden}
.bar-fill{height:100%;width:0;background:linear-gradient(90deg,#2ed3b7,#72ceff);transition:width .25s ease}
.stats{display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 12px}
.stat{display:inline-flex;align-items:center;gap:8px;padding:5px 11px;border-radius:999px;border:1px solid var(--line2);
  background:#0a1020;font-size:12px;color:var(--soft)}
.stat b{font:600 12px var(--mono);color:#fff}
.stat.teal{border-color:rgba(46,211,183,.35)} .stat.teal b{color:var(--teal)}
.stat.amber{border-color:rgba(245,166,35,.35)} .stat.amber b{color:var(--amber)}
.stat.cyan b{color:var(--cyan)}
.cu-tools{display:flex;align-items:center;gap:10px;margin:4px 0 10px}
.cu-list{display:flex;flex-direction:column;gap:6px;max-height:420px;overflow-y:auto;overflow-x:hidden;padding-right:4px}
.cu-list::-webkit-scrollbar,.content::-webkit-scrollbar{width:10px;background:transparent}
.cu-list::-webkit-scrollbar-thumb{background:rgba(185,206,245,.14);border-radius:10px;border:3px solid transparent;background-clip:padding-box}
.cu-row{display:grid;grid-template-columns:22px minmax(0,1fr) auto;align-items:center;gap:12px;padding:9px 12px;border-radius:10px;
  border:1px solid var(--line);background:rgba(9,13,25,.7)}
.cu-row.off{opacity:.45}
.cu-row input{width:16px;height:16px;accent-color:#2ed3b7;cursor:pointer;margin:0}
.cu-row .names{min-width:0}
.cu-row .meta{margin-top:3px}
.cu-done{display:flex;align-items:center;gap:14px}
.cu-done .big{font-size:15px;font-weight:600}
/* ---------- toast ---------- */
.toast{position:fixed;right:20px;bottom:20px;display:flex;align-items:center;gap:8px;padding:10px 14px;border-radius:10px;
  font-size:13px;background:#0b1424;border:1px solid rgba(46,211,183,.45);color:#d9fff7;box-shadow:0 10px 30px rgba(0,0,0,.45);
  transform:translateY(14px);opacity:0;pointer-events:none;transition:all .22s ease;max-width:520px}
.toast.show{transform:none;opacity:1}
.toast.err{border-color:rgba(255,94,126,.5);color:#ffd3dc}
.toast svg{color:var(--teal)} .toast.err svg{color:var(--rose)}
</style></head>
<body>
<svg width="0" height="0" style="position:absolute">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2ed3b7"/><stop offset="1" stop-color="#72ceff"/></linearGradient>
  </defs>
  <symbol id="i-mark" viewBox="0 0 24 24"><path d="M3.5 8.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" fill="none" stroke="url(#g)" stroke-width="1.75" stroke-linejoin="round"/><path d="M12 10.5v5m-2.3-2.2L12 15.6l2.3-2.3" fill="none" stroke="url(#g)" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="i-list" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M8 6h12M8 12h12M8 18h12"/><circle cx="4" cy="6" r=".9"/><circle cx="4" cy="12" r=".9"/><circle cx="4" cy="18" r=".9"/></symbol>
  <symbol id="i-sliders" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/></symbol>
  <symbol id="i-chip" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="6" width="12" height="12" rx="2.5"/><path d="M9.5 3v3M14.5 3v3M9.5 18v3M14.5 18v3M3 9.5h3M3 14.5h3M18 9.5h3M18 14.5h3"/><path d="m10 14 1.2-4h1.6L14 14m-3.4-1.3h2.8"/></symbol>
  <symbol id="i-file" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h4" stroke-linecap="round"/></symbol>
  <symbol id="i-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></symbol>
  <symbol id="i-alert" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5v.01"/></symbol>
  <symbol id="i-refresh" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 0 0-14.6-4.5M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5M20 20v-4h-4"/></symbol>
  <symbol id="i-undo" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/></symbol>
  <symbol id="i-reveal" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v1"/><path d="M3.5 8v9a2 2 0 0 0 2 2h6"/><path d="M15 15h6m0 0-2.5-2.5M21 15l-2.5 2.5"/></symbol>
  <symbol id="i-shield" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><path d="M12 3 5 6v5.5c0 4.3 3 7.7 7 9.5 4-1.8 7-5.2 7-9.5V6z"/><path d="m9 12 2.2 2.2L15.5 10" stroke-linecap="round"/></symbol>
  <symbol id="i-folder" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><path d="M3.5 7.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/></symbol>
  <symbol id="i-sparkle" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><path d="M12 3.5 13.9 9 19.5 11 13.9 13 12 18.5 10.1 13 4.5 11 10.1 9z"/><path d="M18.5 3v3M17 4.5h3M5.5 17v3M4 18.5h3" stroke-linecap="round"/></symbol>
  <symbol id="i-info" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5v.01"/></symbol>
  <symbol id="i-link" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4h6v6M20 4l-8.5 8.5M18 14v4.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"/></symbol>
  <symbol id="i-play" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><path d="M8 5.5v13l10-6.5z"/></symbol>
</svg>

<div class="app">
  <aside class="side">
    <div class="brand">
      <div class="mark"><svg width="18" height="18"><use href="#i-mark"/></svg></div>
      <b>TidyDrop</b><span class="ver" id="ver">v1.0.0</span>
    </div>
    <nav class="nav">
      <button data-tab="activity" class="on"><svg width="17" height="17"><use href="#i-list"/></svg>Activity log<span class="count" id="count">0</span></button>
      <button data-tab="cleanup"><svg width="17" height="17"><use href="#i-sparkle"/></svg>Clean up</button>
      <button data-tab="general"><svg width="17" height="17"><use href="#i-sliders"/></svg>General</button>
      <button data-tab="ai"><svg width="17" height="17"><use href="#i-chip"/></svg>AI renaming<span class="tag">LOCAL</span></button>
      <button data-tab="about"><svg width="17" height="17"><use href="#i-info"/></svg>About</button>
    </nav>
    <div class="safe">
      <div class="k">SAFETY GUARANTEE</div>
      <div class="t">Trash-Only + Full Undo</div>
      <div class="z"><svg width="14" height="14"><use href="#i-shield"/></svg>Zero Cloud Uploads</div>
    </div>
  </aside>

  <main class="main">
    <div class="top">
      <div class="status teal" id="status"><span class="dot"></span><span id="statusText">WATCHING ~/Downloads</span></div>
      <div class="grow"></div>
      <button class="btn" id="rulesBtn"><svg width="15" height="15"><use href="#i-file"/></svg>Open rules.yaml</button>
      <button class="btn primary idle" id="saveBtn"><svg width="15" height="15"><use href="#i-check"/></svg>Save Changes</button>
    </div>

    <div class="content">
      <!-- ================= Activity ================= -->
      <section class="page on" id="p-activity">
        <div class="head">
          <div><h1>Activity log</h1><p class="sub">Every file TidyDrop sorted, renamed, unzipped or cleaned up. Undo puts it back.</p></div>
          <div class="grow"></div>
          <button class="btn small" id="refreshBtn"><svg width="14" height="14"><use href="#i-refresh"/></svg>Refresh</button>
          <button class="btn small" id="undoLastBtn"><svg width="14" height="14"><use href="#i-undo"/></svg>Undo Last</button>
        </div>
        <div class="list" id="list"></div>
      </section>

      <!-- ================= Clean up ================= -->
      <section class="page" id="p-cleanup">
        <div class="head"><div><h1>Clean up my Downloads</h1>
          <p class="sub">Sort the files that were already there before TidyDrop. You see a preview first: nothing moves until you click Clean up.</p></div></div>
        <div class="card">
          <div class="ai-head">
            <div class="ic"><svg width="22" height="22"><use href="#i-sparkle"/></svg></div>
            <div style="flex:1"><h2 style="font-size:15px">Scan <span class="mono" id="cuFolder" style="color:var(--cyan)">~/Downloads</span></h2>
              <div class="small">PREVIEW FIRST · TRASH-ONLY · UNDO THE WHOLE CLEANUP</div></div>
            <button class="btn primary" id="cuScan"><svg width="15" height="15"><use href="#i-sparkle"/></svg>Scan Downloads</button>
          </div>
          <div id="cuUndoBox"></div>
        </div>
        <div class="card" id="cuBusy" style="display:none">
          <div style="display:flex;align-items:center;gap:10px"><span class="loading"><i></i><i></i><i></i></span>
            <span id="cuBusyText" style="color:var(--soft)">Scanning...</span><span class="grow"></span>
            <span class="mono" id="cuBusyCount" style="color:var(--muted);font-size:12px"></span></div>
          <div class="bar-track"><div class="bar-fill" id="cuBar"></div></div>
        </div>
        <div id="cuOut"></div>
      </section>

      <!-- ================= General ================= -->
      <section class="page" id="p-general">
        <div class="head"><div><h1>General</h1><p class="sub">Where TidyDrop looks, how it names files and what it cleans up.</p></div></div>

        <div class="card">
          <h2>Folders &amp; Smart Naming</h2>
          <p class="hint">Leave a folder empty to use your Downloads folder.</p>
          <div class="field"><label for="watch_folder">Folder to watch</label>
            <input class="input" id="watch_folder" spellcheck="false" placeholder="~/Downloads">
            <button class="btn small" data-browse="watch_folder"><svg width="14" height="14"><use href="#i-folder"/></svg>Browse...</button></div>
          <div class="field"><label for="organize_into">Sort into</label>
            <input class="input" id="organize_into" spellcheck="false" placeholder="Sub-folders of the watched folder">
            <button class="btn small" data-browse="organize_into"><svg width="14" height="14"><use href="#i-folder"/></svg>Browse...</button></div>
          <div class="row" style="border-top:1px solid var(--line);margin-top:6px">
            <div class="txt"><div>Rename files</div><small>Clean, dated names. Installers, code and fonts keep their names.</small></div>
            <button class="sw" role="switch" data-key="rename" aria-checked="true"></button>
          </div>
          <div class="field"><label for="name_template">Name template</label>
            <input class="input" id="name_template" spellcheck="false" placeholder="{date} {title} {extra}"><span></span></div>
          <div class="field"><label for="date_format">Date format</label>
            <input class="input" id="date_format" spellcheck="false" placeholder="%Y-%m-%d" style="max-width:180px"><span></span></div>
          <p class="hint" style="margin:0">Fields: <span class="mono">{date} {title} {extra} {source} {original} {category}</span></p>
          <div class="banner"><span class="k">LIVE PREVIEW</span><span class="from">scan0001.pdf</span>
            <svg class="arrow" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg>
            <span class="to" id="preview">2026-11-20 Adobe Creative Cloud Invoice.pdf</span></div>
        </div>

        <div class="grid2">
          <div class="card">
            <h2>Archives &amp; Hygiene</h2>
            <p class="hint">Everything removed goes to the <span class="trash">Trash</span>. Nothing is deleted for good.</p>
            <div class="row"><div class="txt"><div>Auto-unzip .zip / .tar</div><small>Safely, into Archives</small></div>
              <button class="sw" role="switch" data-key="auto_extract"></button></div>
            <div class="row"><div class="txt"><div>Move zip to <span class="trash">Trash</span> after extract</div></div>
              <button class="sw" role="switch" data-key="trash_archive_after_extract"></button></div>
            <div class="row"><div class="txt"><div>Delete installers after</div><small>.exe .msi .dmg .pkg. 0 keeps them.</small></div>
              <div class="inline"><input class="input num" id="installer_expire_days" inputmode="numeric">days</div></div>
            <div class="row"><div class="txt"><div>Duplicates</div></div>
              <select class="input" id="duplicates" style="flex:none;width:236px;white-space:nowrap">
                <option value="trash">Move exact copies to Trash</option><option value="keep">Keep copies</option></select></div>
            <div class="row"><div class="txt"><div>Wait after download finishes</div></div>
              <div class="inline"><input class="input num" id="settle_seconds" inputmode="numeric">seconds</div></div>
          </div>
          <div class="card">
            <h2>System Behavior</h2>
            <p class="hint">How TidyDrop behaves on this computer.</p>
            <div class="row"><div class="txt"><div>Show notifications</div><small>A pop-up for every file it handles</small></div>
              <button class="sw" role="switch" data-key="notifications"></button></div>
            <div class="row"><div class="txt"><div>Weekly summary</div><small>Once a week: how many files were sorted and how much was cleared. Counted on this computer only</small></div>
              <button class="sw" role="switch" data-key="weekly_summary"></button></div>
            <div class="row"><div class="txt"><div>Sort missed downloads on launch</div><small>Files that arrived while it was closed</small></div>
              <button class="sw" role="switch" data-key="process_missed_on_start"></button></div>
            <div class="row"><div class="txt"><div>Preview mode (dry run)</div><small>Only log what would happen</small></div>
              <button class="sw amber" role="switch" data-key="dry_run"></button></div>
            <div class="row"><div class="txt"><div>Start automatically at login</div><small id="loginNote">Runs quietly in the background</small></div>
              <button class="sw" role="switch" data-key="start_at_login" id="loginSw"></button></div>
            <div class="row"><div class="txt"><div>Install updates automatically</div><small>New versions from GitHub, checked at launch and every 6 hours</small></div>
              <button class="sw" role="switch" data-key="auto_update"></button></div>
            <div class="row"><div class="txt"><div>Version <span class="mono" id="curVer">1.0.0</span></div>
              <small id="updNote">Updates are verified with SHA-256 before installing</small></div>
              <button class="btn small" id="updBtn"><svg width="14" height="14"><use href="#i-refresh"/></svg><span id="updText">Check for updates</span></button></div>
          </div>
        </div>
      </section>

      <!-- ================= About ================= -->
      <section class="page" id="p-about">
        <div class="head"><div><h1>About TidyDrop</h1><p class="sub">Who makes it, how it is licensed, and where to get it.</p></div></div>
        <div class="card">
          <div class="ai-head">
            <div class="ic"><svg width="22" height="22"><use href="#i-mark"/></svg></div>
            <div style="flex:1"><h2 style="font-size:15px">TidyDrop <span class="mono" id="abVer" style="color:var(--muted)">1.1.1</span></h2>
              <div class="small" id="abCopy">COPYRIGHT</div></div>
            <button class="btn" data-link="project"><svg width="14" height="14"><use href="#i-link"/></svg>Official project page</button>
          </div>
        </div>
        <div class="callout warn" style="margin:0 0 14px">
          <svg width="18" height="18"><use href="#i-alert"/></svg>
          <div><b>TidyDrop is free.</b> If you paid for it, you were charged for something that is free.
            The only official download is <a href="#" data-link="releases" class="mono" style="color:#fff">github.com/Appx-ae/tidydrop/releases</a>.</div>
        </div>
        <div class="card">
          <h2>License</h2>
          <p class="hint" id="abLicName">PolyForm Noncommercial License 1.0.0</p>
          <div class="row" style="border-top:0;padding-top:0"><div class="txt">
            <div>Free for personal and other noncommercial use</div>
            <small>Selling it, selling access to it, or using it in a business needs written permission from the copyright holder.
              Every copy must keep the LICENSE and NOTICE files.</small></div>
            <button class="btn small" data-link="license"><svg width="14" height="14"><use href="#i-link"/></svg>License online</button></div>
          <div class="row"><div class="txt"><div>Full text</div><small>The copies bundled with this app.</small></div>
            <button class="btn small" id="abShowNotice">NOTICE</button><button class="btn small" id="abShowLicense">LICENSE</button></div>
          <pre id="abText" class="mono" style="display:none;white-space:pre-wrap;font-size:12px;line-height:1.55;color:var(--soft);background:#060a14;border:1px solid var(--line2);border-radius:10px;padding:12px 14px;max-height:300px;overflow:auto;margin:10px 0 0;user-select:text"></pre>
          <p class="hint mono" style="margin:12px 0 0" id="abOrigin">build origin</p>
        </div>
      </section>

      <!-- ================= AI ================= -->
      <section class="page" id="p-ai">
        <div class="head"><div><h1>AI renaming</h1><p class="sub">A local model reads documents and looks at pictures and videos to give them clear names.</p></div></div>
        <div class="card">
          <div class="ai-head">
            <div class="ic"><svg width="22" height="22"><use href="#i-chip"/></svg></div>
            <div style="flex:1"><h2 style="font-size:15px">Local Ollama renaming</h2>
              <div class="small">ZERO CLOUD · FILES NEVER LEAVE YOUR DEVICE</div></div>
            <span class="pill teal"><svg width="13" height="13"><use href="#i-shield"/></svg>100% ON-DEVICE</span>
          </div>
        </div>
        <div class="card">
          <div class="row" style="padding-top:0"><div class="txt"><div>Use AI to name documents</div>
            <small>PDF, Word, PowerPoint and text files. Falls back to normal naming if Ollama is off.</small></div>
            <button class="sw" role="switch" data-key="ai.enabled"></button></div>
          <div class="row"><div class="txt"><div>Pictures and videos too</div>
            <small>Photos, screenshots and videos with names like IMG_4821 or Screenshot 2026-11-20. Names you chose yourself are kept. Needs a model that can see images, such as gemma3; videos also need ffmpeg.</small></div>
            <button class="sw" role="switch" data-key="ai.pictures_and_videos"></button></div>
          <div class="field"><label for="ai_url">Ollama address</label><input class="input" id="ai_url" spellcheck="false"><span></span></div>
          <div class="field"><label for="ai_model">Model</label>
            <input class="input" id="ai_model" spellcheck="false">
            <button class="btn small" id="findModels"><svg width="14" height="14"><use href="#i-refresh"/></svg>Find models</button></div>
          <div class="chips" id="modelChips"></div>
          <div class="field"><label for="ai_timeout">Time limit</label>
            <div class="inline"><input class="input num" id="ai_timeout" inputmode="numeric">seconds <span style="color:var(--dim)">(the first request loads the model)</span></div><span></span></div>
          <div style="display:flex;align-items:center;gap:12px;margin-top:6px">
            <button class="btn" id="testAi"><svg width="14" height="14"><use href="#i-play"/></svg>Test on scan0001.pdf</button>
            <span id="aiBusy" style="display:none" class="loading"><i></i><i></i><i></i><span style="color:var(--muted);font-size:12px;margin-left:6px">Asking the model</span></span>
          </div>
          <div id="aiOut"></div>
        </div>
        <div class="card" id="pcbCard" style="display:none">
          <div class="row" style="padding-top:0"><div class="txt"><div>Use my PC for AI (PC Bridge)</div>
            <small id="pcbStatus">Checking your PC...</small></div>
            <button class="sw" role="switch" data-key="ai.use_pc_bridge"></button></div>
          <div class="field"><label for="ai_pc_model">Model on the PC</label>
            <input class="input" id="ai_pc_model" spellcheck="false">
            <button class="btn small" id="findPcModels"><svg width="14" height="14"><use href="#i-refresh"/></svg>Find models</button></div>
          <div class="chips" id="pcModelChips"></div>
          <div class="row"><div class="txt"><div>When the PC is off, use this computer's AI right away</div>
            <small>Off: downloads are sorted with normal names straight away and get their AI names as soon as the PC is on. Your PC is never woken up just to rename a file.</small></div>
            <button class="sw" role="switch" data-key="ai.mac_fallback"></button></div>
        </div>
        <div class="card" id="pcbTip" style="display:none">
          <div class="row" style="padding:0;border:0"><div class="txt"><div>Slow computer, or AI too heavy for it?</div>
            <small>If you also have a Windows PC with an NVIDIA graphics card, the free PC Bridge runs TidyDrop's AI there, so this computer does no AI work at all.</small></div>
            <button class="btn small" id="getPcb">Get PC Bridge</button></div>
        </div>
      </section>
    </div>
  </main>
</div>
<div class="toast" id="toast"><svg width="16" height="16"><use href="#i-check"/></svg><span id="toastText">Saved</span></div>

<script>
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let S = null, saved = "", busy = false;

function ready(){ return new Promise(r => { if (window.pywebview && window.pywebview.api) r(); else window.addEventListener("pywebviewready", () => r(), {once:true}); }); }
async function api(name, ...args){ await ready(); return window.pywebview.api[name](...args); }

/* ---------- tabs ---------- */
$$(".nav button").forEach(b => b.onclick = () => show(b.dataset.tab));
function show(tab){
  $$(".nav button").forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  $$(".page").forEach(p => p.classList.toggle("on", p.id === "p-" + tab));
  try { localStorage.setItem("tab", tab); } catch(e) {}
}

/* ---------- toast ---------- */
let toastTimer;
function toast(text, err){
  const t = $("#toast"); $("#toastText").textContent = text;
  t.querySelector("use").setAttribute("href", err ? "#i-alert" : "#i-check");
  t.classList.toggle("err", !!err); t.classList.add("show");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove("show"), err ? 6000 : 2600);
}

/* ---------- form <-> settings ---------- */
function swGet(key){ const el = $(`.sw[data-key="${key}"]`); return el && el.getAttribute("aria-checked") === "true"; }
function swSet(key, v){ const el = $(`.sw[data-key="${key}"]`); if (el) el.setAttribute("aria-checked", v ? "true" : "false"); }
$$(".sw").forEach(el => el.onclick = () => { el.setAttribute("aria-checked", el.getAttribute("aria-checked") !== "true"); changed(); });

function fill(st){
  const s = st.settings;
  for (const k of ["watch_folder","organize_into","name_template","date_format","installer_expire_days","settle_seconds","duplicates"]) $("#"+k).value = s[k] ?? "";
  for (const k of ["rename","auto_extract","trash_archive_after_extract","notifications","process_missed_on_start","dry_run","auto_update"]) swSet(k, s[k]);
  swSet("weekly_summary", s.weekly_summary !== false);
  $("#curVer").textContent = st.version;
  swSet("ai.use_pc_bridge", s.ai.use_pc_bridge !== false); swSet("ai.mac_fallback", !!s.ai.mac_fallback); $("#ai_pc_model").value = s.ai.pc_model || "gemma3:12b";
  swSet("ai.enabled", s.ai.enabled); swSet("ai.pictures_and_videos", s.ai.pictures_and_videos !== false); $("#ai_url").value = s.ai.url; $("#ai_model").value = s.ai.model; $("#ai_timeout").value = s.ai.timeout_seconds;
  swSet("start_at_login", st.autostartEnabled);
  if (!st.autostartSupported){ $("#loginSw").setAttribute("disabled",""); $("#loginNote").textContent = "Not available on this system"; }
  $("#watch_folder").placeholder = st.defaultDownloads;
  $$(".trash").forEach(e => e.textContent = st.trashName);
  $("#duplicates").options[0].textContent = "Move exact copies to " + st.trashName;
}
function collect(){
  const n = id => parseInt($("#"+id).value, 10);
  return {
    watch_folder: $("#watch_folder").value, organize_into: $("#organize_into").value,
    rename: swGet("rename"), name_template: $("#name_template").value, date_format: $("#date_format").value,
    auto_extract: swGet("auto_extract"), trash_archive_after_extract: swGet("trash_archive_after_extract"),
    installer_expire_days: n("installer_expire_days"), duplicates: $("#duplicates").value, settle_seconds: n("settle_seconds"),
    notifications: swGet("notifications"), weekly_summary: swGet("weekly_summary"), process_missed_on_start: swGet("process_missed_on_start"), dry_run: swGet("dry_run"),
    auto_update: swGet("auto_update"),
    start_at_login: swGet("start_at_login"),
    ai: { enabled: swGet("ai.enabled"), pictures_and_videos: swGet("ai.pictures_and_videos"),
          use_pc_bridge: swGet("ai.use_pc_bridge"), mac_fallback: swGet("ai.mac_fallback"), pc_model: $("#ai_pc_model").value, url: $("#ai_url").value, model: $("#ai_model").value, timeout_seconds: n("ai_timeout") }
  };
}
const snapshot = () => JSON.stringify(collect());
function changed(){
  $("#saveBtn").classList.toggle("idle", snapshot() === saved);
  status(); schedulePreview();
}
$$(".input").forEach(el => el.addEventListener("input", changed));
$("#duplicates").addEventListener("change", changed);

/* ---------- status pill ---------- */
function status(){
  const el = $("#status"), txt = $("#statusText");
  el.classList.remove("teal","amber","rose");
  if (!S) return;
  if (!S.running){ el.classList.add("rose"); txt.textContent = "NOT RUNNING"; el.title = "Open TidyDrop from the Start menu / Applications to start sorting"; }
  else if (swGet("dry_run")){ el.classList.add("amber"); txt.textContent = "PREVIEW MODE (DRY RUN)"; el.title = "Files are not moved, only logged"; }
  else { el.classList.add("teal"); txt.textContent = "WATCHING " + S.watchDisplay; el.title = ""; }
}

/* ---------- live preview ---------- */
let pvTimer;
function schedulePreview(){ clearTimeout(pvTimer); pvTimer = setTimeout(preview, 120); }
async function preview(){
  const r = await api("preview_name", $("#name_template").value, $("#date_format").value, swGet("rename"));
  $("#preview").textContent = r.name; $("#preview").style.color = r.ok ? "" : "var(--rose)";
}

/* ---------- activity ---------- */
function ago(ts){
  const s = Math.max(0, Date.now()/1000 - ts);
  if (s < 60) return "just now"; if (s < 3600) return Math.floor(s/60) + " min ago";
  if (s < 86400) return Math.floor(s/3600) + " h ago";
  return new Date(ts*1000).toLocaleDateString(undefined, {day:"numeric", month:"short", year:"numeric"});
}
const BADGE = {moved:["sorted",""], unzipped:["safe unzip","zip"], duplicate:["duplicate","dup"], expired:["expired","exp"]};
function renderActivity(items){
  $("#count").textContent = items.filter(i => !i.undone).length;
  const list = $("#list");
  if (!items.length){
    list.innerHTML = `<div class="card empty"><div class="ic"><svg width="26" height="26"><use href="#i-mark"/></svg></div>
      <h3>Nothing organized yet</h3><p>Download any file and TidyDrop will rename it and sort it into the right folder. It shows up here, with Undo.</p></div>`;
    return;
  }
  list.innerHTML = items.map(i => {
    const [label, cls] = BADGE[i.kind] || [i.kind, ""];
    return `<div class="item ${i.undone ? "undone" : ""}" data-id="${esc(i.id)}">
      <div class="body">
        <div class="names"><span class="old" title="${esc(i.file)}">${esc(i.file)}</span>
          <svg class="arrow" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg>
          <span class="new" title="${esc(i.newName)}">${esc(i.newName)}</span></div>
        <div class="meta">${i.folder ? `<span class="path">${esc(i.folder)}</span>` : ""}
          <span class="badge ${cls}">${esc(label)}</span>
          ${i.rule && !["Duplicate","Unzipped","Expired"].includes(i.rule) ? `<span>${esc(i.rule.replace("Category: ", ""))}</span>` : ""}
          <span title="${esc(new Date(i.ts*1000).toLocaleString())}">${ago(i.ts)}</span>
          ${i.undone ? `<span style="color:var(--amber)">UNDONE</span>` : ""}</div>
      </div>
      <div class="acts">
        ${i.canReveal && !i.undone ? `<button class="btn small" data-reveal="${esc(i.id)}"><svg width="14" height="14"><use href="#i-reveal"/></svg>Reveal</button>` : ""}
        ${i.canUndo ? `<button class="btn small" data-undo="${esc(i.id)}"><svg width="14" height="14"><use href="#i-undo"/></svg>Undo</button>` : ""}
      </div></div>`;
  }).join("");
  $$("[data-undo]").forEach(b => b.onclick = () => undo(b.dataset.undo, b));
  $$("[data-reveal]").forEach(b => b.onclick = () => api("reveal_entry", b.dataset.reveal));
}
async function refreshActivity(){ renderActivity(await api("get_activity")); }
async function undo(id, btn){
  if (btn) btn.setAttribute("disabled", "");
  const r = id ? await api("undo_entry", id) : await api("undo_last");
  toast(r.message, !r.ok); await refreshActivity();
}
$("#refreshBtn").onclick = async () => { await refreshActivity(); S.running = (await api("get_state")).running; status(); };
$("#undoLastBtn").onclick = () => undo(null);

/* ---------- buttons ---------- */
$("#rulesBtn").onclick = () => api("open_rules_file");
$$("[data-browse]").forEach(b => b.onclick = async () => {
  const id = b.dataset.browse, chosen = await api("browse_folder", $("#"+id).value);
  if (chosen){ $("#"+id).value = chosen; changed(); }
});
async function save(){
  if (busy) return; busy = true;
  try {
    const r = await api("save_settings", collect());
    if (r.ok){ saved = snapshot(); changed(); toast(r.warning || "Saved. TidyDrop uses the new settings within a few seconds.", !!r.warning); }
    else toast(r.error, true);
  } finally { busy = false; }
}
$("#saveBtn").onclick = save;
document.addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s"){ e.preventDefault(); save(); } });

/* ---------- clean up ---------- */
let cuItems = [], cuPoll = null;
const KIND = {move:["sort",""], duplicate:["duplicate","dup"], unzip:["safe unzip","zip"], installer:["installer","exp"]};
const fmtSize = b => b >= 1073741824 ? (b/1073741824).toFixed(1)+" GB" : b >= 1048576 ? (b/1048576).toFixed(1)+" MB" : Math.max(1, Math.round(b/1024))+" KB";
function setCleanupBusy(on, text){
  $("#cuBusy").style.display = on ? "block" : "none"; $("#cuBusyText").textContent = text || "";
  $("#cuScan").toggleAttribute("disabled", on);
  clearInterval(cuPoll);
  if (on) cuPoll = setInterval(async () => {
    const p = await api("cleanup_progress");
    if (p.total){ $("#cuBar").style.width = (100*p.done/p.total).toFixed(1)+"%"; $("#cuBusyCount").textContent = p.done + " / " + p.total; }
    else { $("#cuBar").style.width = "6%"; $("#cuBusyCount").textContent = ""; }
  }, 300);
  else { $("#cuBar").style.width = "0"; $("#cuBusyCount").textContent = ""; }
}
function renderUndoBox(last){
  const box = $("#cuUndoBox");
  if (!last){ box.innerHTML = ""; return; }
  box.innerHTML = `<div class="row" style="border-top:1px solid var(--line);margin-top:14px">
    <div class="txt"><div>Last cleanup: ${last.count} item(s), ${esc(ago(last.ts))}</div><small>Puts every file back where it was.</small></div>
    <button class="btn small" id="cuUndoLast"><svg width="14" height="14"><use href="#i-undo"/></svg>Undo entire cleanup</button></div>`;
  $("#cuUndoLast").onclick = () => undoCleanup(last.batch);
}
async function undoCleanup(batch){
  const r = await api("undo_cleanup", batch); toast(r.message, !r.ok);
  const st = await api("get_state"); renderUndoBox(st.lastCleanup); renderActivity(st.activity); $("#cuOut").innerHTML = "";
}
function cuChecked(){ return cuItems.filter(i => i.on); }
function cuSummary(){
  const on = cuChecked(), btn = $("#cuApply");
  if (btn){ btn.toggleAttribute("disabled", !on.length); $("#cuApplyText").textContent = on.length ? `Clean up ${on.length} file${on.length>1?"s":""}` : "Nothing selected"; }
}
function renderPlan(r){
  cuItems = r.items.map(i => ({...i, on: true}));
  const out = $("#cuOut");
  if (!cuItems.length){
    out.innerHTML = `<div class="card empty"><div class="ic"><svg width="26" height="26"><use href="#i-check"/></svg></div>
      <h3>Already tidy</h3><p>There are no loose files in ${esc(r.folder)}. New downloads are sorted automatically.</p></div>`;
    return;
  }
  const by = {}; let size = 0;
  cuItems.forEach(i => { size += i.size; const k = i.kind === "duplicate" ? "dup" : i.folder.split("/")[0]; by[k] = (by[k]||0) + 1; });
  const dups = cuItems.filter(i => i.kind === "duplicate").length, zips = cuItems.filter(i => i.kind === "unzip").length,
        inst = cuItems.filter(i => i.kind === "installer").length;
  const folders = Object.entries(by).filter(([k]) => k !== "dup").sort((a,b) => b[1]-a[1]);
  const shown = cuItems.slice(0, 600);
  out.innerHTML = `<div class="card">
    <h2>${cuItems.length} loose file${cuItems.length>1?"s":""} · ${fmtSize(size)}</h2>
    <p class="hint">Here is what would happen. Untick anything you want to leave where it is.${r.aiNote ? " Names are shown without AI; with AI renaming on, documents, pictures and videos may get even better names." : ""}</p>
    <div class="stats">
      ${folders.map(([k,n]) => `<span class="stat cyan">${esc(k)} <b>${n}</b></span>`).join("")}
      ${dups ? `<span class="stat amber">Duplicates to ${esc(S.trashName)} <b>${dups}</b></span>` : ""}
      ${zips ? `<span class="stat teal">Archives to unzip <b>${zips}</b></span>` : ""}
      ${inst ? `<span class="stat">Old installers <b>${inst}</b></span>` : ""}
    </div>
    <div class="cu-tools"><button class="btn small" id="cuAll">Select all</button><button class="btn small" id="cuNone">Select none</button>
      <span class="grow"></span>
      <button class="btn primary" id="cuApply"><svg width="15" height="15"><use href="#i-sparkle"/></svg><span id="cuApplyText">Clean up</span></button></div>
    <div class="cu-list">${shown.map((i, n) => {
      const [label, cls] = KIND[i.kind] || [i.kind, ""];
      const renamed = i.newName !== i.file;
      return `<label class="cu-row" data-n="${n}"><input type="checkbox" checked>
        <div><div class="names"><span class="${renamed || i.kind === "duplicate" ? "old" : "new"}" title="${esc(i.file)}">${esc(i.file)}</span>
          ${i.kind === "duplicate" ? "" : (renamed ? `<svg class="arrow" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg><span class="new" title="${esc(i.newName)}">${esc(i.newName)}</span>` : "")}</div>
          <div class="meta"><span class="path">${esc(i.folder)}</span><span class="badge ${cls}">${esc(label)}</span>
            ${i.note ? `<span>${esc(i.note)}</span>` : ""}<span>${fmtSize(i.size)}</span></div></div>
        <span></span></label>`; }).join("")}
      ${cuItems.length > shown.length ? `<p class="hint" style="text-align:center">and ${cuItems.length - shown.length} more (all included)</p>` : ""}
    </div></div>`;
  $$(".cu-row input").forEach(cb => cb.onchange = () => {
    const row = cb.closest(".cu-row"); cuItems[+row.dataset.n].on = cb.checked; row.classList.toggle("off", !cb.checked); cuSummary(); });
  $("#cuAll").onclick = () => { cuItems.forEach(i => i.on = true); $$(".cu-row").forEach(r => { r.classList.remove("off"); r.querySelector("input").checked = true; }); cuSummary(); };
  $("#cuNone").onclick = () => { cuItems.forEach(i => i.on = false); $$(".cu-row").forEach(r => { r.classList.add("off"); r.querySelector("input").checked = false; }); cuSummary(); };
  $("#cuApply").onclick = applyCleanup;
  cuSummary();
}
$("#cuScan").onclick = async () => {
  $("#cuOut").innerHTML = ""; setCleanupBusy(true, "Reading your Downloads folder (nothing is moved yet)...");
  try { const r = await api("scan_downloads"); if (!r.ok){ toast(r.error, true); return; } $("#cuFolder").textContent = r.folder; renderPlan(r); }
  finally { setCleanupBusy(false); }
};
async function applyCleanup(){
  const paths = cuChecked().map(i => i.path); if (!paths.length) return;
  $("#cuOut").innerHTML = ""; setCleanupBusy(true, "Cleaning up...");
  let r;
  try { r = await api("apply_cleanup", paths); } finally { setCleanupBusy(false); }
  if (!r.ok){ toast(r.error, true); return; }
  const parts = [];
  if (r.duplicates) parts.push(`${r.duplicates} duplicate${r.duplicates>1?"s":""} moved to the ${esc(S.trashName)}`);
  if (r.unzipped) parts.push(`${r.unzipped} archive${r.unzipped>1?"s":""} unzipped`);
  if (r.skipped) parts.push(`${r.skipped} left alone`);
  $("#cuOut").innerHTML = `<div class="card"><div class="cu-done">
      <div class="ic" style="width:42px;height:42px;border-radius:12px;display:grid;place-items:center;color:var(--teal);border:1px solid rgba(46,211,183,.3)"><svg width="22" height="22"><use href="#i-check"/></svg></div>
      <div style="flex:1"><div class="big">Cleaned up ${r.sorted} file${r.sorted===1?"":"s"}</div>
        <div class="hint" style="margin:2px 0 0">${parts.join(" · ") || "Everything is in its folder now."}</div></div>
      <button class="btn" id="cuUndoNow"><svg width="15" height="15"><use href="#i-undo"/></svg>Undo entire cleanup</button></div>
    ${r.errors ? `<div class="callout warn"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${r.errors} file(s) could not be moved (open in another app?):<br>${r.errorList.map(esc).join("<br>")}</div></div>` : ""}
  </div>`;
  $("#cuUndoNow").onclick = () => undoCleanup(r.batch);
  const st = await api("get_state"); renderUndoBox(st.lastCleanup); renderActivity(st.activity);
}

/* ---------- about ---------- */
let ABOUT = null;
async function loadAbout(){
  ABOUT = await api("about");
  $("#abVer").textContent = "v" + ABOUT.version;
  $("#abCopy").textContent = ABOUT.copyright.toUpperCase();
  $("#abLicName").textContent = ABOUT.licenseName + " (SPDX: " + ABOUT.licenseId + ")";
  $("#abOrigin").textContent = "Build origin: " + ABOUT.origin;
}
function showText(which){
  const pre = $("#abText"), text = which === "license" ? ABOUT.licenseText : ABOUT.noticeText;
  if (pre.style.display === "block" && pre.dataset.which === which){ pre.style.display = "none"; return; }
  pre.textContent = text || "(not bundled with this build: see the License online button)";
  pre.dataset.which = which; pre.style.display = "block";
}
$("#abShowLicense").onclick = () => showText("license");
$("#abShowNotice").onclick = () => showText("notice");
$$("[data-link]").forEach(el => el.onclick = e => { e.preventDefault(); api("open_link", el.dataset.link); });

/* ---------- updates ---------- */
let updAvailable = null;
$("#updBtn").onclick = async () => {
  const btn = $("#updBtn"), note = $("#updNote"); btn.setAttribute("disabled", "");
  try {
    if (updAvailable){
      $("#updText").textContent = "Updating...";
      const r = await api("install_update");
      if (r.ok){ note.textContent = "Downloading v" + r.version + ". TidyDrop restarts by itself in a moment."; toast("Updating to v" + r.version + ". TidyDrop restarts by itself."); return; }
      toast(r.error, true); $("#updText").textContent = "Update to v" + updAvailable; return;
    }
    $("#updText").textContent = "Checking...";
    const r = await api("check_updates");
    if (!r.ok){ note.textContent = r.error; note.style.color = "var(--rose)"; $("#updText").textContent = "Check for updates"; return; }
    note.style.color = "";
    if (!r.available){ note.textContent = "You have the latest version."; $("#updText").textContent = "Check for updates"; return; }
    if (!r.canInstall){ note.textContent = "v" + r.latest + " is available on GitHub."; $("#updText").textContent = "Open releases"; btn.onclick = () => api("open_releases"); return; }
    updAvailable = r.latest; note.textContent = "v" + r.latest + " is available."; note.style.color = "var(--teal)";
    $("#updText").textContent = "Update to v" + r.latest;
  } finally { btn.removeAttribute("disabled"); }
};

/* ---------- AI ---------- */
// Every installed model as a button (a <datalist> only suggested names matching what was already typed).
function modelChips(box, input, models){
  const cur = input.value;
  box.innerHTML = models.map(m => `<button type="button" class="chip${m === cur ? " on" : ""}" data-m="${esc(m)}">${esc(m)}</button>`).join("");
  box.querySelectorAll(".chip").forEach(b => b.onclick = () => {
    input.value = b.dataset.m; box.querySelectorAll(".chip").forEach(x => x.classList.toggle("on", x === b)); changed();
  });
}
$("#findModels").onclick = async () => {
  const r = await api("list_models", $("#ai_url").value);
  if (!r.ok){ toast("Can't reach Ollama at " + ($("#ai_url").value || "127.0.0.1:11434") + ". Is it running?", true); return; }
  modelChips($("#modelChips"), $("#ai_model"), r.models);
  if (!r.models.length) toast("Ollama is running but has no models yet. Run: ollama pull gemma3:4b", true);
  else toast("Found " + r.models.length + " model(s). Click one to use it.");
};

/* PC Bridge: run the AI on the user's Windows PC */
let PCB = {detected: false};
function usingPc(){ return PCB.detected && swGet("ai.use_pc_bridge"); }
async function loadPcBridge(){
  try { PCB = await api("pcbridge_state"); } catch(e) { PCB = {detected: false}; }
  $("#pcbCard").style.display = PCB.detected ? "" : "none";
  $("#pcbTip").style.display = !PCB.detected && PCB.platform === "darwin" ? "" : "none";
  if (!PCB.detected) return;
  const waiting = PCB.waiting ? ` ${PCB.waiting} file${PCB.waiting === 1 ? " is" : "s are"} waiting for an AI name.` : "";
  $("#pcbStatus").textContent = PCB.online
    ? `Connected to ${PCB.pcName}. Its graphics card does the AI work, not this computer.${waiting}`
    : `${PCB.pcName} is off right now. New downloads get their AI names as soon as it's on.${waiting}`;
}
$("#getPcb").onclick = () => api("open_link", "pcbridge");
$("#findPcModels").onclick = async () => {
  const r = await api("list_models", PCB.url);
  if (!r.ok){ toast("Your PC is off, or PC Bridge can't reach it right now.", true); return; }
  modelChips($("#pcModelChips"), $("#ai_pc_model"), r.models);
  toast(r.models.length ? "Found " + r.models.length + " model(s) on your PC. Click one to use it." : "Ollama on your PC has no models yet.", !r.models.length);
};

$("#testAi").onclick = async () => {
  const out = $("#aiOut"); $("#testAi").setAttribute("disabled",""); $("#aiBusy").style.display = "inline-flex"; out.innerHTML = "";
  const onPc = usingPc() && PCB.online, model = onPc ? $("#ai_pc_model").value : $("#ai_model").value;
  try {
    const r = await api("test_ai_sample", onPc ? PCB.url : $("#ai_url").value, model, parseInt($("#ai_timeout").value,10) || 180);
    if (r.ok){
      out.innerHTML = `<div class="result"><div class="box"><div class="k">BEFORE</div><div class="v">scan0001.pdf</div></div>
        <svg class="arrow" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg>
        <div class="box after"><div class="k">AFTER</div><div class="v">${esc(r.name)}</div></div></div>
        <div class="timing">Model answered in ${(r.ms/1000).toFixed(1)} s ${onPc ? "on " + esc(PCB.pcName) : "on this device"} · ${esc(model)} · ${r.vision
          ? "can also name pictures and videos" : "can't see pictures (gemma3 can), so pictures and videos keep normal names"}</div>`;
    } else if (r.reason === "pcoff"){
      out.innerHTML = `<div class="callout warn"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${esc(r.error)}<br>
        Downloads are still sorted, and get their AI names as soon as the PC is on.</div></div>`;
    } else if (r.reason === "offline"){
      out.innerHTML = `<div class="callout warn"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${esc(r.error)}<br>
        Install Ollama from ollama.com and open it, then run <code>ollama pull gemma3:12b</code>.</div></div>`;
    } else if (r.reason === "missing"){
      out.innerHTML = `<div class="callout warn"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${esc(r.error)}<br>
        Run <code>ollama pull ${esc($("#ai_model").value)}</code>${r.models && r.models.length ? ", or pick one you have: " + r.models.map(esc).join(", ") : ""}.</div></div>`;
    } else {
      out.innerHTML = `<div class="callout err"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${esc(r.error)}</div></div>`;
    }
  } finally { $("#testAi").removeAttribute("disabled"); $("#aiBusy").style.display = "none"; }
};

/* ---------- start ---------- */
(async function init(){
  try { const t = localStorage.getItem("tab"); if (t) show(t); } catch(e) {}
  S = await api("get_state");
  $("#ver").textContent = "v" + S.version;
  fill(S); saved = snapshot(); changed(); renderActivity(S.activity);
  $("#cuFolder").textContent = S.watchDisplay; renderUndoBox(S.lastCleanup); loadAbout(); loadPcBridge();
  if (S.initialTab) show(S.initialTab);
  if (S.settingsProblem) toast("settings.yaml has a mistake, showing defaults: " + S.settingsProblem, true);
  setInterval(async () => { if (!document.hidden) renderActivity(await api("get_activity")); }, 8000);
})();
</script>
</body></html>
"""

# Fill the page's metadata (kept in the built app because it is real data, not a comment).
for _key, _value in {"__VERSION__": __version__, "__ORIGIN__": ORIGIN, "__LICENSE_ID__": LICENSE_ID,
                     "__COPYRIGHT__": COPYRIGHT, "__PROJECT_URL__": PROJECT_URL}.items():
    PAGE = PAGE.replace(_key, _value)
