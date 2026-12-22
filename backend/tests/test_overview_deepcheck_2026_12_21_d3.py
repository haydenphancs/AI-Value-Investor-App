"""Overview tab deep check, 2026-12-21 — decision D3: the Snapshots "Updated on … ET" is DATA AGE.

The Financial Health, Growth and Insiders & Ownership cards copy a build another service made
earlier (Health Check, GrowthService, Holders). That build can be up to 24 h old (72 h for a
stale-served holders row). Each card used to stamp its OWN build instant, so across an ET
midnight the header called yesterday's data today's. Ownership did it right for a stale row
only (review 2026-12-03). Now all three stamp the upstream build's `as_of` through ONE helper,
`app.utils.snapshot_stamp.snapshot_data_time`. It stamps NOW when that `as_of` is missing,
unreadable, implausibly old or in the FUTURE (writer clock skew). Profitability and valuation
read FMP at build time and keep their build time.

iOS (`TickerDetailSnapshotsSection.updatedOnText`) shows the OLDEST card stamp, date only, in
America/New_York; `SnapshotItem.parseComputedAt` reads the "YYYY-MM-DDTHH:MM:SSZ" form. No iOS
change: the wire format is the same.

Hermetic: stubbed Health Check / Growth / Holders / Profit Power services, a fake FMP client
and a fake benchmark lookup; no network.
"""

from __future__ import annotations

import copy
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import pytest

from app.schemas.growth import GrowthDataPointSchema, GrowthResponse
from app.schemas.health_check import HealthCheckMetricSchema, HealthCheckResponse
from app.schemas.holders import HoldersResponse
from app.schemas.profit_power import ProfitPowerDataPointSchema, ProfitPowerResponse
from app.schemas.stock_overview import snapshot_build_time
from app.utils import snapshot_stamp as st
from app.utils.snapshot_stamp import snapshot_data_time

# What iOS `parseComputedAt` reads with its plain ISO8601DateFormatter.
_ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_ET = ZoneInfo("America/New_York")

NOW = datetime(2026, 12, 21, 15, 0, 0, tzinfo=timezone.utc)      # 10:00 ET, Monday
NOW_Z = "2026-12-21T15:00:00Z"


def _ios_day(stamp: str) -> str:
    """The header's date for one stamp: MM/dd/yyyy in America/New_York."""
    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return moment.astimezone(_ET).strftime("%m/%d/%Y")


def _stamp(value: Any, now: datetime = NOW) -> str:
    return snapshot_data_time(value, ticker="TEST", card="unit", now=now)


class _Window:
    """``snapshot_build_time()`` just before and just after a call: a stamp of "now" falls in
    between. String order is time order in this fixed-width format."""

    def __enter__(self) -> "_Window":
        self.before = snapshot_build_time()
        return self

    def __exit__(self, *exc) -> None:
        self.after = snapshot_build_time()

    def holds(self, stamp: Optional[str]) -> bool:
        return stamp is not None and self.before <= stamp <= self.after


# ── 1. The helper ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("as_of, expected", [
    # iso_utc's own form, microseconds dropped (truncated, never rounded up)
    ("2026-12-20T03:04:05.999999+00:00", "2026-12-20T03:04:05Z"),
    ("2026-12-20T03:04:05Z", "2026-12-20T03:04:05Z"),
    # another offset is moved to UTC
    ("2026-12-19T22:04:05-05:00", "2026-12-20T03:04:05Z"),
    # a naive value is read as UTC (the timestamptz columns are UTC)
    ("2026-12-20T03:04:05", "2026-12-20T03:04:05Z"),
    (datetime(2026, 12, 20, 3, 4, 5), "2026-12-20T03:04:05Z"),
    (datetime(2026, 12, 19, 22, 4, 5, tzinfo=ZoneInfo("America/New_York")),
     "2026-12-20T03:04:05Z"),
    # surrounding whitespace is not a reason to call old data new
    ("  2026-12-20T03:04:05+00:00 \n", "2026-12-20T03:04:05Z"),
    # exactly now is not the future
    (NOW_Z, NOW_Z),
    (NOW, NOW_Z),
    # the plausibility floor itself is kept (iOS keeps it too)
    ("2020-01-01T00:00:00+00:00", "2020-01-01T00:00:00Z"),
    # a row days old says so: no ceiling on honest age
    ("2026-12-01T12:00:00+00:00", "2026-12-01T12:00:00Z"),
])
def test_a_past_upstream_stamp_is_kept_to_the_second(as_of, expected):
    assert _stamp(as_of) == expected


