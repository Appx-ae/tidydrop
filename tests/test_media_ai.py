# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""AI names for pictures and videos."""
import base64
import io
import json
import subprocess
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image

from tidydrop import metadata
from tidydrop import organizer as organizer_mod
from tidydrop.naming import is_generic_media_name

TODAY = datetime.now().strftime("%Y-%m-%d")


@pytest.mark.parametrize("stem", [
    "IMG_4821", "IMG_20261120_140322", "PXL_20261120_140322123", "DSC01234", "image (3)", "download",
    "Screenshot 2026-11-20 at 14.03.22", "Screenshot_20261120-140322_Chrome", "Screen Recording 2026-11-20 at 10.01.02",
    "WhatsApp Image 2026-11-20 at 14.03.22", "photo_2026-11-20_14-03-22", "unnamed", "untitled (1)",
    "9f86d081884c7d659a2feaa0c55ad015", "1700000000123", "VID_20261120_140322", "Snapshot 3",
    "988-1200x800", "1500x1000", "a1b2-77", "2026-11-20 14.03.22",
])
def test_generic_media_names(stem):
    assert is_generic_media_name(stem)


@pytest.mark.parametrize("stem", [
    "Paris trip", "Screenshot of bank error", "Video Paris", "Mum birthday cake", "Photo of the new car",
    "RS5 bodykit render", "Logo final v2",
])
def test_names_people_chose_are_kept(stem):
    assert not is_generic_media_name(stem)


def _png(path, size=(1600, 900), mode="RGBA"):
    Image.new(mode, size, (200, 30, 30, 0) if mode == "RGBA" else (200, 30, 30)).save(path)
    return path


def test_picture_preview_is_small_jpeg(tmp_path):
    data = metadata.picture_preview(_png(tmp_path / "big.png"))
    assert data[:2] == b"\xff\xd8"
    with Image.open(io.BytesIO(data)) as image:
        assert max(image.size) <= metadata.PREVIEW_SIDE
        assert image.getpixel((5, 5)) == (255, 255, 255) or sum(image.getpixel((5, 5))) > 740  # see-through -> white


def test_picture_preview_unreadable(tmp_path):
    bad = tmp_path / "broken.jpg"
    bad.write_bytes(b"not a picture")
    assert metadata.picture_preview(bad) is None


@pytest.mark.skipif(not metadata._find_ffmpeg(), reason="ffmpeg not installed")
def test_video_frame_with_ffmpeg(tmp_path):
    video = tmp_path / "clip.mp4"
    subprocess.run([metadata._find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=10",
                    "-t", "3", "-pix_fmt", "yuv420p", str(video)], check=True, creationflags=metadata.NO_WINDOW)
    frame = metadata.video_frame(video, 3.0)
    assert frame and frame[:2] == b"\xff\xd8"
    with Image.open(io.BytesIO(frame)) as image:
        assert image.size[0] <= metadata.PREVIEW_SIDE


# ------------------------------------------------------------------ with a pretend Ollama
class FakeOllama:
    def __init__(self, vision=True, title="Golden Retriever on the Beach"):
        self.vision, self.title, self.calls = vision, title, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.calls.append((self.path, body))
                if self.path == "/api/show":
                    reply = {"capabilities": ["completion", "vision"] if fake.vision else ["completion"]}
                else:
                    reply = {"response": json.dumps({"title": fake.title})}
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def settings(self, **extra):
        return {"enabled": True, "url": f"http://127.0.0.1:{self.server.server_port}", "model": "gemma3:12b",
                "timeout_seconds": 10, **extra}

    def generated(self):
        return [body for path, body in self.calls if path == "/api/generate"]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.shutdown()


def test_photo_gets_ai_name(env):
    with FakeOllama() as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_png(env.downloads / "IMG_4821.png", mode="RGB"))
        assert env.files() == [f"Images/{TODAY} Golden Retriever on the Beach.png"]
        [body] = ollama.generated()
        assert body["model"] == "gemma3:12b" and "picture" in body["prompt"]
        assert base64.b64decode(body["images"][0])[:2] == b"\xff\xd8"


def test_screenshot_gets_ai_name(env):
    with FakeOllama(title="Chrome Bank Login Error") as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_png(env.downloads / "Screenshot 2026-11-20 at 14.03.22.png"))
        assert env.files() == [f"Images/Screenshots/{TODAY} Chrome Bank Login Error.png"]


def test_name_you_chose_is_not_sent_to_ai(env):
    with FakeOllama() as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_png(env.downloads / "Paris trip.png", mode="RGB"))
        assert env.files() == [f"Images/{TODAY} Paris trip.png"]
        assert ollama.generated() == []


def test_model_without_vision_keeps_normal_names(env):
    with FakeOllama(vision=False) as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(_png(env.downloads / "IMG_4821.png", mode="RGB"))
        assert env.files() == [f"Images/{TODAY} IMG 4821.png"]
        assert ollama.generated() == []


def test_pictures_switch_off(env):
    with FakeOllama() as ollama:
        org = env.organizer(ai=ollama.settings(pictures_and_videos=False))
        org.process(_png(env.downloads / "IMG_4821.png", mode="RGB"))
        assert env.files() == [f"Images/{TODAY} IMG 4821.png"]
        assert ollama.calls == []


def test_video_gets_ai_name(env, monkeypatch):
    frame = io.BytesIO()
    Image.new("RGB", (64, 36)).save(frame, "JPEG")
    asked = []
    monkeypatch.setattr(organizer_mod, "video_frame", lambda path, duration: asked.append(path.name) or frame.getvalue())
    with FakeOllama(title="Birthday Cake With Candles") as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(env.write("VID_20261120_140322.mp4", b"\x00" * 64))
        assert asked == ["VID_20261120_140322.mp4"]
        assert "video" in ollama.generated()[0]["prompt"]
        assert env.files()[0].startswith(f"Videos/{TODAY} Birthday Cake With Candles")


def test_video_without_frame_keeps_normal_name(env, monkeypatch):
    monkeypatch.setattr(organizer_mod, "video_frame", lambda path, duration: None)  # e.g. no ffmpeg
    with FakeOllama() as ollama:
        org = env.organizer(ai=ollama.settings())
        org.process(env.write("VID_20261120_140322.mp4", b"\x00" * 64))
        assert ollama.generated() == []
        assert len(env.files()) == 1 and env.files()[0].startswith("Videos/")
