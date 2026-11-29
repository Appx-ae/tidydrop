# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Checks that every source file starts with the project's two-line license header.

    python tools/check_license_headers.py          # check (exit code 1 if any are missing)
    python tools/check_license_headers.py --fix    # add the header where it's missing

A first line starting with "#!" (shebang) stays first; the header goes right after it.
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = [
    "# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0",
    "# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)",
]
EXTENSIONS = {".py", ".pyw", ".sh", ".ps1"}
SKIP_DIRS = {".venv", ".venv-mac", "build", "dist", "assets", "__pycache__", ".git", ".pytest_cache"}


def source_files() -> list[Path]:
    try:
        listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout.splitlines()
        files = [ROOT / name for name in listed]
    except (OSError, subprocess.CalledProcessError):
        files = [p for p in ROOT.rglob("*") if not SKIP_DIRS.intersection(p.relative_to(ROOT).parts)]
    return sorted(p for p in files if p.suffix in EXTENSIONS and p.is_file())


def has_header(lines: list[str]) -> bool:
    start = 1 if lines and lines[0].startswith("#!") else 0
    return [line.rstrip("\r\n") for line in lines[start:start + 2]] == HEADER


def add_header(path: Path) -> None:
    text = path.read_text(encoding="utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    header = [h + newline for h in HEADER]
    if lines and lines[0].startswith("#!"):
        lines = lines[:1] + header + lines[1:]
    else:
        lines = header + lines
    path.write_text("".join(lines), encoding="utf-8", newline="")


def main() -> int:
    fix = "--fix" in sys.argv
    missing = []
    for path in source_files():
        lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
        if not has_header(lines):
            if fix:
                add_header(path)
            missing.append(path.relative_to(ROOT).as_posix())
    files = len(source_files())
    if missing and not fix:
        print("Missing the license header (run: python tools/check_license_headers.py --fix):")
        for name in missing:
            print("  " + name)
        return 1
    if fix and missing:
        print(f"Added the license header to {len(missing)} file(s).")
    print(f"License headers OK in {files} source files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
