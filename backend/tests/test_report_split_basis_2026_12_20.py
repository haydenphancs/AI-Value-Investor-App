"""Share counts across a stock split: short interest and Form 4 totals on ONE share count.

The case: SNDK split between the 2026-11-13 and 2026-11-30 short-interest settlements. The report
printed "+869% vs 3mo" and added 88K shares sold before the split to 31K sold after it.
"""

import asyncio
import copy
from datetime import date, datetime, timedelta, timezone

import pytest

from app.services import _insider_common as ic
from app.services import holders_service as _holders_mod
from app.services import short_interest_basis as sib
from app.services.holders_service import _HOLDERS_PAYLOAD_VERSION, HoldersService
from tests._pinned_clock import pin_clock

#: ONE fixed "now" for every date below AND for the code under test. A date taken from the real
#: clock at import time went stale when a long run crossed 00:00 UTC (2026-12-23): the
#: parametrized rows and `asked` still named yesterday while the code had moved to today.
_NOW_UTC = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
NOW = _NOW_UTC.date()


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch):
    pin_clock(monkeypatch, _NOW_UTC, ic, sib, _holders_mod)


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


def _split(days_ago, num=10, den=1):
    return {"symbol": "SNDK", "date": _ago(days_ago), "numerator": num, "denominator": den}


class _Actions:
    """The corporate-actions seam: `rows` / `odd` may be a value, None or an exception."""

    def __init__(self, rows=(), odd=()):
        self.rows, self.odd, self.asked = rows, odd, []

    async def get_split_rows(self, symbol, from_date=None, to_date=None):
        self.asked.append((symbol, from_date, to_date))
        if isinstance(self.rows, BaseException):
            raise self.rows
        return None if self.rows is None else list(self.rows)

    async def unclassified_adjustment_dates_or_none(self, symbol, from_date=None, to_date=None):
        if isinstance(self.odd, BaseException):
            raise self.odd
        return None if self.odd is None else list(self.odd)


class _Owner:
    def __init__(self, actions):
        self.corporate_actions = actions


def _restate(si, actions, **kw):
    return asyncio.run(sib.restate_short_interest_for_splits("SNDK", si, owner=_Owner(actions), **kw))


#: SNDK's own counts, oldest first, 15 days apart; the split is 25 days ago.
_COUNTS = [7_676_558, 5_996_105, 5_618_213, 4_819_278, 4_704_783, 4_911_149, 5_326_599, 58_099_017]


def _sndk(counts=_COUNTS, change=868.95):
    days = [20 + 15 * i for i in range(len(counts))][::-1]
    history = [{"settlement_date": _ago(d), "shares_short": c, "days_to_cover": 1.0}
               for d, c in zip(days, counts)]
    return {"shares_short": counts[-1], "shares_short_prior_month": counts[-2],
            "short_ratio": 1.0, "settlement_date": history[-1]["settlement_date"],
            "short_change_3m": change, "history": history}


# ── short interest ───────────────────────────────────────────────────────────

def test_a_split_is_not_a_surge_in_short_selling():
    si = _sndk()
    before = copy.deepcopy(si)
    out = _restate(si, _Actions([_split(25)]))
    assert out["short_change_3m"] == -3.11                     # not +868.95
    assert [p["shares_short"] for p in out["history"]] == [c * 10 for c in _COUNTS[:-1]] + [_COUNTS[-1]]
    assert out["shares_short"] == 58_099_017
    assert out["shares_short_prior_month"] == 53_265_990
    assert out["short_ratio"] == 1.0 and out["history"][0]["days_to_cover"] == 1.0
    assert si == before, "the shared cached payload must never change"
    assert out is not si and out["history"] is not si["history"]


def test_restating_twice_multiplies_once():
    actions = _Actions([_split(25)])
    once = _restate(_sndk(), actions)
    assert _restate(once, actions, known_split=True) is once


def test_a_real_surge_is_looked_up_and_left_alone():
    """CRM's 3.4x step between two settlements was real."""
    si, actions = _sndk(), _Actions([])
    assert _restate(si, actions) is si
    assert len(actions.asked) == 1


