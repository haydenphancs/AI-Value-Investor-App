"""
Tracking service — alert roll-up correctness (analyst / whale / insider).

Guards three fixes:
1. Analyst: EVERY material grade change per ticker surfaces (not just the
   first), so "N rating changes" counts changes, not tickers.
2. Whale: institutional (13F, exact) and congressional (STOCK Act range) trades
   on the same ticker/action stay in SEPARATE items — a precise 13F figure is
   never flipped into a fuzzy range or mislabeled is_congress.
3. Insider: items order by the exact raw_amount, not a rounding-lossy label.

Inline fakes only — no network / Supabase.
Run: cd backend && ./venv/bin/pytest tests/test_tracking_alert_rollups.py -x
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.services import tracking_service as tsvc
from app.services.tracking_service import TrackingService
from _price_fakes import PriceFromFMPFake


_RECENT = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")


# ════════════════════════════ Analyst rollup ═════════════════════════════


class _GradesFMP:
    def __init__(self, grades):
        self._grades = grades

    async def get_grades(self, ticker, limit=20):
        return self._grades.get(ticker.upper(), [])


def _grade(firm, action, prev, new):
    return {
        "publishedDate": _RECENT,
        "gradingCompany": firm,
        "action": action,
        "previousGrade": prev,
        "newGrade": new,
        "priceTarget": 200.0,
        "previousPriceTarget": 180.0,
    }


@pytest.fixture
def licensed_analyst(monkeypatch):
    """Pretend the analyst package is on the Order Form.

    `_get_analyst_rating_alerts` is now gated on the entitlement manifest, because
    `grades` answers 402 and the ungated version fanned out one doomed call per watchlist
    ticker on every refresh. Without this fixture the roll-up tests below would pass
    VACUOUSLY — the gate returns `[]` before any of the logic they exist to cover runs, so
    even `test_analyst_maintains_are_filtered_out` would go green against a function that
    had been deleted.

    The logic is deliberately kept (hide, don't delete) so it returns the day the package
    is bought; this fixture is what keeps it tested in the meantime.
    """
    monkeypatch.setattr(
        "app.services.tracking_service.analyst_section_available", lambda: True
    )


@pytest.mark.asyncio
async def test_analyst_alerts_are_skipped_while_the_package_is_unlicensed():
    """The gate itself. `grades` is 402, so the alert can never fire — and the ungated
    path issued (and logged) one guaranteed failure per watchlist ticker to learn that."""
    svc = TrackingService()

    # ⚠️ A fake that RAISES proves nothing here, and the first version of this test used
    # one: `_fetch_one` catches every exception and returns `[]`, so the assertion passed
    # whether or not the gate existed. Mutation-testing caught it. Record the calls and
    # assert on the CALL LIST — the observable difference is that no call is made at all.
    calls: list = []

    class _Recording:
        async def get_grades(self, ticker, limit=20):
            calls.append(ticker)
            return [_grade("Goldman Sachs", "upgrade", "Neutral", "Buy")]

    svc.fmp = _Recording()
    from app.services._analyst_common import analyst_section_available

    assert analyst_section_available() is False, "premise: the package is unlicensed"
    assert await svc._get_analyst_rating_alerts(["CRM", "AAPL", "MSFT"]) == []
    assert calls == [], (
        f"the gate is gone — {len(calls)} guaranteed-402 call(s) were issued, one per "
        "watchlist ticker, each caught and logged, to arrive at the same empty result"
    )


@pytest.mark.asyncio
async def test_analyst_surfaces_every_material_change_per_ticker(licensed_analyst):
    svc = TrackingService()
    svc.fmp = _GradesFMP({
        "CRM": [
            _grade("Goldman Sachs", "downgrade", "Buy", "Neutral"),
            _grade("Morgan Stanley", "upgrade", "Neutral", "Overweight"),
        ]
    })
    svc.price = PriceFromFMPFake(svc.fmp)
    alerts = await svc._get_analyst_rating_alerts(["CRM"])
    assert len(alerts) == 1
    items = alerts[0].analyst_rating_items
    assert len(items) == 2, "both firms' actions must surface, not just the first"
    assert {it.firm_name for it in items} == {"Goldman Sachs", "Morgan Stanley"}
    assert {it.rating_action for it in items} == {"upgrade", "downgrade"}
    assert "2 rating changes" in alerts[0].description
    assert "CRM" in alerts[0].description


@pytest.mark.asyncio
async def test_analyst_dedups_same_firm_multiple_rows(licensed_analyst):
    svc = TrackingService()
    svc.fmp = _GradesFMP({
        "CRM": [
            _grade("Goldman Sachs", "upgrade", "Neutral", "Buy"),
            _grade("Goldman Sachs", "upgrade", "Neutral", "Buy"),  # dup firm
        ]
    })
    svc.price = PriceFromFMPFake(svc.fmp)
    alerts = await svc._get_analyst_rating_alerts(["CRM"])
    assert len(alerts) == 1
    assert len(alerts[0].analyst_rating_items) == 1
    assert "1 rating change" in alerts[0].description


@pytest.mark.asyncio
async def test_analyst_maintains_are_filtered_out(licensed_analyst):
    """A 'maintain' is not news, so it must not raise an alert.

    ⚠️ `assert alerts == []` ALONE is vacuous now, and mutation-testing proved it: the
    entitlement gate also returns `[]`, so this passed with the licensed fixture removed —
    i.e. while the filtering logic never ran at all. Assert that the fetch HAPPENED as
    well, which is the one thing the gated path cannot produce.
    """
    svc = TrackingService()
    calls: list = []

    class _Recording(_GradesFMP):
        async def get_grades(self, ticker, limit=20):
            calls.append(ticker)
            return await super().get_grades(ticker, limit)

    svc.fmp = _Recording({
        "CRM": [_grade("Barclays", "maintain", "Buy", "Buy")]  # non-material
    })
    svc.price = PriceFromFMPFake(svc.fmp)
    alerts = await svc._get_analyst_rating_alerts(["CRM"])
    assert calls == ["CRM"], "the filtering logic never ran — this was gated, not filtered"
    assert alerts == []


# ════════════════════════════ Whale rollup ═══════════════════════════════


class _WhaleTable:
    def __init__(self, rows):
        self._rows = rows

    def select(self, *a, **k): return self
    def eq(self, *a, **k): return self
    def in_(self, *a, **k): return self
    def gte(self, *a, **k): return self
    def order(self, *a, **k): return self
    def limit(self, *a, **k): return self
    def range(self, *a, **k): return self

    def execute(self):
        class _R:
            pass
        r = _R()
        r.data = self._rows
        return r


class _WhaleSupabase:
    def __init__(self, rows):
        self._rows = rows

    def table(self, name):
        return _WhaleTable(self._rows if name == "whale_trades" else [])


def _wrow(action, amount, amount_range, whale_id, name):
    return {
        "ticker": "CRM", "company_name": "Salesforce", "action": action,
        "amount": amount, "amount_range": amount_range,
        "date": _RECENT, "created_at": datetime.now().isoformat(),
        "whale_id": whale_id,
        "whales": {"name": name, "avatar_url": None, "firm_name": None},
    }


@pytest.mark.asyncio
async def test_whale_13f_and_congress_on_same_ticker_stay_separate(monkeypatch):
    rows = [
        _wrow("BOUGHT", 2_000_000_000.0, None, "inst1", "Citadel"),          # 13F exact
        _wrow("BOUGHT", 8_000.0, "$1,001 - $15,000", "rep1", "Ro Khanna"),   # congress range
    ]
    monkeypatch.setattr(tsvc, "get_supabase", lambda: _WhaleSupabase(rows))
    svc = TrackingService()
    alerts = await svc._get_whale_trade_alerts(["CRM"])

    assert len(alerts) == 1
    bought = alerts[0]
    assert bought.action == "bought"
    items = {it.is_congress: it for it in bought.whale_trade_items}
    assert set(items.keys()) == {True, False}, "13F and congress must be distinct items"

    inst = items[False]
    assert inst.is_congress is False
    assert inst.amount == "$2.00B"            # exact, never a fuzzy range
    assert inst.raw_amount == pytest.approx(2_000_000_000.0)

    cong = items[True]
    assert cong.is_congress is True
    assert "–" in cong.amount                  # honest STOCK Act range
    assert cong.raw_amount == pytest.approx(8_000.0)

    # Largest first, and the ticker appears once in the sentence despite 2 items.
    assert bought.whale_trade_items[0].raw_amount >= bought.whale_trade_items[1].raw_amount
    assert bought.description.count("CRM") == 1


# ════════════════════════════ Insider rollup ═════════════════════════════


class _InsiderFMP:
    def __init__(self, trades):
        self._trades = trades

    async def get_insider_trading(self, ticker, limit=30):
        return self._trades.get(ticker.upper(), [])


def _tx(shares, price, name):
    return {
        "transactionDate": _RECENT,
        "transactionType": "S-Sale",
        "securitiesTransacted": shares,
        "price": price,
        "reportingName": name,
        "typeOfOwner": "CFO",
    }


@pytest.mark.asyncio
async def test_insider_items_order_by_exact_amount_not_label():
    # X = $999,900 and Y = $1,040,000 BOTH format to "$1.0M", so a label-based
    # sort would tie and keep input order [X, Y]; sorting by raw_amount must put
    # the genuinely-larger Y first.
    svc = TrackingService()
    svc.fmp = _InsiderFMP({
        "X": [_tx(9_999, 100.0, "Alice Smith")],     # 999_900
        "Y": [_tx(10_400, 100.0, "Bob Jones")],      # 1_040_000
    })
    svc.price = PriceFromFMPFake(svc.fmp)
    alerts = await svc._get_insider_transaction_alerts(["X", "Y"])
    sold = [a for a in alerts if a.action == "sold"]
    assert len(sold) == 1
    items = sold[0].insider_transaction_items
    assert [it.ticker for it in items] == ["Y", "X"]
    assert items[0].raw_amount > items[1].raw_amount


@pytest.mark.asyncio
async def test_insider_below_threshold_is_dropped():
    svc = TrackingService()
    svc.fmp = _InsiderFMP({"Z": [_tx(100, 100.0, "Tiny Trader")]})  # $10K < $100K
    svc.price = PriceFromFMPFake(svc.fmp)
    alerts = await svc._get_insider_transaction_alerts(["Z"])
    assert alerts == []


# ── What counts as "this week" (2026-12-19) ─────────────────────────────


_NOW = datetime(2026, 11, 20, 12, 0)


def _stored(i, **over):
    """A politician's trade disclosed and stored two days ago, as PostgREST returns it."""
    base = {
        "id": f"t{i}", "ticker": "CRM", "company_name": "Salesforce", "action": "BOUGHT",
        "amount": 8_000.5, "amount_range": "$1,001 - $15,000", "date": "2026-10-20",
        "disclosure_date": "2026-11-18", "created_at": "2026-11-18T02:00:00+00:00",
        "whale_id": "rep1", "whales": {"name": "Ro Khanna", "avatar_url": None, "firm_name": None},
        "whale_trade_groups": {"created_at": "2026-11-18T01:59:58+00:00"},
    }
    return {**base, **over}


def _card(monkeypatch, rows):
    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return _NOW if tz is None else _NOW.replace(tzinfo=tz)
    monkeypatch.setattr(tsvc, "datetime", _Clock)
    monkeypatch.setattr(tsvc, "get_supabase", lambda: _WhaleSupabase(rows))
    import asyncio
    alerts = asyncio.run(TrackingService()._get_whale_trade_alerts(["CRM"]))
    return alerts[0].whale_trade_items if alerts else []


@pytest.mark.parametrize("over,kept", [
    ({}, True),
    ({"disclosure_date": "2026-11-06"}, True),               # 14 days: the last day in
    ({"disclosure_date": "2026-11-05"}, False),              # a history backfill
    ({"disclosure_date": "2021-03-02"}, False),
    ({"disclosure_date": None}, True),                       # unknown is kept …
    ({"disclosure_date": None, "date": "2021-03-02"}, True),  # … never judged on the trade day
    ({"created_at": "2026-11-12T02:00:00+00:00"}, False),    # stored eight days ago
    ({"created_at": None}, True),
    ({"created_at": "junk"}, True),
    # A row added to a group stored a week before it: a repair, not a filing.
    ({"whale_trade_groups": {"created_at": "2026-11-08T02:00:00+00:00"}}, False),
    ({"whale_trade_groups": None}, True),
    # A 13F trade re-derived weeks after its filing was stored.
    ({"amount_range": None, "disclosure_date": None, "date": "2026-09-30",
      "whale_trade_groups": {"created_at": "2026-10-25T02:00:00+00:00"}}, False),
    ({"amount_range": None, "disclosure_date": None, "date": "2026-09-30"}, True),
])
def test_only_this_weeks_news_reaches_the_card(monkeypatch, over, kept):
    assert bool(_card(monkeypatch, [_stored(1, **over)])) is kept


def test_a_re_dated_copy_does_not_double_the_dollars(monkeypatch):
    first = _stored(1, created_at="2026-11-10T02:00:00+00:00",
                    whale_trade_groups={"created_at": "2026-11-10T02:00:00+00:00"})
    moved = _stored(2, date="2026-10-21")
    # The original was stored ten days ago, so the copy is not news either.
    assert _card(monkeypatch, [moved, first]) == []
    # Two lots of ONE filing are two trades.
    items = _card(monkeypatch, [_stored(1), _stored(2, date="2026-10-21")])
    assert items[0].raw_amount == pytest.approx(16_001.0)


def test_the_lead_is_the_largest_trader_whatever_the_row_order(monkeypatch):
    def who(i, wid, name, amount):
        return _stored(i, whale_id=wid, amount=amount,
                       whales={"name": name, "avatar_url": None, "firm_name": " "})
    rows = [who(1, "a", "Small", 8_000.5), who(2, "b", "Big", 30_000.0),
            who(3, "b", "Big", 30_000.0), who(4, "c", "Middle", 50_000.0),
            who(5, "d", None, 900_000.0), who(6, "e", "Nan", float("nan"))]
    for order in (rows, rows[::-1], rows[3:] + rows[:3]):
        item = _card(monkeypatch, order)[0]
        assert (item.lead_whale_id, item.lead_whale_name) == ("b", "Big")
        assert item.lead_whale_firm is None
    tie = [who(1, "z", "Beta", 5.0), who(2, "y", "Alpha", 5.0)]
    assert {_card(monkeypatch, o)[0].lead_whale_name for o in (tie, tie[::-1])} == {"Alpha"}
