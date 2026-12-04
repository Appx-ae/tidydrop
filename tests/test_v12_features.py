# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""Scanned PDFs, spreadsheets and the weekly summary."""
import base64
import time
import zipfile
from datetime import datetime

from PIL import Image, ImageDraw

from tidydrop import metadata
from tidydrop.organizer import SUMMARY_EVERY, _size_text

from test_media_ai import FakeOllama

TODAY = datetime.now().strftime("%Y-%m-%d")


# ------------------------------------------------------------------ scanned PDFs
def _scan_pdf(path, rotate=False):
    page = Image.new("RGB", (1240, 1754), "white")  # A4 at 150 dpi, no text layer
    draw = ImageDraw.Draw(page)
    draw.rectangle((100, 100, 700, 180), fill="black")
    page.save(path, "PDF", resolution=150)
    return path


def test_looks_scanned():
    assert metadata.looks_scanned("")
    assert metadata.looks_scanned("Scanned with CamScanner")
    assert not metadata.looks_scanned("Adobe Inc. Invoice IN-58213 Creative Cloud All Apps monthly plan total")


def test_pdf_page_picture(tmp_path):
    data = metadata.pdf_page_picture(_scan_pdf(tmp_path / "scan0001.pdf"))
    assert data and data[:2] == b"\xff\xd8"
    with Image.open(__import__("io").BytesIO(data)) as picture:
        assert max(picture.size) <= metadata.SCAN_SIDE and picture.size[1] > picture.size[0]  # still portrait


def test_scanned_pdf_gets_ai_name(env):
    with FakeOllama(title="Dubai Electricity Bill October 2026") as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_scan_pdf(env.downloads / "scan0001.pdf"))
        assert env.files() == [f"Documents/{TODAY} Dubai Electricity Bill October 2026.pdf"]
        [body] = ollama.generated()
        assert "scanned" in body["prompt"] and base64.b64decode(body["images"][0])[:2] == b"\xff\xd8"


def test_scanned_pdf_without_vision_keeps_normal_name(env):
    with FakeOllama(vision=False) as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_scan_pdf(env.downloads / "scan0001.pdf"))
        assert env.files() == [f"Documents/{TODAY} scan0001.pdf"]
        assert ollama.generated() == []


# ------------------------------------------------------------------ spreadsheets
def _xlsx(path, rows):
    shared = sorted({c for row in rows for c in row if isinstance(c, str)})
    cells = []
    for r, row in enumerate(rows, 1):
        parts = []
        for col, value in enumerate(row):
            ref = f"{chr(65 + col)}{r}"
            if isinstance(value, str):
                parts.append(f'<c r="{ref}" t="s"><v>{shared.index(value)}</v></c>')
            else:
                parts.append(f'<c r="{ref}"><v>{value}</v></c>')
        cells.append(f'<row r="{r}">{"".join(parts)}</row>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/sharedStrings.xml",
                   "<sst>" + "".join(f"<si><t>{s.replace('&', '&amp;')}</t></si>" for s in shared) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet><sheetData>{''.join(cells)}</sheetData></worksheet>")
        z.writestr("xl/worksheets/sheet2.xml", "<worksheet><sheetData><row r=\"1\"><c r=\"A1\" t=\"inlineStr\">"
                                               "<is><t>other sheet</t></is></c></row></sheetData></worksheet>")
    return path


def test_xlsx_text(tmp_path):
    path = _xlsx(tmp_path / "export (4).xlsx", [["Q3 Sales & Returns", "Acme Ltd"], ["Region", "Total"], ["UAE", 15200]])
    text, _title = metadata._xlsx_text(path)
    assert text.splitlines() == ["Q3 Sales & Returns | Acme Ltd", "Region | Total", "UAE | 15200"]


def test_spreadsheet_gets_ai_name(env):
    with FakeOllama(title="Contoso Q3 Sales Report") as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_xlsx(env.downloads / "export (4).xlsx", [["Q3 Sales", "Contoso Ltd"], ["UAE", 15200]]))
        assert env.files() == [f"Spreadsheets/{TODAY} Contoso Q3 Sales Report.xlsx"]
        assert "Q3 Sales | Contoso Ltd" in ollama.generated()[0]["prompt"]