def test_an_ordinary_series_costs_no_lookup():
    actions = _Actions(AssertionError("must not be asked"))
    si = _sndk([5_000_000, 5_200_000, 5_100_000, 6_900_000], change=12.0)
    assert _restate(si, actions) is si and actions.asked == []


@pytest.mark.parametrize("old,new,looked", [(100, 140, 1), (100, 139, 0), (100, 72, 1), (100, 73, 0)])
def test_the_jump_gate(old, new, looked):
    actions = _Actions([])
    _restate(_sndk([old, new], change=None), actions)
    assert len(actions.asked) == looked


@pytest.mark.parametrize("actions", [
    _Actions(None), _Actions(RuntimeError("429")), _Actions([_split(25)], odd=None),
    _Actions([], odd=RuntimeError("down")), _Actions([], odd=[_ago(25)]),
])
def test_a_split_that_could_not_be_settled_withholds_the_change_and_the_series(actions):
    """Both or neither: a change with no series is a "stale" row that regenerates forever."""
    from app.integrations.finra_short_interest import _is_stale_finra_snapshot

    si = _sndk()
    before = copy.deepcopy(si)
    out = _restate(si, actions)
    assert out["short_change_3m"] is None and out["history"] == []
    assert out["shares_short"] == 58_099_017 and out["short_ratio"] == 1.0
    assert not _is_stale_finra_snapshot(out)
    assert si == before


def test_an_unnamed_adjustment_away_from_the_jump_changes_nothing():
    si = _sndk()
    assert _restate(si, _Actions([], odd=[_ago(60)])) is si


def test_a_reverse_split():
    out = _restate(_sndk([1_000_000] * 7 + [90_000], change=-91.0), _Actions([_split(25, 1, 10)]))
    assert out["short_change_3m"] == -10.0
    assert out["history"][0]["shares_short"] == 100_000


def test_a_settlement_on_the_first_split_session_is_already_on_the_new_count():
    out = _restate(_sndk([1_000_000, 10_000_000], change=None), _Actions([_split(20)]))
    assert [p["shares_short"] for p in out["history"]] == [10_000_000, 10_000_000]


def test_a_split_after_the_newest_settlement_restates_the_headline_count():
    """Short % of float divides it by a float that is already in new shares."""
    out = _restate(_sndk([1_000_000] * 8, change=0.0), _Actions([_split(5)]), known_split=True)
    assert out["shares_short"] == 10_000_000 and out["short_change_3m"] == 0.0


def test_one_split_dated_on_two_sessions_counts_once():
    out = _restate(_sndk(), _Actions([_split(25), _split(26)]))
    assert out["history"][0]["shares_short"] == _COUNTS[0] * 10


def test_two_real_splits_multiply():
    out = _restate(_sndk([1_000, 2_000, 20_000], change=None), _Actions([_split(25), _split(40, 2)]))
    assert [p["shares_short"] for p in out["history"]] == [20_000, 20_000, 20_000]


@pytest.mark.parametrize("si", [None, {}, [], "junk", 5])
def test_nothing_to_restate(si):
    actions = _Actions(AssertionError("must not be asked"))
    assert _restate(si, actions) is si


def test_one_bad_row_does_not_lose_the_series():
    si = _sndk()
    si["history"][1:1] = [
        None, "junk", {"settlement_date": None, "shares_short": 5},
        {"settlement_date": "2026-99-99", "shares_short": 5},
        {"settlement_date": _ago(119), "shares_short": float("nan")},
        {"settlement_date": _ago(118), "shares_short": None},
    ]
    out = _restate(si, _Actions([_split(25)]))
    assert out["short_change_3m"] == -3.11
    assert len(out["history"]) == len(_COUNTS) + 2       # the two dated rows with no count stay


@pytest.mark.parametrize("bad", [
    {"date": _ago(25), "numerator": None, "denominator": None},
    {"date": _ago(25), "numerator": 10, "denominator": 0},
    {"date": _ago(25), "numerator": float("nan"), "denominator": 1},
    {"date": _ago(25), "numerator": -10, "denominator": 1},
    {"date": "junk", "numerator": 10, "denominator": 1},
    {"date": None}, None, "junk",
])
def test_a_malformed_split_row_never_becomes_a_multiplier(bad):
    si = _sndk()
    assert _restate(si, _Actions([bad])) is si
    assert ic.restated_share_count(100, _ago(90), [bad]) == 100


