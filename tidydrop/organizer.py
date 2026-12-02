# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""The heart of the app: decides what to do with one downloaded file and does it."""
from __future__ import annotations

import logging
import re
import shutil
import tarfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Callable

from send2trash import send2trash

from . import APP_NAME
from .ai import PCBRIDGE_URL, OllamaClient, pcbridge_status
from .archive import ArchiveError, can_extract, extract_archive
from .classify import decide
from .config import Config
from .dupes import DuplicateFinder
from .journal import Journal
from .metadata import (IGNORED_NAMES, IMAGE_EXTS, TEMP_EXTENSIONS, VIDEO_EXTS, FileInfo, gather, is_temp_name,
                       looks_scanned, pdf_page_picture, picture_preview, video_frame)
from .naming import (build_filename, clean_title, is_generic_media_name, sanitize_component, sanitize_filename,
                     unique_path)
from .paths import TRASH_NAME, same_path
from .state import State

log = logging.getLogger(__name__)
Notifier = Callable[[str, str], None]
SUMMARY_EVERY = 7 * 86400
AI_WAIT_DAYS = 7           # files waiting for the PC's AI longer than this keep their normal name
LOCAL_KEEP_ALIVE = "60s"   # an AI model on this computer is unloaded a minute after naming a file


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _size_text(size: int) -> str:
    for unit, step in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if size >= step:
            return f"{size / step:.1f} {unit}".replace(".0 ", " ")
    return f"{size} bytes"


def send_to_trash(path: Path) -> None:
    """Recycle Bin / Trash - never a permanent delete."""
    send2trash(str(path))


