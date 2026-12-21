# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""Automatic updates from this app's GitHub Releases.

The installed app checks https://github.com/Appx-ae/tidydrop/releases
20 seconds after starting and then every 6 hours. When a newer version exists:

  Windows  downloads "TidyDrop.Setup.exe" and runs it with --install --quiet;
           it closes the running app, replaces it and starts the new one,
           keeping the user's start-at-login and shortcut choices.
  macOS    downloads TidyDrop.dmg (Apple Silicon) or TidyDrop-Intel.dmg,
           and a small helper swaps the app in /Applications, then reopens it.

Downloads come only from this repository's release URLs. Before anything is
installed, the release's SHA256SUMS.txt must carry a valid signature from the
publisher's private key (see signing.py), and the download must match the
SHA-256 listed in that signed file. A release without that signature is refused.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import APP_NAME, __version__, whatsnew
from .paths import FROZEN, INSTANCE_PORT, NO_WINDOW, window_open
from .state import State

log = logging.getLogger(__name__)

REPO = "Appx-ae/tidydrop"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
# The project lived at walidriachy/tidydrop until December 2026; GitHub may still hand out that address.
# Safe to accept: every download must also match the release's signed fingerprints.
ALLOWED_PREFIXES = (DOWNLOAD_PREFIX, "https://github.com/walidriachy/tidydrop/releases/download/")
FIRST_CHECK_AFTER = 20          # seconds after start (let the app settle first)
CHECK_EVERY = 6 * 3600
LOOK_AGAIN = 20                 # seconds until a waiting update looks again whether it may restart
CLOSING_TIME = 60               # seconds the installer gets to close this app
MARKER = "update.json"          # written before updating, read by the new version
DETACHED = 0x00000008           # DETACHED_PROCESS (Windows)


class UpdateError(Exception):
    pass


@dataclass
class Update:
    version: str
    url: str
    size: int
    digest: str | None
    page: str
    tag: str = ""


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.10' -> (1, 2, 10). Anything unreadable -> ()."""
    match = re.match(r"^\s*v?(\d+(?:\.\d+)*)", str(text or ""))
    return tuple(int(p) for p in match.group(1).split(".")) if match else ()


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def asset_name(system: str | None = None, machine: str | None = None) -> str | None:
    system = system or sys.platform
    machine = (machine or platform.machine()).lower()
    if system == "win32":
        return "TidyDrop.Setup.exe"  # GitHub turns the space in "TidyDrop Setup.exe" into a dot
    if system == "darwin":
        return "TidyDrop-Intel.dmg" if machine in ("x86_64", "amd64", "i386") else "TidyDrop.dmg"
    return None


