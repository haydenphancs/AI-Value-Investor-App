"""OTHER-1 (2026-12-24): the breakdown service's total-line, catch-all and "Other" checks read a
segment name the way a reader sees it, without the XBRL member suffix some filers' keys carry
(TSM: "Wafer [member]"). Revenue breakdown payload v8.

Before: a filer's "Other [member]" stayed a second row beside the breakdown's own "Other" (the
tab and the report kept its raw name, and ranked it like a business line); a year holding only
suffixed catch-alls ("Other Segments [member]") was shown as a badged business, where the same
names without the suffix are the Total Revenue bar; and a suffixed total line ("Reportable
Subsegments [member]") was stacked on top of its own parts. The report's prior-year match
(`ticker_report_data_collector._segment_rows` / `_raw_segment_values`) reads the same cut, in the
same change, or the merged "Other" loses its prior year.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

import pytest

from app.services import pdf_report_service as pdf
from app.services import revenue_breakdown_service as rbs
from app.services.agents import narrative_prompts as np_
from app.services.agents import ticker_report_data_collector as rcoll
from app.services.revenue_breakdown_service import display_revenue_breakdown
from tests.test_financials_followups_2026_12_22 import (
    _breakdown,
    _report_rows,
    _segments_raw,
    _tab_rows,
)
from tests.test_financials_tab_deepcheck_2026_12_21 import _rb_income, _rb_seg, _rb_svc

_B = 1e9


def _rec(data: Dict[str, float], year: int = 2025) -> Dict[str, Any]:
    return {"symbol": "T", "fiscalYear": year, "date": f"{year}-12-31",
            "data": {k: v * _B for k, v in data.items()}}


def _rows(data: Dict[str, float], revenue: float = 100.0) -> List[Tuple[str, float]]:
    return [(s.name, s.value / _B) for s in rbs._extract_segments(_rec(data), revenue * _B, ticker="T")]


async def _card(seg: List[Dict[str, Any]], income: List[Dict[str, Any]]):
    card, _ = await _rb_svc(seg, income)._build_revenue_breakdown("T")
    return card


def _seg(year: int, data: Dict[str, float]) -> Dict[str, Any]:
    return _rb_seg(year, {k: v * _B for k, v in data.items()})


def _income(year: int, revenue: float) -> Dict[str, Any]:
    return _rb_income(year, revenue * _B)


def _billions(card) -> List[Tuple[str, float]]:
    return [(s.name, s.value / _B) for s in card.revenue_sources]


# ── the version ──────────────────────────────────────────────────────────────────────────────

def test_the_payload_version_is_8_and_a_v7_row_rebuilds():
    assert rbs._RB_PAYLOAD_VERSION == 8
    now = datetime.now(timezone.utc)
    body = {"symbol": "T", "fiscal_year": "2025", "cost_of_sales": 1.0, "operating_expense": 1.0,
            "tax": 0.0, "reported_revenue": 5.0, "revenue_sources": [{"name": "A", "value": 5.0}]}
    svc = _rb_svc([], [])
    assert svc._decode_cache_entry("T", {"response_json": {**body, rbs._VERSION_KEY: 7}}, now) is None
    assert svc._decode_cache_entry("T", {"response_json": {**body, rbs._VERSION_KEY: 8}}, now) is not None


# ── what reads as "Other" ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "Other", "other", "OTHER", " Other ", "Other [member]", "OTHER [member]", " other [member] ",
    "Other [Member]", "OTHER [MEMBER]", "Other [member] [member]", "OtherMember", "otherMember",
    "OTHERMember",
])
def test_these_read_as_other(name):
    assert rbs._reads_as_other(name) is True


@pytest.mark.parametrize("name", [
    "Others", "Others [member]", "Other Products [member]", "Other Segments [member]",
    "Brother [member]", "Mother & Baby [member]", "Another [member]", "OtherProductsMember",
    "OtherSegmentsMember", "[member]", "Member", "", None, 5, "Unallocated [member]",
])
def test_these_do_not_read_as_other(name):
    assert rbs._reads_as_other(name) is False


@pytest.mark.parametrize("name", [
    "Reportable Subsegments [member]", "Segment Totals [member]", "Segment Total [member]",
    "Revenues [member]", "Net Revenue [member]", "Reportable Segments [member]",
    "Operating Segments [member]", "Segment [member]", "SegmentsMember", "Total [member]",
    "Consolidated Revenues [member]", "Reportable Subsegments",
])
def test_these_read_as_a_total_line(name):
    assert rbs._reads_as_total_line(name) is True


@pytest.mark.parametrize("name", [
    "Wafer [member]", "Revenue Share [member]", "Subsegment Sales [member]", "Totally Cars [member]",
    "Net Revenue Interest [member]", "Segment Solutions [member]", "", None,
])
def test_these_are_not_a_total_line(name):
    assert rbs._reads_as_total_line(name) is False


def test_known_limit_a_two_word_camelcase_catch_all_is_not_recognised():
    """The CamelCase cut keeps the words joined ("OtherSegmentsMember" -> "OtherSegments"), which
    the catch-all patterns (whole words) do not match. No such key has been seen in the feed."""
    assert rbs._reads_as_catch_all("OtherSegmentsMember") is False
    assert rbs._reads_as_catch_all("Other Segments [member]") is True


# ── the service's own rows ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("other_key", [
    "Other [member]", "OTHER [member]", " other [member] ", "Other [Member]", "OtherMember",
    "otherMember", "Other [member] [member]",
])
def test_a_suffixed_other_merges_into_the_one_other(other_key):
    rows = _rows({"Wafer [member]": 80, other_key: 15, "Mask [member]": 3, "Pkg [member]": 2})
    assert rows == [("Wafer [member]", 80.0), ("Other", 20.0)]


def test_a_bare_other_and_a_suffixed_one_are_one_row():
    rows = _rows({"Wafer [member]": 80, "Other": 8, "Other [member]": 7, "Mask": 3, "Pkg": 2})
    assert rows == [("Wafer [member]", 80.0), ("Other", 20.0)]


def test_the_largest_row_can_be_the_merged_other():
    rows = _rows({"Other [member]": 60, "Wafer [member]": 38, "Mask [member]": 2})
    assert rows == [("Other", 62.0), ("Wafer [member]", 38.0)]


@pytest.mark.parametrize("data, want", [
    ({"Wafer": 80, "other": 20}, [("Wafer", 80.0), ("Other", 20.0)]),
    ({"Wafer": 80, " OTHER ": 20}, [("Wafer", 80.0), ("Other", 20.0)]),
    ({"Wafer": 80, "Other": 17, "Mask": 3}, [("Wafer", 80.0), ("Other", 20.0)]),
])
def test_bare_spellings_behave_as_before(data, want):
    assert _rows(data) == want


@pytest.mark.parametrize("label", [
    "Others [member]", "Other Products [member]", "Brother [member]", "Mother & Baby [member]",
    "Another [member]", "OtherProductsMember",
])
def test_a_filer_label_that_only_contains_other_stays_a_segment(label):
    assert _rows({"Wafer [member]": 80, label: 20}) == [("Wafer [member]", 80.0), (label, 20.0)]


@pytest.mark.parametrize("data, marker", [
    ({"Other Segments [member]": 98, "Other [member]": 2}, "[revenue-seg-catch-all]"),
    ({"Unallocated [member]": 100}, "[revenue-seg-catch-all]"),
    ({"OTHER SEGMENTS [MEMBER]": 60, "All Other [member]": 40}, "[revenue-seg-catch-all]"),
    ({"All Other Segments [member]": 70, "OtherMember": 30}, "[revenue-seg-catch-all]"),
    # a member that only means "the segments" is a total line, dropped before that check
    ({"Reportable segments [member]": 100}, "[revenue-seg-total-row]"),
    ({"Reportable Segment [member]": 100}, "[revenue-seg-total-row]"),
])
def test_a_year_of_suffixed_catch_alls_is_no_breakdown(data, marker, caplog):
    """The log names the reason: a 98% "Other Segments [member]" is a catch-all, never "every
    segment is under 5%" (the later check would also answer [], under the wrong marker)."""
    rec = _rec(data)
    with caplog.at_level("INFO", logger=rbs.logger.name):
        assert rbs._extract_segments(rec, 100 * _B, ticker="T") == []
    assert marker in caplog.text
    assert "[revenue-seg-all-small]" not in caplog.text
    assert rbs.names_no_segment(rec, 100 * _B) is True