class Organizer:
    def __init__(self, cfg: Config, journal: Journal, state: State, notifier: Notifier | None = None):
        self.cfg = cfg
        self.journal = journal
        self.state = state
        self.notifier = notifier
        self.lock = threading.RLock()
        self._batch: str | None = None  # set while a 'Clean up my Downloads' run is in progress
        self._naming = False  # naming files that waited for the PC
        self.dupes = self._make_dupes(cfg)

    # ----------------------------------------------------------- setup
    @staticmethod
    def _make_dupes(cfg: Config) -> DuplicateFinder:
        limit = int(cfg.settings.get("duplicate_max_mb", 2048)) * 1024 * 1024
        return DuplicateFinder(cfg.organize_root, cfg.watch_folder, limit)

    def set_config(self, cfg: Config) -> None:
        with self.lock:
            root_changed = not same_path(cfg.organize_root, self.cfg.organize_root)
            self.cfg = cfg
            if root_changed:
                self.dupes = self._make_dupes(cfg)
                threading.Thread(target=self.dupes.build, daemon=True).start()

    # ----------------------------------------------------------- which files
    def is_candidate(self, path: Path) -> bool:
        name = path.name
        if name.startswith(".") or name.lower() in IGNORED_NAMES or is_temp_name(name):
            return False
        if not same_path(path.parent, self.cfg.watch_folder):
            return False
        try:
            if not path.is_file():
                return False
        except OSError:
            return False
        return not self.state.is_ignored(path)

    @staticmethod
    def has_pending_sibling(path: Path) -> bool:
        """Firefox creates 'file.zip' AND 'file.zip.part' while downloading."""
        return any(Path(f"{path}.{ext}").exists() for ext in TEMP_EXTENSIONS)

    # ----------------------------------------------------------- helpers
    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.cfg.organize_root).as_posix()
        except ValueError:
            return str(path)

    def notify(self, title: str, body: str) -> None:
        """Pop-up notification (if turned on). Titles are kept short for Windows/macOS limits."""
        if not self.notifier or not self.cfg.settings.get("notifications", True):
            return
        if len(title) > 60:
            title = title[:57] + "..."
        try:
            self.notifier(title, body[:250])
        except Exception:
            log.debug("Notification failed", exc_info=True)

    def _preview(self, message: str, quiet: bool = False, title: str | None = None, body: str | None = None) -> str:
        log.info("[preview] %s", message)
        if not quiet:
            self.notify(title or "Preview mode", (body or message) + "\n(Preview mode: nothing was changed)")
        return message

    def _done(self, message: str, quiet: bool, title: str | None = None, body: str | None = None) -> str:
        log.info(message)
        if not quiet:
            self.notify(title or APP_NAME, body or message)
        return message

    def _folder_label(self, folder: Path) -> str:
        rel = self._rel(folder)
        return rel if rel and rel != "." else folder.name

    # ----------------------------------------------------------- AI names
    def _ai_kind(self, info: FileInfo) -> str | None:
        """What the AI would look at for this file ('scan', 'text', 'picture', 'video'), or None."""
        ai = self.cfg.settings.get("ai") or {}
        ext = info.ext.lower()
        if ext == "pdf" and looks_scanned(info.text):
            return "scan"
        if info.text.strip():
            return "text"
        # Pictures and videos: only when the name came from a camera, phone or browser.
        if (ext in IMAGE_EXTS or ext in VIDEO_EXTS) and ai.get("pictures_and_videos", True) \
                and is_generic_media_name(info.stem):
            return "video" if ext in VIDEO_EXTS else "picture"
        return None

    def _ai_client(self) -> tuple[OllamaClient | None, bool]:
        """(client, via_pc). The client is None when AI renaming is off, or when the PC
        (through PC Bridge) is off and the file should wait for it."""
        ai = self.cfg.settings.get("ai") or {}
        if not ai.get("enabled"):
            return None, False
        timeout = float(ai.get("timeout_seconds") or 60)
        if ai.get("use_pc_bridge", True):
            status = pcbridge_status()
            if status is not None:
                if status["pc_online"]:
                    return OllamaClient(PCBRIDGE_URL, str(ai.get("pc_model") or "gemma3:12b"), timeout), True
                if not ai.get("mac_fallback", False):
                    return None, True
        return OllamaClient(str(ai.get("url") or "http://127.0.0.1:11434"), str(ai.get("model") or "llama3.2"),
                            timeout, keep_alive=LOCAL_KEEP_ALIVE), False

    def _ask_ai(self, info: FileInfo, client: OllamaClient, kind: str) -> str | None:
        if kind == "scan":
            page = pdf_page_picture(info.path) if client.can_see_images() else None
            if page:  # a scan: read the page picture
                return client.suggest_picture_title(info.name, info.source_domain, page, kind="scan")
            if info.text.strip() and not client.unreachable:
                return client.suggest_title(info.name, info.source_domain, info.category, info.text)
            return None
        if kind == "text":
            return client.suggest_title(info.name, info.source_domain, info.category, info.text)
        if not client.can_see_images():
            return None
        picture = video_frame(info.path, info.duration) if kind == "video" else picture_preview(info.path)
        if not picture:
            return None
        return client.suggest_picture_title(info.name, info.source_domain, picture, kind=kind)

    def _ai_title(self, info: FileInfo) -> tuple[str | None, bool]:
        """(AI title or None, wait_for_pc). wait_for_pc: name it later, when the PC is on."""
        kind = self._ai_kind(info)
        if kind is None:
            return None, False
        client, via_pc = self._ai_client()
        if client is None:
            return None, via_pc
        title = self._ask_ai(info, client, kind)
        if title is None and via_pc and client.unreachable:
            return None, True  # the PC went off just now
        return title, False

    def _wait_for_pc(self, path: Path) -> None:
        with self.lock:
            waiting = [e for e in (self.state.get("ai_pending") or []) if e.get("path") != str(path)]
            waiting.append({"path": str(path), "ts": time.time(), "tries": 0})
            self.state.set("ai_pending", waiting[-500:])
        log.info("'%s' will get its AI name when the PC is on", path.name)

    def waiting_for_pc(self) -> int:
        return len(self.state.get("ai_pending") or [])

    def start_naming_waiting_files(self) -> None:
        """In the background: name files that waited for the PC, if the PC is on now."""
        if self.state.get("ai_pending") and not getattr(self, "_naming", False):
            self._naming = True
            threading.Thread(target=self._name_waiting_guarded, daemon=True, name="ai-waiting").start()

    def _name_waiting_guarded(self) -> None:
        try:
            self.name_waiting_files()
        except Exception:
            log.exception("Naming waiting files failed")
        finally:
            self._naming = False

    def name_waiting_files(self, now: float | None = None) -> list[str]:
        """Give files that waited for the PC their AI names, now that it's on. Returns the new names."""
        waiting = list(self.state.get("ai_pending") or [])
        if not waiting:
            return []
        ai = self.cfg.settings.get("ai") or {}
        if not ai.get("enabled") or not ai.get("use_pc_bridge", True):
            self.state.set("ai_pending", [])  # AI renaming (or the PC) was switched off: nothing to wait for
            return []
        status = pcbridge_status(refresh=True)
        if not status or not status["pc_online"]:
            return []
        now = time.time() if now is None else now
        client = OllamaClient(PCBRIDGE_URL, str(ai.get("pc_model") or "gemma3:12b"),
                              float(ai.get("timeout_seconds") or 60))
        handled: set[str] = set()
        retry: dict[str, dict] = {}
        named: list[str] = []
        for entry in waiting:
            path = Path(str(entry.get("path") or ""))
            if now - float(entry.get("ts") or 0) > AI_WAIT_DAYS * 86400 or not path.is_file():
                handled.add(str(path))  # too old, or the user moved/renamed/deleted it: leave it alone
                continue
            info = gather(path, self.cfg)
            kind = self._ai_kind(info)
            title = self._ask_ai(info, client, kind) if kind else None
            if title is None:
                if client.unreachable:
                    break  # the PC went off again: the rest keep waiting
                handled.add(str(path))
                continue
            decision = decide(info, self.cfg)
            new_name = build_filename(info, decision.template, self.cfg.settings.get("date_format") or "%Y-%m-%d",
                                      title)
            handled.add(str(path))
            if new_name == path.name:
                continue
            with self.lock:
                if not path.is_file():
                    continue
                target = unique_path(path.parent, new_name)
                try:
                    path.rename(target)
                except OSError as exc:  # open in another app: try again later
                    tries = int(entry.get("tries") or 0) + 1
                    if tries < 5:
                        retry[str(path)] = {**entry, "tries": tries}
                    log.info("Couldn't give '%s' its AI name yet: %s", path.name, exc)
                    continue
                self.dupes.remove(path)
                self.dupes.add(target, info.size)
                self._record({
                    "file": path.name, "rule": "AI name from your PC",
                    "summary": f"Renamed by your PC's AI -> {self._rel(target)}",
                    "ops": [{"op": "move", "src": str(path), "dst": str(target)}],
                })
            log.info("AI name from the PC: '%s' -> '%s'", path.name, target.name)
            named.append(target.name)
        with self.lock:  # files that arrived meanwhile stay on the list
            current = self.state.get("ai_pending") or []
            kept = [e for e in current if str(e.get("path")) not in handled]
            self.state.set("ai_pending", [retry.get(str(e.get("path")), e) for e in kept])
        if named:
            shown = ", ".join(named[:3]) + (f" and {len(named) - 3} more" if len(named) > 3 else "")
            self.notify(f"Your PC named {_count(len(named), 'file')}", shown)
        return named

    # ----------------------------------------------------------- the pipeline
    def process(self, path: Path, quiet: bool = False) -> str | None:
        """Organize one file. Returns a short description, or None if the file
        isn't ours to touch. A locked file raises PermissionError (retry later)."""
        with self.lock:
            if not self.is_candidate(path):
                return None
            settings = self.cfg.settings
            dry = bool(settings.get("dry_run"))
            info = gather(path, self.cfg)
            decision = decide(info, self.cfg)
            dest_dir = self.cfg.organize_root / decision.dest

            if settings.get("duplicates", "trash") == "trash":
                original = self.dupes.find(path, info.size)
                if original is not None:
                    where = self._rel(original)
                    if dry:
                        return self._preview(f"Would remove '{path.name}' - it's a copy of {where}", quiet,
                                             f"Duplicate: {path.name}",
                                             f"Same file already in {where}\nWould move it to the {TRASH_NAME}")
                    send_to_trash(path)
                    self._record({
                        "file": path.name, "rule": "Duplicate", "size": info.size,
                        "summary": f"Copy of {where} - moved to {TRASH_NAME}",
                        "ops": [{"op": "trash", "path": str(path)}],
                    })
                    return self._done(f"Removed duplicate '{path.name}' (already in {where})", quiet,
                                      f"Duplicate removed: {path.name}",
                                      f"Same file already in {where}\nMoved to the {TRASH_NAME} (Undo available)")

            unzip_problem = None
            if settings.get("auto_extract", True) and can_extract(path):
                message = self._extract(path, info, dest_dir, dry, quiet)
                if message:
                    return message
                unzip_problem = "Could not unzip it, so it was moved as is"

            wait_for_pc = False
            if decision.rename:
                ai_title, wait_for_pc = self._ai_title(info)
                new_name = build_filename(info, decision.template, settings.get("date_format") or "%Y-%m-%d",
                                          ai_title)
            else:
                new_name = sanitize_filename(path.name)
            target = unique_path(dest_dir, new_name)
            reason = decision.rule or f"category {info.category}"
            renamed = target.name != path.name
            lines = [f"Renamed to: {target.name}"] if renamed else []
            lines.append(f"Moved to: {self._folder_label(dest_dir)}")
            if decision.rule:
                lines.append(f"Rule: {decision.rule}")
            if decision.expire_days:
                lines.append(f"Goes to the {TRASH_NAME} in {decision.expire_days} days")
            if unzip_problem:
                lines.append(unzip_problem)
            if dry:
                return self._preview(f"Would move '{path.name}' -> {self._rel(target)}  [{reason}]", quiet,
                                     f"Preview: {path.name}", "Would be " + "\n".join(lines).replace(
                                         "Renamed to:", "renamed to:", 1).replace("Moved to:", "moved to:", 1))

            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            self.dupes.add(target, info.size)
            action = {
                "file": path.name,
                "rule": decision.rule or f"Category: {info.category}",
                "summary": f"-> {self._rel(target)}",
                "ops": [{"op": "move", "src": str(path), "dst": str(target)}],
            }
            if decision.expire_days:
                action["expire_at"] = time.time() + decision.expire_days * 86400
            self._record(action)
            if wait_for_pc:
                self._wait_for_pc(target)
                lines.append("Gets its AI name when your PC is on")
            return self._done(f"'{path.name}' -> {self._rel(target)}", quiet,
                              f"{'Renamed and sorted' if renamed else 'Sorted'}: {path.name}", "\n".join(lines))

    def _extract(self, path: Path, info: FileInfo, dest_dir: Path, dry: bool, quiet: bool) -> str | None:
        settings = self.cfg.settings
        folder_name = sanitize_component(clean_title(info.stem)) or "Extracted"
        if dry:
            return self._preview(f"Would unzip '{path.name}' into {self._rel(dest_dir / folder_name)}", quiet,
                                 f"Preview: {path.name}",
                                 f"Would be unzipped into: {self._rel(dest_dir / folder_name)}")
        try:
            out = extract_archive(path, dest_dir, folder_name, int(settings.get("max_extract_mb", 4096)) * 1024 * 1024)
        except (ArchiveError, zipfile.BadZipFile, tarfile.TarError, OSError, RuntimeError, EOFError) as exc:
            log.warning("Could not unzip %s (%s) - moving it instead", path.name, exc)
            return None
        ops = [{"op": "extract", "src": str(path), "dst": str(out)}]
        if settings.get("trash_archive_after_extract", True):
            send_to_trash(path)
            ops.append({"op": "trash", "path": str(path)})
            kept = f"zip moved to {TRASH_NAME}"
        else:
            target = unique_path(dest_dir, sanitize_filename(path.name))
            shutil.move(str(path), str(target))
            ops.append({"op": "move", "src": str(path), "dst": str(target)})
            kept = f"zip kept in {self._rel(dest_dir)}"
        self._record({
            "file": path.name, "rule": "Unzipped",
            "summary": f"Unzipped -> {self._rel(out)} ({kept})", "ops": ops,
        })
        return self._done(f"Unzipped '{path.name}' -> {self._rel(out)}", quiet,
                          f"Unzipped: {path.name}",
                          f"Extracted to: {self._rel(out)}\n{kept[0].upper() + kept[1:]}")

    # ----------------------------------------------------------- bulk jobs
    def organize_existing(self, newer_than: float | None = None) -> list[str]:
        """Organize files already lying in the watched folder."""
        messages: list[str] = []
        try:
            entries = sorted(self.cfg.watch_folder.iterdir(), key=lambda p: p.name.lower())
        except OSError as exc:
            log.error("Cannot read %s: %s", self.cfg.watch_folder, exc)
            return messages
        for path in entries:
            try:
                if newer_than is not None and path.stat().st_mtime <= newer_than:
                    continue
                if not self.is_candidate(path) or self.has_pending_sibling(path):
                    continue
                message = self.process(path, quiet=True)
            except Exception as exc:
                log.warning("Skipped %s: %s", path.name, exc)
                continue
            if message:
                messages.append(message)
        return messages

    # ----------------------------------------------------------- "Clean up my Downloads"
    def _record(self, action: dict) -> dict:
        if self._batch:
            action["batch"] = self._batch
        return self.journal.add(action)

    @staticmethod
    def _originals_first(path: Path) -> tuple:
        """Sort key: 'report.txt' before 'report (1).txt' / 'report - Copy.txt', so originals are kept."""
        stem = path.stem
        looks_like_copy = bool(re.search(r"(\(\d{1,3}\)|\[\d{1,3}\]|\bcopy\b)\s*$", stem, re.I))
        return (looks_like_copy, path.name.lower())

    def loose_files(self) -> list[Path]:
        """Files lying directly in the watched folder that TidyDrop would handle."""
        try:
            entries = sorted(self.cfg.watch_folder.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return []
        return [p for p in entries if self.is_candidate(p) and not self.has_pending_sibling(p)]

    def plan_existing(self, progress: Callable[[int, int], None] | None = None) -> list[dict]:
        """What 'Clean up' would do with every loose file - without touching anything.
        Names are shown without AI (the AI may still improve document names when applied)."""
        files = sorted(self.loose_files(), key=self._originals_first)  # same order the cleanup uses
        settings = self.cfg.settings
        trash_dupes = settings.get("duplicates", "trash") == "trash"

        # exact copies among the loose files themselves (the first one by name is kept)
        copy_of: dict[str, str] = {}
        if trash_dupes:
            by_size: dict[int, list[Path]] = {}
            for path in files:
                try:
                    by_size.setdefault(path.stat().st_size, []).append(path)
                except OSError:
                    pass
            for size, group in by_size.items():
                if len(group) < 2 or size == 0 or size > self.dupes.max_bytes:
                    continue
                seen: dict[str, Path] = {}
                for path in group:
                    try:
                        digest = self.dupes._hash(path)
                    except OSError:
                        continue
                    if digest in seen:
                        copy_of[str(path)] = seen[digest].name
                    else:
                        seen[digest] = path

        plan = []
        for index, path in enumerate(files, 1):
            if progress:
                progress(index, len(files))
            try:
                info = gather(path, self.cfg)
            except OSError:
                continue
            decision = decide(info, self.cfg)
            dest_dir = self.cfg.organize_root / decision.dest
            item = {"path": str(path), "file": path.name, "size": info.size, "rule": decision.rule or "",
                    "category": info.category, "folder": self._folder_label(dest_dir), "newName": path.name,
                    "kind": "move", "note": ""}
            original = self.dupes.find(path, info.size) if trash_dupes else None
            if original is not None or str(path) in copy_of:
                item.update(kind="duplicate", folder=TRASH_NAME,
                            note=f"Same as {self._rel(original) if original else copy_of[str(path)]}")
            elif settings.get("auto_extract", True) and can_extract(path):
                folder_name = sanitize_component(clean_title(info.stem)) or "Extracted"
                item.update(kind="unzip", newName=folder_name + "/", folder=self._folder_label(dest_dir))
            else:
                if decision.rename:
                    item["newName"] = build_filename(info, decision.template,
                                                     settings.get("date_format") or "%Y-%m-%d", None)
                else:
                    item["newName"] = sanitize_filename(path.name)
                if decision.expire_days:
                    item.update(kind="installer", note=f"To the {TRASH_NAME} in {decision.expire_days} days")
            plan.append(item)
        return plan

    def cleanup_existing(self, paths: list[str], progress: Callable[[int, int], None] | None = None) -> dict:
        """Organize the chosen loose files as one batch that can be undone in one go."""
        batch = uuid.uuid4().hex[:10]
        counts = {"sorted": 0, "skipped": 0, "errors": 0}
        errors: list[str] = []
        ordered = sorted((Path(p) for p in paths), key=self._originals_first)
        with self.lock:
            self._batch = batch
            try:
                for index, path in enumerate(ordered, 1):
                    if progress:
                        progress(index, len(ordered))
                    try:
                        result = self.process(path, quiet=True)
                    except Exception as exc:  # locked, vanished, permissions...
                        counts["errors"] += 1
                        errors.append(f"{path.name}: {exc}")
                        continue
                    counts["sorted" if result else "skipped"] += 1
            finally:
                self._batch = None
        actions = [a for a in self.journal.actions() if a.get("batch") == batch]
        summary = {
            "batch": batch, **counts, "errorList": errors[:20],
            "duplicates": sum(1 for a in actions if a.get("rule") == "Duplicate"),
            "unzipped": sum(1 for a in actions if a.get("rule") == "Unzipped"),
        }
        if counts["sorted"]:
            extra = []
            if summary["duplicates"]:
                extra.append(f"{summary['duplicates']} duplicate(s) to the {TRASH_NAME}")
            if summary["unzipped"]:
                extra.append(f"{summary['unzipped']} archive(s) unzipped")
            self.notify(f"Cleaned up {counts['sorted']} file(s)",
                        ("; ".join(extra) + "\n" if extra else "") + "Undo the whole cleanup any time in Settings.")
        log.info("Cleanup %s: %s", batch, summary)
        return summary

    def undo_batch(self, batch: str) -> str:
        """Undo every action of one cleanup, newest first."""
        with self.lock:
            ids = [a["id"] for a in self.journal.actions()
                   if a.get("batch") == batch and not a.get("undone") and a.get("ops")]
            restored, notes = 0, set()
            for action_id in reversed(ids):
                message = self.undo(action_id)
                restored += 1
                if TRASH_NAME in message:
                    notes.add(f"Duplicates and zips are in the {TRASH_NAME} if you want them back.")
        if not ids:
            return "Nothing to undo for this cleanup."
        return f"Put back {restored} item(s). " + " ".join(sorted(notes))

    def sweep_expired(self) -> list[str]:
        """Send files whose time limit has passed (e.g. old installers) to the bin."""
        removed: list[str] = []
        now = time.time()
        with self.lock:
            if self.cfg.settings.get("dry_run"):
                return removed
            actions = self.journal.actions()
            already = {a.get("expired_of") for a in actions if a.get("expired_of")}
            for action in actions:
                expire_at = action.get("expire_at")
                if action.get("undone") or not expire_at or expire_at > now or action["id"] in already:
                    continue
                for op in action.get("ops", []):
                    if op.get("op") != "move":
                        continue
                    path = Path(op["dst"])
                    if not path.exists():
                        continue
                    try:
                        size = path.stat().st_size if path.is_file() else 0
                        send_to_trash(path)
                    except OSError as exc:
                        log.warning("Could not remove expired %s: %s", path.name, exc)
                        continue
                    self.dupes.remove(path)
                    self.journal.add({
                        "file": path.name, "rule": "Expired", "expired_of": action["id"], "size": size,
                        "summary": f"Time limit reached - moved to {TRASH_NAME}",
                        "ops": [{"op": "trash", "path": str(path)}],
                    })
                    removed.append(path.name)
        if removed:
            log.info("Expired: %s", ", ".join(removed))
            names = ", ".join(removed[:3]) + (f" and {len(removed) - 3} more" if len(removed) > 3 else "")
            self.notify(f"Cleaned up {len(removed)} old file(s)", f"{names}\nTime limit reached - moved to the {TRASH_NAME}")
        return removed

    # ----------------------------------------------------------- weekly summary
    def weekly_summary(self, now: float | None = None) -> str | None:
        """Once a week, one notification saying what TidyDrop did. Counted from the
        activity log on this computer; nothing is sent anywhere."""
        if not self.cfg.settings.get("weekly_summary", True):
            return None
        now = time.time() if now is None else now
        last = float(self.state.get("last_summary") or 0)
        if not last:  # first run: start counting from now
            self.state.set("last_summary", now)
            return None
        if now - last < SUMMARY_EVERY:
            return None
        self.state.set("last_summary", now)
        week = [a for a in self.journal.actions() if last <= float(a.get("ts") or 0) < now and not a.get("undone")]
        rules = [a.get("rule") for a in week]
        duplicates, unzipped, expired = rules.count("Duplicate"), rules.count("Unzipped"), rules.count("Expired")
        moves = [a for a in week if a.get("rule") not in ("Duplicate", "Unzipped", "Expired")
                 and any(op.get("op") == "move" for op in a.get("ops", []))]
        renamed = sum(1 for a in moves for op in a["ops"][:1]
                      if op.get("op") == "move" and Path(op["dst"]).name != Path(op["src"]).name)
        if not (moves or duplicates or unzipped or expired):
            return None  # a quiet week: no notification
        lines = []
        if moves:
            lines.append(f"Sorted {_count(len(moves), 'file')}" + (f", {renamed} renamed" if renamed else ""))
        if unzipped:
            lines.append(f"Unzipped {_count(unzipped, 'archive')}")
        cleared = [part for part in (_count(duplicates, "duplicate") if duplicates else "",
                                     _count(expired, "old installer") if expired else "") if part]
        if cleared:
            freed = sum(int(a.get("size") or 0) for a in week if a.get("rule") in ("Duplicate", "Expired"))
            lines.append(f"Moved {' and '.join(cleared)} to the {TRASH_NAME}"
                         + (f" ({_size_text(freed)})" if freed else ""))
        body = "\n".join(lines)
        self.notify(f"{APP_NAME} this week", body)
        log.info("Weekly summary: %s", body.replace("\n", "; "))
        return body

    def undo(self, action_id: str | None = None) -> str:
        """Undo the newest action (or a specific one)."""
        with self.lock:
            actions = [a for a in self.journal.actions() if not a.get("undone") and a.get("ops")]
            if action_id:
                actions = [a for a in actions if a["id"] == action_id]
            if not actions:
                return "Nothing to undo."
            action = actions[-1]
            notes: list[str] = []
            for op in reversed(action["ops"]):
                kind = op.get("op")
                if kind == "move":
                    dst, src = Path(op["dst"]), Path(op["src"])
                    if not dst.exists():
                        notes.append(f"'{dst.name}' is no longer where it was put")
                        continue
                    back = src if not src.exists() else unique_path(src.parent, src.name)
                    back.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(back))
                    self.state.ignore(back)  # don't organize it straight away again
                    self.dupes.remove(dst)
                    notes.append(f"Put '{back.name}' back in {back.parent.name}")
                elif kind == "extract":
                    out = Path(op["dst"])
                    if out.exists():
                        send_to_trash(out)
                        notes.append(f"Removed unzipped folder '{out.name}'")
                elif kind == "trash":
                    gone = Path(op["path"])
                    if not gone.exists():
                        notes.append(f"Restore '{gone.name}' from the {TRASH_NAME} to get it back")
            self.journal.mark_undone(action["id"])
            message = "; ".join(notes) or "Undone."
            log.info("Undo %s: %s", action.get("file"), message)
            return message
