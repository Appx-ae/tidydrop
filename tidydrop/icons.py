# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""The TidyDrop icon, drawn in code (no image files needed at runtime).

An obsidian squircle with a soft metallic rim and a luminous emerald-teal
to ice-cyan folder-with-arrow glyph. Drawn 4x larger and scaled down for
crisp edges at every size, from the 16 px tray icon to the 1024 px app icon.
"""
from __future__ import annotations

from PIL import Image, ImageChops, ImageDraw, ImageFilter

TEAL = (46, 211, 183)
CYAN = (114, 206, 255)
ROSE = (255, 94, 126)
GREY_A = (150, 160, 185)
GREY_B = (95, 107, 137)


def _diagonal_gradient(size: int, start: tuple, end: tuple) -> Image.Image:
    """Top-left -> bottom-right colour gradient."""
    small = Image.new("RGB", (2, 2))
    small.putpixel((0, 0), start)
    small.putpixel((1, 1), end)
    mid = tuple((a + b) // 2 for a, b in zip(start, end))
    small.putpixel((1, 0), mid)
    small.putpixel((0, 1), mid)
    return small.resize((size, size), Image.Resampling.BILINEAR)


def _vertical_gradient(size: int, top: tuple, bottom: tuple) -> Image.Image:
    column = Image.new("RGBA", (1, 2))
    column.putpixel((0, 0), top)
    column.putpixel((0, 1), bottom)
    return column.resize((size, size), Image.Resampling.BILINEAR)


def glyph_mask(size: int) -> Image.Image:
    """White folder-with-down-arrow shape on black (an 'L' mask)."""
    s = size
    mask = Image.new("L", (s, s), 0)
    d = ImageDraw.Draw(mask)
    w = max(2, round(s * 0.058))  # stroke width (~1.75px at 30px)
    # folder tab, then the body drawn over it (erasing the overlap)
    d.rounded_rectangle([s * 0.21, s * 0.29, s * 0.47, s * 0.44], radius=s * 0.05, outline=255, width=w)
    d.rounded_rectangle([s * 0.21, s * 0.36, s * 0.79, s * 0.75], radius=s * 0.07, fill=0)
    d.rounded_rectangle([s * 0.21, s * 0.36, s * 0.79, s * 0.75], radius=s * 0.07, outline=255, width=w)
    # down arrow inside the folder
    cx = s * 0.50
    d.line([(cx, s * 0.45), (cx, s * 0.64)], fill=255, width=w)
    d.line([(s * 0.405, s * 0.555), (cx, s * 0.65), (s * 0.595, s * 0.555)], fill=255, width=w, joint="curve")
    r = w / 2  # round line ends
    for x, y in ((cx, s * 0.45), (s * 0.405, s * 0.555), (s * 0.595, s * 0.555), (cx, s * 0.645)):
        d.ellipse([x - r, y - r, x + r, y + r], fill=255)
    return mask


def make_icon(size: int = 64, paused: bool = False) -> Image.Image:
    """The app / tray icon. `paused` greys the glyph and adds a rose dot."""
    S = size * 4
    image = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # obsidian squircle with a subtle top-down sheen
    shape = Image.new("L", (S, S), 0)
    ImageDraw.Draw(shape).rounded_rectangle([S * 0.035, S * 0.035, S * 0.965, S * 0.965], radius=S * 0.235, fill=255)
    body = _vertical_gradient(S, (20, 28, 48, 255), (5, 8, 16, 255))
    image.paste(body, (0, 0), shape)

    # luminous glow behind the glyph
    if not paused:
        glow = Image.new("L", (S, S), 0)
        ImageDraw.Draw(glow).ellipse([S * 0.18, S * 0.20, S * 0.82, S * 0.86], fill=90)
        glow = glow.filter(ImageFilter.GaussianBlur(S * 0.11))
        glow = ImageChops.multiply(glow, shape)
        image.paste(Image.new("RGBA", (S, S), TEAL + (255,)), (0, 0), glow)

    # metallic rim: bright at the top, fading towards the bottom
    rim = Image.new("L", (S, S), 0)
    ImageDraw.Draw(rim).rounded_rectangle([S * 0.035, S * 0.035, S * 0.965, S * 0.965], radius=S * 0.235,
                                          outline=255, width=max(2, round(S * 0.012)))
    fade = _vertical_gradient(S, (255, 255, 255, 120), (255, 255, 255, 22)).getchannel("A")
    image.paste(Image.new("RGBA", (S, S), (220, 232, 255, 255)), (0, 0), ImageChops.multiply(rim, fade))

    # the glyph, filled with the teal -> cyan gradient (grey when paused)
    glyph = glyph_mask(S)
    colours = (GREY_A, GREY_B) if paused else (TEAL, CYAN)
    image.paste(_diagonal_gradient(S, *colours), (0, 0), glyph)

    if paused:
        d = ImageDraw.Draw(image)
        d.ellipse([S * 0.68, S * 0.10, S * 0.90, S * 0.32], fill=ROSE + (255,), outline=(5, 8, 16, 255),
                  width=round(S * 0.03))

    return image.resize((size, size), Image.Resampling.LANCZOS)


def make_template_glyph(size: int = 44) -> Image.Image:
    """Plain black glyph on transparent - the style macOS uses for menu-bar 'template' images."""
    S = size * 4
    image = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    image.paste(Image.new("RGBA", (S, S), (0, 0, 0, 255)), (0, 0), glyph_mask(S))
    return image.resize((size, size), Image.Resampling.LANCZOS)
