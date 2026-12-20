"""Emerging Frontiers cards + detail: outages, mixed trading sessions, and refresh races.

Deep check 2026-12-20. Each test is a state that shipped a wrong page: a seconds-long price
outage that blanked every card for ten minutes, yesterday's jump averaged into today's %, a
hung news call that turned the whole screen into an error, an old build written back over a
freshly published list, and a "Latest news" section emptied by law-firm alerts.

No network, no Supabase: rows and quotes are injected.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import pytest

import app.services.home_dashboard_service as hds
from app.schemas.themes_detail import ThemeNewsItemResponse
from app.services.home_dashboard_service import HomeDashboardService, _theme_tickers
from app.services.theme_detail_redaction import redact_theme_detail
from app.services.theme_rotation.read_model import LatestReview

_ET = ZoneInfo("America/New_York")
_REAL_THEME_INSIGHTS = hds._latest_theme_insights
SLUG = "the-new-oil"


def _et(*parts: int) -> float:
    return datetime(*parts, tzinfo=_ET).timestamp()


NOON = _et(2026, 12, 17, 12, 0)          # a Thursday


class _Clock:
    """Stands in for the module's `time`: only `time.time()` is read there."""

    def __init__(self, now: float):
        self.now = now

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now


class _Prices:
    def __init__(self, quotes: Dict[str, Dict[str, Any]], failed=()):
        self.quotes, self.failed, self.calls = quotes, frozenset(failed), 0

    async def get_quotes_list(self, symbols):
        self.calls += 1
        return [self.quotes[s] for s in symbols if s in self.quotes]

    async def get_quotes_checked(self, symbols):
        self.calls += 1
        got = {s: self.quotes[s] for s in symbols if s in self.quotes}
        return got, frozenset(s for s in symbols if s in self.failed and s not in got)


def _q(sym: str, pct: Any, day: Any = "2026-12-17", cap: float = 1e10) -> Dict[str, Any]:
    q = {"symbol": sym, "name": f"{sym} Corp", "price": 10.0, "changesPercentage": pct,
         "marketCap": cap}
    if day is not None:
        q["changeSession"] = day
    return q


GOOD = {s: _q(s, 2.0) for s in ("AAA", "BBB", "CCC")}


def _row(tickers: Any = ("AAA", "BBB", "CCC"), slug: str = SLUG) -> Dict[str, Any]:
    return {"slug": slug, "title": "The New Oil", "accent_hex": "FB923C",
            "tickers": list(tickers) if isinstance(tickers, tuple) else tickers}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    def clear():
        for cache in (HomeDashboardService._themes_cache, HomeDashboardService._themes_inflight,
                      HomeDashboardService._theme_detail_cache,
                      HomeDashboardService._theme_detail_inflight,
                      HomeDashboardService._warm_cooldown_until):
            cache.clear()
        HomeDashboardService._themes_hold_until = 0.0

    async def review():
        return LatestReview(run_month=None)

    async def insights(slugs):
        return {}

    async def news(slug, tickers):
        return []

    monkeypatch.setattr(hds, "_latest_theme_review", review)
    monkeypatch.setattr(hds, "_latest_theme_insights", insights)
    monkeypatch.setattr(hds, "_theme_news", news)
    clear()
    yield
    clear()


@pytest.fixture
def clock(monkeypatch):
    c = _Clock(NOON)
    monkeypatch.setattr(hds, "time", c)
    return c


def _svc(prices: _Prices, rows: List[Dict[str, Any]] | None = None) -> HomeDashboardService:
    svc = HomeDashboardService()
    svc.price = prices  # type: ignore[attr-defined]
    rows = rows if rows is not None else [_row()]
    svc._read_theme_rows = lambda: rows  # type: ignore[assignment]
    svc._read_theme_row = lambda slug: rows[0]  # type: ignore[assignment]
    return svc


def _left(entry, clock, ttl: float = 600) -> float:
    return ttl - (clock.now - entry[0])


# ── the stored list ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,expected", [
    (["nvda", " amd ", "NVDA"], ["NVDA", "AMD"]),
    ([None, "", "  ", "AAA"], ["AAA"]),                 # NULL used to become the ticker "NONE"
    (["BRK.B", "BRK-B"], ["BRK.B"]),                    # one company, two spellings
    (None, []), ("NVDA", []), ({}, []),
])
def test_theme_tickers(raw, expected):
    assert _theme_tickers(raw) == expected


