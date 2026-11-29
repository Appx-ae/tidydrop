# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
import hashlib
import io
import json

import pytest

from tidydrop import updater


@pytest.mark.parametrize("a,b,newer", [
    ("v1.0.1", "1.0.0", True),
    ("v1.0.10", "1.0.9", True),
    ("1.1", "1.0.9", True),
    ("v1.0.0", "1.0.0", False),
    ("v1.0", "1.0.0", False),
    ("v0.9.9", "1.0.0", False),
    ("nightly", "1.0.0", False),
])
def test_is_newer(a, b, newer):
    assert updater.is_newer(a, b) is newer


@pytest.mark.parametrize("system,machine,name", [
    ("win32", "AMD64", "TidyDrop.Setup.exe"),
    ("darwin", "arm64", "TidyDrop.dmg"),
    ("darwin", "x86_64", "TidyDrop-Intel.dmg"),
    ("linux", "x86_64", None),
])
def test_asset_name(system, machine, name):
    assert updater.asset_name(system, machine) == name


def release(tag="v9.9.9", **extra):
    base = "https://github.com/walidriachy/tidydrop/releases/download/" + tag + "/"
    data = {
        "tag_name": tag, "draft": False, "prerelease": False, "html_url": "https://github.com/x",
        "assets": [
            {"name": "TidyDrop.Setup.exe", "browser_download_url": base + "TidyDrop.Setup.exe", "size": 5,
             "digest": "sha256:" + hashlib.sha256(b"hello").hexdigest()},
            {"name": "TidyDrop.dmg", "browser_download_url": base + "TidyDrop.dmg", "size": 5},
        ],
    }
    data.update(extra)
    return data


def test_check_finds_newer_release():
    found = updater.check("1.0.1", fetch=lambda: release(), system="win32", machine="AMD64")
    assert found.version == "9.9.9" and found.url.endswith("TidyDrop.Setup.exe")


def test_check_ignores_same_version_drafts_and_missing_assets():
    assert updater.check("9.9.9", fetch=lambda: release(), system="win32") is None
    assert updater.check("1.0.0", fetch=lambda: release(prerelease=True), system="win32") is None
    assert updater.check("1.0.0", fetch=lambda: release(), system="darwin", machine="x86_64") is None  # no Intel dmg yet


def test_check_refuses_foreign_download_urls():
    data = release()
    data["assets"][0]["browser_download_url"] = "https://evil.example.com/TidyDrop.Setup.exe"
    with pytest.raises(updater.UpdateError):
        updater.check("1.0.0", fetch=lambda: data, system="win32")


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_download_verifies_sha256(tmp_path):
    update = updater.check("1.0.0", fetch=lambda: release(), system="win32")
    path = updater.download(update, tmp_path, opener=lambda req, timeout: FakeResponse(b"hello"))
    assert path.read_bytes() == b"hello"
    with pytest.raises(updater.UpdateError, match="SHA-256"):
        updater.download(update, tmp_path, opener=lambda req, timeout: FakeResponse(b"HELLO"))


def test_download_detects_truncation(tmp_path):
    update = updater.check("1.0.0", fetch=lambda: release(), system="win32")
    with pytest.raises(updater.UpdateError, match="incomplete"):
        updater.download(update, tmp_path, opener=lambda req, timeout: FakeResponse(b"hel"))


def test_marker_reports_update_once(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "__version__", "2.0.0")
    (tmp_path / updater.MARKER).write_text(json.dumps({"from": "1.0.0", "to": "2.0.0"}))
    assert updater.consume_marker(tmp_path) == "2.0.0"
    assert updater.consume_marker(tmp_path) is None


def test_apply_only_in_installed_app(tmp_path):
    update = updater.check("1.0.0", fetch=lambda: release(), system="win32")
    with pytest.raises(updater.UpdateError, match="installed app"):
        updater.apply(update, tmp_path)  # tests run from source, never install anything


def test_uses_a_real_certificate_store():
    import ssl

    ctx = updater.ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED


def test_friendly_errors():
    import ssl
    import urllib.error

    cert = urllib.error.URLError(ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"))
    assert updater.friendly_error(cert) == "Couldn't make a secure connection to GitHub."
    assert "internet" in updater.friendly_error(urllib.error.URLError("timed out"))


def test_parse_sums():
    text = ("a" * 64 + "  TidyDrop.dmg\n" + "B" * 64 + " *TidyDrop.Setup.exe\nnot a line\n")
    sums = updater.parse_sums(text)
    assert sums == {"TidyDrop.dmg": "sha256:" + "a" * 64, "TidyDrop.Setup.exe": "sha256:" + "b" * 64}


def test_api_rate_limit_falls_back_to_release_page(monkeypatch):
    import urllib.error

    def limited(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "rate limit exceeded", {}, None)

    monkeypatch.setattr(updater, "_urlopen", limited)
    monkeypatch.setattr(updater, "release_from_web", lambda timeout=15: release(tag="v7.0.0"))
    found = updater.check("1.0.0", fetch=updater.fetch_latest, system="darwin", machine="arm64")
    assert found.version == "7.0.0" and found.url.endswith("/v7.0.0/TidyDrop.dmg")


def test_other_api_errors_are_not_hidden(monkeypatch):
    import urllib.error

    def broken(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 500, "server error", {}, None)

    monkeypatch.setattr(updater, "_urlopen", broken)
    with pytest.raises(urllib.error.HTTPError):
        updater.fetch_latest()
