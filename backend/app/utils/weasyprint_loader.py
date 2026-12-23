"""The one door to WeasyPrint (2026-12-22).

Importing ``weasyprint`` runs ``weasyprint.images``' module code, which sets Pillow's
PROCESS-WIDE ``ImageFile.LOAD_TRUNCATED_IMAGES = True`` ("Don't crash when converting truncated
images"). From then on every Pillow decode in the process accepts a cut-off file and fills its
missing rows grey, including the checks whose job is to REFUSE one: the marketing post art
(``marketing.post_art.normalise_art``), the Money Moves art style (``money_moves_art_style``) and
the Learn weekly cover art (``learn_weekly.cover_art``). The web process imports WeasyPrint on
every deploy (Railway's ``/health/pdf`` check) and on every report PDF, so those refusals were
silently off for the life of every web process.

The report PDF draws no raster image (its charts are inline SVG, its template has no ``<img>``),
so Pillow's default (refuse a truncated file) costs it nothing. Every import of WeasyPrint under
``backend/`` goes through :func:`load_weasyprint`; tests/test_weasyprint_loader_2026_12_22.py
fails the build on any other.
"""

from __future__ import annotations

import logging
from types import ModuleType

logger = logging.getLogger(__name__)


def load_weasyprint() -> ModuleType:
    """Import WeasyPrint and put Pillow's truncated-image refusal back. Raises whatever the import
    raises (a missing cairo/pango is the caller's caught failure, never swallowed here). The reset
    runs in ``finally``: an import that fails AFTER ``weasyprint.images`` ran (a broken submodule
    further down) must not leave the flag on either.

    The first import is the deploy's ``/health/pdf`` (on the event loop, before traffic); a
    first import from a report render's worker thread would leave a few-millisecond window in
    which a concurrent image check on another thread still sees the flag on."""
    from PIL import ImageFile  # noqa: PLC0415

    try:
        import weasyprint  # noqa: PLC0415 — lazy: native libs load at import time
    finally:
        if ImageFile.LOAD_TRUNCATED_IMAGES:
            ImageFile.LOAD_TRUNCATED_IMAGES = False
            logger.info(
                "weasyprint import set Pillow's LOAD_TRUNCATED_IMAGES on; set back off so the "
                "image checks keep refusing truncated files"
            )
    return weasyprint
