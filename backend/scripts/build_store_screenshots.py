#!/usr/bin/env python3
"""Put one headline on each App Store screenshot, in the website's style.

    cd backend && ./venv/bin/python scripts/build_store_screenshots.py

Reads the plain captures in `documents/legal/screenshots/6.9-v2` (never changed) and writes
`documents/legal/screenshots/6.9-v3-headlines`, same names, same order, 1320x2868, the 6.9" size
App Store Connect takes. No network, no model. Run it again after a new capture.

Style (owner, 2026-12-20: "i want to use images we use in the website"): the website's own fonts
(Bai Jamjuree capitals for the headline, D-DIN for the small label, both OFL and served from
`app/templates/site/fonts/`), its colours, its metal-edged phone and its blue glow. The Home
picture is the website's (`screenshots/website/home-signals.png`: Daily Scanners with the signals
open), so the store and the site show the same screens.

Headline rules: say what the screen does, in words people search for. No number, no price, no
result promised, no "best", no investor's name, no "free" (some of what a screen shows is paid).
`tests/test_store_screenshot_headlines.py` checks them.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BACKEND = Path(__file__).resolve().parents[1]
SHOTS = BACKEND.parent / "documents/legal/screenshots"
SRC = SHOTS / "6.9-v2"
OUT = SHOTS / "6.9-v3-headlines"
FONTS = BACKEND / "app/templates/site/fonts"
HEADLINE_FONT = FONTS / "bai-jamjuree.woff2"
LABEL_FONT = FONTS / "d-din.woff2"

#: File name -> the headline's two lines. The second line is the accent one.
HEADLINES = {
    "01-home": ("See the market", "at a glance"),
    "02-updates": ("Market news", "for real investors"),
    "03-research": ("Stock research", "from several angles"),
    "04-tracking": ("Follow the whales", "and their trades"),
    "04b-portfolio": ("See where your", "portfolio is strong"),
    "05-wiser": ("Learn investing", "in short lessons"),
}
#: The small label above each headline: the website's tile labels.
LABELS = {
    "01-home": "Home",
    "02-updates": "Updates",
    "03-research": "Research",
    "04-tracking": "Tracking",
    "04b-portfolio": "Portfolio",
    "05-wiser": "Learn",
}
#: Captures the website uses instead of the plain one in SRC.
SOURCE_OVERRIDES = {
    "01-home": SHOTS / "website/home-signals.png",
}

SIZE = (1320, 2868)
MARGIN = 80
PHONE_WIDTH = 1100
PHONE_TOP = 560
BEZEL = 16
RADIUS = 118
#: The camera cut-out on a 1320-wide capture: left, top, right, bottom.
CUTOUT = (472, 42, 848, 152)
# The website's colours (index.html :root).
NIGHT = (0x05, 0x07, 0x0B)
GLOW = (52, 104, 196)
WHITE = (0xF7, 0xF8, 0xFB)
ACCENT = (0x60, 0xA5, 0xFA)
LABEL = (0xA9, 0xBC, 0xDD)
#: The `.phone` edge: linear-gradient(160deg, #8B93A3, #3B4353 22%, #20263A 55%, #59627A).
FRAME_STOPS = ((0.0, (0x8B, 0x93, 0xA3)), (0.22, (0x3B, 0x43, 0x53)),
               (0.55, (0x20, 0x26, 0x3A)), (1.0, (0x59, 0x62, 0x7A)))


def _background() -> Image.Image:
    """Night, with the website's soft blue glow rising from the bottom."""
    small = Image.new("RGB", (66, 143), NIGHT)
    px = small.load()
    for y in range(small.height):
        for x in range(small.width):
            dx = (x - small.width / 2) / (small.width * 0.75)
            dy = (y - small.height * 1.02) / (small.height * 0.62)
            a = max(0.0, 1 - (dx * dx + dy * dy) ** 0.5) * 0.42
            px[x, y] = tuple(round(n + (g - n) * a) for n, g in zip(NIGHT, GLOW))
    return small.resize(SIZE, Image.Resampling.BICUBIC)


def _rounded(size: tuple[int, int], radius: int) -> Image.Image:
    big = Image.new("L", (size[0] * 2, size[1] * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, big.width - 1, big.height - 1), radius * 2, fill=255)
    return big.resize(size, Image.Resampling.LANCZOS)