def test_a_suffixed_catch_all_left_alone_after_the_fold_is_no_breakdown():
    """The check AFTER the 5% fold: the named pieces were all under 5%, so what is left is a
    catch-all and the "Other" they folded into — no business is named."""
    assert _rows({"Other Segments [member]": 90, "Tiny A": 3, "Tiny B": 3, "Tiny C": 4}) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [
    {"Other Segments [member]": 98, "Other [member]": 2},
    {"Reportable segments [member]": 100},
    {"Unallocated [member]": 100},
])
async def test_the_card_shows_this_years_total_revenue_bar(data):
    """Never an older year's split shown as this one's, and never a badged catch-all."""
    card = await _card([_seg(2025, data), _seg(2024, {"Wafer": 50, "Mask": 50})],
                       [_income(2025, 100), _income(2024, 90)])
    assert card.fiscal_year == "2025"
    assert _billions(card) == [("Total Revenue", 100.0)]


# ── the tab, the report and its prior year ───────────────────────────────────────────────────

_CUR = {"Wafer [member]": 80, "Other [member]": 15, "Mask [member]": 3, "Pkg [member]": 2}
_PRIOR = {"Wafer [member]": 70, "Other [member]": 10, "Mask [member]": 3, "Pkg [member]": 2}


@pytest.mark.asyncio
async def test_the_tab_and_the_report_show_one_other_with_its_prior_year():
    seg = [_seg(2025, _CUR), _seg(2024, _PRIOR)]
    card = await _card(seg, [_income(2025, 100), _income(2024, 85)])
    assert _billions(card) == [("Wafer [member]", 80.0), ("Other", 20.0)]
    report = _report_rows(card, seg)
    assert report == [("Wafer", 80 * _B, 70 * _B), ("Other", 20 * _B, 15 * _B)], (
        "Other's prior is its members' prior: 10 + 3 + 2")
    assert sorted((n, v) for n, v, _ in report) == sorted(_tab_rows(card))
    assert [n for n, _ in _tab_rows(card)] == ["Wafer", "Other"]


