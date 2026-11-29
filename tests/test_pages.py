# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""The Settings and installer pages must have valid JavaScript (a single syntax
error silently breaks the whole window)."""
import re
import shutil
import subprocess

import pytest

from tidydrop.installer import INSTALLER_PAGE
from tidydrop.settings_web import PAGE

NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="Node.js is not installed")
@pytest.mark.parametrize("page", [PAGE, INSTALLER_PAGE], ids=["settings", "installer"])
def test_page_script_is_valid_javascript(page, tmp_path):
    script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
    path = tmp_path / "page.js"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("page", [PAGE, INSTALLER_PAGE], ids=["settings", "installer"])
def test_pages_are_offline_and_clean(page):
    allowed = ("http://127.0.0.1:11434", "http://www.w3.org/2000/svg")  # local Ollama, SVG namespace
    for ok in allowed:
        page = page.replace(ok, "")
    assert "http://" not in page
    assert not re.search(r"<(script|link)[^>]+(src|href)=\"https?://", page)  # no CDN files
    assert "backdrop-filter" not in page
    assert "—" not in page  # no em-dashes in UI text
