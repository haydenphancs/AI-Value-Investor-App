"""Emerging Frontiers detail pages kept hot by the Home warmer (`theme_details`).

WHY THIS EXISTS — production, 2026-12-22. Opening a theme (`GET /home/themes/{slug}`) took
~2 s on the phone: 0.87-1.10 s of server time on EVERY open, because the page lived only in a
10-minute cache that nothing pre-warmed (theme row ~125 ms → theme news cache miss → FMP news
→ two serial `ticker_news_cache` upserts ~370 ms, all awaited by the page). The warmer now
builds every theme's page before anyone taps it, on the cards' cadence.

What is pinned here:

* ``get_theme_detail(force=True)`` skips only the cache READ: it still joins a build in flight,
  a build begun before a review was published is still not cached, and a page built on a
  failed read still lives a minute — but a degraded build never replaces a GOOD page that is
  still servable (the refresh-ahead would otherwise be worse than no warm);
* the section's judgement: a listed theme without a page is due, the OLDEST page drives the
  age, a degraded page is a failed warm (tracked explicitly, not inferred from its stamp),
  pages of themes no longer on the cards never make it due, an empty card list is nothing to
  warm (never a warning every cooldown), and no card list yet means "wait for the themes
  section", never a second card build;
* the pass: every due page forced, at most 4 at a time, one raising page logged with its slug,
  type and message and never stopping the others, a switched-off theme set aside until the
  cards change, and a due section always has at least one page to rebuild;
* the cost of a warm build: the "What changed" names of stocks no longer in the list are asked
  once per review month (a definite miss again after 6 h, a failed read on the next build),
  not on every pass — a delisted removal is off the screener universe, so each ask was an FMP
  profile call (§4).

Hermetic: the per-page build (`_build_theme_detail`) and the card read are fakes (§4 runs the
real build on a fake price source and stubbed reads); no Supabase, no FMP.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import app.services.home_dashboard_service as hds
from app.schemas.home_dashboard import ThemesGroupResponse, TrendingThemeResponse
from app.schemas.themes_detail import ThemeDetailResponse
from app.services.home_dashboard_service import HomeDashboardService

_ET = ZoneInfo("America/New_York")
_LOGGER = "app.services.home_dashboard_service"


def _et(y: int, m: int, d: int, hh: int, mm: int = 0) -> float:
    return datetime(y, m, d, hh, mm, tzinfo=_ET).timestamp()


# Wednesday 2026-09-30, 11:00 ET — the regular session, far from the open's grace.
WED_11 = _et(2026, 9, 30, 11, 0)
TTL = hds._THEME_DETAIL_CACHE_TTL_SECONDS
# Read before the fixture narrows it to this one section / swaps the card read.
_REAL_WARM_SECTIONS = hds.WARM_SECTIONS
_REAL_GET_THEMES = HomeDashboardService.get_themes
AHEAD = hds._THEME_DETAIL_REFRESH_AHEAD_SECONDS


# ── fixtures ────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    for name in (
        "_themes_cache", "_themes_inflight", "_theme_detail_cache", "_theme_detail_inflight",
        "_theme_detail_degraded", "_warm_tasks", "_warm_cooldown_until",
    ):
        monkeypatch.setattr(HomeDashboardService, name, {})
    monkeypatch.setattr(HomeDashboardService, "_theme_detail_warm_gone", (None, frozenset()))
    monkeypatch.setattr(HomeDashboardService, "_themes_generation", 0)
    monkeypatch.setattr(HomeDashboardService, "_themes_hold_until", 0.0)
    # Only this section is warmed here: every other section's real builder reaches FMP.
    monkeypatch.setattr(hds, "WARM_SECTIONS", ("theme_details",))

    async def no_cold_card_build(self_, *, force=False):
        raise AssertionError("the pass read the card list although one was cached")

    monkeypatch.setattr(HomeDashboardService, "get_themes", no_cold_card_build)


class _Clock:
    def __init__(self, now: float):
        self.now = float(now)

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    c = _Clock(WED_11)
    monkeypatch.setattr(hds, "time", SimpleNamespace(time=c.time, monotonic=time.monotonic))
    return c


def _svc() -> HomeDashboardService:
    return HomeDashboardService.__new__(HomeDashboardService)


def _spec(svc=None):
    return (svc or _svc())._warm_spec("theme_details")


def _page(slug: str) -> ThemeDetailResponse:
    return ThemeDetailResponse(slug=slug, title=slug.upper(), accent_hex="22D3EE")


def _cards(*slugs: str, age: float = 0.0) -> ThemesGroupResponse:
    group = ThemesGroupResponse(themes=[
        TrendingThemeResponse(slug=s, title=s.upper(), accent_hex="22D3EE", ticker_count=3)
        for s in slugs
    ])
    HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY] = (hds.time.time() - age, group)
    return group


def _prime(slug: str, age: float, *, degraded: bool = False, now: float | None = None):
    now = hds.time.time() if now is None else now
    entry = (now - age, _page(slug))
    HomeDashboardService._theme_detail_cache[slug] = entry
    if degraded:
        HomeDashboardService._theme_detail_degraded[slug] = entry
    return entry


class _Builds:
    """The per-page build (`_build_theme_detail`), faked: counts, holds, raises, degrades or
    answers "no such active theme" per slug, and tracks how many run at once."""

    def __init__(self, monkeypatch):
        self.calls: list = []
        self.raise_for: dict = {}
        self.degraded_for: set = set()
        self.gone_for: set = set()
        self.gate: asyncio.Event | None = None
        self.active = 0
        self.peak = 0
        fakes = self

        async def build(self_, slug, *, flags=None):
            fakes.calls.append(slug)
            fakes.active += 1
            fakes.peak = max(fakes.peak, fakes.active)
            try:
                if fakes.gate is not None:
                    await fakes.gate.wait()
                else:
                    await asyncio.sleep(0)
                if slug in fakes.raise_for:
                    raise fakes.raise_for[slug]
                if slug in fakes.gone_for:
                    return None
                if slug in fakes.degraded_for and flags is not None:
                    flags["degraded"] = True
                return _page(slug)
            finally:
                fakes.active -= 1

        monkeypatch.setattr(HomeDashboardService, "_build_theme_detail", build)


async def _settle(n: int = 10) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


async def _drain() -> None:
    tasks = [t for t in HomeDashboardService._warm_tasks.values() if not t.done()]
    if tasks:
        await asyncio.wait(tasks, timeout=2.0)
    await _settle(3)


def _warnings(caplog) -> list:
    return [r for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.WARNING]


# ═══ 1. get_theme_detail(force=True) ═════════════════════════════════════════════
# (Forcing a FRESH page and sharing one build with a concurrent read are also pinned for
# every section by test_home_dashboard_warmer.py's `_FORCE_SECTIONS`, as "theme_detail".)


@pytest.mark.asyncio
async def test_force_skips_the_cache_read_and_a_plain_read_does_not(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    svc = _svc()
    fresh = _prime("a", 10)
    assert await svc.get_theme_detail("a") is fresh[1]
    assert builds.calls == []
    rebuilt = await svc.get_theme_detail("a", force=True)
    assert builds.calls == ["a"] and rebuilt is not fresh[1]
    assert HomeDashboardService._theme_detail_cache["a"][1] is rebuilt
    assert HomeDashboardService._theme_detail_cache["a"][0] == clock.now


@pytest.mark.asyncio
async def test_a_forced_build_joins_a_request_build_in_flight(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    builds.gate = asyncio.Event()
    svc = _svc()
    request = asyncio.create_task(svc.get_theme_detail("a"))
    await _settle()
    forced = asyncio.create_task(svc.get_theme_detail("a", force=True))
    await _settle()
    builds.gate.set()
    a, b = await asyncio.wait_for(asyncio.gather(request, forced), 2.0)
    assert builds.calls == ["a"], "force started a second build beside the request's"
    assert a is b


@pytest.mark.asyncio
async def test_a_forced_build_begun_before_a_publish_is_not_cached(clock, monkeypatch):
    """A monthly review published mid-build: the build read the OLD list, so it answers its
    own caller but never writes the cache (forced or not)."""
    builds = _Builds(monkeypatch)
    builds.gate = asyncio.Event()
    svc = _svc()
    task = asyncio.create_task(svc.get_theme_detail("a", force=True))
    await _settle()
    # What `refresh_theme_caches` does first, before any await.
    HomeDashboardService._themes_generation += 1
    HomeDashboardService._theme_detail_inflight.clear()
    HomeDashboardService._theme_detail_cache.clear()
    builds.gate.set()
    page = await asyncio.wait_for(task, 2.0)
    assert page is not None and page.slug == "a"
    assert "a" not in HomeDashboardService._theme_detail_cache
    assert "a" not in HomeDashboardService._theme_detail_degraded
    assert not HomeDashboardService._theme_detail_inflight


@pytest.mark.asyncio
async def test_a_degraded_build_never_replaces_a_still_good_page(clock, monkeypatch, caplog):
    """The warm rebuilds at 480 s while the page is good until 600 s: a build that missed its
    news or prices must not swap a full page for a broken one. The good page stays, it is
    what the caller gets, and nothing is recorded as degraded."""
    builds = _Builds(monkeypatch)
    builds.degraded_for = {"a"}
    svc = _svc()
    good = _prime("a", AHEAD + 5)
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    assert await svc.get_theme_detail("a", force=True) is good[1]
    assert builds.calls == ["a"]
    assert HomeDashboardService._theme_detail_cache["a"] is good
    assert "a" not in HomeDashboardService._theme_detail_degraded
    assert "keeping the good page" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["expired", "degraded", "another session"])
async def test_a_degraded_build_replaces_a_page_that_is_not_good_any_more(why, clock, monkeypatch):
    """Past its TTL, itself degraded, or built for another trading session: the old page is
    no better, so the degraded build is written — for a minute only — and recorded."""
    builds = _Builds(monkeypatch)
    builds.degraded_for = {"a"}
    svc = _svc()
    if why == "expired":
        old = _prime("a", TTL + 1)
    elif why == "degraded":
        old = _prime("a", 30, degraded=True)
    else:
        old = _prime("a", 300)
        real = hds._same_numbers_session
        monkeypatch.setattr(
            hds, "_same_numbers_session",
            lambda stamp, now: False if stamp == old[0] else real(stamp, now),
        )
    page = await svc.get_theme_detail("a", force=True)
    entry = HomeDashboardService._theme_detail_cache["a"]
    assert entry is not old and entry[1] is page
    assert TTL - (clock.now - entry[0]) == hds._THEME_DETAIL_DEGRADED_TTL_SECONDS
    assert HomeDashboardService._theme_detail_degraded["a"] is entry
    assert svc._theme_detail_is_degraded("a")


@pytest.mark.asyncio
async def test_a_good_build_clears_the_degraded_mark(clock, monkeypatch):
    _Builds(monkeypatch)
    svc = _svc()
    _prime("a", 30, degraded=True)
    assert svc._theme_detail_is_degraded("a")
    await svc.get_theme_detail("a", force=True)
    assert not svc._theme_detail_is_degraded("a")
    assert "a" not in HomeDashboardService._theme_detail_degraded
    assert HomeDashboardService._theme_detail_cache["a"][0] == clock.now


def test_the_degraded_mark_follows_the_entry_not_the_slug(clock):
    """The mark holds the exact entry that was written: any other entry under that slug (a
    later write, a re-prime, a cleared cache) is not degraded."""
    svc = _svc()
    _prime("a", 30, degraded=True)
    assert svc._theme_detail_is_degraded("a")
    _prime("a", 30)                       # a new entry, the stale mark left behind
    assert not svc._theme_detail_is_degraded("a")
    HomeDashboardService._theme_detail_cache.clear()
    assert not svc._theme_detail_is_degraded("a")


@pytest.mark.asyncio
async def test_a_request_still_reads_a_degraded_page_for_its_minute(clock, monkeypatch):
    """The request path is unchanged: a degraded page is served (no rebuild) while it lives."""
    builds = _Builds(monkeypatch)
    entry = _prime("a", 0, degraded=True)
    HomeDashboardService._theme_detail_cache["a"] = (
        clock.now - (TTL - hds._THEME_DETAIL_DEGRADED_TTL_SECONDS), entry[1])
    assert await _svc().get_theme_detail("a") is entry[1]
    assert builds.calls == []


# ═══ 2. the section's judgement ══════════════════════════════════════════════════


def test_the_section_keeps_the_cards_cadence_and_its_ordering(monkeypatch):
    spec = _spec()
    assert spec.ttl_seconds == TTL == 600
    assert spec.refresh_ahead_seconds == AHEAD == 480
    assert spec.session_bound is True
    assert spec.cooldown_seconds == hds._THEME_DETAIL_DEGRADED_TTL_SECONDS == 60
    assert spec.closed_window is None and spec.not_before is None
    tick = max(1.0, float(hds.settings.HOME_WARM_TICK_SECONDS))
    assert AHEAD + tick + spec.build_budget_seconds < TTL
    # The grouping slack stays inside the refresh-ahead (a page is never taken along early
    # enough to be rebuilt twice a TTL for nothing).
    assert 0 < hds._THEME_DETAIL_WARM_GROUP_SECONDS < AHEAD
    # The budget covers today's themes: the card guard + ceil(N / 4) rounds of ~6 s.
    rounds = -(-8 // hds._THEME_DETAIL_WARM_CONCURRENCY)
    assert spec.build_budget_seconds >= hds._THEMES_BUILD_TIMEOUT_SECONDS + rounds * 6
    assert _svc().warm_ordering_violations() == []
    monkeypatch.setattr(hds, "WARM_SECTIONS", _REAL_WARM_SECTIONS)
    assert _svc().warm_ordering_violations() == []
    # Not vacuous: a 60 s tick breaks it (480 + 60 + 60 = 600).
    assert any(v.startswith("theme_details") for v in _svc().warm_ordering_violations(60))


def test_the_real_section_list_warms_details_right_after_the_cards():
    sections = _REAL_WARM_SECTIONS
    assert sections.index("theme_details") == sections.index("themes") + 1


def test_no_card_list_yet_is_due_but_waits_for_the_themes_section(clock):
    spec = _spec()
    assert spec.enabled(), "a cold process must warm the pages (the boot warm)"
    assert spec.stamp() is None
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == "missing"
    assert spec.busy(), "no card list: the themes section owns that build and its retries"


@pytest.mark.asyncio
async def test_no_tick_kicks_a_pass_before_the_cards_exist(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    svc = _svc()
    for i in range(10):
        assert svc.refresh_due_sections(now=clock.now + i * 60) == []
    assert builds.calls == [] and not _warnings(caplog)
    _cards("a")
    try:
        assert svc.refresh_due_sections() == ["theme_details"]
        await _drain()
        assert builds.calls == ["a"]
        assert HomeDashboardService._warm_tasks == {}
        assert HomeDashboardService._warm_cooldown_until == {}
    finally:
        await _drain()


def test_a_listed_theme_without_a_page_makes_the_section_due(clock):
    _cards("a", "b")
    _prime("a", 10)
    spec = _spec()
    assert spec.stamp() is None
    assert not spec.busy()
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == "missing"


def test_the_oldest_page_drives_the_age(clock):
    _cards("a", "b", "c")
    _prime("a", 10)
    _prime("b", AHEAD - 1)
    _prime("c", 200)
    spec = _spec()
    assert spec.stamp() == clock.now - (AHEAD - 1)
    assert HomeDashboardService._warm_due_reason(spec, clock.now) is None
    _prime("b", AHEAD)
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == f"{AHEAD}s old"


def test_a_degraded_page_is_due_only_after_the_cooldown(clock):
    _cards("a", "b")
    _prime("a", 10)
    _prime("b", 5, degraded=True)
    spec = _spec()
    assert spec.degraded()
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == "degraded"
    HomeDashboardService._warm_cooldown_until["theme_details"] = clock.now + 30
    assert HomeDashboardService._warm_due_reason(spec, clock.now) is None
    assert HomeDashboardService._warm_due_reason(spec, clock.now + 31) == "degraded"


def test_pages_of_themes_no_longer_on_the_cards_never_make_it_due(clock):
    """The monthly rotation switched `z` off: its old page (ancient, degraded) is not the
    warm's concern and must not keep the section due."""
    _cards("a")
    _prime("a", 10)
    _prime("z", 10 * TTL, degraded=True)
    spec = _spec()
    assert spec.stamp() == clock.now - 10
    assert not spec.degraded()
    assert HomeDashboardService._warm_due_reason(spec, clock.now) is None


