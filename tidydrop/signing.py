# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Release signatures (Ed25519).

Each release's SHA256SUMS.txt is signed with the publisher's private key when
GitHub builds the release. The app only installs an update when that signature
checks out against the public key below, so only releases made with the
private key can ever be installed as updates - not files from anyone else, even
if they got into the GitHub account. Users never need a key: the public key is
built in, and it can only check signatures, not make them.
"""
from __future__ import annotations

import base64
import hashlib

# Public half of the TidyDrop release key (safe to publish).
PUBLIC_KEY = "Bw1yAHeFsP4NPudwm9um6RPahf2VRygGtyoXywAlqDI="


class SignatureError(Exception):
    pass


def _raw(b64: str, size: int, what: str) -> bytes:
    try:
        raw = base64.b64decode(b64.strip(), validate=True)
    except ValueError as exc:
        raise SignatureError(f"{what} is not valid base64") from exc
    if len(raw) != size:
        raise SignatureError(f"{what} has the wrong length")
    return raw


# ---------------------------------------------------------------------------------------------
# Ed25519 signature check in pure Python (RFC 8032, section 6 reference code). Verifying needs no
# compiled library, so it works the same inside the packaged Windows and Mac apps. Signing (only
# done on the build machines) uses the `cryptography` package.
# ---------------------------------------------------------------------------------------------
_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _point_add(a, b):
    first = (a[1] - a[0]) * (b[1] - b[0]) % _P
    second = (a[1] + a[0]) * (b[1] + b[0]) % _P
    c = 2 * a[3] * b[3] * _D % _P
    d = 2 * a[2] * b[2] % _P
    e, f, g, h = second - first, d - c, d + c, second + first
    return (e * f, g * h, f * g, e * h)


def _point_mul(scalar: int, point):
    result = (0, 1, 1, 0)
    while scalar > 0:
        if scalar & 1:
            result = _point_add(result, point)
        point = _point_add(point, point)
        scalar >>= 1
    return result


def _point_equal(a, b) -> bool:
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y: int, sign: int):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point_decompress(data: bytes):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def ed25519_verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    a = _point_decompress(public)
    r = _point_decompress(signature[:32])
    if a is None or r is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _Q:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _Q
    return _point_equal(_point_mul(s, _G), _point_add(r, _point_mul(h, a)))


def verify(data: bytes, signature_b64: str, public_key_b64: str = PUBLIC_KEY) -> None:
    """Raises SignatureError unless `signature_b64` is a valid signature of `data`."""
    if not ed25519_verify(_raw(public_key_b64, 32, "Public key"), data, _raw(signature_b64, 64, "Signature")):
        raise SignatureError("The signature does not match TidyDrop's release key")


def sign(data: bytes, private_key_b64: str) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.from_private_bytes(_raw(private_key_b64, 32, "Private key"))
    return base64.b64encode(key.sign(data)).decode("ascii")


# RFC 8032, section 7.1, TEST 1 (empty message).
_TEST_PUBLIC = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
_TEST_SIGNATURE = bytes.fromhex(
    "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")


def self_test() -> None:
    """Proves signature checking works in this build (used by --check-updates)."""
    if not ed25519_verify(_TEST_PUBLIC, b"", _TEST_SIGNATURE):
        raise SignatureError("Signature checking rejected the official test signature")
    if ed25519_verify(_TEST_PUBLIC, b"tampered", _TEST_SIGNATURE):
        raise SignatureError("Signature checking accepted a tampered message")


def new_keypair() -> tuple[str, str]:
    """(private_b64, public_b64) - a fresh Ed25519 key pair."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                serialization.NoEncryption())
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(private).decode(), base64.b64encode(public).decode()
