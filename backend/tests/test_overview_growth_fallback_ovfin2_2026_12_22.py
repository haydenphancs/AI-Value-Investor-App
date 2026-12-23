"""OVFIN-2 (Financials session's review of the merged push tree, 2026-12-22): the Overview's
DEGRADED Growth card printed a year-over-year figure the Growth chart refuses.

`StockOverviewService._build_growth_snapshot` runs only when `get_growth_snapshot` raised. It took
the first two annual rows FMP listed (`income_annual[0]` / `[1]`, the same for cash flow), so:
- a same-date AMENDMENT (FMP lists the original and the 10-K/A for one period end) compared a year
  with itself (0.0%), or the original with the year before it;
- a fiscal-year-end TRANSITION STUB (six months) was measured as a full year (-50%), and the next
  full year against that stub (+140%);
- a change of REPORTING CURRENCY compared euros with dollars;
- EPS fell back to `eps` or key metrics' `netIncomePerShare`, two series the chart never reads.
The real card (`growth_snapshot_service`) and the Growth chart print "—" or the right figure there.

The fix: every row is `growth_service.latest_annual_growth`, the newest point of the Growth
chart's own series (`_compute_growth_points`) over the overview's annual rows. These tests feed
the outliers through the fallback and assert what the chart prints, and pin the series keys to
the ones the chart reads.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.services.growth_service import _compute_growth_points, latest_annual_growth
from app.services.stock_overview_service import StockOverviewService

_BACKEND = Path(__file__).resolve().parents[1]
_GROWTH = _BACKEND / "app/services/growth_service.py"
_OVERVIEW = _BACKEND / "app/services/stock_overview_service.py"


def _svc() -> StockOverviewService:
    return StockOverviewService.__new__(StockOverviewService)


def _card(income=None, cashflow=None, **kw):
    return _svc()._build_growth_snapshot(income or [], cashflow or [], ticker="TEST", **kw)


def _values(card) -> list:
    return [m.value for m in card.metrics]


def _inc(date, revenue=None, op=None, eps=None, **extra) -> dict:
    row = {"date": date, **extra}
    if revenue is not None:
        row["revenue"] = revenue
    if op is not None:
        row["operatingIncome"] = op
    if eps is not None:
        row["epsDiluted"] = eps
    return row


def _cf(date, fcf, **extra) -> dict:
    return {"date": date, "freeCashFlow": fcf, **extra}


# ── the happy path still prints the figure ──────────────────────────────────


def test_two_clean_years_print_every_row():
    card = _card(
        [_inc("2025-12-31", 110.0, 22.0, 2.2), _inc("2024-12-31", 100.0, 20.0, 2.0)],
        [_cf("2025-12-31", 30.0), _cf("2024-12-31", 20.0)],
    )
    assert _values(card) == ["+10.0%", "+10.0%", "+50.0%", "+10.0%"]
    assert card.rating == 0 and card.weighted_score is None
    assert all(m.score is None for m in card.metrics)


def test_oldest_first_input_reads_the_same_as_newest_first():
    inc = [_inc("2025-12-31", 110.0, 22.0, 2.2), _inc("2024-12-31", 100.0, 20.0, 2.0)]
    assert _values(_card(inc)) == _values(_card(list(reversed(inc))))


# ── a same-date amendment ────────────────────────────────────────────────────


@pytest.mark.parametrize("amendment_first", [True, False])
def test_an_amendment_is_never_compared_with_its_own_year(amendment_first):
    """Old code: rows [0] and [1] were the 10-K and its 10-K/A for FY2025 → "+0.0%" (or the
    original against the amendment). The chart keeps the NEWEST filing for the date and
    compares it with FY2024."""
    original = _inc("2025-12-31", 100.0, 20.0, 2.0, filingDate="2026-02-20")
    amended = _inc("2025-12-31", 105.0, 21.0, 2.1, filingDate="2026-05-01")
    prior = _inc("2024-12-31", 84.0, 15.0, 1.5, filingDate="2025-02-20")
    pair = [amended, original] if amendment_first else [original, amended]
    card = _card(pair + [prior])
    assert _values(card)[0] == "+25.0%"     # 105 vs 84, the amendment's figure
    assert _values(card)[1] == "+40.0%"     # 2.1 vs 1.5
    assert _values(card)[3] == "+40.0%"     # 21 vs 15


def test_a_cash_flow_amendment_with_no_year_before_it_is_no_growth():
    """The overview reads two cash-flow rows: an original and its amendment leave ONE period,
    so there is no year-ago base ("—"), never the year against itself."""
    card = _card(cashflow=[_cf("2025-12-31", 30.0, filingDate="2026-05-01"),
                           _cf("2025-12-31", 20.0, filingDate="2026-02-20")])
    assert _values(card)[2] == "—"


# ── a fiscal-year-end transition stub ────────────────────────────────────────


def test_a_six_month_stub_is_not_a_year_of_growth():
    """Old code: 50 (six months to 2025-06-30) vs 100 (the year to 2024-12-31) → "-50.0%"."""
    card = _card([_inc("2025-06-30", 50.0, 10.0, 1.0, fiscalYear="2025"),
                  _inc("2024-12-31", 100.0, 20.0, 2.0, fiscalYear="2024"),
                  _inc("2023-12-31", 90.0, 18.0, 1.8, fiscalYear="2023")])
    assert _values(card)[0] == "—" and _values(card)[1] == "—" and _values(card)[3] == "—"


def test_the_first_full_year_after_a_stub_is_not_measured_against_it():
    """Old code: 120 (the year to 2026-06-30) vs 50 (the stub) → "+140.0%"."""
    card = _card([_inc("2026-06-30", 120.0, 24.0, 2.4, fiscalYear="2026"),
                  _inc("2025-06-30", 50.0, 10.0, 1.0, fiscalYear="2025"),
                  _inc("2024-12-31", 100.0, 20.0, 2.0, fiscalYear="2024")])
    assert _values(card)[0] == "—" and _values(card)[3] == "—"


def test_a_52_53_week_year_still_pairs_with_the_year_before():
    """A Saturday-nearest year end (371 days apart) is a full year, not a gap or a stub."""
    card = _card([_inc("2026-01-03", 110.0, fiscalYear="2025"),
                  _inc("2024-12-28", 100.0, fiscalYear="2024")])
    assert _values(card)[0] == "+10.0%"


def test_a_missing_year_between_two_rows_is_no_growth():
    """Two rows two years apart: no year-ago row, so "—", never a two-year change as YoY."""
    card = _card([_inc("2025-12-31", 121.0), _inc("2023-12-31", 100.0)])
    assert _values(card)[0] == "—"


# ── a change of reporting currency ───────────────────────────────────────────


def test_a_currency_switch_prints_no_growth():
    """Old code: 100 (EUR) vs 90 (USD) → "+11.1%"."""
    card = _card(
        [_inc("2025-12-31", 100.0, 20.0, 2.0, reportedCurrency="EUR"),
         _inc("2024-12-31", 90.0, 18.0, 1.8, reportedCurrency="USD")],
        [_cf("2025-12-31", 30.0, reportedCurrency="EUR"),
         _cf("2024-12-31", 20.0, reportedCurrency="USD")],
    )
    assert _values(card) == ["—", "—", "—", "—"]


def test_a_missing_currency_code_on_one_side_is_not_a_switch():
    card = _card([_inc("2025-12-31", 110.0, reportedCurrency="EUR"),
                  _inc("2024-12-31", 100.0)])
    assert _values(card)[0] == "+10.0%"


# ── EPS reads the chart's series only ────────────────────────────────────────


def test_eps_never_falls_back_to_basic_eps():
    """The chart reads `epsDiluted`; old code used `eps` when it was absent."""
    card = _card([{"date": "2025-12-31", "eps": 2.2}, {"date": "2024-12-31", "eps": 2.0}])
    assert _values(card)[1] == "—"


def test_a_loss_narrowing_reads_as_an_improvement():
    """The chart's sign rule (abs base): -1.0 → -0.5 is +50%."""
    card = _card([_inc("2025-12-31", eps=-0.5), _inc("2024-12-31", eps=-1.0)])
    assert _values(card)[1] == "+50.0%"


