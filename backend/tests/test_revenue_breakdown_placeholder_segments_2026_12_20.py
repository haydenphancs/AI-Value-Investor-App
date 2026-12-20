"""A segmentation year that names no business is the Total Revenue bar (2026-12-20).

FMP's newest row held only XBRL placeholder members for ENPH and PL ("Reportable Segment") and
catch-alls for DELL ("Other Segments" 98%, "Other" 2%); the Financials tab and the report presented
them as the company's top business. Named rows beside them (INTC, CAT keep "Other Segments") stay.
Hermetic: the two feeds and the calendar are fakes.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

import pytest

from app.services import revenue_breakdown_service as rb
from app.services.revenue_breakdown_service import _extract_segments, _reconcile_segments

B = 1_000_000_000.0


def _names(data: Dict[str, Any]) -> List[str]:
    return [s.name for s in _extract_segments({"fiscalYear": "2025", "data": data})]


# ── the names ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "Reportable Segment", "reportable segments", " Operating Segments ", "Segment", "SEGMENTS",
    "Single Reportable Segment", "One Operating Segment", "All Segments", "Business Segments",
    "Reportable Segment, Aggregation before Other Operating Segment", "Total Segments",
])
def test_a_member_that_only_means_the_segment_is_never_a_row(name):
    assert _names({name: 100 * B, "Chips": 60 * B, "Tools": 40 * B}) == ["Chips", "Tools"]
    assert _names({name: 1.5 * B}) == []


@pytest.mark.parametrize("name", [
    "Consumer Segment", "Other Segments", "Segment A", "Operating Segments Europe", "Segmentation Software",
    "Business Services", "Cloud, Aggregation", "Reportable Segment Gaming", "All Weather Tires",
    "Single Family Homes", "Operating Leases",
])
def test_a_name_with_any_other_word_is_kept_beside_named_rows(name):
    assert name in _names({name: 40 * B, "Chips": 60 * B})


@pytest.mark.parametrize("data", [
    {"Other Segments": 111.81 * B, "Other": 1.728 * B},                       # DELL
    {"Reportable Segment": 1.473 * B},                                        # ENPH, PL
    {"All Other": 5 * B}, {"other segment": 5 * B}, {"OTHER  SEGMENTS": 5 * B},
    {"Other Operating Segments": 5 * B, "Unallocated": 1 * B},
    {"Operating Segments": 90 * B, "All Other Segments": 10 * B},
])
def test_a_year_of_catch_alls_only_is_no_breakdown(data):
    record = {"fiscalYear": "2025", "data": data}
    assert _extract_segments(record) == []
    assert rb.names_no_segment(record) is True


def test_one_named_row_keeps_the_catch_alls():
    """INTC / CAT: "Other Segments" is a real row of a real breakdown."""
    data = {"Client Computing": 32.2 * B, "Data Center": 16.9 * B, "Other Segments": 3.563 * B}
    assert _names(data) == ["Client Computing", "Data Center", "Other Segments"]
    assert rb.names_no_segment({"data": data}) is False


@pytest.mark.parametrize("record", [
    {}, {"data": {}}, {"data": None, "date": "2025-01-01"}, {"data": {"Other": 0}}, {"data": {"Other": -5 * B}},
    {"data": {"Other": None, "Segment": "n/a"}}, {"data": {"Other": float("nan")}},
    {"data": {"Other Segments": float("inf")}}, {"data": {"Segment": 2025}},
    {"data": {"Intersegment Eliminations": 5 * B}},
])
def test_a_year_with_no_usable_row_is_not_an_unnamed_year(record):
    """That year was not reported at all: the walk may still look at an older one."""
    assert rb.names_no_segment(record) is False
    assert _extract_segments(record) == []


def test_an_aggregate_beside_its_parts_no_longer_doubles_the_stack():
    sources = _extract_segments({"data": {"Operating Segments": 100 * B, "A": 60 * B, "B": 40 * B}})
    out, eliminations, outcome = _reconcile_segments(sources, 100 * B, ticker="T")
    assert ([s.name for s in out], eliminations, outcome) == (["A", "B"], None, "exact")


# ── the card ─────────────────────────────────────────────────────────────────

def _income(year: int, revenue: float) -> Dict[str, Any]:
    return {"fiscalYear": str(year), "date": f"{year}-12-31", "revenue": revenue,
            "costOfRevenue": revenue * 0.6, "operatingExpenses": revenue * 0.2,
            "incomeTaxExpense": revenue * 0.02, "netIncome": revenue * 0.15}


def _seg(year: int, data: Any) -> Dict[str, Any]:
    return {"fiscalYear": year, "date": f"{year}-12-31", "data": data}


def _svc(seg: Any, income: Any) -> rb.RevenueBreakdownService:
    class _FMP:
        async def get_revenue_product_segmentation(self, *a, **k):
            return seg

        async def get_income_statement(self, *a, **k):
            return income

        async def get_earning_calendar_full(self, *a, **k):
            return []

    svc = rb.RevenueBreakdownService.__new__(rb.RevenueBreakdownService)
    svc.fmp, svc.supabase = _FMP(), None
    return svc


@pytest.mark.asyncio
async def test_the_unnamed_year_is_its_own_total_revenue_never_an_older_years_split(caplog):
    seg = [_seg(2023, {"Clients": 50 * B, "Servers": 40 * B}),
           _seg(2025, {"Other Segments": 111.81 * B, "Other": 1.728 * B})]
    svc = _svc(seg, [_income(2025, 113.538 * B), _income(2023, 90 * B)])
    with caplog.at_level(logging.INFO, logger=rb.__name__):
        card, _ = await svc._build_revenue_breakdown("DELL")
    assert [(s.name, s.value) for s in card.revenue_sources] == [("Total Revenue", 113.538 * B)]
    assert card.fiscal_year == "2025" and card.reported_revenue == 113.538 * B
    assert card.cost_of_sales == pytest.approx(113.538 * B * 0.6), "this year's costs, not 2023's"
    assert card.degraded == [] and rb._is_cacheable(card) and card.intersegment_eliminations is None
    assert "[revenue-seg-unnamed] DELL" in caplog.text
    assert "no matching income" not in caplog.text, "the years do match: a false cause"


@pytest.mark.asyncio
async def test_a_newest_year_with_no_rows_still_walks_to_the_older_split():
    seg = [_seg(2025, {}), None, _seg(2024, {"A": 60 * B, "C": 40 * B})]
    card, _ = await _svc(seg, [_income(2025, 110 * B), _income(2024, 100 * B)])._build_revenue_breakdown("T")
    assert [s.name for s in card.revenue_sources] == ["A", "C"] and card.fiscal_year == "2024"


@pytest.mark.asyncio
async def test_a_thin_newest_year_before_an_unnamed_one_keeps_the_newest_costs():
    seg = [_seg(2025, {"Ford Credit": 7 * B}), _seg(2024, {"Reportable Segment": 95 * B})]
    card, _ = await _svc(seg, [_income(2025, 100 * B), _income(2024, 95 * B)])._build_revenue_breakdown("F")
    assert card.fiscal_year == "2025" and card.revenue_sources[0].value == 100 * B


def test_an_unnamed_year_is_refused_by_the_older_years_reader():
    years = rb.segment_years("ENPH", [_seg(2025, {"Reportable Segment": 1.473 * B}),
                                      _seg(2024, {"A": 60 * B, "C": 40 * B})],
                             [_income(2025, 1.473 * B), _income(2024, 100 * B)])
    assert [(y.fiscal_year, y.degraded, len(y.revenue_sources)) for y in years] == [
        ("2025", ("segments_empty",), 0), ("2024", (), 2)]


def test_a_stored_v5_row_is_rebuilt():
    assert rb._RB_PAYLOAD_VERSION >= 6
    svc = _svc([], [])
    entry = {"response_json": {"symbol": "ENPH", "fiscal_year": "2025", "cost_of_sales": 1.0,
                               "operating_expense": 1.0, "tax": 0.0, "reported_revenue": 5.0,
                               "revenue_sources": [{"name": "Reportable Segment", "value": 5.0}],
                               rb._VERSION_KEY: 5}}
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    assert svc._decode_cache_entry("ENPH", entry, now) is None
    entry["response_json"][rb._VERSION_KEY] = rb._RB_PAYLOAD_VERSION
    assert svc._decode_cache_entry("ENPH", entry, now) is not None