def test_a_snapshot_with_a_change_but_no_series():
    si = {"shares_short": 10_000_000, "settlement_date": _ago(20), "short_change_3m": 900.0}
    assert _restate(si, _Actions([_split(60)]))["short_change_3m"] is None
    after = _restate(si, _Actions([_split(5)]))
    assert after["short_change_3m"] == 900.0 and after["shares_short"] == 100_000_000
    assert _restate(si, _Actions([])) is si


def test_a_jump_with_no_settlement_date_is_withheld():
    out = _restate({"shares_short": 10, "short_change_3m": 900.0}, _Actions([_split(60)]))
    assert out["short_change_3m"] is None and out["history"] == []


def test_huge_and_zero_counts():
    out = _restate(_sndk([0, 10 ** 15, 10 ** 17], change=None), _Actions([_split(25, 100)]))
    assert [p["shares_short"] for p in out["history"]] == [0, 10 ** 17, 10 ** 17]


def test_the_window_starts_before_an_old_series():
    actions = _Actions([])
    si = _sndk()
    si["history"][0]["settlement_date"] = _ago(420)
    _restate(si, actions)
    assert actions.asked[0][1] == _ago(430)
    actions = _Actions([])
    _restate(_sndk(), actions)
    assert actions.asked[0][1] == ic.insider_window_cutoff(), "shares the insider lookup's cache"


# ── every reader of the figure ───────────────────────────────────────────────

def test_the_overview_and_chat_read_the_restated_figure(monkeypatch):
    from app.integrations import finra_short_interest as finra
    from app.services import chat_ownership_tool as chat
    from app.services import stock_overview_service as sos

    async def read(_sym):
        return _sndk()

    monkeypatch.setattr(finra, "get_short_interest", read)
    monkeypatch.setattr(sos, "get_short_interest", read)
    monkeypatch.setattr(sib, "corporate_actions_source", lambda owner=None: _Actions([_split(25)]))
    service = object.__new__(sos.StockOverviewService)
    for got in (asyncio.run(chat._load_short_interest("SNDK")),
                asyncio.run(service._key_facts_short_interest("SNDK"))):
        assert got["short_change_3m"] == -3.11


def test_no_overview_path_reads_the_raw_payload():
    import inspect
    import re

    from app.services import stock_overview_service as sos

    code = re.sub(r"#.*", "", inspect.getsource(sos))
    assert len(re.findall(r"_short_interest_today\((?:ticker|sym), get_short_interest\)", code)) == 3
    assert not re.search(r"\bget_short_interest\(", code)


# ── Home: a split since the settlement ───────────────────────────────────────

@pytest.fixture(autouse=True)
def _clean_memo():
    sib._since_memo.clear()
    yield
    sib._since_memo.clear()


def test_split_factor_since_remembers_its_answer():
    actions = _Actions([_split(5, 1, 10)])
    ask = lambda: asyncio.run(sib.split_factor_since("abc", _ago(20), owner=_Owner(actions)))  # noqa: E731
    assert ask() == pytest.approx(0.1) and ask() == pytest.approx(0.1)
    assert len(actions.asked) == 1


@pytest.mark.parametrize("rows,expected", [([], 1.0), (None, None), (RuntimeError("429"), None)])
def test_split_factor_since_tells_none_from_no_split(rows, expected):
    got = asyncio.run(sib.split_factor_since("ABC", _ago(20), owner=_Owner(_Actions(rows))))
    assert got == expected


@pytest.mark.parametrize("settled", [None, "", "junk", 5])
def test_split_factor_since_with_no_date(settled):
    actions = _Actions(AssertionError("must not be asked"))
    assert asyncio.run(sib.split_factor_since("ABC", settled, owner=_Owner(actions))) is None


