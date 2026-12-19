"""Whales read API: what a card, a filing detail, the roster and the feed return.

The shapes that broke in production (2026-12-19 review): a busy politician's filing with more
rows than one capped read returned, so cards said "Top 0 of 271 trades"; a Supabase blip
answered "this investor may no longer be tracked"; a 90-day window on a QUARTER END read "0
trades" for every fund six weeks out of thirteen; a 20-row feed with no fund in it.

`_DB` is a small PostgREST stand-in that HONOURS filters, ordering, `range` and the server's
1,000-row clamp: a fake that ignores them passes against the broken reads.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from postgrest.exceptions import APIError

from app.api.v1.endpoints import whales as ep
from app.integrations.fmp import FMPPartialPageException
from app.schemas.whale import WhaleProfileResponse, WhaleTradeResponse
from app.services import whale_service as ws
from app.services.whale_service import WhaleService

W1 = "11111111-1111-4111-8111-111111111111"
W2 = "22222222-2222-4222-8222-222222222222"
G = "aaaaaaaa-aaaa-4aaa-8aaa-{:012d}"
CLAMP = 1000


class _Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.rows = list(db.tables.get(table, []))
        self.orders, self.window, self.write = [], None, None

    def select(self, *a, **k): return self

    def _keep(self, test):
        self.rows = [r for r in self.rows if test(r)]
        return self

    def eq(self, c, v): return self._keep(lambda r: str(r.get(c)) == str(v))
    def gte(self, c, v): return self._keep(lambda r: str(r.get(c) or "") >= str(v))
    def or_(self, *_): return self

    def in_(self, c, values):
        allowed = {str(v) for v in values}
        return self._keep(lambda r: str(r.get(c)) in allowed)

    def ilike(self, c, v): return self._keep(lambda r: str(r.get(c) or "").lower() == v.lower())

    def order(self, c, desc=False):
        self.orders.append((c, desc))
        return self

    def limit(self, n):
        self.window = (0, n - 1)
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def upsert(self, row, **_):
        self.write = ("upsert", row)
        return self

    def delete(self):
        self.write = ("delete", None)
        return self

    def execute(self):
        self.db.calls.append((self.table, self.write[0] if self.write else "select"))
        exc = self.db.failing.get(self.table)
        if exc is not None:
            raise exc
        if self.write:
            hook = self.db.on_write.get((self.table, self.write[0]))
            if hook:
                hook()
            self.db.writes.append((self.table, *self.write))
            return type("R", (), {"data": []})()
        rows = self.rows
        for col, desc in reversed(self.orders):
            rows = sorted(rows, key=lambda r: str(r.get(col) or ""), reverse=desc)
        if self.window:
            rows = rows[self.window[0]: self.window[1] + 1]
        return type("R", (), {"data": rows[:CLAMP]})()


class _DB:
    def __init__(self, **tables):
        self.tables, self.failing, self.calls = tables, {}, []
        self.writes, self.on_write = [], {}

    def table(self, name):
        return _Query(self, name)


def _api_error(code, message="", details=""):
    return APIError({"code": code, "message": message, "details": details, "hint": ""})


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for cache in (ws._whale_profile_cache, ws._whale_activity_cache, ws._whale_list_cache,
                  ws._whale_profile_generation, ws._whale_profile_inflight):
        cache.clear()
    # The transient-retry backoff must not slow the failure tests down.
    monkeypatch.setattr("app.utils.supabase_errors.time.sleep", lambda *_: None)
    yield


def _use(monkeypatch, db):
    monkeypatch.setattr(ws, "get_supabase", lambda: db)
    return db


def _group(n, day, count, *, whale=W1, action="BOUGHT", net=8000.5, insights=()):
    return {"id": G.format(n), "whale_id": whale, "date": day, "trade_count": count,
            "net_action": action, "net_amount": net, "summary": "s", "insights": list(insights)}


def _trade(i, group, *, ticker="AAPL", amount=8000.5, bucket="$1,001 - $15,000",
           action="BOUGHT", name="Apple Inc.", created="2026-11-01T02:00:00+00:00",
           day="2026-10-01", disclosed="2026-11-01"):
    return {"id": f"t{i:06d}", "whale_id": W1, "trade_group_id": G.format(group),
            "ticker": ticker, "company_name": name, "action": action, "trade_type": "New",
            "amount": amount, "amount_range": bucket, "date": day,
            "disclosure_date": disclosed, "created_at": created}


def _run(coro):
    return asyncio.run(coro)


# ── Trade groups: cards and detail ──────────────────────────────────────────────


def _busy(*counts):
    groups, trades, i = [], [], 0
    for n, count in enumerate(counts, 1):
        groups.append(_group(n, f"2026-11-{n:02d}", count))
        for k in range(count):
            i += 1
            trades.append(_trade(i, n, ticker=f"T{k}", amount=float(k)))
    return groups, trades


def test_every_card_has_trades_when_the_filings_hold_more_rows_than_one_page(monkeypatch):
    groups, trades = _busy(294, 400, 700, 3)
    _use(monkeypatch, _DB(whale_trade_groups=groups, whale_trades=trades))
    cards = _run(WhaleService().get_trade_groups(W1))
    assert [c.trade_count for c in cards] == [3, 700, 400, 294]
    assert [len(c.trades) for c in cards] == [3, 50, 50, 50]
    # The largest 50, in order.
    assert [t.amount for t in cards[1].trades[:2]] == [699.0, 698.0]


def test_the_detail_returns_every_row_of_the_filing(monkeypatch):
    groups, trades = _busy(294, 1205)
    _use(monkeypatch, _DB(whale_trade_groups=groups, whale_trades=trades))
    for n, count in ((1, 294), (2, 1205)):
        g = _run(WhaleService().get_trade_group_detail(W1, G.format(n)))
        assert len(g.trades) == count == len({t.id for t in g.trades})
        assert g.trades[0].amount == max(t.amount for t in g.trades)


def test_a_failed_trades_read_raises_instead_of_an_empty_card(monkeypatch):
    groups, trades = _busy(2)
    db = _use(monkeypatch, _DB(whale_trade_groups=groups, whale_trades=trades))
    db.failing["whale_trades"] = _api_error("42703", "boom")
    with pytest.raises(APIError):
        _run(WhaleService().get_trade_groups(W1))
    with pytest.raises(APIError):
        _run(WhaleService().get_trade_group_detail(W1, G.format(1)))


def test_re_dated_twins_collapse_only_when_there_are_more_rows_than_trades(monkeypatch):
    later = "2026-11-04T02:00:00+00:00"
    rows = [_trade(1, 1), _trade(2, 1, created=later, day="2026-10-02")]
    db = _DB(whale_trade_groups=[_group(1, "2026-11-01", 1)], whale_trades=rows)
    _use(monkeypatch, db)
    assert [t.id for t in _run(WhaleService().get_trade_group_detail(W1, G.format(1))).trades] == ["t000001"]
    db.tables["whale_trade_groups"] = [_group(1, "2026-11-01", 2)]      # two real lots
    assert len(_run(WhaleService().get_trade_group_detail(W1, G.format(1))).trades) == 2


def test_class_shares_open_and_foreign_suffixes_stay():
    sym = ws._trade_symbol
    assert sym({"ticker": "BRK/B", "amount_range": "$1,001 - $15,000"}) == "BRK-B"
    assert sym({"ticker": "KKS.F", "amount_range": None}) == "KKS.F"
    assert sym({"ticker": None, "amount_range": "x"}) == ""


# ── The disclosed range ─────────────────────────────────────────────────────────


def _resp(**over):
    base = dict(id="1", ticker="AAPL", company_name="Apple", action="BOUGHT", trade_type="New",
                amount=8000.5, amount_range="$1,001 - $15,000", date="2026-10-01",
                disclosure_date="2026-11-01")
    return WhaleTradeResponse(**{**base, **over})


_LINE = "Bought $752K – $3.9M (disclosed range)"


def _assemble(tg, trades, **k):
    return WhaleService()._assemble_group_response("g", tg, trades, **k)


def test_the_stored_line_wins_over_re_summing_the_rows():
    g = _assemble(_group(1, "2026-11-01", 1, insights=[_LINE]), [_resp()])
    assert g.net_amount_range == "$752K – $3.9M"


def test_a_partial_set_of_rows_is_never_summed_into_a_range():
    g = _assemble(_group(1, "2026-11-01", 3), [_resp()])
    assert g.net_amount_range is None and g.disclosure_date == "2026-11-01"


@pytest.mark.parametrize("net", [0, 0.0, "0.00", 0.004, -0.004])
def test_a_balanced_filing_has_no_range_even_with_an_old_line(net):
    trades = [_resp(), _resp(id="2", action="SOLD")]
    g = _assemble(_group(1, "2026-11-01", 2, net=net, insights=[_LINE]), trades)
    assert g.net_amount_range is None and g.disclosure_date == "2026-11-01"


def test_a_missing_net_amount_is_not_balanced():
    tg = {**_group(1, "2026-11-01", 1), "net_amount": None}
    assert _assemble(tg, [_resp()]).net_amount_range == "$1K – $15K"


def test_a_range_without_rows_still_marks_the_group_as_a_disclosure():
    g = _assemble(_group(1, "2026-11-01", 9, insights=[_LINE]), [])
    assert (g.net_amount_range, g.disclosure_date) == ("$752K – $3.9M", "2026-11-01")


def test_a_card_is_cut_after_the_range_was_taken_from_every_row():
    trades = [_resp(id=str(i)) for i in range(60)]
    g = _assemble(_group(1, "2026-11-01", 60), trades, card=True)
    assert len(g.trades) == 50 and g.net_amount_range == "$60K – $900K"


def test_a_13f_group_never_gets_a_range():
    tg = _group(1, "2026-09-30", 1, insights=["Net accumulating with +$1.2B in new buying"])
    g = _assemble(tg, [_resp(amount_range=None, disclosure_date=None)])
    assert g.net_amount_range is g.disclosure_date is None


# ── asset_type ──────────────────────────────────────────────────────────────────


def _stamp(rows, items, monkeypatch=None, failing=None):
    db = _DB(company_profile_cache=rows)
    if failing:
        db.failing["company_profile_cache"] = failing
    return WhaleService._stamp_asset_types(db, items), db


def test_asset_types_from_the_profile_flags_and_the_names():
    items = [
        _resp(ticker="AAPL", company_name="Apple Inc."),
        _resp(ticker="IWM", company_name="iShares Russell 2000"),
        _resp(ticker="SPY", company_name="SPDR S&P 500 ETF Trust"),
        _resp(ticker="BTC", company_name="Bitcoin · Crypto"),
        _resp(ticker="FLAG", company_name="Old ETF Name Inc"),
        _resp(ticker="", company_name="US Treasury · Bond"),
    ]
    ok, _ = _stamp([
        {"ticker": "AAPL", "is_etf": False, "is_fund": False},
        {"ticker": "IWM", "is_etf": True, "is_fund": False},
        {"ticker": "SPY", "is_etf": None, "is_fund": None},       # cached before the flags
        {"ticker": "FLAG", "is_etf": False, "is_fund": False},    # the profile beats the name
        {"is_etf": True},                                           # malformed row
    ], items)
    assert ok
    assert [i.asset_type for i in items] == ["stock", "etf", "etf", "crypto", "stock", "stock"]


def test_asset_types_read_in_chunks_and_degrade_to_stock():
    items = [_resp(ticker=f"T{i}", company_name="") for i in range(ws._ASSET_TYPE_CHUNK * 2 + 1)]
    ok, db = _stamp([], items)
    assert ok and len(db.calls) == 3
    ok, _ = _stamp([], items, failing=_api_error("42703", "x"))
    assert ok is False and {i.asset_type for i in items} == {"stock"}


# ── Roster count ────────────────────────────────────────────────────────────────


def _f13(period="2026-Q3", day="2026-09-30"):
    return {"id": W1, "data_source": "13f", "last_filing_period": period, "last_activity_date": day}


def test_a_current_fund_never_reads_zero_on_any_day_of_the_year():
    """Every day for two years: the filer's newest quarter lands 45 days after it ends."""
    for i in range(730):
        now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc) + timedelta(days=i)
        ended = [d for y in (2025, 2026, 2027) for d in (
            date(y, 3, 31), date(y, 6, 30), date(y, 9, 30), date(y, 12, 31)
        ) if d + timedelta(days=45) <= now.date()]
        rows = [{"whale_id": W1, "date": d.isoformat(), "trade_count": 10 + n}
                for n, d in enumerate(ended)]
        newest = ended[-1]
        whale = _f13(f"{newest.year}-Q{(newest.month - 1) // 3 + 1}", newest.isoformat())
        got = ws._recent_trade_counts([whale], rows, now=now)
        assert got == {W1: rows[-1]["trade_count"]}, now.date()