# ── cards: one trading session ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_member_still_on_yesterdays_close_is_left_out_of_todays_average(clock):
    prices = _Prices({"AAA": _q("AAA", 13.2, "2026-12-16"), "BBB": _q("BBB", -1.0),
                      "CCC": _q("CCC", -1.2)})
    card = (await _svc(prices)._build_themes()).themes[0]
    assert card.change_percent == -1.1, "yesterday's +13.2% made a falling theme green"
    assert card.change_date == "2026-12-17"


@pytest.mark.asyncio
async def test_right_after_the_open_the_session_most_rows_describe_wins(clock):
    """One early print must not become the whole theme's move."""
    prices = _Prices({"AAA": _q("AAA", 9.0, "2026-12-17"), "BBB": _q("BBB", 1.0, "2026-12-16"),
                      "CCC": _q("CCC", 2.0, "2026-12-16")})
    card = (await _svc(prices)._build_themes()).themes[0]
    assert (card.change_percent, card.change_date) == (1.5, "2026-12-16")


@pytest.mark.asyncio
async def test_before_the_open_every_row_is_fridays_and_the_card_says_so(clock):
    clock.now = _et(2026, 12, 21, 8, 0)                 # Monday, pre-market
    prices = _Prices({s: _q(s, 1.0, "2026-12-18") for s in GOOD})
    card = (await _svc(prices)._build_themes()).themes[0]
    assert (card.change_percent, card.change_date) == (1.0, "2026-12-18")


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", [None, "", "garbage", 7])
async def test_unstamped_rows_still_count_and_are_dated_by_the_clock(clock, stamp):
    clock.now = _et(2026, 12, 20, 12, 0)                # Sunday → Friday's numbers
    prices = _Prices({s: _q(s, 1.0, stamp) for s in GOOD})
    card = (await _svc(prices)._build_themes()).themes[0]
    assert (card.change_percent, card.change_date) == (1.0, "2026-12-18")


@pytest.mark.asyncio
async def test_under_half_the_list_is_not_the_themes_move(clock):
    """One of three priced: its +12% used to be shown as the theme's."""
    themes = await _svc(_Prices({"AAA": _q("AAA", 12.0)}))._build_themes()
    assert themes.themes[0].change_percent is None and themes.themes[0].change_date is None


# ── cards: a price outage ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_forced_rebuild_without_prices_keeps_the_good_cards(clock):
    prices = _Prices(GOOD)
    svc = _svc(prices)
    good = await svc.get_themes()
    clock.now += 480
    prices.quotes = {}
    kept = await svc.get_themes(force=True)
    assert kept is good and kept.themes[0].change_percent == 2.0
    assert HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY][0] == NOON, "re-dated"


@pytest.mark.asyncio
async def test_kept_cards_are_not_rebuilt_on_every_request(clock):
    prices = _Prices(GOOD)
    svc = _svc(prices)
    good = await svc.get_themes()
    prices.quotes = {}
    clock.now += 601
    assert await svc.get_themes() is good
    spent = prices.calls
    for _ in range(20):
        clock.now += 1
        assert await svc.get_themes() is good
    assert prices.calls == spent, "every Home request retried the dead feed"
    prices.quotes = {s: _q(s, 3.0) for s in GOOD}
    clock.now += 45                                      # the hold is over
    assert (await svc.get_themes()).themes[0].change_percent == 3.0
    assert HomeDashboardService._themes_hold_until == 0.0


@pytest.mark.asyncio
async def test_the_hold_never_outlives_the_ceiling(clock):
    prices = _Prices(GOOD)
    svc = _svc(prices)
    await svc.get_themes()
    prices.quotes = {}
    clock.now += hds._THEMES_STALE_CEILING_IN_SESSION_SECONDS - 10
    assert (await svc.get_themes()).themes[0].change_percent == 2.0
    clock.now += 11
    assert (await svc.get_themes()).themes[0].change_percent is None


@pytest.mark.asyncio
async def test_priced_cards_that_missed_a_side_read_also_beat_blank_ones(clock, monkeypatch):
    async def failed(slugs):
        return hds._FailedInsightsRead()

    monkeypatch.setattr(hds, "_latest_theme_insights", failed)
    prices = _Prices(GOOD)
    svc = _svc(prices)
    await svc.get_themes()
    prices.quotes = {}
    clock.now += 61
    assert (await svc.get_themes()).themes[0].change_percent == 2.0


