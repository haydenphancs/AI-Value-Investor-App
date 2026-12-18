#!/usr/bin/env python3
"""Put one headline on each App Store screenshot.

    cd backend && ./venv/bin/python scripts/build_store_screenshots.py

Reads the plain captures in `documents/legal/screenshots/6.9-v2` (never changed) and writes
`documents/legal/screenshots/6.9-v3-headlines`, same names, same order, 1320x2868, the 6.9" size
App Store Connect takes. No network, no model. Run it again after a new capture.

Headline rules: say what the screen does, in words people search for. No number, no price, no
result promised, no "best", no investor's name, no "free" (some of what a screen shows is paid).
`tests/test_store_screenshot_headlines.py` checks them.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BACKEND = Path(__file__).resolve().parents[1]
SRC = BACKEND.parent / "documents/legal/screenshots/6.9-v2"
OUT = BACKEND.parent / "documents/legal/screenshots/6.9-v3-headlines"
FONT = BACKEND / "marketing/assets/fonts/Inter-Bold.ttf"

#: File name -> the headline's two lines. The second line is the accent one.
HEADLINES = {
    "01-home": ("See the market", "at a glance"),
    "02-updates": ("Market news", "for real investors"),
    "03-research": ("Stock research", "from several angles"),
    "04-tracking": ("Follow the whales", "and their trades"),
    "04b-portfolio": ("See how spread out", "your portfolio is"),
    "05-wiser": ("Learn investing", "in short lessons"),
}

SIZE = (1320, 2868)
MARGIN = 90
PHONE_WIDTH = 1120
PHONE_TOP = 520
RADIUS = 120
#: The camera cut-out on a 1320-wide capture: left, top, right, bottom.
CUTOUT = (472, 42, 848, 152)
TOP = (0x2B, 0x3A, 0x5C)
BOTTOM = (0x0E, 0x12, 0x1C)
EDGE = (0x4A, 0x55, 0x70)
WHITE = (255, 255, 255)
ACCENT = (0x8F, 0xC1, 0xFF)


def _background() -> Image.Image:
    strip = Image.new("RGB", (1, SIZE[1]))
    for y in range(SIZE[1]):
        t = y / (SIZE[1] - 1)
        strip.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM)))
    return strip.resize(SIZE)


def _rounded(size: tuple[int, int], radius: int) -> Image.Image:
    big = Image.new("L", (size[0] * 2, size[1] * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, big.width - 1, big.height - 1), radius * 2, fill=255)
    return big.resize(size, Image.Resampling.LANCZOS)


def _fitting_font(lines: tuple[str, str]) -> ImageFont.FreeTypeFont:
    for size in range(124, 79, -2):
        font = ImageFont.truetype(str(FONT), size)
        if max(font.getlength(line) for line in lines) <= SIZE[0] - 2 * MARGIN:
            return font
    raise ValueError(f"headline too long to draw: {lines}")


def _draw_camera_cutout(phone: Image.Image) -> None:
    """The black camera cut-out every one of these iPhones has. Some simulators leave it out of a
    capture; drawn at the place and size the others show it, so the five pictures match."""
    scale = PHONE_WIDTH / SIZE[0]
    box = tuple(round(v * scale) for v in CUTOUT)
    if phone.getpixel(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)) != (0, 0, 0):
        pill = (box[2] - box[0], box[3] - box[1])
        phone.paste(Image.new("RGB", pill, (0, 0, 0)), box[:2], _rounded(pill, pill[1] // 2))


def compose(shot: Image.Image, lines: tuple[str, str]) -> Image.Image:
    # Any iPhone with the same screen shape and at least the drawn width will do: the capture is
    # only ever scaled DOWN. (04 comes from an iPhone 17 Pro, 1206x2622.)
    if shot.width < PHONE_WIDTH or abs(shot.height / shot.width - SIZE[1] / SIZE[0]) > 0.005:
        raise ValueError(f"expected a capture shaped like {SIZE}, got {shot.size}")
    image = _background()
    draw = ImageDraw.Draw(image)
    font = _fitting_font(lines)
    for line, baseline, colour in ((lines[0], 232, WHITE), (lines[1], 382, ACCENT)):
        draw.text((SIZE[0] / 2, baseline), line, font=font, fill=colour, anchor="ms")
    phone = shot.convert("RGB").resize(
        (PHONE_WIDTH, round(SIZE[1] * PHONE_WIDTH / SIZE[0])), Image.Resampling.LANCZOS)
    _draw_camera_cutout(phone)
    x = (SIZE[0] - PHONE_WIDTH) // 2
    frame = (PHONE_WIDTH + 16, phone.height + 16)
    image.paste(Image.new("RGB", frame, EDGE), (x - 8, PHONE_TOP - 8), _rounded(frame, RADIUS + 8))
    image.paste(phone, (x, PHONE_TOP), _rounded(phone.size, RADIUS))
    return image


def main() -> int:
    if len(sys.argv) > 1:
        print(f"unknown argument {sys.argv[1]!r}: this script takes none", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    for name, lines in HEADLINES.items():
        compose(Image.open(SRC / f"{name}.png"), lines).save(OUT / f"{name}.png", optimize=True)
        print(f"{name}.png  {' '.join(lines)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
