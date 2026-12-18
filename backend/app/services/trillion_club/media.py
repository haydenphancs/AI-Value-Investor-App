"""Pictures for the Trillion-Dollar Club detail screen: the hero photo and each stake's logo.

Code-owned and presentation only. Nothing here is fetched: both helpers map a row we already
hold to a public address (a photo in our own ``home-theme-media`` bucket) or to the symbol the
app's logo CDN is keyed on. Unknown → ``None``, and the app draws its own fallback (a plain
gradient, a letter tile).

⚠️ A logo is never GUESSED. The CDN answers 200 for other companies' symbols too ("ANT" is not
Anthropic), so a private company has no entry, and every local listing below was looked at by a
person on 2026-12-18. ``_NO_LOGO_SYMBOLS`` holds the U.S. symbols whose file shows the wrong
company.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, Optional

from app.config import settings

_HERO_BUCKET = "home-theme-media"

# Stand-ins from the Emerging Frontiers photo set, by what the company does.
_HERO_PHOTO: Dict[str, str] = {
    "nvidia": "silicon-rush",
    "apple": "silicon-rush",
    "amd": "silicon-rush",
    "broadcom": "silicon-rush",
    "tsmc": "silicon-rush",
    "micron": "silicon-rush",
    "samsung": "silicon-rush",
    "sk-hynix": "silicon-rush",
    "microsoft": "cyber-wars",
    "alphabet": "cyber-wars",
    "meta": "cyber-wars",
    "amazon": "robot-workforce",
    "tesla": "robot-workforce",
    "spacex": "final-frontier",
    "eli-lilly": "hacking-health",
    "saudi-aramco": "powering-machine",
    "berkshire": "powering-machine",
}

# Investee name (casefolded) → the CDN symbol of its LOCAL listing.
_LOCAL_LISTING_LOGO: Dict[str, str] = {
    "bharti airtel": "BHARTIARTL.NS",
    "london stock exchange group": "LSEG.L",
    "abl bio": "298380.KQ",
    "xintec": "3374.TWO",
    "global unichip (guc)": "3443.TW",
    "vanguard international semiconductor (vis)": "5347.TWO",
    "samsung biologics": "207940.KS",
    "samsung epis holdings": "0126Z0.KS",
    "cheil worldwide": "030000.KS",
    "samsung electro-mechanics": "009150.KS",
    "samsung sdi": "006400.KS",
    "samsung heavy industries": "010140.KS",
    "s&s tech": "101490.KQ",
    "wonik ips": "240810.KQ",
    "wacom": "6727.T",
    "soulbrain": "357780.KQ",
    "kc tech": "281820.KS",
    "hotel shilla": "008770.KS",
    "petro rabigh (rabigh refining and petrochemical co.)": "2380.SR",
    "rongsheng petrochemical": "002493.SZ",
    "saudi energy company": "5110.SR",
    "clariant": "CLN.SW",
    "bahri (national shipping co. of saudi arabia)": "4030.SR",
    "marafiq (power and water utility co. for jubail and yanbu)": "2083.SR",
    "mitsubishi corporation": "8058.T",
    "itochu corporation": "8001.T",
    "mitsui & co.": "8031.T",
    "marubeni corporation": "8002.T",
    "sumitomo corporation": "8053.T",
    "tokio marine holdings": "8766.T",
}

# AKTS: the CDN still serves Akoustis Technologies, not Aktis Oncology.
_NO_LOGO_SYMBOLS: FrozenSet[str] = frozenset({"AKTS"})


def hero_image_url(slug: str) -> Optional[str]:
    """The public photo behind a company's name, or None."""
    name = _HERO_PHOTO.get(slug)
    base = (settings.SUPABASE_URL or "").rstrip("/")
    if name is None or not base.startswith("https://"):
        return None
    return f"{base}/storage/v1/object/public/{_HERO_BUCKET}/{name}.jpg"


def stake_logo_symbol(investee_name: Optional[str], us_symbol: Optional[str]) -> Optional[str]:
    """The symbol the logo CDN keys this stake's logo on, or None (a letter tile)."""
    if us_symbol:
        symbol = us_symbol.upper()
        return None if symbol in _NO_LOGO_SYMBOLS else symbol
    return _LOCAL_LISTING_LOGO.get((investee_name or "").strip().casefold())