@pytest.mark.asyncio
async def test_a_short_lived_card_group_is_judged_by_its_prices_age(clock, monkeypatch):
    """Built 09:35 with one failed side read: its shortened cache stamp says 09:26, which the
    guard read as yesterday's numbers, and Home hid the whole section."""
    async def failed(slugs):
        return hds._FailedInsightsRead()

    monkeypatch.setattr(hds, "_latest_theme_insights", failed)
    monkeypatch.setattr(hds, "_THEMES_BUILD_TIMEOUT_SECONDS", 0.01)
    clock.now = _et(2026, 12, 17, 9, 35)
    svc = _svc(_Prices(GOOD))
    await svc.get_themes()
    clock.now += 62

    async def slow(*, force=False):
        await asyncio.sleep(5)

    svc.get_themes = slow  # type: ignore[assignment]
    assert len((await svc._get_themes_guarded()).themes) == 1


@pytest.mark.asyncio
async def test_an_outage_never_keeps_cards_of_another_list_or_another_session(clock):
    prices = _Prices(GOOD)
    rows = [_row()]
    svc = _svc(prices, rows)
    await svc.get_themes()
    prices.quotes = {}
    rows[0] = _row(("AAA", "BBB", "DDD"))               # edited meanwhile, same length
    assert (await svc.get_themes(force=True)).themes[0].change_percent is None

    HomeDashboardService._themes_cache.clear()
    rows[0] = _row()
    prices.quotes = GOOD
    clock.now = _et(2026, 12, 18, 9, 25)                # built before Friday's open
    await svc.get_themes()
    prices.quotes = {}
    clock.now = _et(2026, 12, 18, 9, 34)
    assert (await svc.get_themes(force=True)).themes[0].change_percent is None


@pytest.mark.asyncio
async def test_a_cold_build_without_prices_is_retried_within_a_minute(clock):
    prices = _Prices({})
    svc = _svc(prices)
    first = await svc.get_themes()
    assert [t.change_percent for t in first.themes] == [None]
    entry = HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY]
    assert _left(entry, clock) == hds._THEMES_DEGRADED_TTL_SECONDS
    assert svc._warm_spec("themes").degraded() is True, "the warmer would call it good"
    prices.quotes = GOOD
    clock.now += 61
    assert (await svc.get_themes()).themes[0].change_percent == 2.0
    assert svc._warm_spec("themes").degraded() is False


@pytest.mark.asyncio
async def test_a_failed_side_read_keeps_the_fresh_prices_but_only_for_a_minute(clock, monkeypatch):
    async def failed(slugs):
        return hds._FailedInsightsRead()

    monkeypatch.setattr(hds, "_latest_theme_insights", failed)
    svc = _svc(_Prices(GOOD))
    assert (await svc.get_themes()).themes[0].change_percent == 2.0
    entry = HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY]
    assert _left(entry, clock) == hds._THEMES_DEGRADED_TTL_SECONDS


@pytest.mark.asyncio
async def test_no_themes_at_all_is_not_an_outage(clock):
    svc = _svc(_Prices({}), rows=[])
    await svc.get_themes()
    assert _left(HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY], clock) == 600


def test_the_private_cache_fields_never_reach_the_wire():
    group = hds.ThemesGroupResponse()
    group._degraded, group._baskets = "prices", (("s", ("AAA",)),)
    assert json.loads(group.model_dump_json()) == {"themes": []}


