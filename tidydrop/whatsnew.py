# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""What is new in this version, shown once after an update, and which updates people were told about.

The text comes from CHANGELOG.md, which is bundled with the app. What was seen is kept in seen.json."""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path

from . import __version__
from .paths import bundled_text

log = logging.getLogger(__name__)

SEEN = "seen.json"
# Versions up to 1.3.0 did not write seen.json. These files show that one of them was here.
OLDER = ("state.json", "settings.yaml", "rules.yaml")


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # links keep their words
    return re.sub(r"\s+", " ", re.sub(r"[*`]", "", text)).strip()


def items(changelog: str, version: str, system: str = sys.platform) -> list[dict]:
    """The entries of one version as {title, text}. Titles marked (Mac) or (Windows) are only for that system."""
    section = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## |\Z)", changelog, re.S | re.M)
    if not section:
        return []
    out = []
    for entry in re.findall(r"^- (.*(?:\n  .*)*)", section.group(1), re.M):
        match = re.match(r"\*\*(.+?)(?::\*\*|\*\*:)\s*(.*)", entry, re.S)
        title, text = (_plain(match.group(1)), _plain(match.group(2))) if match else ("", _plain(entry))
        if ("(Windows)" if system == "darwin" else "(Mac)") in title:
            continue
        out.append({"title": re.sub(r" \((Mac|Windows)\)", "", title), "text": text[:1].upper() + text[1:]})
    return out


def _read(folder: Path) -> dict:
    try:
        data = json.loads((folder / SEEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(folder: Path, **changes) -> None:
    tmp = folder / (SEEN + ".tmp")
    try:
        tmp.write_text(json.dumps({**_read(folder), **changes}), encoding="utf-8")
        os.replace(tmp, folder / SEEN)
    except OSError:
        log.warning("Could not remember what was read", exc_info=True)


def begin(folder: Path) -> None:
    """Call before anything else writes to the folder: someone new has nothing to catch up on."""
    if "version" not in _read(folder) and not any((folder / name).exists() for name in OLDER):
        _write(folder, version=__version__)


def pending(folder: Path) -> dict | None:
    """What to show after an update, or None. It stays until mark_read()."""
    from .updater import is_newer

    if not is_newer(__version__, str(_read(folder).get("version") or "0")):
        return None
    found = items(bundled_text("CHANGELOG.md"), __version__)
    return {"version": __version__, "items": found} if found else None


def mark_read(folder: Path) -> None:
    _write(folder, version=__version__)


def told(folder: Path) -> str:
    return str(_read(folder).get("told") or "")


def set_told(folder: Path, key: str) -> None:
    _write(folder, told=key)
