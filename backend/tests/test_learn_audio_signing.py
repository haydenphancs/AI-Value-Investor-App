"""Signed-URL minting for Learn narration — the half that makes the gate enforceable.

`test_learn_audio_entitlement.py` covers the LOCKED path (strip the URL). This covers the
ENTITLED path (replace the public URL with a signed one) plus the parsing boundary, and it
exists because three things here fail silently if they regress:

  • **The bucket allowlist is a security boundary, not hygiene.** `sign_many` runs on the
    service-role key, which bypasses RLS, and the URLs it is handed come from authored JSONB
    edited outside the migration flow. Without the allowlist, a card's `audioUrl` pointing at
    `research-pdfs/<user>/<report>.pdf` makes GET /learn/journey mint a signed URL for
    someone else's private report.
  • **The entitled path must not mutate the shared cache entry.** It used to be a bare
    `return response` — that object IS the process-wide 1-hour cache. Rewriting URLs on it in
    place would pin one caller's expiring URLs into every other caller's payload.
  • **A signing failure must degrade, never lock.** A paying user seeing a paywall because
    Storage hiccuped is worse than a URL that doesn't play.

Pure: `_sign_batch_sync` is monkeypatched throughout. Never touches Supabase.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.schemas.journey import JourneyLessonResponse, JourneyResponse
from app.schemas.money_moves import MoneyMovesResponse
from app.services import learn_audio_urls as urls
from app.services.learn_audio_gate import (
    redact_money_moves,
    sign_journey,
    sign_money_moves,
)

_JOURNEY_AUDIO = "https://xyz.supabase.co/storage/v1/object/public/journey-media/audio/l1c1.m4a"
_MM_AUDIO = "https://xyz.supabase.co/storage/v1/object/public/money-moves-media/audio/enron.m4a"


@pytest.fixture(autouse=True)
def _clean_cache():
    """The memo is module-global; a leak between tests would make order matter."""
    urls.reset_cache_for_tests()
    yield
    urls.reset_cache_for_tests()


@pytest.fixture
def fake_sign(monkeypatch):
    """Deterministic stand-in for the Storage round trip. Records what it was asked to sign."""
    calls: list[tuple[str, list[str]]] = []

    def _fake(bucket: str, paths: list[str]) -> dict[str, str]:
        calls.append((bucket, list(paths)))
        return {
            p: f"https://xyz.supabase.co/storage/v1/object/sign/{bucket}/{p}?token=tok-{len(p)}"
            for p in paths
        }

    monkeypatch.setattr(urls, "_sign_batch_sync", _fake)
    return calls


# ── builders ─────────────────────────────────────────────────────────────────

def _journey(audio=_JOURNEY_AUDIO, story_content=..., **kw) -> JourneyResponse:
    story = {
        "cards": [
            {"type": "title", "headline": "H", "text": "prose", "audioUrl": audio,
             "readAlongWords": [{"start": 0.0, "end": 0.4}]},
            {"type": "content", "headline": "H2", "text": "prose", "audioUrl": audio},
            {"type": "completion", "headline": "Done", "text": "You finished."},
        ]
    }
    lesson = JourneyLessonResponse(
        id="l1", title="T", description="d", level="foundation",
        duration_minutes=5, category="standard", sort_order=1,
        story_content=story if story_content is ... else story_content,
    )
    return JourneyResponse(lessons=[lesson], **kw)


def _money_moves(audio=_MM_AUDIO, **kw) -> MoneyMovesResponse:
    article = {
        "slug": "enron", "title": "Enron", "readTimeMinutes": 6,
        "hasAudioVersion": True, "audioUrl": audio, "audioDurationSeconds": 372,
        "sections": [{"title": "s", "content": [
            {"type": "paragraph", "text": "prose", "readAlong": [{"start": 0.0, "end": 3.2}]},
        ]}],
    }
    articles = kw.pop("articles", [article])
    return MoneyMovesResponse(articles=articles, **kw)


# ── the security boundary ────────────────────────────────────────────────────

@pytest.mark.parametrize("bucket", [
    "research-pdfs",        # the one that matters: private per-user report PDFs
    "avatars",
    "storage",
    "..",
    "book-media-evil",
    "BOOK-MEDIA",           # case-sensitive on purpose; Supabase bucket ids are
])
def test_only_the_three_learn_buckets_are_signable(bucket):
    url = f"https://xyz.supabase.co/storage/v1/object/public/{bucket}/secret/thing.pdf"
    assert urls.parse_storage_url(url, allowed=urls._SIGNABLE_BUCKETS) is None


@pytest.mark.parametrize("bucket", ["journey-media", "money-moves-media", "book-media"])
def test_the_learn_buckets_parse(bucket):
    url = f"https://xyz.supabase.co/storage/v1/object/public/{bucket}/audio/x.m4a"
    assert urls.parse_storage_url(url, allowed=urls._SIGNABLE_BUCKETS) == (bucket, "audio/x.m4a")


@pytest.mark.asyncio
async def test_a_foreign_bucket_url_survives_signing_untouched(fake_sign):
    """A bad content row must leave the payload as-is, not raise and not get signed."""
    foreign = "https://xyz.supabase.co/storage/v1/object/public/research-pdfs/u/r.pdf"
    out = await sign_journey(_journey(audio=foreign))
    assert out.lessons[0].story_content["cards"][0]["audioUrl"] == foreign
    assert fake_sign == []          # nothing was even asked for


@pytest.mark.parametrize("value", [
    None, "", "not a url", 12345,
    "https://cdn.example.com/audio/x.m4a",
    "https://xyz.supabase.co/storage/v1/object/sign/book-media/audio/x.m4a?token=abc",
    "https://xyz.supabase.co/storage/v1/object/public/",
    "https://xyz.supabase.co/storage/v1/object/public/book-media",
])
def test_parse_returns_none_for_anything_that_is_not_a_public_learn_object(value):
    assert urls.parse_storage_url(value, allowed=urls._SIGNABLE_BUCKETS) is None


# ── non-mutation on the ENTITLED path (P0) ───────────────────────────────────

@pytest.mark.asyncio
async def test_sign_journey_does_not_mutate_the_shared_cache_entry(fake_sign):
    response = _journey()
    before = response.model_dump_json()

    out = await sign_journey(response)

    # The mapping must be non-empty or the `if not mapping: return response` short-circuit
    # would make this pass vacuously.
    assert "/object/sign/" in out.model_dump_json()
    assert response.model_dump_json() == before
    assert response.lessons[0].story_content["cards"][0]["audioUrl"] == _JOURNEY_AUDIO
    assert out.lessons[0].story_content is not response.lessons[0].story_content


@pytest.mark.asyncio
async def test_sign_money_moves_does_not_mutate_the_shared_cache_entry(fake_sign):
    response = _money_moves()
    before = response.model_dump_json()

    out = await sign_money_moves(response)

    assert "/object/sign/" in out.model_dump_json()
    assert response.model_dump_json() == before
    assert response.articles[0]["audioUrl"] == _MM_AUDIO
    assert out.articles[0] is not response.articles[0]


@pytest.mark.asyncio
async def test_journey_and_money_moves_diverge_for_the_same_caller(fake_sign):
    """The end-to-end shape of the cache trap — one shared object, many plans, any order —
    AND the product decision, asserted in one place.

    The same free caller hears the Journey and does NOT hear Money Moves. Anyone
    "simplifying" the two Learn gates back into one fails here.
    """
    shared_journey, shared_mm = _journey(), _money_moves()

    free_journey_1 = (await sign_journey(shared_journey)).model_dump_json()
    free_mm = redact_money_moves(shared_mm, "pro").model_dump_json()
    free_journey_2 = (await sign_journey(shared_journey)).model_dump_json()

    # Journey: free callers get real, signed narration.
    assert "/object/sign/" in free_journey_1
    assert free_journey_1.count("/object/sign/") == free_journey_2.count("/object/sign/")
    # Money Moves: the same caller gets none.
    assert "/storage/v1/object/" not in free_mm
    # The cache regression: serving one product does not poison the other's shared entry.
    assert shared_journey.lessons[0].story_content["cards"][0]["audioUrl"] == _JOURNEY_AUDIO
    assert shared_mm.articles[0]["audioUrl"] == _MM_AUDIO


# ── what actually goes over the wire ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_entitled_bodies_carry_signed_urls_and_no_public_ones(fake_sign):
    """Asserted on the SERIALISED body, so a field added later that carries a Storage URL
    fails here rather than in production."""
    for body in (
        (await sign_journey(_journey())).model_dump_json(),
        (await sign_money_moves(_money_moves())).model_dump_json(),
    ):
        assert "/object/sign/" in body
        assert "token=" in body
        assert "/object/public/" not in body


@pytest.mark.asyncio
async def test_signing_leaves_prose_and_read_along_intact(fake_sign):
    out = await sign_journey(_journey())
    card = out.lessons[0].story_content["cards"][0]
    assert card["text"] == "prose"
    assert card["readAlongWords"] == [{"start": 0.0, "end": 0.4}]
    assert out.audio_locked is False and out.tier_required is None


# ── batching ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_repeated_urls_are_signed_once_and_batched_per_bucket(fake_sign):
    """Journey carries ~207 clips; per-URL signing would be ~207 sequential round trips."""
    await sign_journey(_journey())
    assert len(fake_sign) == 1                     # one bucket, one call
    bucket, paths = fake_sign[0]
    assert bucket == "journey-media"
    assert paths == ["audio/l1c1.m4a"]             # the duplicate card collapsed


@pytest.mark.asyncio
async def test_the_second_request_reuses_the_memo(fake_sign):
    await sign_journey(_journey())
    await sign_journey(_journey())
    assert len(fake_sign) == 1                     # no second round trip


@pytest.mark.asyncio
async def test_concurrent_cold_callers_mint_once(fake_sign):
    await asyncio.gather(*(sign_journey(_journey()) for _ in range(8)))
    assert len(fake_sign) == 1                     # the per-bucket lock did its job


# ── degradation ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_signing_exception_leaves_the_public_url_and_does_not_lock(monkeypatch):
    def _boom(bucket, paths):
        raise RuntimeError("storage is down")
    monkeypatch.setattr(urls, "_sign_batch_sync", _boom)

    out = await sign_money_moves(_money_moves())

    # Degrades to what was already on the wire — which still plays while the buckets are
    # public. A paying user must NOT be shown a lock because Storage hiccuped.
    assert out.articles[0]["audioUrl"] == _MM_AUDIO
    assert out.audio_locked is False
    assert out.articles[0]["hasAudioVersion"] is True


@pytest.mark.asyncio
async def test_a_signing_timeout_degrades_the_same_way(monkeypatch):
    monkeypatch.setattr(urls, "_SIGN_TIMEOUT_SECONDS", 0.01)

    def _slow(bucket, paths):
        import time
        time.sleep(0.2)
        return {}
    monkeypatch.setattr(urls, "_sign_batch_sync", _slow)

    out = await sign_journey(_journey())
    assert out.lessons[0].story_content["cards"][0]["audioUrl"] == _JOURNEY_AUDIO


@pytest.mark.asyncio
async def test_a_per_object_error_row_leaves_that_one_url_alone(monkeypatch):
    """Supabase reports a missing object in the row, not as an exception."""
    monkeypatch.setattr(urls, "_sign_batch_sync", lambda bucket, paths: {})
    out = await sign_journey(_journey())
    assert out.lessons[0].story_content["cards"][0]["audioUrl"] == _JOURNEY_AUDIO


# ── degenerate content ───────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("story", [
    None, {}, {"cards": None}, {"cards": "nope"}, {"cards": []},
    {"cards": [None, "str", 7]},
    {"cards": [{"type": "content"}]},                       # no audioUrl key
    {"cards": [{"type": "content", "audioUrl": None}]},
    {"cards": [{"type": "content", "audioUrl": 123}]},
])
async def test_malformed_story_content_never_raises(fake_sign, story):
    out = await sign_journey(_journey(story_content=story))
    assert out.lessons[0].story_content == story


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {"u": 1},           # unhashable — `dict.get(bad)` raises TypeError
    ["x"],              # unhashable
    123, 4.5, True, None, "",
    {"nested": {"deep": [1, 2]}},
])
async def test_a_bad_audio_url_ALONGSIDE_a_good_one_never_raises(fake_sign, bad):
    """The case every other parametrize above misses, and the one that actually crashed.

    Each story elsewhere in this file yields an EMPTY mapping, so `sign_journey`'s
    `if not mapping: return response` short-circuit fires and `_sign_story_content` is never
    reached. Pair a bad card with a GOOD one and the mapping is non-empty, the short-circuit
    is skipped, and the rewriter evaluates `mapping.get(card["audioUrl"])` — which raises
    `TypeError: unhashable type` for a dict or list, 500ing GET /learn/journey for PRO callers
    while Free callers (whose redactor uses `pop`) got a clean 200.
    """
    story = {"cards": [{"audioUrl": _JOURNEY_AUDIO}, {"audioUrl": bad}]}
    out = await sign_journey(_journey(story_content=story))
    cards = out.lessons[0].story_content["cards"]
    assert "/object/sign/" in cards[0]["audioUrl"], "the good card must still be signed"
    assert cards[1]["audioUrl"] == bad, "the bad card must be left exactly as found"
    # And the shared input is still untouched.
    assert story["cards"][0]["audioUrl"] == _JOURNEY_AUDIO


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"u": 1}, ["x"], 123, None])
async def test_a_bad_money_moves_audio_url_alongside_a_good_one_never_raises(fake_sign, bad):
    """Latent twin of the above — `money_moves_content_service` currently guarantees a str or
    absent, but the two rewriters must not drift."""
    good = {"slug": "a", "title": "A", "hasAudioVersion": True, "audioUrl": _MM_AUDIO, "sections": []}
    ugly = {"slug": "b", "title": "B", "hasAudioVersion": True, "audioUrl": bad, "sections": []}
    out = await sign_money_moves(_money_moves(articles=[good, ugly]))
    assert "/object/sign/" in out.articles[0]["audioUrl"]
    assert out.articles[1]["audioUrl"] == bad


@pytest.mark.asyncio
async def test_a_failing_chunk_keeps_the_signatures_already_minted(monkeypatch):
    """Journey is 207 clips = 3 chunks of `_MAX_BATCH`. A 500 on the last one used to discard
    the ~200 signatures the first two had minted, so the memo could never warm incrementally
    and every request re-signed all 207 from scratch."""
    urls.reset_cache_for_tests()
    calls = {"n": 0}

    def _flaky(bucket, paths):
        # Stand in for the real `create_signed_urls` loop: succeed on chunks 1-2, raise on 3.
        out = {}
        for start in range(0, len(paths), urls._MAX_BATCH):
            calls["n"] += 1
            if calls["n"] == 3:
                continue          # the real code now `continue`s past a failed chunk
            for p in paths[start:start + urls._MAX_BATCH]:
                out[p] = f"https://x/storage/v1/object/sign/{bucket}/{p}?token=t"
        return out

    monkeypatch.setattr(urls, "_sign_batch_sync", _flaky)
    pairs = [("journey-media", f"audio/c{i}.m4a") for i in range(207)]
    signed = await urls.sign_many(pairs, allowed={urls.JOURNEY_BUCKET})

    assert len(signed) == 200, f"expected the 2 good chunks to survive, got {len(signed)}"
    # And they are banked, so the next request only asks for the 7 that are still missing.
    assert len(urls._cache) == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("articles", [
    # `MoneyMovesResponse.articles` is `List[Dict[str, Any]]`, so pydantic rejects a non-dict
    # article at construction — the `isinstance` guards in the gate cover a shape that cannot
    # reach it through the schema. These are the malformed articles that CAN.
    [], [{}], [{"audioUrl": None}], [{"audioUrl": ""}],
    [{"audioUrl": _MM_AUDIO, "sections": None}],
    [{"audioUrl": _MM_AUDIO, "sections": [None, "str", 7]}],
])
async def test_malformed_articles_never_raise(fake_sign, articles):
    out = await sign_money_moves(_money_moves(articles=articles))
    assert len(out.articles) == len(articles)


@pytest.mark.asyncio
async def test_an_article_with_no_narration_stays_no_narration_not_locked(fake_sign):
    """`hasAudioVersion: False` means "never narrated". Signing must not turn that into a
    lock, or the client shows an upgrade offer for audio that does not exist."""
    article = {"slug": "s", "title": "T", "hasAudioVersion": False, "sections": []}
    out = await sign_money_moves(_money_moves(articles=[article]))
    assert out.articles[0]["hasAudioVersion"] is False
    assert "audioUrl" not in out.articles[0]
    assert out.audio_locked is False


# ── the TTL invariant ────────────────────────────────────────────────────────

def test_a_signature_outlives_the_longest_asset_by_a_wide_margin():
    """The whole safety argument: a URL handed out at the end of its reuse window still has
    (SIGNED - CACHE) left, and the longest single asset is one 58:22 book."""
    headroom = urls._SIGNED_TTL_SECONDS - urls._CACHE_TTL_SECONDS
    longest_asset_seconds = 3502
    assert headroom > longest_asset_seconds * 4


# ── Journey shape-tolerance (re-homed from test_learn_audio_entitlement) ─────
#
# These moved here when `redact_journey` was deleted. The intent is unchanged and now
# matters more, not less: `story_content` is authored JSONB that a bad row edit can
# malform, and `sign_journey` is the ONLY Journey path left — a raise here is a 500 on
# the Learn tab for every user on every tier, not just the paying slice.

@pytest.mark.asyncio
async def test_signing_a_lesson_with_no_story_content_does_not_raise(fake_sign):
    out = await sign_journey(_journey(story_content=None))
    assert out.lessons[0].story_content is None
    assert out.audio_locked is False


@pytest.mark.asyncio
async def test_signing_malformed_story_content_passes_through_rather_than_500ing(fake_sign):
    for bad in ({"cards": "not-a-list"}, {"no_cards_key": 1}, {"cards": ["str", None, 7]}):
        out = await sign_journey(_journey(story_content=bad))
        assert out.lessons[0].story_content == bad
        assert out.audio_locked is False


@pytest.mark.asyncio
async def test_signing_an_empty_catalogue_does_not_raise(fake_sign):
    from app.schemas.journey import JourneyResponse

    out = await sign_journey(JourneyResponse(lessons=[]))
    assert out.lessons == []


@pytest.mark.asyncio
async def test_a_card_without_narration_survives_signing_byte_identically(fake_sign):
    """The completion card carries no audio. Signing must not invent a key or drop one."""
    out = await sign_journey(_journey())
    completion = out.lessons[0].story_content["cards"][2]
    assert completion == {"type": "completion", "headline": "Done", "text": "You finished."}


# ── the SECOND boundary: one product may not sign another's bucket ───────────
#
# The allowlist above is module-wide, and the three products are NOT equally entitled:
# Journey narration is free on every tier including signed-out guests, Books and Money Moves
# are Pro/Max. So `book-media` being module-signable is not the same as it being signable
# FROM the free Journey route — and a single authored `story_content` row edit is all it
# takes to aim one there. These pin the narrowing.

@pytest.mark.parametrize("foreign", [
    "https://xyz.supabase.co/storage/v1/object/public/book-media/audio/10_x.m4a",
    "https://xyz.supabase.co/storage/v1/object/public/money-moves-media/audio/enron.m4a",
])
@pytest.mark.asyncio
async def test_the_free_journey_route_cannot_mint_a_paid_products_url(fake_sign, foreign):
    """The concrete bypass: a Journey card pointing at a Pro-gated clip. `/learn/journey` is
    reachable by a signed-out guest, so signing this would hand paid narration away."""
    out = await sign_journey(_journey(audio=foreign))
    assert out.lessons[0].story_content["cards"][0]["audioUrl"] == foreign
    assert fake_sign == [], "the service role was asked to sign another product's bucket"


@pytest.mark.asyncio
async def test_money_moves_cannot_mint_a_book_url(fake_sign):
    foreign = "https://xyz.supabase.co/storage/v1/object/public/book-media/audio/10_x.m4a"
    out = await sign_money_moves(_money_moves(audio=foreign))
    assert out.articles[0]["audioUrl"] == foreign
    assert fake_sign == []


@pytest.mark.asyncio
async def test_each_product_still_signs_its_own_bucket(fake_sign):
    """The narrowing must not break the thing it is narrowing."""
    j = await sign_journey(_journey())
    assert "/object/sign/journey-media/" in j.lessons[0].story_content["cards"][0]["audioUrl"]
    m = await sign_money_moves(_money_moves())
    assert "/object/sign/money-moves-media/" in m.articles[0]["audioUrl"]
    assert sorted(b for b, _ in fake_sign) == ["journey-media", "money-moves-media"]


@pytest.mark.asyncio
async def test_sign_many_re_checks_the_scope_on_hand_built_pairs(fake_sign):
    """`book_audio_service` builds its pairs from a build-time catalog and never goes through
    `parse_storage_url`, so the parser's check alone would not cover it. The service-role call
    itself has to enforce the scope."""
    pairs = [("journey-media", "audio/a.m4a"), ("book-media", "audio/10_x.m4a")]
    signed = await urls.sign_many(pairs, allowed={urls.JOURNEY_BUCKET})
    assert set(signed) == {("journey-media", "audio/a.m4a")}
    assert fake_sign == [("journey-media", ["audio/a.m4a"])]


def test_allowed_can_only_narrow_never_widen():
    """A caller cannot smuggle a bucket in through the argument — `_narrow` intersects."""
    assert urls._narrow({"research-pdfs", "avatars"}) == set()
    assert urls._narrow({"book-media", "research-pdfs"}) == {"book-media"}
    url = "https://xyz.supabase.co/storage/v1/object/public/research-pdfs/u/r.pdf"
    assert urls.parse_storage_url(url, allowed={"research-pdfs"}) is None


@pytest.mark.parametrize("bucket,scope", [
    ("book-media", "journey-media"),
    ("money-moves-media", "journey-media"),
    ("journey-media", "book-media"),
])
def test_the_parser_itself_refuses_a_cross_product_bucket(bucket, scope):
    """Direct, because `sign_many`'s own re-check MASKS this one end-to-end: deleting the
    parser's check leaves every scenario test green, since the pair is dropped one layer
    later. Both layers are wanted — the parser's is what produces the diagnosable
    "content row points at another product's bucket" log — so both need their own test.

    Note this cannot be written with a bucket outside `_SIGNABLE_BUCKETS`: the pre-existing
    union check catches those first, which is how a test here would go vacuous.
    """
    url = f"https://xyz.supabase.co/storage/v1/object/public/{bucket}/audio/x.m4a"
    assert bucket in urls._SIGNABLE_BUCKETS, "pick an in-union bucket or this is vacuous"
    assert urls.parse_storage_url(url, allowed={scope}) is None


def test_the_one_url_convenience_stays_deleted():
    """`sign_url` had zero call sites and no product scope. If it comes back it must come
    back with an `allowed` argument, or it is a hole around every check above."""
    fn = getattr(urls, "sign_url", None)
    if fn is not None:
        import inspect
        assert "allowed" in inspect.signature(fn).parameters, (
            "sign_url is back without a product scope"
        )


# ── a hung Storage: one deadline per caller, one thread per outage ───────────

_BUCKET = "journey-media"


def _hung_signer(monkeypatch, seconds=0.4):
    import threading
    started: list[str] = []
    release = threading.Event()

    def _hang(bucket, paths):
        started.append(bucket)
        release.wait(seconds)
        return {}

    monkeypatch.setattr(urls, "_sign_batch_sync", _hang)
    return started, release


@pytest.mark.asyncio
async def test_callers_queued_behind_a_hung_mint_do_not_wait_in_line(monkeypatch):
    """Each queued caller used to wait for the lock AND then start its own full timeout, so the
    tenth one waited ten timeouts (and leaked a thread each)."""
    started, release = _hung_signer(monkeypatch, seconds=3)
    begin = time.monotonic()
    out = await asyncio.gather(*(
        urls.sign_many([(_BUCKET, f"audio/{i}.m4a")], allowed=[_BUCKET], timeout_seconds=0.2)
        for i in range(10)
    ))
    took = time.monotonic() - begin
    release.set()
    assert out == [{}] * 10
    assert took < 0.8, f"10 callers took {took:.2f}s behind a 0.2s timeout"
    assert len(started) == 1


@pytest.mark.asyncio
async def test_a_queued_caller_with_a_longer_limit_waits_for_the_running_mint_only(monkeypatch):
    """Never a second thread beside a hung one, and never past the caller's own limit."""
    started, release = _hung_signer(monkeypatch, seconds=3)
    short = asyncio.create_task(
        urls.sign_many([(_BUCKET, "audio/a.m4a")], allowed=[_BUCKET], timeout_seconds=0.1))
    await asyncio.sleep(0.02)
    long = asyncio.create_task(
        urls.sign_many([(_BUCKET, "audio/b.m4a")], allowed=[_BUCKET], timeout_seconds=0.6))
    begin = time.monotonic()
    assert await short == {} and await long == {}
    release.set()
    assert time.monotonic() - begin < 1.0 and len(started) == 1