# ── a review published while a build is running ────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_build_begun_before_a_publish_never_writes_the_old_list_back(clock, monkeypatch):
    rows = [_row(("AAA", "BBB", "OLD"))]
    prices = _Prices({**GOOD, "OLD": _q("OLD", 2.0), "NEW": _q("NEW", 2.0)})
    svc = _svc(prices, rows)
    svc._read_theme_rows = lambda: [dict(rows[0])]
    svc._read_theme_row = lambda slug: dict(rows[0])
    monkeypatch.setattr(hds, "get_home_dashboard_service", lambda: svc)
    gate = asyncio.Event()

    async def slow_review():
        await gate.wait()
        return LatestReview(run_month=None)

    async def fast_review():
        return LatestReview(run_month=None)

    monkeypatch.setattr(hds, "_latest_theme_review", slow_review)
    detail = asyncio.create_task(svc.get_theme_detail(SLUG))
    cards = asyncio.create_task(svc.get_themes())
    while prices.calls < 2:
        await asyncio.sleep(0)

    rows[0] = _row(("AAA", "BBB", "NEW", "CCC"))
    monkeypatch.setattr(hds, "_latest_theme_review", fast_review)
    await hds.refresh_theme_caches()
    gate.set()
    await asyncio.gather(detail, cards)                  # the old callers are still answered

    assert HomeDashboardService._themes_cache[hds._THEMES_CACHE_KEY][1].themes[0].ticker_count == 4
    assert SLUG not in HomeDashboardService._theme_detail_cache
    fresh = await svc.get_theme_detail(SLUG)
    assert {c.ticker for c in fresh.constituents} == {"AAA", "BBB", "CCC", "NEW"}


@pytest.mark.asyncio
async def test_an_old_build_does_not_remove_a_newer_builds_inflight_entry(clock):
    svc = _svc(_Prices(GOOD))
    gate = asyncio.Event()
    real = svc._build_themes

    async def slow():
        await gate.wait()
        return await real()

    svc._build_themes = slow  # type: ignore[assignment]
    old = asyncio.create_task(svc.get_themes())
    await asyncio.sleep(0)
    newer = asyncio.get_running_loop().create_future()
    HomeDashboardService._themes_inflight[hds._THEMES_CACHE_KEY] = newer
    gate.set()
    await old
    assert HomeDashboardService._themes_inflight[hds._THEMES_CACHE_KEY] is newer


# ── detail: outages ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("quotes,failed,why", [
    ({}, (), "nothing priced at all"),
    ({"AAA": GOOD["AAA"], "BBB": GOOD["BBB"]}, ("CCC",), "one member's feed failed"),
    ({s: _q(s, None) for s in GOOD}, (), "no previous closes"),
])
async def test_a_detail_built_in_an_outage_lives_a_minute(clock, quotes, failed, why):
    svc = _svc(_Prices(quotes, failed))
    assert await svc.get_theme_detail(SLUG) is not None
    left = _left(HomeDashboardService._theme_detail_cache[SLUG], clock)
    assert left == hds._THEME_DETAIL_DEGRADED_TTL_SECONDS, why


@pytest.mark.asyncio
async def test_a_dead_member_does_not_rebuild_the_page_every_minute(clock):
    """PLL on The New Oil: no price anywhere, for good. That is not an outage."""
    svc = _svc(_Prices({"AAA": GOOD["AAA"], "BBB": GOOD["BBB"]}))
    detail = await svc.get_theme_detail(SLUG)
    assert _left(HomeDashboardService._theme_detail_cache[SLUG], clock) == 600
    assert detail._unresolved_members == {"CCC"}


@pytest.mark.asyncio
async def test_a_failed_insights_read_is_not_kept_for_ten_minutes(clock, monkeypatch):
    async def failed(slugs):
        return hds._FailedInsightsRead()

    monkeypatch.setattr(hds, "_latest_theme_insights", failed)
    await _svc(_Prices(GOOD)).get_theme_detail(SLUG)
    assert _left(HomeDashboardService._theme_detail_cache[SLUG], clock) == 60


@pytest.mark.asyncio
async def test_the_insights_services_remembered_failure_counts_too(clock, monkeypatch):
    import app.services.theme_insights_service as tis

    down = {"now": True}

    async def empty(slugs):
        return {}

    monkeypatch.setattr(hds, "_latest_theme_insights", _REAL_THEME_INSIGHTS)
    monkeypatch.setattr(tis, "get_latest_insights", empty)
    monkeypatch.setattr(tis, "is_read_degraded", lambda slugs: down["now"] and list(slugs) == [SLUG])
    svc = _svc(_Prices(GOOD))
    real = svc.price.get_quotes_checked

    async def slow_quotes(symbols):
        await asyncio.sleep(0.01)
        down["now"] = False          # another page's read succeeds while this one is building
        return await real(symbols)

    svc.price.get_quotes_checked = slow_quotes  # type: ignore[attr-defined]
    await svc.get_theme_detail(SLUG)
    assert _left(HomeDashboardService._theme_detail_cache[SLUG], clock) == 60


