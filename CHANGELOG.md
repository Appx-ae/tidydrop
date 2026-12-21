# Changelog

All notable changes to TidyDrop are documented in this file.

## [1.3.2] - 2026-12-21

### Changed
- **Mac: signed and checked by Apple**: TidyDrop opens from Applications with a normal Open question.
  No more "Open Anyway" in System Settings. The app you already have updates itself as before.

## [1.3.1] - 2026-12-21

### Added
- **Know about updates**: a notification when a new version is ready, once per version, and a line at
  the top of the TidyDrop menu to restart and update.
- **What's new**: after an update, the Settings window shows once what changed. No need to open GitHub.
- **Download from the menu**: with automatic updates off, TidyDrop tells you once about a new version
  and you can download it from the menu.

### Fixed
- An update never interrupts your work: TidyDrop waits until no file is being moved and its window is
  closed before it restarts.

## [1.3.0] - 2026-12-04

### Added
- **New Settings window** in the glass design, with no standard title bar on macOS. The first click
  works even while the window is in the background.
- **Overview**: where your downloads go, this week's numbers and why each file went where.
- **Live**: files settling, the file being sorted right now and its step, and everything sorted
  today with Undo. The Settings sidebar shows the counts.
- **Mode switch in the Settings sidebar**: Auto, Preview or Pause, shared with the tray menu.
- **Rule builder** (Settings > Rules): add, change, reorder, delete and test rules without editing
  YAML. Saving replaces only the `rules:` list in `rules.yaml` and keeps a `rules.yaml.bak`.
- **Clean up in four steps**: scan, preview, choose, clean up.
- **Preview mode rows**: in Preview mode each new download appears in the Activity log as an amber
  preview row with the name and folder it would get.

### Fixed
- In Preview mode the same file was reported again every 30 seconds for up to an hour. Each file
  is now reported once, and sorted when Preview mode is turned off (if it arrived in the last hour).
- `--tab overview` and `--tab live` opened the default page instead.

### Changed
- The duplicate index is built faster (about 0.7 s instead of 1.0 s for 85,000 files).

## [1.2.1] - 2026-12-02

### Fixed
- **Updates work again after the project moved** to [Appx-ae/tidydrop](https://github.com/Appx-ae/tidydrop).
  Copies on v1.2.0 and older only accept downloads from the old address and must be reinstalled
  once by hand; from 1.2.1 on, updates come from the new address (the old one is also accepted),
  and every update must still match the release's signed fingerprints.
- **macOS: the Settings window ignored clicks** until it finally became active. It is now opened
  the way Finder opens apps, so macOS gives it focus and the first click works.

### Changed
- All links point to https://github.com/Appx-ae/tidydrop.
- `scripts/build_mac.sh` deletes the loose `dist/TidyDrop.app` and `build/` after making the disk
  image, so macOS never lists a second TidyDrop; `--install` installs the build into /Applications.

## [1.2.0] - 2026-12-02

### Added
- **AI names for pictures and videos.** With a local model that can see images (such as `gemma3`),
  photos, screenshots and videos get names that say what they show: `IMG_4821.jpg` becomes
  `2026-11-20 Mountain Lake Reflecting Sunlight.jpg`. Videos are named from one frame in the middle
  (needs ffmpeg). Only camera, phone and browser names are changed; names you chose are kept. The
  model gets a small copy of the picture, never leaves your computer, and is told never to guess who
  a person is. New switch: **Settings > AI renaming > Pictures and videos too** (on by default).
- **Scanned PDFs get AI names.** A scan has no text, only a picture of the page, so the model now
  reads the page picture: `scan0001.pdf` becomes `Dubai Electricity & Water Authority Invoice.pdf`.
- **Excel spreadsheets get AI names** (`.xlsx`, `.xlsm`), read from the first rows of the first sheet.
  Rules with `text_contains_any` now also look inside spreadsheets.
- **Weekly summary**: one notification a week, e.g. "Sorted 42 files, 30 renamed. Moved 6 duplicates
  and 3 old installers to the Recycle Bin (1.3 GB)". Counted from the activity log on this computer;
  nothing is sent anywhere. Nothing is shown after a quiet week. Switch: **Settings > General >
  Weekly summary**.
- The AI test in Settings now says whether the chosen model can also name pictures and videos.

## [1.1.3] - 2026-11-29

### Security
- **Signed updates.** Every release's `SHA256SUMS.txt` is now signed (Ed25519) with the publisher's
  private key, and TidyDrop only installs an update whose signature matches the public key built into
  the app and whose file matches the signed fingerprint. Unsigned or tampered releases are refused,
  even if someone got into the GitHub account. Users need no key. The release job refuses to publish
  without the signing key.

## [1.1.2] - 2026-11-29

### Changed
- License details tightened: `LICENSE` is the official PolyForm Noncommercial 1.0.0 text with the
  Required Notice `Copyright (c) 2026 walidriachy`; new `NOTICE` file explains in plain words that
  TidyDrop is free for personal use and that selling it, selling access to it or business use needs
  written permission. Both files now ship inside the Windows and Mac apps.
- Every source file starts with an SPDX license header; `tools/check_license_headers.py` checks
  this and runs in CI.
- The Windows app's file properties and the Mac app's Get Info show the copyright and license.

### Added
- **About** page in Settings (and **About TidyDrop** in the tray menu): version, license, the
  official project link, and a note that anyone who paid for TidyDrop paid for something free.

## [1.1.1] - 2026-11-29

### Fixed
- Updates no longer stop on busy shared networks (offices, universities): when GitHub's API limit of
  60 lookups per hour is reached, TidyDrop reads the release page instead and verifies downloads with
  the release's `SHA256SUMS.txt`, which every release now includes.

### Changed
- **License: PolyForm Noncommercial 1.0.0** (was MIT). Free for personal and other noncommercial
  use; selling it or using it commercially requires a commercial license from Appx. Releases up to
  and including v1.1.0 remain available under MIT.
- One-line Mac installer still installs when GitHub's anonymous API limit is used up (it falls back
  to the "latest release" download link).