@pytest.mark.parametrize("as_of", [
    None, "", "   ", "garbage", "2026-13-45T99:99:99Z", 123, 1734750000.0, True,
    {}, [], b"2026-12-20T03:04:05Z",
    # a DATE with no time: fromisoformat reads midnight UTC, the evening BEFORE in ET
    "2026-12-20", "20261220", "2026-W51-7",
    # parses, but moving it to UTC leaves the datetime range: OverflowError, never raised
    "9999-12-31T23:00:00-05:00",
    # implausibly old: iOS drops anything before 2020-01-01, and on Linux strftime writes
    # year 5 as "5-01-01…", which no ISO parser reads
    "0005-01-01T00:00:00+00:00", "2019-12-31T23:59:59+00:00",
    datetime(1999, 1, 1, tzinfo=timezone.utc),
])
def test_a_missing_unreadable_or_implausible_stamp_becomes_now(as_of):
    assert _stamp(as_of) == NOW_Z


@pytest.mark.parametrize("ahead", [
    timedelta(seconds=1), timedelta(seconds=59), timedelta(minutes=5), timedelta(hours=5),
    timedelta(days=400),
])
def test_a_future_stamp_becomes_now(ahead):
    """Clock skew or a hand-edited row: the 24 h freshness checks reject only age > 24 h, so a
    negative age reaches the card. A future date would claim fresher data than exists."""
    assert _stamp((NOW + ahead).isoformat()) == NOW_Z
    assert _stamp(NOW + ahead) == NOW_Z


def test_the_default_now_is_this_instant_and_a_naive_now_is_utc():
    with _Window() as w:
        got = snapshot_data_time(None, ticker="TEST", card="unit")
    assert w.holds(got), (got, w.before, w.after)
    assert _stamp("garbage", now=datetime(2026, 12, 21, 15, 0, 0)) == NOW_Z
    # A future stamp is judged against the naive `now` read as UTC, not local time.
    assert _stamp("2026-12-21T15:00:01+00:00", now=datetime(2026, 12, 21, 15, 0, 0)) == NOW_Z
    assert _stamp("2026-12-21T14:59:59+00:00", now=datetime(2026, 12, 21, 15, 0, 0)) \
        == "2026-12-21T14:59:59Z"


@pytest.mark.parametrize("as_of", [
    None, "garbage", 42, "9999-12-31T23:00:00-05:00", "0005-01-01T00:00:00+00:00",
    "2026-12-20T03:04:05.5+00:00", (NOW + timedelta(hours=3)).isoformat(),
])
def test_every_result_is_the_wire_format_ios_parses(as_of):
    assert _ISO_Z.match(_stamp(as_of))


def test_an_old_upstream_stamp_shows_its_own_et_day():
    """A Health Check row built at 21:30 ET on Sunday, copied into a card at 10:00 ET on
    Monday: the header names Sunday. The card's build time named Monday."""
    upstream = "2026-12-21T02:30:00+00:00"          # 2026-12-20 21:30 ET
    assert _ios_day(_stamp(upstream)) == "12/20/2026"
    assert _ios_day(snapshot_build_time(NOW)) == "12/21/2026"


def test_the_log_says_what_happened(caplog):
    caplog.set_level(logging.DEBUG, logger=st.__name__)

    def _records(value, now=NOW):
        caplog.clear()
        snapshot_data_time(value, ticker="ZZZ", card="growth", now=now)
        return [(r.levelno, r.getMessage()) for r in caplog.records]

    # missing: nothing failed → INFO, not WARNING
    (rec,) = _records(None)
    assert rec[0] == logging.INFO and "[snapshot-data-age]" in rec[1] and "ZZZ" in rec[1]
    # unreadable / out of range / implausible → WARNING naming ticker, card and the value
    for bad in ("garbage", "9999-12-31T23:00:00-05:00", "0005-01-01T00:00:00+00:00"):
        (rec,) = _records(bad)
        assert rec[0] == logging.WARNING, bad
        assert "[snapshot-data-age]" in rec[1] and "ticker=ZZZ" in rec[1] and "card=growth" in rec[1]
        assert repr(bad) in rec[1]
    # far in the future → WARNING; a few seconds → DEBUG (ordinary jitter), still clamped
    (rec,) = _records((NOW + timedelta(hours=2)).isoformat())
    assert rec[0] == logging.WARNING and "in the future" in rec[1]
    (rec,) = _records((NOW + timedelta(seconds=3)).isoformat())
    assert rec[0] == logging.DEBUG
    # a good stamp logs nothing
    assert _records("2026-12-20T03:04:05+00:00") == []