@pytest.mark.asyncio
async def test_a_detail_row_never_shows_another_sessions_move_as_todays(clock):
    prices = _Prices({"AAA": _q("AAA", 13.2, "2026-12-16", cap=3e10), "BBB": _q("BBB", -1.0),
                      "CCC": _q("CCC", -1.2)})
    detail = await _svc(prices).get_theme_detail(SLUG)
    assert {c.ticker: c.change_percent for c in detail.constituents} == {
        "AAA": None, "BBB": -1.0, "CCC": -1.2}


@pytest.mark.asyncio
@pytest.mark.parametrize("quotes", [
    GOOD,
    {"AAA": _q("AAA", 13.2, "2026-12-16"), "BBB": _q("BBB", -1.0), "CCC": _q("CCC", -1.2)},
    {"AAA": _q("AAA", 1.234, None), "BBB": _q("BBB", 2.345, None)},     # unstamped, one dead
    {"AAA": _q("AAA", 9.0)},                                             # under half the list
    {s: _q(s, None) for s in GOOD},
    {},
], ids=["plain", "mixed days", "unstamped", "under half", "no closes", "no prices"])
async def test_the_page_badge_is_the_cards_number(clock, quotes):
    """Owner, 2026-12-20: "use the same green/red % exactly the card outside"."""
    svc = _svc(_Prices(quotes))
    card = (await svc.get_themes()).themes[0]
    page = await svc.get_theme_detail(SLUG)
    assert (page.change_percent, page.change_date) == (card.change_percent, card.change_date)


def _note(pct: Any = 2.06, day: str = "2026-12-17", tickers=("AAA", "BBB", "CCC"),
          status: str = "ok") -> Dict[str, Any]:
    return {"as_of": day, "summary_text": "The basket rose.", "summary_as_of": day,
            "performance": {"as_of": day, "periods": {"1D": {"theme_return_pct": pct, "status": status}},
                            "constituents": [{"ticker": t} for t in tickers]}}


@pytest.mark.asyncio
@pytest.mark.parametrize("note,quotes,want", [
    (_note(), GOOD, 2.06),
    (_note(-0.001), GOOD, 0.0),                                  # never "-0.0"
    (_note(tickers=("CCC", "aaa", "BBB")), GOOD, 2.06),          # order and case do not matter
    (_note(day="2026-12-16"), GOOD, 2.0),                        # yesterday's note, live market
    (_note(day="2026-12-18"), GOOD, 2.0),
    (_note(tickers=("AAA", "BBB", "OLD")), GOOD, 2.0),           # written for another list
    (_note(status="low_coverage"), GOOD, 2.0),
    (_note(None), GOOD, 2.0),
    (_note("n/a"), GOOD, 2.0),
    (_note(float("nan")), GOOD, 2.0),
    ({"as_of": "2026-12-17"}, GOOD, 2.0),
    ({"as_of": "2026-12-17", "performance": "junk"}, GOOD, 2.0),
    (_note(), {}, None),                                         # an outage stays an outage
    (_note(), {"AAA": _q("AAA", 9.0)}, None),
])
async def test_after_the_close_the_badge_is_the_notes_number(clock, monkeypatch, note, quotes, want):
    """Live, 2026-12-18: "+1.49%" on The New Oil above "rose 1.51%". Owner: "Match the note"."""
    async def insights(slugs):
        return {SLUG: note}

    monkeypatch.setattr(hds, "_latest_theme_insights", insights)
    svc = _svc(_Prices(quotes))
    card = (await svc.get_themes()).themes[0].change_percent
    page = (await svc.get_theme_detail(SLUG)).change_percent
    assert card == page == want
    assert want is None or str(card)[0] != "-"