## [1.1.0] - 2026-11-29

### Added
- **Clean up my Downloads**: for folders that were already messy before TidyDrop. Scan shows a
  preview of what would happen to every loose file (new name, folder, duplicates, archives to unzip,
  old installers) with a summary by folder; nothing moves until you click **Clean up**. Untick any
  file to leave it alone, watch the progress bar, then **Undo entire cleanup** puts everything back.
- On first launch, if Downloads already has 10 or more loose files, TidyDrop opens this preview.
- Tray menu: **Clean up my Downloads...** (replaces the old one-click "Organize files already in
  Downloads", so bulk moves always get a preview first).
- When two identical files are found, the original (`report.pdf`) is kept and the copy
  (`report (1).pdf`) goes to the Trash / Recycle Bin.
- Tests that syntax-check the Settings and installer pages.

## [1.0.3] - 2026-11-29

### Fixed
- **macOS: update checks failed with "CERTIFICATE_VERIFY_FAILED"**, so Macs could not update
  themselves. The app now uses the operating system's trusted certificates (`truststore`, with
  `certifi` as a fallback). Every build now verifies the packaged app can reach GitHub.
- Update errors in Settings are short and readable instead of raw technical text.
- Mac disk image: icon names are readable and the first-launch card is no longer cut off.

### Added
- `--check-updates` command-line option (exit code 0 when GitHub is reachable).
- One-line Mac installer (`scripts/install-mac.sh`): installs the right build with no security prompt.

### Changed
- Updates are checked 20 seconds after launch (was 90) and every 6 hours (was 12).

## [1.0.2] - 2026-11-29

### Improved
- The Mac disk image now opens as a designed window: drag TidyDrop onto Applications, with the
  three one-time first-launch steps (Open, Done, Privacy & Security > Open Anyway) shown right there.
- `docs/DOWNLOAD_PAGE.md`: ready-to-paste "first launch" instructions for download pages.
- Settings only changes the start-at-login entry when that switch is actually changed.

## [1.0.1] - 2026-11-29

### Fixed
- **macOS: the app looked like it didn't open.** On first launch it waited for the "Start at login?" question before showing its menu-bar icon; if that dialog appeared behind other windows the app sat invisible for up to 5 minutes. The icon now appears immediately and the question is asked afterwards.
- **macOS: Intel Macs could not run the app** ("incorrect executable format"). There is now a separate `TidyDrop-Intel.dmg` alongside `TidyDrop.dmg` (Apple Silicon).
- Install instructions updated for current macOS (System Settings → Privacy & Security → Open Anyway).

### Added
- A clear notification for everything that happens to a new download: renamed and sorted (with the new name and folder), unzipped, duplicate removed, preview-mode results, old installers cleaned up, and files that could not be organized.
- Redesigned Settings & Activity window and Windows installer (obsidian and emerald-teal design, native WebView2 / WKWebView), with a live file-name preview, Reveal and Undo on every activity entry, and a before/after AI test.
- New app, tray and menu-bar icons.

## [1.0.0] - 2026

### Added
- Initial public release for **macOS** (`TidyDrop.dmg`) and **Windows** (`TidyDrop.Setup.exe`).
- Background Downloads watcher with download-settle detection and menu bar / system tray controls.
- Source-URL detection (macOS quarantine metadata and Windows `Zone.Identifier`) for site-based rules such as WeTransfer.
- Metadata-driven renaming using PDF/Office text, photo EXIF capture dates, and `ffprobe` video resolution & length.
- Optional 100% local Ollama AI document titling (`Settings → AI renaming`) with built-in sample invoice tester.
- Safe archive auto-extraction with zip-slip & zip-bomb protection and preserved OS security marks.
- Exact duplicate removal and 14-day old installer expiration sending files exclusively to OS Trash / Recycle Bin.
- Full Activity Log, one-click Undo, Preview mode (dry run), custom `rules.yaml` hot-reloading, and CLI options.