@pytest.mark.asyncio
async def test_a_lone_suffixed_other_keeps_its_measured_prior_year():
    """The collector's half of the change: the service now names the row "Other", and the
    prior-year match must still find its one member, "Other [member]"."""
    seg = [_seg(2025, {"Wafer [member]": 70, "Other [member]": 30}),
           _seg(2024, {"Wafer [member]": 60, "Other [member]": 20})]
    card = await _card(seg, [_income(2025, 100), _income(2024, 80)])
    assert _billions(card) == [("Wafer [member]", 70.0), ("Other", 30.0)]
    assert _report_rows(card, seg) == [("Wafer", 70 * _B, 60 * _B), ("Other", 30 * _B, 20 * _B)]


def test_a_collection_cached_before_v8_keeps_todays_rows_and_priors():
    """A collection cached before the deploy holds a v7 card (the filer's "Other [member]" beside
    the breakdown's own "Other"). The new collector reads it as before: "Other [member]" is a row
    of its own, so it is never counted into "Other" as well."""
    bd = _breakdown([("Wafer [member]", 80 * _B), ("Other [member]", 15 * _B), ("Other", 5 * _B)],
                    100 * _B)
    seg = _segments_raw({k: v * _B for k, v in _CUR.items()}, {k: v * _B for k, v in _PRIOR.items()})
    assert _report_rows(bd, seg) == [
        ("Wafer", 80 * _B, 70 * _B), ("Other [member]", 15 * _B, 10 * _B), ("Other", 5 * _B, 5 * _B)]


def test_an_older_collector_meeting_a_v8_other_leaves_its_yoy_unmeasured(monkeypatch):
    """Rollback / overlap: a collector that matches only the bare "Other" cannot rebuild a v8
    "Other" from the raw keys, and says so (no prior), never a wrong prior year."""
    monkeypatch.setattr(rbs, "_reads_as_other", lambda n: str(n or "").strip().lower() == "other")
    bd = _breakdown([("Wafer [member]", 80 * _B), ("Other", 20 * _B)], 100 * _B)
    seg = _segments_raw({k: v * _B for k, v in _CUR.items()}, {k: v * _B for k, v in _PRIOR.items()})
    assert _report_rows(bd, seg) == [("Wafer", 80 * _B, 70 * _B), ("Other", 20 * _B, 0)]


@pytest.mark.asyncio
async def test_the_ai_reads_one_other_and_no_member_suffix():
    seg = [_seg(2025, _CUR), _seg(2024, _PRIOR)]
    card = await _card(seg, [_income(2025, 100), _income(2024, 85)])
    from tests.test_financials_followups_2026_12_22 import _engine

    text = " ".join(np_._digest_revenue_engine({"revenue_engine": _engine(card, seg)}))
    assert text.count("Other") == 1 and "[member]" not in text, text