def test_a_page_built_before_the_open_is_due_after_it():
    """Session-bound like the cards: built at 09:28 (yesterday's move), read at 09:33 — young
    by age, but a different session once the open's grace has passed."""
    built = _et(2026, 9, 30, 9, 28)
    now = _et(2026, 9, 30, 9, 30) + hds._SESSION_GRACE_SECONDS + 30
    assert now - built < AHEAD - hds._THEME_DETAIL_WARM_GROUP_SECONDS
    _cards("a")
    _prime("a", now - built, now=now)
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    assert HomeDashboardService._warm_due_reason(spec, now) == "a new trading session"
    assert svc._theme_detail_warm_reason("a", now) == "a new trading session"


def test_a_page_a_request_is_building_makes_the_section_busy(clock):
    _cards("a", "b")
    _prime("a", 10)
    spec = _spec()
    assert not spec.busy()
    HomeDashboardService._theme_detail_inflight["b"] = object()
    assert spec.busy()
    HomeDashboardService._theme_detail_inflight.clear()
    HomeDashboardService._theme_detail_inflight["z"] = object()     # not on the cards
    assert not spec.busy()


@pytest.mark.asyncio
async def test_an_empty_card_list_is_nothing_to_warm_and_never_a_warning(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    _cards()
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    assert not spec.enabled()
    for i in range(30):                    # half an hour of ticks, cooldowns long gone
        assert svc.refresh_due_sections(now=clock.now + i * 60) == []
    assert builds.calls == [] and not _warnings(caplog)


@pytest.mark.asyncio
async def test_a_boot_warm_that_finds_no_theme_is_a_quiet_success(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    reads = []

    async def get_themes(self_, *, force=False):
        reads.append(force)
        group = ThemesGroupResponse()
        HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY] = (hds.time.time(), group)
        return group

    monkeypatch.setattr(HomeDashboardService, "get_themes", get_themes)
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    svc = _svc()
    outcome = await svc.warm_all()
    assert outcome == {"theme_details": True}
    assert reads == [False] and builds.calls == []
    assert not _warnings(caplog)
    assert "theme_details" not in HomeDashboardService._warm_cooldown_until


@pytest.mark.parametrize("seed", range(5))
def test_a_due_section_always_has_a_page_to_rebuild(seed):
    """`_warm_one` calls a pass that rebuilds nothing a failure ("not replaced"), so every
    reason that makes the SECTION due must make at least one PAGE due. Random states: pages
    missing, degraded, young, old, in the future, or from another session, at any hour."""
    rng = random.Random(seed)
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    week = _et(2026, 9, 28, 0, 0)
    checked = 0
    for _ in range(400):
        HomeDashboardService._theme_detail_cache.clear()
        HomeDashboardService._theme_detail_degraded.clear()
        now = week + rng.uniform(0, 7 * 86400)
        slugs = [f"t{i}" for i in range(rng.randint(1, 5))]
        group = ThemesGroupResponse(themes=[
            TrendingThemeResponse(slug=s, title=s, accent_hex="22D3EE", ticker_count=1)
            for s in slugs])
        HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY] = (now, group)
        for s in slugs:
            kind = rng.random()
            if kind < 0.1:
                continue                                   # missing
            age = rng.choice([
                rng.uniform(-60, 0), rng.uniform(0, 400), rng.uniform(400, 700),
                rng.uniform(700, 40_000),
            ])
            _prime(s, age, degraded=rng.random() < 0.15, now=now)
        if HomeDashboardService._warm_due_reason(spec, now) is not None:
            checked += 1
            reasons = [svc._theme_detail_warm_reason(s, now) for s in slugs]
            assert any(r is not None for r in reasons), (now, reasons)
    assert checked > 100, "the property went vacuous"