def _slow_signer(monkeypatch, seconds, answer=None):
    started: list = []

    def _slow(bucket, paths):
        started.append(list(paths))
        time.sleep(seconds)
        if answer is not None:
            raise answer
        out = {p: f"https://s/{p}?token=t" for p in paths}
        for p, u in out.items():
            urls._cache[(bucket, p)] = (time.time(), u)
        return out

    monkeypatch.setattr(urls, "_sign_batch_sync", _slow)
    return started


@pytest.mark.asyncio
async def test_a_slow_answer_still_reaches_everyone_queued_behind_it(monkeypatch):
    """Storage answers just after the first caller's limit. The ones queued behind it have time
    left; treated as failures, they all went without a URL it was about to bank."""
    started = _slow_signer(monkeypatch, 0.6)
    pair = (_BUCKET, "audio/a.m4a")

    async def ask(delay):
        await asyncio.sleep(delay)
        return await urls.sign_many([pair], allowed=[_BUCKET], timeout_seconds=0.5)

    first, second, third = await asyncio.gather(ask(0), ask(0.25), ask(0.4))
    assert first == {} and set(second) == {pair} and set(third) == {pair}
    assert len(started) == 1, "one mint serves all three"


@pytest.mark.asyncio
async def test_a_caller_that_hangs_up_leaves_its_mint_to_the_queue(monkeypatch):
    started = _slow_signer(monkeypatch, 0.3)
    pair = (_BUCKET, "audio/a.m4a")
    first = asyncio.create_task(urls.sign_many([pair], allowed=[_BUCKET], timeout_seconds=2))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(urls.sign_many([pair], allowed=[_BUCKET], timeout_seconds=2))
    await asyncio.sleep(0.05)
    first.cancel()
    assert set(await second) == {pair} and len(started) == 1
    assert not urls._lock_for(_BUCKET).locked()


