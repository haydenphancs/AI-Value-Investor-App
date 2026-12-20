"""
Whale-service pure-transform hardening — annualized return (CAGR) outlier
filtering and sector-allocation clamping.

Two defects this pins:

1. The CAGR compounds year-end 1-year returns. A yearly return <= -100% is
   impossible for a long-only 13F portfolio. Admitting sub-(-100%) values let an
   EVEN count of them multiply to a spuriously POSITIVE product that slipped
   past the `product <= 0` guard and surfaced a fabricated CAGR (e.g. two -150%
   years -> a bogus -50%) on the whale profile.

   These now target `_whale_common.compute_13f_cagr` DIRECTLY rather than
   `WhaleService._compute_avg_annual_return`. That method is a one-line delegate
   now, and the formula it used to own had a second, DIVERGENT copy in
   `scripts/hydrate_whales.py` with a -200 floor — so tests aimed only at the
   service were green while the code that actually runs in production used the
   broken floor. Testing the shared helper is what makes them cover both.

   The single-1-year fallback these used to exercise is GONE: a lone 1-year
   figure is now `insufficient_history`, never a number captioned "CAGR".

2. `sectors_from_holdings` (the donut since v5) sums holding allocations per sector.
   whale_sector_allocations.allocation has a DB CHECK (0..100); an aggregate
   above 100 (rounding/overlap on a concentrated fund) would raise a CHECK
   violation mid-sync and wipe the sector rows. Values must be clamped to 100.

Pure math — no network, no Supabase. Run via `python -m pytest` from backend/.
"""

import asyncio

import pytest

from app.services import _whale_common as wc
from app.services._whale_common import (
    RETURN_INSUFFICIENT,
    RETURN_OK,
    RETURN_UNAVAILABLE,
    compute_13f_cagr,
    sectors_from_holdings,
)
from app.services.whale_service import WhaleService


def _ye(date: str, pct: float) -> dict:
    return {"date": date, "performancePercentage1year": pct}


# ── CAGR outlier filter ──────────────────────────────────────────────


def test_even_count_of_sub_negative_100_returns_is_rejected():
    # Two -150% year-ends would multiply to (+0.25) and yield a bogus -50% CAGR
    # that slips past the product<=0 guard. Both must be filtered out, leaving
    # too few years to annualize.
    perf = [_ye("2023-12-31", -150.0), _ye("2024-12-31", -150.0)]
    result = compute_13f_cagr(perf)
    assert result.value is None
    assert result.status == RETURN_INSUFFICIENT


def test_a_lone_one_year_figure_is_never_reported_as_a_cagr():
    """The defect this replaces: with no year-end rows the old code returned the
    latest 1-year return AND still captioned it "13F Portfolio CAGR" — a false
    statement about the data. It must now decline to produce a number."""
    perf = [{"date": "2024-06-30", "performancePercentage1year": 42.0}]
    result = compute_13f_cagr(perf)
    assert result.value is None, "a 1-year return must not surface as a CAGR"
    assert result.status == RETURN_INSUFFICIENT


def test_one_year_end_row_is_insufficient():
    result = compute_13f_cagr([_ye("2024-12-31", 12.0)])
    assert result.value is None
    assert result.status == RETURN_INSUFFICIENT


def test_valid_year_end_returns_compound_to_cagr():
    perf = [_ye("2023-12-31", 21.0), _ye("2024-12-31", 21.0)]
    result = compute_13f_cagr(perf)
    assert result.status == RETURN_OK
    assert abs(result.value - 21.0) < 0.1


def test_the_window_travels_with_the_number():
    """A 2-year and a 10-year figure used to render identically because the
    window was computed and then discarded."""
    perf = [_ye(f"20{y}-12-31", 10.0) for y in range(20, 25)]
    result = compute_13f_cagr(perf)
    assert result.status == RETURN_OK
    assert result.window_years == 5


def test_duplicate_year_end_rows_do_not_inflate_the_exponent():
    """FMP can return two rows for one year-end. Counting both would compound it
    twice AND change the denominator, silently altering the answer."""
    perf = [_ye("2024-12-31", 10.0), _ye("2024-12-31", 10.0), _ye("2025-12-31", 20.0)]
    result = compute_13f_cagr(perf)
    assert result.window_years == 2


def test_a_heavy_loss_above_the_floor_is_allowed():
    # A terrible year is POSSIBLE — must NOT be over-filtered by the floor.
    perf = [_ye("2023-12-31", -89.0), _ye("2024-12-31", -85.0)]
    result = compute_13f_cagr(perf)
    assert result.status == RETURN_OK
    assert result.value < -80.0