# ── malformed and degenerate inputs never crash and never invent a figure ───


@pytest.mark.parametrize("income", [
    [],
    [_inc("2025-12-31", 100.0)],                                   # one year
    [{"revenue": 110.0}, {"revenue": 100.0}],                      # undated
    [{"date": "not-a-date", "revenue": 110.0}, {"date": "", "revenue": 100.0}],
    ["junk", None, 7, _inc("2025-12-31", 100.0)],                  # non-dict rows
    [_inc("2025-12-31", float("inf")), _inc("2024-12-31", 100.0)],  # non-finite current
    [_inc("2025-12-31", 1e308), _inc("2024-12-31", 1e-308)],       # overflow to inf
])
def test_degenerate_income_lists_print_no_growth(income):
    card = _card(income)
    assert _values(card)[0] == "—"
    assert card.rating == 0


def test_a_none_list_is_read_as_empty():
    card = _svc()._build_growth_snapshot(None, None, ticker="TEST")
    assert _values(card) == ["—"] * 4


def test_an_excluded_fcf_row_still_reads_nm():
    card = _card(cashflow=[_cf("2025-12-31", 30.0), _cf("2024-12-31", 20.0)],
                 excluded_rows=frozenset({"fcf_growth"}))
    assert _values(card)[2] == "N/M"


