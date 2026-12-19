#!/usr/bin/env python3
"""Build the public website's images from files already in the repo.

    cd backend && ./venv/bin/python scripts/build_site_images.py

Sources: the App Store screenshot set (`documents/legal/screenshots/6.9-v2`, invented tickers and
prices) and the app icon. Output: `app/templates/site/img/`, which ships in the Docker image and is
served by `app/api/public_site.py`. No network, no model, nothing else is written. Re-run it after
the screenshot set or the icon changes.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
SHOTS = REPO / "documents/legal/screenshots/6.9-v2"
ICON = REPO / "frontend/ios/ios/Assets.xcassets/AppIcon.appiconset/Frame 40 (2).jpg"
FONT = BACKEND / "marketing/assets/fonts/Inter-Bold.ttf"
OUT = BACKEND / "app/templates/site/img"

PAGE = (0x17, 0x1B, 0x26)
EDGE = (0x2A, 0x31, 0x42)
ACCENT = (0x60, 0xA5, 0xFA)
WHITE = (255, 255, 255)
SOFT = (0xC3, 0xC9, 0xD6)
PHONE_SIZE = (640, 1391)
#: The camera cut-out, as fractions of the capture (the same place `build_store_screenshots.py` draws
#: it). Some simulators leave it out of a capture; drawn here so the pictures match.
CUTOUT = (472 / 1320, 42 / 2868, 848 / 1320, 152 / 2868)
#: Page picture -> (capture, the share of its height that is kept). Home stops above the signals card:
#: that card's headline is written for the app, where its limits are one tap away.
SCREENS = {
    "home": ("01-home", 0.612),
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


def _share_image() -> Image.Image:
    """1200x630, the size link previews expect. The headline is the site's own."""
    img = Image.new("RGB", SHARE_SIZE, PAGE)
    draw = ImageDraw.Draw(img)
    icon = Image.open(ICON).convert("RGB").resize((96, 96), Image.Resampling.LANCZOS)
    img.paste(icon, (80, 88), _rounded_mask(icon.size, 22))
    draw.text((200, 136), "Caydex", font=ImageFont.truetype(str(FONT), 46), fill=WHITE, anchor="lm")
    head = ImageFont.truetype(str(FONT), 76)
    draw.text((80, 250), "Research,", font=head, fill=WHITE)
    draw.text((80, 338), "not hype.", font=head, fill=ACCENT)
    draw.text((80, 470), "Company research for real investors", font=ImageFont.truetype(str(FONT), 30),
              fill=SOFT)
    phone = _phone("03-research", (360, 782))
    x, y = 760, 70
    draw.rounded_rectangle((x - 4, y - 4, x + 363, y + 785), 46, fill=EDGE)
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