@pytest.mark.asyncio
async def test_a_wide_gap_to_the_official_number_is_logged(clock, monkeypatch, caplog):
    async def insights(slugs):
        return {SLUG: _note(-7.0)}

    monkeypatch.setattr(hds, "_latest_theme_insights", insights)
    with caplog.at_level("WARNING"):
        themes = await _svc(_Prices(GOOD)).get_themes()
    assert themes.themes[0].change_percent == -7.0
    assert any(SLUG in r.getMessage() and "official" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_free_reader_sees_the_whole_themes_number(clock):
    """Averaged over every company, not over the rows a locked caller is sent."""
    detail = await _svc(_Prices({"AAA": _q("AAA", 9.0, cap=3e10), "BBB": _q("BBB", 1.0),
                                 "CCC": _q("CCC", -1.0)})).get_theme_detail(SLUG)
    locked = redact_theme_detail(detail, limit=1, tier_required="pro")
    assert len(locked.constituents) == 1
    assert (locked.change_percent, locked.change_date) == (3.0, "2026-12-17")


@pytest.mark.asyncio
async def test_a_pre_open_detail_is_not_served_after_the_open(clock):
    clock.now = _et(2026, 12, 17, 9, 29)
    prices = _Prices({s: _q(s, 1.0, "2026-12-16") for s in GOOD})
    svc = _svc(prices)
    await svc.get_theme_detail(SLUG)
    clock.now = _et(2026, 12, 17, 9, 31)                 # inside the open's short grace
    await svc.get_theme_detail(SLUG)
    assert prices.calls == 1
    prices.quotes = GOOD
    clock.now = _et(2026, 12, 17, 9, 37)
    after = await svc.get_theme_detail(SLUG)
    assert prices.calls == 2 and after.constituents[0].change_percent == 2.0


@pytest.mark.asyncio
async def test_a_hung_news_read_never_holds_back_the_page(monkeypatch):
    release = asyncio.Event()
    finished: List[bool] = []

    async def hung(slug, tickers):
        await release.wait()
        finished.append(True)
        return []

    monkeypatch.setattr(hds, "_theme_news", hung)
    monkeypatch.setattr(hds, "_THEME_NEWS_WAIT_SECONDS", 0.02)
    svc = _svc(_Prices(GOOD))
    detail = await asyncio.wait_for(svc.get_theme_detail(SLUG), 1.0)
    assert len(detail.constituents) == 3 and detail.news == []
    age = hds.time.time() - HomeDashboardService._theme_detail_cache[SLUG][0]
    assert 600 - age <= 61, "a page without its news was kept for ten minutes"
    # The read was not cancelled: it still finishes and fills the news cache.
    release.set()
    await asyncio.sleep(0.01)
    assert finished == [True] and not hds._late_news_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["raises", "flagged"])
async def test_a_failed_news_read_is_retried_within_a_minute(clock, monkeypatch, how):
    from app.services import news_cache_service

    class _Down:
        async def get_index_news(self, symbol, limit=50, news_tickers=""):
            if how == "raises":
                raise RuntimeError("429")
            return {"articles": [], "fetch_failed": True}

    monkeypatch.setattr(news_cache_service, "get_news_cache_service", lambda: _Down())
    monkeypatch.setattr(hds, "_theme_news", _REAL_THEME_NEWS)
    detail = await _svc(_Prices(GOOD)).get_theme_detail(SLUG)
    assert detail.news == [] and len(detail.constituents) == 3
    assert _left(HomeDashboardService._theme_detail_cache[SLUG], clock) == 60


# ── news ───────────────────────────────────────────────────────────────────────────────

class _News:
    """Honours `limit`, unlike a fake that returns everything."""

    def __init__(self, articles):
        self.articles, self.calls = articles, []

    async def get_index_news(self, symbol, limit=50, news_tickers=""):
        self.calls.append((symbol, limit, news_tickers))
        return {"articles": self.articles[:limit]}


_REAL_THEME_NEWS = hds._theme_news


def _use_news(monkeypatch, articles) -> _News:
    from app.services import news_cache_service

    fake = _News(articles)
    monkeypatch.setattr(news_cache_service, "get_news_cache_service", lambda: fake)
    monkeypatch.setattr(hds, "_theme_news", _REAL_THEME_NEWS)
    return fake


def _article(title: str, ticker: str) -> Dict[str, Any]:
    return {"headline": title, "source_name": "Reuters", "related_tickers": [ticker]}


@pytest.mark.asyncio
async def test_a_burst_of_law_firm_alerts_does_not_empty_the_news(monkeypatch):
    alerts = [_article(f"INVESTOR ALERT: Pomerantz Law Firm investigates claims on behalf of "
                       f"investors of AAA Corp {i}", "AAA") for i in range(9)]
    _use_news(monkeypatch, alerts + [_article("AAA raises its guidance", "AAA")])
    detail = await _svc(_Prices(GOOD)).get_theme_detail(SLUG)
    assert [n.title for n in detail.news] == ["AAA raises its guidance"]