# ── the shared helper is the chart's newest point ────────────────────────────


@pytest.mark.parametrize("key", ["revenue", "operatingIncome", "epsDiluted"])
def test_latest_annual_growth_is_the_charts_newest_point(key):
    rows = [_inc("2025-12-31", 110.0, 22.0, 2.2), _inc("2024-12-31", 100.0, 20.0, 2.0),
            _inc("2023-12-31", 80.0, 16.0, 1.6)]
    points = _compute_growth_points(rows, key, is_quarterly=False)
    assert latest_annual_growth(rows, key) == (points[-1]["yoy_change_percent"], points[-1]["period"])
    assert latest_annual_growth([], key) == (None, None)


# ── the fallback reads the same series the chart does ───────────────────────


def _calls(path: Path, func: str) -> list:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and getattr(n.func, "id", getattr(n.func, "attr", None)) == func]


def _first_str_arg(call: ast.Call, index: int):
    arg = call.args[index] if len(call.args) > index else None
    return arg.value if isinstance(arg, ast.Constant) else None


def test_the_fallback_reads_the_charts_four_series():
    """The chart's annual series for the card's four rows (growth_service `get_growth`):
    revenue, epsDiluted, operatingIncome from the income rows; freeCashFlow through
    `free_cash_flow_reading`. The fallback must name the same keys and reading."""
    chart = {(_first_str_arg(c, 1), any(k.arg == "reading" and getattr(k.value, "id", None)
                                         == "free_cash_flow_reading" for k in c.keywords))
             for c in _calls(_GROWTH, "_compute_growth_points")
             if any(k.arg == "is_quarterly" and getattr(k.value, "value", None) is False
                    for k in c.keywords)}
    assert {("revenue", False), ("epsDiluted", False), ("operatingIncome", False),
            ("freeCashFlow", True)} <= chart

    src = _OVERVIEW.read_text(encoding="utf-8")
    start = src.index("    def _build_growth_snapshot(")
    body = src[start: src.index("    def _build_valuation_snapshot(", start)]
    tree = ast.parse("class _X:\n" + body)
    fallback = {(_first_str_arg(c, 1), len(c.args) > 2 and getattr(c.args[2], "id", None)
                 == "free_cash_flow_reading")
                for c in ast.walk(tree) if isinstance(c, ast.Call)
                and getattr(c.func, "id", None) == "_growth"}
    assert fallback == {("revenue", False), ("epsDiluted", False), ("operatingIncome", False),
                        ("freeCashFlow", True)}
    # No stand-in series and no raw first-two-rows read survive.
    for gone in ('"eps"', "netIncomePerShare", "income_annual[1]", "cashflow_annual[1]"):
        assert gone not in body, gone


# ── review round (2026-12-22): the rows the overview really fetches ─────────
#
# The overview read 3 annual income rows and 2 cash-flow rows. The Growth chart only knows a
# year-ago base is a six-month transition stub when the row BEFORE that base is in the list,
# so with two rows the cash-flow row printed a full year against six months (+100%), and
# with three an amendment beside its original pushed the stub's predecessor out (+140%).


