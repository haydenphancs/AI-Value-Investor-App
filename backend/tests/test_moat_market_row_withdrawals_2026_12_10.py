"""The moat card's market row after the 2026-12-10 industry audit (owner: "Yes, start them").

Five fixes, each a figure the card showed under the wrong market:
  * Software - Services, Marine Shipping and Renewable Utilities are UNMAPPED (the card shows "—").
    Their stored `industry_dossier` rows stay 'industry' grain until the next dossier refresh, so
    the report also hides a stored row whose industry no longer has its own source in code.
  * REIT - Office keeps its measured figure but never projects (an owner exception to the tier rule).
  * Regulated Water keeps its figure under its own header: NAICS 2213 counts private systems only.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.services.industry_tam_service as its
from app.services.agents import ticker_report_data_collector as col
from app.services.agents.ticker_report_data_collector import _apply_tam_source
from app.services.industry_dossier_service import IndustryDossier
from app.services.industry_tam_projection import project_industry_tam

WITHDRAWN = {
    "Software - Services": ("5112", "Software publishers", 567.8, "Technology"),
    "Marine Shipping": ("483", "Water transportation", 66.7, "Industrials"),
    "Renewable Utilities": ("22111", "Electric power generation", 159.5, "Utilities"),
}
_PROJ = {"projection_basis", "projection_year", "projection_year_label", "projection_tam",
         "projection_target_year", "projection_target_year_label", "projection_target_tam",
         "projection_rate_pct", "projection_source_label"}


def _md() -> dict:
    return {"current_tam": 0.0, "future_tam": 0.0, "lifecycle_phase": "mature",
            "concentration": "fragmented"}


def _row(industry: str, code: str, title: str, tam: float, sector: str, **over) -> IndustryDossier:
    kw = dict(
        current_tam=tam, future_tam=tam * 1.2, current_year="2024", future_year="2029",
        source_label=its._census_source_label(code, title), cagr_5y_pct=4.2, cagr_start_year=2017,
        industry=industry, sector=sector, lifecycle_phase="secular_growth",
        concentration_label="oligopoly", concentration_basis="market_cap", source_grain="industry",
    )
    kw.update(over)
    return IndustryDossier(**kw)


# ── The three withdrawn industries ─────────────────────────────────────────

@pytest.mark.parametrize("industry", sorted(WITHDRAWN))
def test_withdrawn_industries_have_no_own_source(industry):
    assert industry not in its.INDUSTRY_TO_CENSUS
    assert industry not in its.FRED_SERIES_MATCHES_INDUSTRY
    assert not its.expects_industry_grain(industry)
    assert its.fred_mapping_grain(industry) == "sector"    # a refresh writes a hidden sector row


@pytest.mark.parametrize("industry", sorted(WITHDRAWN))
def test_a_stale_stored_row_of_a_withdrawn_industry_is_hidden(industry):
    """The live row is still a Census, 'industry'-grain row until the next dossier refresh: the
    report must show "—", with no growth, lifecycle, scope or projection from it."""
    code, title, tam, sector = WITHDRAWN[industry]
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""}, _row(industry, code, title, tam, sector),
                      start_year=2026, ticker="TEST")
    assert md["current_tam"] == 0.0 and md["future_tam"] == 0.0
    assert md.get("cagr_5yr") is None and md.get("tam_scope") is None
    assert md["lifecycle_phase"] == "mature"            # the dossier's phase is not trusted
    assert "market_size_label" not in md and not (_PROJ & set(md))
    # Concentration comes from the members, not the market figure: it still applies.
    assert md["concentration"] == "oligopoly" and md["concentration_basis"] == "market_cap"


def test_a_mapped_industry_on_the_same_code_still_shows():
    """Software - Application keeps NAICS 5112: the check hides the withdrawn name, not the code."""
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""},
                      _row("Software - Application", "5112", "Software publishers", 567.8, "Technology"),
                      start_year=2026, ticker="TEST")
    assert md["current_tam"] == 567.8 and md["tam_scope"] == "us"
    assert md["market_size_label"] == "US industry revenue" and md["projection_tam"] > 567.8


def test_a_live_industry_tam_without_a_name_is_never_hidden():
    """A live `IndustryTAM` was just resolved from the CURRENT mapping and carries no name."""
    proxy = its.IndustryTAM(current_tam=50.6, future_tam=53.7, current_year="2024",
                            future_year="2029", source_label="US Census AIES (NAICS 483)",
                            cagr_5y_pct=1.2)
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""}, proxy, start_year=2026, ticker="TEST")
    assert md["current_tam"] == 50.6


def test_a_failing_check_keeps_the_row_and_logs(monkeypatch, caplog):
    """The check only ever hides; if it cannot run, the row is shown as before — loudly."""
    def boom(_):
        raise RuntimeError("mapping unreadable")
    monkeypatch.setattr(its, "expects_industry_grain", boom)
    code, title, tam, sector = WITHDRAWN["Marine Shipping"]
    md = _md()
    with caplog.at_level("ERROR"):
        _apply_tam_source(md, {"tam_source_quote": ""}, _row("Marine Shipping", code, title, tam, sector),
                          start_year=2026, ticker="ZIM")
    assert md["current_tam"] == 66.7
    assert "step=own_source_check" in caplog.text and "ZIM" in caplog.text


@pytest.mark.parametrize("name", ["", "   ", None])
def test_a_blank_industry_name_is_not_checked(name):
    row = _row("x", "5112", "Software publishers", 567.8, "Technology")
    row.industry = name
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""}, row, start_year=2026, ticker="TEST")
    assert md["current_tam"] == 567.8


def test_the_withdrawn_industries_left_the_projection_table():
    table = json.loads(Path(its.__file__).resolve().parents[2].joinpath(
        "data", "industry_tam_projections.json").read_text(encoding="utf-8"))
    assert not set(WITHDRAWN) & set(table["industries"])


# ── REIT - Office: measured, never projected ──────────────────────────────

_OFFICE_LABEL = its._census_source_label("531120", "Lessors of nonresidential buildings (except miniwarehouses)")


def test_reit_office_shows_its_measured_figure_without_a_projection():
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""},
                      _row("REIT - Office", "531120", "Lessors of nonresidential buildings (except "
                           "miniwarehouses)", 166.1, "Real Estate", cagr_5y_pct=4.7,
                           lifecycle_phase="growth"),
                      start_year=2026, ticker="BXP")
    assert md["current_tam"] == 166.1 and md["tam_year"] == 2024
    assert md["market_size_label"] == "US industry revenue"
    assert not (_PROJ & set(md))


def test_reit_office_projection_is_refused_but_its_siblings_still_project():
    assert project_industry_tam(industry="REIT - Office", measured_tam_b=166.1, measured_year=2024,
                                source_label=_OFFICE_LABEL, start_year=2026) is None
    for sibling in ("REIT - Industrial", "REIT - Retail"):
        p = project_industry_tam(industry=sibling, measured_tam_b=166.1, measured_year=2024,
                                 source_label=_OFFICE_LABEL, start_year=2026)
        assert p is not None and p.response_fields()["projection_basis"] == "gdp_path", sibling


# ── Regulated Water: its own header ────────────────────────────────────────

def test_regulated_water_says_private_systems_and_still_projects():
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""},
                      _row("Regulated Water", "2213", "Water, sewage and other systems", 21.5, "Utilities",
                           cagr_5y_pct=5.7),
                      start_year=2026, ticker="AWK")
    assert md["current_tam"] == 21.5
    assert md["market_size_label"] == "US private water revenue"
    assert "municipal systems" in md["scope_note"] and "not counted" in md["scope_note"]
    assert md["projection_tam"] > 21.5 and md["projection_year_label"] == "2026e"


def test_other_census_rows_keep_the_plain_header():
    md = _md()
    _apply_tam_source(md, {"tam_source_quote": ""},
                      _row("Regulated Gas", "2212", "Natural gas distribution", 156.2, "Utilities"),
                      start_year=2026, ticker="ATO")
    assert md["market_size_label"] == "US industry revenue"
    assert md["scope_note"] == col._US_REVENUE_SCOPE_NOTE


def test_override_headers_fit_the_one_line_ios_header():
    """iOS draws the header on ONE line at >= 75% scale; the longest shipped header is the
    global advertising row's. An override must be no longer, and no override names a withdrawn
    or unmapped industry (it would never be drawn)."""
    longest_shipped = max(len(m["label"]) for m in json.loads(
        Path(its.__file__).resolve().parents[2].joinpath("data", "industry_global_markets.json")
        .read_text(encoding="utf-8"))["industries"].values())
    assert longest_shipped == len("Global advertising market")
    for industry, (header, note) in col._MARKET_SIZE_OVERRIDES.items():
        assert industry in its.INDUSTRY_TO_CENSUS, industry
        assert 0 < len(header) <= longest_shipped, header
        assert header.startswith("US ") and note.strip().endswith(".")