def test_home_leaves_out_a_name_that_split_since_its_settlement():
    from app.services import home_dashboard_service as home

    class _PerSymbol(_Actions):
        async def get_split_rows(self, symbol, from_date=None, to_date=None):
            self.asked.append(symbol)
            return {"S0": [_split(5, 1, 10)], "S3": None}.get(symbol, [])

    actions = _PerSymbol()
    rows = [{"symbol": f"S{i}", "short_percent_of_float": 90.0 - i, "settlement_date": _ago(20)}
            for i in range(home._SCANNER_ROWS + 3)]
    rows[1]["settlement_date"] = None                      # a ready-made percentage: no basis to mix
    service = object.__new__(home.HomeDashboardService)
    service.corporate_actions = actions
    out = asyncio.run(service._without_split_since_settlement(rows))
    assert [r["symbol"] for r in out] == [f"S{i}" for i in range(1, home._SCANNER_ROWS + 1)]
    assert sorted(actions.asked) == sorted(
        {f"S{i}" for i in range(home._SCANNER_ROWS + 1)} - {"S1"}), "only rows about to be shown"
    assert asyncio.run(service._without_split_since_settlement([])) == []


# ── Form 4 share counts ──────────────────────────────────────────────────────

SPLITS = [_split(25)]


def _row(days_ago, shares, price, kind="S-Sale", **extra):
    return dict({"transactionDate": _ago(days_ago), "transactionType": kind,
                 "securitiesTransacted": shares, "price": price, "securityName": "Common Stock",
                 "reportingName": "DOE JANE", "reportingCik": "1", "symbol": "SNDK"}, **extra)


def _closes(price=100.0, days=400):
    """Split-adjusted closes: flat across the split."""
    return [(_ago(d), price) for d in range(days)]


@pytest.mark.parametrize("days_ago,expected", [(26, 1000.0), (25, 100.0), (24, 100.0)])
def test_a_trade_is_restated_only_before_the_first_split_session(days_ago, expected):
    assert ic.restated_share_count(100, _ago(days_ago), SPLITS) == expected


@pytest.mark.parametrize("shares,day", [(100, ""), (100, None), (100, "junk"), (100, "2026-13-01")])
def test_an_undated_trade_is_left_as_filed(shares, day):
    assert ic.restated_share_count(shares, day, SPLITS) == shares


@pytest.mark.parametrize("shares,expected", [
    (None, 0.0), (float("nan"), 0.0), (float("inf"), 0.0), ("junk", 0.0), (0, 0.0),
    (-5, -50.0), (1e308, 1e308),
])
def test_outlier_counts(shares, expected):
    assert ic.restated_share_count(shares, _ago(90), SPLITS) == expected


def test_a_late_filing_already_in_new_shares_is_not_multiplied_again():
    """The filed price tells: near that day's split-adjusted close means new shares."""
    assert ic.restated_share_count(1000, _ago(26), SPLITS, price=99.0, close=100.0) == 1000
    assert ic.restated_share_count(100, _ago(26), SPLITS, price=990.0, close=100.0) == 1000
    assert ic.restated_share_count(100, _ago(26), SPLITS, price=0, close=100.0) == 1000


def test_row_shares_compare_the_price_in_the_symbols_own_class():
    row = _row(90, 2, 7_500_000.0, securityName="Class A Common Stock")     # 10x $500 x 1,500
    close_on = ic.close_lookup(_closes(500.0))
    assert ic.insider_row_shares(row, symbol="BRK-B", splits=SPLITS, close_on=close_on) == 30_000
    assert ic.insider_row_shares(row, symbol="BRK-B") == 3_000
    restated_already = dict(row, price=750_000.0)
    assert ic.insider_row_shares(
        restated_already, symbol="BRK-B", splits=SPLITS, close_on=close_on) == 3_000


def _rows_for(rows, actions, closes=None, **kw):
    return asyncio.run(ic.insider_split_rows(
        actions, "SNDK", rows, _closes() if closes is None else closes, **kw))


