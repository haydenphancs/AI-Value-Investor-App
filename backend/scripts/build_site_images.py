#!/usr/bin/env python3
"""Build the public website's images from files already in the repo.

    cd backend && ./venv/bin/python scripts/build_site_images.py

Sources: the App Store screenshot set (`documents/legal/screenshots/6.9-v2`) and the website's own Home
(`../website`), both with invented tickers and prices, and the app icon. Output: `app/templates/site/img/`, which ships in the Docker image and is
served by `app/api/public_site.py`. No network, no model, nothing else is written. Re-run it after
the screenshot set or the icon changes.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
SHOTS = REPO / "documents/legal/screenshots/6.9-v2"
ICON = REPO / "frontend/ios/ios/Assets.xcassets/AppIcon.appiconset/Frame 40 (2).jpg"
FONTS = BACKEND / "app/templates/site/fonts"  # the page's own type
OUT = BACKEND / "app/templates/site/img"

NIGHT = (0x05, 0x07, 0x0B)
GLOW = (0x34, 0x68, 0xC4)
EDGE = (0x59, 0x62, 0x7A)
LINE = (0x7D, 0x87, 0x9B)
ACCENT = (0x60, 0xA5, 0xFA)
WHITE = (255, 255, 255)
SOFT = (0xB9, 0xC1, 0xD1)
PHONE_SIZE = (640, 1391)
#: The camera cut-out, as fractions of the capture (the same place `build_store_screenshots.py` draws
#: it). Some simulators leave it out of a capture; drawn here so the pictures match.
CUTOUT = (472 / 1320, 42 / 2868, 848 / 1320, 152 / 2868)
#: Page picture -> (capture, the share of its height that is kept). Home is the
#: website's own capture (owner, 2026-12-19: "from daily scanners to below"), kept to its tab bar.
SCREENS = {
    "home": ("../website/home-signals", 0.955),
    "updates": ("02-updates", 1.0),
    "research": ("03-research", 1.0),
    "whales": ("04-tracking", 1.0),
    "portfolio": ("04b-portfolio", 1.0),
    "learn": ("05-wiser", 1.0),
}
SHARE_SIZE = (1200, 630)


def _phone(name: str, size: tuple[int, int] = PHONE_SIZE) -> Image.Image:
    phone = Image.open(SHOTS / f"{name}.png").convert("RGB").resize(size, Image.Resampling.LANCZOS)
    box = tuple(round(v * size[i % 2]) for i, v in enumerate(CUTOUT))
    if phone.getpixel(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)) != (0, 0, 0):
        pill = (box[2] - box[0], box[3] - box[1])
        phone.paste(Image.new("RGB", pill, (0, 0, 0)), box[:2], _rounded_mask(pill, pill[1] // 2))
    return phone


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    big = Image.new("L", (size[0] * 4, size[1] * 4), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, big.width - 1, big.height - 1), radius * 4, fill=255)
    return big.resize(size, Image.Resampling.LANCZOS)


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"{name}.woff2"), size)


def _tracked(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, font, fill, gap: float) -> float:
    """Letter-spaced text on a baseline; returns where it ends. Pillow has no tracking of its own."""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill, anchor="ls")
        x += font.getlength(ch) + gap
    return x - gap


def _share_image() -> Image.Image:
    """1200x630, the size link previews expect, in the page's own look and words."""
    img = Image.new("RGB", SHARE_SIZE, NIGHT)
    # Pillow's gradient is still bright at the middle of each side: fade to nothing BEFORE the edge.
    glow = ImageOps.invert(Image.radial_gradient("L")).resize((1100, 900), Image.Resampling.LANCZOS)
    img.paste(Image.new("RGB", glow.size, GLOW), (390, 0), glow.point(lambda v: round(110 * (max(0, v - 80) / 175) ** 1.3)))
    draw = ImageDraw.Draw(img)
    icon = Image.open(ICON).convert("RGB").resize((84, 84), Image.Resampling.LANCZOS)
    img.paste(icon, (72, 76), _rounded_mask(icon.size, 19))
    _tracked(draw, (178, 133), "CAYDEX", _font("bai-jamjuree", 44), WHITE, 3)
    head = _font("bai-jamjuree", 98)
    draw.text((68, 314), "RESEARCH,", font=head, fill=WHITE, anchor="ls")
    draw.text((68, 416), "NOT HYPE.", font=head, fill=ACCENT, anchor="ls")
    draw.line((72, 468, 684, 468), fill=LINE, width=2)
    end = _tracked(draw, (72, 524), "COMPANY RESEARCH FOR REAL INVESTORS", _font("d-din", 27), SOFT, 3.2)
    if end > 700:
        raise ValueError(f"the line under the headline ends at {end:.0f}, under the phone")
    phone = _phone("03-research", (360, 782))
    x, y = 768, 70
    draw.rounded_rectangle((x - 5, y - 5, x + 364, y + 786), 47, fill=EDGE)
    img.paste(phone, (x, y), _rounded_mask(phone.size, 42))
    return img


def main() -> int:
    if len(sys.argv) > 1:
        print(f"unknown argument {sys.argv[1]!r}: this script takes none", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    for out_name, (shot, keep) in SCREENS.items():
        phone = _phone(shot)
        phone.crop((0, 0, phone.width, round(phone.height * keep))).save(
            OUT / f"{out_name}.webp", quality=84, method=6)
    _share_image().save(OUT / "share.jpg", quality=88, optimize=True)
    icon = Image.open(ICON).convert("RGB")
    icon.resize((180, 180), Image.Resampling.LANCZOS).save(OUT / "icon.png", optimize=True)
    icon.resize((48, 48), Image.Resampling.LANCZOS).save(OUT / "favicon.ico", sizes=[(48, 48), (32, 32), (16, 16)])
    for path in sorted(OUT.iterdir()):
        print(f"{path.name:14} {path.stat().st_size:>8} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