from app.services.growth_snapshot_service import _fmt_growth as real_card_format
from app.services.stock_overview_service import ANNUAL_GROWTH_ROWS


def _fetched(rows: list) -> list:
    """What the overview's bundle holds: FMP's newest-first rows, cut at its limit."""
    newest_first = sorted(rows, key=lambda r: (r.get("date", ""), r.get("filingDate", "")),
                          reverse=True)
    return newest_first[:ANNUAL_GROWTH_ROWS]


def _real_card(rows: list, key: str, reading=None) -> str:
    """The real card's row: the chart's newest point over its 16 rows, its formatter."""
    yoy, _ = latest_annual_growth(rows[:16], key, reading=reading)
    return real_card_format(yoy)


_TRANSITION_CF = [
    _cf("2023-12-31", 200.0, fiscalYear="2023"),
    _cf("2022-12-31", 100.0, fiscalYear="2022", period="FY"),    # six-month stub
    _cf("2022-06-30", 180.0, fiscalYear="2022"),
    _cf("2021-06-30", 170.0, fiscalYear="2021"),
]


def test_a_cash_flow_stub_is_seen_with_the_rows_the_overview_fetches():
    """Old 2-row window: cashflow [FY2023, stub] → "+100.0%"; the real card says "—"."""
    card = _card(cashflow=_fetched(_TRANSITION_CF))
    assert _values(card)[2] == "—" == _real_card(_TRANSITION_CF, "freeCashFlow")


def test_an_amendment_beside_a_stub_still_leaves_the_stubs_predecessor_in_view():
    """Old 3-row window: [10-K/A, 10-K (same date), stub] → "+140.0%"; real card "—"."""
    rows = [_inc("2026-06-30", 120.0, 24.0, 2.4, fiscalYear="2026", filingDate="2026-10-01"),
            _inc("2026-06-30", 118.0, 23.0, 2.3, fiscalYear="2026", filingDate="2026-08-20"),
            _inc("2025-06-30", 50.0, 10.0, 1.0, fiscalYear="2025", filingDate="2025-08-20"),
            _inc("2024-12-31", 100.0, 20.0, 2.0, fiscalYear="2024", filingDate="2025-02-20"),
            _inc("2023-12-31", 90.0, 18.0, 1.8, fiscalYear="2023", filingDate="2024-02-20")]
    card = _card(_fetched(rows))
    assert _values(card)[0] == "—" == _real_card(rows, "revenue")
    assert _values(card)[3] == "—" == _real_card(rows, "operatingIncome")


_SCENARIOS = {
    "clean": [_inc(f"{y}-12-31", 100.0 * 1.1 ** (y - 2019), 10.0 + y - 2019, 1.0 + (y - 2019) / 10,
                   fiscalYear=str(y)) for y in range(2019, 2026)],
    "currency switch": [_inc("2025-12-31", 110.0, 12.0, 1.2, reportedCurrency="EUR"),
                        _inc("2024-12-31", 100.0, 10.0, 1.0, reportedCurrency="USD"),
                        _inc("2023-12-31", 90.0, 9.0, 0.9, reportedCurrency="USD")],
    "loss narrowing": [_inc("2025-12-31", -5.0, -2.0, -0.5), _inc("2024-12-31", -10.0, -4.0, -1.0),
                       _inc("2023-12-31", -12.0, -5.0, -1.2)],
    "newest blank": [_inc("2025-12-31"), _inc("2024-12-31", 150.0, 15.0, 1.5),
                     _inc("2023-12-31", 100.0, 10.0, 1.0)],
    "gap year": [_inc("2025-12-31", 121.0), _inc("2023-12-31", 100.0), _inc("2022-12-31", 90.0)],
    "tiny decline": [_inc("2025-12-31", 99.96, 9.996, 0.9996), _inc("2024-12-31", 100.0, 10.0, 1.0)],
}


@pytest.mark.parametrize("name", sorted(_SCENARIOS))
@pytest.mark.parametrize("key, index", [("revenue", 0), ("epsDiluted", 1), ("operatingIncome", 3)])
def test_the_fallback_prints_what_the_real_card_prints(name, key, index):
    """Parity, row by row: the fallback over the bundle's rows == the real card over its own."""
    rows = _SCENARIOS[name]
    assert _values(_card(_fetched(rows)))[index] == _real_card(rows, key)


