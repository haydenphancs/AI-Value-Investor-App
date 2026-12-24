"""Report scores, card labels and the gross-margin glitch (2026-12-20).

* Growth card: a shrinking loss is never "Surging Earnings"; Health card: a grey-zone Altman Z is
  never "Rock-Solid Balance Sheet".
* Style score: ROE on negative equity is no signal; a forecast of shrinking earnings is a reading.
* A just-reported quarter whose gross margin is a vendor glitch (ORCL 99.19%) is withheld from
  Profit Power and from the Profitability card's TTM figure, never replaced.
* The Profitability 24h row drops on report day.
* `get_company_profiles_batch(failed=…)` names what it left out.
Hermetic: fakes only.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

from app.integrations.fmp import FMPClient, FMPNotEntitledException, FMPRateLimitException
from app.schemas.profit_power import ProfitPowerDataPointSchema, ProfitPowerResponse
from app.services import _earnings_common, health_check_service
from app.services import profit_power_service as pp
from app.services import profitability_snapshot_service as ps
from app.services import valuation_snapshot_service as vss
from app.services.agents.card_verdict import generate_card_verdict, growth_rows_at_a_loss
from app.services.agents.persona_scoring import STYLE_FIT_CAP, style_fit_adjustment
from app.services.health_snapshot_service import _zscore_rating
from app.utils.margins import (
    newest_gross_margin_is_suspect,
    newest_gross_margin_was_withheld,
    suspect_newest_gross_margin_date,
)
from tests._pinned_clock import pin_clock
from tests.test_snapshot_cards_2026_10_07_profitability_health import _m, _pp, _prof

NAN, INF = float("nan"), float("inf")

# ── Growth: a loss getting smaller ───────────────────────────────────────────

ALL_LOSS = frozenset({"eps_growth", "fcf_growth", "operating_income_growth"})


def _growth(key, score, value=None, negative=None, title="Growth"):
    return generate_card_verdict(
        title, 4, "industry", [(key, score)],
        row_values=None if value is None else {key: value}, negative_level_metrics=negative)


@pytest.mark.parametrize("key, value, usual, narrowing", [
    ("eps_growth", 42.5, "Surging Earnings", "Losses Narrowing"),            # PLUG FY2025
    ("eps_growth", 6.0, "Earnings Lead Peers", "Losses Narrowing"),
    ("fcf_growth", 37.8, "Cash Flow Surging", "Cash Burn Easing"),
    ("operating_income_growth", 66.4, "Rising Operating Profit", "Operating Loss Narrowing"),
])
def test_a_rise_on_a_loss_is_a_loss_narrowing(key, value, usual, narrowing):
    assert _growth(key, 5, value) == (usual, "positive"), "no signal: today's phrase"
    assert _growth(key, 5, value, frozenset()) == (usual, "positive")
    assert _growth(key, 5, value, ALL_LOSS - {key}) == (usual, "positive")
    assert _growth(key, 5, value, ALL_LOSS) == (narrowing, "positive")


@pytest.mark.parametrize("value", [None, 0.0, -2.0])
def test_a_loss_that_did_not_shrink_only_leads_its_peers(value):
    """EPS -1.00 to -1.02 against peers at -30% scores 4: nothing narrowed."""
    assert _growth("eps_growth", 4, value, ALL_LOSS)[0] == "Earnings Lead Peers"


def test_the_loss_signal_never_touches_a_weak_phrase_or_revenue():
    assert _growth("eps_growth", 1, -20.0, ALL_LOSS) == ("Falling Earnings", "negative")
    assert _growth("revenue_growth", 5, 40.0, {"revenue_growth"}) == ("Rapid Sales Growth", "positive")


def _row(key, label="FY2025"):
    return NS(metric_key=key, period_label=label)


_ROWS = [_row("eps_growth"), _row("fcf_growth"), _row("operating_income_growth"), _row("revenue_growth")]


def _inc(year, eps=1.0, op=1.0, **kw):
    return {"fiscalYear": str(year), "date": f"{year}-12-31", "epsDiluted": eps, "operatingIncome": op, **kw}


def _cf(year, fcf):
    return {"fiscalYear": str(year), "date": f"{year}-12-31", "freeCashFlow": fcf}


def test_the_level_is_read_from_the_year_the_card_shows():
    income = [_inc(2026, eps=0.4, op=5.0), _inc(2025, eps=-1.41, op=-2e8), _inc(2024, eps=-2.45, op=-3e8)]
    assert growth_rows_at_a_loss(_ROWS, income, [_cf(2025, -6.61e8)]) == ALL_LOSS
    later = [_row("eps_growth", "FY2026"), _row("operating_income_growth", "FY2026")]
    assert growth_rows_at_a_loss(later, income, []) == frozenset()
    unmatched = [_row("eps_growth", "FY2027")]
    assert growth_rows_at_a_loss(unmatched, [_inc(2025, eps=-9)], []) == frozenset(), "no guess"


@pytest.mark.parametrize("bad", [
    None, "x", {}, [], [None, "row", 5], [{}], [{"fiscalYear": "2025"}],
    [_inc(2025, eps=None, op="n/a")], [_inc(2025, eps=NAN, op=-INF)], [_inc(2025, eps=True, op=True)],
    [_inc(2025, eps=0, op=0.0)], [{"date": 20251231, "epsDiluted": -1}], [{"date": ["x"], "epsDiluted": -1}],
])
def test_malformed_statements_leave_the_usual_phrase(bad):
    assert growth_rows_at_a_loss(_ROWS, bad, bad) == frozenset()


def test_malformed_rows_and_labels_are_skipped_and_one_bad_row_is_not_contagious():
    income = [None, "junk", {"date": 5}, _inc(2025, eps=-1.0, op=3.0)]
    metrics = [None, NS(), _row("eps_growth", None), _row("eps_growth", ""), _row("eps_growth", " fy2025 ")]
    assert growth_rows_at_a_loss(metrics, income, None) == {"eps_growth"}
    assert growth_rows_at_a_loss(None, income, None) == frozenset()


def test_a_restated_year_reads_the_restatement_and_zero_filled_fcf_is_no_level():
    # 2026-12-21: a restatement keeps its period end, and FMP lists it first for that date
    # (`period_labels.preferred_annual_row`, the row the Growth chart keeps).
    original = _inc(2025, eps=-1.0)
    assert growth_rows_at_a_loss(_ROWS, [_inc(2025, eps=0.5), original], [_cf(2025, 0)]) == frozenset()


def test_a_fiscal_year_end_stub_never_stands_for_the_year():
    # 2026-12-21: two FY2025 rows six months apart are a June year and a six-month
    # transition period (no full year ends 184 days after another one): the year's level
    # is the full year's, the row the Growth chart draws for 2025 (was the latest-dated).
    june = {**_inc(2025, eps=-1.0), "date": "2025-06-30"}
    stub = _inc(2025, eps=0.5)
    assert growth_rows_at_a_loss(_ROWS, [june, stub], []) == {"eps_growth"}
    assert growth_rows_at_a_loss(_ROWS, [stub, june], []) == {"eps_growth"}


# ── Health: the grey zone ────────────────────────────────────────────────────

@pytest.mark.parametrize("z, rock_solid", [(2.51, False), (2.68, False), (2.77, False), (3.0, False), (3.01, True)])
def test_only_a_safe_altman_z_is_rock_solid(z, rock_solid):
    label, _ = generate_card_verdict("Health", 4, "industry", [("altman_z", _zscore_rating(z))])
    assert ("Rock-Solid" in label) is rock_solid
    assert _zscore_rating(z) == (5 if rock_solid else 4), "the score itself does not move"


@pytest.mark.parametrize("scores, expected", [
    # DELL 2026-12-18 and INTC 2026-12-18, both 2 stars
    ([("altman_z", 4), ("debt_to_equity", 1), ("current_ratio", 1)], ("Heavy Debt Load", "negative")),
    ([("altman_z", 4), ("current_ratio", 2), ("debt_to_equity", 3)], ("Tight Liquidity", "negative")),
    ([("altman_z", 4), ("interest_coverage", 4), ("debt_to_equity", 1)],
     ("Easily Covers Interest, Heavy Debt Load", "neutral")),
    ([("altman_z", 4)], ("In Line With Industry", "neutral")),
    ([("altman_z", 5), ("debt_to_equity", 1)], ("Rock-Solid Balance Sheet, Heavy Debt Load", "neutral")),
])
def test_a_grey_zone_z_is_not_a_strength(scores, expected):
    assert generate_card_verdict("Health", 2, "industry", scores) == expected


# ── Style score: negative equity ─────────────────────────────────────────────

@pytest.mark.parametrize("roe", [-1077.2, -216.0, 303.0, 1e12, None])
def test_roe_on_negative_equity_is_no_signal_for_any_style(roe):
    base = {"debt_equity": -82.67, "moat_score": 7, "mos_pct": 10.0, "pe_ratio": 20.0}
    for persona in ("warren_buffett", "bill_ackman", "peter_lynch", "cathie_wood", "michael_burry"):
        assert style_fit_adjustment(persona, {**base, "roe": roe}) == style_fit_adjustment(persona, base)


def test_a_moat_alone_never_pays_a_negative_equity_company_the_full_bonus():
    moat = {"debt_equity": -20.0, "roe": -216.0, "moat_score": 8}
    assert style_fit_adjustment("warren_buffett", moat) == 0.0
    assert style_fit_adjustment("warren_buffett", {**moat, "mos_pct": 0.0}) == 0.0   # +1 and -1
    # positive equity keeps its one-signal nudge (pinned in test_cards_become_score)
    assert style_fit_adjustment("warren_buffett", {"roe": 20}) == 5.0
    assert style_fit_adjustment("warren_buffett", {"moat_score": 8}) == STYLE_FIT_CAP


def test_the_collector_can_say_negative_equity_when_there_is_no_debt_ratio():
    signals = {"roe": 303.0, "moat_score": 8, "equity_negative": True}
    assert style_fit_adjustment("warren_buffett", signals) == 0.0
    for other in (False, None, "yes", 1):
        assert style_fit_adjustment("warren_buffett", {**signals, "equity_negative": other}) == 7.5


@pytest.mark.parametrize("de", [0.0, 0.4, NAN, None, "n/a"])
def test_roe_still_counts_when_equity_is_not_known_to_be_negative(de):
    low = style_fit_adjustment("warren_buffett", {"debt_equity": de, "roe": 5.0, "moat_score": 8})
    high = style_fit_adjustment("warren_buffett", {"debt_equity": de, "roe": 25.0, "moat_score": 8})
    assert high > low


# ── Style score: the PEG denominator ─────────────────────────────────────────

def _lynch(**kw):
    return style_fit_adjustment("peter_lynch", {
        "pe_ratio": 6.0, "revenue_cagr": -6.0, "revenue_growth": 60.0, "debt_equity": 0.2, **kw})


@pytest.mark.parametrize("eps_cagr", [-25.0, -0.5, 0.0, -1e9])
def test_a_shrinking_forecast_is_not_replaced_by_last_years_growth(eps_cagr):
    assert _lynch(eps_cagr=eps_cagr) == -1.0
    assert _lynch(eps_cagr=eps_cagr) < _lynch(eps_cagr=25.0)


def test_only_an_unmeasured_forecast_falls_back():
    assert _lynch(eps_cagr=None, revenue_cagr=None) == _lynch(eps_cagr=NAN, revenue_cagr=INF) > 5
    assert _lynch(eps_cagr=None) == -1.0, "the revenue forecast is measured, and negative"
    assert style_fit_adjustment("peter_lynch", {"pe_ratio": 6.0}) == 0.0


# ── The gross-margin glitch: the rule ────────────────────────────────────────

ORCL_G = [67.3, 66.5, 64.6, 65.2, 60.0, 99.19]
ORCL_O = [28.7, 29.5, 31.8, 32.0, 34.8, 33.6]


def test_both_oracle_quarters_are_caught():
    assert newest_gross_margin_is_suspect(ORCL_G, ORCL_O) is True
    assert newest_gross_margin_is_suspect([67.3, 66.5, 64.6, 65.2, 98.96], ORCL_O[:5]) is True


@pytest.mark.parametrize("gross, operating, why", [
    (ORCL_G[:-1] + [60.0], ORCL_O, "corrected"),
    (ORCL_G[:-1] + [94.9], ORCL_O, "below 95%"),
    ([75, 75, 75, 75, 95.0], [30] * 5, "exactly 20 points is not more than 20"),
    ([97, 98, 97, 96, 99], [30] * 5, "a real 97% software margin"),
    (ORCL_G[:-1] + [99.19], ORCL_O[:-1] + [60.0], "the business changed: operating moved"),
    (ORCL_G[:-1] + [99.19], ORCL_O[:-1] + [26.9], "exactly 5 points is a move"),
    ([99.19, 60, 61, 60, 61], [30] * 5, "an OLD quarter is never judged"),
    ([60, 60, 1.0], [30] * 3, "a fall, and too few quarters"),
    ([None, None, 60, 60, 99], [30] * 5, "two of four prior quarters"),
    ([60, 60, 60, 60, 99], [None, None, 30, 30, 30], "two prior operating margins"),
    ([60, 60, 60, 60, None], [30] * 5, "no newest gross"),
    ([60, 60, 60, 60, 99], [30, 30, 30, 30, None], "no newest operating"),
    ([60, 60, 60, 60, NAN], [30] * 5, "nan"),
    ([60, 60, 60, 60, INF], [30] * 5, "inf"),
    ([60, 60, 60, 99], [30] * 5, "length mismatch"),
    ([], [], "empty"), ([99], [30], "single"),
])
def test_the_rule_stays_narrow(gross, operating, why):
    assert newest_gross_margin_is_suspect(gross, operating) is False, why


def test_three_readable_prior_quarters_are_enough_and_junk_is_a_gap():
    assert newest_gross_margin_is_suspect([60, "x", 61, 60, 3300.0], [30, 31, 30, 30, 31]) is True
    assert newest_gross_margin_is_suspect([60, True, None, 60, 99], [30] * 5) is False


def _quarters(gross, operating=ORCL_O, revenue=100.0):
    days = ["2025-05-31", "2025-08-31", "2025-11-30", "2026-02-28", "2026-05-31", "2026-08-31", "2026-11-30"]
    days = days[-len(gross):]
    return [{"date": d, "period": f"Q{i % 4 + 1}", "fiscalYear": d[:4], "revenue": revenue, "grossProfit": g,
             "operatingIncome": o, "netIncome": 20.0}
            for i, (d, g, o) in enumerate(zip(days, gross, operating))]


def test_the_raw_statement_reader_matches_the_rule_in_any_order():
    rows = _quarters(ORCL_G)
    assert suspect_newest_gross_margin_date(rows) == "2026-11-30"
    assert suspect_newest_gross_margin_date(list(reversed(rows))) == "2026-11-30"
    assert suspect_newest_gross_margin_date(rows + [None, "x", {"date": None}, {}]) == "2026-11-30"
    assert suspect_newest_gross_margin_date(rows + [dict(rows[-1])]) == "2026-11-30", "a duplicate row"
    assert suspect_newest_gross_margin_date(rows[:-1]) is None


@pytest.mark.parametrize("bad", [None, {}, "x", [], [None], [{}], _quarters(ORCL_G, revenue=0),
                                 _quarters(ORCL_G, revenue=-5.0), _quarters(ORCL_G, revenue=None),
                                 _quarters(ORCL_G, revenue=10 ** 400),       # valid JSON, no float
                                 _quarters(ORCL_G[:-1] + [10 ** 400]),
                                 _quarters(ORCL_G, operating=ORCL_O[:-1] + [-(10 ** 400)])])
def test_the_raw_statement_reader_never_raises(bad):
    assert suspect_newest_gross_margin_date(bad) is None


# ── Profit Power withholds the quarter ───────────────────────────────────────

def test_profit_power_withholds_only_that_quarters_gross_margin(caplog):
    with caplog.at_level(logging.WARNING, logger=pp.__name__):
        points = pp._build_margin_points(_quarters(ORCL_G), [], True, "ORCL")
    assert [p["gross_margin"] for p in points] == ORCL_G[:-1] + [None]
    assert points[-1]["operating_margin"] == 33.6 and points[-1]["net_margin"] == 20.0
    assert "[gross-margin-glitch] profit_power[ORCL]" in caplog.text and "99.19" in caplog.text


def test_profit_power_leaves_the_corrected_quarter_and_every_annual_point():
    fixed = pp._build_margin_points(_quarters(ORCL_G[:-1] + [60.0]), [], True, "ORCL")
    assert fixed[-1]["gross_margin"] == 60.0
    annual = [{**r, "date": f"{2020 + i}-12-31", "fiscalYear": str(2020 + i)}
              for i, r in enumerate(_quarters(ORCL_G))]
    assert pp._build_margin_points(annual, [], False, "ORCL")[-1]["gross_margin"] == 99.19


def _points(gross, operating=None):
    operating = operating or [30.0] * len(gross)
    return [ProfitPowerDataPointSchema(period=f"Q{i}", gross_margin=g, operating_margin=o, net_margin=1.0)
            for i, (g, o) in enumerate(zip(gross, operating))]


@pytest.mark.parametrize("gross, operating, withheld", [
    ([60, 60, 60, 60, None], None, True), ([None, 60, 60, 60, None], None, True),
    ([60, 60, 60, 60, 61], None, False),
    ([None] * 5, None, False),                              # a bank has no gross line at all
    ([60, 60, 60, 60, None], [30, 30, 30, 30, None], False),  # an ordinary gap quarter
    ([60, None, None, 60, None], None, False), ([60, 60, None], None, False), ([], None, False),
])
def test_the_card_reads_the_withheld_mark(gross, operating, withheld):
    assert newest_gross_margin_was_withheld(_points(gross, operating)) is withheld


@pytest.mark.parametrize("bad", [None, "x", {}, 5, [None] * 6])
def test_the_withheld_mark_tolerates_junk(bad):
    assert newest_gross_margin_was_withheld(bad) is False


# ── The Profitability card ───────────────────────────────────────────────────

def _pp_with(quarterly):
    return ProfitPowerResponse(symbol="MCD", quarterly=quarterly,
                               annual=_pp(gross_margin=55.0, operating_margin=44.0, net_margin=30.0).annual)


@pytest.mark.asyncio
async def test_the_ttm_gross_margin_is_withheld_and_never_replaced(monkeypatch, caplog):
    svc = _prof(monkeypatch, pp=_pp_with(_points([60, 60, 60, 60, None])))
    with caplog.at_level(logging.WARNING, logger=ps.__name__):
        snap, degraded = await svc._compute_with_status("MCD")
    gross = _m(snap, "gross_margin")
    assert (gross.name, gross.value, gross.score) == ("Gross Margin", "—", None), "not 57%, not FY 55%"
    assert gross.numeric_value is None and gross.peer_median is None and gross.peer_level is None
    assert _m(snap, "operating_margin").value == "46.00%" and degraded == []
    assert "[gross-margin-glitch] Profitability snapshot for MCD" in caplog.text
    clean, _ = await _prof(monkeypatch, pp=_pp_with(_points([60, 60, 60, 60, 60])))._compute_with_status("MCD")
    assert _m(clean, "gross_margin").value == "57.00%"


# ── The Profitability 24h row ────────────────────────────────────────────────

_FAR = "2099-01-15"

#: ONE fixed "now" for every date below AND for the code under test. `_day(1)` in a parametrize
#: list is computed at COLLECTION: from the real clock it became "today" when a long run crossed
#: 00:00 UTC before this test ran (2026-12-23), and the row stamped "tomorrow" read as passed.
_NOW_UTC = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch):
    # vss: the Profitability build borrows its `_awaiting_reported_quarter` (and so its clock).
    pin_clock(monkeypatch, _NOW_UTC, ps, vss, health_check_service, _earnings_common)


def _day(offset):
    return (_NOW_UTC.date() + timedelta(days=offset)).isoformat()


class _Table:
    def __init__(self, rows=None):
        self.rows, self.upserts = rows or [], []

    def table(self, _name):
        return self

    select = eq = limit = lambda self, *a, **k: self

    def upsert(self, row, **_k):
        self.upserts.append(row)
        return self

    def execute(self):
        return NS(data=self.rows)


async def _serve(monkeypatch, calendar, **kw):
    for name in ("_cache", "_inflight", "_degraded_by_key", "_fund_shape_by_key", "_build_stamp_by_key"):
        monkeypatch.setattr(ps, name, {})
    svc = _prof(monkeypatch, **kw)
    svc.fmp._answers["get_earning_calendar_full"] = calendar
    svc.supabase = _Table()
    snap, degraded = await svc.get_profitability_snapshot_with_status("MCD")
    for _ in range(30):
        if svc.supabase.upserts:
            break
        await asyncio.sleep(0.01)
    return snap, degraded, svc.supabase.upserts


@pytest.mark.asyncio
@pytest.mark.parametrize("calendar, stamp", [
    ([{"date": _FAR}, None, "junk", {"date": "n/a"}], _FAR), ([], None), (FMPNotEntitledException("402"), None),
])
async def test_a_clean_build_stores_the_next_report_date(monkeypatch, calendar, stamp):
    snap, degraded, writes = await _serve(monkeypatch, calendar)
    assert degraded == [] and len(writes) == 1
    body = writes[0]["response_json"]
    assert body[ps._NEXT_EARNINGS_KEY] == stamp and body[ps._VERSION_KEY] == ps._SNAPSHOT_PAYLOAD_VERSION
    reader = ps.ProfitabilitySnapshotService.__new__(ps.ProfitabilitySnapshotService)
    reader.supabase = _Table([writes[0]])
    assert reader._check_supabase_cache("MCD").model_dump() == snap.model_dump(), "what it writes, it reads"


@pytest.mark.asyncio
@pytest.mark.parametrize("calendar", [FMPRateLimitException("429"), {"Error Message": "x"}, None,
                                      asyncio.CancelledError()])
async def test_an_unread_calendar_is_served_clean_but_never_written(monkeypatch, caplog, calendar):
    with caplog.at_level(logging.WARNING, logger=ps.__name__):
        snap, degraded, writes = await _serve(monkeypatch, calendar)
    assert snap.rating > 0 and degraded == [], "the calendar feeds no value: the report may use the card"
    assert writes == [] and "NOT persisted for MCD" in caplog.text


@pytest.mark.asyncio
async def test_a_build_that_still_lacks_the_released_quarter_is_not_written(monkeypatch, caplog):
    calendar = [{"date": _FAR}, {"date": _day(0), "epsActual": 2.5}]
    with caplog.at_level(logging.WARNING, logger=ps.__name__):
        _, degraded, writes = await _serve(
            monkeypatch, calendar, bs=[{"totalStockholdersEquity": 5e9, "date": _day(-115)}])
    assert degraded == [] and writes == [] and "[profitability-awaiting-new-quarter]" in caplog.text
    _, _, writes = await _serve(monkeypatch, calendar,
                                bs=[{"totalStockholdersEquity": 5e9, "date": _day(-24)}])
    assert len(writes) == 1


@pytest.mark.parametrize("stamp, served", [
    (_FAR, True), (None, True), ("", True), (_day(1), True), (_day(0), False), (_day(-1), False),
    (_day(0) + "T21:00:00", False), ("soon", False), (20261118, False), (..., False),
])
def test_the_row_drops_on_report_day_and_without_a_stamp(stamp, served):
    body = {"category": "Profitability", "rating": 4, "metrics": [],
            ps._VERSION_KEY: ps._SNAPSHOT_PAYLOAD_VERSION, ps._NEXT_EARNINGS_KEY: stamp}
    body = {k: v for k, v in body.items() if v is not ...}
    svc = ps.ProfitabilitySnapshotService.__new__(ps.ProfitabilitySnapshotService)
    svc.supabase = _Table([{"response_json": body, "cached_at": _NOW_UTC.isoformat()}])
    assert (svc._check_supabase_cache("MCD") is not None) is served


def test_the_writer_refuses_a_stamp_that_is_not_a_date():
    svc = ps.ProfitabilitySnapshotService.__new__(ps.ProfitabilitySnapshotService)
    svc.supabase = _Table()
    snap = ps.SnapshotItemResponse(category="Profitability", rating=3, metrics=[])
    svc._upsert_supabase_cache("MCD", snap, ps.CALENDAR_UNKNOWN)
    assert svc.supabase.upserts == []


def test_the_build_stamp_is_matched_by_identity_and_bounded(monkeypatch):
    monkeypatch.setattr(ps, "_build_stamp_by_key", {})
    value = object()
    ps._note_build_stamp("k", value, _FAR)
    assert ps._take_build_stamp("k", object()) is ps.CALENDAR_UNKNOWN
    ps._note_build_stamp("k", value, _FAR)
    assert ps._take_build_stamp("k", value) == _FAR and ps._take_build_stamp("k", value) is ps.CALENDAR_UNKNOWN
    for i in range(ps._DEGRADED_MAX_ENTRIES + 20):
        ps._note_build_stamp(str(i), value, None)
    assert len(ps._build_stamp_by_key) <= ps._DEGRADED_MAX_ENTRIES


# ── Peer profiles: the failures are named ────────────────────────────────────

@pytest.mark.asyncio
async def test_the_profile_batch_hands_back_every_failure(monkeypatch):
    client = FMPClient()

    async def fake(_endpoint, params=None):
        symbol = params["symbol"]
        if symbol == "AMD":
            return [{"symbol": "AMD", "marketCap": 1.0}]
        if symbol == "NONE":
            return []                       # no profile is an answer, not a failure
        raise FMPRateLimitException(f"429 {symbol}")

    monkeypatch.setattr(client, "_make_request", fake)
    failed: list = []
    rows = await client.get_company_profiles_batch(["amd", "INTC", "NONE", "MU"], failed=failed)
    assert [r["symbol"] for r in rows] == ["AMD"]
    assert len(failed) == 2 and all(isinstance(e, FMPRateLimitException) for e in failed)
    assert await client.get_company_profiles_batch(["INTC"]) == [], "callers without the list are unchanged"
    untouched: list = []
    assert await client.get_company_profiles_batch([], failed=untouched) == [] and untouched == []