@pytest.mark.asyncio
async def test_a_definite_failure_releases_the_queue_at_once(monkeypatch):
    started = _slow_signer(monkeypatch, 0.1, answer=RuntimeError("storage is down"))
    begin = time.monotonic()
    out = await asyncio.gather(*(
        urls.sign_many([(_BUCKET, f"audio/{i}.m4a")], allowed=[_BUCKET], timeout_seconds=2)
        for i in range(5)))
    assert out == [{}] * 5 and time.monotonic() - begin < 0.6 and len(started) == 1


@pytest.mark.asyncio
async def test_the_wait_for_the_lock_counts_against_the_callers_own_limit(monkeypatch):
    """A book's audio URL waits up to 10 s for one bucket; a lesson queued behind it must still
    leave after its own, shorter limit."""
    started, release = _hung_signer(monkeypatch, seconds=3)
    long = asyncio.create_task(
        urls.sign_many([(_BUCKET, "audio/a.m4a")], allowed=[_BUCKET], timeout_seconds=1.5))
    await asyncio.sleep(0.02)
    begin = time.monotonic()
    assert await urls.sign_many([(_BUCKET, "audio/b.m4a")], allowed=[_BUCKET], timeout_seconds=0.1) == {}
    assert time.monotonic() - begin < 0.8
    release.set()
    await long
    assert len(started) == 1 and not urls._lock_for(_BUCKET).locked()


