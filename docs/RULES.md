# Rules & local AI guide

## Rule builder (Settings → Rules)

The easiest way to change rules is **Settings → Rules**:

- The rules are listed in order. They are checked top to bottom and the first rule whose conditions all match wins; select a rule to move it up or down.
- **Builder** shows the selected rule in plain words: its name, the conditions under *When all of these are true*, and under *Then* the folder it moves files to, how they are named (**Clean**, **Original** or a **Custom** template) and whether they go to the Trash / Recycle Bin after a number of days.
- **YAML** shows exactly what will be written to `rules.yaml`.
- **Test a file**: choose any file to see which rule wins, why, and the folder and name it would get. Nothing is moved, and unsaved changes are included.
- **Save Changes** (or Cmd/Ctrl+S) writes the rules. Only the `rules:` list in `rules.yaml` is replaced; your categories, comments and everything above the list stay as they are. Comment lines *inside* the list are removed (the page tells you how many first). The previous file is kept as `rules.yaml.bak`.

If `rules.yaml` was edited by hand while the window was open, saving stops and asks you to **Reload** first, so nothing you typed is lost.

## Custom rules (`rules.yaml`)

Click **Edit rules...** from the TidyDrop tray/menu-bar icon to open your `rules.yaml` file. Changes reload automatically as soon as you save. If a typo is found, TidyDrop keeps using your last valid rules and notifies you what to fix.

```yaml
rules:
  - name: Bank statements
    when:
      extensions: [pdf]
      text_contains_any: [statement, "account number"]
    move_to: Documents/Bank/{year}

  - name: WeTransfer client files
    when:
      source_contains: wetransfer.com
    move_to: Transfers/{year}-{month}

  - name: Large video exports
    when:
      category: Videos
      min_size_mb: 2000
    move_to: Videos/Large
    expire_days: 60
```

### Filename template variables

Configure your naming pattern in **Settings → General → Name template**:

| Token | Meaning | Example |
|---|---|---|
| `{date}` | Capture, document, or download date | `2026-11-20` |
| `{title}` | Clean title (from metadata or local AI) | `Adobe Creative Cloud Invoice` |
| `{extra}` | Media details such as resolution & length | `1080p 3min` |
| `{source}` | Website domain the file came from | `adobe.com` |
| `{category}` | Matched folder category | `Documents` |
| `{original}` | Original base filename | `scan0001` |

Default date format: `%Y-%m-%d`.

## Optional local AI renaming (Ollama)

TidyDrop can ask a local Ollama model to suggest clean titles for vague documents such as `scan0001.pdf` or `Document (3).docx`. **Your files never leave your computer.**

1. Download and install [Ollama](https://ollama.com).
2. Download a compact, fast model in Terminal / PowerShell:
   ```bash
   ollama pull llama3.2
   ```
3. Open TidyDrop **Settings → AI renaming**.
4. Enable **Use AI to name documents**, click **Find models**, select `llama3.2`, and click **Test with a sample invoice**.

Excel spreadsheets (`.xlsx`, `.xlsm`) are read too, from the first rows of the first sheet.

### Pictures, scans and videos

With a model that can see images (for example `ollama pull gemma3:12b`), TidyDrop also names photos, screenshots and videos from what they show:

| Before | After |
|---|---|
| `IMG_4821.jpg` | `2026-11-20 Mountain Lake Reflecting Sunlight.jpg` |
| `scan0001.pdf` (a scan with no text) | `2026-11-20 Dubai Electricity & Water Authority Invoice.pdf` |
| `Screenshot 2026-12-02 at 12.15.40.png` | `Images/Screenshots/2026-12-02 Bank Login Error Message.png` |
| `VID_20261120_140322.mp4` | `2026-11-20 Birthday Cake With Candles 1080p 2min.mp4` |

- Only names made by a camera, phone or browser are changed (`IMG_4821`, `PXL_...`, `Screenshot ...`, `download (3)`). A name you chose yourself, such as `Paris trip.jpg`, is kept.
- The model gets a small copy of the picture (at most 768 pixels wide). For videos it gets one frame from the middle, which needs [ffmpeg](https://ffmpeg.org) (`winget install ffmpeg` or `brew install ffmpeg`). Without ffmpeg, videos keep normal names.
- The AI is told never to guess who a person is.
- Turn it off with **Settings → AI renaming → Pictures and videos too** (`ai.pictures_and_videos: false` in `settings.yaml`).
- With a text-only model such as `llama3.2`, pictures and videos simply keep normal names.