def ssl_context() -> ssl.SSLContext:
    """Trust the same certificates the operating system trusts.

    The Python bundled inside the Mac app has no certificate list of its own, so
    plain urllib fails there with CERTIFICATE_VERIFY_FAILED. `truststore` asks
    macOS / Windows directly (also works behind company proxies); `certifi`
    (Mozilla's list) is the fallback."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _urlopen(request, timeout: float):
    return urllib.request.urlopen(request, timeout=timeout, context=ssl_context())  # noqa: S310 - fixed https URLs


def friendly_error(exc: Exception) -> str:
    text = str(exc)
    if "CERTIFICATE" in text.upper() or isinstance(getattr(exc, "reason", None), ssl.SSLError):
        return "Couldn't make a secure connection to GitHub."
    if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
        return "Couldn't reach GitHub. Check your internet connection."
    return text[:160]


KNOWN_ASSETS = ("TidyDrop.Setup.exe", "TidyDrop.dmg", "TidyDrop-Intel.dmg")
SUMS_FILE = "SHA256SUMS.txt"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # we only want to read where 'latest' points
        return None


def latest_tag_from_web(timeout: float = 15) -> str:
    """The newest release tag, read from github.com/.../releases/latest (no API rate limit)."""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl_context()))
    request = urllib.request.Request(f"https://github.com/{REPO}/releases/latest", method="HEAD",
                                     headers={"User-Agent": f"{APP_NAME}-updater"})
    try:
        opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location", "") if exc.code in (301, 302, 303, 307, 308) else ""
        if "/releases/tag/" in location:
            return location.rstrip("/").rsplit("/releases/tag/", 1)[1]
        raise
    raise UpdateError("Couldn't find the latest release on GitHub")


def parse_sums(text: str) -> dict[str, str]:
    """'<sha256>  <file>' lines -> {file: 'sha256:<hex>'}."""
    sums = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            sums[parts[1].lstrip("*")] = "sha256:" + parts[0].lower()
    return sums


def release_from_web(timeout: float = 15) -> dict:
    """Same shape as the API answer, built without the API (used when its rate limit is reached)."""
    tag = latest_tag_from_web(timeout)
    base = f"{DOWNLOAD_PREFIX}{tag}/"
    sums: dict[str, str] = {}
    try:
        request = urllib.request.Request(base + SUMS_FILE, headers={"User-Agent": f"{APP_NAME}-updater"})
        with _urlopen(request, timeout) as response:
            sums = parse_sums(response.read(65536).decode("utf-8", "ignore"))
    except Exception as exc:
        log.info("No %s for %s (%s)", SUMS_FILE, tag, exc)
    return {
        "tag_name": tag, "draft": False, "prerelease": False, "html_url": f"{RELEASES_PAGE}/tag/{tag}",
        "assets": [{"name": name, "browser_download_url": base + name, "size": 0, "digest": sums.get(name)}
                   for name in KNOWN_ASSETS],
    }


def fetch_latest(timeout: float = 15) -> dict:
    request = urllib.request.Request(LATEST_API, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{APP_NAME}-updater",
    })
    try:
        with _urlopen(request, timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        # GitHub allows 60 anonymous API calls per hour per network; busy shared networks use them up.
        log.info("GitHub API limit reached - reading the release page instead")
        return release_from_web(timeout)


def check(current: str = __version__, fetch: Callable[[], dict] = fetch_latest,
          system: str | None = None, machine: str | None = None) -> Update | None:
    """A newer release for this computer, or None."""
    data = fetch()
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    if not is_newer(tag, current):
        return None
    wanted = asset_name(system, machine)
    asset = next((a for a in data.get("assets", []) if a.get("name") == wanted), None)
    if not asset:
        log.info("Release %s has no %s yet", tag, wanted)
        return None
    url = str(asset.get("browser_download_url") or "")
    if not url.startswith(ALLOWED_PREFIXES):
        raise UpdateError(f"Unexpected download address: {url}")
    return Update(tag.lstrip("vV"), url, int(asset.get("size") or 0), asset.get("digest"),
                  str(data.get("html_url") or RELEASES_PAGE), tag)


def signed_sums(tag: str, opener: Callable = _urlopen) -> dict[str, str]:
    """The release's SHA256SUMS.txt, only if its signature checks out against the built-in key."""
    from .signing import PUBLIC_KEY, SignatureError, verify

    if not tag or "__PUBLIC_KEY__" in PUBLIC_KEY:
        raise UpdateError("This build has no release key, so it can't verify updates")
    base = f"{DOWNLOAD_PREFIX}{tag}/"

    def fetch(name: str) -> bytes:
        request = urllib.request.Request(base + name, headers={"User-Agent": f"{APP_NAME}-updater"})
        try:
            with opener(request, timeout=30) as response:
                return response.read(256 * 1024)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise UpdateError(f"Release {tag} is not signed ({name} missing) - not installing it") from exc
            raise

    sums = fetch(SUMS_FILE)
    signature = fetch(SUMS_FILE + ".sig").decode("ascii", "ignore").strip()
    try:
        verify(sums, signature, PUBLIC_KEY)
    except SignatureError as exc:
        raise UpdateError(f"Release {tag} is not signed with TidyDrop's key - not installing it") from exc
    return parse_sums(sums.decode("utf-8", "ignore"))


def verify_update(update: Update, opener: Callable = _urlopen) -> Update:
    """Pin the download to the SHA-256 from the *signed* fingerprints file."""
    name = update.url.rsplit("/", 1)[-1]
    signed = signed_sums(update.tag or f"v{update.version}", opener).get(name)
    if not signed:
        raise UpdateError(f"{name} is not listed in the signed fingerprints - not installing it")
    if update.digest and update.digest.lower() != signed.lower():
        raise UpdateError(f"{name} does not match its signed fingerprint - not installing it")
    update.digest = signed
    return update


def download(update: Update, folder: Path, opener: Callable = _urlopen) -> Path:
    """Download and verify. Raises UpdateError if size or SHA-256 don't match."""
    target = folder / update.url.rsplit("/", 1)[-1]
    digest = hashlib.sha256()
    request = urllib.request.Request(update.url, headers={"User-Agent": f"{APP_NAME}-updater"})
    with opener(request, timeout=60) as response, open(target, "wb") as out:
        for chunk in iter(lambda: response.read(1 << 20), b""):
            digest.update(chunk)
            out.write(chunk)
    size = target.stat().st_size
    if update.size and size != update.size:
        raise UpdateError(f"Download incomplete ({size} of {update.size} bytes)")
    if not (update.digest and update.digest.lower().startswith("sha256:")):
        target.unlink(missing_ok=True)
        raise UpdateError("No verified fingerprint for this download - not installing it")
    if digest.hexdigest() != update.digest.split(":", 1)[1].lower():
        target.unlink(missing_ok=True)
        raise UpdateError("Downloaded file failed its SHA-256 check - not installing it")
    return target


