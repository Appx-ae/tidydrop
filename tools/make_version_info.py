# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Writes assets/version_info.txt: the Windows file properties of the built .exe
(Properties > Details): version, copyright, license and official project link."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tidydrop import (  # noqa: E402
    APP_NAME, COPYRIGHT, LICENSE_ID, ORIGIN, PROJECT_URL, __version__,
)

parts = [int(p) for p in __version__.split(".")[:3]] + [0]
nums = tuple((parts + [0, 0, 0, 0])[:4])
TEXT = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'walidriachy'),
      StringStruct('FileDescription', '{APP_NAME} - keeps your Downloads folder tidy'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', '{APP_NAME}'),
      StringStruct('LegalCopyright', '{COPYRIGHT}. License: {LICENSE_ID}. Free for personal use; not for resale.'),
      StringStruct('OriginalFilename', '{APP_NAME}.exe'),
      StringStruct('ProductName', '{APP_NAME}'),
      StringStruct('ProductVersion', '{__version__}'),
      StringStruct('Comments', 'Official free download: {PROJECT_URL} ({ORIGIN})')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""

out = ROOT / "assets" / "version_info.txt"
out.parent.mkdir(exist_ok=True)
out.write_text(TEXT, encoding="utf-8")
print(f"Windows version info written to {out}")
