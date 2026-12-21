# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""The Settings & Activity window, drawn with the system's own web view
(WKWebView on macOS, Edge WebView2 on Windows) through pywebview.

Frontend only: every button calls the existing backend modules - nothing
about how files are organized, stored or logged changes here.
"""
from __future__ import annotations

import copy
import json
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
               __version__, autostart, whatsnew)
from .ai import OllamaClient
from .config import (DEFAULT_SETTINGS, ConfigError, clean_rule, ensure_rules_file, load_config, load_settings,
                     parse_rules, replace_rules, rules_comment_lines, save_settings)
from .journal import Journal
from .metadata import FileInfo
from .naming import build_filename, sanitize_filename
from .paths import FROZEN, INSTANCE_PORT, TRASH_NAME, bundled_text, default_downloads_dir, open_in_system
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
        self._scanned = None  # the organizer of the last scan, with its duplicate index already built
        self._running, self._running_at = False, -10.0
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
            "running": (running := _app_running()),
            "paused": running and bool(self._state.get("paused")),  # left over from a stopped app: ignore
            "autostartSupported": autostart.is_supported(),
            "autostartEnabled": autostart.is_enabled(),
            "activity": self.get_activity(),
            "initialTab": self._initial_tab,
            "lastCleanup": self.last_cleanup(),
            "news": whatsnew.pending(self._folder),
            "update": self._waiting_update(),
        }

    def _waiting_update(self) -> str | None:
        """The newer version the background app found, if it is still newer than this one."""
        from .updater import is_newer

        found = self._state.get("update")
        return found if FROZEN and found and is_newer(found, __version__) else None

    def news_read(self) -> None:
        whatsnew.mark_read(self._folder)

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
            would = action.get("would") if action.get("preview") else None
            if isinstance(would, dict) and would.get("dst"):
                dst = Path(would["dst"])
                new_name = dst.name + ("/" if would.get("kind") == "unzip" else "")
                folder = rel(dst.parent) or root.name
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
                "preview": bool(action.get("preview")),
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
        self._scanned = None  # new settings: the next cleanup needs a fresh plan and index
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

    def browse_file(self) -> str:
        """Pick one file to test against the rules (starts in the watched folder)."""
        import webview

        settings, _ = self._settings()
        start = self._roots(settings)[0]
        kind = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        chosen = self._window.create_file_dialog(kind, directory=str(start)) if self._window else None
        if not chosen:
            return ""
        return chosen[0] if isinstance(chosen, (list, tuple)) else str(chosen)

    # ------------------------------------------------------------ rules
    def _rules_text(self) -> str:
        return ensure_rules_file(self._folder).read_text(encoding="utf-8")

    @staticmethod
    def _version(text: str) -> str:
        import hashlib
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def get_rules(self) -> dict:
        """The rules exactly as written, the category names and any problem with the file."""
        import yaml

        text = self._rules_text()
        out = {"ok": True, "rules": [], "categories": [], "fallback": "Other", "error": "",
               "version": self._version(text), "commentLines": rules_comment_lines(text)}
        try:
            data = yaml.safe_load(text)
            ext_map, fallback, _keep, _rules = parse_rules(data)
        except yaml.YAMLError as exc:
            out.update(ok=False, error=f"rules.yaml: {exc}")
            return out
        except ConfigError as exc:
            out["error"] = str(exc)
            try:  # a broken rule should not hide the category names
                ext_map, fallback, _keep, _rules = parse_rules({**data, "rules": []})
            except (ConfigError, TypeError):
                data, ext_map, fallback = {}, {}, "Other"
        raw = data.get("rules") if isinstance(data, dict) else None
        # dates and other YAML types become text so the page can show them
        out["rules"] = json.loads(json.dumps(raw if isinstance(raw, list) else [], default=str))
        out["categories"] = sorted(set(ext_map.values()) | {fallback}, key=str.lower)
        out["fallback"] = fallback
        if out["error"] and not isinstance(raw, list):
            out["ok"] = False
        return out

    def save_rules(self, rules: list, version: str = "") -> dict:
        """Replace only the rules list in rules.yaml, after checking it the same way TidyDrop will."""
        import yaml

        text = self._rules_text()
        if version and version != self._version(text):
            return {"ok": False, "error": "rules.yaml was changed outside this window. "
                                          "Reload the rules to see those changes first."}
        try:
            cleaned = [clean_rule(r) for r in rules if isinstance(r, dict)]
            new_text = replace_rules(text, cleaned)
            parse_rules(yaml.safe_load(new_text))
        except yaml.YAMLError as exc:
            return {"ok": False, "error": f"rules.yaml: {exc}"}
        except ConfigError as exc:
            return {"ok": False, "error": str(exc)}
        path = ensure_rules_file(self._folder)
        path.with_name(path.name + ".bak").write_text(text, encoding="utf-8")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, path)
        self._scanned = None  # a clean-up preview made with the old rules is out of date
        return {"ok": True, "version": self._version(new_text), "rules": cleaned,
                "commentLines": rules_comment_lines(new_text)}

    def rule_yaml(self, rule: dict) -> str:
        """One rule exactly as save_rules writes it (for the YAML view)."""
        from .config import render_rules
        return render_rules([clean_rule(rule if isinstance(rule, dict) else {})]).split("\n", 1)[1]

    def test_rules(self, path: str, rules: list | None = None) -> dict:
        """Which rule a real file meets, and where it would go, using the rules on screen."""
        import yaml

        from .classify import decide, match_reasons, rule_matches
        from .metadata import gather

        file = Path(path or "").expanduser()
        if not file.is_file():
            return {"ok": False, "error": "That file no longer exists."}
        try:
            cfg = load_config(self._folder)
            if rules is not None:
                cleaned = [clean_rule(r) for r in rules if isinstance(r, dict)]
                cfg.rules = parse_rules(yaml.safe_load(replace_rules(self._rules_text(), cleaned)))[3]
        except (ConfigError, yaml.YAMLError) as exc:
            return {"ok": False, "error": str(exc)}
        try:
            info = gather(file, cfg)
        except OSError as exc:
            return {"ok": False, "error": f"TidyDrop can't read that file: {exc}"}
        matches = [rule_matches(rule, info) for rule in cfg.rules]
        winner = matches.index(True) if True in matches else None
        decision = decide(info, cfg)
        settings = cfg.settings
        if decision.rename:
            new_name = build_filename(info, decision.template, settings.get("date_format") or "%Y-%m-%d", None)
        else:
            new_name = sanitize_filename(file.name)
        dest = cfg.organize_root / decision.dest
        text = " ".join(info.text.split())
        return {
            "ok": True, "file": file.name, "size": info.size, "type": info.ext.lower(), "category": info.category,
            "source": info.source_domain, "title": info.doc_title, "textChars": len(info.text),
            "textSample": text[:140], "matches": matches, "winner": winner,
            "reasons": match_reasons(cfg.rules[winner], info) if winner is not None else [],
            "folder": _home_short(dest), "newName": new_name, "renamed": decision.rename,
            "expireDays": decision.expire_days,
            "aiMayRename": bool((settings.get("ai") or {}).get("enabled")) and decision.rename,
        }

    # ------------------------------------------------------------ AI
    def list_models(self, url: str) -> dict:
        try:
            return {"ok": True, "models": OllamaClient(url or DEFAULT_SETTINGS["ai"]["url"]).list_models()}
        except Exception as exc:
            return {"ok": False, "models": [], "error": str(exc)}

    def test_ai_sample(self, url: str, model: str, timeout: int = 180) -> dict:
        url = url or DEFAULT_SETTINGS["ai"]["url"]
        client = OllamaClient(url, model or DEFAULT_SETTINGS["ai"]["model"], max(5, int(timeout or 180)))
        try:
            models = client.list_models()
        except Exception:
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
        self._scanned = org
        settings, _ = self._settings()
        watch, _root = self._roots(settings)
        return {"ok": True, "items": plan, "folder": _home_short(watch),
                "aiNote": bool((settings.get("ai") or {}).get("enabled"))}

    def apply_cleanup(self, paths: list) -> dict:
        # Cleaning up follows the scan that made the plan: reuse its index instead of reading every
        # folder again. Without a scan in this window (or after Save), build a fresh one.
        org, self._scanned = self._scanned, None
        if org is None:
            try:
                org = self._organizer()
            except ConfigError as exc:
                return {"ok": False, "error": f"Fix rules.yaml first: {exc}"}
            self._set_progress("indexing", 0, 0)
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

    # ------------------------------------------------------------ live status, pause, preview mode
    def get_live(self) -> dict:
        """What the background app is doing right now, from the live.json it writes. A file left
        behind by an app that is not running is ignored."""
        now = time.monotonic()
        if now - self._running_at > 2:  # the running check opens a socket: at most every 2 s
            self._running, self._running_at = _app_running(), now
        if not self._running:
            return {"running": False, "paused": False, "pending": [], "current": None}
        try:
            data = json.loads((self._folder / "live.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("pending", [])
        data.setdefault("current", None)
        data["paused"] = bool(self._state.get("paused"))  # the window may have just changed it
        return {**data, "running": True}

    def set_paused(self, paused: bool) -> dict:
        """Pause or resume the background app. It reads the flag every second."""
        if not _app_running():
            return {"ok": False, "error": f"{APP_NAME} is not running, so there is nothing to pause."}
        self._state.set("paused", bool(paused))
        return {"ok": True, "paused": bool(paused)}

    def set_dry_run(self, on: bool) -> dict:
        """Preview mode on or off at once, like the tray's menu item. The background app reloads
        settings within 2 seconds."""
        settings, problem = self._settings()
        if problem:
            return {"ok": False, "error": f"Fix settings.yaml first: {problem}"}
        settings["dry_run"] = bool(on)
        try:
            save_settings(settings, self._folder)
        except (OSError, ConfigError) as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "dryRun": bool(on)}

    def get_summary(self, now: float | None = None) -> dict:
        """The Overview numbers: what TidyDrop did today and in the last 7 days, counted from the
        activity log the same way as the weekly summary, plus how many actions can still be undone."""
        from .organizer import count_actions

        now = time.time() if now is None else now
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        actions = self._journal.actions()
        return {"today": count_actions(actions, midnight, now + 1),
                "week": count_actions(actions, now - 7 * 86400, now + 1),
                "undoable": sum(1 for a in actions if not a.get("undone") and a.get("ops")),
                "anything": any(not a.get("preview") for a in actions)}

    def last_cleanup(self) -> dict | None:
        """The most recent cleanup that can still be undone (for the Undo button)."""
        batches: dict[str, dict] = {}
        for action in self._journal.actions():
            batch = action.get("batch")
            if batch and not action.get("undone") and action.get("ops"):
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

        if self._progress["phase"] == "cleaning":  # the update closes this window
            return {"ok": False, "error": "Wait until the clean up is finished, then update."}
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
        return {
            "version": __version__, "licenseId": LICENSE_ID, "licenseName": LICENSE_NAME,
            "copyright": COPYRIGHT, "projectUrl": PROJECT_URL, "releasesUrl": RELEASES_URL,
            "licenseUrl": LICENSE_URL, "origin": ORIGIN,
            "licenseText": bundled_text("LICENSE"), "noticeText": bundled_text("NOTICE"),
        }

    def open_link(self, which: str) -> None:
        """Only the official project links can be opened from the page."""
        import webbrowser

        url = {"project": PROJECT_URL, "releases": RELEASES_URL, "license": LICENSE_URL}.get(which)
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


SIDEBAR_WIDTH = 210      # .app grid column in PAGE
CHROME_HEIGHT = 44       # room above the sidebar for the traffic-light buttons (.mac .side padding)


_MAC_OBSERVERS: list = []  # keeps the window notification observers alive
_MAC_STYLED: list = []     # windows that already have them


def _mac_clear_title_bar(win) -> None:
    """macOS paints a solid band and a blur layer behind the traffic lights even when the title bar
    is transparent. Clear both so the page shows through, like PC Bridge's window."""
    import AppKit

    button = win.standardWindowButton_(AppKit.NSWindowCloseButton)
    bar = button.superview() if button is not None else None
    container = bar.superview() if bar is not None else None
    if container is None or container.layer() is None or bar.layer() is None:
        return
    container.layer().setBackgroundColor_(None)
    for layer in bar.layer().sublayers() or []:
        if layer.className() == "CABackdropLayer":
            layer.setHidden_(True)


def _mac_style_window() -> None:
    """No title bar: the page fills the window and the traffic-light buttons sit over the sidebar,
    the same frame as PC Bridge. The window background is the page's base colour, so resizing never
    shows a light edge."""
    try:
        import AppKit
        from PyObjCTools import AppHelper
    except Exception:
        return

    def style() -> None:
        try:
            dark = AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
            base = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(7 / 255, 10 / 255, 20 / 255, 1.0)  # --bg
            center = AppKit.NSNotificationCenter.defaultCenter()
            for win in AppKit.NSApplication.sharedApplication().windows():
                win.setAppearance_(dark)
                win.setBackgroundColor_(base)
                win.setStyleMask_(win.styleMask() | AppKit.NSWindowStyleMaskFullSizeContentView)
                win.setTitlebarAppearsTransparent_(True)
                win.setTitleVisibility_(AppKit.NSWindowTitleHidden)
                _mac_clear_title_bar(win)
                # AppKit repaints the band on resize and focus changes: clear it again each time.
                if win not in _MAC_STYLED:
                    _MAC_STYLED.append(win)
                    for name in (AppKit.NSWindowDidResizeNotification, AppKit.NSWindowDidEndLiveResizeNotification,
                                 AppKit.NSWindowDidBecomeKeyNotification, AppKit.NSWindowDidResignKeyNotification,
                                 AppKit.NSWindowDidChangeScreenNotification):
                        _MAC_OBSERVERS.append(center.addObserverForName_object_queue_usingBlock_(
                            name, win, AppKit.NSOperationQueue.mainQueue(), lambda _note, w=win: _mac_clear_title_bar(w)))
        except Exception:
            log.debug("Could not style the Settings window", exc_info=True)

    AppHelper.callAfter(style)


def _mac_patch_web_view() -> None:
    """Two fixes to pywebview's Mac web view, the same options PC Bridge sets in Tauri:
    - the first click counts even when TidyDrop is not the active app (acceptFirstMouse), so buttons
      work right away instead of the first click only bringing the window forward;
    - pressing on the empty top of the sidebar, under the traffic lights, drags the window natively
      (as smooth as a real title bar) and a double-click zooms it."""
    try:
        import objc
        from webview.platforms.cocoa import BrowserView
    except Exception:
        return
    host = BrowserView.WebKitHost
    if getattr(host, "_tidydrop_patched", False):
        return
    original_mouse_down = host.__dict__.get("mouseDown_")

    def acceptsFirstMouse_(self, event):
        return True

    def mouseDown_(self, event):
        window = self.window()
        if window is not None:
            point = event.locationInWindow()
            from_top = window.contentView().frame().size.height - point.y
            if 0 <= from_top < CHROME_HEIGHT and point.x < SIDEBAR_WIDTH:
                if event.clickCount() == 2:
                    window.performZoom_(None)
                else:
                    window.performWindowDragWithEvent_(event)
                return
        if original_mouse_down is not None:
            original_mouse_down(self, event)

    try:
        objc.classAddMethods(host, [
            objc.selector(acceptsFirstMouse_, selector=b"acceptsFirstMouse:", signature=b"Z@:@"),
            objc.selector(mouseDown_, selector=b"mouseDown:", signature=b"v@:@"),
        ])
        host._tidydrop_patched = True
    except Exception:
        log.debug("Could not set up the Settings web view", exc_info=True)


