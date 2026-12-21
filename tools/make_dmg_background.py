# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/Appx-ae/tidydrop)
"""Draws the background of the Mac disk image window (assets/dmg-background.png
and @2x). It shows where to drag TidyDrop and the steps for the first launch:
with --notarized (releases) the two questions macOS asks, otherwise the one-time
"Open Anyway" steps for a build that Apple hasn't checked.

Window is 660 x 440 points. Icons sit at (165, 160) and (495, 160).
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
W, H = 660, 440
APP_X, APPS_X, ICON_Y = 165, 495, 160

FONT_CANDIDATES = {
    "regular": ["/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc",
                "C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    "bold": ["/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/Helvetica.ttc",
             "C:/Windows/Fonts/segoeuib.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "mono": ["/System/Library/Fonts/SFNSMono.ttf", "/System/Library/Fonts/Menlo.ttc",
             "C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"],
}


def font(kind: str, size: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES[kind]:
        if Path(path).exists():
            f = ImageFont.truetype(path, size)
            if weight and path.endswith("SFNS.ttf"):  # SF Pro is a variable font: pick a heavier style
                try:
                    names = f.get_variation_names()
                    wanted = [b"Semibold", b"Bold"] if weight < 700 else [b"Bold", b"Semibold"]
                    match = next((n for w in wanted for n in names if n.strip() == w), None)
                    if match:
                        f.set_variation_by_name(match)
                except Exception:
                    pass
            return f
    return ImageFont.load_default(size)


def draw(scale: int, notarized: bool) -> Image.Image:
    s = scale
    img = Image.new("RGB", (W * s, H * s), (7, 11, 21))
    # soft teal glow, top right (like the app)
    glow = Image.new("L", img.size, 0)
    ImageDraw.Draw(glow).ellipse([int(W * 0.55 * s), int(-H * 0.45 * s), int(W * 1.25 * s), int(H * 0.40 * s)], fill=60)
    glow = glow.filter(ImageFilter.GaussianBlur(70 * s))
    img.paste((46, 211, 183), (0, 0), glow)
    d = ImageDraw.Draw(img)

    teal, cyan, text, muted, dim = (46, 211, 183), (114, 206, 255), (233, 238, 251), (134, 147, 177), (95, 107, 137)

    # title
    d.text((W * s / 2, 34 * s), "Drag TidyDrop into Applications", font=font("bold", 20 * s, 650), fill=text, anchor="mm")
    d.text((W * s / 2, 60 * s), "Then open it from your Applications folder", font=font("regular", 13 * s), fill=muted,
           anchor="mm")

    # arrow between the two icons
    y = ICON_Y * s
    x0, x1 = (APP_X + 78) * s, (APPS_X - 78) * s
    d.line([(x0, y), (x1, y)], fill=teal, width=3 * s)
    d.polygon([(x1 + 4 * s, y), (x1 - 12 * s, y - 9 * s), (x1 - 12 * s, y + 9 * s)], fill=teal)

    # light 'name tags' under the icons: Finder draws the names in dark text
    for cx, label_w in ((APP_X, 92), (APPS_X, 112)):
        ly = (ICON_Y + 83) * s
        d.rounded_rectangle([(cx - label_w / 2) * s, ly - 11 * s, (cx + label_w / 2) * s, ly + 11 * s],
                            radius=11 * s, fill=(226, 232, 244))

    # first-launch card
    top, left, right, bottom = 284 * s, 28 * s, (W - 28) * s, (H - 16) * s
    d.rounded_rectangle([left, top, right, bottom], radius=14 * s, fill=(13, 19, 35), outline=(40, 50, 72), width=s)
    d.line([(left + 40 * s, top), (right - 40 * s, top)], fill=teal, width=max(1, int(1.5 * s)))
    d.text((left + 20 * s, top + 22 * s), "FIRST LAUNCH ONLY", font=font("mono", 11 * s), fill=teal, anchor="lm")
    d.text((right - 20 * s, top + 22 * s),
           "Signed and checked by Apple" if notarized else "Not checked by Apple: macOS asks once",
           font=font("regular", 11 * s), fill=dim, anchor="rm")

    if notarized:
        steps = [
            ("1", "Open TidyDrop", "from Applications"),
            ("2", "Click Open", "when macOS asks"),
            ("3", "Click Allow", "for your Downloads folder"),
        ]
        footer = "TidyDrop then sits in the menu bar at the top of the screen, and updates itself."
    else:
        steps = [
            ("1", "Open TidyDrop", "from Applications"),
            ("2", "Click Done", "on the warning"),
            ("3", "Open Anyway", "in Privacy & Security"),
        ]
        footer = "Privacy & Security is in System Settings. After that TidyDrop opens normally and updates itself."
    col = (right - left - 40 * s) / 3
    for i, (num, head, sub) in enumerate(steps):
        cx = left + 20 * s + col * i
        cy = top + 66 * s
        d.ellipse([cx, cy - 15 * s, cx + 30 * s, cy + 15 * s], outline=teal, width=max(1, int(1.5 * s)))
        d.text((cx + 15 * s, cy), num, font=font("bold", 14 * s, 700), fill=teal, anchor="mm")
        d.text((cx + 42 * s, cy - 8 * s), head, font=font("bold", 14 * s, 650), fill=text, anchor="lm")
        d.text((cx + 42 * s, cy + 11 * s), sub, font=font("regular", 11 * s), fill=muted, anchor="lm")
        if i < 2:
            ax = cx + col - 14 * s
            d.text((ax, cy), "\u203a", font=font("regular", 22 * s), fill=dim, anchor="mm")
    d.text((W * s / 2, bottom - 16 * s), footer, font=font("regular", 11 * s), fill=dim, anchor="mm")
    return img


def main() -> None:
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    notarized = "--notarized" in sys.argv[1:]
    draw(1, notarized).save(out / "dmg-background.png")
    draw(2, notarized).save(out / "dmg-background@2x.png")
    print(f"DMG backgrounds written to {out}")


if __name__ == "__main__":
    sys.exit(main())
