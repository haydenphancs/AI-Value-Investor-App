"""Signed-URL minting for Wiser (Learn) narration.

The narration gate (`learn_audio_gate`) withholds `audioUrl` from a caller whose plan
doesn't include audio. That strip is only *enforcement* if the object itself is unreachable
without a signature. It once wasn't: `book-media`, `journey-media` and `money-moves-media`
were created PUBLIC (migrations 068 / 061 / 065) with deterministic paths, and the clip
NAMES ship inside the app bundle (207 in `Resources/Journey/journey_lessons.json`, 13+ in
`Resources/MoneyMoves/money_moves.json`), so anyone with a build could reconstruct every URL
offline and the strip was pure obscurity.

**Migration 128 closed that** — it is applied, and all three buckets are private now. (Note
`money-moves-images` is a SEPARATE, deliberately public bucket from migration 137: artwork is
free on every tier and must never be signed.)

This module is the other half of 128: every narration URL handed to an entitled caller is a
short-lived **signed** URL, which is what makes the gate real.

⚠️ **Why signed URLs and not an authed proxy.** Both iOS audio engines build players with a
bare `AVPlayerItem(url:)` (`AudioManager.swift`, `AIVoiceManager.swift`) — there is no
`AVURLAsset`, no `AVURLAssetHTTPHeaderFieldsKey` and no `AVAssetResourceLoaderDelegate`
anywhere in the app, so the client physically cannot attach an Authorization header to an
audio request. The `research-pdfs` proxy shape (buffer the whole object into memory and
return it) is also unusable here: 276 MB of audio, with seeking.

⚠️ **Never raise.** A signing failure must not take down the Learn tab. Every failure path
falls back to the ORIGINAL url and logs. Before 128 that degraded to "still plays" because
the buckets were public; now it degrades to a playback error, which is exactly why 128's
header required signing health to be proven in production BEFORE the flip. Treat a spike in
those fallback logs as a user-visible outage, not as noise.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from app.database import get_supabase

logger = logging.getLogger(__name__)

# The marker Supabase puts in a public object URL. Everything after it is
# "<bucket>/<object path>".
_PUBLIC_MARKER = "/storage/v1/object/public/"
# Already-signed URLs carry this instead; they must be left alone rather than re-parsed.
_SIGNED_MARKER = "/storage/v1/object/sign/"

# ⚠️ LOAD-BEARING SECURITY BOUNDARY, not hygiene.
#
# `sign_many` runs on the SERVICE-ROLE key, which bypasses RLS — it can sign anything in any
# bucket. The URLs it is handed come from `lessons.story_content` and
# `money_move_articles.content`: authored JSONB blobs edited in Supabase Studio, outside the
# migration flow. Without this allowlist, one row edit pointing a card's `audioUrl` at
# `research-pdfs/<user_id>/<report_id>.pdf` would turn GET /learn/journey into a signed-URL
# oracle for another user's private research report — served to anyone on Pro.
#
# Anything not listed here parses to None, i.e. "leave the value exactly as found".
#
# ⚠️ **This union is the OUTER boundary, and on its own it is not the whole gate.** The three
# products are not equally entitled: Journey narration is FREE on every tier including
# signed-out guests (`entitlements.JOURNEY_AUDIO_UNLOCKED_TIERS`), while Books and Money Moves
# are Pro/Max. A module-wide allowlist therefore let `GET /learn/journey` — the free route —
# hand a free caller a signed `book-media` URL, if one authored `story_content` card pointed
# there. That is the SAME row-edit threat the paragraph above describes, aimed one bucket
# closer in, and it defeats the paid gate rather than leaking another user's report.
#
# So every entry point takes an `allowed` set naming the ONE bucket that call site is
# entitled to sign, and `allowed` may only ever NARROW this union (`_narrow` intersects).
# Fail-closed: the parameter is REQUIRED, so a new caller has to state its product.
JOURNEY_BUCKET = "journey-media"
MONEY_MOVES_BUCKET = "money-moves-media"
BOOK_BUCKET = "book-media"
_SIGNABLE_BUCKETS = frozenset({JOURNEY_BUCKET, MONEY_MOVES_BUCKET, BOOK_BUCKET})

# Ceiling on how long a CALLER waits for one bucket's mint. A hung Storage call must not hold
# the Learn tab open — the caller degrades to the stored URL instead.
#
# The wait for the bucket's LOCK counts too (`_sign_bucket` keeps one deadline over both), or
# callers queued behind a hung mint would each add a full timeout to the next one's wait.
#
# ⚠️ This bounds LATENCY, not WORK. `asyncio.to_thread` is not cancellable, so on timeout the
# worker thread keeps running to completion, and because the lock is released as soon as the
# waiter gives up, a LATER request can start a second thread for the same bucket. (An earlier
# comment here claimed the lock caps concurrent sign threads at one per bucket — it does not,
# and the difference matters under a persistently slow bucket.) What keeps that bounded is
# that callers already queued when a mint fails do not start their own (`_failed_at`), that those
# queued behind a slow one wait for it (`_abandoned`), and that abandoned threads still bank their chunks into `_cache`, so each retry finds more of
# the work already done and asks for less.
_SIGN_TIMEOUT_SECONDS = 4.0

# How long a minted signature stays valid, and how long we reuse one before minting again.
#
# The gap between them is the whole safety argument. A URL handed out at the very end of its
# cache life still has (SIGNED - CACHE) = 18h of validity left, against a longest single
# asset of one 58:22 book .m4a (`10_the-most-important-thing.manifest.json`). So a signature
# can never expire part-way through playback, and AVPlayer's range requests for a seek late
# in a book are still authorised.
#
# ⚠️ The binding constraint is the CLIENT's cache, not the server's. Signing happens
# per-request, AFTER the content-cache read, so `journey_content_service._TTL_SECONDS` (3600)
# constrains nothing here. What can outlive a signature is the iOS side: the Learn content
# stores latch a once-per-session prefetch, and `BookAudioURLStore` memoises URLs, so a
# long-foregrounded app can hold a payload for days. No signature length fixes that — only
# the client's refresh interval and `AudioManager`'s refresh-and-retry-once on a playback
# failure do. Tune those, not these, if stale URLs ever show up in the wild.
_SIGNED_TTL_SECONDS = 24 * 60 * 60      # 24h signature lifetime
_CACHE_TTL_SECONDS = 6 * 60 * 60        # 6h reuse

# When a re-mint FAILS, a signature older than the reuse window is still good until the 24h run
# out, and it beats the stored `/object/public/` URL, which is dead since migration 128. Never
# past this age: two hours are kept back, more than twice the longest single asset.
_FALLBACK_AGE_SECONDS = _SIGNED_TTL_SECONDS - 2 * 60 * 60

# Supabase rejects an over-long batch; Journey alone asks for ~207 paths in one go.
_MAX_BATCH = 100

# (bucket, object_path) -> (minted_at, signed_url)
_cache: Dict[Tuple[str, str], Tuple[float, str]] = {}
# bucket -> lock, so a burst of concurrent Learn requests mints each path once.
_locks: Dict[str, asyncio.Lock] = {}
# bucket -> `time.monotonic()` of its last failed mint, while no chunk has been answered since.
# Read only by callers that were already QUEUED at that moment: a caller arriving later must try
# for real, because AudioManager's refresh after an outage depends on it.
_failed_at: Dict[str, float] = {}
# bucket -> (`time.monotonic()` when its caller gave up, the mint still running on a thread).
# Slow is not failed: callers queued at that moment wait for this mint, each up to its own limit,
# instead of leaving with nothing moments before it answers.
_abandoned: Dict[str, Tuple[float, "asyncio.Task[Dict[str, str]]"]] = {}


def _lock_for(bucket: str) -> asyncio.Lock:
    """One lock per bucket. Created lazily — an `asyncio.Lock` built at import time under
    Python 3.11 binds to no loop, so this is safe, but keeping it lazy also keeps the dict
    to the three buckets actually in use."""
    lock = _locks.get(bucket)
    if lock is None:
        lock = asyncio.Lock()
        _locks[bucket] = lock
    return lock


def _narrow(allowed: Iterable[str]) -> Set[str]:
    """Intersect a caller's requested buckets with the module allowlist.

    Intersecting rather than trusting means a call site can only ever ask for LESS than
    `_SIGNABLE_BUCKETS`; no argument can widen the boundary.
    """
    return {b for b in allowed if b in _SIGNABLE_BUCKETS}


def parse_storage_url(
    url: Optional[str], *, allowed: Iterable[str],
) -> Optional[Tuple[str, str]]:
    """Pure: split a public Supabase Storage URL into ``(bucket, object_path)``.

    ``allowed`` names the bucket(s) THIS call site may sign — one product, not the module's
    union. See the `_SIGNABLE_BUCKETS` comment for why that distinction is load-bearing.

    Returns ``None`` — meaning "leave this value exactly as it is" — for every input that
    isn't a public Storage object URL: an empty/None value, a URL that is ALREADY signed, a
    third-party URL, or anything malformed. Callers treat ``None`` as "don't touch it", so
    a surprise in the data degrades to today's behaviour instead of a 500 on the Learn tab.

    The query string is dropped deliberately: ``storage3.get_public_url`` appends a bare
    ``?`` (visible in `backend/data/book_audio/*.manifest.json`), and that trailing marker
    is not part of the object path.
    """
    if not url or not isinstance(url, str):
        return None
    if _SIGNED_MARKER in url:
        return None
    idx = url.find(_PUBLIC_MARKER)
    if idx == -1:
        return None
    tail = url[idx + len(_PUBLIC_MARKER):]
    # Strip ?query / #fragment before splitting — the object path is the path component.
    tail = urlsplit(tail).path
    bucket, _, object_path = tail.partition("/")
    if not bucket or not object_path:
        return None
    if bucket not in _SIGNABLE_BUCKETS:
        # Not a mistake to paper over: authored content pointing outside the Learn buckets is
        # either a bad row edit or an attempt to have the service role sign someone else's
        # object. Log it loudly and refuse; the caller leaves the URL untouched.
        logger.warning(
            "learn_audio_urls: refusing to sign outside the Learn buckets (bucket=%s) — "
            "check the authored content row that produced this URL", bucket,
        )
        return None
    if bucket not in _narrow(allowed):
        # Inside the Learn buckets but not THIS product's. Distinct message from the one
        # above because the diagnosis differs: this is a cross-product row edit, and on the
        # free Journey route it would be a paid-narration bypass.
        logger.warning(
            "learn_audio_urls: refusing to sign %s from a call site scoped to %s — a Learn "
            "content row points at another product's bucket", bucket, sorted(_narrow(allowed)),
        )
        return None
    return bucket, object_path


def _cached(bucket: str, object_path: str, now: float) -> Optional[str]:
    hit = _cache.get((bucket, object_path))
    if hit and now - hit[0] < _CACHE_TTL_SECONDS:
        return hit[1]
    return None


def _signed_now(bucket: str, paths: Set[str]) -> Dict[str, str]:
    """The subset of ``paths`` that has a working signature, for a caller that is done minting.

    Looser than `_cached` on purpose. Past the reuse window an entry must be re-minted, but if that
    just failed the old URL still plays; handing back nothing put every learner on the system voice
    for a Storage hiccup while 18 hours of valid signatures sat in memory.
    """
    now = time.time()
    return {
        p: hit[1] for p in paths
        if (hit := _cache.get((bucket, p))) and now - hit[0] < _FALLBACK_AGE_SECONDS
    }


def _sign_batch_sync(bucket: str, paths: List[str]) -> Dict[str, str]:
    """Blocking: mint signatures for ``paths`` in ``bucket``. Returns only the successes.

    Runs on a worker thread — the Supabase Python SDK is synchronous and would otherwise
    block the event loop (`.claude/rules/backend-python.md`).
    """
    out: Dict[str, str] = {}
    answered = False
    storage = get_supabase().storage.from_(bucket)
    for start in range(0, len(paths), _MAX_BATCH):
        chunk = paths[start:start + _MAX_BATCH]
        # PER-CHUNK, not per-call. Journey is 207 clips = 3 sequential POSTs; letting the
        # third one's 500 propagate discarded the ~200 signatures the first two had already
        # minted, so the memo could never warm incrementally and every subsequent request
        # re-minted all 207 from scratch. `out` is returned either way, which is what this
        # function's contract ("Returns only the successes") has always claimed.
        try:
            rows = storage.create_signed_urls(chunk, _SIGNED_TTL_SECONDS)
        except Exception as e:
            logger.warning(
                "learn_audio_urls: chunk failed bucket=%s offset=%d size=%d (%s: %s) — "
                "keeping the %d signature(s) already minted",
                bucket, start, len(chunk), type(e).__name__, e, len(out),
            )
            continue
        # Storage ANSWERED, whatever it said per item: one missing clip is not an outage.
        answered = True
        _failed_at.pop(bucket, None)
        for item in rows:
            # Per-item failures come back in the row rather than as an exception — a missing
            # object is the common one (a clip named in content that was never uploaded).
            if item.get("error"):
                logger.warning(
                    "learn_audio_urls: sign failed bucket=%s path=%s error=%s",
                    bucket, item.get("path"), item["error"],
                )
                continue
            signed = item.get("signedURL") or item.get("signedUrl")
            path = item.get("path")
            if signed and path:
                # Supabase echoes the path back WITHOUT a leading slash; normalise so the
                # key matches what we asked for.
                out[path.lstrip("/")] = signed
        # Bank the chunk NOW, from the worker thread, rather than only in `_sign_bucket`
        # after the await. `asyncio.wait_for` cannot cancel `asyncio.to_thread` — on timeout
        # the caller walks away but this thread runs to completion, and everything it had
        # minted used to be thrown away, so a bucket slow enough to time out could never
        # warm its memo and every request re-submitted the whole job. A plain dict assignment
        # is atomic under the GIL, and a duplicate write is idempotent.
        minted_at = time.time()
        for p, u in out.items():
            _cache[(bucket, p)] = (minted_at, u)
    if paths and not answered:
        _failed_at[bucket] = time.monotonic()
    return out


def _leave_running(bucket: str, mint: "asyncio.Task[Dict[str, str]]") -> None:
    """Hand an unfinished mint to the callers queued behind the one that is leaving."""
    if mint.done():
        return
    _abandoned[bucket] = (time.monotonic(), mint)
    # Nobody may be left to await it: read its exception, or asyncio reports it as never retrieved.
    mint.add_done_callback(lambda t: t.cancelled() or t.exception())


async def _sign_bucket(
    bucket: str, paths: Set[str], timeout_seconds: Optional[float] = None,
) -> Dict[str, str]:
    """Mint every missing signature for one bucket, deduping concurrent callers.

    The dedup is a per-bucket lock rather than a shared future because callers ask for
    DIFFERENT path sets (one wants Journey's 207 clips, the next wants one book). Holding
    the lock and re-checking the cache inside it means a burst of cold requests mints each
    path once, and later arrivals do no I/O at all — whereas a single shared future would
    have to be keyed on the exact path set to be correct.

    ``timeout_seconds`` None means `_SIGN_TIMEOUT_SECONDS`, read at call time. It covers the wait
    for the lock AND the mint.
    """
    timeout = _SIGN_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    arrived = time.monotonic()

    def _time_left() -> float:
        return max(0.0, timeout - (time.monotonic() - arrived))

    def _missing() -> List[str]:
        now = time.time()
        return sorted(p for p in paths if _cached(bucket, p, now) is None)

    lock = _lock_for(bucket)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning(
            "learn_audio_urls: signing bucket=%s gave up after %.1fs behind another mint — "
            "serving only what is already signed of %d path(s)", bucket, timeout, len(paths),
        )
        return _signed_now(bucket, paths)
    try:
        missing = _missing()
        gave_up_at, running = _abandoned.get(bucket, (0.0, None))
        if missing and running is not None and gave_up_at > arrived:
            await asyncio.wait({running}, timeout=_time_left())
            if not running.done():
                logger.warning(
                    "learn_audio_urls: signing bucket=%s still running after this call's %.1fs — "
                    "serving only what is already signed of %d path(s)", bucket, timeout, len(paths),
                )
                return _signed_now(bucket, paths)
            missing = _missing()
        if missing and _failed_at.get(bucket, arrived) > arrived:
            logger.warning(
                "learn_audio_urls: signing bucket=%s failed while this call was queued — "
                "not retrying %d path(s)", bucket, len(missing),
            )
        elif missing:
            mint = asyncio.create_task(asyncio.to_thread(_sign_batch_sync, bucket, missing))
            try:
                # `asyncio.TimeoutError` subclasses Exception on 3.11, so the handler below
                # catches it and degrades exactly like any other signing failure. SHIELDED: the
                # thread cannot be stopped anyway, and the callers queued here wait for it.
                signed = await asyncio.wait_for(asyncio.shield(mint), timeout=_time_left())
                minted_at = time.time()
                for path, url in signed.items():
                    _cache[(bucket, path)] = (minted_at, url)
            except asyncio.CancelledError:
                _leave_running(bucket, mint)
                raise
            except Exception as e:
                if mint.done():
                    _failed_at[bucket] = time.monotonic()
                else:
                    _leave_running(bucket, mint)
                # Deliberately non-fatal: callers fall back to the original URL. Logged with
                # the exception TYPE + bucket so it is diagnosable from logs alone, with no
                # repro.
                #
                # On TIMEOUT specifically the worker thread is still running and will bank
                # its own chunks into `_cache` as they land (see `_sign_batch_sync`), so the
                # return below picks up whatever completed — this is a partial success, not
                # a total loss, and the next request inherits the warmed entries.
                logger.warning(
                    "learn_audio_urls: signing bucket=%s failed for %d path(s), falling "
                    "back to public URLs (%s: %s)",
                    bucket, len(missing), type(e).__name__, e,
                )
        return _signed_now(bucket, paths)
    finally:
        lock.release()


async def sign_many(
    pairs: Iterable[Tuple[str, str]], *, allowed: Iterable[str],
    timeout_seconds: Optional[float] = None,
) -> Dict[Tuple[str, str], str]:
    """Mint (or reuse) signed URLs for every ``(bucket, object_path)`` given.

    ``allowed`` is re-checked HERE and not only in `parse_storage_url`, because this is the
    function that touches the service-role key — and `book_audio_service` reaches it with
    hand-built pairs that never pass through the parser at all. A pair outside the set is
    dropped with a warning, exactly as an unsignable URL is.

    One `create_signed_urls` round trip per bucket per 100 paths — NOT one per URL. Journey
    alone carries ~207 clips, so per-URL signing would be ~207 sequential round trips on a
    cache-cold Learn request.

    A pair that could not be signed is simply ABSENT from the result; the caller then leaves
    that URL as it found it.

    ``timeout_seconds`` overrides how long this caller waits for one bucket (default
    `_SIGN_TIMEOUT_SECONDS`). Only a response that carries nothing BUT signed URLs should
    raise it: on /journey and /money-moves the lesson text waits behind the signatures.
    """
    now = time.time()
    result: Dict[Tuple[str, str], str] = {}
    wanted: Dict[str, Set[str]] = {}
    scope = _narrow(allowed)

    for bucket, object_path in pairs:
        if bucket not in scope:
            logger.warning(
                "learn_audio_urls: dropping pair for bucket=%s at a call site scoped to %s",
                bucket, sorted(scope),
            )
            continue
        hit = _cached(bucket, object_path, now)
        if hit is not None:
            result[(bucket, object_path)] = hit
        else:
            wanted.setdefault(bucket, set()).add(object_path)

    if not wanted:
        return result

    buckets = sorted(wanted)
    minted = await asyncio.gather(
        *(_sign_bucket(b, wanted[b], timeout_seconds) for b in buckets),
        return_exceptions=True,
    )
    for bucket, got in zip(buckets, minted):
        if isinstance(got, Exception):
            logger.warning(
                "learn_audio_urls: bucket=%s signing raised (%s: %s)",
                bucket, type(got).__name__, got,
            )
            continue
        for path, url in got.items():
            result[(bucket, path)] = url
    return result


# NOTE: a single-URL `sign_url` convenience used to live here with no call sites. It was
# removed rather than given an `allowed` argument, for the reason `learn_audio_gate` states
# about `redact_journey`: unused security code rots and gets rewired by accident, and this
# one would have been the only entry point a future caller could reach without naming a
# product. `sign_many([pair], allowed=...)` is the one-URL form.


def reset_cache_for_tests() -> None:
    """Drop the memo. Tests only — production has no reason to invalidate."""
    _cache.clear()
    _locks.clear()
    _failed_at.clear()
    _abandoned.clear()
