# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""Spotting a download that's an exact copy of something already organized.

Files are first compared by size (cheap); only same-size files get hashed."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path

from .paths import same_path

log = logging.getLogger(__name__)


class DuplicateFinder:
    def __init__(self, root: Path, incoming_folder: Path, max_bytes: int):
        self.root = root
        self.incoming = incoming_folder  # files lying directly here are new downloads, not "originals"
        self.max_bytes = max_bytes
        self._by_size: dict[int, set[str]] = {}
        self._hashes: dict[str, tuple[float, int, str]] = {}
        self._lock = threading.Lock()

    def build(self) -> None:
        """Index every file under the root by size. One directory read per folder: os.scandir
        gives the entry type for free, so only files cost a stat call."""
        count = 0
        by_size: dict[int, set[str]] = {}
        incoming = os.path.normcase(os.path.abspath(self.incoming))
        stack = [os.fspath(self.root)]
        while stack:
            folder = stack.pop()
            skip_files = os.path.normcase(os.path.abspath(folder)) == incoming
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if entry.name.startswith("."):
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif not skip_files and entry.is_file():
                                size = entry.stat().st_size
                                if 0 < size <= self.max_bytes:
                                    by_size.setdefault(size, set()).add(entry.path)
                                count += 1
                        except OSError:
                            continue
            except OSError:
                if folder == os.fspath(self.root):
                    log.exception("Could not index %s for duplicates", self.root)
        with self._lock:
            self._by_size = by_size
        log.info("Duplicate check ready (%d files indexed)", count)

    def add(self, path: Path, size: int) -> None:
        if 0 < size <= self.max_bytes:
            with self._lock:
                self._by_size.setdefault(size, set()).add(str(path))

    def remove(self, path: Path) -> None:
        with self._lock:
            for paths in self._by_size.values():
                paths.discard(str(path))

    def find(self, path: Path, size: int) -> Path | None:
        """An existing file with exactly the same content, or None."""
        if not 0 < size <= self.max_bytes:
            return None
        with self._lock:
            candidates = [Path(p) for p in self._by_size.get(size, ()) if not same_path(p, path)]
        if not candidates:
            return None
        digest = self._hash(path)
        for candidate in candidates:
            try:
                if candidate.is_file() and candidate.stat().st_size == size and self._hash(candidate) == digest:
                    return candidate
            except OSError:
                continue
        return None

    def _hash(self, path: Path) -> str:
        st = path.stat()
        key = str(path)
        cached = self._hashes.get(key)
        if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
            return cached[2]
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        value = digest.hexdigest()
        self._hashes[key] = (st.st_mtime, st.st_size, value)
        return value