@pytest.mark.asyncio
async def test_the_mint_gets_only_the_time_the_queue_left(monkeypatch):
    def _slow(_bucket, paths):
        time.sleep(0.6 if paths == ["audio/a.m4a"] else 1.6)
        return {p: f"https://s/{p}?token=t" for p in paths}

    monkeypatch.setattr(urls, "_sign_batch_sync", _slow)
    first = asyncio.create_task(
        urls.sign_many([(_BUCKET, "audio/a.m4a")], allowed=[_BUCKET], timeout_seconds=5))
    await asyncio.sleep(0.02)
    begin = time.monotonic()
    assert await urls.sign_many([(_BUCKET, "audio/b.m4a")], allowed=[_BUCKET], timeout_seconds=0.8) == {}
    assert time.monotonic() - begin < 1.1
    assert len(await first) == 1


@pytest.mark.asyncio
async def test_a_retry_after_the_failure_really_signs(monkeypatch):
    """The failure mark is only for callers already queued: AudioManager's refresh after an
    outage arrives later and must reach Storage."""
    started, release = _hung_signer(monkeypatch, seconds=3)
    pair = (_BUCKET, "audio/a.m4a")
    assert await urls.sign_many([pair], allowed=[_BUCKET], timeout_seconds=0.05) == {}
    release.set()
    monkeypatch.setattr(urls, "_sign_batch_sync", lambda b, paths: {p: f"https://s/{p}?token=t" for p in paths})
    assert (await urls.sign_many([pair], allowed=[_BUCKET]))[pair].endswith("token=t")


