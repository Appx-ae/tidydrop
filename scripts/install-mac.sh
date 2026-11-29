#!/bin/bash
# TidyDrop one-line installer for Mac (no "Open Anyway" step).
#
#   curl -fsSL https://raw.githubusercontent.com/walidriachy/tidydrop/main/scripts/install-mac.sh | bash
#
# Downloads the newest release straight from GitHub with curl, picks the right
# build for this Mac (Apple Silicon or Intel), checks its SHA-256 against the
# fingerprint GitHub publishes, installs it into /Applications and opens it.
# macOS only shows the "could not verify" prompt for files a browser downloaded,
# so installing this way skips it. Read this script before running it if you like.
set -euo pipefail

REPO="walidriachy/tidydrop"
if [ "$(uname -s)" != "Darwin" ]; then echo "This installer is for macOS."; exit 1; fi
if [ "$(uname -m)" = "arm64" ]; then ASSET="TidyDrop.dmg"; KIND="Apple Silicon"; else ASSET="TidyDrop-Intel.dmg"; KIND="Intel"; fi

echo "Installing TidyDrop for $KIND Macs..."
WORK="$(mktemp -d)"
MNT="$WORK/mnt"
cleanup() { hdiutil detach "$MNT" -quiet >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

API="https://api.github.com/repos/$REPO/releases/latest"
INFO="$(curl -fsSL -H 'Accept: application/vnd.github+json' "$API")"
TAG="$(printf '%s' "$INFO" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])' 2>/dev/null \
      || printf '%s' "$INFO" | grep -m1 '"tag_name"' | sed -E 's/.*"tag_name": *"([^"]+)".*/\1/')"
DIGEST="$(printf '%s' "$INFO" | /usr/bin/python3 -c "import json,sys; d=json.load(sys.stdin); print(next((a.get('digest') or '' for a in d['assets'] if a['name']=='$ASSET'),''))" 2>/dev/null || true)"

echo "Downloading $ASSET ($TAG)..."
curl -fL --progress-bar -o "$WORK/$ASSET" "https://github.com/$REPO/releases/download/$TAG/$ASSET"

if [ -n "$DIGEST" ]; then
  WANT="${DIGEST#sha256:}"
  HAVE="$(shasum -a 256 "$WORK/$ASSET" | cut -d' ' -f1)"
  if [ "$WANT" != "$HAVE" ]; then echo "Download failed its SHA-256 check - not installing."; exit 1; fi
  echo "SHA-256 verified."
fi

mkdir -p "$MNT"
hdiutil attach "$WORK/$ASSET" -nobrowse -quiet -mountpoint "$MNT"

# Close a running TidyDrop before replacing it.
pkill -f "/Applications/TidyDrop.app/Contents/MacOS/" >/dev/null 2>&1 || true
sleep 1

DEST="/Applications/TidyDrop.app"
if [ -w /Applications ]; then
  rm -rf "$DEST"; ditto "$MNT/TidyDrop.app" "$DEST"
else
  echo "Your password is needed to copy TidyDrop into /Applications."
  sudo rm -rf "$DEST"; sudo ditto "$MNT/TidyDrop.app" "$DEST"
fi

echo "Opening TidyDrop - look for its icon in the menu bar (top right)."
open "$DEST"
echo "Done. TidyDrop $TAG is installed and will keep itself up to date."