def test_an_ordinary_ticker_makes_no_split_lookup():
    actions = _Actions(AssertionError("must not be asked"))
    rows = [_row(90, 100, 103.0), _row(10, 100, 97.0), _row(50, 100, 0.0, kind="A-Award"),
            _row(60, 100, 5.0, kind="M-Exempt"), _row(60, 5, 1.0, securityName="Stock Option"),
            _row(380, 5, 1000.0), None, "junk", {}]
    assert _rows_for(rows, actions) == [] and actions.asked == []
    for empty in (None, [], "junk"):
        assert _rows_for(empty, actions) == []
    assert _rows_for(rows, actions, closes=[]) == [], "no closes held: nothing says split"


def test_a_class_a_price_is_compared_in_the_symbols_class():
    """$750,000 for one BRK-A share beside a $500 BRK-B close is the same price."""
    rows = [_row(90, 2, 750_000.0, securityName="Class A Common Stock")]
    assert not ic.split_lookup_needed(rows, _closes(500.0), "BRK-B")
    assert ic.split_lookup_needed(rows, _closes(50.0), "BRK-B")


@pytest.mark.parametrize("rows,closes", [
    ([_row(90, 100, 1000.0)], None),          # a price ten times its own day's close
    ([_row(90, 100, 125.0)], None),           # 5-for-4
    ([_row(90, 100, 10.0)], None),            # reverse
    ([_row(90, 100, None)], None),            # no price to compare
])
def test_the_lookup_is_made_when_a_split_could_explain_the_price(rows, closes):
    actions = _Actions(SPLITS)
    assert _rows_for(rows, actions, closes) == SPLITS
    assert actions.asked == [("SNDK", ic.insider_window_cutoff(), NOW.isoformat())]
    assert _rows_for(rows, _Actions(None), closes) is None
    assert _rows_for(rows, _Actions(RuntimeError("429")), closes) is None


def test_an_adr_is_never_restated():
    actions = _Actions(AssertionError("must not be asked"))
    assert _rows_for([_row(90, 100, 1000.0)], actions, is_adr=True) == []


def test_a_reverse_split_nobody_could_name_reads_as_could_not_check():
    rows = [_row(90, 100_000, 0.5)]                        # 1-for-200
    assert _rows_for(rows, _Actions([], odd=[_ago(25)])) is None
    assert _rows_for(rows, _Actions([], odd=None)) is None
    assert _rows_for(rows, _Actions([], odd=RuntimeError("x"))) is None
    assert _rows_for(rows, _Actions([], odd=[_ago(120)])) == [], "before the trade: not its split"
    # A spin-off moves the price by a little and no share count at all.
    assert _rows_for([_row(90, 100, 125.0)], _Actions([], odd=[_ago(25)])) == []


# ── the Holders tab ──────────────────────────────────────────────────────────

def _daily():
    from app.schemas.holders import DailyPricePointSchema

    return [DailyPricePointSchema(date=d, price=p) for d, p in sorted(_closes())]


def _holders():
    return object.__new__(HoldersService)


def test_bars_and_summary_add_one_share_count_and_dollars_do_not_move():
    svc, rows = _holders(), [_row(90, 1_000, 1000.0), _row(10, 10_000, 100.0),
                             _row(80, 500, 1000.0, kind="P-Purchase")]
    sm = svc._build_insider_smart_money(rows, {}, _daily(), symbol="SNDK", splits=SPLITS)
    assert sum(p.sell_volume for p in sm.flow_data) == pytest.approx(0.02)          # 20,000
    assert sum(p.buy_volume for p in sm.flow_data) == pytest.approx(0.005)
    assert sm.summary.total_sell_usd_millions == pytest.approx(2.0)                 # as filed
    acts = svc._build_insider_activities(rows, [], symbol="SNDK")
    summary = svc._build_insider_activity_summary(acts, splits=SPLITS, daily_prices=_daily())
    assert summary.informative_sells_in_millions == pytest.approx(0.02)
    assert summary.informative_buys_in_millions == pytest.approx(0.005)
    # The list itself stays as filed: its count x its price is the trade.
    assert sorted(abs(a.change_in_millions) for a in acts) == pytest.approx([0.0005, 0.001, 0.01])
    assert {a.price_at_transaction for a in acts} == {1000.0, 100.0}