def test_broken_xlsx_is_just_moved(env):
    org = env.organizer()
    org.process(env.write("report.xlsx", b"not a zip"))
    assert env.files() == [f"Spreadsheets/{TODAY} report.xlsx"]


# ------------------------------------------------------------------ weekly summary
def test_size_text():
    assert _size_text(1_395_864_371) == "1.3 GB" and _size_text(5 * 1024 ** 2) == "5 MB" and _size_text(10) == "10 bytes"


def test_weekly_summary(env):
    org = env.organizer()
    sent = []
    org.notifier = lambda title, body: sent.append((title, body))
    org.cfg.settings["notifications"] = True
    start = time.time()
    assert org.weekly_summary(now=start) is None  # first run only starts the clock

    org.process(env.write("a.txt", "1"))
    org.process(env.write("IMG_1.png", b"x"))
    org.journal.add({"file": "big (1).zip", "rule": "Duplicate", "size": 2 * 1024 ** 3, "ops": []})
    org.journal.add({"file": "Setup.exe", "rule": "Expired", "size": 100 * 1024 ** 2, "ops": []})
    sent.clear()

    assert org.weekly_summary(now=start + 3600) is None  # not a week yet
    body = org.weekly_summary(now=time.time() + SUMMARY_EVERY)
    assert sent and sent[-1][0] == "TidyDrop this week"
    assert "Sorted 2 files, 2 renamed" in body
    assert "1 duplicate and 1 old installer" in body and "(2.1 GB)" in body


def test_quiet_week_sends_nothing(env):
    org = env.organizer()
    sent = []
    org.notifier = lambda title, body: sent.append(title)
    org.cfg.settings["notifications"] = True
    org.weekly_summary(now=time.time())
    assert org.weekly_summary(now=time.time() + SUMMARY_EVERY) is None and sent == []


def test_weekly_summary_switch_off(env):
    org = env.organizer(weekly_summary=False)
    org.weekly_summary(now=time.time())
    assert org.state.get("last_summary") is None


def test_overview_summary(env):
    from tidydrop.settings_web import SettingsApi

    org = env.organizer()
    org.process(env.write("a.txt", "1"))
    org.process(env.write("IMG_1.png", b"x"))
    org.journal.add({"file": "big (1).zip", "rule": "Duplicate", "size": 2 * 1024 ** 3, "ops": []})
    old = time.time() - 3 * 86400
    org.journal.add({"file": "Setup.exe", "rule": "Expired", "size": 100 * 1024 ** 2, "ops": [], "ts": old})

    summary = SettingsApi(env.config_dir).get_summary()
    assert summary["today"]["sorted"] == 2 and summary["today"]["duplicates"] == 1
    assert summary["today"]["expired"] == 0  # three days ago: this week, not today
    assert summary["week"]["expired"] == 1 and summary["week"]["freed"] == 2 * 1024 ** 3 + 100 * 1024 ** 2
    assert summary["undoable"] == 2  # the two moves; Trash entries have nothing to put back

    org.undo()
    after = SettingsApi(env.config_dir).get_summary()
    assert after["today"]["sorted"] == 1 and after["undoable"] == 1


def test_overview_knows_when_nothing_happened_yet(env):
    from tidydrop.settings_web import SettingsApi

    env.settings()
    assert SettingsApi(env.config_dir).get_summary()["anything"] is False
    env.organizer(dry_run=True).process(env.write("a.txt", "1"))  # a preview moves nothing
    assert SettingsApi(env.config_dir).get_summary()["anything"] is False
    env.organizer(dry_run=False).process(env.write("b.txt", "2"))
    assert SettingsApi(env.config_dir).get_summary()["anything"] is True
