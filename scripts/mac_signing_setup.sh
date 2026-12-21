#!/bin/bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
# Mac build machines: put the Developer ID certificate in a keychain of its own and prepare the
# notarization key, so scripts/build_mac.sh can sign TidyDrop and have Apple check it. The later
# steps read what they need from GITHUB_ENV, so the certificate is only ever visible to this step.
# A release (REQUIRE_SIGNING=1) stops here when a secret is missing. A test build without the secrets
# (a fork, for example) carries on with an ad-hoc signature.
set -euo pipefail

missing=""
for name in APPLE_CERTIFICATE APPLE_CERTIFICATE_PASSWORD APPLE_SIGNING_IDENTITY APPLE_API_KEY_P8 APPLE_API_KEY APPLE_API_ISSUER; do
  if [ -z "${!name:-}" ]; then missing="$missing $name"; fi
done
if [ -n "$missing" ]; then
  if [ "${REQUIRE_SIGNING:-}" = "1" ]; then
    echo "::error::Missing secrets:$missing. Not publishing a Mac app that Apple hasn't checked."
    exit 1
  fi
  echo "::warning::Missing secrets:$missing. This test build only gets an ad-hoc signature."
  exit 0
fi

KC="$RUNNER_TEMP/signing.keychain-db"
KCPASS=$(openssl rand -hex 16)
printf '%s' "$APPLE_CERTIFICATE" | base64 --decode > "$RUNNER_TEMP/cert.p12"
curl -fsSL --retry 3 https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer -o "$RUNNER_TEMP/g2.cer"
security create-keychain -p "$KCPASS" "$KC"
security set-keychain-settings -lut 21600 "$KC"
security unlock-keychain -p "$KCPASS" "$KC"
security import "$RUNNER_TEMP/g2.cer" -k "$KC" || true
security import "$RUNNER_TEMP/cert.p12" -k "$KC" -P "$APPLE_CERTIFICATE_PASSWORD" -T /usr/bin/codesign -T /usr/bin/security
rm -f "$RUNNER_TEMP/cert.p12"
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KCPASS" "$KC" >/dev/null
# shellcheck disable=SC2046
security list-keychains -d user -s "$KC" $(security list-keychains -d user | tr -d '"')

printf '%s' "$APPLE_API_KEY_P8" > "$RUNNER_TEMP/AuthKey.p8"
{
  echo "APPLE_SIGNING_IDENTITY=$APPLE_SIGNING_IDENTITY"
  echo "APPLE_API_KEY=$APPLE_API_KEY"
  echo "APPLE_API_ISSUER=$APPLE_API_ISSUER"
  echo "APPLE_API_KEY_PATH=$RUNNER_TEMP/AuthKey.p8"
  echo "MAC_SIGNING=1"
} >> "$GITHUB_ENV"
echo "Developer ID signing and Apple's check are on."