def _ask_running_app_to_quit() -> None:
    try:
        with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=2) as conn:
            conn.sendall(b"quit")
    except OSError:
        pass


_MAC_SWAP = r"""#!/bin/sh
# TidyDrop updater helper: replace the app bundle, then reopen it.
APP="$1"; NEW="$2"; MNT="$3"
i=0
while pgrep -f "$APP/Contents/MacOS/" >/dev/null 2>&1 && [ $i -lt 120 ]; do sleep 0.5; i=$((i+1)); done
pkill -f "$APP/Contents/MacOS/" >/dev/null 2>&1
sleep 0.5
rm -rf "$APP.previous"
if mv "$APP" "$APP.previous" && ditto "$NEW" "$APP"; then
  rm -rf "$APP.previous"
else
  rm -rf "$APP"; mv "$APP.previous" "$APP"
fi
hdiutil detach "$MNT" -quiet >/dev/null 2>&1
open "$APP"
"""


def prepare(update: Update) -> Path:
    """Download and verify, install nothing yet. Returns the downloaded file."""
    if not FROZEN:
        raise UpdateError("Automatic updates work in the installed app (not when running from source)")
    verify_update(update)  # refuses anything not signed with the publisher's key
    return download(update, Path(tempfile.mkdtemp(prefix="tidydrop-update-")))


def install(update: Update, package: Path, config_folder: Path) -> None:
    """Start installing a prepared download. The running app is closed by the installer/helper."""
    work = package.parent
    (config_folder / MARKER).write_text(json.dumps({"from": __version__, "to": update.version}), encoding="utf-8")

    if sys.platform == "win32":
        subprocess.Popen([str(package), "--install", "--quiet"], cwd=str(work), creationflags=DETACHED | NO_WINDOW)
        return  # the installer asks the running app to quit, replaces it and starts the new version

    if sys.platform == "darwin":
        bundle = Path(sys.executable).resolve().parents[2]
        if bundle.suffix != ".app":
            raise UpdateError("Can't find the TidyDrop app bundle to update")
        mount = work / "mnt"
        mount.mkdir()
        subprocess.run(["hdiutil", "attach", str(package), "-nobrowse", "-quiet", "-mountpoint", str(mount)],
                       check=True, capture_output=True, timeout=120)
        new_app = mount / "TidyDrop.app"
        if not new_app.is_dir():
            raise UpdateError("The downloaded disk image has no TidyDrop.app")
        if not os.access(bundle.parent, os.W_OK):
            raise UpdateError(f"No permission to replace {bundle}")
        helper = work / "swap.sh"
        helper.write_text(_MAC_SWAP, encoding="utf-8")
        subprocess.Popen(["/bin/sh", str(helper), str(bundle), str(new_app), str(mount)], start_new_session=True)
        _ask_running_app_to_quit()
        return

    raise UpdateError("Automatic updates are available on Windows and macOS")


def apply(update: Update, config_folder: Path) -> None:
    """Download, verify and install right away (the button in the Settings window)."""
    install(update, prepare(update), config_folder)


def consume_marker(config_folder: Path) -> str | None:
    """After an update: the version we were updated to (once), else None."""
    path = config_folder / MARKER
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.unlink(missing_ok=True)
    except (OSError, ValueError):
        return None
    return data.get("to") if data.get("to") == __version__ else None