def test_without_a_split_nothing_moves():
    svc, rows = _holders(), [_row(90, 1_000, 100.0), _row(10, 10_000, 100.0)]
    assert (svc._build_insider_smart_money(rows, {}, _daily(), symbol="SNDK").flow_data
            == svc._build_insider_smart_money(rows, {}, _daily(), symbol="SNDK", splits=[]).flow_data)


def _build(monkeypatch, splits, profile=None, pre_split_price=1000.0):
    """A REAL `_build_holders` run; returns (response, degraded)."""
    from app.services import holders_service as hs
    from tests._price_fakes import PriceFromFMPFake
    from tests.test_chat_ownership_tool import _Supabase
    from tests.test_report_score_bugs_2026_11_05 import _HoldersFmp

    for name, value in (("_cache", {}), ("_inflight", {}), ("_background_tasks", set())):
        monkeypatch.setattr(hs, name, value)
    rows = [_row(90, 1_000, pre_split_price), _row(10, 10_000, 100.0)]
    for r in rows:
        r.update(companyCik="0001067983", symbol="SNDK", filingDate=r["transactionDate"],
                 formType="4")

    class _Fmp(_HoldersFmp):
        async def get_historical_prices(self, t, from_date=None, to_date=None):
            return [{"date": d, "close": p} for d, p in _closes()]

        async def get_stock_price_quote(self, t):
            return {**await super().get_stock_price_quote(t), "price": 100.0}

    class _Source(_Actions):
        async def get_split_rows(self, symbol, from_date=None, to_date=None):
            if from_date != ic.insider_window_cutoff():
                return []                                  # the 13F card's own four quarters
            return await super().get_split_rows(symbol, from_date, to_date)

        async def get_running_split_rows(self, *a, **k):
            return []                                      # the daily look's own tests: elsewhere

        async def get_unusual_split_rows(self, *a, **k):
            return [], []

        async def has_unclassified_adjustment(self, *a, **k):
            return False

    fmp = _Fmp(rows, profile or {"symbol": "SNDK"})
    svc = _holders()
    svc.fmp, svc.price, svc.corporate_actions = fmp, PriceFromFMPFake(fmp), _Source(splits)
    svc.supabase = _Supabase()
    return asyncio.run(svc._build_holders("SNDK"))


def test_a_real_holders_build_restates_the_bars(monkeypatch):
    resp, degraded = _build(monkeypatch, SPLITS)
    assert sum(p.sell_volume for p in resp.insider_data.flow_data) == pytest.approx(0.02)
    acts = resp.recent_activities.insider_activities
    assert acts.summary.informative_sells_in_millions == pytest.approx(0.02)
    assert "Insider share basis" not in degraded


def test_a_real_holders_build_that_could_not_check_is_served_but_not_kept(monkeypatch):
    resp, degraded = _build(monkeypatch, None)
    assert sum(p.sell_volume for p in resp.insider_data.flow_data) == pytest.approx(0.011)
    assert "Insider share basis" in degraded


def test_a_real_holders_build_on_an_adr_stays_as_filed(monkeypatch):
    resp, degraded = _build(
        monkeypatch, AssertionError("never asked for an ADR"), profile={"isAdr": True})
    assert sum(p.sell_volume for p in resp.insider_data.flow_data) == pytest.approx(0.011)
    assert "Insider share basis" not in degraded


def test_a_real_holders_build_of_an_ordinary_ticker_reads_no_profile_and_no_splits(monkeypatch):
    from tests.test_report_score_bugs_2026_11_05 import _HoldersFmp

    async def boom(self, t):
        raise AssertionError("no profile read for an ordinary ticker")

    monkeypatch.setattr(_HoldersFmp, "get_company_profile", boom)
    resp, degraded = _build(monkeypatch, AssertionError("no split read"), pre_split_price=101.0)
    assert sum(p.sell_volume for p in resp.insider_data.flow_data) == pytest.approx(0.011)
    assert degraded == []


def test_the_stored_holders_rows_with_the_old_sums_are_refused():
    assert _HOLDERS_PAYLOAD_VERSION >= 8
