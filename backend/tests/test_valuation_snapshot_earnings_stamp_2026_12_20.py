"""The Price card's 24h row drops on report day, like the Financial Health row (2026-12-20).

NVDA 2026-11-18: the report's Valuation card read P/E 19.64 on the old four quarters while the
same report's own signals said 16.6. `_check_supabase_cache` knew only an age. Now the row
carries the earnings calendar's next date and is a miss from that day on; a build whose calendar
could not be read — or whose figures do not hold the just-released quarter yet — is served and
never written. Hermetic: fake clients, fake Supabase table.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone

import pytest

from app.config import settings
from app.integrations.fmp import FMPNotEntitledException, FMPRateLimitException
from app.services import _earnings_common, health_check_service
from app.services import valuation_snapshot_service as vss
from tests._pinned_clock import pin_clock
from tests.test_health_snapshot_parity_2026_11_14 import _NoPeers, _RecordingFMP, _Rows

_FAR = "2099-01-15"

#: ONE fixed "now" for every date below AND for the code under test. `_day(1)` in a parametrize
#: list is computed at COLLECTION: from the real clock it became "today" when a long run crossed
#: 00:00 UTC before this test ran (2026-12-23), and the row stamped "tomorrow" read as passed.
_NOW_UTC = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch):
    pin_clock(monkeypatch, _NOW_UTC, vss, health_check_service, _earnings_common)


def _day(offset: int) -> str:
    return (_NOW_UTC.date() + timedelta(days=offset)).isoformat()


def _svc(monkeypatch, *, calendar=None, bs_date=None, rows=None, **answers):
    monkeypatch.setattr(vss, "get_sector_benchmark_lookup", lambda: _NoPeers())
    for name in ("_cache", "_inflight", "_degraded_by_key", "_build_stamp_by_key"):
        monkeypatch.setattr(vss, name, {})
    monkeypatch.setattr(settings, "DCF_ENABLED", False)
    monkeypatch.setattr(settings, "DCF_SHADOW", False)
    svc = vss.ValuationSnapshotService.__new__(vss.ValuationSnapshotService)
    svc.fmp = _RecordingFMP({
        "get_company_profile": {"sector": "Technology", "industry": "Semiconductors",
                                "mktCap": 4e12, "currency": "USD"},
        "get_ratios_ttm": [{"priceToEarningsRatioTTM": 19.64}],
        "get_key_metrics_ttm": [{}],
        "get_balance_sheet": [{"date": bs_date}] if bs_date else [],
        "get_earning_calendar_full": [] if calendar is None else calendar, **answers})
    svc.supabase = _Rows(rows)
    return svc


async def _serve(svc):
    snap, degraded = await svc.get_price_snapshot_with_status("NVDA")
    for _ in range(30):
        if svc.supabase.upserts:
            break
        await asyncio.sleep(0.01)
    return snap, degraded, svc.supabase.upserts


def _row(svc_row=None, **over):
    body = {"category": "Price", "rating": 4, "metrics": [], vss._DCF_SOURCE_KEY: False,
            vss._VERSION_KEY: vss._SNAPSHOT_PAYLOAD_VERSION, vss._NEXT_EARNINGS_KEY: _FAR}
    body.update(over)
    body = {k: v for k, v in body.items() if v is not ...}
    return [{"response_json": body, "cached_at": _NOW_UTC.isoformat()}]


@pytest.mark.asyncio
async def test_a_clean_build_stores_the_next_report_date(monkeypatch):
    svc = _svc(monkeypatch, calendar=[{"date": _FAR}, {"date": _day(-90), "epsActual": 1.0},
                                      None, "junk", {"date": "n/a"}])
    _snap, degraded, writes = await _serve(svc)
    assert degraded == [] and len(writes) == 1
    body = writes[0]["response_json"]
    assert body[vss._NEXT_EARNINGS_KEY] == _FAR
    assert body[vss._VERSION_KEY] == vss._SNAPSHOT_PAYLOAD_VERSION >= 13
    call = next(c for c in svc.fmp.calls if c[0] == "get_earning_calendar_full")
    assert call[2] == {"raise_errors": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("calendar", [[], FMPNotEntitledException("402")])
async def test_no_pending_report_is_stored_as_none(calendar, monkeypatch):
    _snap, degraded, writes = await _serve(_svc(monkeypatch, calendar=calendar))
    assert degraded == [] and writes[0]["response_json"][vss._NEXT_EARNINGS_KEY] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("calendar", [FMPRateLimitException("429"), RuntimeError("x"),
                                      {"Error Message": "limit"}, asyncio.CancelledError()])
async def test_an_unread_calendar_is_served_clean_but_never_written(calendar, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING):
        snap, degraded, writes = await _serve(_svc(monkeypatch, calendar=calendar))
    assert snap.metrics and degraded == [], "the calendar feeds no value: the report may use it"
    assert writes == []
    assert "NOT persisted for NVDA" in caplog.text


@pytest.mark.parametrize("stamp, served", [
    (_FAR, True), (None, True), ("", True), (_day(1), True),
    (_day(0), False), (_day(-1), False), (_day(0) + "T21:00:00", False),
    ("soon", False), (20261118, False), (..., False),
])
def test_the_row_drops_on_report_day_and_without_a_stamp(stamp, served, monkeypatch):
    svc = _svc(monkeypatch, rows=_row(**{vss._NEXT_EARNINGS_KEY: stamp}))
    assert (svc._check_supabase_cache("NVDA") is not None) is served


def test_a_row_of_the_old_version_is_rebuilt(monkeypatch):
    assert _svc(monkeypatch, rows=_row(**{vss._VERSION_KEY: 12}))._check_supabase_cache("NVDA") is None


@pytest.mark.asyncio
async def test_the_cache_only_peek_never_serves_a_passed_row(monkeypatch):
    svc = _svc(monkeypatch, rows=_row(**{vss._NEXT_EARNINGS_KEY: _day(0)}))
    assert await svc.peek_price_snapshot_with_status("NVDA") is None
    assert svc.fmp.calls == []


def test_the_writer_refuses_a_stamp_that_is_not_a_date(monkeypatch):
    svc = _svc(monkeypatch)
    snap = vss.SnapshotItemResponse(category="Price", rating=3, metrics=[])
    svc._upsert_supabase_cache("NVDA", snap, vss.CALENDAR_UNKNOWN)
    assert svc.supabase.upserts == []
    svc._upsert_supabase_cache("NVDA", snap, None)
    assert len(svc.supabase.upserts) == 1


# ── the hours between the release and FMP's statements ───────────────────────


@pytest.mark.asyncio
async def test_a_build_that_still_lacks_the_released_quarter_is_not_written(monkeypatch, caplog):
    """The calendar has moved on to the next quarter, the figures have not: written with that
    far stamp, the row would live the whole 24h on the old year."""
    calendar = [{"date": _FAR}, {"date": _day(0), "epsActual": 2.5}]
    with caplog.at_level(logging.WARNING, logger=vss.__name__):
        snap, degraded, writes = await _serve(
            _svc(monkeypatch, calendar=calendar, bs_date=_day(-115)))
    assert snap.metrics and degraded == [] and writes == []
    assert "[valuation-awaiting-new-quarter] ticker=NVDA" in caplog.text

    _snap, _deg, writes = await _serve(_svc(monkeypatch, calendar=calendar, bs_date=_day(-24)))
    assert len(writes) == 1, "the new quarter is in: an ordinary row again"


_T = date(2026, 11, 18)


@pytest.mark.parametrize("calendar, bs, expected", [
    ([{"date": "2026-11-18", "epsActual": 1}], {"date": "2026-07-26"}, True),
    ([{"date": "2026-11-18", "epsActual": 1}], {"date": "2026-10-25"}, False),
    ([{"date": "2026-11-18", "epsActual": None}], {"date": "2026-07-26"}, False),   # pending
    ([{"date": "2026-11-12", "epsActual": 1}], {"date": "2026-07-26"}, False),      # 6 days: give up
    ([{"date": "2026-11-13", "epsActual": 1}], {"date": "2026-07-26"}, True),
    ([{"date": "2026-11-20", "epsActual": 1}], {"date": "2026-07-26"}, False),      # future "actual"
    # a 10-K filed on its 90-day deadline holds the quarter it reports
    ([{"date": "2026-11-18", "epsActual": 1}], {"date": "2026-08-20"}, False),
    (None, {"date": "2026-07-26"}, False), (RuntimeError("x"), {"date": "2026-07-26"}, False),
    ([None, "x", {"date": 5, "epsActual": 1}], {"date": "2026-07-26"}, False),
    ([{"date": "2026-11-18", "epsActual": 1}], {}, False),
    ([{"date": "2026-11-18", "epsActual": 1}], {"date": "soon"}, False),
    ([{"date": "2026-11-18", "epsActual": 1}], None, False),
])
def test_awaiting_the_reported_quarter(calendar, bs, expected):
    assert vss._awaiting_reported_quarter(calendar, bs, _T) is expected
