#!/bin/bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
# Builds the Mac disk image "dist/TidyDrop.dmg" (or TidyDrop-Intel.dmg) on a Mac.
# Needs Python 3.12+ (python.org installer or `brew install python`).
# Run in Terminal:
#   bash scripts/build_mac.sh             build the .dmg
#   bash scripts/build_mac.sh --install   build, then install into /Applications to test it
# Afterwards the loose dist/TidyDrop.app and build/ are deleted, so macOS (Spotlight,
# Launchpad, "Open With") never shows a second TidyDrop. Only the .dmg stays.
# KEEP_APP=1 keeps dist/TidyDrop.app (the CI build checks it after building).
set -euo pipefail
cd "$(dirname "$0")/.."

INSTALL=""
for arg in "$@"; do
  case "$arg" in
    --install) INSTALL="yes" ;;
    *) echo "Unknown option: $arg (use --install)"; exit 1 ;;
  esac
done

PYTHON="${PYTHON:-python3}"
if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
  echo "Python 3.12 or newer is needed. Install it from python.org (recommended) and run again."
  exit 1
fi
if ! "$PYTHON" -c 'import tkinter' 2>/dev/null; then
  echo "This Python has no Tk (needed for the Settings window)."
  echo "Use the python.org installer, or with Homebrew run:  brew install python-tk"
  exit 1
fi
if [ ! -d .venv-mac ]; then "$PYTHON" -m venv .venv-mac; fi
source .venv-mac/bin/activate
python -m pip install --upgrade pip --quiet
python -m pip install -r requirements-dev.txt --quiet
python tools/make_icons.py
python tools/check_license_headers.py
python -m pytest -q

python -m PyInstaller --noconfirm --clean --windowed \
  --name "TidyDrop" \
  --icon assets/icon.icns \
  --add-data "LICENSE:." \
  --add-data "NOTICE:." \
  --add-data "CHANGELOG.md:." \
  --osx-bundle-identifier com.tidydrop.app \
  --hidden-import pystray._darwin \
  --hidden-import webview.platforms.cocoa \
  --exclude-module cryptography \
  run.pyw

APP="dist/TidyDrop.app"
# Menu-bar only app: no Dock icon.
plutil -insert LSUIElement -bool true "$APP/Contents/Info.plist" 2>/dev/null \
  || plutil -replace LSUIElement -bool true "$APP/Contents/Info.plist"
# Version, copyright and license shown in Finder's Get Info.
eval "$(python - <<'PY'
from tidydrop import __version__, COPYRIGHT, LICENSE_ID, ORIGIN, PROJECT_URL
print(f'TD_VERSION="{__version__}"')
print(f'TD_COPYRIGHT="{COPYRIGHT}. License: {LICENSE_ID}. Free for personal use; not for resale. {PROJECT_URL}"')
print(f'TD_ORIGIN="{ORIGIN}"')
PY
)"
for key in CFBundleShortVersionString CFBundleVersion; do
  plutil -replace "$key" -string "$TD_VERSION" "$APP/Contents/Info.plist"
done
plutil -replace NSHumanReadableCopyright -string "$TD_COPYRIGHT" "$APP/Contents/Info.plist"
plutil -replace TDOrigin -string "$TD_ORIGIN" "$APP/Contents/Info.plist"
# Signing. With a Developer ID (APPLE_SIGNING_IDENTITY, in the keychain) the app is signed with the
# hardened runtime and, when the notarization key is set too (APPLE_API_KEY_PATH, APPLE_API_KEY,
# APPLE_API_ISSUER), checked by Apple, so macOS opens it with no warning at all. Without them: an
# ad-hoc signature, fine for your own Mac.
IDENTITY="${APPLE_SIGNING_IDENTITY:-}"
NOTARIZE=""
if [ -n "$IDENTITY" ] && [ -n "${APPLE_API_KEY_PATH:-}" ] && [ -n "${APPLE_API_KEY:-}" ] && [ -n "${APPLE_API_ISSUER:-}" ]; then
  NOTARIZE="yes"
fi

