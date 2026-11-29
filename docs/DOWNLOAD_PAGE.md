# Download-page copy: "What to expect the first time"

TidyDrop isn't signed with a paid Apple / Microsoft certificate yet, so each
system shows one warning on the very first launch. Showing these steps right
next to the download buttons (or right after someone clicks one) removes the
surprise. After the first launch TidyDrop opens normally and updates itself,
and updates never show the warning again.

## Mac without any prompt (Terminal one-liner)

Worth offering as a "for Terminal users" option. It downloads with `curl`, verifies the SHA-256,
installs into Applications and opens TidyDrop. macOS only asks about files a browser downloaded,
so there is no "Open Anyway" step:

```bash
curl -fsSL https://raw.githubusercontent.com/walidriachy/tidydrop/main/scripts/install-mac.sh | bash
```

## Plain text

**Mac**
1. Open the downloaded `TidyDrop.dmg` and drag TidyDrop into Applications.
   (Intel Mac? Use `TidyDrop-Intel.dmg`. Check Apple menu > About This Mac.)
2. Open TidyDrop. macOS says it "could not verify" TidyDrop: click **Done**.
3. Open **System Settings > Privacy & Security**, scroll down and click
   **Open Anyway**, then confirm. You only do this once.

**Windows**
1. Run `TidyDrop.Setup.exe`.
2. If you see "Windows protected your PC", click **More info > Run anyway**.
3. Click **Install**. No administrator password needed.

## HTML (drop-in block)

```html
<section class="first-launch" aria-label="First launch steps">
  <h3>First launch only</h3>
  <p>TidyDrop is open source and not yet notarized by Apple or signed by Microsoft,
     so your computer asks once. After that it opens normally and updates itself.</p>
  <div class="first-launch-cols">
    <div>
      <h4>Mac</h4>
      <ol>
        <li>Open <code>TidyDrop.dmg</code> and drag TidyDrop into Applications
            (Intel Mac: <a href="https://github.com/walidriachy/tidydrop/releases/latest/download/TidyDrop-Intel.dmg">TidyDrop-Intel.dmg</a>).</li>
        <li>Open TidyDrop and click <strong>Done</strong> on the warning.</li>
        <li>Go to <strong>System Settings &rsaquo; Privacy &amp; Security</strong>, scroll down,
            click <strong>Open Anyway</strong> and confirm.</li>
      </ol>
    </div>
    <div>
      <h4>Windows</h4>
      <ol>
        <li>Run <code>TidyDrop.Setup.exe</code>.</li>
        <li>If you see &ldquo;Windows protected your PC&rdquo;, click
            <strong>More info &rsaquo; Run anyway</strong>.</li>
        <li>Click <strong>Install</strong>. No admin password needed.</li>
      </ol>
    </div>
  </div>
</section>
```

Download links that always point at the newest release:

| File | Link |
|---|---|
| Windows | https://github.com/walidriachy/tidydrop/releases/latest/download/TidyDrop.Setup.exe |
| Mac (Apple Silicon, M1 and later) | https://github.com/walidriachy/tidydrop/releases/latest/download/TidyDrop.dmg |
| Mac (Intel) | https://github.com/walidriachy/tidydrop/releases/latest/download/TidyDrop-Intel.dmg |