def _frame(size: tuple[int, int]) -> Image.Image:
    """The metal edge, the website's 160-degree gradient."""
    small = Image.new("RGB", (64, 128))
    px = small.load()
    for y in range(small.height):
        for x in range(small.width):
            t = min(1.0, max(0.0, 0.34 * x / small.width + 0.94 * y / small.height) / 1.0)
            for (t0, c0), (t1, c1) in zip(FRAME_STOPS, FRAME_STOPS[1:]):
                if t <= t1:
                    f = (t - t0) / (t1 - t0)
                    px[x, y] = tuple(round(a + (b - a) * f) for a, b in zip(c0, c1))
                    break
    return small.resize(size, Image.Resampling.BICUBIC)


def _fitting_font(lines: tuple[str, str]) -> ImageFont.FreeTypeFont:
    for size in range(120, 69, -2):
        font = ImageFont.truetype(str(HEADLINE_FONT), size)
        if max(font.getlength(line.upper()) for line in lines) <= SIZE[0] - 2 * MARGIN:
            return font
    raise ValueError(f"headline too long to draw: {lines}")


def _spaced(draw: ImageDraw.ImageDraw, centre_x: float, baseline: int, text: str,
            font: ImageFont.FreeTypeFont, fill: tuple, tracking: float) -> None:
    """Letter-spaced text, centred, as the website's D-DIN labels are."""
    gap = font.size * tracking
    width = sum(font.getlength(ch) for ch in text) + gap * (len(text) - 1)
    x = centre_x - width / 2
    for ch in text:
        draw.text((x, baseline), ch, font=font, fill=fill, anchor="ls")
        x += font.getlength(ch) + gap


def _draw_camera_cutout(phone: Image.Image) -> None:
    """The black camera cut-out every one of these iPhones has. Some simulators leave it out of a
    capture; drawn at the place and size the others show it, so the pictures match."""
    scale = phone.width / SIZE[0]
    box = tuple(round(v * scale) for v in CUTOUT)
    if phone.getpixel(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)) != (0, 0, 0):
        pill = (box[2] - box[0], box[3] - box[1])
        phone.paste(Image.new("RGB", pill, (0, 0, 0)), box[:2], _rounded(pill, pill[1] // 2))


def compose(shot: Image.Image, lines: tuple[str, str], label: str = "",
            font: ImageFont.FreeTypeFont | None = None) -> Image.Image:
    # Any iPhone with the same screen shape and at least the drawn width will do: the capture is
    # only ever scaled DOWN. (04 and the website's Home come from an iPhone 17 Pro, 1206x2622.)
    if shot.width < PHONE_WIDTH or abs(shot.height / shot.width - SIZE[1] / SIZE[0]) > 0.005:
        raise ValueError(f"expected a capture shaped like {SIZE}, got {shot.size}")
    image = _background()
    draw = ImageDraw.Draw(image)
    if label:
        _spaced(draw, SIZE[0] / 2, 150, label.upper(), ImageFont.truetype(str(LABEL_FONT), 40),
                LABEL, 0.2)
    font = font or _fitting_font(lines)
    for line, baseline, colour in ((lines[0], 300, WHITE), (lines[1], 430, ACCENT)):
        draw.text((SIZE[0] / 2, baseline), line.upper(), font=font, fill=colour, anchor="ms")
    phone = shot.convert("RGB").resize(
        (PHONE_WIDTH, round(SIZE[1] * PHONE_WIDTH / SIZE[0])), Image.Resampling.LANCZOS)
    _draw_camera_cutout(phone)
    x = (SIZE[0] - PHONE_WIDTH) // 2
    frame = (PHONE_WIDTH + 2 * BEZEL, phone.height + 2 * BEZEL)
    image.paste(_frame(frame), (x - BEZEL, PHONE_TOP - BEZEL), _rounded(frame, RADIUS + BEZEL))
    image.paste(phone, (x, PHONE_TOP), _rounded(phone.size, RADIUS))
    return image


def main() -> int:
    if len(sys.argv) > 1:
        print(f"unknown argument {sys.argv[1]!r}: this script takes none", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    # One size for all six, the largest the longest headline allows, so the set reads as one.
    font = min((_fitting_font(lines) for lines in HEADLINES.values()), key=lambda f: f.size)
    for name, lines in HEADLINES.items():
        source = SOURCE_OVERRIDES.get(name, SRC / f"{name}.png")
        compose(Image.open(source), lines, LABELS[name], font).save(OUT / f"{name}.png", optimize=True)
        print(f"{name}.png  {' '.join(lines)}  ({source.relative_to(SHOTS)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