@pytest.mark.asyncio
async def test_a_free_reader_gets_news_about_the_companies_they_see(monkeypatch):
    """The newest items are all about withheld small caps; the visible giant's is next."""
    quotes = {"BIG": _q("BIG", 1.0, cap=9e12), "AAA": _q("AAA", 1.0), "BBB": _q("BBB", 1.0)}
    articles = [_article(f"AAA story {i}", "AAA") for i in range(12)]
    _use_news(monkeypatch, articles + [_article(f"BIG story {i}", "BIG") for i in range(10)])
    detail = await _svc(_Prices(quotes), [_row(("AAA", "BBB", "BIG"))]).get_theme_detail(SLUG)
    assert len(detail.news) == 8 and {n.ticker for n in detail.news} == {"AAA"}

    locked = redact_theme_detail(detail, limit=1, tier_required="pro")
    assert [n.title for n in locked.news] == [f"BIG story {i}" for i in range(8)]
    assert "AAA" not in locked.model_dump_json(exclude={"changes"}), "a withheld company leaked"
    assert "_news_pool" not in detail.model_dump_json() and not locked._news_pool
    assert len(detail.news) == 8, "the shared cached page was edited"


def test_a_locked_page_falls_back_to_the_page_news_without_a_pool():
    from app.schemas.themes_detail import ThemeConstituentResponse, ThemeDetailResponse

    detail = ThemeDetailResponse(
        slug="s", title="T", accent_hex="22D3EE",
        constituents=[ThemeConstituentResponse(ticker="AAA")],
        news=[ThemeNewsItemResponse(title="x", ticker="AAA")])
    assert len(redact_theme_detail(detail, limit=5, tier_required="pro").news) == 1


def test_the_news_key_follows_the_list_not_its_order():
    key = hds._theme_news_key(SLUG, ["AAA", "OLD"])
    assert key == hds._theme_news_key(SLUG, ["OLD", "AAA"])
    assert key != hds._theme_news_key(SLUG, ["AAA", "NEW"]), "old headlines under a new list"


# ── the chart's dates ──────────────────────────────────────────────────────────────────

def _days(n: int) -> List[str]:
    from datetime import date, timedelta

    return [(date(2025, 12, 17) + timedelta(days=2 * i)).isoformat() for i in range(n)]


@pytest.mark.parametrize("n,expected", [
    (127, ["2025-12-17", "2026-04-22", "2026-08-26"]),
    (3, ["2025-12-17", "2025-12-19", "2025-12-21"]),
    (2, ["2025-12-17", "2025-12-17", "2025-12-19"]),
])
def test_chart_dates_are_the_first_middle_and_last_points(n, expected):
    assert hds._chart_dates({"dates": _days(n)}, n) == expected


@pytest.mark.parametrize("dates,points", [
    (None, 3), ("2026-01-01", 3), ([], 0), (_days(1), 1),
    (_days(4), 3),                                        # not one per point
    (["2026-01-01", None, "2026-03-01"], 3), (["x", "y", "z"], 3),
    (["2026-03-01", "2026-02-01", "2026-01-01"], 3),      # backwards
    (["2026-01-01", "2026-01-01", "2026-01-01"], 3),
])
def test_chart_dates_refuse_anything_that_could_mislabel_a_point(dates, points):
    assert hds._chart_dates({"dates": dates}, points) == []


# ── the error a reader sees ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_failed_theme_read_is_not_called_a_failed_report(monkeypatch):
    import app.api.v1.endpoints.home as home_ep

    class _Down:
        async def get_theme_detail(self, slug):
            raise RuntimeError("JSON could not be generated")

    monkeypatch.setattr(home_ep, "get_home_dashboard_service", lambda: _Down())
    resp = await home_ep.get_theme_detail(slug=SLUG, user={"id": "u", "tier": "pro"})
    body = json.loads(bytes(resp.body))
    assert (resp.status_code, body["error_code"], body["action"]) == (503, "THEME_UNAVAILABLE", "retry")
    assert "report" not in body["user_message"].lower()