notarize() {  # $1: a .zip or .dmg to send to Apple; waits for the answer
  local out id
  out=$(xcrun notarytool submit "$1" --key "$APPLE_API_KEY_PATH" --key-id "$APPLE_API_KEY" \
        --issuer "$APPLE_API_ISSUER" --wait --timeout 30m 2>&1) || true
  echo "$out"
  if ! echo "$out" | grep -q "status: Accepted"; then
    id=$(echo "$out" | sed -n 's/^ *id: //p' | head -1)
    if [ -n "$id" ]; then
      xcrun notarytool log "$id" --key "$APPLE_API_KEY_PATH" --key-id "$APPLE_API_KEY" --issuer "$APPLE_API_ISSUER" || true
    fi
    echo "Apple did not accept $1 (see above)."
    return 1
  fi
}

if [ -n "$IDENTITY" ]; then
  echo "Signing with: $IDENTITY"
  codesign --force --deep --options runtime --timestamp \
    --entitlements scripts/entitlements.mac.plist --sign "$IDENTITY" "$APP"
  codesign --verify --deep --strict --verbose=2 "$APP"
  if [ -n "$NOTARIZE" ]; then
    echo "Sending the app to Apple for notarization..."
    ZIP="$(mktemp -d)/TidyDrop.zip"
    ditto -c -k --keepParent "$APP" "$ZIP"
    notarize "$ZIP"
    xcrun stapler staple "$APP"   # the approval travels with the app (works offline too)
    rm -f "$ZIP"
  fi
else
  codesign --force --deep --sign - "$APP"
fi

# Standard Mac installer: a disk image with the app and an Applications shortcut to drag it onto.
# Apple Silicon (M1 and later) -> TidyDrop.dmg, Intel Macs -> TidyDrop-Intel.dmg
if [ "$(uname -m)" = "x86_64" ]; then DMG="dist/TidyDrop-Intel.dmg"; else DMG="dist/TidyDrop.dmg"; fi
STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
rm -f "$DMG"

# Laid-out window (background with the first steps, for an app Apple checked or one it didn't) when create-dmg is installed
# (`brew install create-dmg`); otherwise a plain disk image with an Applications shortcut.
python tools/make_dmg_background.py ${NOTARIZE:+--notarized}
BUILT=""
if command -v create-dmg >/dev/null 2>&1; then
  tiffutil -cathidpicheck assets/dmg-background.png assets/dmg-background@2x.png -out assets/dmg-background.tiff
  for attempt in 1 2 3; do   # Finder scripting is occasionally flaky on build machines
    if create-dmg --volname "TidyDrop" --volicon assets/icon.icns \
        --background assets/dmg-background.tiff \
        --window-pos 200 120 --window-size 660 468 --icon-size 128 --text-size 13 \
        --icon "TidyDrop.app" 165 160 --hide-extension "TidyDrop.app" \
        --app-drop-link 495 160 \
        "$DMG" "$STAGE"; then
      BUILT="yes"; break
    fi
    echo "create-dmg attempt $attempt failed, retrying..."; rm -f "$DMG"; sleep 5
  done
fi
if [ -z "$BUILT" ]; then
  echo "Making a plain disk image."
  ln -s /Applications "$STAGE/Applications"
  hdiutil create -volname "TidyDrop" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
fi
rm -rf "$STAGE"

if [ -n "$IDENTITY" ]; then
  codesign --force --timestamp --sign "$IDENTITY" "$DMG"
  if [ -n "$NOTARIZE" ]; then
    echo "Sending the disk image to Apple for notarization..."
    notarize "$DMG"
    xcrun stapler staple "$DMG"
    spctl --assess --type open --context context:primary-signature -vv "$DMG"
    spctl --assess --type execute -vv "$APP"
  fi
fi

if [ -n "$INSTALL" ]; then
  echo "Installing into /Applications..."
  pkill -f "/Applications/TidyDrop.app/Contents/MacOS/" >/dev/null 2>&1 || true
  sleep 1
  DEST="/Applications/TidyDrop.app"
  if [ -w /Applications ]; then
    rm -rf "$DEST"; ditto "$APP" "$DEST"
  else
    echo "Your password is needed to copy TidyDrop into /Applications."
    sudo rm -rf "$DEST"; sudo ditto "$APP" "$DEST"
  fi
fi

# No loose copies of the app outside /Applications: macOS would list them as a second TidyDrop.
if [ "${KEEP_APP:-}" != "1" ]; then
  rm -rf "$APP" build
fi

echo ""
echo "Built: $DMG"
if [ -n "$INSTALL" ]; then
  open "/Applications/TidyDrop.app"
  echo "Installed and opened /Applications/TidyDrop.app - look for its icon in the menu bar."
else
  echo "Open it, drag TidyDrop onto Applications, then follow the first-launch steps shown in the window."
fi
