"""The small gaps left between files by the 2026-12-20 ticker-report fixes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import os

import pytest

from app.api.v1.endpoints import ticker_report as tr
from app.services.agents import narrative_prompts as np_
from app.services.agents.persona_config import get_persona_config
from app.services.agents import ticker_report_data_collector as col
from app.services.ticker_report_cache import (
    COLLECTED_AT_KEY, GROUNDING_FREE_KEY, current_close_cycle_start, report_is_grounding_free,
)


def _pts(*rows):
    return [{"period": p, "value": v} for p, v in rows]


@pytest.mark.parametrize("label", ["Return on Equity (ROE)", "ROE (2x industry avg 10%)", "Return on Equity"])
def test_roe_path_is_not_told_when_the_newest_year_is_withheld(label):
    hist = _pts(("2021", 30.0), ("2022", 45.0), ("2023", 60.0), ("2024", None))
    m = {"label": label, "history_unit": "percent", "annual_history": hist}
    assert np_._metric_trajectory_line(m, "industry") is None
    # Newest-first storage is the same answer; an older hole keeps the path.
    assert np_._metric_trajectory_line({**m, "annual_history": hist[::-1]}, "industry") is None
    older = _pts(("2021", None), ("2022", 45.0), ("2023", 50.0), ("2024", 60.0))
    assert "45%→60%" in np_._metric_trajectory_line({**m, "annual_history": older}, "industry")


def test_other_rows_and_bad_rows_keep_their_behaviour():
    hist = _pts(("2022", 20.0), ("2023", 22.0), ("2024", None)) + [None, "x"]
    m = {"label": "Net Margin", "history_unit": "percent", "annual_history": hist}
    assert "20%→22%" in np_._metric_trajectory_line(m, "industry")
    for empty in (None, [], [None]):
        assert np_._metric_trajectory_line({"label": "ROE", "annual_history": empty}, "x") is None


@pytest.mark.parametrize("net,want", [
    (-12.24, "net selling of 12.2M shares"), (1234.56, "net buying of 1,234.6M shares"),
    (0.04, "no institutional flow data"), (-0.0, "no institutional flow data"),
    (float("nan"), "no institutional flow data"), (None, "no institutional flow data"),
    ("x", "no institutional flow data"),
])
def test_institutions_line_has_a_word_and_no_sign(net, want):
    # `is_positive` disagreeing with the figure must not flip the word.
    line = np_._institutions_line_for({"hedge_fund_smart_money": {"summary": {
        "total_net_flow": net, "is_positive": True, "period_description": "Last 12 Months"}}})
    assert want in line and "-" not in line.split(":", 1)[1]


def test_one_malformed_estimate_row_does_not_cost_the_forecast():
    rows = [{"date": f"{y}-12-31", "revenueAvg": 1.0} for y in range(2025, 2032)]
    from datetime import date
    clean = col._select_visible_forecast_window(rows, today=date(2026, 12, 20))
    dirty = col._select_visible_forecast_window([None, "x", *rows, 7], today=date(2026, 12, 20))
    assert dirty == clean and len(clean[0]) == 4
    assert col._select_visible_forecast_window([None, "x"]) == ([], None)


class _Query:
    def __init__(self, rows):
        self.rows = rows

    def __getattr__(self, _name):
        return lambda *a, **k: self

    def execute(self):
        return SimpleNamespace(data=self.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("offset,served", [(-60, False), (60, True), (None, True)])
async def test_legacy_free_path_refuses_a_report_collected_before_the_boundary(monkeypatch, offset, served):
    """Finished at 18:00:40 on data collected at 17:59: `completed_at` alone calls it fresh."""
    report = {GROUNDING_FREE_KEY: True, "symbol": "TEST"}
    if offset is not None:
        report[COLLECTED_AT_KEY] = (current_close_cycle_start() + timedelta(seconds=offset)).isoformat()
    assert report_is_grounding_free(report)
    row = {"ticker_report_data": report, "completed_at": datetime.now(timezone.utc).isoformat()}
    monkeypatch.setattr(tr, "get_supabase", lambda: _Query([row]))
    got = await tr._check_legacy_report_cache("TEST", "warren_buffett")
    assert (got is not None) is served


def test_pdf_percent_never_prints_a_negative_zero():
    import jinja2
    src = open("app/templates/pdf/report.html", encoding="utf-8").read()
    line = next(l for l in src.splitlines() if l.startswith("{% macro pct("))
    t = jinja2.Environment().from_string(line + "{{ pct(a) }}|{{ pct(a, false) }}")
    assert t.render(a=-0.04) == "+0.0%|0.0%"
    assert t.render(a=-0.06) == "-0.1%|-0.1%"
    assert t.render(a=None) == "—|—"


# ── The last gaps the second check found ─────────────────────────────────────────────

_KM_OUT = SimpleNamespace(ticker="X", shares_outstanding=1e9)


def _filing(name, shares, pct, day="2026-02-14"):
    return {"typeOfReportingPerson": "IN", "nameOfReportingPerson": name, "cik": "0001652044",
            "amountBeneficiallyOwned": shares, "percentOfClass": pct, "filingDate": day}


@pytest.mark.parametrize("name,kept", [
    ("Lawrence Page", True), ("Larry Page", True), ("PAGE LARRY", True), ("Lawrence E. Page", True),
    ("Page 2 of 7", False), ("page", False), ("Page No", False), ("(Page)", False), ("Holder 2", False),
])
def test_a_holder_named_page_is_a_person(name, kept):
    from datetime import date
    got = col._beneficial_filings([_filing(name, 60e6, 6.0)], 1e9, date(2026, 12, 20), "GOOGL")
    assert bool(got) is kept


@pytest.mark.parametrize("filer,roster,same", [
    ("J.R. Simplot", "SIMPLOT J R", True), ("J. R. Simplot", "Simplot J.R.", True),
    ("J.R. Simplot Jr.", "SIMPLOT J R JR", True),
    ("J.R. Simplot", "SIMPLOT K", False), ("J.R. Simplot Jr.", "SIMPLOT K L JR", False),
    ("J.R. Simplot", "SIMPLOT J R JR", False),
])
def test_initials_identify_the_same_person_on_both_sides(filer, roster, same):
    """The key with initials was built for the filing only, so one man was listed twice."""
    from datetime import date
    filings = col._beneficial_filings([_filing(filer, 60e6, 6.0)], 1e9, date(2026, 12, 20), "MU")
    assert bool(col._match_filers([col._holder_key(roster)], filings)) is same


def _joby():
    """Down 28.1% over a window whose report the shares answered with a rise."""
    return {"direction": "down", "change_pct": -28.1, "window_label": "Since Nov 4",
            "_earnings": {"date": "2026-11-04", "reported": True, "position": "inside_window",
                          "reaction_pct": 9.3, "move_since_pct": -20.0}}


_HONEST = [
    "Quarterly results topped estimates by 12%, yet a share sale sent shares down 28.1%.",
    "Results beat estimates and a share sale dragged the stock down 28.1%.",
    "Joby fell 28.1% since Nov 4, driven by a $500 million stock offering priced days following the Q3 earnings beat.",
    "The fall was triggered by a share sale that overshadowed the earnings beat.",
    "Revenue and EPS results beat, however a short seller report triggered the fall.",
    "Nothing in the results caused the 28.1% drop.",
    "Neither the results nor the market caused the 28.1% drop.",
    "The fall is puzzling because quarterly results topped estimates.",
    "The 28.1% drop stems from a share sale announced one month following results that beat estimates.",
    "Investors punished the stock for dilution, ignoring results that beat by 12%.",
    "The main cause of the 28.1% drop is dilution from a share sale announced alongside quarterly results.",
]
_FALSE_BLAME = [
    "Joby fell 28.1%, driven by the quarterly results.",
    "The stock dropped 28.1% because of weak earnings.",
    "The drop was due to disappointment with the quarterly results.",
    "Quarterly results sent the stock down 28.1%.",
    "The 28.1% drop stems from the Nov 4 earnings report.",
    "Investors punished its Nov 4 results.",
]


@pytest.mark.parametrize("text", _HONEST)
def test_an_insight_that_names_another_cause_is_kept(text):
    assert np_._pa_report_not_cause(_joby()) == "opposite"
    assert not np_._pa_blames_results(text, _joby())


@pytest.mark.parametrize("text", _FALSE_BLAME)
def test_results_blamed_for_a_fall_they_did_not_cause_are_caught(text):
    assert np_._pa_blames_results(text, _joby())


def test_only_one_leading_label_is_removed():
    f = np_._post_process
    assert f("Price Action: The cause is clear: a recall hit sales") == "The cause is clear: a recall hit sales"
    assert f("Price Action: 28% drop since Nov 4") == "28% drop since Nov 4"


def test_an_unread_macro_backdrop_is_no_low_risk():
    from app.services.research_service import ResearchService
    from app.utils.macro_threat import MACRO_UNAVAILABLE_PREFIX
    risk = ResearchService._extract_risk
    unread = {"overall_threat_level": "low", "risk_factors": [],
              "headline": MACRO_UNAVAILABLE_PREFIX + " for this report"}
    assert risk(None, {"macro_data": unread})["overall_risk"] is None
    assert risk(None, {"macro_data": {"overall_threat_level": "low", "headline": "Benign"}})["overall_risk"] == "Low"
    assert risk(None, {"macro_data": None, "critical_factors": None})["overall_risk"] == "Low"


# ── Buybacks: the two-year share count and the last year are two facts (ENPH) ────────

def _capital_line(scc, amounts, half_years=0, **last):
    points = [{"period": f"Q{i}", "buyback_amount": a, "cash_flow_reported": True}
              for i, a in enumerate(amounts)]
    for p in points[:half_years]:
        p["covers_six_months"] = True
    if points:
        points[-1].update(last)
    prompt = np_._key_management_insight_prompt(get_persona_config("warren_buffett"), "EV", {
        "key_management": {}, "insider_data": {"capital_allocation": {
            "dividend_yield": 0.0, "share_count_change": scc, "share_count_change_known": True,
            "data_points": points}}})
    return prompt.split("TOPIC 3 (CAPITAL ALLOCATION):")[1].split("EVIDENCE:")[0]


def test_a_paused_buyback_is_never_returning_capital_now():
    enph = [390.0, 199.67, 99.96, 29.99, 0.0, 0.0, 0.0, 0.0]
    line = _capital_line(-2.7, enph)
    assert "bought back NO stock in the last four quarters" in line and "RETURNING capital" not in line
    # One quiet quarter is no pause, and an unread quarter proves nothing.
    assert "RETURNING capital" in _capital_line(-2.7, [390.0, 199.0, 99.0, 30.0, 0.0])
    assert "RETURNING capital" in _capital_line(-2.7, enph, cash_flow_reported=False)
    assert "RETURNING capital" in _capital_line(-2.7, [0.0, 0.0])


def test_a_half_year_filers_last_year_is_two_reports():
    def line(amounts, scc=-2.7):
        return _capital_line(scc, amounts, half_years=len(amounts))

    paused = line([900.0, 800.0, 700.0, 800.0, 0.0, 0.0])
    assert "fewer shares than a few years ago" in paused and "bought back NO stock" in paused
    assert "RETURNING capital" in line([0.0, 0.0, 0.0, 800.0])
    assert "RETURNING capital" in line([0.0])                # half a year proves nothing
    assert "bought back no stock in the last four quarters" in line([500.0, 0.0, 0.0], 4.0)
    # went quarterly: the half before three quarters completes the year
    assert "RETURNING capital" in _capital_line(-2.7, [0.0, 5.0, 0.0, 0.0, 0.0], half_years=2)
    assert "bought back NO stock" in _capital_line(-2.7, [5.0, 0.0, 0.0, 0.0, 0.0], half_years=2)


def test_a_diluter_is_judged_on_its_last_year_not_one_quarter():
    assert "even though it buys back some stock" in _capital_line(4.0, [50.0, 50.0, 50.0, 0.0])
    assert "bought back no stock in the last four quarters" in _capital_line(4.0, [0.0] * 4)
    for unknown in ([], [0.0], [None] * 4, [float("nan")] * 4):
        line = _capital_line(4.0, unknown)
        assert "NET-DILUTING" in line and "stock in the last" not in line and "buys back" not in line


def test_the_buyback_tile_names_its_quarter():
    root = "../frontend/ios/ios/"
    model = open(root + "Models/TickerReportModels.swift", encoding="utf-8").read()
    view = open(root + "Views/Organisms/ReportInsiderSection.swift", encoding="utf-8").read()
    assert 'return "Buybacks \\(period)"' in model
    assert "label: ca.newestBuybackLabel," in view and 'label: "Buybacks"' not in view
    strip = open(root + "Views/Molecules/ReportMetricsStrip.swift", encoding="utf-8").read()
    label = strip.split("Text(metric.label)")[1].split("#Preview")[0]
    assert ".lineLimit(1)" in label and ".minimumScaleFactor(" in label


@pytest.mark.parametrize("raw, want", [
    ("MAGNETAR FINANCIAL LLC", "Magnetar Financial LLC"),
    ("SILVER LAKE GROUP, L.L.C.", "Silver Lake Group, L.L.C."),
    ("Silver Lake Partners IV, L.P.", "Silver Lake Partners IV, L.P."),
    ("ROBERTSON DONALD F. JR", "Donald F. Robertson Jr."),
    ("GATES WILLIAM H III", "William H. Gates III"),
    ("Gates III, William H", "William H. Gates III"),
    ("Robertson Jr", "Robertson Jr."),
    ("JR", "Jr"),
    ("ELLISON LAWRENCE JOSEPH", "Lawrence Joseph Ellison"),
    ("Sicilia Michael D", "Michael D. Sicilia"),
    ("VENTURO BRIAN M", "Brian M. Venturo"),
    ("", "Insider"), (None, "Insider"), (" , ", "Insider"),
])
def test_an_entity_keeps_its_order_and_a_suffix_goes_last(raw, want):
    from app.services._insider_common import _display_name
    assert _display_name(raw) == want


def test_the_transaction_list_names_an_entity_as_filed():
    from app.services.holders_service import HoldersService
    tx = {"reportingName": "MAGNETAR FINANCIAL LLC", "transactionType": "S-Sale",
          "securityName": "Class A Common Stock", "securitiesTransacted": 6000, "price": 138.5,
          "transactionDate": "2026-12-01", "filingDate": "2026-12-03", "typeOfOwner": "10 percent owner"}
    svc = HoldersService.__new__(HoldersService)
    build = next(getattr(svc, n) for n in dir(svc)
                 if "insider_activit" in n.lower() and callable(getattr(svc, n)))
    rows = build([tx], [])
    assert [r.name for r in rows] == ["Magnetar Financial LLC"]


def test_the_moat_radar_never_widens_the_report():
    """Its 340pt canvas is wider than the card on a 390/402pt phone; without `minWidth: 0` the
    frame takes the canvas's width and the header and every card shift while the module is open."""
    import re
    root = os.path.join(os.path.dirname(__file__), "../../frontend/ios/ios/")
    src = open(root + "Views/Organisms/ReportMoatCompetitionSection.swift", encoding="utf-8").read()
    src = re.sub(r"//[^\n]*", "", src)
    call = src.split("ReportMoatRadarChart(dimensions: data.dimensions)")[1]
    assert re.match(r"\s*\.frame\(minWidth: 0, maxWidth: \.infinity\)", call)
