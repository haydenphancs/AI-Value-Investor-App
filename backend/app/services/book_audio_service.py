"""Book narration catalog + signed-URL serving.

Books are the one Learn product with no content table — `BooksContent.swift` ships in the
app and the audio was, until now, ten public URLs compiled into `BookAudioContent.swift`.
So the backend needs its own record of which object belongs to which book.

**Source of truth: `backend/data/book_audio/*.manifest.json`.** Those ten manifests are what
`scripts/seed_book_audio.py` wrote when it uploaded the clips and what
`scripts/gen_book_audio_swift.py` reads to generate the Swift file — so they cannot drift
from what is actually in the bucket. Deriving `audio/{order}_{slug}.m4a` from a book title
instead would re-implement the slug rules in a third place, and listing the bucket per
request would add I/O to a hot path for data that changes when a book is added, i.e. never
at runtime.

Loaded once at import. A missing or malformed manifest logs and omits that one book rather
than raising — a bad file must not take the Learn tab down.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Dict, List

from app.schemas.learn_books_audio import BookAudioURLResponse, BooksAudioResponse
from app.services.learn_audio_urls import BOOK_BUCKET, sign_many

logger = logging.getLogger(__name__)

_MANIFEST_DIR = Path(__file__).resolve().parents[2] / "data" / "book_audio"
# Aliased, not re-typed: `sign_many`'s allowlist and the pairs it is handed must name the
# same bucket, and two string literals can drift.
_BUCKET = BOOK_BUCKET

# Longer than the signer's 4 s default, because here the signatures ARE the response: there is
# no lesson text waiting behind them and no stored URL to fall back to, so giving up early
# buys nothing and silences all ten books. 2026-12-18 (PYTHON-FASTAPI-5M): two minutes after a
# deploy, with the boot warm-ups loading Supabase, Storage answered ~3 s after the 4 s limit.
# Must stay well under the app's 30 s request timeout, lock wait included (two waits = 20 s).
_SIGN_TIMEOUT_SECONDS = 10.0

# One miss heals itself (the app keeps its cached URLs and re-fetches on the next open or tap,
# and the abandoned worker banks what it minted), so it is a WARNING. A second in a row means
# signing is really down: ERROR, which is what reaches Sentry and Discord.
_FAILURES_BEFORE_ERROR = 2
_consecutive_failures = 0
# `time.monotonic()` of the last failure counted. Requests that were already waiting then failed off
# the SAME mint, so they are one failure, not several in a row.
_last_failure_counted_at = 0.0


def _load_catalog() -> Dict[int, str]:
    """curriculum_order -> object path within `book-media` (e.g. "audio/1_rich-dad.m4a")."""
    catalog: Dict[int, str] = {}
    if not _MANIFEST_DIR.is_dir():
        logger.warning(
            "book_audio_service: manifest dir missing at %s — book narration will be "
            "unavailable to every caller", _MANIFEST_DIR,
        )
        return catalog

    for path in sorted(_MANIFEST_DIR.glob("*.manifest.json")):
        try:
            data = json.loads(path.read_text())
            order = int(data["curriculum_order"])
            audio_file = str(data["audio_file"]).strip()
            if not audio_file:
                raise ValueError("empty audio_file")
        except Exception as e:
            # Non-fatal by design: one bad manifest costs one book, not the endpoint.
            logger.warning(
                "book_audio_service: skipping manifest %s (%s: %s)",
                path.name, type(e).__name__, e,
            )
            continue
        if order in catalog:
            logger.warning(
                "book_audio_service: duplicate curriculum_order %s in %s — keeping %s",
                order, path.name, catalog[order],
            )
            continue
        catalog[order] = f"audio/{audio_file}"

    if not catalog:
        logger.warning("book_audio_service: no usable manifests found in %s", _MANIFEST_DIR)
    else:
        logger.info("book_audio_service: loaded %d book audio manifest(s)", len(catalog))
    return catalog


# Immutable after import; the manifests are build-time data.
BOOK_AUDIO_CATALOG: Dict[int, str] = _load_catalog()


async def get_books_audio(*, unlocked: bool, tier_required: str | None) -> BooksAudioResponse:
    """Signed narration URLs for every book, or a locked envelope.

    Locked callers get 200 + an empty list (see `BooksAudioResponse`). Entitled callers get
    one signed URL per book; a book whose signature could not be minted is OMITTED rather
    than served a public URL, because unlike Journey/Money Moves there is no pre-existing
    URL on the wire to fall back to — the client treats a missing order as "no narration"
    and refuses playback, which is the safe direction.
    """
    global _consecutive_failures, _last_failure_counted_at
    if not unlocked:
        return BooksAudioResponse(books=[], audio_locked=True, tier_required=tier_required)

    if not BOOK_AUDIO_CATALOG:
        # The deploy shipped without backend/data/book_audio/ (or every manifest was
        # malformed). The library genuinely has narration, so this is an outage on our side,
        # not an empty catalog — same third state as a total signing failure below, and for
        # the same reason: the client must keep its cached URLs rather than wipe them.
        logger.error(
            "book_audio_service: catalog is EMPTY — book narration is unavailable to every "
            "caller; check that backend/data/book_audio/*.manifest.json shipped with the deploy"
        )
        return BooksAudioResponse(
            books=[], audio_locked=False, tier_required=None, temporarily_unavailable=True
        )

    pairs = [(_BUCKET, object_path) for object_path in BOOK_AUDIO_CATALOG.values()]
    arrived = time.monotonic()
    signed = await sign_many(
        pairs, allowed={BOOK_BUCKET}, timeout_seconds=_SIGN_TIMEOUT_SECONDS,
    )

    books: List[BookAudioURLResponse] = []
    for order in sorted(BOOK_AUDIO_CATALOG):
        url = signed.get((_BUCKET, BOOK_AUDIO_CATALOG[order]))
        if not url:
            logger.warning(
                "book_audio_service: no signed URL for book order=%s path=%s — omitting",
                order, BOOK_AUDIO_CATALOG[order],
            )
            continue
        books.append(BookAudioURLResponse(curriculum_order=order, audio_url=url))

    if not books:
        # Every book failed to sign while the catalog is non-empty — that is an outage, not
        # an empty library, and the two must not look identical on the wire (see
        # `BooksAudioResponse.temporarily_unavailable`).
        is_new_failure = arrived >= _last_failure_counted_at
        if is_new_failure:
            _consecutive_failures += 1
            _last_failure_counted_at = time.monotonic()
        logger.log(
            logging.ERROR if is_new_failure and _consecutive_failures >= _FAILURES_BEFORE_ERROR
            else logging.WARNING,
            "book_audio_service: signed 0 of %d book objects (%d in a row) — returning "
            "temporarily_unavailable so the client keeps its cached URLs",
            len(BOOK_AUDIO_CATALOG), _consecutive_failures,
        )
        return BooksAudioResponse(
            books=[], audio_locked=False, tier_required=None, temporarily_unavailable=True
        )

    _consecutive_failures = 0
    return BooksAudioResponse(books=books, audio_locked=False, tier_required=None)


__all__ = ["BOOK_AUDIO_CATALOG", "get_books_audio"]