@pytest.mark.asyncio
async def test_the_pdf_never_ranks_the_filers_other_as_a_business():
    """Wafer is flat and the filer's Other grew: before v8 the raw "Other [member]" was the one
    named row above +10%, the "Rising Segment"; now it is the catch-all, with no role."""
    cur = {"Wafer [member]": 80, "Other [member]": 15, "Mask [member]": 3, "Pkg [member]": 2}
    prior = {"Wafer [member]": 80, "Other [member]": 10, "Mask [member]": 3, "Pkg [member]": 2}
    seg = [_seg(2025, cur), _seg(2024, prior)]
    card = await _card(seg, [_income(2025, 100), _income(2024, 95)])
    from tests.test_financials_followups_2026_12_22 import _engine

    rows = []
    for s in _engine(card, seg)["segments"]:
        rate, _, _ = pdf._segment_growth(s["current_revenue"], s["previous_revenue"])
        rows.append({"name": s["name"], "current_revenue": s["current_revenue"],
                     "revenue_known": True, "growth_rate": rate})
    assert dict(zip([r["name"] for r in rows], pdf._segment_roles(rows))) == {
        "Wafer": "Core Business", "Other": ""}


# ── total lines ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_suffixed_total_line_is_not_stacked_on_its_parts():
    cur = {"Construction [member]": 46, "Resource [member]": 46, "Energy [member]": 6,
           "Small [member]": 2, "Reportable Subsegments [member]": 100}
    prior = {"Construction [member]": 40, "Resource [member]": 42, "Energy [member]": 5,
             "Small [member]": 1.5, "Reportable Subsegments [member]": 88.5}
    seg = [_seg(2025, cur), _seg(2024, prior)]
    card = await _card(seg, [_income(2025, 100), _income(2024, 88.5)])
    assert card.intersegment_eliminations is None
    assert _billions(card) == [("Construction [member]", 46.0), ("Resource [member]", 46.0),
                               ("Energy [member]", 6.0), ("Other", 2.0)]
    report = _report_rows(card, seg)
    assert report == [("Construction", 46 * _B, 40 * _B), ("Resource", 46 * _B, 42 * _B),
                      ("Energy", 6 * _B, 5 * _B), ("Other", 2 * _B, 1.5 * _B)], (
        "Other's members are re-derived from shares of the stack WITHOUT the total line: with it, "
        "Energy (6%) read as 3% and the composition check left Other's YoY unmeasured")


def test_the_prior_year_values_drop_the_same_total_line():
    assert rcoll._raw_segment_values(_rec({"A [member]": 5, "Reportable Subsegments [member]": 9,
                                           "Segment Totals [member]": 9})) == {"A [member]": 5 * _B}


# ── the other readers of the rows ────────────────────────────────────────────────────────────

def test_the_raw_fallback_merges_a_suffixed_other_too():
    """The report's own rebuild when the breakdown SERVICE failed runs the service's extraction."""
    seg = _segments_raw({k: v * _B for k, v in _CUR.items()}, {k: v * _B for k, v in _PRIOR.items()})
    income = [_income(2025, 100), _income(2024, 85)]
    inputs = rcoll._raw_engine_inputs(seg, income, "T")
    got = sorted((s["name"], s["current_revenue"] / _B, s["previous_revenue"] / _B)
                 for s in inputs["segments"])
    assert got == [("Other", 20.0, 15.0), ("Wafer [member]", 80.0, 70.0)]


def test_the_raw_fallback_stops_at_a_year_of_suffixed_catch_alls():
    seg = [_rec({"Other Segments [member]": 98, "Other [member]": 2}, 2025),
           _rec({"Wafer": 50, "Mask": 50}, 2024)]
    income = [_income(2025, 100), _income(2024, 90)]
    assert rcoll._raw_engine_inputs(seg, income, "T") == rcoll._empty_engine_inputs()


def test_the_weekly_theme_reader_gets_the_merged_other():
    seg = [_rec(_CUR, 2025), _rec(_PRIOR, 2024)]
    income = [_income(2025, 100), _income(2024, 85)]
    years = rbs.segment_years("T", seg, income)
    newest = years[0]
    assert newest.fiscal_year == "2025"
    assert [(s.name, s.value / _B) for s in newest.revenue_sources] == [
        ("Wafer [member]", 80.0), ("Other", 20.0)]


def test_the_display_copy_has_nothing_left_to_collide():
    bd = _breakdown([("Wafer [member]", 80 * _B), ("Other", 20 * _B)], 100 * _B)
    assert [s.name for s in display_revenue_breakdown(bd).revenue_sources] == ["Wafer", "Other"]
