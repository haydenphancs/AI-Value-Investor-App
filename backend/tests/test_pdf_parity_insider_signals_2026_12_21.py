"""The PDF's Insider & Management, Hidden Market Signals and Institutions blocks print what the
in-app report prints (owner 2026-12-21: "make sure the data on the pdf must match with the
report"). Every formatter in `pdf_signals_format` ports ONE named iOS formatter; these tests pin
the port on outliers (None, wrong types, NaN, zero, negative, half-way roundings, one malformed
row among good ones) and the rendered sections on their empty states.

Findings: #28 zero table, #29 sentiment badge, #30 recent-transaction columns, #31 key-management
ownership, #32 capital-allocation cells, #33 short 3-month change, #35 congress row columns,
#36 13F net quarterly chart, #38 the Institutions empty state."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from app.services import pdf_signals_format as f
from app.services.pdf_report_service import build_context, render_html

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
NAN = float("nan")


def _html(data: dict) -> str:
    return render_html(build_context(data))


def _plain(html: str) -> str:
    """Visible text, one space between tokens; Jinja's `'` escape put back."""
    text = re.sub(r"<[^>]+>", " ", html).replace("&#39;", "'").replace("&amp;", "&")
    return re.sub(r"\s+", " ", text)


def _section(html: str, start: str, end: str) -> str:
    return html[html.index(start):html.index(end)]


def _sec05(html: str) -> str:
    return _section(html, "═══ 7. Insider & Management ═══", "═══ 8. Hidden Market Signals ═══")


def _sec06(html: str) -> str:
    return _section(html, "═══ 8. Hidden Market Signals ═══", "═══ 9. Industry & Competitive Moat ═══")


def _sec09(html: str) -> str:
    return _section(html, "Valuation &amp; Institutions", "═══ 12. Factors to Watch ═══")


# ── dates ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,want", [
    ("2026-03-15", "03/15/2026"), (" 2026-03-05 ", "03/05/2026"), ("bad", "bad"),
    ("2026-13-40", "2026-13-40"), ("", "—"), (None, "—"), (20260315, "—"),
])
def test_us_date_label(raw, want):
    assert f.us_date_label(raw) == want


# ── #28 / #29 insider activity: no zero table, the sentiment badge ───────────

@pytest.mark.parametrize("row,want", [
    ({"has_activity": False, "buy_volume": 5, "sell_volume": 2}, False),   # explicit False wins
    ({"has_activity": True, "buy_volume": 0, "sell_volume": 0}, True),     # explicit True wins
    ({"buy_volume": 0.2}, True),
    ({"sell_volume": 3}, True),
    ({"buy_volume": 0, "sell_volume": 0}, False),
    ({"buy_volume": NAN, "sell_volume": -4}, False),
    ({"has_activity": "yes", "buy_volume": 1}, True),                      # not a bool → volumes
    ({}, False), ("junk", False), (None, False),
])
def test_flow_row_has_activity(row, want):
    assert f.flow_row_has_activity(row) is want


@pytest.mark.parametrize("raw,want", [
    ("positive", ("Positive", f.GREEN)), ("NEGATIVE", ("Negative", f.RED)),
    # `InsiderSentiment.neutral.color` is `AppColors.neutral` = the amber caution token.
    ("neutral", ("Neutral", f.CAUTION)), ("mixed", ("Neutral", f.CAUTION)),
    (None, ("Neutral", f.CAUTION)), (5, ("Neutral", f.CAUTION)), ("", ("Neutral", f.CAUTION)),
])
def test_insider_sentiment(raw, want):
    assert f.insider_sentiment(raw) == want


def test_insider_summary_rows_verbatim_with_the_apps_colours():
    rows = f.insider_summary_rows([
        {"type": "Buys", "count": 2.0, "shares": "10K", "value": "$1.5M"},
        "junk",
        {"type": "Sells", "count": None, "shares": 7, "value": None},
    ])
    assert rows == [
        {"type": "Buys", "type_color": f.GREEN, "count": "2", "shares": "10K", "value": "$1.5M"},
        {"type": "Sells", "type_color": f.RED, "count": "—", "shares": "—", "value": "—"},
    ]
    assert f.insider_summary_rows(None) == [] and f.insider_summary_rows("x") == []


_ZERO_TX = [{"type": "Buys", "count": 0, "shares": "0", "value": "$0"},
            {"type": "Sells", "count": 0, "shares": "0", "value": "$0"}]


def test_the_zero_row_shape_has_no_activity():
    insider = {"sentiment": "positive", "transactions": _ZERO_TX,
               "insider_flow": {"flow_data": [{"month": "01/2026", "buy_volume": 0,
                                               "sell_volume": 0}]}}
    view = f.insider_activity_view(insider, [])
    assert view["has_activity"] is False and view["flow_has_activity"] is False


@pytest.mark.parametrize("insider,recent,has,flow", [
    ({"transactions": [{"type": "Sells", "count": 3}]}, [], True, False),       # counts only
    ({"insider_flow": {"flow_data": [{"buy_volume": 1, "has_activity": False}]}}, [], False, False),
    ({"insider_flow": {"flow_data": ["x", {"sell_volume": 2}]}}, [], True, True),
    ({}, [{"name": "A"}], True, False),                                         # a recent trade
    ("junk", [], False, False),
    ({"transactions": "x", "insider_flow": "x"}, [], False, False),
    ({"transactions": [{"count": NAN}, {"count": -2}]}, [], False, False),
])
def test_insider_activity_view(insider, recent, has, flow):
    view = f.insider_activity_view(insider, recent)
    assert (view["has_activity"], view["flow_has_activity"]) == (has, flow)


def test_a_zero_activity_report_prints_the_apps_sentence_not_a_zero_table():
    sec = _sec05(_html({"insider_data": {
        "sentiment": "negative", "timeframe": "Last 12 Months", "transactions": _ZERO_TX,
        "insider_flow": {"flow_data": [{"month": "01/2026", "buy_volume": 0, "sell_volume": 0}]},
    }}))
    text = _plain(sec)
    assert "No open-market insider buys or sells in the last 12 months." in text
    assert "Negative" not in text                    # the badge only beside activity
    assert "<th class=\"r\">Count</th>" not in sec and "Buys 0" not in text
    assert "<svg" not in sec.split("Capital Allocation")[0]


def test_activity_prints_the_badge_the_count_table_and_the_bought_sold_legend():
    sec = _sec05(_html({"insider_data": {
        "sentiment": "Positive", "timeframe": "Last 12 Months",
        "transactions": [{"type": "Buys", "count": 2, "shares": "10K", "value": "$1.5M"},
                         {"type": "Sells", "count": 0, "shares": "0", "value": "$0"}],
        "insider_flow": {"flow_data": [{"month": "01/2026", "buy_volume": 0.01, "sell_volume": 0}]},
    }}))
    text = _plain(sec)
    assert "Insider Activity Positive" in text
    assert f"color:{f.GREEN}" in sec.split("Insider Activity")[1].split("</div>")[0]
    assert "Type Count Shares Value Buys 2 10K $1.5M Sells 0 0 $0" in text
    assert "Bought" in text and "Sold" in text and "<svg" in sec
    assert "No open-market insider" not in text


def test_counts_without_a_flow_month_print_the_table_but_no_chart():
    sec = _sec05(_html({"insider_data": {
        "sentiment": "negative", "transactions": [{"type": "Sells", "count": 3, "shares": "1M",
                                                   "value": "$9M"}],
        "insider_flow": {"flow_data": [{"month": "01/2026", "buy_volume": 4, "sell_volume": 1,
                                        "has_activity": False}]},
    }}))
    left = sec.split("Capital Allocation")[0]
    assert "Sells" in left and "<svg" not in left and "Bought" not in left


def test_a_failed_insider_fetch_says_so_once_with_no_badge_or_hint():
    sec = _sec05(_html({"insider_data": {
        "unavailable": True, "sentiment": "negative", "timeframe": "backend says unavailable",
        "transactions": [{"type": "Sells", "count": 3}],
        "recent_transactions": {"activities": [{"name": "Jane", "change_in_millions": -1}]},
    }}))
    text = _plain(sec)
    assert text.count("Insider data couldn't be loaded for this report.") == 1
    assert "backend says unavailable" not in text and "Negative" not in text
    assert "Recent Transactions" not in text and "Jane" not in text


# ── #30 recent transactions: the app's columns ───────────────────────────────

@pytest.mark.parametrize("change,want", [
    (-1.234567, "-1.23M shares"),
    (0.0000002, "+0.20 shares"),          # 0.2 of a share: a converted line
    (0.0000005, "+0.50 shares"),
    (0.0000025, "+3 shares"),             # 2.5 → 3, half AWAY from zero (Python round → 2)
    (-0.0000025, "-3 shares"),
    (0.0005, "+500 shares"),
    (0.9996, "+1000K shares"),            # 999,600 → "%.0fK" as the app prints it
    (1500.0, "+1.50B shares"),
    (0, "+0 shares"), (0.0, "+0 shares"),
    (None, "—"), (NAN, "—"), ("x", "—"), (True, "—"),
])
def test_insider_change_label(change, want):
    assert f.insider_change_label(change) == want


@pytest.mark.parametrize("raw,want", [
    ("Informative Buy", ("Informative Buy", f.GREEN)),
    ("Informative Sell", ("Informative Sell", f.RED)),
    ("Uninformative Buy", ("Uninformative Buy", f.GREY)),
    ("garbage", ("Uninformative Sell", f.GREY)), (None, ("Uninformative Sell", f.GREY)),
])
def test_insider_type(raw, want):
    assert f.insider_type(raw) == want


@pytest.mark.parametrize("price,est,want", [
    (150, None, "$150.00"), (150, "true", "$150.00"), (150, False, "$150.00"),
    # A market close standing in for the filing's price is never printed (licence, #55).
    (150.004, True, "—"), (None, True, "—"), (0, True, "—"),
    (0, None, "$0"), (-5, None, "$0"), (NAN, None, "$0"), ("x", None, "$0"),
])
def test_insider_price_label(price, est, want):
    assert f.insider_price_label(price, est) == want


def test_recent_rows_survive_a_malformed_row():
    rows = f.recent_insider_rows([
        {"name": " Jane Roe ", "title": "CEO", "date": "2026-03-15", "change_in_millions": -0.5,
         "transaction_type": "Informative Sell", "price_at_transaction": 99.5},
        "junk", None,
        {"name": None, "date": "bad", "change_in_millions": None, "transaction_type": 7},
    ])
    assert rows[0] == {
        "name": "Jane Roe", "title": "CEO", "date_label": "03/15/2026",
        "change_label": "-500K shares", "change_color": f.RED,
        "type_label": "Informative Sell", "type_color": f.RED, "price_label": "$99.50",
    }
    assert rows[1]["change_label"] == "—" and rows[1]["change_color"] == f.GREY
    assert rows[1]["date_label"] == "bad" and rows[1]["type_label"] == "Uninformative Sell"
    assert len(rows) == 2


def test_the_pdf_prints_the_apps_recent_columns_and_counts_the_rest():
    acts = [{"name": f"Insider {i}", "title": "Director", "date": "2026-02-01",
             "change_in_millions": 0.001, "transaction_type": "Informative Buy",
             "price_at_transaction": 10.0} for i in range(23)]
    sec = _sec05(_html({"insider_data": {"recent_transactions": {"activities": acts}}}))
    text = _plain(sec)
    assert "Insider Role Date Type Shares Price" in text
    assert "Insider 0 Director 02/01/2026 Informative Buy +1K shares $10.00" in text
    assert "Insider 19" in text and "Insider 20" not in text
    assert "+3 more insider transactions in the last 12 months" in text
    assert "Value" not in text.split("Recent Transactions")[1].split("Top Individual Holders")[0]


# ── #31 key management ───────────────────────────────────────────────────────

def _mgmt(**rows) -> dict:
    return build_context({"key_management": rows})["management"]


def test_a_chipless_holder_shows_pct_over_shares_and_its_value():
    m = _mgmt(top_holders=[{"name": "Fund", "ownership": "12.3M", "ownership_value": "$1.2B",
                            "percent_ownership": None, "percent_owned": 7.2}])
    row = m["top_holders"][0]
    assert row["chip_pct"] is None and row["primary_label"] == "7.20% / 12.3M"
    assert row["value_label"] == "$1.2B"


@pytest.mark.parametrize("percent_ownership,percent_owned,chip,primary", [
    (12.0, 7.2, 12.0, "12.3M"),            # the chip carries the %
    (0.4, 0.4, None, "0.40% / 12.3M"),     # below 1% no chip → the direct figure
    (101.0, 3.0, None, "3.00% / 12.3M"),   # over 100 is a corrupt chip
    (None, 0.0, None, "12.3M"),            # a 0.0 stake is no figure (never "<0.001%")
    (None, -1.0, None, "12.3M"),
    (None, 0.0005, None, "<0.001% / 12.3M"),
    (None, 15.04, None, "15.0% / 12.3M"),
    (None, NAN, None, "12.3M"),
    (NAN, "x", None, "12.3M"),
])
def test_manager_rows(percent_ownership, percent_owned, chip, primary):
    for key in ("top_holders", "officers"):
        row = _mgmt(**{key: [{"name": "N", "ownership": "12.3M", "ownership_value": None,
                              "percent_ownership": percent_ownership,
                              "percent_owned": percent_owned}]})[key][0]
        assert row["chip_pct"] == chip and row["primary_label"] == primary
        assert row["value_label"] == ""


def test_a_missing_share_count_prints_a_dash_and_junk_lists_are_empty():
    assert _mgmt(officers=[{"name": "N", "percent_owned": 1.5}])["officers"][0]["primary_label"] \
        == "1.50% / —"
    m = _mgmt(top_holders="x", officers=[None, "y"])
    assert m["top_holders"] == [] and m["officers"] == []
    assert build_context({"key_management": "junk"})["management"]["officers"] == []


def test_the_pdf_prints_both_lists_as_the_app_and_counts_the_rest():
    officers = [{"name": f"Officer {i}", "title": "VP", "ownership": "1.0M",
                 "ownership_value": "$5M", "percent_owned": 0.43,
                 "percent_ownership": 2.0 if i == 0 else None} for i in range(7)]
    sec = _sec05(_html({"key_management": {"officers": officers, "top_holders": [
        {"name": "Big Fund", "title": "13G filer", "ownership": "12.3M",
         "ownership_value": "$1.2B", "percent_owned": 7.2}]}}))
    text = _plain(sec)
    assert "Big Fund 13G filer 7.20% / 12.3M $1.2B" in text
    assert "Officer 0 2% owner VP 1.0M $5M" in text            # the chip on an officer too
    assert "Officer 1 VP 0.43% / 1.0M $5M" in text
    assert "Officer 5" not in text and "+2 more officers" in text
    assert ">Officers</div>" in sec and "Key Officers" not in sec


# ── #32 capital allocation ───────────────────────────────────────────────────

@pytest.mark.parametrize("m,want", [
    (1234.5, "$1.2B"), (0, "$0"), (0.04, "<$0.1M"), (5, "$5.0M"), (9.96, "$10M"),
    (999.6, "$1.0B"), (12345, "$12B"), (999_600, "$1.0T"), (-250, "-$250M"),
    (None, "—"), (NAN, "—"),
])
def test_soc_money(m, want):
    assert f.soc_money(m) == want


@pytest.mark.parametrize("pct,want", [
    (-0.04, "0.0%"), (0.04, "0.0%"), (3.7, "+3.7%"), (-2.35, "-2.4%"), (0.05, "+0.1%"),
    (-0.05, "-0.1%"), (None, "—"), (NAN, "—"),
])
def test_share_count_change_text(pct, want):
    assert f.share_count_change_text(pct) == want


def _cells(cap) -> dict:
    return {c["label"]: (c["value"], c["color"]) for c in f.capital_allocation_cells(cap)}


def test_capital_cells_measured():
    cells = _cells({"dividend_yield": 0.45, "share_count_change": 3.7,
                    "share_count_change_known": True,
                    "data_points": [{"period": "Q2 2025", "buyback_amount": 50},
                                    {"period": " Q3 2025 ", "buyback_amount": 1234.5}]})
    assert cells == {"Dividend Yield": ("0.45%", f.INK),
                     "Buybacks Q3 2025": ("$1.2B", f.GREEN),
                     "Share Count": ("+3.7% (Diluting)", f.RED)}


@pytest.mark.parametrize("change,want", [
    (-0.04, ("0.0%", f.GREY)), (1.2, ("+1.2%", f.GREY)), (2.0, ("+2.0%", f.GREY)),
    # Graded on the PRINTED tenth (SOC-IOS-5 `roundedShareCountChange`): 2.01 prints "+2.0%",
    # which is not beyond 2%, so no verdict; 2.05 prints "+2.1%" and is.
    (2.01, ("+2.0%", f.GREY)), (2.05, ("+2.1% (Diluting)", f.RED)),
    (-3.1, ("-3.1% (Reducing)", f.GREEN)),
    (None, ("—", f.GREY)),
])
def test_share_count_verdict_beyond_two_percent(change, want):
    cap = {"share_count_change": change, "share_count_change_known": True}
    assert _cells(cap)["Share Count"] == want


@pytest.mark.parametrize("cap,want", [
    ({"dividend_yield": 0.45, "yields_known": False}, "—"),
    ({"dividend_yield": 0.0}, "None"), ({"dividend_yield": -1}, "None"),
    ({"dividend_yield": None}, "—"), ({"dividend_yield": NAN}, "—"),
    ({"dividend_yield": 0.45, "yields_known": None}, "0.45%"),
])
def test_dividend_yield_cell(cap, want):
    assert _cells(cap)["Dividend Yield"][0] == want


@pytest.mark.parametrize("points,label,want", [
    # No quarter at all: "—" (iOS `newestBuybackText`, 2026-12-21), never a measured "$0".
    ([], "Buybacks", ("—", f.INK)),
    ([{"period": "Q1 2026", "cash_flow_reported": False, "buyback_amount": 9}], "Buybacks Q1 2026",
     ("—", f.INK)),
    ([{"period": "Q1 2026", "buyback_amount": 0}], "Buybacks Q1 2026", ("$0", f.INK)),
    ([{"period": "Q1 2026", "buyback_amount": -5}], "Buybacks Q1 2026", ("$0", f.INK)),
    ([{"period": "Q1 2026"}, "junk"], "Buybacks Q1 2026", ("$0", f.INK)),     # junk skipped
    ([{"period": None, "buyback_amount": 3}], "Buybacks", ("$3.0M", f.GREEN)),
])
def test_buyback_cell(points, label, want):
    assert _cells({"data_points": points})[label] == want


@pytest.mark.parametrize("cap,known", [
    ({"share_count_change_known": False, "data_points": [{"shares_outstanding": 1}] * 3}, False),
    ({"share_count_change_known": True}, True),
    # No flag and no points key / null / a non-list: `isShareCountChangeMeasured(nil)` keeps
    # the figure (the deep door serves the stored JSONB as it is).
    ({}, True), ({"share_count_change": -3.1}, True), ({"data_points": None}, True),
    ({"data_points": "x"}, True), ("junk", True), (None, True),
    ({"share_count_change_known": "false", "data_points": []}, False),   # not a bool → points
    ({"data_points": []}, False),                                  # a PRESENT empty list counts
    ({"data_points": [{"shares_outstanding": 1}]}, False),
    ({"data_points": [{"shares_outstanding": 1}, {"shares_outstanding": 0}]}, False),
    ({"data_points": [{"shares_outstanding": 1}, "junk", {"shares_outstanding": NAN}]}, False),
    ({"data_points": [{"shares_outstanding": 1}, {"shares_outstanding": 2}]}, True),
])
def test_share_count_known(cap, known):
    assert f.share_count_known(cap) is known


def test_capital_cells_on_junk():
    assert [c["value"] for c in f.capital_allocation_cells("junk")] == ["—", "—", "—"]


def test_the_pdf_prints_the_apps_three_cells():
    sec = _sec05(_html({"insider_data": {"capital_allocation": {
        "dividend_yield": 0.45, "share_count_change": -0.04, "share_count_change_known": True,
        "data_points": [{"period": "Q3 2025", "buyback_amount": 1234.5, "dividend_amount": 10,
                         "shares_outstanding": 100}]}}}))
    text = _plain(sec)
    assert "Dividend Yield 0.45% Buybacks Q3 2025 $1.2B Share Count 0.0%" in text
    for gone in ("Total Yield", "Share Δ", "-0.0%", "+0.0%"):
        assert gone not in text, gone


# ── #33 short interest ───────────────────────────────────────────────────────

@pytest.mark.parametrize("change,value,color", [
    (8.0, "+8%", f.RED), (-12.6, "-13%", f.GREEN), (-0.4, "0%", f.GREY), (0.4, "0%", f.GREY),
    (0.5, "+1%", f.RED), (-0.5, "-1%", f.GREEN), (2.5, "+3%", f.RED), (0, "0%", f.GREY),
])
def test_the_three_month_change_is_a_whole_percent(change, value, color):
    cell = f.short_interest_view({"change_3m": change})["cells"][0]
    assert cell == {"label": "vs 3mo", "value": value, "color": color}


@pytest.mark.parametrize("pf,color", [(12.0, f.RED), (10.0, f.RED), (5.0, f.ORANGE),
                                      (4.99, f.INK), (0.0, f.INK)])
def test_percent_of_float_colour(pf, color):
    cell = f.short_interest_view({"percent_of_float": pf})["cells"][0]
    assert cell["label"] == "% of Float" and cell["color"] == color


def test_a_missing_figure_drops_its_cell():
    view = f.short_interest_view({"percent_of_float": None, "days_to_cover": NAN,
                                  "change_3m": "x"})
    assert view["cells"] == [] and view["trend"] == [] and view["trend_ok"] is False
    assert f.short_interest_view("junk")["cells"] == []
    view = f.short_interest_view({"days_to_cover": 1.25})
    assert view["cells"] == [{"label": "Days to Cover", "value": "1.2", "color": f.INK}]


def test_the_trend_keeps_a_zero_point_and_drops_undated_ones():
    view = f.short_interest_view({"history": [
        {"settlement_date": "2026-01-15", "shares_short": 0},
        {"settlement_date": "2026-01-31", "shares_short": 1000},
        {"settlement_date": "bad", "shares_short": 5},
        {"settlement_date": "2026-02-14", "shares_short": None},
        {"settlement_date": None, "shares_short": 7}, "junk",
    ]})
    assert view["trend"] == [("2026-01-15", 0.0), ("2026-01-31", 1000.0)]
    assert view["trend_ok"] is True


def test_one_trend_point_is_no_chart_in_the_pdf():
    data = {"hidden_market_signals": {"short_interest": {
        "percent_of_float": 2.0, "days_to_cover": 1.5, "change_3m": -0.4,
        "history": [{"settlement_date": "2026-01-15", "shares_short": 1000}]}}}
    ctx = build_context(data)
    assert ctx["charts"]["short_interest"] == ""
    text = _plain(_sec06(render_html(ctx)))
    assert "% of Float 2.0% Days to Cover 1.5 vs 3mo 0%" in text
    assert "12-month trend data unavailable" in text
    for gone in ("3M Δ", "-0.4%", "-0%"):
        assert gone not in text, gone


def test_a_zero_point_is_drawn_in_the_pdf_trend():
    ctx = build_context({"hidden_market_signals": {"short_interest": {
        "change_3m": 8.0, "history": [{"settlement_date": "2026-01-15", "shares_short": 0},
                                      {"settlement_date": "2026-01-31", "shares_short": 1000}]}}})
    assert "<svg" in ctx["charts"]["short_interest"]
    text = _plain(_sec06(render_html(ctx)))
    assert "vs 3mo +8%" in text and "trend data unavailable" not in text


# ── #35 congress rows ────────────────────────────────────────────────────────

@pytest.mark.parametrize("value,want", [
    (1001, "$1K"), (15000, "$15K"), (15001, "$15K"), (2500, "$2.5K"), (50_000_000, "$50M"),
    (1_000_001, "$1M"), (1e9, "$1B"), (999, "$999"), (0, "$0"),
])
def test_format_dollar_compact(value, want):
    assert f.format_dollar_compact(value) == want


@pytest.mark.parametrize("trade,want", [
    ({"amount_range": "$1,001 - $15,000", "change_in_millions": 0.008}, ("(+) $1K - $15K", f.GREEN)),
    ({"amount_range": "$1,001 - $15,000", "change_in_millions": -0.008}, ("(-) $1K - $15K", f.RED)),
    ({"amount_range": "Over $50,000,000", "change_in_millions": -50}, ("(-) Over $50M", f.RED)),
    ({"amount_range": "$250,001 - $500,000", "change_in_millions": 0}, ("(+) $250K - $500K", f.GREEN)),
    ({"amount_range": "junk", "change_in_millions": 1.5}, ("(+) $1.50M", f.GREEN)),
    ({"amount_range": None, "change_in_millions": -0.2}, ("(-) $200K", f.RED)),
    ({"amount_range": "$1 - $2 - $3", "change_in_millions": 2000}, ("(+) $2.00B", f.GREEN)),
    ({"amount_range": "$inf - $5", "change_in_millions": None, "transaction_type": "Sale"},
     ("—", f.RED)),
    ({"amount_range": "$1,001 - $15,000", "change_in_millions": None,
      "transaction_type": "Sale"}, ("(-) $1K - $15K", f.RED)),
    ({"amount_range": "$1,001 - $15,000", "change_in_millions": NAN,
      "transaction_type": "Purchase"}, ("(+) $1K - $15K", f.GREEN)),
])
def test_congress_range_label(trade, want):
    assert f.congress_range_label(trade) == want


def test_congress_rows_in_the_apps_columns():
    rows = f.congress_trade_rows([
        {"name": "Doe, Jane", "role": "Senator (CA)", "date": "2026-05-12",
         "amount_range": "$1,001 - $15,000", "owner": "Spouse", "transaction_type": "Purchase",
         "change_in_millions": 0.008, "price_at_transaction": 101.25},
        "junk",
        {"name": "Roe", "date": None, "amount_range": "Over $1,000,000",
         "change_in_millions": -1, "price_at_transaction": 0},
    ])
    assert rows[0] == {"name": "Doe, Jane", "role": "Senator (CA)", "date_label": "05/12/2026",
                       "range_label": "(+) $1K - $15K", "range_color": f.GREEN,
                       "owner": "Spouse"}
    assert all("price_label" not in r for r in rows)   # the trade-date close: licence, #55
    assert rows[1]["date_label"] == "—"
    assert rows[1]["range_label"] == "(-) Over $1M" and len(rows) == 2


def test_the_pdf_prints_congress_rows_as_the_app():
    sec = _sec06(_html({"hidden_market_signals": {"congress": {
        "num_buyers": 1, "num_sellers": 2, "net_direction": "sell", "period": "Last 12 Months",
        "trades": [{"name": "Doe, Jane", "role": "Senator (CA)", "date": "2026-05-12",
                    "amount_range": "$1,001 - $15,000", "owner": "Spouse",
                    "transaction_type": "Purchase", "change_in_millions": 0.008,
                    "price_at_transaction": 101.25}]}}}))
    text = _plain(sec)
    # Net is the app's `netDirection.capitalized` (2026-12-21): the WORD is "Sell" in the
    # document's text, not a lower-case "sell" that only CSS capitalised.
    assert "Buyer 1 Sellers 2 Net Sell" in text
    assert "Doe, Jane Senator (CA) · 05/12/2026 (+) $1K - $15K Spouse" in text
    assert "101.25" not in sec                                  # no trade-date close (#55)
    assert f'color:{f.RED}">Sell</div>' in sec                 # Net coloured by direction
    assert f'color:{f.GREEN}">1</div>' in sec                   # buyers green, as the app


def test_a_locked_report_prints_no_congress_row():
    data = {"hidden_market_signals": {"congress_locked": True, "congress": {
        "num_buyers": 1, "trades": [{"name": "SIGNAL Member", "role": "Senator (CA)",
                                     "amount_range": "$250,001 - $500,000",
                                     "change_in_millions": 0.3}]}}}
    ctx = build_context(data)
    assert ctx["hidden"]["congress_rows"] == []
    text = _plain(_sec06(render_html(ctx)))
    for leak in ("SIGNAL Member", "Senator (CA)", "$250K - $500K", "$250,001"):
        assert leak not in text, leak


# ── #36 / #38 Institutions (13F) ─────────────────────────────────────────────

def _smart(*rows, summary=None, tab="Institutions") -> dict:
    block = {"tab": tab, "flow_data": list(rows)}
    if summary is not None:
        block["summary"] = summary
    return block


def test_smart_money_draws_one_net_bar_per_quarter():
    inst = f.institution_flow({"hedge_fund_smart_money": _smart(
        {"month": "Q1\n'26", "buy_volume": 5, "sell_volume": 2, "net_flow": 3.0,
         "has_activity": True},
        {"month": "Q3\n'26", "buy_volume": 21, "sell_volume": 33, "net_flow": -12.0},
        {"month": "Q4\n'26", "buy_volume": 1, "sell_volume": 4},           # net_flow absent
        summary={"total_net_flow": -9.0}),
        "hedge_fund_flow_data": [{"month": "01/2026", "buy_volume": 70, "sell_volume": 1}]})
    assert inst["has_data"] is True
    assert inst["items"] == [{"label": "Q1 '26", "up": 3e6, "down": 0.0, "net": 3.0},
                             {"label": "Q3 '26", "up": 0.0, "down": 12e6, "net": -12.0},
                             {"label": "Q4 '26", "up": 0.0, "down": 3e6, "net": -3.0}]
    assert inst["badge"] == {"label": "-9.00M shares", "color": f.RED}


def test_an_explicit_false_flag_wins_and_falls_to_the_legacy_months():
    inst = f.institution_flow({
        "hedge_fund_smart_money": _smart({"month": "Q1\n'26", "buy_volume": 5, "sell_volume": 0,
                                          "has_activity": False}, summary={"total_net_flow": 5}),
        "hedge_fund_flow_data": [{"month": "01/2026", "buy_volume": 7, "sell_volume": 11},
                                 {"month": "02/2026", "buy_volume": 0, "sell_volume": 0},
                                 "junk", {"month": "x/y/z", "buy_volume": NAN}]})
    assert inst == {"has_data": True, "badge": None, "items": [
        {"label": "01/26", "up": 0.0, "down": 4e6, "net": -4.0},
        {"label": "02/26", "up": 0.0, "down": 0.0, "net": 0.0},
        {"label": "x/y/z", "up": 0.0, "down": 0.0, "net": 0.0}]}


@pytest.mark.parametrize("wsc", [
    None, "junk", {}, {"hedge_fund_smart_money": "x", "hedge_fund_flow_data": "y"},
    {"hedge_fund_flow_data": [{"month": "01/2026", "buy_volume": 0, "sell_volume": 0}]},
    {"hedge_fund_smart_money": _smart({"buy_volume": 0, "sell_volume": 0})},
    {"hedge_fund_flow_data": [{"buy_volume": -3, "sell_volume": NAN}]},
])
def test_no_activity_is_no_data(wsc):
    assert f.institution_flow(wsc) == {"has_data": False, "items": [], "badge": None}


@pytest.mark.parametrize("month,want", [("02/2025", "02/25"), ("2/2025", "2/25"),
                                        ("02/25", "02/25"), ("Q1", "Q1"), (None, "")])
def test_legacy_month_label(month, want):
    assert f.legacy_month_label(month) == want


@pytest.mark.parametrize("block,want", [
    (_smart(summary={"total_net_flow": 12.5}), {"label": "+12.50M shares", "color": f.GREEN}),
    (_smart(summary={"total_net_flow": 0.0}), {"label": "0 shares", "color": f.GREY}),
    (_smart(summary={"total_net_flow": 0.0004}), {"label": "+400 shares", "color": f.GREEN}),
    (_smart(summary={"total_net_flow": 1.5}, tab="Congress"), {"label": "+$1.50M", "color": f.GREEN}),
    (_smart(summary={"total_net_flow": 9, "net_flow_usd_millions": -1500, "usd_estimated": True}),
     {"label": "~-$1.50B", "color": f.RED}),
    (_smart(summary={"total_net_flow": -2, "usd_estimated": True}),
     {"label": "-2.00M shares", "color": f.RED}),                     # "~" only on dollars
    (_smart(summary={"total_net_flow": None}), None),
    (_smart(summary="x"), None), (_smart(), None),
])
def test_smart_money_badge(block, want):
    assert f.smart_money_badge(block) == want


def test_the_pdf_draws_the_net_chart_with_the_apps_title_legend_and_badge():
    ctx = build_context({"wall_street_consensus": {"hedge_fund_smart_money": _smart(
        {"month": "Q3\n'26", "buy_volume": 21, "sell_volume": 33, "net_flow": -12.0,
         "has_activity": True}, summary={"total_net_flow": -12.0})}})
    chart = ctx["charts"]["institution_flow"]
    assert "<svg" in chart and f.RED in chart and "#1E40AF" not in chart
    sec = _sec09(render_html(ctx))
    text = _plain(sec)
    assert ">Institutions</div>" in sec and "Institutional (13F)" not in sec
    assert "Net Buying" in text and "Net Selling" in text
    assert "Net Informative Flow: -12.00M shares" in text
    assert "No recent institutional trading activity." not in text


@pytest.mark.parametrize("wsc", [
    None,
    {"hedge_fund_flow_data": [{"month": "01/2026", "buy_volume": 0, "sell_volume": 0}]},
    {"hedge_fund_smart_money": _smart({"month": "Q1\n'26", "buy_volume": 4, "has_activity": False},
                                      summary={"total_net_flow": 4})},
])
def test_no_institutional_activity_prints_the_apps_sentence(wsc):
    ctx = build_context({"wall_street_consensus": wsc} if wsc is not None else {})
    assert ctx["charts"]["institution_flow"] == ""
    sec = _sec09(render_html(ctx))
    text = _plain(sec)
    assert ">Institutions</div>" in sec
    assert "No recent institutional trading activity." in text
    assert "Net Informative Flow" not in text and "Net Buying" not in text


# ── the real PDF ─────────────────────────────────────────────────────────────

def _weasyprint() -> bool:
    try:
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — native libs missing on this host
        return False


@pytest.mark.skipif(not _weasyprint(), reason="WeasyPrint native libs unavailable on this host")
def test_the_rendered_pdf_carries_the_apps_text():
    fitz = pytest.importorskip("fitz")
    from app.services.pdf_report_service import render_pdf_bytes
    pdf = render_pdf_bytes(_html({
        "insider_data": {"sentiment": "negative", "transactions": _ZERO_TX,
                         "capital_allocation": {"dividend_yield": 0.0, "share_count_change": 3.7,
                                                "share_count_change_known": True}},
        "hidden_market_signals": {"short_interest": {"change_3m": -0.4}},
        "wall_street_consensus": {"hedge_fund_smart_money": _smart(
            {"month": "Q3\n'26", "net_flow": -12.0, "has_activity": True},
            summary={"total_net_flow": -12.0})},
    }))
    doc = fitz.open(stream=pdf, filetype="pdf")
    # Lower-cased: the strip labels are drawn in capitals (CSS), so the PDF holds "VS 3MO".
    text = re.sub(r"\s+", " ", " ".join(page.get_text() for page in doc)).lower()
    for want in ("No open-market insider buys or sells in the last 12 months.",
                 "+3.7% (Diluting)", "vs 3mo", "12-month trend data unavailable",
                 "Net Informative Flow:", "-12.00M shares", "Net Buying", "Dividend Yield None"):
        assert want.lower() in text, want
    for gone in ("No insider-flow data.", "Institutional (13F)", "3M Δ", "-0%"):
        assert gone.lower() not in text, gone


# ── the Swift strings the PDF mirrors (source scan) ──────────────────────────

def _strip_swift_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(re.sub(r"(?<!:)//.*$", "", line) for line in src.splitlines())


def _declaration(src: str, decl: str) -> str:
    """The brace-bounded body of `decl` (e.g. "struct ReportInsiderActivityTable")."""
    start = src.index(decl)
    i = src.index("{", start)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i:j + 1]
    raise AssertionError(f"unbalanced braces after {decl}")


_MIRRORED = [
    ("Views/Molecules/ReportInsiderActivityTable.swift", "struct ReportInsiderActivityTable",
     ['"Insider data couldn\'t be loaded for this report."',
      '"No open-market insider buys or sells in the last 12 months."',
      'buyLabel: "Bought", sellLabel: "Sold"']),
    ("Views/Molecules/ReportConsensusBar.swift", "struct ReportConsensusBar",
     ['"No recent institutional trading activity."',
      'buyLabel: "Net Buying", sellLabel: "Net Selling"']),
    ("Views/Organisms/ReportHiddenMarketSignalsSection.swift",
     "struct ReportHiddenMarketSignalsSection",
     ['"12-month trend data unavailable"', 'label: "vs 3mo"', 'rounded == 0 ? "0%"']),
    ("Views/Organisms/ReportInsiderSection.swift", "struct ReportInsiderSection",
     ['label: "Dividend Yield"', 'label: "Share Count"']),
]


def _mirrors(body: str, literals: list[str]) -> bool:
    """The guard: every literal the PDF mirrors is still in the declaration's body."""
    return all(lit in body for lit in literals)


@pytest.mark.parametrize("path,decl,literals", _MIRRORED)
def test_the_app_still_says_what_the_pdf_mirrors(path, decl, literals):
    src = _strip_swift_comments((_IOS / path).read_text(encoding="utf-8"))
    body = _declaration(src, decl)
    for lit in literals:
        assert lit in body, f"{path}: {lit} moved — update pdf_signals_format / report.html too"
    # Mutation check, in memory: the SAME guard run on a body whose first literal changed
    # must fail, so the guard is not vacuous.
    mutated = body.replace(literals[0], literals[0][:-2] + "X" + literals[0][-1], 1)
    assert mutated != body
    assert not _mirrors(mutated, literals)
    assert _mirrors(body, literals)


def test_the_comment_stripper_does_not_eat_urls_or_keep_prose():
    assert _strip_swift_comments('let a = "x" // "No recent institutional"') == 'let a = "x" '
    assert "No recent" not in _strip_swift_comments('/* "No recent" */ let b = 1')
    assert math.isnan(NAN)


# ── review round 2 (2026-12-21) ──────────────────────────────────────────────

def test_a_neutral_badge_is_the_apps_amber_not_grey():
    """`InsiderSentiment.neutral.color` = `AppColors.neutral` = `caution` (#9A6100 light)."""
    sec = _sec05(_html({"insider_data": {
        "sentiment": "neutral", "transactions": [{"type": "Buys", "count": 1, "shares": "1K",
                                                  "value": "$1M"}],
    }}))
    badge = sec.split("Insider Activity")[1].split("</div>")[0]
    assert "Neutral" in badge and f"color:{f.CAUTION}" in badge and f.GREY not in badge


_SHARE_KNOWN_MATRIX = [
    None, "junk", {}, {"share_count_change": -3.1}, {"data_points": None},
    {"data_points": "x"}, {"data_points": []}, {"data_points": [{"shares_outstanding": 5}]},
    {"data_points": [{"shares_outstanding": 5}, {"shares_outstanding": 6}]},
    {"data_points": [{"shares_outstanding": 5}, None, {"shares_outstanding": "7"}]},
    {"data_points": [{"shares_outstanding": NAN}, {"shares_outstanding": -1}]},
    {"share_count_change_known": False}, {"share_count_change_known": True, "data_points": []},
    {"share_count_change_known": None, "data_points": [{}]},
    {"share_count_change_known": 1, "data_points": [{"shares_outstanding": 1}] * 2},
]


@pytest.mark.parametrize("cap", _SHARE_KNOWN_MATRIX)
def test_one_share_count_rule_across_the_pdf(cap):
    """The strip's rule and `pdf_report_service._share_count_change_known` (finding #75's)
    never disagree: the PDF has ONE measured-or-not rule."""
    from app.services.pdf_report_service import _share_count_change_known
    assert f.share_count_known(cap) is _share_count_change_known(cap)


def test_a_stored_pre_flag_report_without_points_prints_its_figure():
    """The deep door serves the stored JSONB as it is: no `data_points` key decodes as nil and
    `isShareCountChangeMeasured(nil)` keeps the figure, so the app prints "-3.1% (Reducing)"."""
    sec = _sec05(_html({"insider_data": {"capital_allocation": {
        "dividend_yield": 0.5, "share_count_change": -3.1}}}))
    text = _plain(sec)
    assert "Share Count -3.1% (Reducing)" in text
    assert "Share Count —" not in text


def test_a_present_empty_points_list_is_unmeasured_in_the_rendered_pdf():
    sec = _sec05(_html({"insider_data": {"capital_allocation": {
        "dividend_yield": 0.5, "share_count_change": 0.0, "data_points": []}}}))
    assert "Share Count —" in _plain(sec)


@pytest.mark.parametrize("share_known,want", [
    (False, "—"), (True, "-3.1% (Reducing)"),
    ("no", "-3.1% (Reducing)"), (None, "-3.1% (Reducing)"),        # not a bool → the rule
])
def test_the_callers_share_count_verdict_wins(share_known, want):
    cells = f.capital_allocation_cells({"share_count_change": -3.1}, share_known=share_known)
    assert cells[2] == {"label": "Share Count", "value": want,
                        "color": f.GREY if want == "—" else f.GREEN}


def test_build_context_passes_the_one_rule_into_the_strip(monkeypatch):
    """Mutation-proof wiring: flip `_share_count_change_known` and the strip follows it."""
    from app.services import pdf_report_service as svc
    data = {"insider_data": {"capital_allocation": {"share_count_change": -3.1}}}
    monkeypatch.setattr(svc, "_share_count_change_known", lambda ca: False)
    cells = build_context(data)["insider"]["ca_cells"]
    assert cells[2]["value"] == "—"


def test_an_estimated_close_never_prints_in_recent_rows():
    acts = [
        {"name": "Est Close", "title": "CFO", "date": "2026-02-01", "change_in_millions": -0.01,
         "transaction_type": "Informative Sell", "price_at_transaction": 412.37,
         "price_estimated": True},
        {"name": "Filed Price", "title": "CEO", "date": "2026-02-02", "change_in_millions": 0.002,
         "transaction_type": "Informative Buy", "price_at_transaction": 99.5},
    ]
    sec = _sec05(_html({"insider_data": {"recent_transactions": {"activities": acts}}}))
    text = _plain(sec)
    assert "412.37" not in sec and "~$" not in sec
    assert "Est Close CFO 02/01/2026 Informative Sell -10K shares —" in text
    assert "Filed Price CEO 02/02/2026 Informative Buy +2K shares $99.50" in text


def test_no_congress_row_prints_a_trade_date_close():
    trades = [{"name": f"Member {i}", "role": "Rep.", "date": "2026-05-12",
               "amount_range": "$1,001 - $15,000", "owner": "" if i else "Self",
               "transaction_type": "Sale", "change_in_millions": -0.008,
               "price_at_transaction": 777.77 + i} for i in range(3)]
    sec = _sec06(_html({"hidden_market_signals": {"congress": {
        "num_buyers": 0, "num_sellers": 3, "net_direction": "sell", "trades": trades}}}))
    assert "777.7" not in sec and "778.7" not in sec
    text = _plain(sec)
    assert "Member 0 Rep. · 05/12/2026 (-) $1K - $15K Self" in text
    assert "Member 1 Rep. · 05/12/2026 (-) $1K - $15K Member 2" in text   # no empty owner line
