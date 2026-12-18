"""The Trillion-Dollar Club's pictures: hero photo URL, stake logo symbol, and `LogoInk`.

A wrong logo is worse than none (the CDN serves Akoustis under AKTS), so an unknown name must
give None. `LogoInk` runs for every logo in the app, so it is EXECUTED here on drawn bitmaps:
it may darken a white mark on a transparent background and nothing else.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.trillion_club import media

REPO = Path(__file__).resolve().parents[2]
IOS = REPO / "frontend/ios/ios"


def test_hero_url(monkeypatch):
    monkeypatch.setattr(media.settings, "SUPABASE_URL", "https://x.supabase.co/")
    assert media.hero_image_url("nvidia") == \
        "https://x.supabase.co/storage/v1/object/public/home-theme-media/silicon-rush.jpg"
    assert media.hero_image_url("walmart") is None and media.hero_image_url("") is None
    for base in ("", None, "http://localhost:54321"):
        monkeypatch.setattr(media.settings, "SUPABASE_URL", base)
        assert media.hero_image_url("nvidia") is None, base


@pytest.mark.parametrize("name,symbol,want", [
    ("Nokia", "nok", "NOK"),
    ("Aktis Oncology", "AKTS", None),        # the CDN's file is another company's logo
    ("Aktis Oncology", "akts", None),
    ("OpenAI", None, None), ("Anthropic", None, None), ("", None, None), (None, None, None),
    ("  Samsung Biologics ", None, "207940.KS"),
])
def test_stake_logo_symbol(name, symbol, want):
    assert media.stake_logo_symbol(name, symbol) == want


def test_every_local_logo_passes_the_apps_own_rule():
    """iOS drops a suffix it does not know, so such an entry would silently be a letter tile."""
    models = (IOS / "Models/TrillionClubModels.swift").read_text(encoding="utf-8")
    block = models[models.index("static let logoExchangeSuffixes"):]
    known = set(re.findall(r'"([A-Z]+)"', block[:block.index("]\n")]))
    assert known, "anti-vacuity"
    for name, symbol in media._LOCAL_LISTING_LOGO.items():
        code, suffix = symbol.rsplit(".", 1)
        assert suffix in known and re.fullmatch(r"[A-Z0-9]{1,10}", code), (name, symbol)
        assert name == name.strip().casefold(), name


_DRAW = r'''
func canvas(_ w: Int, _ h: Int, _ draw: (CGContext) -> Void) -> CGImage {
    let c = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                      space: CGColorSpace(name: CGColorSpace.sRGB)!,
                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    draw(c)
    return c.makeImage()!
}
func fill(_ c: CGContext, _ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ rect: CGRect, _ a: CGFloat = 1) {
    c.setFillColor(CGColor(srgbRed: r, green: g, blue: b, alpha: a)); c.fill(rect)
}
func pixel(_ image: CGImage, _ x: Int, _ y: Int) -> [Int] {
    var out = [UInt8](repeating: 0, count: 4)
    let c = CGContext(data: &out, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                      space: CGColorSpace(name: CGColorSpace.sRGB)!,
                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    c.draw(image, in: CGRect(x: -x, y: -y, width: image.width, height: image.height))
    return out.map(Int.init)
}
func report(_ name: String, _ image: CGImage, _ x: Int, _ y: Int) {
    let out = LogoInk.readableOnWhite(image)
    print("\(name)|\(out === image)|\(pixel(out, x, y).map(String.init).joined(separator: ","))")
}
let all = CGRect(x: 0, y: 0, width: 40, height: 40), mid = CGRect(x: 10, y: 10, width: 20, height: 20)
report("white_mark", canvas(40, 40) { fill($0, 1, 1, 1, mid) }, 20, 20)
report("white_mark_outside", canvas(40, 40) { fill($0, 1, 1, 1, mid) }, 2, 2)
report("white_with_orange", canvas(40, 40) { fill($0, 1, 1, 1, mid); fill($0, 1, 0.6, 0, CGRect(x: 10, y: 10, width: 20, height: 4)) }, 20, 11)
report("black_mark", canvas(40, 40) { fill($0, 0, 0, 0, mid) }, 20, 20)
report("white_on_badge", canvas(40, 40) { fill($0, 0, 0, 0.8, all); fill($0, 1, 1, 1, mid) }, 20, 20)
report("opaque_white_tile", canvas(40, 40) { fill($0, 1, 1, 1, all); fill($0, 0.8, 0, 0, mid) }, 2, 2)
report("half_white", canvas(40, 40) { fill($0, 1, 1, 1, CGRect(x: 10, y: 10, width: 10, height: 20)); fill($0, 0.8, 0, 0, CGRect(x: 20, y: 10, width: 10, height: 20)) }, 12, 20)
report("empty", canvas(40, 40) { _ in }, 20, 20)
report("one_pixel", canvas(1, 1) { fill($0, 1, 1, 1, CGRect(x: 0, y: 0, width: 1, height: 1)) }, 0, 0)
report("oversized", canvas(1025, 2) { fill($0, 1, 1, 1, CGRect(x: 0, y: 0, width: 400, height: 2)) }, 5, 0)
print("DONE")
'''


def test_logo_ink_darkens_only_a_white_mark_on_a_clear_background():
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    source = (IOS / "Core/Utilities/LogoInk.swift").read_text(encoding="utf-8")
    proc = subprocess.run(["xcrun", "swift", "-"], input=source + _DRAW, text=True,
                          capture_output=True, timeout=300)
    assert "DONE" in proc.stdout, proc.stderr[-3000:]
    got = {}
    for line in proc.stdout.splitlines():
        if line.count("|") == 2:
            name, same, rgba = line.split("|")
            got[name] = (same == "true", [int(v) for v in rgba.split(",")])
    changed, ink = got["white_mark"]
    assert not changed and max(ink[:3]) < 40 and ink[3] == 255
    assert got["white_mark_outside"][1] == [0, 0, 0, 0], "the background must stay clear"
    same, orange = got["white_with_orange"]
    assert not same and orange[0] > 240 and orange[2] < 20, "the brand's own colour must stay"
    for name in ("black_mark", "white_on_badge", "opaque_white_tile", "half_white", "empty",
                 "one_pixel", "oversized"):
        assert got[name][0], f"{name}: a readable logo was rewritten"