def test_a_huge_or_hostile_value_cannot_break_the_log_line(caplog):
    caplog.set_level(logging.WARNING, logger=st.__name__)

    class _Hostile:
        def __repr__(self):
            raise RuntimeError("no repr")

    assert _stamp(_Hostile()) == NOW_Z
    assert _stamp("x" * 10_000) == NOW_Z
    assert all(len(r.getMessage()) < 600 for r in caplog.records)


# ── shared doubles ───────────────────────────────────────────────────────────────


class _FakeFMP:
    def __init__(self, **answers: Any) -> None:
        self._answers = answers
        self.calls: List[str] = []

    def __getattr__(self, name: str):
        async def _call(*args, **kwargs):
            self.calls.append(name)
            answer = self._answers.get(name, [])
            if isinstance(answer, BaseException):
                raise answer
            return copy.deepcopy(answer)

        return _call


class _Lookup:
    def __init__(self, table: Optional[Dict[str, tuple]] = None):
        self.table = table or {}
        self.calls: List[tuple] = []

    def get_current_benchmarks(self, industry, sector, metrics):
        self.calls.append((industry, sector, tuple(metrics)))
        return {
            m: ({"value": self.table[m][0], "level": self.table[m][1],
                 "peer_group_name": "Peers", "n": 60} if m in self.table else None)
            for m in metrics
        }

    def get_current_benchmark_values(self, industry, sector, metrics):
        return {m: (self.table[m][0] if m in self.table else None) for m in metrics}