class _Storage:
    """`storage.from_(bucket).create_signed_urls` answering `rows`, or raising it."""

    def __init__(self, rows):
        self.rows = rows
        self.storage = self

    def from_(self, _bucket):
        return self

    def create_signed_urls(self, paths, *_a, **_k):
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows


def test_only_an_unanswered_batch_marks_the_bucket_failed(monkeypatch):
    """A missing clip is a per-item error row from a Storage that IS answering. Marking the bucket
    for it would leave every queued caller's own clips unsigned."""
    import app.database as database
    for module in (urls, database):
        if hasattr(module, "get_supabase"):
            monkeypatch.setattr(module, "get_supabase", lambda: storage)

    storage = _Storage([{"path": "gone.m4a", "error": "Object not found", "signedURL": None}])
    assert urls._sign_batch_sync(_BUCKET, ["gone.m4a"]) == {}
    assert _BUCKET not in urls._failed_at

    storage = _Storage(RuntimeError("storage is down"))
    assert urls._sign_batch_sync(_BUCKET, ["a.m4a"]) == {}
    assert _BUCKET in urls._failed_at


# ── a signature past its reuse window is still better than a dead URL (2026-12-20) ───────────

_OLD = "https://xyz.supabase.co/storage/v1/object/sign/journey-media/audio/l1c1.m4a?token=old"