@pytest.mark.parametrize("day", ["2026-12-30", "2027-01-15"])
def test_the_count_is_one_quarter_never_two(day):
    rows = [{"whale_id": W1, "date": d, "trade_count": n}
            for d, n in (("2026-06-30", 7), ("2026-09-30", 41))]
    now = datetime.fromisoformat(f"{day}T12:00:00+00:00")
    assert ws._recent_trade_counts([_f13()], rows, now=now) == {W1: 41}


def test_a_fund_that_stopped_or_filed_a_quarter_with_no_group_reads_zero():
    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    burry = _f13("2025-Q3", "2025-09-30")
    assert ws._recent_trade_counts([burry], [{"whale_id": W1, "date": "2025-09-30", "trade_count": 9}], now=now) == {}
    gap = [{"whale_id": W1, "date": "2026-06-30", "trade_count": 9}]
    assert ws._recent_trade_counts([_f13()], gap, now=now) == {}


def test_a_politician_counts_ninety_days_and_bad_rows_are_skipped():
    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    pol = {"id": W1, "data_source": "congressional_house"}
    rows = [{"whale_id": W1, "date": d, "trade_count": n} for d, n in (
        ("2026-12-15", 294), ("2026-09-21", 5), ("2026-09-19", 100), (None, 3),
        ("garbage", 3), ("2026-12-01", None), ("2026-12-02", float("nan")), ("2026-12-03", -4),
    )] + [{"whale_id": None, "date": "2026-12-15", "trade_count": 8}]
    assert ws._recent_trade_counts([pol], rows, now=now) == {W1: 299}


