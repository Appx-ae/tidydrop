# Download-page copy: "What to expect the first time"

The Mac app is signed and checked by Apple: macOS only asks once whether to open
an app from the internet. The Windows app isn't signed with a paid Microsoft
certificate yet, so Windows shows one warning on the very first launch. Showing
these steps right next to the download buttons (or right after someone clicks
one) removes the surprise. After that TidyDrop opens normally and updates itself.

## Mac with one line in Terminal

Worth offering as a "for Terminal users" option. It downloads with `curl`, verifies the SHA-256,
installs into Applications and opens TidyDrop:

```bash
curl -fsSL https://raw.githubusercontent.com/Appx-ae/tidydrop/main/scripts/install-mac.sh | bash
```

## Plain text

**Mac**
1. Open the downloaded `TidyDrop.dmg` and drag TidyDrop into Applications.
   (Intel Mac? Use `TidyDrop-Intel.dmg`. Check Apple menu > About This Mac.)
2. Open TidyDrop from Applications and click **Open** when macOS asks.
3. Click **Allow** so it can tidy your Downloads folder.

**Windows**
1. Run `TidyDrop.Setup.exe`.
2. If you see "Windows protected your PC", click **More info > Run anyway**.
3. Click **Install**. No administrator password needed.

## HTML (drop-in block)

```html
<section class="first-launch" aria-label="First launch steps">
  <h3>First launch only</h3>
  <p>Your computer asks once. After that TidyDrop opens normally and updates itself.</p>
  <div class="first-launch-cols">
    <div>
      <h4>Mac</h4>
      <ol>
        <li>Open <code>TidyDrop.dmg</code> and drag TidyDrop into Applications
            (Intel Mac: <a href="https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop-Intel.dmg">TidyDrop-Intel.dmg</a>).</li>
        <li>Open TidyDrop from Applications and click <strong>Open</strong> when macOS asks.</li>
        <li>Click <strong>Allow</strong> so it can tidy your Downloads folder.</li>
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
| Windows | https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop.Setup.exe |
| Mac (Apple Silicon, M1 and later) | https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop.dmg |
| Mac (Intel) | https://github.com/Appx-ae/tidydrop/releases/latest/download/TidyDrop-Intel.dmg |
