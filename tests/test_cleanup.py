# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""'Clean up my Downloads': preview, apply as one batch, undo the batch."""
import zipfile
from datetime import datetime

TODAY = datetime.now().strftime("%Y-%m-%d")


def messy(env):
    env.write("report.txt", "quarterly numbers")
    env.write("report (1).txt", "quarterly numbers")        # exact copy among the loose files
    env.write("Acme catalogue.txt", "Acme carbon parts")      # custom rule
    env.write("ChromeSetup.exe", "MZ")                        # installer
    with zipfile.ZipFile(env.downloads / "pics.zip", "w") as zf:
        zf.writestr("pics/a.txt", "1")
    env.write("big.zip.part", "still downloading")            # in progress: ignored
    (env.downloads / "Mine").mkdir()                          # the user's own folder: ignored


def test_preview_changes_nothing_and_describes_everything(env):
    messy(env)
    org = env.organizer()
    before = env.files()
    plan = {item["file"]: item for item in org.plan_existing()}
    assert env.files() == before  # nothing moved
    assert set(plan) == {"report.txt", "report (1).txt", "Acme catalogue.txt", "ChromeSetup.exe", "pics.zip"}
    assert plan["report (1).txt"]["kind"] == "duplicate" and "report.txt" in plan["report (1).txt"]["note"]
    assert plan["report.txt"]["kind"] == "move" and plan["report.txt"]["newName"] == f"{TODAY} report.txt"
    assert plan["Acme catalogue.txt"]["folder"] == "Acme"
    assert plan["ChromeSetup.exe"]["kind"] == "installer"
    assert plan["pics.zip"]["kind"] == "unzip"


def test_cleanup_applies_only_chosen_files_and_undo_restores_all(env):
    messy(env)
    org = env.organizer()
    plan = org.plan_existing()
    chosen = [i["path"] for i in plan if i["file"] != "ChromeSetup.exe"]  # the user unticked one
    summary = org.cleanup_existing(chosen)
    assert summary["sorted"] == 4 and summary["errors"] == 0
    assert summary["duplicates"] == 1 and summary["unzipped"] == 1
    assert "ChromeSetup.exe" in env.files()  # left alone
    assert f"Documents/{TODAY} report.txt" in env.files()
    assert f"Acme/{TODAY} Acme catalogue.txt" in env.files()
    assert "Archives/pics/a.txt" in env.files()

    message = org.undo_batch(summary["batch"])
    assert "Put back" in message
    files = env.files()
    assert "report.txt" in files and "Acme catalogue.txt" in files
    assert not any(f.startswith(("Documents/", "Acme/", "Archives/")) for f in files)
    assert org.undo_batch(summary["batch"]) == "Nothing to undo for this cleanup."


def test_batch_does_not_leak_into_normal_downloads(env):
    org = env.organizer()
    org.process(env.write("later.txt", "x"))
    assert "batch" not in org.journal.actions()[-1]
