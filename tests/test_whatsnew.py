# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
import json
import threading

import pytest

from tidydrop import __version__, updater, whatsnew
from tidydrop.paths import bundled_text

LOG = """# Changelog

## [2.0.0] - 2027-01-01

### Added
- **New page**: shows `files` and
  the [guide](https://example.com).
- **Menu bar (Mac)**: on top.
- **Tray (Windows)**: at the clock.
- Plain entry.

## [1.9.0] - 2026-12-30
- **Old**: no.
"""


def test_changelog_becomes_plain_text():
    mac = whatsnew.items(LOG, "2.0.0", "darwin")
    assert mac == [{"title": "New page", "text": "Shows files and the guide."}, {"title": "Menu bar", "text": "On top."},
                   {"title": "", "text": "Plain entry."}]
    assert [n["title"] for n in whatsnew.items(LOG, "2.0.0", "win32")] == ["New page", "Tray", ""]
    assert whatsnew.items(LOG, "3.0.0") == []


def test_changelog_has_news_for_this_version():
    found = whatsnew.items(bundled_text("CHANGELOG.md"), __version__)
    assert found and all(n["text"] and not set("*`") & set(n["title"] + n["text"]) for n in found)


def test_someone_new_sees_no_news(tmp_path):
    whatsnew.begin(tmp_path)
    (tmp_path / "state.json").write_text("{}")
    whatsnew.begin(tmp_path)
    assert whatsnew.pending(tmp_path) is None


def test_news_is_shown_once_after_an_update(tmp_path):
    (tmp_path / "state.json").write_text("{}")  # an older version was here
    whatsnew.begin(tmp_path)
    whatsnew.set_told(tmp_path, "ready:1.0.0")
    assert whatsnew.pending(tmp_path)["version"] == __version__
    whatsnew.mark_read(tmp_path)
    assert whatsnew.pending(tmp_path) is None
    assert whatsnew.told(tmp_path) == "ready:1.0.0"


class Fixture:
    def __init__(self, folder, monkeypatch):
        self.told, self.installed, self.auto, self.window = [], [], True, False
        self.lock = threading.RLock()
        package = folder / "TidyDrop.dmg"
        package.write_bytes(b"x")
        monkeypatch.setattr(updater, "check", lambda: updater.Update("9.9.9", "", 0, None, ""))
        monkeypatch.setattr(updater, "prepare", lambda update: package)
        monkeypatch.setattr(updater, "install", lambda update, file, where: self.installed.append(update.version))
        monkeypatch.setattr(updater, "CLOSING_TIME", 0)
        self.package, self.folder = package, folder
        self.updates = self.make()

    def make(self):
        return updater.BackgroundUpdater(self.folder, lambda: {"auto_update": self.auto},
                                         lambda title, text: self.told.append(title), moving=self.lock,
                                         window_open=lambda: self.window)


@pytest.fixture
def app(tmp_path, monkeypatch):
    return Fixture(tmp_path, monkeypatch)


def test_updates_by_itself_when_nothing_is_going_on(app):
    assert app.updates.check_now(user=False) == "updating"
    assert app.installed == ["9.9.9"] and app.told == ["TidyDrop 9.9.9 is ready"]


def test_waits_while_a_file_is_moved(app):
    held, release = threading.Event(), threading.Event()

    def move():
        with app.lock:
            held.set()
            release.wait(5)

    mover = threading.Thread(target=move)
    mover.start()
    held.wait(5)
    assert app.updates.check_now(user=False) == "busy"
    assert not app.installed and not app.told
    assert app.updates.menu_label == "Restart to update to 9.9.9"
    release.set()
    mover.join()
    assert app.updates.try_install() == "updating"


def test_waits_for_the_window_and_tells_once(app):
    app.window = True
    app.updates.check_now(user=False)
    app.updates.try_install()
    assert not app.installed and app.told == ["TidyDrop 9.9.9 is ready"]
    again = app.make()  # the app was started again
    again.check_now(user=False)
    assert app.told == ["TidyDrop 9.9.9 is ready"]
    app.window = False
    assert again.try_install() == "updating"


def test_updates_off_offers_download_then_restart(app):
    app.auto = False
    assert app.updates.check_now(user=False) == app.updates.check_now(user=False) == "available"
    assert app.told == ["TidyDrop 9.9.9 is available"]
    assert app.updates.menu_label == "Download version 9.9.9"
    assert json.loads((app.folder / "state.json").read_text())["update"] == "9.9.9"
    app.updates.menu_clicked()
    assert not app.installed and app.updates.menu_label == "Restart to update to 9.9.9"
    assert app.told[-1] == "TidyDrop 9.9.9 is ready"
    app.updates.menu_clicked()
    assert app.installed == ["9.9.9"]


def test_download_that_disappeared_is_fetched_again(app):
    app.window = True
    app.updates.check_now(user=False)
    app.package.unlink()
    assert app.updates.try_install() == "gone" and app.updates.menu_label == ""


def test_failed_update_is_told_and_clears_the_menu(app, monkeypatch):
    def broken(update):
        raise updater.UpdateError("no")

    monkeypatch.setattr(updater, "prepare", broken)
    assert app.updates.check_now(user=False) == "error"
    assert app.told == ["Update failed"] and app.updates.menu_label == ""