def _ago(hours: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


# ── 2. Financial Health: the Health Check build's as_of ──────────────────────────


def _hc_metric(kind, value, comparison=None, status="positive"):
    return HealthCheckMetricSchema(type=kind, value=value, comparison_value=comparison,
                                   gauge_position=0.5, status=status, insight_text="ok")


def _health(as_of: Any) -> HealthCheckResponse:
    return HealthCheckResponse(
        symbol="TEST", overall_rating="good", passed_count=3, total_count=3, as_of=as_of,
        metrics=[
            _hc_metric("debt_to_equity", 0.4, 0.6),
            _hc_metric("current_ratio", 1.8, 1.4),
            _hc_metric("interest_coverage", 20.0, 15.0),
            _hc_metric("altman_z_score", 4.2),
        ],
    )


def _health_service(monkeypatch, health):
    from app.services import health_check_service
    from app.services import health_snapshot_service as hs

    class _HealthCheck:
        async def get_health_check(self, ticker):
            if isinstance(health, BaseException):
                raise health
            return health

        def next_earnings_for(self, ticker, *, served):
            return None

    monkeypatch.setattr(health_check_service, "get_health_check_service", lambda: _HealthCheck())
    monkeypatch.setattr(hs, "get_sector_benchmark_lookup", lambda: _Lookup())
    svc = hs.HealthSnapshotService.__new__(hs.HealthSnapshotService)
    svc.supabase = None
    quarter = {"operatingIncome": 30e9, "interestExpense": 1e9, "revenue": 80e9,
               "netIncome": 25e9, "ebitda": 35e9}
    svc.fmp = _FakeFMP(
        get_company_profile={"symbol": "TEST", "sector": "Technology",
                             "industry": "Software - Infrastructure", "mktCap": 2e12},
        get_balance_sheet=[{"totalAssets": 500e9, "totalLiabilities": 250e9,
                            "totalCurrentAssets": 150e9, "totalCurrentLiabilities": 100e9,
                            "retainedEarnings": 100e9, "totalStockholdersEquity": 250e9,
                            "totalDebt": 50e9, "cashAndCashEquivalents": 40e9,
                            "netReceivables": 20e9}],
        get_income_statement=[dict(quarter, date=d) for d in
                              ("2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30")],
    )
    return svc


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0.5, 23.9, 30.0])
async def test_health_card_carries_the_health_check_builds_time(monkeypatch, hours):
    row_at = _ago(hours)
    svc = _health_service(monkeypatch, _health(row_at.isoformat()))
    snap, degraded = await svc._compute_with_status("TEST")
    assert degraded == []
    assert snap.computed_at == snapshot_build_time(row_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("as_of", [
    None, "", "garbage", "9999-12-31T23:00:00-05:00", "0005-01-01T00:00:00+00:00", "future",
])
async def test_health_card_with_an_untrustworthy_stamp_is_stamped_now(monkeypatch, as_of):
    if as_of == "future":
        as_of = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
    svc = _health_service(monkeypatch, _health(as_of))
    with _Window() as w:
        snap, _ = await svc._compute_with_status("TEST")
    assert w.holds(snap.computed_at), (snap.computed_at, w.before, w.after)


@pytest.mark.asyncio
async def test_health_fallback_read_fmp_just_now_so_it_carries_the_build_time(monkeypatch):
    svc = _health_service(monkeypatch, RuntimeError("health check exploded"))
    with _Window() as w:
        snap, degraded = await svc._compute_with_status("TEST")
    assert "health_check" in degraded
    assert svc.fmp.calls, "the fallback read FMP"
    assert w.holds(snap.computed_at), (snap.computed_at, w.before, w.after)


# ── 3. Growth: the GrowthService build's as_of ───────────────────────────────────


def _growth(as_of: Any) -> GrowthResponse:
    point = [GrowthDataPointSchema(period="2025", value=10.0, yoy_change_percent=12.0,
                                   sector_average_yoy=8.0)]
    return GrowthResponse(symbol="KO", eps_annual=point, eps_quarterly=[],
                          revenue_annual=point, revenue_quarterly=[],
                          operating_profit_annual=point, free_cash_flow_annual=point,
                          as_of=as_of)


def _growth_service(monkeypatch, growth, degraded=None):
    from app.services import growth_service as gmod
    from app.services import growth_snapshot_service as gs

    class _Growth:
        async def get_growth_with_status(self, ticker):
            return growth, list(degraded or [])

        def next_earnings_for(self, ticker, *, served):
            return None     # a build with no pending report: the plain 24h row

    monkeypatch.setattr(gmod, "get_growth_service", lambda: _Growth())
    return gs.GrowthSnapshotService.__new__(gs.GrowthSnapshotService)


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0.25, 20.0, 47.0])
async def test_growth_card_carries_the_growth_builds_time(monkeypatch, hours):
    row_at = _ago(hours)
    svc = _growth_service(monkeypatch, _growth(row_at.isoformat()))
    snap, degraded = await svc._compute_with_status("KO")
    assert degraded == []
    assert snap.rating > 0, "a measured card, not the unrated placeholder"
    assert snap.computed_at == snapshot_build_time(row_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("as_of", [None, "garbage", "future", "0005-01-01T00:00:00+00:00"])
async def test_growth_card_with_an_untrustworthy_stamp_is_stamped_now(monkeypatch, as_of):
    if as_of == "future":
        as_of = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    svc = _growth_service(monkeypatch, _growth(as_of))
    with _Window() as w:
        snap, _ = await svc._compute_with_status("KO")
    assert w.holds(snap.computed_at), (snap.computed_at, w.before, w.after)


@pytest.mark.asyncio
async def test_growth_card_from_a_degraded_build_still_carries_that_builds_time(monkeypatch):
    row_at = _ago(2)
    svc = _growth_service(monkeypatch, _growth(row_at.isoformat()), degraded=["profile"])
    snap, degraded = await svc._compute_with_status("KO")
    assert degraded == ["profile"]
    assert snap.computed_at == snapshot_build_time(row_at)


# ── 4. Insiders & Ownership: the holders build's as_of on EVERY path ─────────────


def _holders_service(monkeypatch, holders, status):
    from app.services import holders_service as hs
    from app.services import ownership_snapshot_service as oss

    calls: List[dict] = []

    class _Holders:
        async def get_holders_with_status(self, ticker, **kw):
            calls.append(kw)
            return holders, list(status)

        async def get_holders(self, ticker):
            calls.append({"legacy": True})
            return holders

    monkeypatch.setattr(hs, "get_holders_service", lambda: _Holders())
    monkeypatch.setattr(oss, "_cache", {})
    monkeypatch.setattr(oss, "_short_ttl", {})
    monkeypatch.setattr(oss, "_inflight", {})
    monkeypatch.setattr(oss, "_status_by_key", {})
    svc = oss.OwnershipSnapshotService.__new__(oss.OwnershipSnapshotService)
    svc.supabase = None
    return oss, svc, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0.1, 23.0])
