# Roadmap

## Shipped (`v1.0.0`)

- [x] Background folder watcher for macOS menu bar & Windows system tray
- [x] Download settle detection (ignores `.crdownload`, `.part`, and open files)
- [x] Source-URL inspection (macOS quarantine & Windows `Zone.Identifier`)
- [x] Deep metadata extraction (PDF/Office text, photo EXIF dates, `ffprobe` video dimensions & duration)
- [x] Smart filename templates (`{date} {title} {extra} {source} {original} {category}`)
- [x] Optional 100% local Ollama AI renaming for unclear documents (`scan0001.pdf`)
- [x] Safe zip/tar extraction (zip-slip & zip-bomb guards + preserved OS security marks)
- [x] Exact duplicate cleanup & configurable 14-day old installer expiration (Trash / Recycle Bin only)
- [x] Reversible Activity Log & one-click Undo + Preview mode (dry run)
- [x] Automated macOS `.dmg` and Windows `Setup.exe` GitHub Actions release builds

## Planned

- [x] **v1.1 · Flagship Obsidian Desktop UI Redesign:** Native dark obsidian & emerald-teal Settings + Activity window matching [appx.ae/downloads/tidydrop](https://www.appx.ae/downloads/tidydrop), with live filename template preview and sleek timeline undo rows
- [x] **v1.1 · Visual Rule Builder:** Add and test custom `rules.yaml` rules directly inside Settings without editing YAML by hand
- [ ] **v1.2 · Multiple Watched Folders:** Watch Desktop or client transfer folders alongside Downloads with per-folder rule sets
- [x] **v1.3 · Signed & Notarized Mac App:** Apple Developer ID signature and Apple's check, so macOS opens TidyDrop without the "Open Anyway" step
- [ ] **Signed Windows Installer:** no SmartScreen warning on the first launch
- [ ] **v1.4 · Menu Bar Panel:** Click the TidyDrop icon to open a small glass panel under it: the Auto / Preview / Pause switch, the file being sorted right now, this week's totals, the last two files, a drop box to test a file against your rules, and shortcuts to Clean up, Activity, Rules and Undo last. Right-click keeps the current menu. macOS first, then Windows
