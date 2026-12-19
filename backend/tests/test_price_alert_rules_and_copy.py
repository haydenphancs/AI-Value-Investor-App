"""Price alerts: which rules may be switched on, what the list returns, and the push copy.

Four defects (2026-12-19): an index or commodity rule was accepted though no quote can ever
arrive for it; re-enabling fired rules walked past both limits, and an older active rule
fell out of the app while it kept sending; a SHIB alert was announced as "above $0.00"; a
12.3% fall was announced as "moved 5%". Plus the PATCH door's live seed. No network.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import app.api.v1.endpoints.price_alerts as pa
from app.config import settings
from app.schemas.price_alerts import CreatePriceAlertRequest, UpdatePriceAlertRequest
from app.services.price_alert_service import (
    PriceAlertInvalid,
    PriceAlertLimitReached,
    PriceAlertService,
    PriceAlertUnavailable,
    format_alert_price,
)

USER = {"id": "u1"}


class _Table:
    """`price_alerts` with the filters, ordering and limit PostgREST would apply."""

    def __init__(self, rows):
        self.rows = rows
        self.fail_reads = False

    def table(self, name):
        assert name == "price_alerts"
        return _Query(self)


class _Query:
    def __init__(self, db):
        self.db, self.op, self.payload = db, "select", None
        self.filters, self.orders, self.n = {}, [], None

    def select(self, *_a):
        return self

    def insert(self, row):
        self.op, self.payload = "insert", dict(row)
        return self

    def update(self, patch):
        self.op, self.payload = "update", dict(patch)
        return self

    def eq(self, col, val):
        self.filters[col] = val
        return self

    def order(self, col, desc=False):
        self.orders.append((col, desc))
        return self

    def limit(self, n):
        self.n = n
        return self

    def execute(self):
        if self.op == "insert":
            row = {"id": f"new{len(self.db.rows)}", "is_active": True, **self.payload}
            self.db.rows.append(row)
            return SimpleNamespace(data=[dict(row)])
        if self.op == "select" and self.db.fail_reads:
            raise TimeoutError("db")
        hit = [r for r in self.db.rows if all(r.get(k) == v for k, v in self.filters.items())]
        if self.op == "update":
            for r in hit:
                r.update(self.payload)
        for col, desc in reversed(self.orders):
            hit = sorted(hit, key=lambda r: r[col], reverse=desc)
        return SimpleNamespace(data=[dict(r) for r in hit[:self.n]])


def _row(i, *, active=True, ticker=None, created=None, **over):
    return {"id": f"r{i}", "user_id": "u1", "ticker": ticker or f"T{i}", "kind": "price_above",
            "threshold": 250.0, "repeat_mode": "once", "armed": active, "last_price": 240.0,
            "trigger_count": 0, "is_active": active,
            "created_at": created or f"2026-01-01T00:00:{i:04d}", **over}


def _svc(rows):
    svc = object.__new__(PriceAlertService)
    svc.supabase = _Table(rows)
    return svc


def _create(svc, ticker, asset_type="stock"):
    return svc.create("u1", ticker=ticker, kind="price_above", threshold=700, asset_type=asset_type)


# ── no live price source ──────────────────────────────────────────────────────


@pytest.mark.parametrize("ticker,asset_type", [
    ("^GSPC", "index"), ("^gspc", "index"), ("GCUSD", "commodity"), ("CLUSD", "commodity"),
    ("EURUSD", "stock"),
])
def test_a_rule_no_quote_can_ever_reach_is_refused(ticker, asset_type):
    svc = _svc([])
    with pytest.raises(PriceAlertInvalid, match="aren't available"):
        _create(svc, ticker, asset_type)
    assert svc.supabase.rows == []


@pytest.mark.parametrize("ticker", ["AAPL", "SPY", "BTC", "BTCUSD", "SHIBUSD", "BRK-B", "SHOP.TO"])
def test_a_priced_symbol_is_still_accepted(ticker):
    assert _create(_svc([]), ticker)["ticker"] == ticker


def test_a_dead_rule_already_stored_cannot_be_switched_back_on_but_can_be_turned_off():
    svc = _svc([_row(1, ticker="^GSPC", active=False)])
    with pytest.raises(PriceAlertInvalid):
        svc.update("u1", "r1", {"is_active": True})
    svc = _svc([_row(1, ticker="^GSPC")])
    assert svc.update("u1", "r1", {"is_active": False})["is_active"] is False


# ── limits on re-enable ───────────────────────────────────────────────────────


def test_re_enabling_past_the_user_limit_is_refused():
    cap = settings.PRICE_ALERT_MAX_PER_USER
    rows = [_row(i) for i in range(cap)] + [_row(99, active=False)]
    svc = _svc(rows)
    with pytest.raises(PriceAlertLimitReached, match=f"up to {cap} price alerts"):
        svc.update("u1", "r99", {"is_active": True})
    assert rows[-1]["is_active"] is False
    # One slot free → allowed.
    rows[0]["is_active"] = False
    assert svc.update("u1", "r99", {"is_active": True})["is_active"] is True


def test_re_enabling_past_the_ticker_limit_is_refused():
    cap = settings.PRICE_ALERT_MAX_PER_TICKER_PER_USER
    svc = _svc([_row(i, ticker="AAPL") for i in range(cap)] + [_row(99, ticker="AAPL", active=False)])
    with pytest.raises(PriceAlertLimitReached, match="per ticker"):
        svc.update("u1", "r99", {"is_active": True})


def test_at_the_limit_every_other_edit_still_works():
    cap = settings.PRICE_ALERT_MAX_PER_USER
    svc = _svc([_row(i) for i in range(cap)] + [_row(99, active=False)])
    assert svc.update("u1", "r3", {"is_active": True})["is_active"] is True     # idempotent
    assert svc.update("u1", "r3", {"threshold": 9})["threshold"] == 9
    assert svc.update("u1", "r99", {"threshold": 9})["is_active"] is False
    assert svc.update("u1", "r3", {"is_active": False})["is_active"] is False


def test_an_unreadable_quota_is_unavailable_not_a_free_pass():
    svc = _svc([_row(1, active=False)])
    svc.supabase.fail_reads = True
    with pytest.raises(PriceAlertUnavailable):
        svc.update("u1", "r1", {"is_active": True})
    assert svc.supabase.rows[0]["is_active"] is False


# ── the list ──────────────────────────────────────────────────────────────────


def test_the_list_returns_every_active_rule_first_and_bounds_only_the_off_ones():
    bound = settings.PRICE_ALERT_MAX_PER_USER * 2
    old_active = [_row(i) for i in range(bound + 5)]              # an account already over the cap
    newer_off = [_row(1000 + i, active=False) for i in range(bound + 5)]
    out = _svc(newer_off + old_active).list_for_user("u1")
    assert [r["id"] for r in out[:bound + 5]] == [f"r{i}" for i in reversed(range(bound + 5))]
    assert [r["id"] for r in out[bound + 5:]] == [
        f"r{1000 + i}" for i in reversed(range(5, bound + 5))
    ]


def test_the_list_is_still_scoped_to_the_ticker():
    svc = _svc([_row(1, ticker="AAPL"), _row(2, ticker="MSFT")])
    assert [r["id"] for r in svc.list_for_user("u1", "aapl")] == ["r1"]
    assert _svc([]).list_for_user("u1") == []


# ── the price and the copy ────────────────────────────────────────────────────


@pytest.mark.parametrize("price,text", [
    (0.00002, "$0.00002"), (0.0000212, "$0.0000212"), (0.0000085, "$0.0000085"),
    (0.0042, "$0.0042"), (0.5, "$0.50"), (0.1, "$0.10"), (0.123456789, "$0.123457"),
    (0.001, "$0.001"), (1e-9, "$0.000000001"), (0.9999999, "$1.00"),
    (1, "$1.00"), (1.005, "$1.00"), (250, "$250.00"), (1234.5, "$1,234.50"), (0, "$0.00"),
])
def test_the_price_is_never_rounded_away_below_a_dollar(price, text):
    assert format_alert_price(price) == text


def _copy(price, change=None, **rule):
    base = {"ticker": "AAPL", "kind": "price_above", "threshold": 250.0}
    return PriceAlertService.fire_copy({**base, **rule}, price, None, change)


def test_a_small_coin_is_announced_at_its_real_price():
    assert _copy(0.0000212, ticker="SHIBUSD", threshold="0.00002") == (
        "SHIBUSD is above $0.00002", "SHIBUSD is trading at $0.0000212.",
    )
    assert _copy(262.1) == ("AAPL is above $250.00", "AAPL is trading at $262.10.")


def test_a_percent_alert_states_the_real_move_and_its_direction():
    pct = {"kind": "percent_move", "threshold": 5}
    assert _copy(88.0, -12.3, **pct) == (
        "AAPL is down 12.3% today", "Now $88.00 — past your 5% alert.",
    )
    assert _copy(0.0000212, 8.04, ticker="SHIBUSD", **pct) == (
        "SHIBUSD is up 8.0% in 24 hours", "Now $0.0000212 — past your 5% alert.",
    )
    # A listed security under a coin's ticker is a session move, not a 24-hour one.
    assert _copy(34.0, 6, ticker="BTC", **pct)[0] == "BTC is up 6.0% today"


@pytest.mark.parametrize("move,threshold,shown", [
    (5.04, 5, "5.0"), (-5.04, 5.04, "5.04"), (0.012, 0.012, "0.012"), (5.0, 5, "5.0"),
    (33.33333, 33.33333, "33.3333"), (1234.567, 5, "1234.6"),
])
def test_the_shown_move_is_never_below_the_threshold_it_passed(move, threshold, shown):
    title, _ = _copy(10.0, move, kind="percent_move", threshold=threshold)
    assert f" {shown}% today" in title


@pytest.mark.parametrize("change", [None, float("nan"), "x", 0])
def test_an_unreadable_move_falls_back_to_the_threshold_wording(change):
    assert _copy(88.0, change, kind="percent_move", threshold=5) == (
        "AAPL moved 5%", "AAPL is at $88.00 — past your 5% alert.",
    )


def test_a_percent_alert_with_no_price_does_not_print_zero_dollars():
    assert _copy(0.0, -6, kind="percent_move", threshold=5)[1] == "Past your 5% alert."


# ── the endpoints ─────────────────────────────────────────────────────────────


class _Prices:
    def __init__(self, rows=(), error=None):
        self.rows, self.error, self.asked = rows, error, []

    async def get_quotes_list(self, symbols):
        self.asked.append(list(symbols))
        if self.error:
            raise self.error
        return self.rows


def _wire(monkeypatch, rows, prices):
    svc = _svc(rows)
    monkeypatch.setattr(pa, "get_price_alert_service", lambda: svc)
    monkeypatch.setattr(pa, "price_source", lambda: prices)
    return svc


def _body(resp):
    return json.loads(resp.body)


@pytest.mark.asyncio
async def test_re_enabling_seeds_from_a_live_quote(monkeypatch):
    prices = _Prices([{"symbol": "MSFT", "price": 1}, {"symbol": "AAPL", "price": 249.0}])
    _wire(monkeypatch, [_row(1, ticker="AAPL", active=False, last_price=255.0)], prices)
    out = await pa.update_price_alert("r1", UpdatePriceAlertRequest(is_active=True), user=USER)
    assert out.is_active and out.armed and out.last_price == 249.0
    assert prices.asked == [["AAPL"]]


@pytest.mark.asyncio
async def test_a_new_threshold_seeds_too(monkeypatch):
    prices = _Prices([{"symbol": "AAPL", "price": 249.0}])
    _wire(monkeypatch, [_row(1, ticker="AAPL")], prices)
    out = await pa.update_price_alert("r1", UpdatePriceAlertRequest(threshold=300), user=USER)
    assert out.threshold == 300 and out.last_price == 249.0


@pytest.mark.asyncio
@pytest.mark.parametrize("prices", [
    _Prices(error=TimeoutError("quote")), _Prices(None), _Prices([]),
    _Prices([{"symbol": "AAPL", "price": float("nan")}]), _Prices(["garbage"]),
])
async def test_a_failed_quote_never_fails_the_edit(monkeypatch, prices):
    _wire(monkeypatch, [_row(1, ticker="AAPL", active=False, last_price=255.0)], prices)
    out = await pa.update_price_alert("r1", UpdatePriceAlertRequest(is_active=True), user=USER)
    assert out.is_active and out.last_price is None, "the stale stored price is never reused"


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [
    {"is_active": False}, {"repeat_mode": "daily"}, {"note": "x"}, {"is_active": True},
    {"is_active": False, "threshold": 9},
])
async def test_an_edit_that_re_arms_nothing_costs_no_quote(monkeypatch, patch):
    prices = _Prices([{"symbol": "AAPL", "price": 249.0}])
    _wire(monkeypatch, [_row(1, ticker="AAPL")], prices)
    await pa.update_price_alert("r1", UpdatePriceAlertRequest(**patch), user=USER)
    assert prices.asked == []


@pytest.mark.asyncio
async def test_re_enabling_at_the_limit_answers_409(monkeypatch):
    rows = [_row(i) for i in range(settings.PRICE_ALERT_MAX_PER_USER)] + [_row(99, active=False)]
    _wire(monkeypatch, rows, _Prices([]))
    resp = await pa.update_price_alert("r99", UpdatePriceAlertRequest(is_active=True), user=USER)
    assert resp.status_code == 409 and _body(resp)["error_code"] == "PRICE_ALERT_LIMIT_REACHED"


@pytest.mark.asyncio
async def test_a_missing_or_foreign_rule_is_404_and_costs_no_quote(monkeypatch):
    prices = _Prices([])
    _wire(monkeypatch, [_row(1, active=False, user_id="someone-else")], prices)
    resp = await pa.update_price_alert("r1", UpdatePriceAlertRequest(is_active=True), user=USER)
    assert resp.status_code == 404 and prices.asked == []


@pytest.mark.asyncio
async def test_creating_on_an_index_answers_a_typed_400(monkeypatch):
    svc = _wire(monkeypatch, [], _Prices([]))
    resp = await pa.create_price_alert(
        CreatePriceAlertRequest(ticker="^GSPC", kind="price_above", threshold=700,
                                asset_type="index"), user=USER)
    body = _body(resp)
    assert resp.status_code == 400 and body["error_code"] == "INVALID_INPUT"
    assert body["user_message"] == (
        "Price alerts aren't available for ^GSPC. We don't have a live price to watch for it."
    )
    assert svc.supabase.rows == []
