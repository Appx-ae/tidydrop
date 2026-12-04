# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
import time
from datetime import datetime

from tidydrop.config import load_config
from tidydrop.watcher import Watcher

TODAY = datetime.now().strftime("%Y-%m-%d")


def wait_for(check, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return True
        time.sleep(0.2)
    return False


def test_new_download_is_organized(env):
    org = env.organizer()
    watcher = Watcher(org, env.config_dir)
    watcher.start()
    try:
        # simulate a browser: write a temp file, then rename it when done
        temp = env.downloads / "Unconfirmed 1234.crdownload"
        temp.write_text("Acme order")
        time.sleep(1.5)
        assert (env.downloads / "Unconfirmed 1234.crdownload").exists()  # in-progress file untouched
        temp.rename(env.downloads / "order.txt")
        assert wait_for(lambda: env.files() == [f"Acme/{TODAY} order.txt"]), env.files()
    finally:
        watcher.stop()


def test_rules_reload_and_bad_rules_keep_old(env):
    org = env.organizer()
    watcher = Watcher(org, env.config_dir)
    notes = []
    watcher.notify = lambda title, message: notes.append(title)
    watcher.start()
    try:
        rules = env.config_dir / "rules.yaml"
        rules.write_text(rules.read_text(encoding="utf-8").replace("move_to: Acme", "move_to: Brand/Acme"),
                         encoding="utf-8")
        assert wait_for(lambda: any(r.move_to == "Brand/Acme" for r in org.cfg.rules), 10)
        rules.write_text("rules: [broken", encoding="utf-8")
        assert wait_for(lambda: notes, 10)
        assert any(r.move_to == "Brand/Acme" for r in org.cfg.rules)  # old rules still active
    finally:
        watcher.stop()


def test_live_status_and_shared_pause(env):
    import json

    from tidydrop.settings_web import SettingsApi

    org = env.organizer(settle_seconds=3)
    watcher = Watcher(org, env.config_dir)
    changes = []
    watcher.on_pause_change = lambda: changes.append(watcher.paused)
    live = env.config_dir / "live.json"
    steps = []
    watcher.start()
    org.on_step = lambda: (steps.append(dict(org.current) if org.current else None), watcher._live_changed.set())
    try:
        # paused from the window: the watcher follows, the file waits
        org.state.set("paused", True)
        assert wait_for(lambda: watcher.paused and changes == [True], 5)
        env.write("order.txt", "Acme order")
        watcher.notice(env.downloads / "order.txt")
        assert wait_for(lambda: live.exists() and json.loads(live.read_text())["paused"]
                        and [p["name"] for p in json.loads(live.read_text())["pending"]] == ["order.txt"], 5)
        time.sleep(4)
        assert (env.downloads / "order.txt").exists()  # still waiting while paused

        org.state.set("paused", False)
        assert wait_for(lambda: env.files() == [f"Acme/{TODAY} order.txt"], 15), env.files()
        assert changes == [True, False]
        names = [s and s["step"] for s in steps]
        assert names[:3] == ["inspect", "name", "sort"] and names[-1] is None
        assert steps[2]["dest"] == "Acme"
        assert wait_for(lambda: json.loads(live.read_text())["pending"] == []
                        and json.loads(live.read_text())["processed"] == 1, 5)
    finally:
        watcher.stop()
    assert not live.exists()  # cleared when the app stops


def test_window_sets_preview_mode_and_reads_live(env, monkeypatch):
    from tidydrop import settings_web
    from tidydrop.config import load_settings
    from tidydrop.settings_web import SettingsApi

    env.settings()
    api = SettingsApi(env.config_dir)
    assert api.set_dry_run(True)["ok"] and load_settings(env.config_dir)["dry_run"] is True
    assert api.set_dry_run(False)["ok"] and load_settings(env.config_dir)["dry_run"] is False

    monkeypatch.setattr(settings_web, "_app_running", lambda: False)
    assert api.get_live()["running"] is False
    assert api.set_paused(True)["ok"] is False  # nothing to pause

    monkeypatch.setattr(settings_web, "_app_running", lambda: True)
    api._running_at = -10.0
    (env.config_dir / "live.json").write_text('{"pending": [{"name": "a.pdf", "state": "settling", "left": 2}], "current": null}')
    assert api.set_paused(True)["ok"]
    live = api.get_live()
    assert live["running"] and live["paused"] and live["pending"][0]["name"] == "a.pdf"


def test_preview_reports_a_file_once_then_sorts_it_when_turned_off(env, monkeypatch):
    from tidydrop import watcher as watcher_mod

    monkeypatch.setattr(watcher_mod, "RESCAN_EVERY", 1)
    org = env.organizer(dry_run=True)
    watcher = Watcher(org, env.config_dir)
    watcher.start()
    try:
        env.write("order.txt", "Acme order")
        assert wait_for(lambda: len(org.journal.actions()) == 1)
        time.sleep(4)  # several rescans
        assert len(org.journal.actions()) == 1 and env.files() == ["order.txt"]
        org.cfg.settings["dry_run"] = False  # as the tray's Preview switch does
        assert wait_for(lambda: env.files() == [f"Acme/{TODAY} order.txt"]), env.files()
    finally:
        watcher.stop()
