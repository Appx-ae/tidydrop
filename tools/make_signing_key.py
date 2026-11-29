# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Creates the release signing key pair (run once).

    python tools/make_signing_key.py "<path OUTSIDE the repository>"

Writes the PRIVATE key to that file and puts the PUBLIC key into
tidydrop/signing.py. Store the private key as the GitHub Actions secret
TIDYDROP_SIGNING_KEY, keep a backup (e.g. a password manager), and never commit it.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tidydrop.signing import new_keypair  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    target = Path(sys.argv[1]).resolve()
    if ROOT in target.parents:
        print("Refusing: the private key must be stored OUTSIDE the repository.")
        return 1
    if target.exists():
        print(f"Refusing: {target} already exists (never overwrite an existing key).")
        return 1
    private, public = new_keypair()
    target.write_text(private + "\n", encoding="ascii")
    module = ROOT / "tidydrop" / "signing.py"
    text = module.read_text(encoding="utf-8")
    if 'PUBLIC_KEY = "__PUBLIC_KEY__"' not in text:
        print("tidydrop/signing.py already has a public key - not replacing it.")
        target.unlink()
        return 1
    module.write_text(text.replace('PUBLIC_KEY = "__PUBLIC_KEY__"', f'PUBLIC_KEY = "{public}"'), encoding="utf-8")
    print(f"Private key written to: {target}")
    print(f"Public key put into tidydrop/signing.py: {public}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