def run_web_settings(folder: Path, tab: str | None = None) -> bool:
    """Show the window. Returns False if the system web view can't be used."""
    try:
        import webview
    except Exception as exc:
        log.info("pywebview not available: %s", exc)
        return False

    if sys.platform == "darwin":
        _mac_patch_web_view()
    api = SettingsApi(folder)
    api._initial_tab = tab if tab in ("overview", "live", "activity", "cleanup", "rules", "general", "ai", "about") else None
    try:
        window = webview.create_window(
            f"{APP_NAME} Settings", html=PAGE.replace('<html lang="en">', '<html lang="en" class="mac">', 1)
            if sys.platform == "darwin" else PAGE, js_api=api,
            width=920, height=640, min_size=(760, 560),
            # Windows: start in front for a moment. Not on a Mac, where a floating window
            # of an app that isn't active yet swallows clicks; it is activated instead.
            background_color="#070a14", on_top=sys.platform == "win32", text_select=False,
            # Mac: stay hidden until the page is ready, so the window never shows a blank frame
            # that ignores clicks; it appears with every button working.
            hidden=sys.platform == "darwin",
        )
    except Exception as exc:
        log.warning("Could not create the Settings window: %s", exc)
        return False
    api._window = window
    # The empty parts of the top bar move the window; its buttons and the status pill stay clickable.
    if isinstance(getattr(webview, "settings", None), dict):
        webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True

    def release_on_top() -> None:
        time.sleep(0.8)
        try:
            window.on_top = False
        except Exception:
            pass

    if sys.platform == "win32":
        window.events.shown += lambda *a: threading.Thread(target=release_on_top, daemon=True).start()
    elif sys.platform == "darwin":
        before_show = getattr(window.events, "before_show", None)  # pywebview 5+: no light flash
        if before_show is not None:
            before_show += lambda *a: _mac_style_window()
        window.events.shown += lambda *a: (_mac_style_window(), _mac_bring_to_front())
        # pywebview puts the real web view into the window only when the page has loaded: set the
        # window up again then, and show it (it starts hidden, see create_window).
        window.events.loaded += lambda *a: (_mac_style_window(), window.show())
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
/* ------------------------------------------------------------------ tokens */
:root{
  /* in the page today, unchanged */
  --text:#e9eefb; --soft:#b8c3dc;
  --teal:#2ed3b7; --teal-d:rgba(46,211,183,.14); --cyan:#72ceff; --amber:#f5a623; --rose:#ff5e7e;
  --ui:"SF Pro Display",-apple-system,BlinkMacSystemFont,"Segoe UI Variable Display","Segoe UI",sans-serif;
  --mono:"SF Mono","JetBrains Mono",ui-monospace,Menlo,Consolas,monospace;

  /* in the page today, new values */
  --bg:#070a14;                      /* was #04060b. The base colour under the glows. */
  --panel:rgba(255,255,255,.055);    /* was #070b15. Panels are see-through now. */
  --line:rgba(255,255,255,.08);      /* hairlines inside panels */
  --line2:rgba(255,255,255,.16);     /* control outlines */
  --muted:#a9b3cc;                   /* was #8693b1. Lighter, because text now sits on colour. */
  --dim:#8792ad;                     /* was #5f6b89. Placeholders and decoration only. */

  /* new: surfaces (white at low strength over the glow) */
  --glass-0:rgba(255,255,255,.03);   /* sidebar */
  --glass-1:rgba(255,255,255,.055);  /* panels, lanes */
  --glass-2:rgba(255,255,255,.08);   /* cards, tiles, buttons */
  --glass-3:rgba(255,255,255,.11);   /* chips, pills, hover */
  --glass-4:rgba(255,255,255,.15);   /* selected item */
  --track:rgba(255,255,255,.13);     /* progress and switch tracks */
  --well:rgba(0,0,0,.28);            /* inputs, code, segmented tracks */
  --solid:#0f1828;                   /* things that float over scrolling content */

  /* new: tinted fills and the light text that goes on them */
  --teal-tint:rgba(46,211,183,.20);  --teal-text:#d9fff7;
  --cyan-tint:rgba(114,206,255,.20); --cyan-text:#cfeeff;
  --amber-tint:rgba(245,166,35,.20); --amber-text:#f7d49a;
  --rose-tint:rgba(255,94,126,.20);  --rose-text:#ffc0cd;
  --grey:#9ca3af;                    /* paused, waiting */
  --on-accent:#04110e;               /* text on a teal or cyan fill */

  /* new: shapes */
  --r-panel:20px; --r-card:16px; --r-row:14px; --r-control:10px; --r-pill:999px;

  /* new: motion */
  --spring:cubic-bezier(.34,1.56,.64,1);      /* press, switches, sliding pills */
  --spring-soft:cubic-bezier(.34,1.4,.64,1);  /* things popping in */
  --ease-out:cubic-bezier(.2,.9,.2,1);        /* pages and panels arriving */
  --ease-bar:cubic-bezier(.34,1.3,.64,1);     /* progress widths */
}

/* ====================================================================== */
/* PART 1: the page as it is today, in glass                              */
/* ====================================================================== */
*{box-sizing:border-box}
html{height:100%;background:var(--bg)}
body{margin:0;height:100%;background:transparent;color:var(--text);font:13px/1.45 var(--ui);
  -webkit-font-smoothing:antialiased;overflow:hidden;user-select:none}
svg{flex:none}

/* The colour glows behind everything. Three soft circles that drift slowly.
   They are plain gradients moved with transform, which is cheap to draw.
   Their strength is set so --muted text on a panel keeps a contrast of 4.5:1 or more
   even at the centre of a glow. If you make them stronger, check that again. */
body::before,body::after,.app::before{content:"";position:fixed;z-index:-1;width:420px;height:420px;border-radius:50%;
  pointer-events:none;transform:scale(var(--s));will-change:transform;animation:drift 18s ease-in-out infinite}
body::before{left:-90px;top:-150px;--s:2.1;background:radial-gradient(closest-side,rgba(13,148,136,.40),rgba(13,148,136,0))}
body::after{right:-110px;bottom:-170px;--s:2;animation-delay:-7s;background:radial-gradient(closest-side,rgba(14,165,233,.30),rgba(14,165,233,0))}
.app::before{left:54%;top:-250px;--s:1.5;animation-delay:-12s;background:radial-gradient(closest-side,rgba(109,40,217,.28),rgba(109,40,217,0))}
@keyframes drift{0%,100%{transform:scale(var(--s))}50%{transform:translate(34px,26px) scale(calc(var(--s) * 1.07))}}

.app{display:grid;grid-template-columns:210px 1fr;height:100vh}

/* ---------- sidebar ---------- */
.side{background:var(--glass-0);border-right:1px solid var(--line);display:flex;flex-direction:column;
  padding:18px 12px 14px;height:100vh;min-height:0;overflow:auto}
.brand{display:flex;align-items:center;gap:10px;padding:2px 8px 18px}
/* Mac: no title bar. The traffic-light buttons sit over the top of the sidebar (CHROME_HEIGHT in Python). */
.mac .side{padding-top:50px}
.mark{width:30px;height:30px;border-radius:10px;display:grid;place-items:center;background:var(--glass-2);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.28),0 0 22px rgba(46,211,183,.22)}
.brand b{font-size:15px;font-weight:800}
.ver{font:500 11.5px var(--mono);color:var(--soft);background:var(--glass-3);border-radius:var(--r-pill);padding:1px 8px;margin-left:auto}
.nav{display:flex;flex-direction:column;gap:4px}
.nav button{all:unset;cursor:pointer;display:flex;align-items:center;gap:10px;height:40px;padding:0 12px;border-radius:var(--r-control);
  color:var(--text);font-size:13.5px;font-weight:500;white-space:nowrap;transition:background .25s,transform .45s var(--spring)}
