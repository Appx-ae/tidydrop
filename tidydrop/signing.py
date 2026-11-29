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


def verify(data: bytes, signature_b64: str, public_key_b64: str = PUBLIC_KEY) -> None:
    """Raises SignatureError unless `signature_b64` is a valid signature of `data`."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key = Ed25519PublicKey.from_public_bytes(_raw(public_key_b64, 32, "Public key"))
    try:
        key.verify(_raw(signature_b64, 64, "Signature"), data)
    except InvalidSignature as exc:
        raise SignatureError("The signature does not match TidyDrop's release key") from exc


def sign(data: bytes, private_key_b64: str) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.from_private_bytes(_raw(private_key_b64, 32, "Private key"))
    return base64.b64encode(key.sign(data)).decode("ascii")


def self_test() -> None:
    """Proves signature checking works in this build (used by --check-updates)."""
    private, public = new_keypair()
    verify(b"tidydrop", sign(b"tidydrop", private), public)
    try:
        verify(b"tampered", sign(b"tidydrop", private), public)
    except SignatureError:
        return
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
