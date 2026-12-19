"""
The public website's search basics: robots.txt, sitemap.xml, the icon, the page images and
the page's fonts
(SYSTEM_DESIGN_GUIDELINES §12.6, rules marketing.md §8).

Root routes on caydexinvest.com, so anyone may call them. They serve constants and a FIXED list of
files that ship inside the image: no data, no database, no request text in any answer, no script.
The landing page itself is in `app/main.py`.

⚠️ caydexinvest.com is the passkey domain. Nothing here redirects, and nothing here may ever touch
`/.well-known/apple-app-site-association` (Apple refuses a redirected file). `www` is sent to this
host at the DNS provider, never the other way round.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Dict, Tuple

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

#: A constant, never built from a request's Host header.
SITE_URL = "https://caydexinvest.com"

#: Every page a search engine should know. `/go` is a redirect and `/auth/confirm` is an email's
#: button page: neither belongs in an index.
SITEMAP_PATHS: Tuple[str, ...] = ("/", "/support", "/privacy", "/terms")

#: `/go` stays crawlable on purpose: a link-preview fetcher that honours robots.txt would otherwise
#: lose the preview of every public post.
ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /api/\n"
    "\n"
    f"Sitemap: {SITE_URL}/sitemap.xml\n"
)

# No <lastmod>: the only date available in the container is the build's, and a date that changes on
# every deploy teaches a crawler to ignore it.
SITEMAP_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    + "".join(f"  <url><loc>{SITE_URL}{path}</loc></url>\n" for path in SITEMAP_PATHS)
    + "</urlset>\n"
)

#: Built by `scripts/build_site_images.py` from the App Store screenshot set (invented tickers).
_IMAGE_DIR = Path(__file__).resolve().parents[1] / "templates" / "site" / "img"
_FONT_DIR = _IMAGE_DIR.parent / "fonts"
_FAVICON = "favicon.ico"
#: With SITE_FONTS, the ONLY names `/site/{name}` answers. A lookup, never a path join on request text.
SITE_IMAGES: Dict[str, str] = {
    "icon.png": "image/png",
    "share.jpg": "image/jpeg",
    "home.webp": "image/webp",
    "research.webp": "image/webp",
    "updates.webp": "image/webp",
    "whales.webp": "image/webp",
    "portfolio.webp": "image/webp",
    "learn.webp": "image/webp",
}
#: The landing page's type (owner 2026-12-19). Both families are SIL OFL 1.1: their licence texts sit
#: beside the files and must stay there. D-DIN is a RESERVED name: never subset or edit those two files
#: without renaming the font. `bai-jamjuree` is Google Fonts' Latin file, weight 600.
SITE_FONTS: Dict[str, str] = {
    "bai-jamjuree.woff2": "font/woff2",
    "d-din.woff2": "font/woff2",
    "d-din-bold.woff2": "font/woff2",
}
_IMAGE_CACHE = "public, max-age=86400"
#: A font never changes under its name: a new version gets a new file name.
_FONT_CACHE = "public, max-age=31536000, immutable"
_TEXT_CACHE = "public, max-age=3600"


@lru_cache(maxsize=None)
def _read_image(name: str) -> bytes:
    """One of OUR file names (never request text). Cached: the files change only with a deploy.
    A failed read raises, so a failure is never the cached answer."""
    return (_IMAGE_DIR / name).read_bytes()


def _image_response(name: str, media_type: str) -> Response:
    try:
        body = _read_image(name)
    except OSError as e:
        # Loud: the likeliest cause is a deploy without the file, and the page then shows a hole.
        logger.error("Site image %s could not be read from %s: %s: %s",
                     name, _IMAGE_DIR, type(e).__name__, e)
        raise StarletteHTTPException(status_code=404, detail="image is unavailable") from e
    return Response(content=body, media_type=media_type, headers={"Cache-Control": _IMAGE_CACHE})


@lru_cache(maxsize=None)
def _read_font(name: str) -> bytes:
    """As `_read_image`, for SITE_FONTS."""
    return (_FONT_DIR / name).read_bytes()


def _font_response(name: str, media_type: str) -> Response:
    try:
        body = _read_font(name)
    except OSError as e:
        logger.error("Site font %s could not be read from %s: %s: %s",
                     name, _FONT_DIR, type(e).__name__, e)
        raise StarletteHTTPException(status_code=404, detail="font is unavailable") from e
    return Response(content=body, media_type=media_type, headers={"Cache-Control": _FONT_CACHE})


@router.api_route("/robots.txt", methods=["GET", "HEAD"])
async def robots_txt() -> PlainTextResponse:
    return PlainTextResponse(ROBOTS_TXT, headers={"Cache-Control": _TEXT_CACHE})


@router.api_route("/sitemap.xml", methods=["GET", "HEAD"])
async def sitemap_xml() -> Response:
    return Response(content=SITEMAP_XML, media_type="application/xml",
                    headers={"Cache-Control": _TEXT_CACHE})


@router.api_route("/favicon.ico", methods=["GET", "HEAD"])
async def favicon() -> Response:
    return _image_response(_FAVICON, "image/x-icon")


@router.api_route("/site/{name}", methods=["GET", "HEAD"])
async def site_file(name: str) -> Response:
    if name in SITE_FONTS:
        return _font_response(name, SITE_FONTS[name])
    media_type = SITE_IMAGES.get(name)
    if media_type is None:
        raise StarletteHTTPException(status_code=404, detail="Not Found")
    return _image_response(name, media_type)