.nav button svg{color:var(--soft)}
.nav button:hover{background:var(--glass-2)}
.nav button:active{transform:scale(.97)}
.nav button.on{background:var(--glass-4);font-weight:700;color:#fff}
.nav button.on svg{color:var(--teal)}
.nav .tag{margin-left:auto;font:600 10.5px var(--mono);color:var(--teal-text);background:var(--teal-tint);border-radius:var(--r-pill);padding:0 7px;line-height:20px}
.nav .count{margin-left:auto;font:500 12px var(--mono);color:var(--text);background:var(--glass-3);border-radius:var(--r-pill);padding:0 8px;line-height:20px}
.safe{margin-top:auto;border-radius:14px;padding:12px;background:var(--glass-1);box-shadow:inset 0 1px 0 rgba(255,255,255,.16)}
.safe .k{font:600 11px var(--mono);letter-spacing:.08em;color:var(--muted)}
.safe .t{font-weight:700;margin:4px 0 2px}
.safe .z{color:var(--teal);font-size:12px;display:flex;align-items:center;gap:6px}

/* ---------- main ---------- */
.main{display:flex;flex-direction:column;min-width:0;min-height:0;height:100vh}
.top{display:flex;align-items:center;gap:10px;padding:14px 22px;border-bottom:1px solid var(--line)}
.status{display:flex;align-items:center;gap:8px;font:600 12px var(--mono);letter-spacing:.04em;white-space:nowrap;
  padding:6px 12px;border-radius:var(--r-pill);background:var(--glass-3);color:var(--text)}
.dot{position:relative;width:8px;height:8px;border-radius:50%;background:var(--teal)}
/* the ring grows and fades with transform and opacity only, so it runs at the screen's full refresh rate */
.dot::after{content:"";position:absolute;inset:0;border-radius:50%;background:inherit;opacity:0;will-change:transform,opacity;
  animation:ring 2s ease-out infinite}
@keyframes ring{0%{transform:scale(1);opacity:.5}70%,100%{transform:scale(2.25);opacity:0}}
.status.teal{color:var(--text)}
.status.amber{color:var(--amber-text)} .status.amber .dot{background:var(--amber)} .status.amber .dot::after{display:none}
.status.rose{color:var(--rose-text)} .status.rose .dot{background:var(--rose)} .status.rose .dot::after{display:none}
.grow{flex:1}
[hidden]{display:none !important}  /* hidden always wins over a display rule */
.btn{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:7px;padding:8px 13px;border-radius:var(--r-control);
  font-size:13px;font-weight:600;color:var(--text);white-space:nowrap;background:var(--glass-2);
  box-shadow:inset 0 0 0 1px var(--line2),inset 0 1px 0 rgba(255,255,255,.14);
  transition:transform .45s var(--spring),background .25s}
.btn:hover{background:var(--glass-4)}
.btn:active{transform:scale(.97)}
.btn.primary{color:var(--on-accent);font-weight:700;background:linear-gradient(135deg,var(--teal),var(--cyan));
  box-shadow:inset 0 1px 0 rgba(255,255,255,.45),0 10px 26px rgba(46,211,183,.26)}
.btn.primary:hover{background:linear-gradient(135deg,#4fe3c9,#93dbff)}
.btn.primary.idle{color:var(--text);font-weight:600;background:var(--glass-2);
  box-shadow:inset 0 0 0 1px var(--line2),inset 0 1px 0 rgba(255,255,255,.14)}
.btn.primary.idle:hover{background:var(--glass-4)}
.btn.small{padding:6px 11px;font-size:12px;border-radius:9px}
.btn[disabled]{opacity:.45;pointer-events:none}
.content{flex:1;min-height:0;overflow:auto;padding:20px 22px 28px}
.content::-webkit-scrollbar,.cu-list::-webkit-scrollbar{width:10px;background:transparent}
.content::-webkit-scrollbar-thumb,.cu-list::-webkit-scrollbar-thumb{background:rgba(255,255,255,.18);border-radius:10px;border:3px solid transparent;background-clip:padding-box}
.page{display:none}
.page.on{display:block;animation:rise .5s var(--ease-out)}
@keyframes rise{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
h1{font-size:22px;font-weight:800;margin:0;letter-spacing:-.02em}
.sub{color:var(--soft);margin:4px 0 0}
.head{display:flex;align-items:flex-end;gap:10px;margin-bottom:16px}

/* ---------- cards ---------- */
.card{position:relative;border-radius:var(--r-panel);padding:16px 18px;margin-bottom:14px;background:var(--glass-1);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.2),0 18px 44px rgba(0,0,0,.26)}
/* the thin light edge of the glass: bright top-left, fading, a little light again bottom-right */
.card::after,.glass::after{content:"";position:absolute;inset:0;border-radius:inherit;padding:1px;pointer-events:none;
  background:linear-gradient(150deg,rgba(255,255,255,.5),rgba(255,255,255,.04) 40%,rgba(255,255,255,.2));
  -webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude}
.card h2{font-size:14px;font-weight:700;margin:0 0 2px}
.card .hint{color:var(--muted);font-size:12px;margin:0 0 12px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.grid2 .card{margin-bottom:0}
@media (max-width:860px){.grid2{grid-template-columns:1fr}}
.field{display:grid;grid-template-columns:150px 1fr auto;align-items:center;gap:10px;margin:10px 0}
.field label{color:var(--soft)}
.input{all:unset;box-sizing:border-box;width:100%;font:12.5px var(--mono);color:var(--text);padding:9px 12px;border-radius:var(--r-control);
  background:var(--well);box-shadow:inset 0 0 0 1px var(--line2);user-select:text;transition:box-shadow .2s}
.input:focus{box-shadow:inset 0 0 0 1px rgba(46,211,183,.75),0 0 0 3px rgba(46,211,183,.18)}
.input::placeholder{color:var(--dim)}
.input.num{width:76px;text-align:center}
select.input{appearance:none;-webkit-appearance:none;cursor:pointer;padding-right:30px;
  background:var(--well) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%23a9b3cc' stroke-width='1.75' stroke-linecap='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E") no-repeat right 10px center}
select.input option{background:var(--solid);color:var(--text)}
.row{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}
.row .txt{flex:1;min-width:0}
.row .txt div{color:var(--text);font-weight:600}
.row .txt small{display:block;color:var(--muted);font-size:12px;margin-top:1px;overflow-wrap:anywhere}
.inline{display:flex;align-items:center;gap:8px;color:var(--soft)}
/* switch: the knob slides with a small overshoot */
.sw{all:unset;cursor:pointer;position:relative;width:44px;height:26px;border-radius:var(--r-pill);flex:none;
  background:rgba(255,255,255,.2);transition:background .3s}
.sw::after{content:"";position:absolute;top:3px;left:3px;width:20px;height:20px;border-radius:50%;background:#fff;
  box-shadow:0 1px 3px rgba(0,0,0,.45);transition:transform .45s var(--spring)}
.sw[aria-checked="true"]{background:var(--teal)}
.sw[aria-checked="true"]::after{transform:translateX(18px)}
.sw.amber[aria-checked="true"]{background:var(--amber)}
.sw[disabled]{opacity:.4;pointer-events:none}
.banner{display:flex;align-items:center;gap:10px;margin-top:12px;padding:10px 12px;border-radius:12px;
  background:rgba(46,211,183,.10);box-shadow:inset 0 0 0 1px rgba(46,211,183,.28);font:12.5px var(--mono);overflow:hidden}
.banner .k{color:var(--teal);font-weight:600;letter-spacing:.06em;flex:none}
.banner .from{color:var(--muted);flex:none}
.banner .to{color:#fff;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.arrow{color:var(--teal);flex:none}
.pill{display:inline-flex;align-items:center;gap:6px;font:600 12px var(--mono);letter-spacing:.04em;border-radius:var(--r-pill);padding:4px 11px}
.pill.teal{color:var(--teal-text);background:var(--teal-tint)}
.mono{font-family:var(--mono)}
.callout{display:flex;gap:10px;padding:12px 14px;border-radius:12px;margin-top:12px;font-size:12.5px;line-height:1.5}
.callout.warn{background:rgba(245,166,35,.12);box-shadow:inset 0 0 0 1px rgba(245,166,35,.32);color:var(--amber-text)}
.callout.err{background:rgba(255,94,126,.12);box-shadow:inset 0 0 0 1px rgba(255,94,126,.32);color:var(--rose-text)}
.callout code{font:12px var(--mono);color:#fff;background:var(--glass-3);padding:1px 6px;border-radius:5px}

/* ---------- activity ---------- */
.list{display:flex;flex-direction:column;gap:8px}
.item{content-visibility:auto;contain-intrinsic-size:auto 64px;display:flex;align-items:center;gap:14px;padding:11px 14px;border-radius:var(--r-card);background:var(--glass-1);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.14),inset 0 0 0 1px rgba(255,255,255,.07);transition:background .25s}
.item:hover{background:var(--glass-2)}
.item .body{flex:1;min-width:0}
.names{display:flex;align-items:center;gap:8px;min-width:0}
.names .old{font:12.5px var(--mono);color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:42%}
.names .new{font-weight:700;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta{display:flex;align-items:center;gap:10px;margin-top:5px;font-size:12px;color:var(--muted);flex-wrap:wrap}
.meta .path{font-family:var(--mono);color:var(--cyan)}
.badge{font-size:11px;font-weight:700;padding:1px 8px;border-radius:var(--r-pill);color:var(--teal-text);background:var(--teal-tint)}
.badge.zip{color:var(--cyan-text);background:var(--cyan-tint)}
.badge.dup{color:var(--amber-text);background:var(--amber-tint)}
.badge.exp{color:var(--rose-text);background:var(--rose-tint)}
.item.undone{opacity:.55}
.item.preview{box-shadow:inset 3px 0 0 rgba(245,166,35,.7),inset 0 1px 0 rgba(255,255,255,.14),inset 0 0 0 1px rgba(255,255,255,.07)}
.item.preview .new{color:var(--amber-text)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.item .acts{display:flex;gap:6px}
.empty{text-align:center;padding:46px 20px}
.empty .ic{width:54px;height:54px;margin:0 auto 14px;border-radius:16px;display:grid;place-items:center;
  background:var(--glass-2);box-shadow:inset 0 1px 0 rgba(255,255,255,.25);color:var(--teal)}
.empty h3{margin:0 0 6px;font-size:16px;font-weight:800}
.empty p{color:var(--soft);margin:0 auto;max-width:420px}

/* ---------- AI ---------- */
.ai-head{display:flex;align-items:center;gap:14px}
.ai-head .ic{width:42px;height:42px;border-radius:14px;display:grid;place-items:center;color:var(--teal);
  background:rgba(46,211,183,.14);box-shadow:inset 0 1px 0 rgba(255,255,255,.22)}
.ai-head .small{font:11.5px var(--mono);color:var(--muted);letter-spacing:.05em;margin-top:6px}
.result{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:12px;margin-top:12px}
.result .box{border-radius:12px;background:var(--well);box-shadow:inset 0 0 0 1px var(--line2);padding:10px 12px;min-width:0}
.result .box .k{font:600 11px var(--mono);color:var(--muted);letter-spacing:.06em}
.result .box .v{font:12.5px var(--mono);margin-top:4px;overflow-wrap:anywhere}
.result .box.after{box-shadow:inset 0 0 0 1px rgba(46,211,183,.6)}
.result .box.after .v{color:var(--teal);font-weight:700}
.timing{font:12px var(--mono);color:var(--muted);margin-top:8px}
.loading{display:inline-flex;gap:4px;align-items:center}
.loading i{width:6px;height:6px;border-radius:50%;background:var(--teal);animation:blink 1.2s infinite}
.loading i:nth-child(2){animation-delay:.15s}.loading i:nth-child(3){animation-delay:.3s}
@keyframes blink{0%,80%,100%{opacity:.25}40%{opacity:1}}

/* ---------- clean up ---------- */
.bar-track{height:6px;border-radius:3px;background:var(--track);margin-top:12px;overflow:hidden}
/* The fill grows with scaleX (set from the script) and the light band slides with translateX:
   no layout or repaint per frame, so both run at the screen's full refresh rate. */
.bar-fill{position:relative;height:100%;width:100%;overflow:hidden;background:linear-gradient(90deg,var(--teal),var(--cyan));
  transform:scaleX(0);transform-origin:0 50%;will-change:transform;transition:transform .5s var(--ease-bar)}
.bar-fill::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(232,251,255,.8),transparent);
  transform:translateX(-100%);animation:sweep 1.6s linear infinite}
@keyframes sweep{to{transform:translateX(100%)}}
.stats{display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 12px}
.stat{display:inline-flex;align-items:center;gap:8px;height:28px;padding:0 11px;border-radius:var(--r-pill);
  background:var(--glass-3);font-size:12px;font-weight:600;color:var(--text)}
.stat b{font:700 12px var(--mono);color:#fff}
.stat.teal{background:var(--teal-tint);color:var(--teal-text)}
.stat.amber{background:var(--amber-tint);color:var(--amber-text)}
.stat.cyan b{color:var(--cyan)}
.cu-tools{display:flex;align-items:center;gap:10px;margin:4px 0 10px}
.cu-list{display:flex;flex-direction:column;gap:6px;max-height:420px;overflow-y:auto;overflow-x:hidden;padding-right:4px}
.cu-row{content-visibility:auto;contain-intrinsic-size:auto 54px;display:grid;grid-template-columns:22px minmax(0,1fr) auto;align-items:center;gap:12px;padding:9px 12px;border-radius:12px;
  background:var(--glass-1);transition:background .25s,opacity .25s}
.cu-row:hover{background:var(--glass-3)}
.cu-row.off{opacity:.5}
.cu-row input{width:18px;height:18px;accent-color:#2ed3b7;cursor:pointer;margin:0}
.cu-row .names{min-width:0}
.cu-row .meta{margin-top:3px}
.cu-done{display:flex;align-items:center;gap:14px}
.cu-done .big{font-size:16px;font-weight:800}

/* ---------- Clean up: four steps. The picture and checklist sit beside the step when there is
   room, and above it in the normal 920 px window. ---------- */
#p-cleanup{container-type:inline-size}
.wiz{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.wiz .card{margin-bottom:0}
.wiz-rail{display:flex;align-items:center;justify-content:center;gap:26px;padding:20px 18px}
.rail-side{display:flex;flex-direction:column;align-items:flex-start;gap:16px;min-width:150px}
@container (min-width:760px){
  .wiz{grid-template-columns:300px minmax(0,1fr)}
  .wiz-rail{flex-direction:column;justify-content:flex-start;padding-top:28px}
}
.wiz-step{display:flex;flex-direction:column;gap:14px;padding:22px 24px}
.wiz-step h1{font-size:28px;line-height:1.1;letter-spacing:-.03em}
.wiz-step .body{font-size:15px;line-height:1.45;color:var(--soft);margin:-6px 0 0}
.wiz-panel{padding:14px 16px;border-radius:var(--r-card);background:var(--glass-0);box-shadow:inset 0 0 0 1px var(--line)}
.wiz-panel h2{font-size:15px;font-weight:700;margin:0 0 10px}
.wiz-panel .hint{color:var(--muted);font-size:12px;margin:0}
.wiz-panel .stats{margin:0 0 4px}
.wiz-panel .callout:first-child{margin-top:0}
.wiz-panel .cu-list{max-height:300px}
.wiz-folder{display:flex;align-items:center;gap:10px;margin-bottom:12px;font-size:13px}
.wiz-folder svg{color:var(--cyan);flex:none}
.wiz-folder .mono{color:var(--cyan)}
.wiz-folder small{margin-left:auto;color:var(--muted);font-size:12px}
.wiz-count{display:flex;justify-content:space-between;font-size:12px;color:var(--muted);margin-bottom:-4px}
.wiz-count b{font:700 12px var(--mono);color:var(--text)}
.wiz-undo{display:flex;align-items:center;gap:12px;margin-top:12px;padding-top:12px;border-top:1px solid var(--line);font-size:12.5px}
.wiz-undo .txt{flex:1;min-width:0} .wiz-undo small{display:block;color:var(--muted);font-size:11.5px;margin-top:2px}
.wiz-nav{display:flex;align-items:center;gap:10px}
.wiz-nav .btn{height:46px;box-sizing:border-box;padding:0 22px;border-radius:var(--r-pill);font-size:14px}
.wiz-nav .btn.primary{padding:0 26px}
.wiz-nav .btn[hidden]{display:none}
.label{font:700 11px var(--ui);letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.label.teal{color:var(--teal)}
.state{font-size:13px;font-weight:600;padding:7px 14px;border-radius:var(--r-pill);background:var(--glass-3);color:var(--text)}
.state.teal{background:var(--teal-tint);color:var(--teal-text)} .state.amber{background:var(--amber-tint);color:var(--amber-text)}
.checks{display:flex;flex-direction:column;gap:10px}
.check{display:flex;align-items:center;gap:10px;font-size:13px;color:var(--muted);transition:color .3s}
.check i{width:22px;height:22px;border-radius:50%;flex:none;display:grid;place-items:center;font:800 11px var(--ui);font-style:normal;
  background:var(--glass-3);color:#fff;transition:background .3s,color .3s}
.check.now{color:var(--text)} .check.now i{background:rgba(255,255,255,.92);color:#0b1220}
.check.done{color:var(--text)} .check.done i{background:var(--teal);color:var(--on-accent)}
.why{padding:12px 14px;border-radius:14px;background:var(--glass-1);font-size:13px;line-height:1.5;color:var(--soft)}
.why b{color:var(--text)}
/* The picture: each chip is a real file from the plan (at most 24). Chips sit in the Downloads pile
   and spring into their folder box when the file is handled. Only transform and opacity move. */
.pic{position:relative;width:262px;height:262px;flex:none}
.pile{position:absolute;left:0;top:0;width:262px;height:92px;box-sizing:border-box;border-radius:var(--r-card);
  border:1px dashed rgba(255,255,255,.28);background:rgba(255,255,255,.04)}
.pile b{position:absolute;left:12px;top:8px;font-size:11px}
.pile small{position:absolute;right:12px;top:8px;font-size:11px;color:var(--muted)}
.slot{position:absolute;width:126px;height:38px;box-sizing:border-box;display:flex;align-items:center;padding:0 46px 0 10px;border-radius:11px;
  font-size:11px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
  box-shadow:inset 0 0 0 1px var(--line2);background:var(--glass-0);transition:box-shadow .5s,background .5s}
.slot.lit{box-shadow:inset 0 0 0 1px rgba(46,211,183,.7);background:rgba(46,211,183,.12)}
.slot.trash{color:var(--amber-text)} .slot.trash.lit{box-shadow:inset 0 0 0 1px rgba(245,166,35,.7);background:rgba(245,166,35,.12)}
.chip{position:absolute;left:0;top:0;width:30px;height:20px;border-radius:6px;background:rgba(255,255,255,.3);
  box-shadow:0 4px 10px rgba(0,0,0,.35),inset 0 1px 0 rgba(255,255,255,.45);will-change:transform;
  transition:transform .8s var(--ease-bar),background .4s,opacity .4s}
.chip.keep{background:var(--teal)} .chip.unzip{background:var(--cyan)} .chip.trash{background:var(--amber)} .chip.off{opacity:.45}
.chip.new{animation:chipIn .5s var(--spring-soft) backwards}
@keyframes chipIn{from{opacity:0;transform:translate(115px,-24px) scale(.6)}}
.pic.bare{height:116px} .pic.bare .legend{top:100px}
.legend{position:absolute;left:0;top:246px;width:262px;display:flex;justify-content:center;gap:14px;font-size:11px;line-height:14px;color:var(--muted)}
.legend i{display:inline-block;width:10px;height:7px;border-radius:2px;margin-right:5px;background:var(--c)}

/* ---------- Overview ---------- */
.glass{position:relative;border-radius:var(--r-panel);background:var(--glass-1);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.2),0 18px 44px rgba(0,0,0,.26)}
.label.amber{color:var(--amber-text)}
.flow{position:relative;display:grid;grid-template-columns:minmax(170px,220px) 1fr minmax(190px,250px);align-items:center;min-height:250px;margin-bottom:16px}
.flow > svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none;overflow:visible}
.flow > svg path{fill:none;stroke:rgba(255,255,255,.22);stroke-width:2;stroke-dasharray:4 8}
.ov-card{display:flex;flex-direction:column;gap:5px;padding:16px;border-radius:22px;min-width:0}
.ov-card b{font-size:15px}
.ov-card .big{font-size:20px}
.ov-card .small{font-size:12px;color:var(--muted)}
.ov-card .mono.small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ov-status{font-size:12px;line-height:1.4;color:var(--teal)}
.ov-status.amber{color:var(--amber-text)} .ov-status.rose{color:var(--rose-text)}
.ov-to{display:flex;flex-direction:column;gap:26px}
.node{position:relative;width:96px;height:96px;border-radius:28px;justify-self:center;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;
  font-size:11px;font-weight:700;background:var(--glass-3);box-shadow:inset 0 1px 0 rgba(255,255,255,.3)}
/* The glow breathes on its own layer: only its opacity changes. */
.node::before{content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none;
  box-shadow:0 0 50px rgba(46,211,183,.5),inset 0 1px 0 rgba(255,255,255,.4);opacity:0;will-change:opacity;animation:breathe 2.4s ease-in-out infinite}
@keyframes breathe{50%{opacity:1}}
.flow.still .node::before{animation:none}
.flow.preview .node::before{box-shadow:0 0 50px rgba(245,166,35,.45),inset 0 1px 0 rgba(255,255,255,.4)}
/* Travelling dots: moved with transform keyframes from the script (Web Animations API). */
.pk{position:absolute;left:0;top:0;width:12px;height:12px;border-radius:50%;background:var(--teal);box-shadow:0 0 16px var(--teal);
  opacity:0;pointer-events:none;will-change:transform,opacity}
.pk.cyan{background:var(--cyan);box-shadow:0 0 16px var(--cyan)} .pk.amber{background:var(--amber);box-shadow:0 0 16px var(--amber)}
.gauges{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin-bottom:14px}
.gauge{padding:16px;display:flex;flex-direction:column;gap:8px;border-radius:var(--r-card)}
.gauge span{font-size:12px;color:var(--muted)}
.gauge b{font:700 26px/30px var(--mono)}
.gauge small{font-size:11.5px;line-height:15px;min-height:30px;color:var(--muted)}
.why-row{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:12px;padding:10px 4px;border-top:1px solid var(--line)}
.why-row:first-child{border-top:0}
.why-row .names{display:flex;align-items:center;gap:8px;min-width:0}
.why-row .names span{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:13px}
.why-row .names .new{font-weight:700}
.why-row .reason{font-size:12px;color:var(--muted);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.why-row .reason .path{font-family:var(--mono);color:var(--cyan)}
.why-row time{font-size:12px;color:var(--muted);white-space:nowrap}
@container (max-width:600px){ .gauges{grid-template-columns:repeat(2,minmax(0,1fr))} }
#p-overview{container-type:inline-size}

/* ---------- Live, the mode control and the paused state ---------- */
.status.grey{color:var(--soft)} .status.grey .dot{background:var(--grey)} .status.grey .dot::after{display:none}
.ov-status.grey{color:var(--soft)}
.flow.paused .node::before{animation:none}
.nav-sub{display:flex;flex-direction:column;gap:3px;margin:-2px 0 4px 39px;font-size:11.5px;color:var(--muted)}
.nav-sub div{display:flex;justify-content:space-between;padding-right:12px}
.nav-sub b{font:600 11.5px var(--mono);color:var(--text)}
.mode{display:flex;flex-direction:column;gap:7px;margin:auto 0 12px}
.mode small{font-size:11px;line-height:1.35;color:var(--muted);min-height:15px}
.mode + .safe{margin-top:0}
.seg{position:relative;display:grid;grid-template-columns:repeat(var(--n),minmax(0,1fr));padding:3px;border-radius:var(--r-pill);background:var(--well)}
.seg::before{content:"";position:absolute;top:3px;bottom:3px;left:3px;width:calc((100% - 6px) / var(--n));border-radius:var(--r-pill);
  background:var(--seg,rgba(46,211,183,.42));transform:translateX(calc(var(--i) * 100%));transition:transform .5s var(--spring),background .3s}
.seg button{all:unset;position:relative;cursor:pointer;height:28px;text-align:center;font-size:12px;font-weight:500;color:#fff}
.seg button[aria-pressed="true"]{font-weight:700}
.seg button[aria-disabled="true"]{opacity:.4;cursor:default}
.seg.preview{--seg:rgba(245,166,35,.42)} .seg.paused{--seg:rgba(255,255,255,.22)}
.lanes{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-bottom:14px}
.lane{padding:12px;display:flex;flex-direction:column;gap:8px;border-radius:22px;background:rgba(255,255,255,.04);min-height:260px;min-width:0}
.lane > header{display:flex;justify-content:space-between;align-items:center;height:22px;padding:0 4px;font-size:13px;font-weight:700}
.lane > header span{font-size:11px;font-weight:500;padding:2px 8px;border-radius:var(--r-pill);background:var(--glass-3)}
.lane > footer{margin-top:auto;padding:4px 4px 0;font-size:11px;line-height:1.4;color:var(--muted)}
.lane .none{padding:18px 4px;text-align:center;font-size:12px;color:var(--muted)}
.job{padding:12px;border-radius:var(--r-card);background:var(--glass-2);box-shadow:inset 0 0 0 1px rgba(255,255,255,.09);
  display:flex;flex-direction:column;gap:8px;transition:transform .45s var(--spring)}
.job:hover{transform:translateY(-2px)}
.job header{display:flex;align-items:center;justify-content:space-between;gap:8px}
.job header > :last-child{flex:none;white-space:nowrap;font:700 12px/16px var(--mono)}
.job .name{flex:1;min-width:0;font:700 12px/16px var(--mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.job .note{font-size:11px;line-height:14px;color:var(--muted)}
.job .to{font-size:11px;font-weight:600;color:var(--teal);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.job .to.amber{color:var(--amber-text)}
.job .row2{display:flex;align-items:center;justify-content:space-between;gap:8px;min-width:0}
.pop{animation:pop .5s var(--spring-soft)}
@keyframes pop{0%{opacity:0;transform:translateY(-10px) scale(.94)}60%{opacity:1;transform:translateY(1px) scale(1.01)}100%{transform:none}}
/* Thin bar: the fill grows with scaleX, the moving light is its own layer (translateX). */
.tbar{display:block;height:5px;border-radius:3px;background:var(--track);overflow:hidden}
.tbar b{display:block;position:relative;height:100%;width:100%;overflow:hidden;background:var(--pipe,var(--teal));transform:scaleX(var(--f,0));transform-origin:0 50%;
  transition:transform 1s linear}
.tbar.wait b{background:rgba(255,255,255,.6)}
.tbar.run b::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(232,251,255,.85),transparent);
  transform:translateX(-100%);will-change:transform;animation:sweep 1.4s linear infinite}
.preview-mode .tbar b{--pipe:var(--amber)}
.stages{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:5px}
.stage{display:flex;flex-direction:column;gap:5px;font-size:10.5px;color:var(--muted)}
.stage .tbar{height:4px}
.stage.done,.stage.now{color:var(--text)} .stage.now{font-weight:700}
.feed{display:flex;flex-direction:column;gap:9px}
.feed div{display:flex;align-items:center;gap:10px;font-size:12.5px;min-width:0}
.feed div::before{content:"";width:7px;height:7px;border-radius:50%;flex:none;background:var(--c,var(--teal))}
.feed b{font:700 12px var(--mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:45%}
.feed span{flex:1;min-width:0;color:var(--soft);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.feed time{font-size:11.5px;color:var(--muted);white-space:nowrap}
@container (max-width:640px){ .lanes{grid-template-columns:minmax(0,1fr)} .lane{min-height:0} }
#p-live{container-type:inline-size}
.lane > div[id]{display:flex;flex-direction:column;gap:8px}

/* ---------- toast (floats over the page, so it is solid) ---------- */
.toast{position:fixed;right:20px;bottom:20px;display:flex;align-items:center;gap:8px;padding:10px 14px;border-radius:12px;
  font-size:13px;background:var(--solid);color:var(--teal-text);
  box-shadow:inset 0 0 0 1px rgba(46,211,183,.5),0 16px 40px rgba(0,0,0,.5);
  transform:translateY(14px) scale(.96);opacity:0;pointer-events:none;
  transition:transform .45s var(--spring),opacity .25s;max-width:520px}
.toast.show{transform:none;opacity:1}
.toast.err{box-shadow:inset 0 0 0 1px rgba(255,94,126,.55),0 16px 40px rgba(0,0,0,.5);color:#ffd3dc}
.toast svg{color:var(--teal)} .toast.err svg{color:var(--rose)}

/* ---------- rules ---------- */
#p-rules{container-type:inline-size}
.rb{display:grid;grid-template-columns:288px minmax(0,1fr);gap:14px;align-items:start}
@container (max-width:839px){.rb{grid-template-columns:minmax(0,1fr)}}
.rb .card{margin-bottom:0}
.rb-side{padding:14px 12px;display:flex;flex-direction:column;gap:6px}
.rb-side .hint{padding:0 6px;margin:0 0 4px}
.rb-rule{display:flex;align-items:center;gap:3px;min-height:52px;padding-right:6px;border-radius:var(--r-row);
  box-shadow:inset 0 0 0 1px transparent;transition:box-shadow .25s,background .25s}
.rb-rule:hover{background:var(--glass-2)}
.rb-rule.sel{background:var(--glass-2);box-shadow:inset 0 0 0 1px rgba(46,211,183,.7)}
.rb-pick{all:unset;cursor:pointer;flex:1;min-width:0;display:flex;align-items:center;gap:9px;min-height:50px;padding:6px 4px 6px 10px;border-radius:13px}
.rb-n{flex:none;width:22px;height:22px;border-radius:50%;display:grid;place-items:center;font:800 11px var(--ui);background:var(--glass-3);color:var(--text)}
.rb-n.win{background:var(--teal);color:var(--on-accent)}
.rb-t{flex:1;min-width:0;display:flex;flex-direction:column;gap:2px}
.rb-t b,.rb-t small{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rb-t b{font-size:13px;font-weight:600;line-height:17px}
.rb-t small{font-size:11.5px;line-height:15px;color:var(--muted)}
.rb-t small.win{color:var(--teal);font-weight:700} .rb-t small.also{color:var(--amber-text);font-weight:600}
.rb-mv,.rb-x{all:unset;cursor:pointer;flex:none;width:26px;height:26px;border-radius:8px;display:grid;place-items:center;
  background:var(--glass-3);transition:transform .45s var(--spring),background .2s}
.rb-mv:hover,.rb-x:hover{background:var(--glass-4)} .rb-mv:active,.rb-x:active{transform:scale(.92)}
.rb-mv[aria-disabled="true"]{opacity:.35;pointer-events:none}
.rb-x{background:transparent;width:24px;height:24px;color:var(--muted)}
.rb-rule.else{min-height:48px;gap:9px;padding:6px 10px;border:1px dashed rgba(255,255,255,.22);box-shadow:none}
.rb-side .acts{display:flex;gap:8px;padding-top:8px;margin-top:4px;border-top:1px solid var(--line)}
.rb-side .acts .btn{flex:1;justify-content:center}
.rb-note{font-size:11.5px;color:var(--muted);padding:4px 6px 0;line-height:1.45}
.rb-main{min-width:0;display:flex;flex-direction:column;gap:12px}
.rb-headline{display:flex;align-items:center;gap:10px;min-height:34px}
.rb-headline h2{margin:0;min-width:0;font-size:19px;font-weight:800;letter-spacing:-.02em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rb-headline .pos{flex:none;font-size:12px;color:var(--muted)}
.rb-headline .seg{margin-left:auto;flex:none;width:160px}
.rb-anim{animation:rise .35s var(--ease-out)}
.rb-line{display:flex;align-items:center;gap:8px;min-height:30px;padding:5px 0}
.rb-line + .rb-line,.rb-cond + .rb-cond{border-top:1px solid var(--line)}
.rb-line > span:first-child,.rb-cond > span:first-child{flex:none;width:124px;font-size:12.5px;font-weight:600}
.rb-cond{display:flex;align-items:flex-start;gap:8px;padding:6px 0}
.rb-cond > span:first-child{padding-top:4px}
.rb-vals{flex:1;min-width:0;display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.val{display:inline-flex;align-items:center;gap:3px;max-width:100%;height:24px;padding:0 3px 0 9px;border-radius:8px;
  background:rgba(255,255,255,.11);font:11.5px var(--mono)}
.val > span{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.val button{all:unset;cursor:pointer;flex:none;width:18px;height:18px;border-radius:5px;display:grid;place-items:center;transition:background .2s}
.val button:hover{background:rgba(255,255,255,.2)}
.rb-in{all:unset;box-sizing:border-box;flex:1;min-width:110px;height:26px;padding:0 9px;border-radius:8px;font:11.5px var(--mono);color:var(--text);
  background:var(--well);box-shadow:inset 0 0 0 1px var(--line2);user-select:text;transition:box-shadow .2s}
.rb-in:focus{box-shadow:inset 0 0 0 1px rgba(46,211,183,.75),0 0 0 3px rgba(46,211,183,.18)}
.rb-in::placeholder{color:var(--dim)}
.rb-in.num{flex:none;width:86px;min-width:0;text-align:center}
select.rb-in{flex:none;cursor:pointer;padding-right:26px;appearance:none;-webkit-appearance:none;
  background:var(--well) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%23a9b3cc' stroke-width='1.75' stroke-linecap='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E") no-repeat right 8px center}
select.rb-in option{background:var(--solid);color:var(--text)}
.rb-unit{font-size:12px;color:var(--muted)}
.rb-line .seg{flex:none;width:240px}
.rb-fields{display:flex;flex-wrap:wrap;gap:6px;padding:0 0 4px 132px}
.rb-fields button{all:unset;cursor:pointer;font:11px var(--mono);color:var(--teal);padding:2px 7px;border-radius:6px;background:var(--teal-d)}
.rb-fields button:hover{background:var(--teal-tint)}
.rb-yaml{margin:0;padding:12px 14px;border-radius:12px;background:var(--well);font:12px/20px var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;user-select:text}
.rb-yaml .k{color:var(--teal)}
.rb-test{margin-top:14px}
.rb-test .head2{display:flex;align-items:center;gap:10px}
.rb-test .head2 > div{flex:1;min-width:0}
.rb-file{display:flex;flex-direction:column;gap:2px;margin-top:12px;min-width:0}
.rb-file b{font:600 12.5px var(--mono);overflow-wrap:anywhere}
.rb-file small{font-size:12px;color:var(--muted)}
.rb-why{margin:10px 0 0;font-size:12.5px;line-height:1.55;color:var(--soft)}
.rb-why b{color:var(--text)}

/* ---------- keyboard focus (the page had none, because all:unset removes it) ---------- */
.nav button:focus-visible,.btn:focus-visible,.sw:focus-visible,.cu-row input:focus-visible,
.seg button:focus-visible,.val button:focus-visible,.tick:focus-visible,.rb-pick:focus-visible,.rb-mv:focus-visible,.rb-x:focus-visible,.rb-fields button:focus-visible{outline:2px solid var(--teal);outline-offset:2px}

/* ---------- less motion ---------- */
@media (prefers-reduced-motion:reduce){
  body::before,body::after,.app::before,.dot::after,.page.on,.bar-fill::after,.loading i{animation:none}
  .btn,.nav button,.sw::after,.toast,.bar-fill,.item,.cu-row,.chip,.slot,.check,.check i{transition:none}
  .chip.new,.node::before,.tbar.run b::after,.pop{animation:none}
  .tbar b,.job,.seg::before{transition:none}
  .rb-rule,.rb-mv,.rb-x,.rb-anim{transition:none;animation:none}
}
/* ------------------------------------------------------------------ what's new */
.news{width:min(520px,86vw);max-height:80vh;padding:20px 22px;border:1px solid var(--line2);border-radius:var(--r-panel);
  background:#101626;color:var(--text);box-shadow:0 30px 80px rgba(0,0,0,.5)}
.news[open]{display:flex;flex-direction:column;gap:14px}
.news::backdrop{background:rgba(4,6,11,.6)}
.news h2{font-size:17px;margin:0}
.news dl{margin:0;overflow-y:auto;display:grid;gap:12px}
.news dt{font-weight:600;font-size:13.5px}
.news dd{margin:2px 0 0;font-size:13px;line-height:1.5;color:var(--soft)}
.news .btn{align-self:flex-end}
</style></head>
<body>
<svg width="0" height="0" style="position:absolute">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2ed3b7"/><stop offset="1" stop-color="#72ceff"/></linearGradient>
  </defs>
  <symbol id="i-mark" viewBox="0 0 24 24"><path d="M3.5 8.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" fill="none" stroke="url(#g)" stroke-width="1.75" stroke-linejoin="round"/><path d="M12 10.5v5m-2.3-2.2L12 15.6l2.3-2.3" fill="none" stroke="url(#g)" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="i-gauge" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M4 17a8 8 0 1 1 16 0"/><path d="m12 17 4-5"/><circle cx="12" cy="17" r="1"/></symbol>
  <symbol id="i-pulse" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l2.5-6 5 12 2.5-6h4"/></symbol>
  <symbol id="i-list" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M8 6h12M8 12h12M8 18h12"/><circle cx="4" cy="6" r=".9"/><circle cx="4" cy="12" r=".9"/><circle cx="4" cy="18" r=".9"/></symbol>
  <symbol id="i-sliders" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/></symbol>
  <symbol id="i-chip" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="6" width="12" height="12" rx="2.5"/><path d="M9.5 3v3M14.5 3v3M9.5 18v3M14.5 18v3M3 9.5h3M3 14.5h3M18 9.5h3M18 14.5h3"/><path d="m10 14 1.2-4h1.6L14 14m-3.4-1.3h2.8"/></symbol>
  <symbol id="i-funnel" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round"><path d="M4 5h16l-6.2 7.6V19l-3.6-1.8v-4.6z"/></symbol>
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
      <button data-tab="overview" class="on" aria-current="page"><svg width="17" height="17"><use href="#i-gauge"/></svg>Overview</button>
      <button data-tab="live"><svg width="17" height="17"><use href="#i-pulse"/></svg>Live</button>
      <div class="nav-sub" id="liveSub" hidden></div>
      <button data-tab="activity"><svg width="17" height="17"><use href="#i-list"/></svg>Activity log<span class="count" id="count">0</span></button>
      <button data-tab="cleanup"><svg width="17" height="17"><use href="#i-sparkle"/></svg>Clean up</button>
      <button data-tab="rules"><svg width="17" height="17"><use href="#i-funnel"/></svg>Rules</button>
      <button data-tab="ai"><svg width="17" height="17"><use href="#i-chip"/></svg>AI renaming<span class="tag">LOCAL</span></button>
      <button data-tab="general"><svg width="17" height="17"><use href="#i-sliders"/></svg>General</button>
      <button data-tab="about"><svg width="17" height="17"><use href="#i-info"/></svg>About</button>
    </nav>
    <div class="mode"><span class="label">Mode</span>
      <div class="seg" id="modeSeg" style="--n:3;--i:0" role="group" aria-label="Mode">
        <button data-mode="auto" aria-pressed="true">Auto</button><button data-mode="preview" aria-pressed="false">Preview</button><button data-mode="pause" aria-pressed="false">Pause</button></div>
      <small id="modeNote"></small></div>
    <div class="safe">
      <div class="k">SAFETY GUARANTEE</div>
      <div class="t">Trash-Only + Full Undo</div>
      <div class="z"><svg width="14" height="14"><use href="#i-shield"/></svg>Zero Cloud Uploads</div>
    </div>
  </aside>

  <main class="main">
    <div class="top pywebview-drag-region">
      <div class="status teal" id="status"><span class="dot"></span><span id="statusText">WATCHING ~/Downloads</span></div>
      <div class="grow pywebview-drag-region"></div>
      <button class="btn" id="rulesBtn"><svg width="15" height="15"><use href="#i-file"/></svg>Open rules.yaml</button>
      <button class="btn primary idle" id="saveBtn"><svg width="15" height="15"><use href="#i-check"/></svg>Save Changes</button>
    </div>

    <div class="content">
      <!-- ================= Overview ================= -->
      <section class="page on" id="p-overview">
        <div class="head"><div><h1>Overview</h1>
          <p class="sub">Where your downloads go, and what TidyDrop did with them.</p></div></div>
        <div class="flow still" id="ovFlow">
          <svg aria-hidden="true"></svg>
          <span class="pk" data-to="0"></span><span class="pk cyan" data-to="0"></span><span class="pk amber" data-to="1"></span>
          <div class="glass from ov-card"><span class="label">The inbox</span><b class="big" id="ovFolderName">Downloads</b>
            <span class="mono small" id="ovFolder">~/Downloads</span><span class="ov-status" id="ovStatus" role="status"></span></div>
          <div class="node"><svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="#2ed3b7" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v10"/><path d="m8 9 4 4 4-4"/><path d="M4 15v4h16v-4"/></svg>TidyDrop</div>
          <div class="ov-to">
            <div class="glass to ov-card"><span class="label teal">Keepers</span><b>Clear names, clean folders</b><span class="small" id="ovKeep"></span></div>
            <div class="glass to ov-card"><span class="label amber">Clutter</span><b id="ovClutterTitle">To the Trash, never deleted</b><span class="small" id="ovClutter"></span></div>
          </div>
        </div>
        <div class="gauges" id="ovGauges"></div>
        <div class="card"><h2>Why each file went where</h2><p class="hint">The newest files TidyDrop sorted, and the reason for each.</p>
          <div id="ovWhy"></div></div>
      </section>

      <!-- ================= Live ================= -->
      <section class="page" id="p-live">
        <div class="head"><div><h1>Live</h1><p class="sub" id="lvSub">What is arriving, being sorted, and done.</p></div></div>
        <div class="callout warn" id="lvOff" hidden style="margin:0 0 14px"><svg width="18" height="18"><use href="#i-alert"/></svg>
          <div>TidyDrop is not running, so nothing is being watched. Open it from Applications or the Start menu.</div></div>
        <div class="lanes" id="lvLanes">
          <div class="lane"><header>Settling<span id="lvSetN">0</span></header><div id="lvSet"></div><footer id="lvSetFoot"></footer></div>
          <div class="lane"><header>Sorting<span id="lvSortN">0</span></header><div id="lvSort"></div><footer id="lvSortFoot"></footer></div>
          <div class="lane"><header>Sorted today<span id="lvDoneN">0</span></header><div id="lvDone" class="feed-cards"></div>
            <footer>Undo puts a file back exactly where it was.</footer></div>
        </div>
        <div class="card"><h2>Just happened</h2><p class="hint">Since this window opened, plus the latest from the activity log.</p><div class="feed" id="lvFeed"></div><div class="sr" id="lvSay" role="status" aria-live="polite"></div></div>
      </section>

      <!-- ================= Activity ================= -->
      <section class="page" id="p-activity">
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
        <div class="wiz">
          <div class="card wiz-rail">
            <div class="pic" aria-hidden="true">
              <div class="pile"><b>Downloads</b><small id="cuPileNote">Not scanned yet</small></div>
              <div id="cuSlots"></div>
              <div id="cuChips"></div>
              <div class="legend"><span><i style="--c:var(--teal)"></i>Sort</span><span><i style="--c:var(--cyan)"></i>Unzip</span><span><i style="--c:var(--amber)"></i><span id="cuTrashLabel">To the Trash</span></span></div>
            </div>
            <div class="rail-side">
              <span class="state" id="cuState" role="status">Not scanned yet</span>
              <div class="checks" id="cuChecks"></div>
            </div>
          </div>
          <div class="card wiz-step">
            <span class="label teal" id="cuStepN">Step 1 of 4</span>
            <h1 id="cuTitle">Sort what was already there</h1>
            <p class="body" id="cuBody"></p>
            <div id="cuPanel"></div>
            <div class="why"><b>Why: </b><span id="cuWhy"></span></div>
            <div class="wiz-nav">
              <button class="btn" id="cuBack">Back</button><span class="grow"></span>
              <button class="btn primary" id="cuNext"><span id="cuNextText">Scan Downloads</span></button>
            </div>
          </div>
        </div>
      </section>

      <!-- ================= General ================= -->
      <!-- ================= Rules ================= -->
      <section class="page" id="p-rules">
        <div class="head"><div><h1>Rules</h1>
          <p class="sub">Where each kind of file goes. Rules are checked top to bottom, and the first one whose conditions all match wins.</p></div>
          <div class="grow"></div>
          <button class="btn small" id="rbReload"><svg width="14" height="14"><use href="#i-refresh"/></svg>Reload</button></div>
        <div class="callout err" id="rbErr" hidden style="margin:0 0 14px"><svg width="18" height="18"><use href="#i-alert"/></svg><div id="rbErrText"></div></div>
        <div class="rb" id="rbBody">
          <div class="card rb-side">
            <p class="hint">Checked top to bottom. Select a rule to change it or move it.</p>
            <div id="rbRows"></div>
            <div class="rb-rule else"><span class="rb-n" id="rbElseN"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M6 12h12"/></svg></span>
              <span class="rb-t"><b>Everything else</b><small id="rbElseSub">goes to its category folder</small></span></div>
            <div class="acts"><button class="btn small" id="rbAdd"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>New rule</button></div>
            <div class="rb-note" id="rbComments" hidden></div>
          </div>
          <div class="rb-main">
            <div class="card empty" id="rbNone" hidden><h3>No rules yet</h3><p>Every file goes to its category folder. Add a rule to send some files somewhere else.</p></div>
            <div id="rbEdit">
              <div class="rb-headline"><h2 id="rbTitle"></h2><span class="pos" id="rbPos"></span>
                <div class="seg" id="rbView" style="--n:2;--i:0" role="group" aria-label="View">
                  <button data-view="builder" aria-pressed="true">Builder</button><button data-view="yaml" aria-pressed="false">YAML</button></div></div>
              <div id="rbBuilder" style="display:flex;flex-direction:column;gap:12px;margin-top:12px">
                <div class="card">
                  <div class="rb-line"><span>Name</span><input class="rb-in" id="rbName" spellcheck="false" aria-label="Rule name" placeholder="Invoices and receipts">
                    <button class="btn small" id="rbDel"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4.5h6V7M6.5 7l1 12.5h9l1-12.5"/></svg>Delete rule</button></div>
                </div>
                <div class="card">
                  <span class="label teal">When all of these are true</span>
                  <div id="rbConds" style="margin-top:6px"></div>
                  <div class="rb-line"><span></span><select class="rb-in" id="rbAddCond" aria-label="Add a condition"></select></div>
                  <div class="callout warn" id="rbAll" hidden><svg width="18" height="18"><use href="#i-alert"/></svg><div>With no conditions this rule matches every file, so no rule below it is ever reached.</div></div>
                </div>
                <div class="card">
                  <span class="label teal">Then</span>
                  <div class="rb-line" style="margin-top:6px"><span>Move to</span><input class="rb-in" id="rbMove" spellcheck="false" aria-label="Move to folder" placeholder="{category}"><span class="rb-unit" id="rbInside">inside Downloads</span></div>
                  <div class="rb-fields" aria-label="Insert a field"><button data-field="{category}">{category}</button><button data-field="{year}">{year}</button><button data-field="{month}">{month}</button><button data-field="{source}">{source}</button></div>
                  <div class="rb-line"><span>Name</span>
                    <div class="seg" id="rbRename" style="--n:3;--i:0" role="group" aria-label="Name">
                      <button data-rn="clean" aria-pressed="true">Clean</button><button data-rn="orig" aria-pressed="false">Original</button><button data-rn="custom" aria-pressed="false">Custom</button></div>
                    <span class="rb-unit" id="rbRenameNote"></span></div>
                  <div class="rb-line" id="rbTplLine" hidden><span></span><input class="rb-in" id="rbTpl" spellcheck="false" aria-label="Name template" placeholder="{date} {source} {title}"></div>
                  <div class="rb-line"><span id="rbExpireLabel">Trash after</span>
                    <div class="seg" id="rbExpire" style="--n:2;--i:0;width:160px" role="group" aria-label="Trash after">
                      <button data-ex="never" aria-pressed="true">Never</button><button data-ex="days" aria-pressed="false">Days</button></div>
                    <input class="rb-in num" id="rbDays" type="number" min="1" step="1" aria-label="Days before the Trash" hidden><span class="rb-unit" id="rbDaysUnit" hidden>days</span></div>
                </div>
              </div>
              <div id="rbYamlBox" class="card" hidden style="margin-top:12px">
                <pre class="rb-yaml" id="rbYaml"></pre>
                <p class="hint" style="margin:10px 0 0">This is what the builder writes to rules.yaml. TidyDrop reads the file again a couple of seconds after it is saved, with no restart.</p>
              </div>
            </div>
          </div>
        </div>
        <div class="card rb-test" id="rbTest">
          <div class="head2"><div><h2>Test a file</h2><p class="hint" style="margin:0">Choose any file to see which rule it meets and where it would go. Nothing is moved. Unsaved changes are included.</p></div>
            <button class="btn small" id="rbPick"><svg width="14" height="14"><use href="#i-file"/></svg>Choose a file</button></div>
          <div id="rbResult"></div>
        </div>
      </section>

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
            <span class="to" id="preview"></span></div>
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
            <input class="input" id="ai_model" list="models" spellcheck="false">
            <button class="btn small" id="findModels"><svg width="14" height="14"><use href="#i-refresh"/></svg>Find models</button></div>
          <datalist id="models"></datalist>
          <div class="field"><label for="ai_timeout">Time limit</label>
            <div class="inline"><input class="input num" id="ai_timeout" inputmode="numeric">seconds <span style="color:var(--dim)">(the first request loads the model)</span></div><span></span></div>
          <div style="display:flex;align-items:center;gap:12px;margin-top:6px">
            <button class="btn" id="testAi"><svg width="14" height="14"><use href="#i-play"/></svg>Test on scan0001.pdf</button>
            <span id="aiBusy" style="display:none" class="loading"><i></i><i></i><i></i><span style="color:var(--muted);font-size:12px;margin-left:6px">Asking the model</span></span>
          </div>
          <div id="aiOut"></div>
        </div>
      </section>
    </div>
  </main>
</div>
<div class="toast" id="toast"><svg width="16" height="16"><use href="#i-check"/></svg><span id="toastText">Saved</span></div>

<dialog class="news" id="news" aria-labelledby="newsTitle">
  <h2 id="newsTitle"></h2>
  <dl id="newsList"></dl>
  <button class="btn primary" id="newsOk" autofocus>Continue</button>
</dialog>
<script>
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let S = null, saved = "", busy = false;

function ready(){ return new Promise(r => { if (window.pywebview && window.pywebview.api) r(); else window.addEventListener("pywebviewready", () => r(), {once:true}); }); }
async function api(name, ...args){ await ready(); return window.pywebview.api[name](...args); }

/* ---------- tabs ---------- */
$$(".nav button").forEach(b => b.onclick = () => show(b.dataset.tab));
function show(tab){
  $$(".nav button").forEach(b => { const on = b.dataset.tab === tab; b.classList.toggle("on", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
  $$(".page").forEach(p => p.classList.toggle("on", p.id === "p-" + tab));
  try { localStorage.setItem("tab", tab); } catch(e) {}
  if (tab === "overview" && S){ requestAnimationFrame(layoutFlow); loadSummary(); }
  if (tab === "rules" && S && (!RB.loaded || !rbDirty())) rbLoad(RB.loaded);
  if (tab === "live" && S){ renderLive(); pollLive(); }
  else if (typeof OV !== "undefined"){ OV.anims.forEach(a => a.cancel()); OV.anims = []; }
}

/* segmented controls: arrow keys move the choice, as in a native control */
document.addEventListener("keydown", e => {
  if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
  const b = e.target.closest && e.target.closest(".seg button"); if (!b) return;
  const all = [...b.parentElement.querySelectorAll("button")].filter(x => x.getAttribute("aria-disabled") !== "true" && !x.hidden);
  const next = all[(all.indexOf(b) + (e.key === "ArrowRight" ? 1 : all.length - 1)) % all.length];
  if (next && next !== b){ e.preventDefault(); next.click(); next.focus(); }
});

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
    ai: { enabled: swGet("ai.enabled"), pictures_and_videos: swGet("ai.pictures_and_videos"), url: $("#ai_url").value, model: $("#ai_model").value, timeout_seconds: n("ai_timeout") }
  };
}
const snapshot = () => JSON.stringify(collect());
function changed(){
  $("#saveBtn").classList.toggle("idle", snapshot() === saved && !rbDirty());
  status(); schedulePreview();
}
$$(".input").forEach(el => el.addEventListener("input", changed));
$("#duplicates").addEventListener("change", changed);

/* ---------- status pill ---------- */
function status(){
  const el = $("#status"), txt = $("#statusText");
  el.classList.remove("teal","amber","rose");
  if (!S) return;
  el.classList.remove("grey");
  if (!S.running){ el.classList.add("rose"); txt.textContent = "NOT RUNNING"; el.title = "Open TidyDrop from the Start menu / Applications to start sorting"; }
  else if (LV.data && LV.data.paused){ el.classList.add("grey"); txt.textContent = "PAUSED"; el.title = "New downloads wait until you choose Auto"; }
  else if (swGet("dry_run")){ el.classList.add("amber"); txt.textContent = "PREVIEW MODE (DRY RUN)"; el.title = "Files are not moved. The Activity log shows where they would go"; }
  else { el.classList.add("teal"); txt.textContent = "WATCHING " + S.watchDisplay; el.title = ""; }
  renderOverview();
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
  $("#count").textContent = items.filter(i => !i.undone && !i.preview).length;
  ovActivity(items); lvActivity(items);
  const list = $("#list");
  if (!items.length){
    list.innerHTML = `<div class="card empty"><div class="ic"><svg width="26" height="26"><use href="#i-mark"/></svg></div>
      <h3>Nothing organized yet</h3><p>Download any file and TidyDrop will rename it and sort it into the right folder. It shows up here, with Undo.</p></div>`;
    return;
  }
  list.innerHTML = items.map(i => {
    const [label, cls] = i.preview ? ["preview", "dup"] : BADGE[i.kind] || [i.kind, ""];
    return `<div class="item ${i.undone ? "undone" : ""}${i.preview ? " preview" : ""}" data-id="${esc(i.id)}"${i.preview ? ` title="Preview mode: nothing was moved. This is where it would have gone."` : ""}>
      <div class="body">
        <div class="names"><span class="old" title="${esc(i.file)}">${esc(i.file)}</span>
          <svg class="arrow" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg>
          <span class="new" title="${esc(i.newName)}">${esc(i.newName)}</span></div>
        <div class="meta">${i.folder ? `<span class="path">${esc(i.folder)}</span>` : ""}
          <span class="badge ${cls}">${esc(label)}</span>
          ${i.rule && !["Duplicate","Unzipped","Expired"].includes(i.rule) ? `<span>${esc(i.rule.replace("Category: ", ""))}</span>` : ""}
          ${i.preview ? `<span style="color:var(--amber-text)">Nothing moved</span>` : ""}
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
    const rules = rbDirty(), settings = snapshot() !== saved || !rules;
    let warning = "";
    if (settings){
      const r = await api("save_settings", collect());
      if (!r.ok){ toast(r.error, true); return; }
      saved = snapshot(); warning = r.warning || "";
    }
    if (rules){
      const r = await rbSave();
      if (!r.ok){ changed(); toast(r.error, true); return; }
    }
    changed();
    toast(warning || (rules && !settings ? "Rules saved. TidyDrop reads them again within a couple of seconds."
      : rules ? "Settings and rules saved. TidyDrop uses them within a few seconds."
      : "Saved. TidyDrop uses the new settings within a few seconds."), !!warning);
  } finally { busy = false; }
}
$("#saveBtn").onclick = save;
document.addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s"){ e.preventDefault(); save(); } });

/* ---------- clean up: four steps ----------
   Everything shown comes from scan_downloads, cleanup_progress, apply_cleanup, undo_cleanup and
   last_cleanup. Nothing runs on a timer except the progress poll while the app is working. */
const KIND = {move:["sort",""], duplicate:["duplicate","dup"], unzip:["safe unzip","zip"], installer:["installer","exp"]};
const fmtSize = b => b >= 1073741824 ? (b/1073741824).toFixed(1)+" GB" : b >= 1048576 ? (b/1048576).toFixed(1)+" MB" : Math.max(1, Math.round(b/1024))+" KB";
const plural = (n, word) => n + " " + word + (n === 1 ? "" : "s");
const trashName = () => (S && S.trashName) || "Trash";
const CU = {step: 1, phase: "idle", prog: null, folder: "~/Downloads", plan: null, items: [], result: null, undo: null,
            error: "", last: null, poll: null, boxes: [], chips: []};
const CU_WHY = [
  "On its own, TidyDrop only handles new downloads. This is for the pile that built up before you installed it.",
  "A preview first means no surprises. You see every move before it happens.",
  "You stay in charge. TidyDrop only touches what is ticked.",
  "Every move is written to a journal on this computer, so one click puts the whole cleanup back."];
const ARROW = `<svg class="arrow" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg>`;
const cuOn = () => CU.items.filter(i => i.on);
const cuWorking = () => CU.phase !== "idle";
const cuBar = text => `<div class="wiz-panel"><div class="wiz-count"><span id="cuBusyText">${esc(text)}</span><b id="cuBusyCount"></b></div>
  <div class="bar-track"><div class="bar-fill" id="cuBar"></div></div></div>`;

function cuUndoRow(last, id, label){
  return `<div class="wiz-undo"><div class="txt"><div>${label}</div><small>Puts every file back where it was.</small></div>
    <button class="btn small" id="${id}"><svg width="14" height="14"><use href="#i-undo"/></svg>Undo entire cleanup</button></div>`;
}

/* What each step and state shows: title, body, panel, buttons. */
function cuView(){
  const n = CU.items.length, on = cuOn().length, tn = trashName();
  if (CU.step === 1) return {
    title: "Sort what was already there",
    body: "Sort the files that were already there before TidyDrop. You see a preview first: nothing moves until you click Clean up.",
    panel: `<div class="wiz-panel"><div class="wiz-folder"><svg width="18" height="18"><use href="#i-folder"/></svg>
        <span class="mono" id="cuFolder">${esc(CU.folder)}</span><small>${CU.plan ? "Last scan: " + plural(n, "loose file") : "Not scanned yet"}</small></div>
      <div class="stats"><span class="stat teal">Preview first</span><span class="stat">${esc(tn)} only</span><span class="stat">Undo the whole cleanup</span></div>
      ${CU.error ? `<div class="callout warn"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${esc(CU.error)}</div></div>` : ""}
      ${CU.last ? cuUndoRow(CU.last, "cuUndoLast", `Last cleanup: ${plural(CU.last.count, "item")}, ${esc(ago(CU.last.ts))}`) : ""}</div>`,
    next: "Scan Downloads", go: cuScan,
    after(){ const b = $("#cuUndoLast"); if (b) b.onclick = () => cuUndo(CU.last.batch, false); }};

  if (CU.step === 2 && CU.phase === "scanning") return {
    title: "Reading your Downloads", body: "Nothing is moved yet.", panel: cuBar("Starting"),
    next: "Scanning...", nextOff: true, back: true, backOff: true};

  if (CU.step === 2 && !n) return {
    title: "Already tidy",
    body: `There are no loose files in ${esc(CU.folder)}. New downloads are sorted automatically.`,
    panel: "", next: "Scan again", go: cuScan, back: true};

  if (CU.step === 2){
    const by = {}; let size = 0;
    CU.items.forEach(i => { size += i.size; if (i.kind !== "duplicate"){ const k = i.folder.split("/")[0]; by[k] = (by[k]||0) + 1; } });
    const dups = CU.items.filter(i => i.kind === "duplicate").length, zips = CU.items.filter(i => i.kind === "unzip").length,
          inst = CU.items.filter(i => i.kind === "installer").length;
    return {
      title: "The plan is ready", body: "Nothing has moved yet. This is only the plan.",
      panel: `<div class="wiz-panel"><h2>${plural(n, "loose file")} · ${fmtSize(size)}</h2>
        <div class="stats">
          ${Object.entries(by).sort((a,b) => b[1]-a[1]).map(([k,c]) => `<span class="stat cyan">${esc(k)} <b>${c}</b></span>`).join("")}
          ${dups ? `<span class="stat amber">Duplicates to ${esc(tn)} <b>${dups}</b></span>` : ""}
          ${zips ? `<span class="stat teal">Archives to unzip <b>${zips}</b></span>` : ""}
          ${inst ? `<span class="stat">Old installers <b>${inst}</b></span>` : ""}
        </div>
        ${CU.plan && CU.plan.aiNote ? `<p class="hint">Names are shown without AI; with AI renaming on, documents, pictures and videos may get even better names.</p>` : ""}</div>`,
      next: "Review the files", go: () => cuGo(3), back: true};
  }

  if (CU.step === 3){
    const shown = CU.items.slice(0, 600);
    return {
      title: "Here is what would happen", body: "Untick anything you want to leave where it is.",
      panel: `<div class="wiz-panel"><div class="cu-tools"><button class="btn small" id="cuAll">Select all</button>
          <button class="btn small" id="cuNone">Select none</button><span class="grow"></span>
          <span id="cuTicked" style="color:var(--muted);font-size:12px"></span></div>
        <div class="cu-list">${shown.map((i, k) => {
          const [label, cls] = KIND[i.kind] || [i.kind, ""], renamed = i.newName !== i.file;
          return `<label class="cu-row${i.on ? "" : " off"}" data-n="${k}"><input type="checkbox"${i.on ? " checked" : ""}>
            <div><div class="names"><span class="${renamed || i.kind === "duplicate" ? "old" : "new"}" title="${esc(i.file)}">${esc(i.file)}</span>
              ${i.kind !== "duplicate" && renamed ? ARROW + `<span class="new" title="${esc(i.newName)}">${esc(i.newName)}</span>` : ""}</div>
              <div class="meta"><span class="path">${esc(i.folder)}</span><span class="badge ${cls}">${esc(label)}</span>
                ${i.note ? `<span>${esc(i.note)}</span>` : ""}<span>${fmtSize(i.size)}</span></div></div><span></span></label>`; }).join("")}
          ${n > shown.length ? `<p class="hint" style="text-align:center">and ${n - shown.length} more (all included)</p>` : ""}</div></div>`,
      next: on ? "Clean up " + plural(on, "file") : "Nothing selected", nextOff: !on, go: cuApply, back: true,
      after(){
        const set = all => { CU.items.forEach(i => i.on = all);
          $$(".cu-row").forEach(r => { r.classList.toggle("off", !all); r.querySelector("input").checked = all; }); cuTicked(); };
        $$(".cu-row input").forEach(cb => cb.onchange = () => {
          const row = cb.closest(".cu-row"); CU.items[+row.dataset.n].on = cb.checked; row.classList.toggle("off", !cb.checked); cuTicked(); });
        $("#cuAll").onclick = () => set(true); $("#cuNone").onclick = () => set(false); cuTicked();
      }};
  }

  if (CU.phase === "cleaning") return {
    title: "Cleaning up", body: "Moving the ticked files. Every move is written down so it can be put back.",
    panel: cuBar("Starting"), next: "Working...", nextOff: true};

  if (CU.undo) return {
    title: CU.undo.ok ? "The cleanup is undone" : "Could not undo the cleanup",
    body: esc(CU.undo.message), panel: "", next: "Scan again", go: cuScan};

  const r = CU.result || {}, name = CU.folder.split(/[\\/]/).pop() || "Downloads";
  return {
    title: r.errors ? "Done, with a few problems" : `Done. ${esc(name)} is tidy.`,
    body: `Cleaned up ${plural(r.sorted || 0, "file")}.`,
    panel: `<div class="wiz-panel"><div class="stats">
        <span class="stat teal">Sorted <b>${r.sorted || 0}</b></span>
        ${r.duplicates ? `<span class="stat amber">Duplicates to ${esc(trashName())} <b>${r.duplicates}</b></span>` : ""}
        ${r.unzipped ? `<span class="stat cyan">Unzipped <b>${r.unzipped}</b></span>` : ""}
        ${r.skipped ? `<span class="stat">Left alone <b>${r.skipped}</b></span>` : ""}</div>
      ${r.errors ? `<div class="callout warn"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${plural(r.errors, "file")} could not be moved (open in another app?):<br>${(r.errorList || []).map(esc).join("<br>")}</div></div>` : ""}
      ${r.batch ? cuUndoRow(null, "cuUndoNow", "Undo entire cleanup") : ""}</div>`,
    next: "Scan again", go: cuScan,
    after(){ const b = $("#cuUndoNow"); if (b) b.onclick = () => cuUndo(r.batch, true); }};
}

function cuRender(){
  const v = cuView();
  $("#cuStepN").textContent = `Step ${CU.step} of 4`;
  $("#cuTitle").innerHTML = v.title; $("#cuBody").innerHTML = v.body; $("#cuBody").hidden = !v.body;
  $("#cuPanel").innerHTML = v.panel; $("#cuPanel").hidden = !v.panel;
  $("#cuWhy").textContent = CU_WHY[CU.step - 1];
  const back = $("#cuBack"), next = $("#cuNext");
  back.hidden = !v.back; back.toggleAttribute("disabled", !!v.backOff); back.onclick = () => cuGo(CU.step - 1);
  $("#cuNextText").textContent = v.next; next.toggleAttribute("disabled", !!v.nextOff); next.onclick = v.go || null;
  $("#cuChecks").innerHTML = ["Scan", "Preview", "Choose", "Clean up"].map((label, k) => {
    const finished = k + 1 < CU.step || (CU.step === 4 && !cuWorking());
    return `<div class="check${finished ? " done" : k + 1 === CU.step ? " now" : ""}"><i>${finished
      ? `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12 5 5 9-10"/></svg>`
      : k + 1}</i>${label}</div>`; }).join("");
  if (v.after) v.after();
  cuTick();
}
function cuGo(step){ CU.step = Math.max(1, Math.min(4, step)); cuRender(); }

/* The live bits: bar, counts, status chip and picture. Cheap, so it runs on every poll. */
function cuTick(){
  const p = CU.prog || {}, bar = $("#cuBar");
  if (bar){
    bar.style.transform = p.total ? `scaleX(${(p.done / p.total).toFixed(3)})` : "scaleX(.06)";
    $("#cuBusyCount").textContent = p.total ? `${p.done} / ${p.total}` : "";
    $("#cuBusyText").textContent = p.phase === "indexing" ? "Looking at what is already sorted"
      : p.phase === "scanning" ? "Reading loose files" : p.phase === "cleaning" ? "Moving files" : "Starting";
  }
  const n = CU.items.length, st = $("#cuState");
  let text = CU.plan ? plural(n, "loose file") : "Not scanned yet", tone = "";
  if (CU.phase === "scanning") text = p.phase === "scanning" && p.total ? `Reading ${p.done} / ${p.total}` : "Reading Downloads";
  else if (CU.phase === "cleaning") text = p.phase === "cleaning" && p.total ? `Cleaning ${p.done} / ${p.total}` : "Getting ready";
  else if (CU.step === 2 && CU.plan && !n){ text = "Already tidy"; tone = "teal"; }
  else if (CU.step === 3) text = `${cuOn().length} of ${n} ticked`;
  else if (CU.step === 4 && CU.undo) text = CU.undo.ok ? "Put back" : "Not undone";
  else if (CU.step === 4 && CU.result){ text = CU.result.errors ? `${CU.result.errors} not moved` : "Tidy"; tone = CU.result.errors ? "amber" : "teal"; }
  st.textContent = text; st.className = "state" + (tone ? " " + tone : "");
  cuPicture();
}
function cuTicked(){
  const on = cuOn().length;
  $("#cuTicked").textContent = `${on} of ${CU.items.length} ticked`;
  $("#cuNextText").textContent = on ? "Clean up " + plural(on, "file") : "Nothing selected";
  $("#cuNext").toggleAttribute("disabled", !on);
  cuTick();
}

/* The picture. At most 24 chips, each one a real file from the plan, shared out by destination:
   boxes for the five destinations with the most files (the fifth becomes "N more folders" when
   there are more) plus the Trash. The status chip carries the true numbers. */
function cuBuildPicture(){
  const boxes = [], chips = [], n = CU.items.length;
  if (n){
    const groups = new Map(), trash = [];
    CU.items.forEach(it => {
      if (it.kind === "duplicate") return trash.push(it);
      const k = it.folder.split("/")[0] || "Other";
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(it); });
    let dests = [...groups.entries()].sort((a, b) => b[1].length - a[1].length);
    if (dests.length > 5){ const rest = dests.slice(4); dests = dests.slice(0, 4).concat([[`${rest.length} more folders`, rest.flatMap(d => d[1])]]); }
    dests.forEach(([label, items], k) => boxes.push({label, items, x: (k % 2) * 136, y: 104 + Math.floor(k / 2) * 46}));
    boxes.push({label: trashName(), items: trash, trash: true, x: 136, y: 196});
    const cap = Math.min(24, n), shares = boxes.map(b => b.items.length ? Math.max(1, Math.round(cap * b.items.length / n)) : 0);
    while (shares.reduce((a, b) => a + b, 0) > cap) shares[shares.indexOf(Math.max(...shares))]--;
    boxes.forEach((b, i) => { for (let j = 0; j < shares[i]; j++) chips.push({item: b.items[Math.floor(j * b.items.length / shares[i])], box: b}); });
    chips.sort((a, b) => CU.items.indexOf(a.item) - CU.items.indexOf(b.item));  // pile order = plan order
  }
  CU.boxes = boxes; CU.chips = chips;
  $(".pic").classList.toggle("bare", !boxes.length);
  $("#cuSlots").innerHTML = boxes.map(b => `<div class="slot${b.trash ? " trash" : ""}" style="left:${b.x}px;top:${b.y}px" title="${esc(b.label)}">${esc(b.label)}</div>`).join("");
  $("#cuChips").innerHTML = chips.map(() => `<span class="chip new"></span>`).join("");
}
function cuPicture(){
  const p = CU.prog || {};
  if (!CU.items.length && CU.phase === "scanning"){   // grey chips while reading: one per file, up to 24
    const want = Math.min(24, p.phase === "scanning" ? p.total || 0 : 0);
    if (CU.chips.length !== want){ CU.chips = Array.from({length: want}, () => ({})); $("#cuChips").innerHTML = CU.chips.map(() => `<span class="chip new"></span>`).join(""); }
  }
  const ticked = CU.chips.filter(c => c.item && c.item.on);
  let moved = 0;
  if (CU.step === 4 && !CU.undo){
    if (CU.phase === "cleaning") moved = p.phase === "cleaning" && p.total ? Math.round(ticked.length * p.done / p.total) : 0;
    else if (CU.result) moved = ticked.length;
  }
  const landed = new Set(ticked.slice(0, moved)), inBox = new Map(), els = $("#cuChips").children;
  CU.chips.forEach((c, k) => {
    const el = els[k]; if (!el) return;
    let x = 12 + (k % 8) * 30, y = 26 + Math.floor(k / 8) * 20, turn = (k * 37) % 25 - 12;
    if (landed.has(c)){ const j = inBox.get(c.box) || 0; inBox.set(c.box, j + 1); x = c.box.x + 88 - Math.min(j, 4) * 5; y = c.box.y + 9; turn = 0; }
    el.style.transform = `translate(${x}px,${y}px) rotate(${turn}deg)`;
    el.style.transitionDelay = landed.has(c) ? Math.min(inBox.get(c.box), 8) * 40 + "ms" : "0ms";
    const tone = !c.item ? "" : c.item.kind === "duplicate" ? " trash" : c.item.kind === "unzip" ? " unzip" : " keep";
    el.className = "chip" + (el.classList.contains("new") ? " new" : "") + tone + (c.item && !c.item.on ? " off" : "");
  });
  [...$("#cuSlots").children].forEach((el, i) => el.classList.toggle("lit", inBox.has(CU.boxes[i])));
  const r = CU.result, n = CU.items.length;
  $("#cuPileNote").textContent = CU.phase === "scanning" ? (p.phase === "scanning" && p.total ? plural(p.total, "file") : "Reading...")
    : !CU.plan ? "Not scanned yet"
    : CU.step === 4 && r && !CU.undo && !cuWorking() ? `${n - cuOn().length + (r.skipped || 0) + (r.errors || 0)} left`
    : plural(n, "file");
}

function cuPoll(on){
  clearInterval(CU.poll); CU.poll = null;
  if (on) CU.poll = setInterval(async () => { CU.prog = await api("cleanup_progress"); if (cuWorking()) cuTick(); }, 250);
}
async function cuScan(){
  Object.assign(CU, {step: 2, phase: "scanning", prog: null, plan: null, items: [], result: null, undo: null, error: ""});
  cuBuildPicture(); cuRender(); cuPoll(true);
  let r;
  try { r = await api("scan_downloads"); } catch (e) { r = {ok: false, error: String(e)}; }
  finally { cuPoll(false); CU.phase = "idle"; CU.prog = null; }
  if (!r.ok){ CU.error = r.error; cuGo(1); return; }
  CU.folder = r.folder; CU.plan = r; CU.items = r.items.map(i => ({...i, on: true}));
  cuBuildPicture(); cuRender();
}
async function cuApply(){
  const paths = cuOn().map(i => i.path); if (!paths.length) return;
  Object.assign(CU, {step: 4, phase: "cleaning", prog: null, result: null, undo: null});
  cuRender(); cuPoll(true);
  let r;
  try { r = await api("apply_cleanup", paths); } catch (e) { r = {ok: false, error: String(e)}; }
  finally { cuPoll(false); CU.phase = "idle"; CU.prog = null; }
  if (!r.ok){ toast(r.error, true); cuGo(3); return; }
  CU.result = r; cuRender();
  const st = await api("get_state"); CU.last = st.lastCleanup; renderActivity(st.activity);
}
async function cuUndo(batch, fromResult){
  const r = await api("undo_cleanup", batch);
  if (fromResult){ CU.undo = r; cuRender(); } else toast(r.message, !r.ok);
  const st = await api("get_state"); CU.last = st.lastCleanup; renderActivity(st.activity);
  if (CU.step === 1) cuRender();
}
function renderUndoBox(last){ CU.last = last; if (CU.step === 1 && !cuWorking()) cuRender(); }
cuBuildPicture(); cuRender();

/* ---------- overview ----------
   The diagram follows the real state (running, preview mode), the numbers come from get_summary()
   and the list from the activity log. Nothing here is sample data. */
const OV = {mode: "", summary: "", why: "", keep: "", anims: []};
const ovVisible = () => $("#p-overview").classList.contains("on");
function ovMode(){ return !S || !S.running ? "stopped" : LV.data && LV.data.paused ? "paused" : swGet("dry_run") ? "preview" : "watching"; }
function renderOverview(){
  if (!S) return;
  const mode = ovMode(), set = S.settings || {}, tn = S.trashName;
  $("#ovFolder").textContent = S.watchDisplay;
  $("#ovFolderName").textContent = S.watchDisplay.split(/[\\/]/).filter(Boolean).pop() || S.watchDisplay;
  const st = $("#ovStatus");
  st.className = "ov-status" + (mode === "preview" ? " amber" : mode === "stopped" ? " rose" : mode === "paused" ? " grey" : "");
  st.textContent = mode === "watching" ? `Watching. Waits ${set.settle_seconds ?? 5} s after each download.`
    : mode === "preview" ? "Preview mode. Nothing moves." : mode === "paused" ? "Paused. Files stay here."
    : "TidyDrop is not running. Files stay here.";
  $("#ovClutterTitle").textContent = `To the ${tn}, never deleted`;
  const days = +set.installer_expire_days || 0, clutter = [];
  if (set.duplicates !== "keep") clutter.push("Duplicates");
  if (set.auto_extract !== false && set.trash_archive_after_extract !== false) clutter.push("used zips");
  if (days > 0) clutter.push(`installers after ${days} day${days === 1 ? "" : "s"}`);
  $("#ovClutter").textContent = clutter.length ? clutter.join(" · ") : "Nothing: duplicates, zips and installers are kept";
  const flow = $("#ovFlow");
  flow.classList.toggle("still", mode !== "watching"); flow.classList.toggle("preview", mode === "preview");
  flow.classList.toggle("paused", mode === "paused" || mode === "stopped");
  if (mode !== OV.mode){ OV.mode = mode; layoutFlow(); }
}
async function loadSummary(){
  const s = await api("get_summary"), key = JSON.stringify(s);
  if (key === OV.summary) return;   // unchanged: don't redraw
  OV.summary = key;
  const t = s.today, w = s.week, tn = S ? S.trashName : "Trash";
  const g = (label, value, note, color) => `<div class="glass gauge"><span>${esc(label)}</span><b${color ? ` style="color:${color}"` : ""}>${esc(value)}</b><small>${esc(note)}</small></div>`;
  if (s.anything === false){   // nothing has happened yet: a dash, not a row of zeros
    $("#ovGauges").innerHTML = g("Sorted today", "\u2013", "Nothing sorted yet") + g("Got clearer names", "\u2013", "Shows once files are renamed")
      + g(`Cleared to the ${tn}`, "\u2013", "Duplicates and old installers", "var(--amber-text)") + g("Can be undone", "\u2013", "Every move goes in the journal", "var(--teal)");
    return;
  }
  $("#ovGauges").innerHTML =
    g("Sorted today", t.sorted, `${w.sorted} in the last 7 days`) +
    g("Got clearer names", w.renamed, "in the last 7 days, from file details or local AI") +
    g(`Cleared to the ${tn}`, w.freed ? fmtSize(w.freed) : "0 MB", `${plural(w.duplicates, "duplicate")} · ${plural(w.expired, "old installer")}, last 7 days`, "var(--amber-text)") +
    g("Can be undone", s.undoable, "every move is in the journal", "var(--teal)");
}
function ovReason(i){
  if (["Duplicate", "Unzipped", "Expired"].includes(i.rule)) return i.summary || i.rule;
  if (i.rule.startsWith("Category: ")) return `No rule matched: ${i.rule.slice(10)} folder`;
  return i.rule ? "Rule: " + i.rule : "";
}
function ovActivity(items){
  const rows = items.filter(i => !i.undone && !i.preview).slice(0, 5), key = JSON.stringify(rows.map(i => [i.id, i.ts]));
  const counts = {};
  items.forEach(i => { if (!i.undone && !i.preview && (i.kind === "moved" || i.kind === "unzipped") && i.folder){ const k = i.folder.split("/")[0]; counts[k] = (counts[k] || 0) + 1; } });
  const top = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 3).map(e => e[0]).join(" · ");
  $("#ovKeep").textContent = top || "Into folders made by your rules";
  if (key === OV.why) return;
  OV.why = key;
  $("#ovWhy").innerHTML = rows.length ? rows.map(i => {
    const [label, cls] = BADGE[i.kind] || [i.kind, ""], reason = ovReason(i);
    return `<div class="why-row"><span class="badge ${cls}">${esc(label)}</span>
      <div style="min-width:0"><div class="names"><span class="old" title="${esc(i.file)}">${esc(i.file)}</span>${ARROW}<span class="new" title="${esc(i.newName)}">${esc(i.newName)}</span></div>
        <div class="reason">${i.folder ? `<span class="path">${esc(i.folder)}</span>${reason ? " · " : ""}` : ""}${esc(reason)}</div></div>
      <time title="${esc(new Date(i.ts * 1000).toLocaleString())}">${ago(i.ts)}</time></div>`; }).join("")
    : `<p class="hint" style="margin:0">Nothing sorted yet. Download any file and it shows up here with the reason.</p>`;
}
/* Draws the dashed lines and sends the dots along them. Each dot plays transform and opacity
   keyframes sampled from its path (Web Animations), so it runs on the compositor at full refresh
   rate. Runs again when the layout changes, so it fits any window size. */
function layoutFlow(){
  OV.anims.forEach(a => a.cancel()); OV.anims = [];
  const flow = $("#ovFlow"), box = flow.getBoundingClientRect();
  if (!box.width || !ovVisible()) return;
  const edge = (el, right) => { const r = el.getBoundingClientRect(); return [(right ? r.right : r.left) - box.left, r.top + r.height / 2 - box.top]; };
  const node = flow.querySelector(".node"), svg = flow.querySelector("svg");
  const from = edge(flow.querySelector(".from"), true), inn = edge(node, false), out = edge(node, true);
  const ends = [...flow.querySelectorAll(".to")].map(el => edge(el, false));
  const tail = (p, q) => { const m = (p[0] + q[0]) / 2; return `C${m} ${p[1]} ${m} ${q[1]} ${q[0]} ${q[1]}`; };
  const start = `M${from[0]} ${from[1]} ${tail(from, inn)}`;
  svg.innerHTML = `<path d="${start}"/>` + ends.map(e => `<path d="M${out[0]} ${out[1]} ${tail(out, e)}"/>`).join("");
  if (flow.classList.contains("still") || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  flow.querySelectorAll(".pk").forEach((pk, k) => {
    const probe = document.createElementNS("http://www.w3.org/2000/svg", "path");
    probe.setAttribute("d", `${start} L${out[0]} ${out[1]} ${tail(out, ends[+pk.dataset.to || 0])}`); probe.style.stroke = "none";
    svg.appendChild(probe);
    const len = probe.getTotalLength(), frames = [];
    for (let n = 0; n <= 60; n++){
      const t = n / 60, p = probe.getPointAtLength(len * t);
      frames.push({offset: t, transform: `translate(${(p.x - 6).toFixed(1)}px,${(p.y - 6).toFixed(1)}px)`, opacity: Math.min(1, t / .1, (1 - t) / .1)});
    }
    probe.remove();
    OV.anims.push(pk.animate(frames, {duration: 2800, iterations: Infinity, iterationStart: [0, .36, .68][k] || 0, easing: "cubic-bezier(.45,0,.55,1)"}));
  });
}
if (window.ResizeObserver) new ResizeObserver(() => { if (ovVisible()) layoutFlow(); }).observe($(".content"));

/* ---------- live, mode control ----------
   get_live() reads the live.json the background app writes. The page asks once a second while
   Live or Overview is on screen, every 8 seconds otherwise, and redraws only what changed. */
const LV = {data: null, key: "", actKey: "", today: [], events: [], seenPending: new Set(), seenCurrent: "",
            seenAct: null, tick: 0, busy: false};
const lvVisible = () => $("#p-live").classList.contains("on");
const lvMode = () => { const d = LV.data; if (d && d.running && d.paused) return "pause";
  return (d && d.running && "dryRun" in d) ? (d.dryRun ? "preview" : "auto") : (saved && JSON.parse(saved).dry_run ? "preview" : "auto"); };

async function pollLive(){
  const d = await api("get_live"), key = JSON.stringify(d);
  if (key === LV.key) return;   // unchanged: nothing to redraw
  const prev = LV.data; LV.key = key; LV.data = d;
  if (S) S.running = d.running;
  if (d.running && "dryRun" in d) syncDryRun(d.dryRun);
  lvNews(prev, d);
  status(); renderMode(); renderLive();
  if (prev && d.processed !== prev.processed) renderActivity(await api("get_activity"));
}
/* The background app changed preview mode (tray or window): keep the General switch in step
   without marking the form as changed. */
function syncDryRun(on){
  if (!saved) return;
  const s = JSON.parse(saved); if (s.dry_run === on) return;
  const untouched = swGet("dry_run") === s.dry_run;   // the user has not flipped that switch themselves
  s.dry_run = on; saved = JSON.stringify(s);
  if (untouched) swSet("dry_run", on);
  changed();
}

function lvNews(prev, d){
  const now = Date.now() / 1000, add = (name, text, c) => LV.events.unshift({ts: now, name, text, c});
  for (const p of d.pending || []) if (!LV.seenPending.has(p.name)){ LV.seenPending.add(p.name); if (prev) add(p.name, "landed in Downloads", "var(--grey)"); }
  const cur = d.current && d.current.name || "";
  if (cur && cur !== LV.seenCurrent && prev) add(cur, "settled, now being inspected", "var(--cyan)");
  LV.seenCurrent = cur;
  LV.events = LV.events.slice(0, 12);
  renderFeed();
}
/* Activity: today's sorted files, and news for the feed (new entries, Undo). */
function lvActivity(items){
  const midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  LV.today = items.filter(i => !i.undone && i.ts >= midnight / 1000);
  const ids = new Map(items.map(i => [i.id, i.undone]));
  if (LV.seenAct){
    for (const i of items){
      if (!LV.seenAct.has(i.id) && !i.undone){
        const e = {ts: i.ts, name: i.newName || i.file, ...lvSentence(i)};
        LV.events.unshift(e); $("#lvSay").textContent = `${e.name} ${e.text}`;  // read out by screen readers
      }
      else if (i.undone && LV.seenAct.get(i.id) === false) LV.events.unshift({ts: Date.now() / 1000, name: i.file, text: "was put back", c: "var(--grey)"});
    }
    LV.events = LV.events.slice(0, 12);
  }
  LV.seenAct = ids;
  const key = JSON.stringify(LV.today.map(i => i.id));
  if (key !== LV.actKey){ LV.actKey = key; renderDone(); }
  renderFeed(); renderLiveCounts();
}
const lvSortedToday = () => LV.today.filter(i => !i.preview).length;  // previews moved nothing
function lvSentence(i){
  const tn = S ? S.trashName : "Trash";
  if (i.preview) return {text: i.kind === "duplicate" ? `is a copy, would go to the ${tn} (preview)` : `would go to ${i.folder} (preview)`, c: "var(--amber)"};
  if (i.kind === "duplicate") return {text: `was an exact copy, moved to the ${tn}`, c: "var(--amber)"};
  if (i.kind === "unzipped") return {text: `unzipped into ${i.folder}`, c: "var(--cyan)"};
  if (i.kind === "expired") return {text: `was an old installer, moved to the ${tn}`, c: "var(--amber)"};
  return {text: `sorted into ${i.folder}`, c: "var(--teal)"};
}
function renderFeed(){
  const seed = LV.today.slice(0, 4).map(i => ({ts: i.ts, name: i.newName || i.file, ...lvSentence(i)}));
  const all = [...LV.events, ...seed].filter((e, k, a) => a.findIndex(x => x.name === e.name && x.text === e.text) === k)
    .sort((a, b) => b.ts - a.ts).slice(0, 4);
  $("#lvFeed").innerHTML = all.length ? all.map(e => `<div style="--c:${e.c}"><b title="${esc(e.name)}">${esc(e.name)}</b><span>${esc(e.text)}</span><time>${ago(e.ts)}</time></div>`).join("")
    : `<p class="hint" style="margin:0">Nothing yet. New downloads show up here as they arrive.</p>`;
}

const STEP_AT = {inspect: 1, name: 2, unzip: 3, sort: 3};
function stepWords(c){
  const ext = (c.name.split(".").pop() || "").toLowerCase(), tn = S ? S.trashName : "Trash";
  if (c.step === "inspect") return ext === "pdf" ? "Reading the PDF" : /^(png|jpe?g|heic|gif|webp|tiff?)$/.test(ext) ? "Looking at the picture"
    : /^(mp4|mov|m4v|mkv|avi|webm)$/.test(ext) ? "Looking at the video" : "Reading the file";
  if (c.step === "name") return c.ai ? "Naming with local AI" : "Choosing a clear name";
  if (c.step === "unzip") return "Unzipping safely";
  return c.dest === tn ? `Moving to the ${tn}` : "Moving into its folder";
}
function renderLive(){
  const d = LV.data || {running: false, pending: [], current: null}, paused = d.running && d.paused, dry = d.running && d.dryRun;
  $("#lvOff").hidden = !!d.running || !S;
  $("#lvLanes").hidden = !!S && !d.running;   // not running: just the one line, no empty lanes
  $("#lvLanes").classList.toggle("preview-mode", !!dry);
  const pend = d.pending || [], settle = d.settle || (S && S.settings.settle_seconds) || 5;
  $("#lvSetN").textContent = pend.length;
  $("#lvSet").innerHTML = pend.length ? pend.map(p => {
    const left = paused ? "paused" : p.state === "locked" ? "open" : p.state === "growing" ? "..." : p.left ? p.left + " s" : "ready";
    const f = p.state === "settling" ? Math.min(1, (settle - (p.left || 0)) / settle) : 0;
    const note = paused ? "Waiting. TidyDrop is paused." : p.state === "locked" ? "Open in another app. TidyDrop tries again when it is closed."
      : p.state === "growing" ? "Still arriving. Waiting for it to stop growing." : "Download finished. Making sure it has stopped growing.";
    return `<div class="job"><header><span class="name" title="${esc(p.name)}">${esc(p.name)}</span><span>${left}</span></header>
      <span class="tbar wait"><b style="--f:${f.toFixed(2)}"></b></span><span class="note">${note}</span></div>`; }).join("")
    : `<div class="none">${d.running ? "Nothing arriving" : "Not watching"}</div>`;
  $("#lvSetFoot").textContent = `Half-finished downloads are ignored. A file is touched ${settle} second${settle == 1 ? "" : "s"} after it stops growing.`;
  const c = d.current;
  $("#lvSortN").textContent = c ? 1 : 0;
  const prevName = $("#lvSort").dataset.name || "";
  $("#lvSort").dataset.name = c ? c.name : "";
  $("#lvSort").innerHTML = c ? `<div class="job${prevName === c.name ? "" : " pop"}"><header><span class="name" title="${esc(c.name)}">${esc(c.name)}</span></header>
      <span class="note">${esc(stepWords(c))}</span>
      <div class="stages">${["Settle", "Inspect", "Name", "Sort"].map((s, k) => {
        const at = STEP_AT[c.step] ?? 1, state = k < at ? "done" : k === at ? "now" : "";
        return `<div class="stage ${state}"><span class="tbar${state === "now" ? " run" : ""}"><b style="--f:${state ? 1 : 0}"></b></span>${s}</div>`; }).join("")}</div>
      ${c.dest ? `<span class="to${dry ? " amber" : ""}">${dry ? "Preview only: " : "Going to "}${esc(c.dest)}</span>` : ""}</div>`
    : `<div class="none">Nothing being sorted</div>`;
  const ai = S && S.settings.ai || {};
  $("#lvSortFoot").textContent = ai.enabled ? `Local AI: ${ai.model}. Nothing leaves this computer.` : "Local AI is off. Names come from the file's own details.";
  renderLiveCounts();
}
function renderDone(){
  const tn = S ? S.trashName : "Trash", rows = LV.today.slice(0, 6);
  $("#lvDoneN").textContent = lvSortedToday();
  $("#lvDone").innerHTML = rows.length ? rows.map(i => `<div class="job"><header><span class="name" title="${esc(i.newName)}">${esc(i.newName)}</span><span style="font-weight:500;color:var(--muted)">${ago(i.ts)}</span></header>
      <div class="row2"><span class="to${i.preview || i.kind === "duplicate" || i.kind === "expired" ? " amber" : ""}">${i.preview ? `Preview only: ${i.kind === "duplicate" ? "to the " + esc(tn) : esc(i.folder)}` : i.kind === "duplicate" || i.kind === "expired" ? `Moved to the ${esc(tn)}` : esc(i.folder)}</span>
        ${i.canUndo ? `<button class="btn small" data-lvundo="${esc(i.id)}">Undo</button>` : ""}</div></div>`).join("")
    + (LV.today.length > rows.length ? `<div class="none" style="padding:4px">and ${LV.today.length - rows.length} more in the Activity log</div>` : "")
    : `<div class="none">Nothing sorted yet today</div>`;
  $$("[data-lvundo]").forEach(b => b.onclick = () => undo(b.dataset.lvundo, b));
}
function renderLiveCounts(){
  const d = LV.data, sub = $("#liveSub");
  if (!d || !d.running){ sub.hidden = true; $("#lvSub").textContent = "What is arriving, being sorted, and done."; return; }
  const n = (d.pending || []).length, s = d.current ? 1 : 0, t = lvSortedToday();
  sub.hidden = false;
  sub.innerHTML = `<div>Settling<b>${n}</b></div><div>Sorting<b>${s}</b></div><div>Sorted today<b>${t}</b></div>`;
  $("#lvSub").textContent = `${n} settling · ${s} sorting · ${t} sorted today`;
}

/* Auto, Preview, Pause: one control for both switches. */
function renderMode(){
  const mode = lvMode(), seg = $("#modeSeg"), k = ["auto", "preview", "pause"].indexOf(mode), running = !!(LV.data && LV.data.running);
  seg.style.setProperty("--i", k);
  seg.classList.toggle("preview", mode === "preview"); seg.classList.toggle("paused", mode === "pause");
  $$("#modeSeg button").forEach(b => b.setAttribute("aria-pressed", b.dataset.mode === mode ? "true" : "false"));
  $('#modeSeg [data-mode="pause"]').setAttribute("aria-disabled", running ? "false" : "true");
  $("#modeNote").textContent = !running ? "TidyDrop is not running." : mode === "pause" ? "Paused. New downloads wait."
    : mode === "preview" ? "Preview: nothing moves. The Activity log shows where files would go." : "Sorting new downloads.";
}
$$("#modeSeg button").forEach(b => b.onclick = async () => {
  const want = b.dataset.mode, running = !!(LV.data && LV.data.running);
  if (LV.busy || want === lvMode() || (want === "pause" && !running)) return;
  LV.busy = true;
  try {
    let r = {ok: true};
    if (want === "pause") r = await api("set_paused", true);
    else {
      if (LV.data && LV.data.paused) r = await api("set_paused", false);
      const dryNow = LV.data && LV.data.running && "dryRun" in LV.data ? LV.data.dryRun : !!(saved && JSON.parse(saved).dry_run);
      if (r.ok && dryNow !== (want === "preview")){ r = await api("set_dry_run", want === "preview"); if (r.ok) syncDryRun(want === "preview"); }
    }
    if (!r.ok) toast(r.error, true);
    if (LV.data){ LV.data = {...LV.data, paused: want === "pause" ? true : false, ...(want !== "pause" ? {dryRun: want === "preview"} : {})}; LV.key = ""; }
    renderMode(); status(); renderLive();
    await pollLive();
  } finally { LV.busy = false; }
});
setInterval(() => {
  if (document.hidden || !S) return;
  LV.tick++;
  if (lvVisible() || ovVisible() || LV.tick % 8 === 0) pollLive();
}, 1000);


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
function offerUpdate(version){
  updAvailable = version;
  $("#updNote").textContent = "v" + version + " is available."; $("#updNote").style.color = "var(--teal)";
  $("#updText").textContent = "Update to v" + version;
}
/* Shown once after an update. */
function showNews(news){
  const box = $("#news");
  $("#newsTitle").textContent = "What's new in TidyDrop " + news.version;
  $("#newsList").innerHTML = news.items.map(n => `<div>${n.title ? `<dt>${esc(n.title)}</dt>` : ""}<dd>${esc(n.text)}</dd></div>`).join("");
  box.addEventListener("close", () => api("news_read"), {once: true});
  $("#newsOk").onclick = () => box.close();
  box.showModal();
}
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
    offerUpdate(r.latest);
  } finally { btn.removeAttribute("disabled"); }
};

/* ---------- AI ---------- */
$("#findModels").onclick = async () => {
  const r = await api("list_models", $("#ai_url").value);
  if (!r.ok){ toast("Can't reach Ollama at " + ($("#ai_url").value || "127.0.0.1:11434") + ". Is it running?", true); return; }
  $("#models").innerHTML = r.models.map(m => `<option value="${esc(m)}">`).join("");
  if (!r.models.length) toast("Ollama is running but has no models yet. Run: ollama pull gemma3:12b", true);
  else { if (!r.models.includes($("#ai_model").value)) { $("#ai_model").value = r.models[0]; changed(); } toast("Found " + r.models.length + " model(s): " + r.models.join(", ")); }
};
$("#testAi").onclick = async () => {
  const out = $("#aiOut"); $("#testAi").setAttribute("disabled",""); $("#aiBusy").style.display = "inline-flex"; out.innerHTML = "";
  try {
    const r = await api("test_ai_sample", $("#ai_url").value, $("#ai_model").value, parseInt($("#ai_timeout").value,10) || 180);
    if (r.ok){
      out.innerHTML = `<div class="result"><div class="box"><div class="k">BEFORE</div><div class="v">scan0001.pdf</div></div>
        <svg class="arrow" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M4 12h15m-5-5 5 5-5 5"/></svg>
        <div class="box after"><div class="k">AFTER</div><div class="v">${esc(r.name)}</div></div></div>
        <div class="timing">Model answered in ${(r.ms/1000).toFixed(1)} s on this device · ${esc($("#ai_model").value)} · ${r.vision
          ? "can also name pictures and videos" : "can't see pictures (gemma3 can), so pictures and videos keep normal names"}</div>`;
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

/* ---------- rules ----------
   The rules come from get_rules and are written back by save_rules, which replaces only the rules
   list in rules.yaml. Tests run test_rules on a real file with the rules as they are on screen. */
const COND = {
  extensions: ["File type is", "list", "pdf"], category: ["Category is", "cat", ""],
  name_matches: ["Name matches", "text", "(?i)^screenshot"], name_contains_any: ["Name contains any of", "list", "invoice"],
  source_contains: ["Came from any of", "list", "wetransfer.com"], text_contains_any: ["Text contains any of", "list", "amount due"],
  any_contains: ["Anything contains", "list", "acme"], min_size_mb: ["Size is at least", "num", ""], max_size_mb: ["Size is at most", "num", ""]};
const COND_KEYS = Object.keys(COND);
const RB = {loaded: false, rules: [], keys: [], uid: 0, saved: "[]", version: "", cats: [], error: "", broken: false,
            sel: 0, view: "builder", path: "", test: null, testTimer: null, yamlTimer: null, comments: 0, reloadArmed: 0};
const asList = v => v == null || v === "" ? [] : (Array.isArray(v) ? v : [v]).map(String);
const TICK = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>`;
const XS = `<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>`;
const CHEV = d => `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;

/* What gets saved: known keys only, empty values dropped. Also used to tell if anything changed. */
function norm(rules){
  return rules.map(r => {
    const out = {name: String(r.name ?? "").trim()}, when = {}, w = r.when || {};
    for (const k of COND_KEYS){
      if (!(k in w)) continue;
      const type = COND[k][1], v = w[k];
      if (type === "list" || type === "cat"){ const l = asList(v).map(s => s.trim()).filter(Boolean); if (l.length) when[k] = l; }
      else if (type === "num"){ if (String(v ?? "").trim() !== "") when[k] = isNaN(+v) ? String(v) : +v; }
      else if (String(v ?? "").trim()) when[k] = String(v).trim();
    }
    out.when = when;
    if (String(r.move_to ?? "").trim()) out.move_to = String(r.move_to).trim();
    if (r.rename === false) out.rename = false;
    else if (typeof r.rename === "string" && r.rename.trim()) out.rename = r.rename.trim();
    const d = parseInt(r.expire_days, 10); if (d > 0) out.expire_days = d;
    return out;
  });
}
const rbDirty = () => RB.loaded && !RB.broken && JSON.stringify(norm(RB.rules)) !== RB.saved;
const rbRule = () => RB.rules[RB.sel];
const ruleName = r => String(r.name ?? "").trim() || "Untitled rule";
const andJoin = a => a.length < 2 ? a.join("") : a.slice(0, -1).join(", ") + " and " + a[a.length - 1];

async function rbLoad(quiet){
  const r = await api("get_rules");
  RB.loaded = true; RB.broken = !r.ok; RB.error = r.error || ""; RB.version = r.version; RB.cats = r.categories || [];
  RB.comments = r.commentLines || 0;
  RB.rules = (r.rules || []).map(x => x && typeof x === "object" && !Array.isArray(x)
    ? {...x, when: x.when && typeof x.when === "object" && !Array.isArray(x.when) ? {...x.when} : {}} : {name: String(x ?? ""), when: {}});
  RB.keys = RB.rules.map(() => ++RB.uid);
  RB.saved = JSON.stringify(norm(RB.rules));
  RB.sel = Math.min(RB.sel, Math.max(0, RB.rules.length - 1));
  renderRules(!quiet); changed(); rbTest();
}
async function rbSave(){
  const r = await api("save_rules", norm(RB.rules), RB.version);
  if (r.ok){ RB.version = r.version; RB.saved = JSON.stringify(norm(RB.rules)); RB.comments = r.commentLines; RB.error = ""; renderRules(); }
  return r;
}

function rbSub(i){
  const t = RB.test;
  if (t && t.ok){
    if (t.winner === i) return ["wins", "win"];
    if (t.matches[i]) return ["also matches, comes later", "also"];
    return [t.winner !== null && i > t.winner ? "not reached" : "no match", ""];
  }
  const to = String(RB.rules[i].move_to ?? "").trim();
  return [to ? to : "its category folder", ""];
}
function renderRbList(){
  $("#rbRows").innerHTML = RB.rules.map((r, i) => {
    const sel = i === RB.sel, [sub, cls] = rbSub(i);
    return `<div class="rb-rule ${sel ? "sel" : ""}" data-k="${RB.keys[i]}">
      <button class="rb-pick" data-pick="${i}" aria-pressed="${sel}"><span class="rb-n ${cls === "win" ? "win" : ""}">${cls === "win" ? TICK : i + 1}</span>
        <span class="rb-t"><b>${esc(ruleName(r))}</b><small class="${cls}">${esc(sub)}</small></span></button>
      ${sel ? `<button class="rb-mv" data-mv="-1" aria-label="Move ${esc(ruleName(r))} up" aria-disabled="${i === 0}">${CHEV("m6 15 6-6 6 6")}</button>
        <button class="rb-mv" data-mv="1" aria-label="Move ${esc(ruleName(r))} down" aria-disabled="${i === RB.rules.length - 1}">${CHEV("m6 9 6 6 6-6")}</button>` : ""}
    </div>`;
  }).join("");
  const t = RB.test, wins = t && t.ok && t.winner === null;
  $("#rbElseN").classList.toggle("win", !!wins);
  $("#rbElseN").innerHTML = wins ? TICK : `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M6 12h12"/></svg>`;
  $("#rbElseSub").textContent = t && t.ok ? (wins ? "wins" : "not reached") : "goes to its category folder";
  $("#rbElseSub").className = wins ? "win" : "";
}

function condRow(k){
  const [label, type, ph] = COND[k], v = rbRule().when[k];
  let vals;
  if (type === "list" || type === "cat"){
    const items = asList(v);
    vals = items.map((x, j) => `<span class="val"><span title="${esc(x)}">${esc(x)}</span><button data-drop="${k}" data-j="${j}" aria-label="Remove ${esc(x)}">${XS}</button></span>`).join("");
    if (type === "cat"){
      const left = RB.cats.filter(c => !items.includes(c));
      vals += left.length ? `<select class="rb-in" data-addcat="${k}" aria-label="Add a category"><option value="">Add a category</option>${left.map(c => `<option>${esc(c)}</option>`).join("")}</select>` : "";
    } else vals += `<input class="rb-in" data-addval="${k}" spellcheck="false" placeholder="${items.length ? "add another, then Enter" : esc(ph) + ", then Enter"}" aria-label="Add to ${label}">`;
  } else if (type === "num"){
    vals = `<input class="rb-in num" type="number" min="0" step="any" data-set="${k}" value="${esc(v ?? "")}" aria-label="${label}, in MB"><span class="rb-unit">MB</span>`;
  } else {
    vals = `<input class="rb-in" data-set="${k}" value="${esc(v ?? "")}" spellcheck="false" placeholder="${esc(ph)}" aria-label="${label}, a regular expression">`;
  }
  return `<div class="rb-cond"><span>${label}</span><div class="rb-vals">${vals}</div>
    <button class="rb-x" data-rmcond="${k}" aria-label="Remove the condition ${label}">${XS}</button></div>`;
}
function renderRbConds(){
  const r = rbRule(), present = COND_KEYS.filter(k => k in r.when);
  $("#rbConds").innerHTML = present.map(condRow).join("") || `<p class="hint" style="margin:6px 0">No conditions yet. Add one below.</p>`;
  const left = COND_KEYS.filter(k => !present.includes(k));
  $("#rbAddCond").innerHTML = `<option value="">Add a condition</option>` + left.map(k => `<option value="${k}">${COND[k][0]}</option>`).join("");
  $("#rbAddCond").hidden = !left.length;
  $("#rbAll").hidden = Object.keys(norm([r])[0].when).length > 0;
}
function setSeg(seg, i, attr, val){
  seg.style.setProperty("--i", i);
  seg.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.getAttribute(attr) === val ? "true" : "false"));
}
function renderRbThen(){
  const r = rbRule();
  if (document.activeElement !== $("#rbMove")) $("#rbMove").value = r.move_to ?? "";
  const into = $("#organize_into").value.trim() || $("#watch_folder").value.trim();
  $("#rbInside").textContent = "inside " + (into ? into.replace(/[\\/]+$/, "").split(/[\\/]/).pop() : "Downloads");
  const rn = r.rename === false ? "orig" : typeof r.rename === "string" ? "custom" : "clean";
  setSeg($("#rbRename"), ["clean", "orig", "custom"].indexOf(rn), "data-rn", rn);
  $("#rbTplLine").hidden = rn !== "custom";
  if (rn === "custom" && document.activeElement !== $("#rbTpl")) $("#rbTpl").value = r.rename;
  $("#rbTpl").placeholder = $("#name_template").value || "{date} {title} {extra}";
  const renameOn = swGet("rename");
  $("#rbRenameNote").textContent = rn === "orig" ? "Keeps the name it arrived with" : !renameOn ? "Renaming is off in General" : rn === "clean" ? "Uses the name template from General" : "";
  $("#rbExpireLabel").textContent = trashName() + " after";
  $("#rbExpire").setAttribute("aria-label", trashName() + " after"); $("#rbDays").setAttribute("aria-label", "Days before the " + trashName());
  const days = parseInt(r.expire_days, 10) > 0 || r.expire_days === "";
  setSeg($("#rbExpire"), days ? 1 : 0, "data-ex", days ? "days" : "never");
  $("#rbDays").hidden = $("#rbDaysUnit").hidden = !days;
  if (days && document.activeElement !== $("#rbDays")) $("#rbDays").value = r.expire_days ?? "";
}
function renderRbEditor(anim){
  const r = rbRule();
  $("#rbNone").hidden = !!r; $("#rbEdit").hidden = !r;
  if (!r) return;
  $("#rbTitle").textContent = ruleName(r);
  $("#rbPos").textContent = `Rule ${RB.sel + 1} of ${RB.rules.length}`;
  setSeg($("#rbView"), RB.view === "yaml" ? 1 : 0, "data-view", RB.view);
  $("#rbBuilder").hidden = RB.view !== "builder"; $("#rbYamlBox").hidden = RB.view !== "yaml";
  if (document.activeElement !== $("#rbName")) $("#rbName").value = r.name ?? "";
  renderRbConds(); renderRbThen();
  if (RB.view === "yaml") rbYaml();
  if (anim && !matchMedia("(prefers-reduced-motion: reduce)").matches){
    const box = RB.view === "yaml" ? $("#rbYamlBox") : $("#rbBuilder");
    box.classList.remove("rb-anim"); void box.offsetWidth; box.classList.add("rb-anim");
  }
}
function renderRules(anim){
  $("#rbErr").hidden = !RB.error;
  $("#rbErrText").innerHTML = RB.broken
    ? `${esc(RB.error)}<br>Fix it in rules.yaml (<b>Open rules.yaml</b> at the top), then choose <b>Reload</b>. TidyDrop uses its built-in rules until then.`
    : RB.error ? `${esc(RB.error)}<br>TidyDrop uses its built-in rules until this is fixed. Fix the rule here and save, or fix it in rules.yaml.` : "";
  $("#rbBody").hidden = $("#rbTest").hidden = RB.broken;
  if (RB.broken) return;
  $("#rbComments").hidden = !RB.comments;
  $("#rbComments").textContent = RB.comments ? `Saving from here keeps everything above the rules list, but removes the ${plural(RB.comments, "comment line")} inside it.` : "";
  renderRbList(); renderRbEditor(anim); renderRbTest();
}

/* yaml view: exactly what save_rules would write for this rule */
function rbYaml(){
  clearTimeout(RB.yamlTimer);
  RB.yamlTimer = setTimeout(async () => {
    const r = rbRule(); if (!r || RB.view !== "yaml") return;
    const text = await api("rule_yaml", norm([r])[0]);
    $("#rbYaml").innerHTML = esc(text).replace(/^(\s*-?\s*)([a-z_]+):/gm, '$1<span class="k">$2</span>:');
  }, 60);
}

/* test bench */
function rbTest(){
  clearTimeout(RB.testTimer);
  if (!RB.path) return;
  RB.testTimer = setTimeout(async () => {
    RB.test = await api("test_rules", RB.path, norm(RB.rules));
    renderRbList(); renderRbTest();
  }, 250);
}
function renderRbTest(){
  const box = $("#rbResult"), t = RB.test;
  if (!RB.path || !t){ box.innerHTML = ""; return; }
  if (!t.ok){ box.innerHTML = `<div class="callout err"><svg width="18" height="18"><use href="#i-alert"/></svg><div>${esc(t.error)}</div></div>`; return; }
  const seen = [t.type ? t.type + " file" : "no file type", t.category, fmtSize(t.size), t.source ? "from " + t.source : "",
                t.textChars ? t.textChars.toLocaleString() + " characters of text" : ""].filter(Boolean).join(" · ");
  const names = RB.rules.map(ruleName);
  let why;
  if (t.winner === null) why = "No rule matches, so it goes to its category folder.";
  else {
    const reasons = t.reasons.length ? andJoin(t.reasons) : "the rule has no conditions, so it matches every file";
    why = `<b>Rule ${t.winner + 1} wins</b> (${esc(names[t.winner])}): ${esc(reasons)}.`;
    const later = t.matches.map((m, i) => m && i > t.winner ? names[i] : null).filter(Boolean);
    if (later.length) why += ` ${esc(andJoin(later))} also match${later.length === 1 ? "es" : ""}, but come${later.length === 1 ? "s" : ""} later.`;
  }
  const notes = [];
  if (t.expireDays) notes.push(`It goes to the ${trashName()} after ${plural(t.expireDays, "day")}.`);
  if (t.aiMayRename) notes.push("AI renaming is on, so the real name may come out better than this.");
  box.innerHTML = `<div class="rb-file"><b>${esc(t.file)}</b><small>${esc(seen)}</small></div>
    <div class="banner"><span class="k">GOES TO</span><span class="to" title="${esc(t.folder + "/" + t.newName)}">${esc(t.folder)}/${esc(t.newName)}</span></div>
    <p class="rb-why">${why}${notes.length ? " " + esc(notes.join(" ")) : ""}</p>`;
}

/* editing */
function rbEdited(opts = {}){
  if (opts.list !== false) renderRbList();
  $("#rbTitle").textContent = rbRule() ? ruleName(rbRule()) : "";
  if (rbRule()) $("#rbAll").hidden = Object.keys(norm([rbRule()])[0].when).length > 0;
  if (RB.view === "yaml") rbYaml();
  changed(); rbTest();
}
function rbSelect(i, anim = true){ RB.sel = i; renderRbList(); renderRbEditor(anim); }
function rbMove(d){
  const i = RB.sel, j = i + d;
  if (j < 0 || j >= RB.rules.length) return;
  const before = new Map($$("#rbRows .rb-rule").map(el => [el.dataset.k, el.getBoundingClientRect().top]));
  [RB.rules[i], RB.rules[j]] = [RB.rules[j], RB.rules[i]]; [RB.keys[i], RB.keys[j]] = [RB.keys[j], RB.keys[i]];
  RB.sel = j; rbEdited(); $("#rbPos").textContent = `Rule ${j + 1} of ${RB.rules.length}`;
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches)
    $$("#rbRows .rb-rule").forEach(el => {
      const top = before.get(el.dataset.k), dy = top == null ? 0 : top - el.getBoundingClientRect().top;
      if (dy) el.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], {duration: 420, easing: "cubic-bezier(.34,1.4,.64,1)"});
    });
  const again = $(`#rbRows [data-mv="${d}"]`);
  (again && again.getAttribute("aria-disabled") !== "true" ? again : $(`#rbRows [data-mv="${-d}"]`))?.focus();
}
function rbAddValue(input, refocus = true){
  const k = input.dataset.addval, parts = input.value.split(",").map(s => s.trim()).filter(Boolean);
  if (!parts.length) return false;
  const w = rbRule().when, list = asList(w[k]);
  for (const p of parts) if (!list.includes(p)) list.push(p);
  w[k] = list; input.value = "";
  renderRbConds(); if (refocus) $(`[data-addval="${k}"]`)?.focus(); rbEdited();
  return true;
}

const rbPage = $("#p-rules");
rbPage.addEventListener("click", async e => {
  const b = e.target.closest("button"); if (!b) return;
  const r = rbRule();
  if (b.dataset.pick != null) rbSelect(+b.dataset.pick);
  else if (b.dataset.mv) rbMove(+b.dataset.mv);
  else if (b.dataset.drop){ const w = r.when, l = asList(w[b.dataset.drop]); l.splice(+b.dataset.j, 1); w[b.dataset.drop] = l; renderRbConds(); rbEdited(); }
  else if (b.dataset.rmcond){ delete r.when[b.dataset.rmcond]; renderRbConds(); rbEdited(); $("#rbAddCond").focus(); }
  else if (b.dataset.view){ RB.view = b.dataset.view; renderRbEditor(true); }
  else if (b.dataset.rn){
    if (b.dataset.rn === "clean") delete r.rename;
    else if (b.dataset.rn === "orig") r.rename = false;
    else if (typeof r.rename !== "string") r.rename = "";
    renderRbThen(); rbEdited();
    if (b.dataset.rn === "custom") $("#rbTpl").focus();
  }
  else if (b.dataset.ex){
    if (b.dataset.ex === "never") delete r.expire_days; else if (!(parseInt(r.expire_days, 10) > 0)) r.expire_days = 30;
    renderRbThen(); rbEdited();
    if (b.dataset.ex === "days") $("#rbDays").focus();
  }
  else if (b.dataset.field){
    const el = $("#rbMove"), s = el.selectionStart ?? el.value.length, en = el.selectionEnd ?? s;
    el.value = el.value.slice(0, s) + b.dataset.field + el.value.slice(en);
    r.move_to = el.value; el.focus(); el.setSelectionRange(s + b.dataset.field.length, s + b.dataset.field.length); rbEdited();
  }
  else if (b.id === "rbAdd"){
    RB.rules.push({name: "", when: {}, move_to: ""}); RB.keys.push(++RB.uid);
    RB.view = "builder"; rbSelect(RB.rules.length - 1); rbEdited(); $("#rbName").focus();
    $("#rbRows .rb-rule.sel")?.scrollIntoView({block: "nearest", behavior: "smooth"});
  }
  else if (b.id === "rbDel"){
    const name = ruleName(r);
    RB.rules.splice(RB.sel, 1); RB.keys.splice(RB.sel, 1);
    RB.sel = Math.max(0, Math.min(RB.sel, RB.rules.length - 1));
    renderRbEditor(true); rbEdited();
    toast(`Removed "${name}". Save to keep the change, or Reload to bring it back.`);
  }
  else if (b.id === "rbReload"){
    if (rbDirty() && Date.now() - RB.reloadArmed > 5000){ RB.reloadArmed = Date.now(); toast("You have unsaved rule changes. Choose Reload again to drop them."); return; }
    RB.reloadArmed = 0; await rbLoad(); toast("Rules reloaded from rules.yaml.");
  }
  else if (b.id === "rbPick"){
    const path = await api("browse_file");
    if (path){ RB.path = path; RB.test = null; rbTest(); }
  }
});
rbPage.addEventListener("input", e => {
  const el = e.target, r = rbRule(); if (!r) return;
  if (el.id === "rbName"){ r.name = el.value; rbEdited(); }
  else if (el.id === "rbMove"){ r.move_to = el.value; rbEdited(); }
  else if (el.id === "rbTpl"){ r.rename = el.value; rbEdited(); }
  else if (el.id === "rbDays"){ r.expire_days = el.value; rbEdited(); }
  else if (el.dataset.set){ r.when[el.dataset.set] = el.value; rbEdited(); }
});
rbPage.addEventListener("change", e => {
  const el = e.target, r = rbRule(); if (!r) return;
  if (el.id === "rbAddCond" && el.value){
    const k = el.value; r.when[k] = ["list", "cat"].includes(COND[k][1]) ? [] : "";
    renderRbConds(); rbEdited(); $(`#rbConds [data-addval="${k}"], #rbConds [data-addcat="${k}"], #rbConds [data-set="${k}"]`)?.focus();
  } else if (el.dataset.addcat && el.value){
    const k = el.dataset.addcat; r.when[k] = [...asList(r.when[k]), el.value];
    renderRbConds(); rbEdited(); $(`[data-addcat="${k}"]`)?.focus();
  }
});
rbPage.addEventListener("keydown", e => {
  const el = e.target;
  if (el.dataset && el.dataset.addval){
    if (e.key === "Enter" || e.key === ","){ if (el.value.trim()){ e.preventDefault(); rbAddValue(el); } else if (e.key === ",") e.preventDefault(); }
    else if (e.key === "Backspace" && !el.value){
      const w = rbRule().when, l = asList(w[el.dataset.addval]);
      if (l.length){ l.pop(); w[el.dataset.addval] = l; const k = el.dataset.addval; renderRbConds(); $(`[data-addval="${k}"]`)?.focus(); rbEdited(); }
    }
  }
});
rbPage.addEventListener("focusout", e => { if (e.target.dataset && e.target.dataset.addval && e.target.value.trim()) rbAddValue(e.target, false); });
window.addEventListener("focus", () => { if (rbPage.classList.contains("on") && RB.loaded && !rbDirty()) rbLoad(true); });

/* ---------- start ---------- */
(async function init(){
  try { const t = localStorage.getItem("tab"); if (t) show(t); } catch(e) {}
  S = await api("get_state");
  $("#ver").textContent = "v" + S.version;
  fill(S); saved = snapshot(); changed(); renderActivity(S.activity);
  CU.folder = S.watchDisplay; $("#cuTrashLabel").textContent = "To the " + S.trashName; renderUndoBox(S.lastCleanup); loadAbout();
  if (S.initialTab) show(S.initialTab);
  if (S.update) offerUpdate(S.update);
  if (S.news) showNews(S.news);
  if (S.settingsProblem) toast("settings.yaml has a mistake, showing defaults: " + S.settingsProblem, true);
  LV.data = {running: S.running, paused: S.paused, pending: [], current: null};
  renderOverview(); loadSummary(); if (ovVisible()) requestAnimationFrame(layoutFlow);
  renderMode(); renderLive(); pollLive();
  if ($("#p-rules").classList.contains("on")) rbLoad();
  setInterval(async () => {
    if (document.hidden) return;
    renderActivity(await api("get_activity"));
    if (ovVisible()) loadSummary();
  }, 8000);
})();
</script>
</body></html>
"""

# Fill the page's metadata (kept in the built app because it is real data, not a comment).
for _key, _value in {"__VERSION__": __version__, "__ORIGIN__": ORIGIN, "__LICENSE_ID__": LICENSE_ID,
                     "__COPYRIGHT__": COPYRIGHT, "__PROJECT_URL__": PROJECT_URL}.items():
    PAGE = PAGE.replace(_key, _value)
