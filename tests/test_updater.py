# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
import base64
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
    base = "https://github.com/Appx-ae/tidydrop/releases/download/" + tag + "/"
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


def test_check_uses_new_address_and_accepts_old_one():
    assert updater.LATEST_API == "https://api.github.com/repos/Appx-ae/tidydrop/releases/latest"
    data = release()
    old = "https://github.com/walidriachy/tidydrop/releases/download/v9.9.9/TidyDrop.Setup.exe"
    data["assets"][0]["browser_download_url"] = old
    assert updater.check("1.0.0", fetch=lambda: data, system="win32").url == old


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


# ----------------------------------------------------------------- signed releases
import urllib.error  # noqa: E402

from tidydrop import signing  # noqa: E402

BASE = "https://github.com/Appx-ae/tidydrop/releases/download/v9.9.9/"


def signed_release(monkeypatch, sums_text=None, signature=None, missing=()):
    """Serve a fake signed release; returns (private_key, files served)."""
    private, public = signing.new_keypair()
    monkeypatch.setattr(signing, "PUBLIC_KEY", public)
    sums = (sums_text or hashlib.sha256(b"hello").hexdigest() + "  TidyDrop.Setup.exe\n").encode()
    files = {"SHA256SUMS.txt": sums, "SHA256SUMS.txt.sig": (signature or signing.sign(sums, private)).encode()}

    def opener(request, timeout):
        name = request.full_url.rsplit("/", 1)[-1]
        if name in missing or name not in files:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        return FakeResponse(files[name])

    return private, opener


def an_update():
    return updater.check("1.0.0", fetch=lambda: release(), system="win32")


def test_signed_release_is_accepted(monkeypatch):
    _, opener = signed_release(monkeypatch)
    update = updater.verify_update(an_update(), opener)
    assert update.digest == "sha256:" + hashlib.sha256(b"hello").hexdigest()


def test_release_without_signature_is_refused(monkeypatch):
    _, opener = signed_release(monkeypatch, missing=("SHA256SUMS.txt.sig",))
    with pytest.raises(updater.UpdateError, match="not signed"):
        updater.verify_update(an_update(), opener)


def test_release_signed_with_another_key_is_refused(monkeypatch):
    other_private, _ = signing.new_keypair()
    sums = hashlib.sha256(b"hello").hexdigest() + "  TidyDrop.Setup.exe\n"
    _, opener = signed_release(monkeypatch, sums_text=sums, signature=signing.sign(sums.encode(), other_private))
    with pytest.raises(updater.UpdateError, match="not signed with TidyDrop's key"):
        updater.verify_update(an_update(), opener)


def test_tampered_fingerprints_are_refused(monkeypatch):
    # Same (correct) key signed the real list, but someone swapped in a different fingerprint.
    private, public = signing.new_keypair()
    monkeypatch.setattr(signing, "PUBLIC_KEY", public)
    real = (hashlib.sha256(b"hello").hexdigest() + "  TidyDrop.Setup.exe\n").encode()
    fake = (hashlib.sha256(b"evil").hexdigest() + "  TidyDrop.Setup.exe\n").encode()
    files = {"SHA256SUMS.txt": fake, "SHA256SUMS.txt.sig": signing.sign(real, private).encode()}
    opener = lambda request, timeout: FakeResponse(files[request.full_url.rsplit("/", 1)[-1]])  # noqa: E731
    with pytest.raises(updater.UpdateError, match="not signed with TidyDrop's key"):
        updater.verify_update(an_update(), opener)


def test_file_not_matching_signed_fingerprint_is_refused(monkeypatch):
    _, opener = signed_release(monkeypatch, sums_text="ab" * 32 + "  TidyDrop.Setup.exe\n")
    with pytest.raises(updater.UpdateError, match="signed fingerprint"):
        updater.verify_update(an_update(), opener)


def test_download_requires_a_verified_fingerprint(tmp_path):
    update = an_update()
    update.digest = None
    with pytest.raises(updater.UpdateError, match="No verified fingerprint"):
        updater.download(update, tmp_path, opener=lambda req, timeout: FakeResponse(b"hello"))


def test_sign_and_verify_roundtrip():
    private, public = signing.new_keypair()
    sig = signing.sign(b"data", private)
    signing.verify(b"data", sig, public)
    with pytest.raises(signing.SignatureError):
        signing.verify(b"other", sig, public)


def test_pure_python_verify_matches_cryptography():
    import os

    for _ in range(25):
        private, public = signing.new_keypair()
        message = os.urandom(os.urandom(1)[0])
        sig = signing.sign(message, private)
        signing.verify(message, sig, public)                       # accepted
        with pytest.raises(signing.SignatureError):
            signing.verify(message + b"!", sig, public)            # changed message
        bad = bytearray(base64.b64decode(sig)); bad[5] ^= 1
        with pytest.raises(signing.SignatureError):
            signing.verify(message, base64.b64encode(bytes(bad)).decode(), public)  # changed signature


def test_official_rfc8032_test_vector():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    secret = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    assert Ed25519PrivateKey.from_private_bytes(secret).sign(b"") == signing._TEST_SIGNATURE
    signing.self_test()


def test_app_code_does_not_need_cryptography_to_verify(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_cryptography(name, *args, **kwargs):
        if name.startswith("cryptography"):
            raise ImportError("not bundled")
        return real_import(name, *args, **kwargs)

    private, public = signing.new_keypair()
    sig = signing.sign(b"release", private)
    monkeypatch.setattr(builtins, "__import__", no_cryptography)
    signing.verify(b"release", sig, public)
    signing.self_test()