async def test_ownership_strict_path_carries_the_holders_builds_time(monkeypatch, hours):
    """The gap D3 closes: a strict Tier-1/Tier-2 holders hit (≤ 24 h old) was stamped now."""
    row_at = _ago(hours)
    _oss, svc, calls = _holders_service(
        monkeypatch, HoldersResponse(symbol="KO", as_of=row_at.isoformat()), [])
    snap, degraded = await svc._compute_with_status("KO")
    assert degraded == [] and calls == [{}], "strict: no allow_stale"
    assert snap.computed_at == snapshot_build_time(row_at)


@pytest.mark.asyncio
async def test_ownership_stale_path_still_carries_the_holders_rows_time(monkeypatch):
    from app.services import holders_service as hs

    row_at = _ago(60)
    _oss, svc, calls = _holders_service(
        monkeypatch, HoldersResponse(symbol="KO", as_of=row_at.isoformat()),
        [hs.STALE_ROW_STATUS])
    snap, degraded = await svc._compute_with_status("KO", allow_stale=True)
    assert degraded == [hs.STALE_ROW_STATUS] and calls == [{"allow_stale": True}]
    assert snap.computed_at == snapshot_build_time(row_at)


@pytest.mark.asyncio
async def test_ownership_public_strict_getter_serves_and_stores_the_holders_time(monkeypatch):
    """Through the public entry point (Tier-1 and Tier-2 miss → leader build): the card served,
    and the one handed to the 24 h writer, carry the holders build's time."""
    row_at = _ago(18)
    oss, svc, _calls = _holders_service(
        monkeypatch, HoldersResponse(symbol="KO", as_of=row_at.isoformat()), [])
    written: List[Any] = []
    monkeypatch.setattr(svc, "_check_supabase_cache", lambda ticker, *a, **k: None)
    monkeypatch.setattr(svc, "_upsert_supabase_cache",
                        lambda ticker, result: written.append(result))
    snap, status = await svc.get_ownership_snapshot_with_status("KO")
    assert status == []
    assert snap.computed_at == snapshot_build_time(row_at)
    # Tier 1 hands back the same stamp.
    again, _ = await svc.get_ownership_snapshot_with_status("KO")
    assert again.computed_at == snap.computed_at