def test_a_near_total_loss_is_a_broken_row_and_ends_the_window():
    """A -99% year is a near-empty quarter in FMP's history, not a return (the floor
    was -100 until 2026-12-19). The years before it are not compounded across it."""
    perf = [_ye("2021-12-31", 10.0), _ye("2022-12-31", -99.2),
            _ye("2023-12-31", 10.0), _ye("2024-12-31", 10.0)]
    result = compute_13f_cagr(perf)
    assert (round(result.value, 6), result.window_years) == (10.0, 2)
    assert compute_13f_cagr(perf[:3]).status == RETURN_INSUFFICIENT


def test_years_are_never_compounded_across_a_missing_one():
    perf = [_ye("2018-12-31", 50.0), _ye("2019-12-31", 50.0),
            _ye("2022-12-31", 10.0), _ye("2023-12-31", 10.0), _ye("2024-12-31", 10.0)]
    assert compute_13f_cagr(perf).window_years == 3
    assert compute_13f_cagr(list(reversed(perf))).window_years == 3


def test_extreme_positive_outlier_is_rejected():
    # >= 500% for a year is treated as corrupt data.
    perf = [_ye("2023-12-31", 900.0), _ye("2024-12-31", 10.0)]
    result = compute_13f_cagr(perf)
    assert result.status == RETURN_INSUFFICIENT


def test_no_data_is_unavailable_not_insufficient():
    """Load-bearing distinction: only `insufficient_history` is a judgement about
    the whale and may CLEAR a stored value. `unavailable` means we could not read
    FMP, and an outage must never blank good data."""
    assert compute_13f_cagr([]).status == RETURN_UNAVAILABLE
    assert compute_13f_cagr(None).status == RETURN_UNAVAILABLE
    assert compute_13f_cagr([_ye("2024-12-31", 5.0)]).status == RETURN_INSUFFICIENT


def test_the_service_delegate_returns_the_same_answer():
    """`WhaleService._compute_avg_annual_return` must stay a delegate — owning a
    second copy of the formula is how it drifted from hydrate_whales."""
    perf = [_ye("2023-12-31", 21.0), _ye("2024-12-31", 21.0)]
    assert WhaleService._compute_avg_annual_return(perf) == compute_13f_cagr(perf)


# ── One book, two filers (Pershing Square, 2026-Q2) ──────────────────

_NEW, _OLD = "0002026053", "0001336528"
# FMP, 2026-12-19. The new filer reported Howard Hughes alone until 2026-Q1.
_NEW_ROWS = [_ye("2026-09-30", 5.3783), _ye("2026-06-30", 5.9111),
             _ye("2026-03-31", -6.2815), _ye("2025-12-31", 18.1778)]
_OLD_ROWS = [_ye("2026-03-31", 12.3782)] + [_ye(f"{2025 - i}-12-31", v) for i, v in enumerate([
    14.033, 13.7991, 29.2783, -15.064, 34.2576, 16.0691, 41.1837, 0.9166, 8.994, -6.0283, -22.3751,
    38.253, 23.0678, 18.3219, -3.2134, 16.7894, -52.6257, -4.4279, 9.6726, 74.158, 0.0])]


def _joined(new_rows, old_rows=_OLD_ROWS, cik=_NEW):
    asked = []

    async def fetch(c):
        asked.append(c)
        if isinstance(old_rows, Exception):
            raise old_rows
        return old_rows
    return asyncio.run(wc.annual_return_13f(cik, new_rows, fetch)), asked


def test_a_moved_book_keeps_its_record():
    """The switch to the new filer turned 7.91% over 21 years into "Not enough history"."""
    result, asked = _joined(_NEW_ROWS)
    assert (result.value, result.window_years, result.status) == (7.91, 21, RETURN_OK)
    assert asked == [_OLD] and result == compute_13f_cagr(_OLD_ROWS)
    assert _joined(_NEW_ROWS, cik=2026053)[0] == result          # the CIK without its zeros


def test_the_hand_over_year_is_left_out_and_later_years_count():
    """FMP's 2026 figure compounds two quarters of one stock: it is nobody's year."""
    year_one = [_ye("2026-12-31", 300.0)] + _NEW_ROWS
    assert _joined(year_one)[0] == _joined(_NEW_ROWS)[0]
    later = [_ye("2028-12-31", 10.0), _ye("2027-12-31", 20.0)] + year_one
    result, _ = _joined(later)
    assert result.window_years == 23                              # 21 + 2027 + 2028, not 2026
    assert _joined([r for r in later if r["date"] != "2026-12-31"])[0] == result   # no such row
    product = 1.1 * 1.2 * (1 + compute_13f_cagr(_OLD_ROWS).value / 100) ** 21
    assert result.value == pytest.approx((product ** (1 / 23) - 1) * 100, abs=0.02)
    # The old filer's own later rows are not this book's, and neither are the new one's earlier.
    stray = [_ye("2027-12-31", 400.0), _ye("2026-12-31", 400.0)] + _OLD_ROWS
    assert _joined(later, stray)[0] == result
    assert _joined(_NEW_ROWS, stray)[0] == _joined(_NEW_ROWS)[0]


