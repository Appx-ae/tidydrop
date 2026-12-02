# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""AI renaming on the user's PC through PC Bridge, and naming files later when the PC was off."""
import json
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tidydrop import ai as ai_mod
from tidydrop import organizer as organizer_mod

TODAY = datetime.now().strftime("%Y-%m-%d")


class FakeServer:
    """A pretend PC Bridge local AI address (or a pretend local Ollama with bridge=False)."""

    def __init__(self, bridge=True, online=True, title="Dubai Electricity Bill October", pc_name="Office PC"):
        self.bridge, self.online, self.title, self.pc_name = bridge, online, title, pc_name
        self.calls: list[tuple[str, dict]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fake.calls.append((self.path, {}))
                if self.path == "/pcbridge/status" and fake.bridge:
                    return self._send(200, {"service": "pc-bridge-ai", "version": "0.2.0",
                                            "pc_online": fake.online, "pc_name": fake.pc_name})
                if self.path == "/api/tags":
                    if fake.bridge and not fake.online:
                        return self._send(503, {"error": "pc offline"})
                    return self._send(200, {"models": [{"name": "gemma3:12b"}]})
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append((self.path, body))
                if fake.bridge and not fake.online:
                    return self._send(503, {"error": "pc offline"})
                if self.path == "/api/show":
                    return self._send(200, {"capabilities": ["completion", "vision"]})
                return self._send(200, {"response": json.dumps({"title": fake.title})})

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def generated(self):
        return [body for path, body in self.calls if path == "/api/generate"]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.shutdown()


@pytest.fixture
def bridge(monkeypatch):
    with FakeServer() as fake:
        monkeypatch.setattr(organizer_mod, "PCBRIDGE_URL", fake.url)
        monkeypatch.setattr(organizer_mod, "pcbridge_status",
                            lambda refresh=False: ai_mod.pcbridge_status(refresh=True, url=fake.url))
        yield fake


def ai_settings(**extra):
    return {"enabled": True, "url": "http://127.0.0.1:9", "model": "local-model", "timeout_seconds": 10,
            "pc_model": "gemma3:12b", **extra}


# ------------------------------------------------------------------ detecting PC Bridge
def test_detects_pc_bridge():
    with FakeServer(online=False) as fake:
        status = ai_mod.pcbridge_status(refresh=True, url=fake.url)
        assert status == {"pc_online": False, "pc_name": "Office PC", "version": "0.2.0"}


def test_plain_ollama_is_not_mistaken_for_pc_bridge():
    with FakeServer(bridge=False) as fake:
        assert ai_mod.pcbridge_status(refresh=True, url=fake.url) is None
    assert ai_mod.pcbridge_status(refresh=True, url="http://127.0.0.1:9") is None  # nothing there


# ------------------------------------------------------------------ PC on
def test_pc_on_names_the_file_on_the_pc(env, bridge):
    org = env.organizer(ai=ai_settings())
    org.process(env.write("scan0001.txt", "DEWA electricity bill October 2026 account 2045"))
    assert env.files() == [f"Documents/{TODAY} Dubai Electricity Bill October.txt"]
    [body] = bridge.generated()
    assert body["model"] == "gemma3:12b" and "keep_alive" not in body  # the PC keeps its models warm
    assert org.waiting_for_pc() == 0


def test_switch_off_uses_this_computer(env, bridge):
    with FakeServer(bridge=False, title="Local Name") as local:
        org = env.organizer(ai=ai_settings(use_pc_bridge=False, url=local.url))
        org.process(env.write("scan0001.txt", "some invoice text"))
        assert env.files() == [f"Documents/{TODAY} Local Name.txt"]
        assert bridge.generated() == []
        assert local.generated()[0]["keep_alive"] == organizer_mod.LOCAL_KEEP_ALIVE  # freed a minute later


# ------------------------------------------------------------------ PC off: name it later
def test_pc_off_sorts_now_and_names_later(env, bridge):
    bridge.online = False
    org = env.organizer(ai=ai_settings())
    sent = []
    org.notifier = lambda title, body: sent.append((title, body))
    org.cfg.settings["notifications"] = True
    org.process(env.write("scan0001.txt", "DEWA electricity bill October 2026"))
    assert env.files() == [f"Documents/{TODAY} scan0001.txt"]  # sorted straight away, normal name
    assert org.waiting_for_pc() == 1 and bridge.generated() == []
    assert "AI name when your PC is on" in sent[-1][1]

    assert org.name_waiting_files() == []  # PC still off: keeps waiting
    assert org.waiting_for_pc() == 1

    bridge.online = True
    assert org.name_waiting_files() == [f"{TODAY} Dubai Electricity Bill October.txt"]
    assert env.files() == [f"Documents/{TODAY} Dubai Electricity Bill October.txt"]
    assert org.waiting_for_pc() == 0
    assert sent[-1][0] == "Your PC named 1 file"
    last = org.journal.actions()[-1]
    assert last["rule"] == "AI name from your PC"

    org.undo(last["id"])  # Undo gives the file its earlier name back
    assert env.files() == [f"Documents/{TODAY} scan0001.txt"]


def test_pc_going_off_mid_request_waits(env, bridge, monkeypatch):
    org = env.organizer(ai=ai_settings())
    monkeypatch.setattr(organizer_mod, "pcbridge_status", lambda refresh=False: {"pc_online": True, "pc_name": "PC"})
    bridge.online = False  # status said on, but the request finds it off
    org.process(env.write("notes.txt", "meeting notes"))
    assert env.files() == [f"Documents/{TODAY} notes.txt"] and org.waiting_for_pc() == 1


def test_files_you_renamed_or_moved_are_left_alone(env, bridge):
    bridge.online = False
    org = env.organizer(ai=ai_settings())
    org.process(env.write("scan0001.txt", "DEWA bill"))
    org.process(env.write("scan0002.txt", "Another bill"))
    (env.downloads / "Documents" / f"{TODAY} scan0001.txt").rename(env.downloads / "Documents" / "My bill.txt")
    bridge.online = True
    assert org.name_waiting_files() == [f"{TODAY} Dubai Electricity Bill October.txt"]  # only scan0002
    assert "Documents/My bill.txt" in env.files()
    assert org.waiting_for_pc() == 0


def test_old_waiting_files_keep_their_normal_name(env, bridge):
    bridge.online = False
    org = env.organizer(ai=ai_settings())
    org.process(env.write("scan0001.txt", "DEWA bill"))
    bridge.online = True
    assert org.name_waiting_files(now=time.time() + 8 * 86400) == []
    assert env.files() == [f"Documents/{TODAY} scan0001.txt"] and org.waiting_for_pc() == 0


def test_pc_off_with_mac_fallback_uses_this_computer(env, bridge):
    bridge.online = False
    with FakeServer(bridge=False, title="Mac Name") as local:
        org = env.organizer(ai=ai_settings(mac_fallback=True, url=local.url))
        org.process(env.write("scan0001.txt", "some text"))
        assert env.files() == [f"Documents/{TODAY} Mac Name.txt"] and org.waiting_for_pc() == 0


def test_turning_ai_off_clears_the_waiting_list(env, bridge):
    bridge.online = False
    org = env.organizer(ai=ai_settings())
    org.process(env.write("scan0001.txt", "DEWA bill"))
    org.cfg.settings["ai"]["enabled"] = False
    bridge.online = True
    assert org.name_waiting_files() == [] and org.waiting_for_pc() == 0
    assert env.files() == [f"Documents/{TODAY} scan0001.txt"]


def test_files_the_ai_would_not_name_never_wait(env, bridge):
    bridge.online = False
    org = env.organizer(ai=ai_settings())
    org.process(env.write("Setup.exe", b"MZ"))
    org.process(env.write("Paris trip.png", b"x"))
    assert org.waiting_for_pc() == 0


# ------------------------------------------------------------------ Settings window
def test_settings_keep_the_pc_choices(tmp_path):
    from tidydrop import settings_web
    from tidydrop.config import load_settings

    api = settings_web.SettingsApi(tmp_path)
    settings = api.get_state()["settings"]
    assert settings["ai"]["use_pc_bridge"] is True and settings["ai"]["mac_fallback"] is False
    settings["ai"].update(use_pc_bridge=False, mac_fallback=True, pc_model="qwen2.5vl:7b")
    settings["watch_folder"] = ""
    assert api.save_settings(settings)["ok"]
    saved = load_settings(tmp_path)["ai"]
    assert (saved["use_pc_bridge"], saved["mac_fallback"], saved["pc_model"]) == (False, True, "qwen2.5vl:7b")


def test_settings_test_button_on_the_pc(tmp_path, monkeypatch):
    from tidydrop import settings_web

    with FakeServer(online=False) as fake:
        monkeypatch.setattr(settings_web, "PCBRIDGE_URL", fake.url)
        api = settings_web.SettingsApi(tmp_path)
        assert api.test_ai_sample(fake.url, "gemma3:12b", 10)["reason"] == "pcoff"
        fake.online = True
        result = api.test_ai_sample(fake.url, "gemma3:12b", 10)
        assert result["ok"] and result["vision"]


def test_pc_bridge_link_is_allowed(monkeypatch):
    from tidydrop import settings_web

    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    settings_web.SettingsApi(Path(".")).open_link("pcbridge")
    assert opened == ["https://github.com/Appx-ae/pc-gpu-bridge"]