class BackgroundUpdater:
    """Checks now and then while the app runs, and restarts into a new version only when that disturbs nobody."""

    def __init__(self, config_folder: Path, settings: Callable[[], dict], notify: Callable[[str, str], None],
                 moving: threading.RLock | None = None, state: State | None = None,
                 window_open: Callable[[], bool] = window_open):
        self.folder = config_folder
        self.settings = settings
        self.notify = notify
        self.moving = moving or threading.RLock()  # held while a file is being moved
        self.state = state or State(config_folder / "state.json")
        self.window_open = window_open
        self.on_change: Callable[[], None] | None = None  # the menu has to be drawn again
        self.available: Update | None = None  # waits for someone to choose Download
        self.ready: tuple[Update, Path] | None = None  # downloaded, waits for the restart
        self._wanted = False  # someone chose to restart
        self._next_check = 0.0
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="updates").start()

    def stop(self) -> None:
        self._stop.set()

    def _auto(self) -> bool:
        return bool(self.settings().get("auto_update", True))

    def _loop(self) -> None:
        if self._stop.wait(FIRST_CHECK_AFTER):
            return
        while True:
            if self.ready:
                self.try_install()
            elif time.monotonic() >= self._next_check:
                self._next_check = time.monotonic() + CHECK_EVERY
                self.check_now(user=False)
            if self._stop.wait(LOOK_AGAIN):
                return

    # ------------------------------------------------------------ what people see
    @property
    def menu_label(self) -> str:
        """The line at the top of the tray menu, or nothing."""
        if self.ready:
            return f"Restart to update to {self.ready[0].version}"
        return f"Download version {self.available.version}" if self.available else ""

    def menu_clicked(self) -> None:
        if not self.ready:
            self.check_now(user=True, restart=False)
            return
        self._wanted = True
        if self.window_open():
            self.notify("Close the TidyDrop window first", "TidyDrop then restarts and updates by itself.")
        elif self.try_install() == "busy":
            self.notify(APP_NAME, "TidyDrop is moving a file. It restarts and updates right after that.")

    def _changed(self) -> None:
        update = self.ready[0] if self.ready else self.available
        self.state.set("update", update.version if update else None)  # for the Settings window
        if self.on_change:
            self.on_change()

    def _tell_once(self, key: str, title: str, message: str) -> None:
        if whatsnew.told(self.folder) != key:
            whatsnew.set_told(self.folder, key)
            self.notify(title, message)

    # ------------------------------------------------------------ installing
    def try_install(self) -> str:
        """Restart into the downloaded version, unless a file is being moved or the window is open."""
        if not self.ready:
            return "nothing"
        update, package = self.ready
        if not package.exists():  # the system cleaned up its temporary files: download it again
            self.ready, self._next_check = None, 0.0
            self._changed()
            return "gone"
        by_itself = self._auto() or self._wanted
        waits = self.window_open()
        if waits or not by_itself:
            how = "Close the TidyDrop window and it updates by itself." if by_itself and waits else \
                "Choose Restart to update in the TidyDrop menu. It takes a few seconds."
            self._tell_once(f"ready:{update.version}", f"{APP_NAME} {update.version} is ready", how)
            return "waiting"
        if not self.moving.acquire(blocking=False):
            return "busy"
        try:  # holding the lock, so no new file is started while the app closes
            self._tell_once(f"ready:{update.version}", f"{APP_NAME} {update.version} is ready",
                            "TidyDrop restarts by itself in a moment.")
            self.ready = None
            install(update, package, self.folder)
            self._stop.wait(CLOSING_TIME)
            return "updating"
        except Exception as exc:
            self._failed(exc)
            return "error"
        finally:
            self.moving.release()

    def _failed(self, exc: Exception) -> None:
        log.warning("Update failed: %s", exc)
        self.ready, self._wanted = None, False
        self._changed()
        self.notify("Update failed", f"{friendly_error(exc)}\nDownload it from {RELEASES_PAGE}"[:250])

    def check_now(self, user: bool, restart: bool = True) -> str:
        """user=True when someone clicked 'Check for updates' (then always downloads, and restarts when it can)."""
        if self.ready:
            if user:
                self.menu_clicked()
            return "ready"
        if not self._lock.acquire(blocking=False):
            return "already checking"
        try:
            try:
                update = check()
            except Exception as exc:
                log.info("Update check failed: %s", exc)
                if user:
                    self.notify("Couldn't check for updates", friendly_error(exc))
                return "error"
            if not update:
                self.available = None
                self._changed()
                if user:
                    self.notify(APP_NAME, f"You have the latest version (v{__version__}).")
                return "latest"
            if not user and not self._auto():
                return self._offer(update)
            if user:
                self.notify(APP_NAME, f"Downloading version {update.version}.")
            try:
                self.ready, self.available = (update, prepare(update)), None
            except Exception as exc:
                self._failed(exc)
                return "error"
            self._wanted = user and restart
            self._changed()
        finally:
            self._lock.release()
        return self.try_install()

    def _offer(self, update: Update) -> str:
        """Automatic updates are off: say once that there is one, and leave the download to them."""
        self.available = update
        self._changed()
        self._tell_once(f"available:{update.version}", f"{APP_NAME} {update.version} is available",
                        f"Choose Download version {update.version} in the TidyDrop menu.")
        return "available"

    def pretend(self, phase: str, version: str) -> None:
        """For trying out the notices when running from source, where nothing can be updated."""
        if FROZEN:
            return
        update = Update(version, "", 0, None, RELEASES_PAGE)
        if phase == "ready":
            self.ready = (update, self.folder)
            self.try_install()
            self._changed()
        else:
            self._offer(update)