def test_the_bundle_fetches_enough_annual_rows():
    """`_fetch_fundamentals` asks for ANNUAL_GROWTH_ROWS income and cash-flow rows, and that is
    enough for newest + base + the base's predecessor + one same-date amendment."""
    assert ANNUAL_GROWTH_ROWS >= 4
    src = _OVERVIEW.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fetch = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                 and n.name == "_fetch_fundamentals")
    limits = {}
    for call in ast.walk(fetch):
        name = getattr(call.func, "attr", None) if isinstance(call, ast.Call) else None
        if name in ("get_income_statement", "get_cash_flow_statement"):
            kw = {k.arg: k.value for k in call.keywords}
            if getattr(kw.get("period"), "value", None) == "annual":
                limits[name] = getattr(kw.get("limit"), "id", None)
    assert limits == {"get_income_statement": "ANNUAL_GROWTH_ROWS",
                      "get_cash_flow_statement": "ANNUAL_GROWTH_ROWS"}


# ── a row that cannot be read is that row's "—", never the Overview ─────────


@pytest.mark.parametrize("bad_date", [20241231, ["2024-12-31"], 2024.0])
def test_a_non_string_date_shows_no_growth_and_never_raises(bad_date, caplog):
    income = [_inc("2025-12-31", 110.0, 11.0, 1.1), {"date": bad_date, "revenue": 100.0,
                                                      "operatingIncome": 10.0, "epsDiluted": 1.0}]
    with caplog.at_level("WARNING"):
        card = _card(income, [_cf("2025-12-31", 30.0), _cf("2024-12-31", 20.0)])
    values = _values(card)
    assert values[2] == "+50.0%"                           # the cash-flow row is untouched
    for i in (0, 1, 3):
        assert values[i] in ("—",), values
    assert "Overview Growth fallback" in caplog.text and "TEST" in caplog.text


def test_the_snapshot_list_still_builds_when_the_growth_rows_are_malformed():
    """End to end through `_build_snapshots`: the other cards come back and Growth is the
    unrated fallback; before the guard this raised TypeError out of the Overview build."""
    from app.schemas.stock_overview import SnapshotItemResponse as Item

    def _stub(category):
        return Item(category=category, rating=3, metrics=[], weighted_score=3.0)

    snaps = _svc()._build_snapshots(
        [], [], [{"date": "2025-12-31", "revenue": 1.0}, {"date": 20241231, "revenue": 1.0}],
        [], [{"date": 5, "freeCashFlow": 1.0}], 10.0, 1e9, "Technology",
        profitability_snapshot=_stub("Profitability"), valuation_snapshot=_stub("Price"),
        health_snapshot=_stub("Financial Health"), ownership_snapshot=_stub("Ownership"),
        industry="Software", ticker="TEST",
    )
    growth = next(s for s in snaps if s.category == "Growth")
    assert growth.rating == 0 and [m.value for m in growth.metrics] == ["—"] * 4


def test_a_non_list_payload_reads_as_no_rows():
    card = _svc()._build_growth_snapshot({"date": "2025-12-31"}, "junk", ticker="TEST")
    assert _values(card) == ["—"] * 4


# ── one formatter for both cards ─────────────────────────────────────────────


@pytest.mark.parametrize("yoy, shown", [(-0.04, "+0.0%"), (-0.05, "-0.1%"), (0.0, "+0.0%"),
                                        (-0.0, "+0.0%"), (12.345, "+12.3%"), (-12.35, "-12.3%"),
                                        (None, "—")])
def test_both_cards_format_a_figure_the_same_way(yoy, shown):
    """The sign of the value AS SHOWN (the app-wide rule since 2026-12-21): a -0.04% change
    read "-0.0%" on the real card and "+0.0%" on the fallback."""
    assert real_card_format(yoy) == shown


def test_the_fallback_uses_the_real_cards_formatter():
    src = _OVERVIEW.read_text(encoding="utf-8")
    start = src.index("    def _build_growth_snapshot(")
    body = src[start: src.index("    def _build_valuation_snapshot(", start)]
    assert "from app.services.growth_snapshot_service import _fmt_growth" in body
    assert "def _fmt_growth" not in body
