# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""License, notice, headers and provenance stay in place."""
import hashlib
import re
import subprocess
import sys
from pathlib import Path

import tidydrop
from tidydrop.installer import INSTALLER_PAGE
from tidydrop.settings_web import PAGE, SettingsApi

ROOT = Path(__file__).resolve().parents[1]
# SHA-256 of the official text at
# https://raw.githubusercontent.com/polyformproject/polyform-licenses/1.0.0/PolyForm-Noncommercial-1.0.0.md
OFFICIAL_SHA256 = "c0ea4a896d2c8c394b29f9427589996db826cd501c512279ff0ed3ef48fabbe5"
NOTICE_LINE = "Required Notice: Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)"


def test_license_is_the_official_text_plus_required_notice():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    body, _, last = text.rstrip("\n").rpartition("\n\n")
    assert last == NOTICE_LINE
    assert hashlib.sha256((body + "\n").encode("utf-8")).hexdigest() == OFFICIAL_SHA256


def test_notice_says_the_important_things():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8").lower()
    for phrase in ("free for personal use", "sell tidydrop", "sell access", "business",
                   "written permission", "license", "notice", "mit license", "v1.1.0"):
        assert phrase in notice, phrase


def test_every_source_file_has_the_header():
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "check_license_headers.py")],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


def test_origin_is_project_specific_and_in_the_pages():
    assert re.fullmatch(r"tidydrop-origin-[0-9a-f]{16}", tidydrop.ORIGIN)
    for page in (PAGE, INSTALLER_PAGE):
        assert f'<meta name="tidydrop-origin" content="{tidydrop.ORIGIN}">' in page
        assert f'<meta name="license" content="{tidydrop.LICENSE_ID}">' in page
        assert "__ORIGIN__" not in page and "__VERSION__" not in page and "__COPYRIGHT__" not in page


def test_about_shows_license_and_official_link(tmp_path):
    info = SettingsApi(tmp_path).about()
    assert info["licenseId"] == "PolyForm-Noncommercial-1.0.0"
    assert info["projectUrl"] == "https://github.com/walidriachy/tidydrop"
    assert NOTICE_LINE in info["licenseText"]
    assert "free for personal use" in info["noticeText"].lower()
    assert info["origin"] == tidydrop.ORIGIN
    assert "If you paid for it" in PAGE


def test_version_line_includes_origin_and_license():
    line = tidydrop.about_line()
    assert tidydrop.ORIGIN in line and "PolyForm-Noncommercial-1.0.0" in line