# ═══ 3. the pass ═════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_a_pass_builds_every_listed_page_and_is_a_good_warm(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    _cards("a", "b", "c")
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    assert await svc._warm_one(spec, "missing") is True
    assert sorted(builds.calls) == ["a", "b", "c"]
    assert set(HomeDashboardService._theme_detail_cache) == {"a", "b", "c"}
    assert spec.stamp() == clock.now and not spec.degraded()
    assert HomeDashboardService._warm_due_reason(spec, clock.now) is None
    assert "theme_details" not in HomeDashboardService._warm_cooldown_until
    assert not _warnings(caplog)


@pytest.mark.asyncio
async def test_at_most_four_pages_are_built_at_once(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    builds.gate = asyncio.Event()
    slugs = [f"t{i}" for i in range(10)]
    _cards(*slugs)
    svc = _svc()
    task = asyncio.create_task(svc._warm_theme_details())
    await _settle(20)
    assert builds.active == builds.peak == hds._THEME_DETAIL_WARM_CONCURRENCY == 4
    builds.gate.set()
    outcome = await asyncio.wait_for(task, 2.0)
    assert builds.peak == 4
    assert outcome == {s: "ok" for s in slugs}
    assert sorted(builds.calls) == sorted(slugs)


@pytest.mark.asyncio
async def test_one_page_raising_never_stops_the_others(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    builds.raise_for = {"b": RuntimeError("supabase down"), "c": OSError("reset by peer")}
    _cards("a", "b", "c", "d")
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    assert await svc._warm_one(spec, "missing") is False
    assert set(HomeDashboardService._theme_detail_cache) == {"a", "d"}
    assert "theme detail b not rebuilt: RuntimeError: supabase down" in caplog.text
    assert "theme detail c not rebuilt: OSError: reset by peer" in caplog.text
    assert "theme_details rebuild failed: nothing was cached" in caplog.text
    # One stack per pass, not one per page (a Supabase outage fails every page alike).
    page_lines = [r for r in _warnings(caplog) if "not rebuilt" in r.getMessage()]
    assert [r.exc_info is not None for r in page_lines] == [True, False]
    cooldown = HomeDashboardService._warm_cooldown_until["theme_details"]
    assert cooldown - clock.now == hds._THEME_DETAIL_DEGRADED_TTL_SECONDS
    # Once they recover, the next pass rebuilds only the two that failed.
    builds.raise_for.clear()
    builds.calls.clear()
    clock.now = cooldown + 1
    assert await svc._warm_one(spec, "missing") is True
    assert sorted(builds.calls) == ["b", "c"]


@pytest.mark.asyncio
async def test_a_degraded_page_is_a_failed_warm_and_only_it_is_retried(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    builds.degraded_for = {"b"}
    _cards("a", "b", "c")
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    caplog.set_level(logging.INFO, logger=_LOGGER)
    assert await svc._warm_one(spec, "missing") is False
    assert "theme_details rebuild failed: the new entry is degraded" in caplog.text
    assert spec.degraded() and svc._theme_detail_is_degraded("b")
    cooldown = HomeDashboardService._warm_cooldown_until["theme_details"]
    assert HomeDashboardService._warm_due_reason(spec, clock.now + 1) is None
    clock.now = cooldown + 1
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == "degraded"
    builds.degraded_for.clear()
    builds.calls.clear()
    assert await svc._warm_one(spec, "degraded") is True
    assert builds.calls == ["b"], "the good pages were rebuilt for one degraded page"
    assert not spec.degraded()
    assert "theme_details" not in HomeDashboardService._warm_cooldown_until
    assert "theme_details recovered (degraded)" in caplog.text


@pytest.mark.asyncio
async def test_a_kept_good_page_is_judged_a_failed_warm(clock, monkeypatch, caplog):
    """Refresh-ahead meets an outage: the good page stays, and the warmer — finding its
    entry unchanged — backs off and tries again, instead of calling it fresh."""
    builds = _Builds(monkeypatch)
    builds.degraded_for = {"a"}
    _cards("a")
    good = _prime("a", AHEAD + 1)
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    outcome = await svc._warm_theme_details()
    assert outcome == {"a": "unchanged"}
    assert HomeDashboardService._theme_detail_cache["a"] is good
    assert await svc._warm_one(spec, f"{AHEAD + 1}s old") is False
    assert "the cached entry was not replaced" in caplog.text
    assert "theme_details" in HomeDashboardService._warm_cooldown_until


@pytest.mark.asyncio
async def test_a_pass_rebuilds_only_the_pages_that_need_it_and_keeps_them_in_step(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    _cards("a", "b", "c", "d")
    group_slack = hds._THEME_DETAIL_WARM_GROUP_SECONDS
    _prime("a", AHEAD - group_slack + 10)   # close enough: taken along, stays in step
    _prime("b", AHEAD + 5)                  # due
    _prime("c", 100)                        # young: left alone
    _prime("d", 5, degraded=True)           # degraded: rebuilt
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    assert HomeDashboardService._warm_due_reason(spec, clock.now) is not None
    outcome = await svc._warm_theme_details()
    assert sorted(builds.calls) == ["a", "b", "d"]
    assert outcome == {"a": "ok", "b": "ok", "d": "ok"}


@pytest.mark.asyncio
async def test_a_cold_pass_reads_the_card_list_once_and_a_cached_one_never(clock, monkeypatch):
    """Only with no card list cached (the boot warm) is it read — through `get_themes()`,
    unforced, so it joins the themes section's build. A cached list, even an expired one, is
    used as is: the themes section owns that rebuild and its retries."""
    builds = _Builds(monkeypatch)
    reads = []

    async def get_themes(self_, *, force=False):
        reads.append(force)
        return _cards("a", "b")

    monkeypatch.setattr(HomeDashboardService, "get_themes", get_themes)
    svc = _svc()
    await svc._warm_theme_details()
    assert reads == [False] and sorted(builds.calls) == ["a", "b"]
    _cards("a", "b", age=TTL + 100)        # expired card list
    HomeDashboardService._theme_detail_cache.clear()
    builds.calls.clear()
    await svc._warm_theme_details()
    assert reads == [False], "the pass re-read a cached card list"
    assert sorted(builds.calls) == ["a", "b"]


@pytest.mark.asyncio
async def test_the_boot_warm_builds_the_cards_once_and_every_page(clock, monkeypatch, caplog):
    """`warm_all` at boot runs the themes section and this one side by side. With the REAL
    `get_themes`, the detail pass's cold card read JOINS the themes section's build (one
    `trending_themes` scan, not two), then builds every page: the first tap is a hit."""
    builds = _Builds(monkeypatch)
    card_builds = []

    async def build_themes(self_):
        card_builds.append(1)
        await asyncio.sleep(0.01)
        return ThemesGroupResponse(themes=[
            TrendingThemeResponse(slug=s, title=s.upper(), accent_hex="22D3EE", ticker_count=3)
            for s in ("a", "b", "c")
        ])

    monkeypatch.setattr(HomeDashboardService, "get_themes", _REAL_GET_THEMES)
    monkeypatch.setattr(HomeDashboardService, "_build_themes", build_themes)
    monkeypatch.setattr(hds, "WARM_SECTIONS", ("themes", "theme_details"))
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    outcome = await _svc().warm_all()
    assert outcome == {"themes": True, "theme_details": True}
    assert card_builds == [1], "the detail pass started a second card build"
    assert sorted(builds.calls) == ["a", "b", "c"]
    assert set(HomeDashboardService._theme_detail_cache) == {"a", "b", "c"}
    assert not HomeDashboardService._theme_detail_inflight
    assert not _warnings(caplog)


@pytest.mark.asyncio
async def test_a_pass_with_no_card_list_after_the_read_is_a_failed_warm(clock, monkeypatch, caplog):
    """The card build failed (nothing cached): no slugs, nothing built, judged a failure."""
    builds = _Builds(monkeypatch)

    async def get_themes(self_, *, force=False):
        return ThemesGroupResponse()       # a failed build: returned, NOT cached

    monkeypatch.setattr(HomeDashboardService, "get_themes", get_themes)
    svc = _svc()
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    assert await svc._warm_one(svc._warm_spec("theme_details"), "boot warm") is False
    assert builds.calls == []
    assert "theme_details rebuild failed: nothing was cached" in caplog.text


@pytest.mark.asyncio
async def test_a_theme_switched_off_is_set_aside_until_the_cards_change(clock, monkeypatch, caplog):
    """Studio sets `b` inactive: the cards still list it until their next build, but its
    detail read answers "no such active theme". The section must not stay due (and warn
    every minute) for that; once the card group changes, `b` is looked at again."""
    builds = _Builds(monkeypatch)
    builds.gone_for = {"b"}
    group = _cards("a", "b")
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    caplog.set_level(logging.INFO, logger=_LOGGER)
    assert await svc._warm_one(spec, "missing") is True
    assert HomeDashboardService._theme_detail_warm_gone == (group, frozenset({"b"}))
    assert "b are on the cards but no longer active" in caplog.text
    assert not [r for r in _warnings(caplog)]
    assert svc._theme_detail_warm_slugs() == ["a"]
    assert HomeDashboardService._warm_due_reason(spec, clock.now) is None
    # The same card group again: still set aside, never rebuilt on a tick.
    builds.calls.clear()
    assert svc.refresh_due_sections(now=clock.now + 60) == []
    # A new card group listing `b` (re-activated): due again, and built.
    builds.gone_for.clear()
    _cards("a", "b")
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == "missing"
    assert await svc._warm_one(spec, "missing") is True
    assert builds.calls == ["b"]


@pytest.mark.asyncio
async def test_every_listed_theme_switched_off_disables_the_section(clock, monkeypatch, caplog):
    builds = _Builds(monkeypatch)
    builds.gone_for = {"a", "b"}
    _cards("a", "b")
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    assert await svc._warm_one(spec, "missing") is True
    assert not spec.enabled()
    assert not _warnings(caplog)


@pytest.mark.asyncio
async def test_a_publish_mid_pass_caches_nothing_and_the_section_recovers(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    builds.gate = asyncio.Event()
    _cards("a", "b")
    svc = _svc()
    spec = svc._warm_spec("theme_details")
    task = asyncio.create_task(svc._warm_one(spec, "missing"))
    await _settle()
    HomeDashboardService._themes_generation += 1
    HomeDashboardService._theme_detail_inflight.clear()
    HomeDashboardService._theme_detail_cache.clear()
    builds.gate.set()
    assert await asyncio.wait_for(task, 2.0) is False
    assert HomeDashboardService._theme_detail_cache == {}
    builds.gate = None
    clock.now = HomeDashboardService._warm_cooldown_until["theme_details"] + 1
    assert HomeDashboardService._warm_due_reason(spec, clock.now) == "missing"
    assert await svc._warm_one(spec, "missing") is True
    assert set(HomeDashboardService._theme_detail_cache) == {"a", "b"}


@pytest.mark.asyncio
async def test_the_warmer_tick_kicks_one_pass_and_never_two(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    builds.gate = asyncio.Event()
    _cards("a", "b")
    svc = _svc()
    try:
        assert svc.refresh_due_sections() == ["theme_details"]
        await _settle()
        # Still running (and its pages in flight): the next tick starts nothing.
        assert svc.refresh_due_sections(now=clock.now + 10) == []
        builds.gate.set()
        await _drain()
        assert sorted(builds.calls) == ["a", "b"]
        assert HomeDashboardService._warm_tasks == {}
    finally:
        builds.gate.set()
        await _drain()


@pytest.mark.asyncio
async def test_shutdown_cancels_a_pass_without_stranding_a_joined_request(clock, monkeypatch):
    builds = _Builds(monkeypatch)
    builds.gate = asyncio.Event()
    _cards("a")
    svc = _svc()
    try:
        assert svc.refresh_due_sections() == ["theme_details"]
        await _settle()
        assert "a" in HomeDashboardService._theme_detail_inflight
        joiner = asyncio.create_task(svc.get_theme_detail("a"))      # a tap, parked on it
        await _settle()
        await HomeDashboardService.shutdown_warm_tasks(timeout=1.0)
        assert HomeDashboardService._warm_tasks == {}
        assert HomeDashboardService._theme_detail_inflight == {}
        done, _ = await asyncio.wait({joiner}, timeout=1.0)
        assert joiner in done, "a request joined to the cancelled pass was left hanging"
    finally:
        builds.gate.set()
        await _drain()


# ═══ 4. the removed stocks' names cost one lookup per review month, not one per pass ═══
# (review finding 2026-12-22: every detail build — the warm's every ~8 min included — asked
# FMP for each removed stock's name, and a delisted removal is never on the screener universe,
# so each ask was a profile call, all month long.)

from app.services.theme_rotation.read_model import LatestReview, build_review  # noqa: E402

_REVIEW_MONTH = "2026-10-01"
_ROW = {"slug": "chips", "title": "Chips", "subtitle": "", "image_url": None,
        "accent_hex": "22D3EE", "tickers": ["NVDA", "AMD"], "tickers_as_of": _REVIEW_MONTH}


def _quote(sym: str, name: str) -> dict:
    return {"symbol": sym, "name": name, "price": 100.0, "changesPercentage": 1.0,
            "marketCap": 1e11}


class _Prices:
    """`price_source(svc)`: canned quotes, symbols whose feed 'failed', every ask recorded."""

    def __init__(self, quotes: dict, *, failed: frozenset = frozenset(), raises: bool = False):
        self.quotes, self.failed, self.raises = dict(quotes), set(failed), raises
        self.asks: list = []
        self.gate: asyncio.Event | None = None

    async def get_quotes_checked(self, symbols):
        self.asks.append(sorted(symbols))
        if self.gate is not None:
            await self.gate.wait()
        if self.raises:
            raise RuntimeError("price service exploded")
        found = {s: self.quotes[s] for s in symbols if s in self.quotes and s not in self.failed}
        return found, frozenset(s for s in symbols if s in self.failed)


def _review_of(*removed: str, month: str = _REVIEW_MONTH) -> LatestReview:
    rows = [{"slug": "chips", "ticker": t, "action": "kept", "score_parts": {}}
            for t in ("NVDA", "AMD")]
    rows += [{"slug": "chips", "ticker": t, "action": "removed", "reason_text": "Removed: x",
              "score_parts": {}} for t in removed]
    return build_review(month, rows)


def _named_svc(monkeypatch, prices: _Prices, review: LatestReview) -> HomeDashboardService:
    async def _review():
        return review

    async def _insights(slugs):
        return {}

    async def _news(slug, tickers):
        return []

    monkeypatch.setattr(hds, "_latest_theme_review", _review)
    monkeypatch.setattr(hds, "_latest_theme_insights", _insights)
    monkeypatch.setattr(hds, "_theme_news", _news)
    svc = _svc()
    svc.price = prices
    svc._read_theme_row = lambda slug: dict(_ROW)          # type: ignore[assignment]
    return svc


def _name_asks(prices: _Prices) -> list:
    """The asks beyond the members' own quote read (always ["AMD", "NVDA"])."""
    return [a for a in prices.asks if a != ["AMD", "NVDA"]]


@pytest.mark.asyncio
async def test_a_removed_stocks_name_is_asked_once_per_review_month(clock, monkeypatch):
    """GFS resolves (kept for the month); ACME is delisted, so it has no quote at all: a
    definite miss, asked again only after `_REVIEW_NAME_MISS_TTL_SECONDS`. Many warm passes
    later neither has been asked again — before, both were asked on EVERY build."""
    prices = _Prices({"NVDA": _quote("NVDA", "NVIDIA"), "AMD": _quote("AMD", "AMD Inc"),
                      "GFS": _quote("GFS", "GlobalFoundries")})
    svc = _named_svc(monkeypatch, prices, _review_of("GFS", "ACME"))

    first = await svc._build_theme_detail("chips")
    assert _name_asks(prices) == [["ACME", "GFS"]]
    assert {c.ticker: c.company_name for c in first.changes} == {
        "ACME": "", "GFS": "GlobalFoundries"}

    for _ in range(20):                                    # ~2.5 h of passes, 8 min apart
        clock.now += hds._THEME_DETAIL_REFRESH_AHEAD_SECONDS
        page = await svc._build_theme_detail("chips")
        assert {c.ticker: c.company_name for c in page.changes} == {
            "ACME": "", "GFS": "GlobalFoundries"}
    assert _name_asks(prices) == [["ACME", "GFS"]], "a removed stock's name was re-asked"
    assert prices.asks.count(["AMD", "NVDA"]) == 21        # the members' prices: every build

    clock.now = WED_11 + hds._REVIEW_NAME_MISS_TTL_SECONDS + 1
    await svc._build_theme_detail("chips")
    assert _name_asks(prices) == [["ACME", "GFS"], ["ACME"]], (
        "the miss must expire, and the resolved name must NOT")


@pytest.mark.asyncio
@pytest.mark.parametrize("prices", [
    _Prices({"GFS": _quote("GFS", "GlobalFoundries")}, failed=frozenset({"GFS"})),
    _Prices({"GFS": _quote("GFS", "GlobalFoundries")}, raises=True),
], ids=["feed-failed", "raised"])
async def test_a_failed_name_read_is_never_kept(clock, monkeypatch, prices):
    """An outage is not "this stock has no name": the next build asks again, and the first
    answer that resolves is what the page shows from then on."""
    svc = _svc()
    svc.price = prices
    assert await svc._company_names(["GFS"], run_month=_REVIEW_MONTH) == {}
    assert svc._review_names is None or "GFS" not in svc._review_names[1]
    prices.failed, prices.raises = set(), False
    assert await svc._company_names(["GFS"], run_month=_REVIEW_MONTH) == {"GFS": "GlobalFoundries"}
    assert await svc._company_names(["GFS"], run_month=_REVIEW_MONTH) == {"GFS": "GlobalFoundries"}
    assert prices.asks == [["GFS"], ["GFS"]]


@pytest.mark.asyncio
async def test_a_new_review_month_and_a_publish_both_start_the_names_afresh(clock, monkeypatch):
    prices = _Prices({"GFS": _quote("GFS", "GlobalFoundries")})
    svc = _svc()
    svc.price = prices
    await svc._company_names(["GFS"], run_month="2026-10-01")
    await svc._company_names(["GFS"], run_month="2026-10-01")
    assert prices.asks == [["GFS"]]
    await svc._company_names(["GFS"], run_month="2026-11-01")   # next month's review
    assert prices.asks == [["GFS"], ["GFS"]]
    assert svc._review_names[0] == "2026-11-01" and set(svc._review_names[1]) == {"GFS"}

    async def no_cards(self_):
        return ThemesGroupResponse(themes=[])

    monkeypatch.setattr(hds, "get_home_dashboard_service", lambda: svc)
    monkeypatch.setattr(HomeDashboardService, "_build_themes", no_cards)
    await hds.refresh_theme_caches()
    assert svc._review_names is None
    await svc._company_names(["GFS"], run_month="2026-11-01")
    assert len(prices.asks) == 3


@pytest.mark.asyncio
async def test_two_builds_storing_names_at_once_keep_both(clock):
    """The memo is re-read after the await: two pages naming different removals in the same
    pass (4 build at once) must not overwrite each other's names."""
    prices = _Prices({"GFS": _quote("GFS", "GlobalFoundries"), "INTC": _quote("INTC", "Intel")})
    prices.gate = asyncio.Event()
    svc = _svc()
    svc.price = prices
    a = asyncio.create_task(svc._company_names(["GFS"], run_month=_REVIEW_MONTH))
    b = asyncio.create_task(svc._company_names(["INTC"], run_month=_REVIEW_MONTH))
    await _settle()
    prices.gate.set()
    assert await asyncio.wait_for(asyncio.gather(a, b), 2.0) == [
        {"GFS": "GlobalFoundries"}, {"INTC": "Intel"}]
    prices.gate = None
    assert await svc._company_names(["GFS", "INTC"], run_month=_REVIEW_MONTH) == {
        "GFS": "GlobalFoundries", "INTC": "Intel"}
    assert sorted(map(tuple, prices.asks)) == [("GFS",), ("INTC",)]


@pytest.mark.asyncio
async def test_a_dotted_class_share_is_kept_under_its_canonical_symbol(clock):
    prices = _Prices({"HEI-A": _quote("HEI.A", "HEICO Corporation")})
    svc = _svc()
    svc.price = prices
    for _ in range(2):
        assert await svc._company_names(["HEI.A"], run_month=_REVIEW_MONTH) == {
            "HEI-A": "HEICO Corporation"}
    assert prices.asks == [["HEI-A"]]