@pytest.mark.asyncio
async def test_ownership_legacy_compute_carries_the_holders_time(monkeypatch):
    row_at = _ago(5)
    _oss, svc, _calls = _holders_service(
        monkeypatch, HoldersResponse(symbol="KO", as_of=row_at.isoformat()), [])
    snap = await svc._compute("KO")
    assert snap.computed_at == snapshot_build_time(row_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("as_of", [None, "garbage", "future"])
@pytest.mark.parametrize("stale", [False, True])
async def test_ownership_with_an_untrustworthy_stamp_is_stamped_now(monkeypatch, as_of, stale):
    from app.services import holders_service as hs

    if as_of == "future":
        as_of = (datetime.now(timezone.utc) + timedelta(hours=9)).isoformat()
    _oss, svc, _calls = _holders_service(
        monkeypatch, HoldersResponse(symbol="KO", as_of=as_of),
        [hs.STALE_ROW_STATUS] if stale else [])
    with _Window() as w:
        snap, _ = await svc._compute_with_status("KO", allow_stale=stale)
    assert w.holds(snap.computed_at), (snap.computed_at, w.before, w.after)


def test_ownership_card_from_a_holders_double_with_no_as_of_attribute_is_stamped_now():
    """A double (or a pre-field payload) with no `as_of` at all still builds a card."""
    from types import SimpleNamespace

    from app.services import ownership_snapshot_service as oss

    holders = SimpleNamespace(
        symbol="KO",
        shareholder_breakdown=SimpleNamespace(institutions_percent=60.0, insiders_percent=1.0,
                                              public_other_percent=39.0),
        insider_data=SimpleNamespace(summary=SimpleNamespace(total_net_flow=0.0,
                                                             is_positive=True)),
        hedge_funds_data=SimpleNamespace(summary=SimpleNamespace(total_net_flow=1.0,
                                                                 is_positive=True)),
    )
    with _Window() as w:
        card = oss.OwnershipSnapshotService.__new__(
            oss.OwnershipSnapshotService)._compute_from_holders(holders)
    assert w.holds(card.computed_at)


# ── 5. Profitability and valuation keep the build time ───────────────────────────


@pytest.mark.asyncio
async def test_profitability_keeps_its_build_time_even_over_an_old_profit_power_row(monkeypatch):
    """Its main legs are fresh FMP reads at build; Profit Power (≤ 24 h, its own `as_of`) only
    fills a margin as a fallback, so the card's age is its build time."""
    from app.services import profit_power_service
    from app.services import profitability_snapshot_service as ps

    pp = ProfitPowerResponse(
        symbol="MCD", quarterly=[], as_of=_ago(30).isoformat(), annual=[
            ProfitPowerDataPointSchema(period="2024", gross_margin=50.0, operating_margin=40.0,
                                       net_margin=25.0),
            ProfitPowerDataPointSchema(period="2025", gross_margin=55.0, operating_margin=44.0,
                                       net_margin=30.0),
        ])

    class _ProfitPower:
        async def get_profit_power(self, ticker):
            return pp

    monkeypatch.setattr(profit_power_service, "get_profit_power_service", lambda: _ProfitPower())
    monkeypatch.setattr(ps, "get_sector_benchmark_lookup", lambda: _Lookup({
        "gross_margin": (0.40, "industry"), "operating_margin": (0.15, "industry"),
        "net_margin": (0.08, "sector"), "roe": (0.20, "sector"), "roa": (0.06, "industry"),
    }))
    svc = ps.ProfitabilitySnapshotService.__new__(ps.ProfitabilitySnapshotService)
    svc.supabase = None
    svc.fmp = _FakeFMP(
        get_company_profile={"symbol": "MCD", "sector": "Consumer Cyclical",
                             "industry": "Restaurants", "mktCap": 2.0e11},
        get_ratios_ttm=[{"revenuePerShareTTM": 36.0, "grossProfitMarginTTM": 0.57,
                         "operatingProfitMarginTTM": 0.46, "netProfitMarginTTM": 0.32,
                         "debtToEquityRatioTTM": 1.2}],
        get_key_metrics_ttm=[{"returnOnEquityTTM": 0.30, "returnOnAssetsTTM": 0.14}],
        get_balance_sheet=[{"totalStockholdersEquity": 5.0e9}],
    )
    with _Window() as w:
        snap, _ = await svc._compute_with_status("MCD")
    assert w.holds(snap.computed_at), (snap.computed_at, w.before, w.after)


@pytest.mark.asyncio
async def test_valuation_keeps_its_build_time(monkeypatch):
    from app.services import valuation_snapshot_service as vss

    monkeypatch.setattr(vss.settings, "DCF_ENABLED", False)
    monkeypatch.setattr(vss, "get_sector_benchmark_lookup", lambda: _Lookup({
        "pe_ratio": (22.4, "industry"), "ps_ratio": (0.98, "sector"),
        "pfcf_ratio": (16.0, "sector"),
    }))
    svc = vss.ValuationSnapshotService.__new__(vss.ValuationSnapshotService)
    svc.supabase = None
    svc.fmp = _FakeFMP(
        get_company_profile={"symbol": "KO", "sector": "Consumer Defensive",
                             "industry": "Beverages - Non-Alcoholic",
                             "mktCap": 300_000_000_000},
        get_ratios_ttm=[{"priceToEarningsRatioTTM": 29.12, "priceToSalesRatioTTM": 7.35,
                         "priceToFreeCashFlowRatioTTM": 25.83}],
        get_key_metrics_ttm=[{"freeCashFlowYieldTTM": 0.0387}],
        get_cash_flow_statement=[{"freeCashFlow": 4.29e9}],
        get_dcf={},
    )
    with _Window() as w:
        snap, _ = await svc._compute_with_status("KO")
    assert w.holds(snap.computed_at), (snap.computed_at, w.before, w.after)


def test_only_the_three_copying_cards_use_the_data_time_helper():
    """Source scan (AST names, so comments and strings never count): the helper is called by
    health, growth and ownership only, and each of those calls it exactly once."""
    import ast
    from pathlib import Path

    import warnings

    def _callee(func: ast.AST) -> Optional[str]:
        if isinstance(func, ast.Name):
            return func.id
        if isinstance(func, ast.Attribute):
            return func.attr
        return None

    services = Path(__file__).resolve().parents[1] / "app" / "services"
    users: Dict[str, int] = {}
    for path in sorted(services.rglob("*.py")):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # another module's invalid escape is not ours
            tree = ast.parse(path.read_text(encoding="utf-8"))
        n = sum(
            1 for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _callee(node.func) == "snapshot_data_time"
        )
        if n:
            users[path.name] = n
    assert users == {
        "health_snapshot_service.py": 1,
        "growth_snapshot_service.py": 1,
        "ownership_snapshot_service.py": 1,
    }, users