def test_the_roster_reads_past_one_thousand_groups_and_does_not_cache_a_failed_count(monkeypatch):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    whale = {"id": W1, "name": "Ro Khanna", "data_source": "congressional_house"}
    groups = [_group(n, today, 1) for n in range(2300)]
    db = _use(monkeypatch, _DB(whales=[whale], whale_trade_groups=groups))
    assert _run(WhaleService().get_whale_list())[0].recent_trade_count == 2300
    ws._whale_list_cache.clear()
    db.failing["whale_trade_groups"] = _api_error("42703", "x")
    assert _run(WhaleService().get_whale_list())[0].recent_trade_count == 0
    assert not ws._whale_list_cache


# ── Activity feed ───────────────────────────────────────────────────────────────


def _feed_db(groups, sources):
    return _DB(
        whale_follows=[{"user_id": "u", "whale_id": w} for w in sources],
        whales=[{"id": w, "name": w[:2], "data_source": s,
                 "category": "politicians" if s != "13f" else "investors"}
                for w, s in sources.items()],
        whale_trade_groups=groups,
    )


def test_a_fund_is_not_pushed_off_the_feed_by_busy_politicians(monkeypatch):
    monkeypatch.setattr(ws, "_now_iso", lambda: "2026-12-19T12:00:00+00:00")
    # Two disclosures a day by the politicians followed: the 20 newest `date`s held no fund
    # at all, whose rows are dated by a quarter END months back.
    today = date(2026, 12, 19)
    politics = [_group(n, (today - timedelta(days=n // 2)).isoformat(), 1) for n in range(240)]
    fund = _group(999, "2026-09-30", 4, whale=W2)
    _use(monkeypatch, _feed_db(politics + [fund], {W1: "congressional_house", W2: "13f"}))
    feed = _run(WhaleService().get_whale_activity_feed("u", tier="premium"))
    assert len(feed) == ws._ACTIVITY_FEED_PAGE == 100
    assert fund["id"] in {f.id for f in feed}


def test_public_date_orders_by_the_filing_not_the_quarter_end():
    f = ws._public_date
    assert f("2026-09-30", is_13f=True, today="2026-12-19") == "2026-11-14"
    assert f("2026-09-30", is_13f=True, today="2026-10-20") == "2026-10-20"     # filed early
    assert f("2026-12-30", is_13f=True, today="2027-03-01") == "2027-02-14"     # fallback end
    assert f("2026-09-30", is_13f=False, today="2026-12-19") == "2026-09-30"
    assert f(None, is_13f=True, today="2026-12-19") == f("junk", is_13f=False, today="x") == ""


def test_the_same_date_never_comes_back_after_another_one(monkeypatch):
    """iOS opens a new section whenever the date changes between neighbours."""
    groups = [_group(i, d, 1, whale=w) for i, (d, w) in enumerate([
        ("2026-09-30", W2), ("2026-11-14", W1), ("2026-06-30", W2), ("2026-11-15", W1),
        ("2026-11-13", W1), ("2026-11-14", W1), ("2026-09-30", W2),
    ])]
    _use(monkeypatch, _feed_db(groups, {W1: "congressional_house", W2: "13f"}))
    dates = [f.date for f in _run(WhaleService().get_whale_activity_feed("u", tier="premium"))]
    runs = [d for i, d in enumerate(dates) if i == 0 or dates[i - 1] != d]
    assert len(runs) == len(set(runs)), dates


def test_a_politicians_feed_amount_is_the_range_never_the_midpoint(monkeypatch):
    groups = [_group(1, "2026-11-02", 1, net=2_300_000.0, insights=[_LINE]),
              _group(2, "2026-11-01", 1, net=2_300_000.0),
              _group(3, "2026-09-30", 1, net=2_300_000.0, whale=W2),
              # Buys and sells cancel out: iOS reads "$0" as balanced, "" as not disclosed.
              _group(4, "2026-11-03", 2, net=0.0, insights=[_LINE]),
              _group(5, "2026-11-04", 2, net=0.0)]
    _use(monkeypatch, _feed_db(groups, {W1: "congressional_house", W2: "13f"}))
    feed = {f.id: f.total_amount for f in _run(WhaleService().get_whale_activity_feed("u", tier="premium"))}
    assert feed == {G.format(1): "$752K – $3.9M", G.format(2): "", G.format(3): "+$2.3M",
                    G.format(4): "$0", G.format(5): ""}


# ── Cache invalidation ──────────────────────────────────────────────────────────


def _profile(**over):
    base = dict(id=W1, name="N", title="T", description="D", behavior_summary=dict(
        action="", primary_focus="", secondary_action="", secondary_focus=""))
    return WhaleProfileResponse(**{**base, **over})


def test_invalidate_drops_the_profile_and_every_feed_and_never_raises():
    ws._cache_set(ws._whale_profile_cache, f"profile:{W1}", _profile())
    ws._cache_set(ws._whale_profile_cache, f"profile:{W2}", _profile())
    ws._cache_set(ws._whale_activity_cache, "activity:u:pro", [])
    ws.invalidate_whale_profile(W1)
    assert list(ws._whale_profile_cache) == [f"profile:{W2}"] and not ws._whale_activity_cache
    ws.invalidate_whale_profile(None)
    ws.invalidate_whale_profile("never seen")


def _serve(monkeypatch, db, during_build=None, degraded=False):
    async def build(self, whale_id, user_id):
        if during_build:
            during_build()
        self._last_build_degraded = degraded
        return _profile()
    monkeypatch.setattr(WhaleService, "_build_whale_profile", build)
    _use(monkeypatch, db)
    return _run(WhaleService()._get_whale_profile_ungated(W1))


def test_a_build_overtaken_by_a_rewrite_is_served_but_cached_nowhere(monkeypatch):
    db = _DB()
    assert _serve(monkeypatch, db, lambda: ws.invalidate_whale_profile(W1)) is not None
    assert not ws._whale_profile_cache and not db.writes


def test_a_rewrite_of_another_whale_does_not_cost_this_one_its_cache(monkeypatch):
    db = _DB()
    _serve(monkeypatch, db, lambda: ws.invalidate_whale_profile(W2))
    assert ws._whale_profile_cache and [w[1] for w in db.writes] == ["upsert"]


def test_a_rewrite_during_the_cache_write_takes_the_old_profile_back_out(monkeypatch):
    db = _DB()
    db.on_write[("whale_profile_cache", "upsert")] = lambda: ws.invalidate_whale_profile(W1)
    _serve(monkeypatch, db)
    assert [w[1] for w in db.writes] == ["upsert", "delete"]
    assert not ws._whale_profile_cache


def test_a_feed_built_across_an_invalidation_is_not_cached(monkeypatch):
    db = _feed_db([_group(1, "2026-11-02", 1)], {W1: "congressional_house"})
    _use(monkeypatch, db)
    real = ws._public_date

    def racing(*a, **k):
        ws.invalidate_whale_profile(W1)
        return real(*a, **k)
    monkeypatch.setattr(ws, "_public_date", racing)
    assert len(_run(WhaleService().get_whale_activity_feed("u", tier="premium"))) == 1
    assert not ws._whale_activity_cache


# ── Profile build ───────────────────────────────────────────────────────────────


def _build(monkeypatch, db, snapshot):
    async def latest(self, whale, sb=None, **k):
        return snapshot, ""
    monkeypatch.setattr(WhaleService, "_get_or_process_latest", latest)
    _use(monkeypatch, db)
    svc = WhaleService()
    return svc, _run(svc._build_whale_profile(W1, None))


_ROW = {"id": W1, "name": "Gilbert Cisneros", "data_source": "congressional_house",
        "category": "politicians"}


def test_a_profile_card_carries_the_stored_groups_id(monkeypatch):
    """The card's id must open the filing: the synthetic id matched no stored row."""
    groups, trades = _busy(294, 3)
    snap = {"trade_groups": [{**groups[1], "id": None, "trades": trades[-3:]}]}
    db = _DB(whales=[_ROW], whale_trade_groups=groups, whale_trades=trades)
    svc, p = _build(monkeypatch, db, snap)
    assert [g.id for g in p.recent_trade_groups] == [G.format(2), G.format(1)]
    assert len(p.recent_trade_groups[1].trades) == 50
    assert svc._last_build_degraded is False


def test_only_the_groups_shown_have_their_trades_read(monkeypatch):
    groups, trades = _busy(*([5] * 12))
    db = _DB(whales=[_ROW], whale_trade_groups=groups, whale_trades=trades)
    _, p = _build(monkeypatch, db, None)
    assert [g.date for g in p.recent_trade_groups] == [f"2026-11-{n:02d}" for n in (12, 11, 10, 9, 8)]


@pytest.mark.parametrize("table", ["whale_trade_groups", "whale_trades", "company_profile_cache"])
def test_a_failed_history_read_degrades_the_build(monkeypatch, table):
    groups, trades = _busy(3, 3)
    db = _DB(whales=[_ROW], whale_trade_groups=groups, whale_trades=trades)
    db.failing[table] = _api_error("42703", "x")
    svc, p = _build(monkeypatch, db, {"trade_groups": [{**groups[1], "trades": trades[3:]}]})
    assert svc._last_build_degraded is True and p.recent_trade_groups


@pytest.mark.parametrize("source,path", [
    ("13f", "_process_13f_path"), ("congressional_house", "_process_congressional_path"),
])
def test_an_outage_on_a_never_hydrated_whale_is_not_cached_as_no_data(monkeypatch, source, path):
    async def boom(self, *a, **k):
        raise RuntimeError("FMP down")
    # The path that really fails: `_get_or_process_latest` catches it and answers None.
    monkeypatch.setattr(WhaleService, path, boom)
    db = _use(monkeypatch, _DB(whales=[{**_ROW, "data_source": source, "cik": "1",
                                        "fmp_name": "N", "last_hydrated_at": None}]))
    assert _run(WhaleService()._get_whale_profile_ungated(W1)) is not None
    assert not ws._whale_profile_cache and not db.writes


@pytest.mark.parametrize("source,rows,cached", [
    ("13f", RuntimeError("FMP 503"), False), ("13f", [], False), ("13f", None, False),
    ("congressional_house", FMPPartialPageException(
        "lost", endpoint="house", pages_failed=1, pages_total=3, partial=[{}]), False),
    ("congressional_house", [], True),                       # really no disclosures
])
def test_a_listed_filing_or_feed_that_did_not_arrive_is_not_cached(monkeypatch, source, rows, cached):
    async def read(*_):
        if isinstance(rows, Exception):
            raise rows
        return rows

    async def dates(*_):
        return [{"date": "2026-09-30", "year": 2026, "quarter": 3}]
    db = _use(monkeypatch, _DB(whales=[{**_ROW, "data_source": source, "cik": "1",
                                        "fmp_name": "N", "last_hydrated_at": None}]))
    svc = WhaleService()
    svc.fmp = SimpleNamespace(get_institutional_filing_dates=dates, get_institutional_holdings=read,
                              get_institutional_performance=read, get_house_trades_by_name=read)
    monkeypatch.setattr(ws, "_filing_dates_cache", {})
    assert _run(svc._get_whale_profile_ungated(W1)) is not None
    assert bool(ws._whale_profile_cache) is cached
    assert [w[0] for w in db.writes] == (["whale_profile_cache"] if cached else [])


def test_a_failed_whale_read_is_not_a_missing_whale(monkeypatch):
    db = _use(monkeypatch, _DB())
    assert _run(WhaleService()._build_whale_profile(W1, None)) is None        # truly unknown
    db.failing["whales"] = _api_error("57014", "canceling statement")
    with pytest.raises(APIError):
        _run(WhaleService()._build_whale_profile(W1, None))
    db.failing["whales"] = _api_error("22P02", "invalid input syntax for type uuid")
    assert _run(WhaleService()._build_whale_profile("not-a-uuid", None)) is None


# ── Follow + the endpoints' error contract ──────────────────────────────────────


_USER = {"id": "u", "tier": "premium"}


@pytest.mark.parametrize("exc,unknown", [
    (_api_error("22P02", "invalid input syntax for type uuid"), True),
    (_api_error("23503", 'violates foreign key constraint "whale_follows_whale_id_fkey"'), True),
    (_api_error("23503", 'violates foreign key constraint "whale_follows_user_id_fkey"',
                "Key (user_id)=(u) is not present"), False),
    (_api_error("57014", "canceling statement"), False),
    (RuntimeError("whale_id"), False),
])
@pytest.mark.parametrize("route", [ep.follow_whale, ep.unfollow_whale])
def test_follow_tells_an_unknown_whale_from_an_outage(monkeypatch, exc, unknown, route):
    db = _use(monkeypatch, _DB())
    db.failing["whale_follows"] = exc
    with pytest.raises(HTTPException) as e:
        _run(route("nope", _USER))
    expected = (404, "WHALE_NOT_FOUND") if unknown else (503, "WHALE_PROFILE_UNAVAILABLE")
    assert (e.value.status_code, e.value.detail["error_code"]) == expected


def test_every_read_route_answers_a_failure_with_the_typed_503(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("secret internals")
    for name in ("get_whale_list", "get_whale_activity_feed", "get_whale_profile",
                 "get_trade_groups", "get_trade_group_detail"):
        monkeypatch.setattr(WhaleService, name, boom)
    _use(monkeypatch, _DB())
    monkeypatch.setattr(ep, "get_supabase", lambda: None)
    calls = [
        ep.list_whales(None, _USER), ep.get_whale_activity(_USER),
        ep.get_whale_profile(W1, _USER), ep.get_trade_groups(W1, _USER),
        ep.get_trade_group_detail(W1, G.format(1), _USER),
    ]
    for call in calls:
        with pytest.raises(HTTPException) as e:
            _run(call)
        body = e.value.detail
        assert e.value.status_code == 503 and body["error_code"] == "WHALE_PROFILE_UNAVAILABLE"
        assert body["action"] == "retry" and "secret" not in str(body)


def test_the_alert_banner_names_the_investor(monkeypatch):
    alert = {"id": "a", "title": "Large whale move detected", "description": "d", "ticker": "SPY",
             "action_title": None, "whale_id": W1, "is_active": True, "created_at": "2026-12-01"}
    db = _use(monkeypatch, _DB(whale_alerts=[{**alert, "whales": {"name": "Citadel"}}]))
    b = _run(WhaleService().get_whale_alerts())
    assert (b.whale_id, b.whale_name, b.action_title) == (W1, "Citadel", "View Full Alert")
    for embed in (None, [], "x"):
        db.tables["whale_alerts"] = [{**alert, "whales": embed}]
        assert _run(WhaleService().get_whale_alerts()).whale_name is None


def test_the_banner_names_the_investor_only_to_a_plan_that_may_open_it(monkeypatch):
    """Ticker, amount AND name together are what the redacted profile withholds."""
    alert = {"id": "a", "title": "t", "description": "d", "ticker": "SPY", "whale_id": W1,
             "is_active": True, "created_at": "2026-12-01", "whales": {"name": "Citadel"}}
    _use(monkeypatch, _DB(whale_alerts=[alert]))
    monkeypatch.setattr(ep, "get_supabase", lambda: None)
    monkeypatch.setattr(ws, "_free_whale_id", W2)
    seen = {t: _run(ep.get_whale_alerts({"id": None, "tier": t})) for t in ("free", "premium")}
    assert (seen["free"].whale_id, seen["free"].whale_name, seen["free"].ticker) == (None, None, "SPY")
    assert (seen["premium"].whale_id, seen["premium"].whale_name) == (W1, "Citadel")
    monkeypatch.setattr(ws, "_free_whale_id", W1)                 # the one a Free plan may open
    assert _run(ep.get_whale_alerts({"id": None, "tier": "free"})).whale_name == "Citadel"


def test_a_bad_path_or_filter_value_is_not_an_outage(monkeypatch):
    db = _use(monkeypatch, _DB())
    for t in ("whales", "whale_trade_groups"):
        db.failing[t] = _api_error("22P02", "invalid input syntax")
    for call in (lambda: ep.get_trade_groups("nope", _USER),
                 lambda: ep.get_trade_group_detail("nope", W1, _USER),
                 lambda: ep.get_trade_group_detail(W1, "nope", _USER)):
        with pytest.raises(HTTPException) as e:
            _run(call())
        assert (e.value.status_code, e.value.detail["error_code"]) == (404, "WHALE_NOT_FOUND")
    with pytest.raises(HTTPException) as e:
        _run(ep.list_whales("billionaires", _USER))
    assert (e.value.status_code, e.value.detail["error_code"]) == (400, "INVALID_INPUT")


# ── The assembled profile's shape version ───────────────────────────────────────


@pytest.mark.parametrize("stored,hit", [
    ({"_shape": ws.WHALE_PROFILE_SHAPE}, True),
    ({}, False),                                  # written by any build before the version
    ({"_shape": ws.WHALE_PROFILE_SHAPE - 1}, False), ({"_shape": None}, False),
    ({"_shape": ws.WHALE_PROFILE_SHAPE + 1}, False),
])
def test_only_a_profile_of_this_shape_is_served_from_storage(monkeypatch, stored, hit):
    """A timestamp floor let through every row the old build wrote between it and the deploy."""
    row = {"whale_id": W1, "profile_json": {**_profile(name="Stored").model_dump(), **stored},
           "cached_at": datetime.now(timezone.utc).isoformat()}
    p = _serve(monkeypatch, _DB(whale_profile_cache=[row]))
    assert p.name == ("Stored" if hit else "N")


def test_a_stored_profile_carries_its_shape_and_loads_back(monkeypatch):
    db = _DB()
    _serve(monkeypatch, db)
    blob = db.writes[0][2]["profile_json"]
    assert blob["_shape"] == ws.WHALE_PROFILE_SHAPE
    assert WhaleProfileResponse(**blob).name == "N"               # an older build reads it too


# ── The roster cache ────────────────────────────────────────────────────────────


def test_a_roster_read_across_a_follow_is_not_cached(monkeypatch):
    """iOS takes the roster's follows as the truth and saves them: the pre-follow copy, put
    back after the follow dropped it, undid a confirmed follow for five minutes."""
    _use(monkeypatch, _DB(whales=[_ROW]))
    real = ws._recent_trade_counts

    def racing(*a, **k):
        ws.invalidate_whale_profile(W2)
        return real(*a, **k)
    monkeypatch.setattr(ws, "_recent_trade_counts", racing)
    assert len(_run(WhaleService().get_whale_list(user_id="u", tier="premium"))) == 1
    assert not ws._whale_list_cache
    monkeypatch.setattr(ws, "_recent_trade_counts", real)
    _run(WhaleService().get_whale_list(user_id="u", tier="premium"))
    assert ws._whale_list_cache
