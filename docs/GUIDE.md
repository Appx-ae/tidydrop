# Beginner guide

TidyDrop keeps your `Downloads` folder permanently clean without needing Terminal or manual sorting.

## 1. Install

### On macOS
1. Download [**`TidyDrop.dmg`**](https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop.dmg) for Apple Silicon Macs (M1 and later), or [**`TidyDrop-Intel.dmg`**](https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop-Intel.dmg) for Intel Macs. Not sure? Check Apple menu > About This Mac.
2. Double-click the `.dmg` and drag **TidyDrop** into **Applications**.
3. Open TidyDrop from **Applications**. The first time, macOS blocks it because open-source builds are not Apple-notarized yet: click **Done**, open **Apple menu → System Settings → Privacy & Security**, scroll down, click **Open Anyway** next to *"TidyDrop" was blocked*, and confirm. (On macOS 14 and earlier: **right-click TidyDrop → Open → Open**.)
4. Click **Allow** when macOS asks permission to access your `Downloads` folder.
5. Look for the TidyDrop icon in your top **menu bar** (no Dock icon clutter).

### On Windows
1. Download [**`TidyDrop.Setup.exe`**](https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop.Setup.exe).
2. Double-click to run it. If SmartScreen shows *"Windows protected your PC"*, click **More info → Run anyway**.
3. Click **Install** (no admin password needed).
4. Look for the TidyDrop icon in your **system tray** next to the clock (click `^` if hidden).

## 2. Try Preview mode first (recommended)

If you want to watch what TidyDrop would do before moving any files:

1. Click the TidyDrop icon in your menu bar / system tray and turn on **Preview mode**, or choose **Preview** under **Mode** at the bottom of the Settings sidebar.
2. Open **Settings → Activity log**. Each new download shows as an amber **preview** row with the name and folder it would get. Nothing is moved.
3. Once you are happy with the results, choose **Auto** (or turn off **Preview mode** in the tray). Files previewed in the last hour are then sorted within a minute; for older ones use **Settings → Clean up**.

To see what TidyDrop is doing right now, open **Settings → Live**: files waiting to finish downloading, the file being sorted, and everything sorted today.

## 3. Undo any move

Changed your mind about a file?
- Click the tray icon → **Undo** to reverse the most recent move, or
- Open **Settings → Activity log** to review recent moves and undo them cleanly.

## 4. Pause or uninstall anytime

- **Pause temporarily:** Click the tray icon → **Pause**, or choose **Pause** under **Mode** in the Settings sidebar. New downloads wait until you choose **Auto**.
- **Uninstall on macOS:** Quit TidyDrop from the menu bar and drag `TidyDrop.app` from Applications to Trash.
- **Uninstall on Windows:** Open **Settings → Apps → Installed apps → TidyDrop → Uninstall**.
