# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Signs a release's SHA256SUMS.txt -> SHA256SUMS.txt.sig (used by the release job).

    TIDYDROP_SIGNING_KEY=<private key> python tools/sign_release.py artifacts/SHA256SUMS.txt

Refuses to run without the key, and checks the new signature against the public
key built into the app, so a wrong secret can never produce a release the app
would reject.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tidydrop.signing import PUBLIC_KEY, SignatureError, sign, verify  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: sign_release.py <path to SHA256SUMS.txt>")
        return 2
    key = os.environ.get("TIDYDROP_SIGNING_KEY", "").strip()
    if not key:
        print("TIDYDROP_SIGNING_KEY is not set - releases must be signed.")
        return 1
    sums = Path(sys.argv[1])
    data = sums.read_bytes()
    signature = sign(data, key)
    try:
        verify(data, signature, PUBLIC_KEY)
    except SignatureError:
        print("The signing key does not match the public key built into the app - not signing.")
        return 1
    sums.with_name(sums.name + ".sig").write_text(signature + "\n", encoding="ascii")
    print(f"Signed {sums.name} -> {sums.name}.sig")
    return 0


if __name__ == "__main__":
    sys.exit(main())