def test_a_real_hole_still_ends_the_run():
    no_2025 = [r for r in _OLD_ROWS if r["date"] != "2025-12-31"]
    two = [_ye("2028-12-31", 10.0), _ye("2027-12-31", 20.0)] + _NEW_ROWS
    assert _joined(two, no_2025)[0].window_years == 2
    assert _joined(two[1:], no_2025)[0].status == RETURN_INSUFFICIENT
    missing_2027 = [two[0]] + _NEW_ROWS
    assert _joined(missing_2027)[0].status == RETURN_INSUFFICIENT


@pytest.mark.parametrize("old", [
    [], None, {"a": 1}, RuntimeError("429"),
    [{"Error Message": "Limit Reach"}],                           # a 200 the client wraps in a list
    [_ye("2026-03-31", 12.4)], [_ye("2025-12-31", None)], [_ye("2025-12-31", -150.0)]])
def test_an_unread_old_record_never_clears_or_shortens_the_return(old):
    later = [_ye("2028-12-31", 10.0), _ye("2027-12-31", 20.0)] + _NEW_ROWS
    assert _joined(later, old)[0].status == RETURN_UNAVAILABLE


@pytest.mark.parametrize("rows", [[], None])
def test_an_unread_new_record_asks_nothing_and_clears_nothing(rows):
    result, asked = _joined(rows)
    assert result.status == RETURN_UNAVAILABLE and asked == []


def test_junk_rows_are_skipped():
    junk = [None, "x", {"date": None}, {}, {"date": "2024-13-45", "performancePercentage1year": 9}]
    assert _joined(junk + _NEW_ROWS, junk + _OLD_ROWS)[0] == _joined(_NEW_ROWS)[0]


@pytest.mark.parametrize("cik", ["0001067983", _OLD, None, ""])
def test_every_other_filer_is_read_exactly_as_before(cik):
    result, asked = _joined(_OLD_ROWS, cik=cik)
    assert result == compute_13f_cagr(_OLD_ROWS) and asked == []


def test_a_book_taken_over_on_january_first_loses_no_year(monkeypatch):
    monkeypatch.setattr(wc, "THIRTEEN_F_FIRST_FULL_BOOK", {_NEW: (2026, 1)})
    assert _joined([_ye("2026-12-31", 10.0)] + _NEW_ROWS)[0].window_years == 22


def test_both_writers_join_the_two_records():
    import scripts.hydrate_whales as hw

    class _FMP:
        async def get_stock_price_change(self, t):
            return {}

        async def get_company_profiles_batch(self, t):
            return []

        async def get_institutional_performance(self, cik):
            return {_OLD: _OLD_ROWS}[cik]
    whale = {"id": "w", "cik": _NEW, "associated_ticker": "PSH.L"}
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    s = WhaleService.__new__(WhaleService)
    h.fmp = s.fmp = _FMP()
    night = asyncio.run(h._compute_ytd_return("w", 0.0, _NEW_ROWS, whale=whale))
    live = asyncio.run(s._compute_best_annual_return(whale, _NEW_ROWS))
    assert night == live and (night.value, night.window_years) == (7.91, 21)


def test_the_two_hand_over_tables_agree():
    from app.services.marketing import company_news_rules as R
    assert {old: new for new, old in wc.THIRTEEN_F_PREDECESSOR.items()} == dict(R.THIRTEEN_F_SUCCESSORS)
    assert {wc.THIRTEEN_F_PREDECESSOR[c]: f"{y}-Q{q}" for c, (y, q) in
            wc.THIRTEEN_F_FIRST_FULL_BOOK.items()} == dict(R.THIRTEEN_F_SUCCESSOR_SINCE)


# ── Sector allocation clamp ──────────────────────────────────────────


def test_sector_allocation_clamped_to_100():
    # Two Technology holdings whose allocations aggregate to 101.5 (> 100): rounding in
    # the stored holdings can do this on a concentrated book.
    holdings = [
        {"ticker": "AAA", "allocation": 60.3},
        {"ticker": "BBB", "allocation": 41.2},
    ]
    sectors, unresolved = sectors_from_holdings(
        holdings, {"AAA": "Technology", "BBB": "Technology"}, ["AAA", "BBB"],
    )
    tech = next(s for s in sectors if s["name"] == "Technology")
    assert tech["allocation"] == 100.0  # 101.5 clamped to the DB CHECK ceiling
    assert all(0.0 <= s["allocation"] <= 100.0 for s in sectors)
    assert unresolved == 0.0


def test_sector_build_empty_input_returns_empty():
    assert sectors_from_holdings([], {}, []) == ([], 0.0)