def _age_the_memo(seconds: float) -> None:
    urls._cache[("journey-media", "audio/l1c1.m4a")] = (time.time() - seconds, _OLD)


def _first_url(resp: JourneyResponse) -> str:
    return resp.lessons[0].story_content["cards"][0]["audioUrl"]


@pytest.mark.asyncio
@pytest.mark.parametrize("age, expected", [
    (6 * 3600 + 1, _OLD),                 # just past the reuse window
    (21 * 3600, _OLD),
    (22 * 3600 + 1, _JOURNEY_AUDIO),      # too close to its own expiry to hand out
    (25 * 3600, _JOURNEY_AUDIO),          # expired
])
async def test_a_failed_resign_serves_the_older_signature_while_it_is_valid(monkeypatch, age, expected):
    def _boom(bucket, paths):
        raise RuntimeError("storage 503")

    monkeypatch.setattr(urls, "_sign_batch_sync", _boom)
    _age_the_memo(age)
    assert _first_url(await sign_journey(_journey())) == expected


@pytest.mark.asyncio
async def test_an_older_signature_is_still_replaced_whenever_storage_answers(fake_sign):
    """The fallback must not widen reuse: past six hours every request re-mints."""
    _age_the_memo(6 * 3600 + 1)
    assert "token=tok-" in _first_url(await sign_journey(_journey()))
    assert len(fake_sign) == 1


def test_the_fallback_keeps_more_than_the_longest_asset_in_hand():
    longest_asset = 58 * 60 + 22
    assert urls._SIGNED_TTL_SECONDS - urls._FALLBACK_AGE_SECONDS > 1.5 * longest_asset
    assert urls._CACHE_TTL_SECONDS < urls._FALLBACK_AGE_SECONDS < urls._SIGNED_TTL_SECONDS
