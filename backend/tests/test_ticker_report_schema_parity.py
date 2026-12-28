"""
Schema parity tests for the ticker-report pipeline.

These tests pin the contract between the backend and the iOS Swift
Codable. If a Pydantic field is renamed, dropped, or its type drifts,
these tests fail before the Swift app does — which is the failure we
care about because Swift's JSONDecoder is strict and a single bad
field crashes the whole report screen.

Coverage:
  1. `assemble_report` with worst-case AI inputs (empty/None/fallback)
     still produces a `TickerReportResponse`-validating dict.
  2. The structured error response from `error_response` matches the
     iOS `APIErrorResponse` decoder shape.
  3. The `_split_structured_error` helper round-trips both legacy
     plain-string and new JSON-encoded error_message DB rows.
  4. Every persona key has a non-empty `narrative_lens`.
  5. The 24h `ticker_report_cache` helper uses the
     `(ticker, persona)` composite key.

These tests run without network or Supabase — they exercise the data
shape, not external services. Slow integration coverage lives in the
manual smoke checks in the plan file.
"""

from __future__ import annotations

import json

import pytest

from app.api.error_response import (
    ErrorCode,
    classify_exception,
    error_body_from_exception,
    make_error_response,
)
from app.schemas.ticker_report import (
    CapitalAllocationResponse,
    CriticalFactorResponse,
    DeepDiveMetricCardResponse,
    MetricHistoryPointResponse,
    RevenueForecastResponse,
    TickerReportResponse,
)
from app.schemas.signal_of_confidence import (
    DividendInfoSchema,
    SignalOfConfidenceDataPointSchema,
    SignalOfConfidenceResponse,
    SignalOfConfidenceSummarySchema,
)
from app.services.agents.narrative_prompts import (
    build_narrative_jobs,
    stage_a_fallback,
)
from app.services.agents.persona_config import (
    PERSONA_KEYS,
    get_persona_config,
)
from app.schemas.stock_overview import SnapshotItemResponse, SnapshotMetricResponse
from app.services.agents.ticker_report_data_collector import (
    CollectedTickerData,
    TickerReportDataCollector,
    _build_annual_timeline,
    _build_timeline_prices,
    _build_capital_allocation_block,
    _build_fundamental_metrics_from_snapshots,
    _build_fundamentals_history,
    _build_price_action,
    _compute_price_volatility,
    _snapshot_to_card,
    _tier_for_z,
    _z_score_for_window,
    build_financial_context,
)


# ── Helpers ───────────────────────────────────────────────────────────


# ── Hermeticity: this file must not touch production Supabase ────────────────
#
# WHY. `_make_collected_data` drives the REAL collector, and three of its paths reach
# `sector_benchmark_lookup`, which queries Supabase: `_build_sections` (peer-group level),
# `assemble_report`'s moat scoring, and its competitor sector medians. Measured before this
# fixture existed: this one file made **204 live calls to the production database per suite
# run**, each retried through `retry_idempotent_sync` — roughly half the whole suite's wall
# clock, and it coupled the backend↔iOS contract guard to whatever rows production happened
# to hold. `.claude/rules/testing.md` forbids exactly this.
#
# The lookup is fail-safe (every caller wraps it), so the tests passed either way — they were
# asserting the DEGRADED path. Stubbing it makes them assert the intended one, deterministically.


class _StubBenchmarkLookup:
    """Deterministic stand-in for SectorBenchmarkLookup. No network."""

    def get_current_benchmarks(self, industry, sector, metrics):
        # {metric: {"value": float, "level": "industry"|"sector"}} — `level` drives the
        # peer-group label, so return a stable one rather than an empty dict.
        return {m: {"value": 20.0, "level": "industry"} for m in metrics}

    def get_current_benchmark_values(self, industry, sector, metrics):
        return {m: 20.0 for m in metrics}

    def get_sector_benchmarks(self, sector, metrics, period="annual"):
        return {}

    # The moat scorer's read. Without it the scorer's lookup RAISES AttributeError, which
    # it now reports as a failed read (`MoatScores.lookup_failed`) and the report records
    # as degraded — the stub must answer "no rows", not fail.
    def get_sector_benchmarks_with_n(self, sector, metrics, period_type="annual"):
        return {m: {} for m in metrics}

    # The same read for a financial company (`moat_scoring_service.own_industry_peers`).
    def get_industry_benchmarks_with_n(self, industry, metrics, period_type="annual"):
        return {m: {} for m in metrics}

    def get_benchmarks(self, *a, **k):
        return {}

    def get_benchmark_values(self, *a, **k):
        return {}


@pytest.fixture(autouse=True)
def _no_live_benchmark_lookup(monkeypatch):
    """Autouse so a test added later cannot silently reopen the hole.

    ⚠️ Patch the SOURCE module, not the collector. All three call sites do a
    FUNCTION-SCOPED `from app.services.sector_benchmark_lookup import
    get_sector_benchmark_lookup` (collector lines 1202 / 1697 / 1998), so the name is
    resolved fresh from the source module on every call and never exists as a
    collector-module attribute. Patching the collector raises AttributeError — which is
    the correct, loud outcome, and precisely why `raising=False` must never be used to
    silence it: that is the bug this suite already shipped once.
    """
    import app.services.sector_benchmark_lookup as lookup_mod
    import app.services.moat_scoring_service as moat_mod

    monkeypatch.setattr(
        lookup_mod, "get_sector_benchmark_lookup", lambda: _StubBenchmarkLookup()
    )
    # `moat_scoring_service` binds the lookup at MODULE level, so it captured it at import
    # time and patching the source module above does not reach it. Measured: that alone
    # left 54 of the original 204 live calls in place, via `assemble_report` →
    # `score_moat_dimensions`. Two bindings of one function need two patches — there is
    # no single choke point. (It also bound `get_supabase`, for the grounded
    # `moat_intel_cache` tier retired 2026-10-02; that binding is gone with it.)
    monkeypatch.setattr(
        moat_mod, "get_sector_benchmark_lookup", lambda: _StubBenchmarkLookup()
    )
    # …and a THIRD binding shape: `MoatScoringService.__init__` captures
    # `self._lookup = get_sector_benchmark_lookup()` at CONSTRUCTION, and the service is
    # a module-level singleton. Once any earlier test has built it, it holds the real
    # lookup forever and patching the factory is inert. Reset the singleton so it is
    # rebuilt against the stub; monkeypatch restores it afterwards.
    monkeypatch.setattr(moat_mod, "_service_singleton", None)

    # Fourth binding, same shape: `IndustryMoatBenchmarkLookup.__init__` calls
    # `get_supabase()` and is ALSO a module singleton, reached from
    # `assemble_report` → `get_industry_moat_benchmark_lookup()`. Replace the singleton
    # outright rather than the factory, so construction never happens.
    import app.services.industry_moat_benchmark_service as imb_mod

    class _StubIndustryMoatLookup:
        def get_pillar_benchmarks(self, industry):
            return {}

    monkeypatch.setattr(imb_mod, "_lookup_singleton", _StubIndustryMoatLookup())


def _make_collected_data(
    *, ticker: str = "AAPL", persona: str = "warren_buffett"
) -> CollectedTickerData:
    """Build a CollectedTickerData with realistic-ish stub data, then
    let the collector compute metrics + sections from it."""
    coll = TickerReportDataCollector()
    out = CollectedTickerData(ticker=ticker, persona_key=persona)

    out.profile = {
        "companyName": "Apple Inc.",
        "exchangeShortName": "NASDAQ",
        "industry": "Consumer Electronics",
        "sector": "Technology",
        "mktCap": 3_500_000_000_000,
        "ceo": "Tim Cook",
        "image": "https://example.com/aapl.png",
        "fullTimeEmployees": 164000,
        "description": "Apple designs and sells consumer electronics, software, and services.",
    }
    out.quote = {
        "price": 230.0,
        "pe": 32.5,
        "yearLow": 165.0,
        "yearHigh": 250.0,
    }
    out.income = [
        {"calendarYear": 2024, "revenue": 391_000_000_000, "netIncome": 93_700_000_000, "operatingIncome": 114_000_000_000},
        {"calendarYear": 2023, "revenue": 383_000_000_000, "netIncome": 97_000_000_000, "operatingIncome": 110_000_000_000},
    ]
    out.balance = [
        {
            "totalAssets": 364_000_000_000,
            "totalLiabilities": 308_000_000_000,
            "totalCurrentAssets": 152_000_000_000,
            "totalCurrentLiabilities": 176_000_000_000,
            "retainedEarnings": -19_000_000_000,
            "totalDebt": 105_000_000_000,
            "cashAndCashEquivalents": 30_000_000_000,
        }
    ]
    out.cash_flow = [
        {
            "freeCashFlow": 109_000_000_000,
            "operatingCashFlow": 118_000_000_000,
            "commonStockRepurchased": -94_000_000_000,
        }
    ]
    out.ratios = [
        {
            "grossProfitMargin": 0.46,
            "netProfitMargin": 0.24,
            "operatingProfitMargin": 0.29,
            "returnOnEquity": 1.65,
            "returnOnAssets": 0.27,
            "priceEarningsRatio": 32.5,
            "priceToBookRatio": 50.0,
            "priceToSalesRatio": 9.0,
            "priceToFreeCashFlowsRatio": 32.0,
            "enterpriseValueOverEBITDA": 26.0,
            "debtEquityRatio": 1.87,
            "currentRatio": 0.86,
            "interestCoverage": 28.0,
        }
    ]
    out.estimates = [
        {"date": "2025-09-30", "estimatedRevenueAvg": 410_000_000_000, "estimatedEpsAvg": 7.20},
        {"date": "2026-09-30", "estimatedRevenueAvg": 440_000_000_000, "estimatedEpsAvg": 7.85},
        {"date": "2027-09-30", "estimatedRevenueAvg": 470_000_000_000, "estimatedEpsAvg": 8.50},
    ]
    out.historical = {
        "historical": [
            {"date": f"2026-04-{d:02d}", "close": 230 - d * 0.5} for d in range(1, 21)
        ]
    }
    out.news = []
    out.insider_trades = []
    out.segments_raw = []
    out.earnings_dates = []
    out.analyst_analysis = None
    out.holders_response = None

    coll._compute_metrics(out)
    coll._build_sections(out)
    return out


# ── Tests ─────────────────────────────────────────────────────────────


def test_assemble_report_with_stage_a_fallback_validates_pydantic():
    """Worst-case AI failure path: collector + stage_a_fallback() merge
    must still produce a Pydantic-valid TickerReportResponse."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    shell = stage_a_fallback()

    report = coll.assemble_report(out, shell)
    # Will raise pydantic.ValidationError on schema drift.
    TickerReportResponse.model_validate(report)


def test_assemble_report_top_level_keys_match_swift_codable():
    """Every top-level key in TickerReportAPIResponse (Swift) must be
    present in the assembled dict so JSONDecoder doesn't reject."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    report = coll.assemble_report(out, stage_a_fallback())

    expected = {
        "symbol", "company_name", "exchange", "logo_url", "live_date",
        "price_close_date",
        "agent", "quality_score", "executive_summary_text",
        "executive_summary_bullets", "core_thesis",
        "fundamental_metrics", "growth_chart", "profit_power",
        "overall_assessment", "revenue_forecast",
        "insider_data", "key_management", "price_action", "revenue_engine",
        "moat_competition", "macro_data", "wall_street_consensus",
        "hidden_market_signals",
        "critical_factors", "disclaimer_text",
    }
    missing = expected - set(report.keys())
    # `_scoring_inputs` is an INTERNAL scoring field: assemble_report still builds
    # it (the persona-rating input), but it's stripped from the iOS response
    # (patch_legacy_price_action / schema model_dump) and is NOT in the Swift
    # contract — so it's allowed as an extra key here, just not required.
    # `_grounding_free` is the INTERNAL provenance stamp (report_degradation.GROUNDING_FREE_KEY)
    # the cross-user cache readers require: set on EVERY assembled report, dropped by the
    # schema's model_dump, and never decoded by Swift (synthesized Decodable ignores it).
    extra = set(report.keys()) - expected - {"_scoring_inputs", "_grounding_free"}
    assert not missing, f"missing top-level keys: {missing}"
    assert not extra, f"unexpected top-level keys (would fail iOS decoder): {extra}"
    assert "_grounding_free" in report, "assemble_report must stamp every report"


def test_growth_chart_frozen_into_report_and_validates():
    """The rich Growth chart (parity with the free Growth chart) is frozen into
    the report and round-trips through GrowthResponse / TickerReportResponse —
    the shape iOS decodes. Absent growth_chart stays None (legacy-safe)."""
    from app.schemas.growth import GrowthResponse, GrowthDataPointSchema

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.growth_chart = GrowthResponse(
        symbol="AAPL",
        eps_annual=[GrowthDataPointSchema(
            period="2024", value=6.75, yoy_change_percent=10.1, sector_average_yoy=7.2)],
        eps_quarterly=[],
        revenue_annual=[GrowthDataPointSchema(
            period="2024", value=391_000_000_000.0, yoy_change_percent=2.1, sector_average_yoy=5.0)],
        revenue_quarterly=[],
        net_income_annual=[], net_income_quarterly=[],
        operating_profit_annual=[], operating_profit_quarterly=[],
        free_cash_flow_annual=[], free_cash_flow_quarterly=[],
    )
    report = coll.assemble_report(out, stage_a_fallback())

    # Frozen as a JSON-clean dict that validates back to GrowthResponse...
    assert isinstance(report["growth_chart"], dict)
    gc = GrowthResponse.model_validate(report["growth_chart"])
    assert gc.symbol == "AAPL"
    assert gc.revenue_annual[0].value == 391_000_000_000.0
    assert gc.eps_annual[0].yoy_change_percent == 10.1
    assert gc.eps_annual[0].sector_average_yoy == 7.2
    # ...and the full report validates with growth_chart coerced to the model.
    validated = TickerReportResponse.model_validate(report)
    assert validated.growth_chart is not None
    assert validated.growth_chart.revenue_annual[0].value == 391_000_000_000.0

    # Legacy-safe: no growth_chart → None, report still valid.
    out.growth_chart = None
    report2 = coll.assemble_report(out, stage_a_fallback())
    assert report2["growth_chart"] is None
    assert TickerReportResponse.model_validate(report2).growth_chart is None


def test_profit_power_frozen_into_report_and_validates():
    """The rich Profit Power chart (margins + per-margin sector medians) is frozen
    into the report and round-trips through ProfitPowerResponse / TickerReportResponse
    — the shape iOS decodes. Absent profit_power stays None (legacy-safe)."""
    from app.schemas.profit_power import (
        ProfitPowerResponse, ProfitPowerDataPointSchema,
    )

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.profit_power = ProfitPowerResponse(
        symbol="AAPL",
        annual=[ProfitPowerDataPointSchema(
            period="2024",
            gross_margin=46.2, operating_margin=31.5,
            fcf_margin=27.0, net_margin=25.3,
            sector_average_net_margin=18.4,
            sector_average_gross_margin=38.0,
            sector_average_operating_margin=22.1,
            sector_average_fcf_margin=12.0,
        )],
        quarterly=[],
        peer_group_level="industry",
    )
    report = coll.assemble_report(out, stage_a_fallback())

    # Frozen as a JSON-clean dict that validates back to ProfitPowerResponse...
    assert isinstance(report["profit_power"], dict)
    pp = ProfitPowerResponse.model_validate(report["profit_power"])
    assert pp.symbol == "AAPL"
    assert pp.annual[0].fcf_margin == 27.0
    assert pp.annual[0].sector_average_fcf_margin == 12.0
    assert pp.annual[0].sector_average_gross_margin == 38.0
    # peer_group_level drives the iOS "Industry Avg" vs "Sector Avg" label.
    assert pp.peer_group_level == "industry"
    # ...and the full report validates with profit_power coerced to the model.
    validated = TickerReportResponse.model_validate(report)
    assert validated.profit_power is not None
    assert validated.profit_power.annual[0].net_margin == 25.3

    # Legacy-safe: no profit_power → None, report still valid.
    out.profit_power = None
    report2 = coll.assemble_report(out, stage_a_fallback())
    assert report2["profit_power"] is None
    assert TickerReportResponse.model_validate(report2).profit_power is None


def test_fundamental_cards_carry_peer_group_level():
    """All 4 fundamental cards carry the ticker-wide peer_group_level
    ("industry"/"sector") that labels the "vs ___ average" footnote + drill-down
    legend on iOS. Optional → legacy reports omit it (None)."""
    from app.services.agents.ticker_report_data_collector import (
        _build_fundamental_metrics_from_snapshots,
    )
    from app.schemas.ticker_report import DeepDiveMetricCardResponse

    cards = _build_fundamental_metrics_from_snapshots(
        profitability=None, growth=None, valuation=None, health=None,
        peer_group_level="industry",
    )
    assert len(cards) == 4
    for c in cards:
        assert c["peer_group_level"] == "industry"
        # Validates against the response schema iOS decodes.
        DeepDiveMetricCardResponse.model_validate(c)

    # Default (legacy-safe) → None on every card.
    legacy = _build_fundamental_metrics_from_snapshots(
        profitability=None, growth=None, valuation=None, health=None,
    )
    assert all(c["peer_group_level"] is None for c in legacy)
    assert DeepDiveMetricCardResponse.model_validate(legacy[0]).peer_group_level is None


def test_pros_cons_capped_at_five():
    """Even if the AI returns 7 bull_case bullets, assemble_report truncates
    to 5 — the signal-driven thesis count tops out at the UI's 2-5 range."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    shell = stage_a_fallback()
    shell["core_thesis"] = {
        "bull_case": [f"bull {i}" for i in range(7)],
        "bear_case": [f"bear {i}" for i in range(6)],
    }
    report = coll.assemble_report(out, shell)
    assert len(report["core_thesis"]["bull_case"]) <= 5
    assert len(report["core_thesis"]["bear_case"]) <= 5


def test_thesis_bullets_label_insider_activity():
    """A Bull/Bear thesis bullet that cites insider buy/sell counts must say
    "insider". The bullets render with NO section header, so "55 sells vs 1 buy
    in 12 months" is unreadable — it could be insiders, institutions, congress,
    or analysts. The synthesis prompt asks the model to label it but the model
    doesn't reliably comply (and a leading "Insider:" prefix is stripped by
    _post_process), so BOTH sanitizers enforce the label deterministically.
    A different source that also has buyers/sellers must NOT be relabeled."""
    from app.services._insider_common import ensure_insider_label
    from app.services.agents.ticker_report_data_collector import _sanitize_thesis
    from app.services.agents.narrative_prompts import _clean_thesis_points

    # The reported bug: an unlabeled insider sell/buy bullet is labeled INLINE
    # (a prefix wouldn't survive _post_process), without disturbing the numbers.
    fixed = ensure_insider_label("55 sells ($1.9B) vs 1 buy ($112K) in 12 months.")
    assert fixed == "55 insider sells ($1.9B) vs 1 buy ($112K) in 12 months."

    # Already-labeled bullets are left untouched (idempotent).
    assert ensure_insider_label("55 insider sells vs 1 buy") == "55 insider sells vs 1 buy"
    assert (
        ensure_insider_label("Insiders sold 9.1M shares vs 1 buy")
        == "Insiders sold 9.1M shares vs 1 buy"
    )

    # A DIFFERENT source that also has buyers/sellers must not be mislabeled.
    for other in (
        "Congress: 3 sells vs 1 buy in 12 months",
        "Institutions: 40 sellers vs 12 buyers last quarter",
        "Hedge funds: 5 sells vs 2 buys",
    ):
        assert ensure_insider_label(other) == other

    # Non buy/sell bullets are untouched.
    assert (
        ensure_insider_label("Debt-to-Equity 3.63 vs sector 0.26")
        == "Debt-to-Equity 3.63 vs sector 0.26"
    )

    # Both sanitizers carry the label through; non-insider bullets pass clean.
    san = _sanitize_thesis({
        "bull_case": ["ROE 50.38% (4.00x sector avg) shows capital efficiency"],
        "bear_case": ["55 sells ($1.9B) vs 1 buy ($112K) in 12 months."],
    })
    assert "insider" in san["bear_case"][0].lower()
    assert san["bull_case"] == ["ROE 50.38% (4.00x sector avg) shows capital efficiency"]

    cleaned = _clean_thesis_points(["55 sells ($1.9B) vs 1 buy ($112K) in 12 months."])
    assert cleaned and "insider" in cleaned[0].lower()


def test_narrative_jobs_build_without_error_for_fallback_shell():
    """Stage B job builder must walk an assembled fallback report
    without KeyError or AttributeError."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    report = coll.assemble_report(out, stage_a_fallback())
    persona = get_persona_config("warren_buffett")
    evidence = build_financial_context(out)

    jobs = build_narrative_jobs(persona, evidence, report)
    assert len(jobs) > 0, "expected some narrative jobs in the fallback path"
    for j in jobs:
        assert isinstance(j.prompt, str) and len(j.prompt) > 50
        assert callable(j.apply)


def test_moat_dimensions_carry_source_tier(monkeypatch):
    """Each pillar must report `source` ∈ {deterministic, grounded,
    ai_legacy} so iOS can show provenance separately from confidence.
    Regression guard for the September 2025 bug where the field was
    silently dropped by Pydantic before being added to the schema.

    2026-10-28: a pillar neither tier scored is DROPPED (never a fabricated 0.0), so this
    builds a radar with BOTH tiers — two deterministic pillars (one against a real industry
    0.0 peer) and three Stage A pillars — and checks every field iOS decodes, plus
    `peer_source` and the block's `model_version`, survives the response schema."""
    import app.services.industry_moat_benchmark_service as imb_mod
    import app.services.moat_scoring_service as moat_mod

    scores = moat_mod.MoatScores()
    for name in moat_mod.PILLAR_ORDER:
        resolved = name in (moat_mod.PILLAR_COST, moat_mod.PILLAR_BRAND)
        scores[name] = moat_mod.PillarResult(
            name=name, score=6.0 if resolved else None,
            confidence="medium" if resolved else "low",
        )
    monkeypatch.setattr(moat_mod, "score_moat_dimensions", lambda **_k: scores)

    class _Peers:
        def get_pillar_benchmarks(self, industry):
            return {moat_mod.PILLAR_COST: 0.0}

    monkeypatch.setattr(imb_mod, "_lookup_singleton", _Peers())
    shell = stage_a_fallback()
    shell["moat_competition"]["dimensions"] = [
        {"name": n, "score": 3.0, "peer_score": 0.0 if n == moat_mod.PILLAR_SWITCHING else 6.0}
        for n in moat_mod.PILLAR_ORDER
        if n not in (moat_mod.PILLAR_COST, moat_mod.PILLAR_BRAND)
    ]
    report = TickerReportDataCollector().assemble_report(_make_collected_data(), shell)
    dims = report["moat_competition"]["dimensions"]
    assert [d["name"] for d in dims] == list(moat_mod.PILLAR_ORDER)
    by_name = {d["name"]: d for d in dims}
    assert by_name[moat_mod.PILLAR_COST]["source"] == "deterministic"
    assert by_name[moat_mod.PILLAR_COST]["peer_source"] == "industry"
    assert by_name[moat_mod.PILLAR_COST]["peer_score"] == 0.0
    assert by_name[moat_mod.PILLAR_BRAND]["peer_source"] == "baseline"
    assert by_name[moat_mod.PILLAR_NETWORK]["source"] == "ai_legacy"
    assert by_name[moat_mod.PILLAR_NETWORK]["peer_source"] == "ai_estimate"
    assert by_name[moat_mod.PILLAR_SWITCHING]["peer_source"] == "baseline"   # AI's 0.0
    valid_sources = {"deterministic", "grounded", "ai_legacy"}
    valid_peer_sources = {"industry", "ai_estimate", "baseline"}
    for d in dims:
        assert d["source"] in valid_sources, d
        assert d["peer_source"] in valid_peer_sources, d
        # iOS MoatDimensionDTO: name String, score Double, peerScore non-optional Double.
        assert isinstance(d["name"], str) and isinstance(d["score"], float)
        assert isinstance(d["peer_score"], float)
    dumped = TickerReportResponse.model_validate(report).model_dump()["moat_competition"]
    assert dumped["model_version"] == moat_mod.SCORER_VERSION
    assert [d["peer_source"] for d in dumped["dimensions"]] == [d["peer_source"] for d in dims]
    assert all(isinstance(d["peer_score"], float) for d in dumped["dimensions"])


def test_revenue_forecast_carries_insight_field():
    """Future Forecast gained a Stage-B `insight` (the "why" narrative).
    The assembled dict must always carry the key (seeded by the collector
    partial), the job builder must emit a `revenue_forecast_insight` job
    targeting it, and a populated insight must validate against
    RevenueForecastResponse so the iOS RevenueForecastDTO decode can't crash."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    report = coll.assemble_report(out, stage_a_fallback())

    rf = report["revenue_forecast"]
    assert "insight" in rf, "revenue_forecast must always carry the `insight` key"

    # The Stage-B job that fills it must exist and target revenue_forecast.
    persona = get_persona_config("warren_buffett")
    evidence = build_financial_context(out)
    jobs = build_narrative_jobs(persona, evidence, report)
    insight_jobs = [j for j in jobs if j.label == "revenue_forecast_insight"]
    assert len(insight_jobs) == 1, "expected exactly one revenue_forecast_insight job"

    # Stage B mutates the assembled report in place — applying the job's
    # value must land on this dict, and a populated insight stays valid.
    insight_jobs[0].apply("Revenue compounds ~15% on cloud demand; EPS faster on leverage.")
    assert rf["insight"].startswith("Revenue compounds")
    RevenueForecastResponse.model_validate(rf)


def test_annual_timeline_na_row_validates_and_keeps_ios_keys():
    """A forecast year FMP only partly covered emits an "N/A" eps_label + None
    analyst/YoY on the annual_timeline row (never a $0 or a dropped field). That
    worst-case row must still validate against RevenueForecastResponse AND expose
    every key the iOS RevenueProjection decoder reads — a missing key or a wrong
    type ships as a Future Forecast decode crash."""
    income = [{"date": "2024-12-31", "revenue": 10_000_000_000, "epsDiluted": 2.0}]
    estimates = [
        {"date": "2025-12-31", "revenueAvg": 11_000_000_000, "epsAvg": 2.2,
         "numAnalystsRevenue": 7, "numAnalystsEps": 6},
        {"date": "2026-12-31", "revenueAvg": 12_000_000_000},  # no EPS / no analyst counts
    ]
    timeline = _build_annual_timeline(income, estimates)

    # Every row carries the full key set the iOS RevenueProjection decodes.
    ios_keys = {
        "period", "revenue", "revenue_label", "revenue_yoy_pct",
        "eps", "eps_label", "eps_yoy_pct",
        "revenue_analyst_count", "eps_analyst_count", "is_forecast",
    }
    for row in timeline:
        assert ios_keys <= set(row.keys()), f"missing keys on {row.get('period')}"

    rf = {
        "cagr": 0.0,
        "eps_growth": 0.0,
        "management_guidance": "maintained",
        "projections": [],
        "annual_timeline": timeline,
        "timeline_prices": _build_timeline_prices(
            {"historical": [{"date": "2024-06-28", "close": 190.0}]}, timeline
        ),
    }
    model = RevenueForecastResponse.model_validate(rf)  # must not raise

    na = next(r for r in model.annual_timeline if r.period == "2026")
    assert na.eps_label == "N/A"
    assert na.eps == 0.0
    assert na.eps_yoy_pct is None
    assert na.eps_analyst_count is None and na.revenue_analyst_count is None


def test_critical_factors_capped_at_five():
    """'never more than 5' — even if Stage A returns 7 critical_factors,
    assemble_report truncates to 5 before Stage B fans out narrative jobs."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    shell = stage_a_fallback()
    shell["critical_factors"] = [
        {"title": f"Factor {i}", "severity": "medium", "description": "", "watch": ""}
        for i in range(7)
    ]
    report = coll.assemble_report(out, shell)
    assert len(report["critical_factors"]) <= 5


def test_critical_factors_carry_watch_action():
    """Each critical factor gains a forward-looking `watch` line written by a
    `critical_factor_watch_*` Stage-B job; a populated watch validates against
    CriticalFactorResponse so the iOS CriticalFactorDTO decode can't crash."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    shell = stage_a_fallback()
    shell["critical_factors"] = [
        {"title": "Free Cash Flow", "severity": "high", "description": "", "watch": ""},
        {"title": "Valuation", "severity": "medium", "description": "", "watch": ""},
    ]
    report = coll.assemble_report(out, shell)

    persona = get_persona_config("warren_buffett")
    evidence = build_financial_context(out)
    jobs = build_narrative_jobs(persona, evidence, report)
    watch_jobs = [j for j in jobs if j.label.startswith("critical_factor_watch_")]
    assert len(watch_jobs) == len(report["critical_factors"]), (
        "expected one critical_factor_watch_* job per factor"
    )

    # Populate one factor end-to-end; watch is optional/nullable but must stay
    # Pydantic-valid when present.
    cf = report["critical_factors"][0]
    cf["watch"] = "Next earnings — is operating cash flow catching up to capex?"
    CriticalFactorResponse.model_validate(cf)


def test_executive_summary_bullets_removed_emits_empty():
    """The Executive Summary is now a general overview paragraph; its category
    bullets were removed (the specifics moved to Bull/Bear). assemble_report
    must always emit an empty list — even if a legacy shell carried bullets —
    so the response contract / iOS decode stays stable and nothing renders."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    shell = stage_a_fallback()
    shell["executive_summary_bullets"] = [
        {"category": "Risk", "sentiment": "negative", "text": "legacy bullet"}
    ]
    report = coll.assemble_report(out, shell)
    assert report["executive_summary_bullets"] == []


def test_narrative_fallbacks_keep_pydantic_valid():
    """If every Stage B call fails, applying job.fallback_value on each
    one must leave the report still Pydantic-valid."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    report = coll.assemble_report(out, stage_a_fallback())
    persona = get_persona_config("warren_buffett")
    evidence = build_financial_context(out)
    for j in build_narrative_jobs(persona, evidence, report):
        j.apply(j.fallback_value)
    TickerReportResponse.model_validate(report)


def test_price_action_carries_ground_truth_fields():
    """price_action must include change_pct/direction/window_label/tag so
    iOS renders the same direction the AI narrative was grounded in.
    Without these the Stage B prompt can write 'dip' against a +12% chart."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    report = coll.assemble_report(out, stage_a_fallback())
    pa = report["price_action"]
    assert "change_pct" in pa, "iOS PriceActionDTO requires change_pct"
    assert "direction" in pa, "iOS PriceActionDTO requires direction"
    assert "window_label" in pa, "iOS PriceActionDTO requires window_label"
    assert "tag" in pa, "iOS PriceActionDTO requires tag"
    assert pa["direction"] in {"up", "down", "flat"}, (
        f"direction must be up/down/flat, got {pa['direction']!r}"
    )
    assert isinstance(pa["change_pct"], (int, float))
    assert isinstance(pa["window_label"], str) and pa["window_label"]
    assert isinstance(pa["tag"], str) and pa["tag"]
    # _news_headlines is Pydantic-ignored — must not leak into the serialized response.
    assert "_news_headlines" not in TickerReportResponse.model_validate(
        report
    ).price_action.model_dump()


# ── Capital Allocation block parity ───────────────────────────────────


def _make_signal_of_confidence(
    *, share_count_change: float = 3.7
) -> SignalOfConfidenceResponse:
    """Two quarters of rising shares (a 'Diluting' story like Oracle) + the
    T12M summary, mirroring what SignalOfConfidenceService produces."""
    points = [
        SignalOfConfidenceDataPointSchema(
            period="Q2 '23",
            dividend_yield=0.90,
            buyback_yield=0.40,
            dividend_amount=900.0,
            buyback_amount=400.0,
            shares_outstanding=1000.0,
        ),
        SignalOfConfidenceDataPointSchema(
            period="Q2 '25",
            dividend_yield=0.93,
            buyback_yield=0.50,
            dividend_amount=950.0,
            buyback_amount=500.0,
            shares_outstanding=1037.0,
        ),
    ]
    return SignalOfConfidenceResponse(
        symbol="ORCL",
        data_points=points,
        summary=SignalOfConfidenceSummarySchema(
            total_yield=1.43,
            dividend_yield=0.93,
            buyback_yield=0.50,
            share_count_change=share_count_change,
            # Source of truth for the buyback verdict — see SignalOfConfidenceSummarySchema.
            buyback_status="Diluting",
        ),
        dividend_info=DividendInfoSchema(
            ex_dividend_date="2025-04-10",
            payment_date="2025-04-24",
            five_year_avg_yield=1.0,
            status="Low",
            buyback_status="Diluting",
        ),
    )


def test_capital_allocation_block_forwards_data_points():
    """The Insider & Management capital-allocation card now carries the
    per-quarter `data_points` series so iOS can draw the dilution mini-chart
    and label the share-count window. The block must forward each point with
    the 8 keys the iOS SignalOfConfidenceDataPointDTO decodes (P19 added
    `cash_flow_reported`; 2026-10-05 added the Optional `market_cap`, the yields'
    denominator the Capital view scales against) plus `covers_six_months` (2026-12-20,
    optional on iOS: the yield caption), preserve oldest→newest order, and
    validate against CapitalAllocationResponse — drift here is a JSONDecoder crash on
    the report screen."""
    block = _build_capital_allocation_block(_make_signal_of_confidence())

    assert block is not None
    # Summary fields still present (unchanged contract)
    assert block["buyback_status"] == "Diluting"
    assert block["share_count_change"] == 3.7

    dps = block["data_points"]
    assert isinstance(dps, list) and len(dps) == 2
    expected_keys = {
        "period", "dividend_yield", "buyback_yield",
        "dividend_amount", "buyback_amount", "shares_outstanding",
        "cash_flow_reported", "market_cap", "covers_six_months",
        # 2026-12-21, optional on iOS: the newest count is the chart-only EPS estimate.
        "shares_estimated",
    }
    for dp in dps:
        assert set(dp.keys()) == expected_keys
        assert dp["covers_six_months"] is None
        assert dp["shares_estimated"] is None
        # The cash fields stay non-null floats: shipped iOS decodes them as `Double`.
        for key in ("dividend_yield", "buyback_yield", "dividend_amount", "buyback_amount"):
            assert isinstance(dp[key], float), (key, dp[key])
        assert dp["cash_flow_reported"] is True
        # Optional on BOTH sides (iOS `Double?`): null, or a positive cap — never 0.
        assert dp["market_cap"] is None or (
            isinstance(dp["market_cap"], float) and dp["market_cap"] > 0
        ), dp["market_cap"]
    # oldest → newest preserved (drives the window label + chart x-axis)
    assert dps[0]["period"] == "Q2 '23"
    assert dps[-1]["period"] == "Q2 '25"

    # Whole block must Pydantic-validate (list-of-dicts coerces to the schema).
    model = CapitalAllocationResponse.model_validate(block)
    assert len(model.data_points) == 2
    assert model.data_points[-1].shares_outstanding == 1037.0


def test_capital_allocation_block_forwards_a_flagged_interior_point():
    """P19: a quarter with no cash-flow row (an interior vendor gap) keeps its point for
    the share line, with 0.0 PLACEHOLDERS (non-null: shipped iOS decodes `Double`) and
    `cash_flow_reported: False` — the block must forward the flag, not drop or flip it."""
    soc = _make_signal_of_confidence()
    gap = SignalOfConfidenceDataPointSchema(
        period="Q2 '24",
        dividend_yield=0.0,
        buyback_yield=0.0,
        dividend_amount=0.0,
        buyback_amount=0.0,
        shares_outstanding=1020.0,
        cash_flow_reported=False,
    )
    soc = soc.model_copy(update={"data_points": [soc.data_points[0], gap, soc.data_points[1]]})
    block = _build_capital_allocation_block(soc)

    dps = block["data_points"]
    assert [d["period"] for d in dps] == ["Q2 '23", "Q2 '24", "Q2 '25"]
    assert [d["cash_flow_reported"] for d in dps] == [True, False, True]
    flagged = dps[1]
    for key in ("dividend_yield", "buyback_yield", "dividend_amount", "buyback_amount"):
        assert flagged[key] == 0.0 and isinstance(flagged[key], float), (key, flagged[key])
    assert flagged["shares_outstanding"] == 1020.0
    # The newest point (the report's "Buybacks" header) is untouched.
    assert dps[-1]["buyback_amount"] == 500.0

    model = CapitalAllocationResponse.model_validate(block)
    assert [p.cash_flow_reported for p in model.data_points] == [True, False, True]
    # Round-trip through JSON (the stored-report path) keeps the flag.
    again = CapitalAllocationResponse.model_validate_json(model.model_dump_json())
    assert again.data_points[1].cash_flow_reported is False


def test_capital_allocation_block_none_when_no_signal():
    """No Signal of Confidence → None so iOS hides the whole card (and the
    schema's data_points default stays an empty list, never None)."""
    assert _build_capital_allocation_block(None) is None
    assert CapitalAllocationResponse(
        buyback_status="Low", dividend_status="Fair",
        dividend_yield=0.0, buyback_yield=0.0,
        total_yield=0.0, share_count_change=0.0,
    ).data_points == []


# ── Insider trend chart + recent transactions parity ──────────────────


def test_assemble_report_forwards_insider_flow_and_transactions():
    """The Insider section carries the insider flow series + a recent-trade list,
    reused from holders_response (same source as the Holders tab). assemble_report
    forwards them with the keys iOS decodes (SmartMoneyDataDTO / InsiderActivityDTO),
    KEEPS the price line and forwards the daily series AS-IS — windowing it to the
    trailing 365 days is the source's job (holders_service._build_insider_smart_money,
    covered by test_build_insider_smart_money_windows_daily_prices), so the report
    path is a pure forwarder and must NOT re-trim. It still WINDOWS the trades to the
    365-day cutoff (the Insider table + flow chart), keeps ALL in-window informative
    trades newest-first (no cap, so a counted buy is never hidden), and stays
    Pydantic-valid. None-safe when holders are absent."""
    from datetime import datetime, timezone, timedelta
    from app.schemas.holders import (
        HoldersResponse,
        SmartMoneyDataSchema,
        SmartMoneyFlowDataPointSchema,
        StockPriceDataPointSchema,
        DailyPricePointSchema,
        RecentActivitiesSchema,
        InsiderActivitiesDataSchema,
        InsiderActivitySchema,
    )

    now = datetime.now(timezone.utc)

    def _d(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d")

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    activities = [
        # 12 recent in-window sells (newest-first dates)
        *[
            InsiderActivitySchema(
                name=f"Insider {i}", title="Officer", date=_d(10 + i),
                change_in_millions=-0.01, transaction_type="Informative Sell",
                price_at_transaction=160.5,
            )
            for i in range(12)
        ],
        # an older-but-in-window BUY — would have been pushed off a top-10 cap,
        # which is exactly the bug this windowing+uncapping fixes.
        InsiderActivitySchema(
            name="Director Buyer", title="Director", date=_d(200),
            change_in_millions=0.0005, transaction_type="Informative Buy",
            price_at_transaction=233.87,
        ),
        # a trade OUTSIDE the 365-day window — must be dropped.
        InsiderActivitySchema(
            name="Ancient Seller", title="Officer", date=_d(400),
            change_in_millions=-5.0, transaction_type="Informative Sell",
            price_at_transaction=90.0,
        ),
    ]
    out.holders_response = HoldersResponse(
        symbol="AAPL",
        insider_data=SmartMoneyDataSchema(
            tab="Insider",
            price_data=[
                StockPriceDataPointSchema(month="12/2025", price=160.0),
                StockPriceDataPointSchema(month="01/2026", price=165.0),
            ],
            daily_prices=[
                # In production the source (_build_insider_smart_money) already
                # windows these to 365d; this out-of-window 400-day point is here
                # only to prove the report path forwards as-is and does NOT re-trim.
                DailyPricePointSchema(date=_d(400), price=120.0),
                DailyPricePointSchema(date=_d(200), price=150.0),
                DailyPricePointSchema(date=_d(5), price=165.0),
            ],
            flow_data=[
                SmartMoneyFlowDataPointSchema(month="12/2025", buy_volume=0.0, sell_volume=0.015),
                SmartMoneyFlowDataPointSchema(month="01/2026", buy_volume=0.5, sell_volume=0.0),
            ],
        ),
        recent_activities=RecentActivitiesSchema(
            insider_activities=InsiderActivitiesDataSchema(activities=activities),
        ),
    )

    report = coll.assemble_report(out, stage_a_fallback())
    insider = report["insider_data"]

    # Flow series forwarded with the iOS-decoded keys. The price line is KEPT
    # (the report overlays price on the bars, like the Holders tab) and the daily
    # series is forwarded AS-IS — the report path adds no windowing of its own
    # (that's the source's job; see test_build_insider_smart_money_windows_daily_
    # prices). All three input points survive, including the out-of-window one.
    flow = insider["insider_flow"]
    assert flow is not None
    assert {"month", "buy_volume", "sell_volume"} <= set(flow["flow_data"][0].keys())
    assert flow["price_data"], "monthly price line forwarded (was stripped before)"
    assert len(flow["daily_prices"]) == 3  # all points forwarded, none re-trimmed
    assert any(p["date"] == _d(400) for p in flow["daily_prices"])  # not windowed here

    # Recent trades: windowed to 365d (the 400-day trade dropped), uncapped,
    # newest-first, and the in-window BUY survives (never hidden by a cap).
    recent = insider["recent_transactions"]
    assert recent is not None
    acts = recent["activities"]
    assert len(acts) == 13  # 12 sells + 1 buy; the 400-day-old sell excluded
    cutoff = _d(365)
    assert all(a["date"] >= cutoff for a in acts)
    assert any(a["transaction_type"] == "Informative Buy" for a in acts)
    assert [a["date"] for a in acts] == sorted(
        (a["date"] for a in acts), reverse=True
    )
    assert {
        "name", "title", "date", "change_in_millions",
        "transaction_type", "price_at_transaction",
    } <= set(acts[0].keys())

    # Whole report still validates against the iOS contract.
    TickerReportResponse.model_validate(report)

    # None-safe: no holders_response → blocks omitted (schema defaults to None).
    bare = coll.assemble_report(_make_collected_data(), stage_a_fallback())
    assert bare["insider_data"].get("insider_flow") is None
    assert bare["insider_data"].get("recent_transactions") is None


def test_an_all_zero_insider_flow_is_not_shipped():
    """holders always emits 13 month buckets, so attaching any non-empty series shipped a
    chart of zero bars on a fabricated ±1M axis, and kept iOS's "no insider transactions"
    empty state unreachable (NYAX, 2026-10-03). Gated on the VOLUMES: `has_activity`
    defaults to True on the schema, so a row built without the flag would read as active."""
    from app.schemas.holders import (
        HoldersResponse, SmartMoneyDataSchema, SmartMoneyFlowDataPointSchema,
    )

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.holders_response = HoldersResponse(
        symbol="AAPL",
        insider_data=SmartMoneyDataSchema(
            tab="Insider",
            flow_data=[SmartMoneyFlowDataPointSchema(month=f"{m:02d}/2026", buy_volume=0.0,
                                                     sell_volume=0.0) for m in range(1, 13)],
        ),
    )
    report = coll.assemble_report(out, stage_a_fallback())
    assert report["insider_data"].get("insider_flow") is None
    TickerReportResponse.model_validate(report)


def test_an_unavailable_insider_section_round_trips_and_ships_no_chart():
    """A FAILED insider fetch reaches iOS as `unavailable: true` (Optional on both sides),
    never as a measured "Buys 0 / Neutral"; no chart or list from a separate holders fetch
    sits beside it, and the key insight is not the model's words about missing data."""
    from app.schemas.holders import (
        HoldersResponse, SmartMoneyDataSchema, SmartMoneyFlowDataPointSchema,
    )
    from app.services.agents.ticker_report_data_collector import _build_insider_sections

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.insider_data_partial, out.insider_vital_partial = _build_insider_sections([], unavailable=True)
    out.holders_response = HoldersResponse(
        symbol="AAPL",
        insider_data=SmartMoneyDataSchema(
            tab="Insider",
            flow_data=[SmartMoneyFlowDataPointSchema(month="01/2026", buy_volume=0.5, sell_volume=0.0)],
        ),
    )
    ai = stage_a_fallback()
    ai["insider_analysis"] = {"key_insight": "Insiders were not buying.", "ownership_note": None}
    report = coll.assemble_report(out, ai)
    insider = report["insider_data"]
    assert insider["unavailable"] is True
    assert insider.get("insider_flow") is None and insider.get("recent_transactions") is None
    validated = TickerReportResponse.model_validate(report)
    assert validated.insider_data.unavailable is True
    measured = TickerReportResponse.model_validate(
        coll.assemble_report(_make_collected_data(), stage_a_fallback())
    )
    assert measured.insider_data.unavailable is None


def test_build_insider_smart_money_windows_daily_prices():
    """The Holders Insider chart overlays a price line on buy/sell bars that span
    the trailing 365 days. The raw daily series spans ~2 years (sized for the
    hedge-fund chart), so _build_insider_smart_money must window the daily series
    to the SAME 365-day cutoff as the bars — otherwise the 2-year line stretched
    over 13-month bars sits each bar under the wrong date (misreading "did insiders
    sell into strength or weakness?"). The price line's left edge must land ~12
    months ago, not ~2 years."""
    from datetime import datetime, timezone, timedelta
    from app.services.holders_service import HoldersService
    from app.schemas.holders import DailyPricePointSchema

    now = datetime.now(timezone.utc)

    def _d(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d")

    # Bypass __init__ (which wires the FMP + Supabase clients) — the method under
    # test is a pure transform that touches neither.
    svc = HoldersService.__new__(HoldersService)

    daily = [
        DailyPricePointSchema(date=_d(740), price=90.0),   # ~2yr — must be trimmed
        DailyPricePointSchema(date=_d(400), price=120.0),  # >365d — must be trimmed
        DailyPricePointSchema(date=_d(360), price=150.0),  # inside window — kept
        DailyPricePointSchema(date=_d(5), price=165.0),    # recent — kept
    ]

    sm = svc._build_insider_smart_money(
        insider_trades=[], monthly_prices={}, daily_prices=daily,
    )

    cutoff = _d(365)
    assert sm.daily_prices, "in-window daily points survive"
    assert all(dp.date >= cutoff for dp in sm.daily_prices)
    assert len(sm.daily_prices) == 2  # the 740- and 400-day points trimmed
    # Left edge of the price line ≈ 12 months ago (matching the leftmost bar),
    # not ~2 years — the whole point of the fix.
    assert min(dp.date for dp in sm.daily_prices) == _d(360)


def test_build_congress_smart_money_windows_daily_prices():
    """The Holders Congress chart (same SmartMoneyFlowChart molecule as Insider)
    overlays a price line on buy/sell bars that span the trailing 12 months. The
    raw daily series spans ~2 years (sized for the hedge-fund chart, which keeps
    the full series), so _build_congress_smart_money must window the daily series
    to the SAME span as the bars — the first day of the oldest of the 13 month
    keys — otherwise the 2-year line stretched over 13-month bars sits each bar
    under the wrong date. Mirrors test_build_insider_smart_money_windows_daily_
    prices; the hedge-fund tab legitimately keeps the full series and is untouched."""
    from datetime import datetime, timezone, timedelta
    from app.services.holders_service import HoldersService
    from app.schemas.holders import DailyPricePointSchema

    now = datetime.now(timezone.utc)

    def _d(days_ago: int) -> str:
        return (now - timedelta(days=days_ago)).strftime("%Y-%m-%d")

    # Bypass __init__ (which wires the FMP + Supabase clients) — the method under
    # test is a pure transform that touches neither.
    svc = HoldersService.__new__(HoldersService)

    # The cutoff the production code computes: first day of the oldest of the 13
    # month keys (month-aligned, so it lands ~365–396 days ago depending on the
    # day-of-month). Test offsets keep a comfortable margin from that boundary.
    month_keys = svc._generate_month_keys(13)
    o_month, o_year = month_keys[0].split("/")
    cutoff_str = f"{o_year}-{o_month}-01"

    daily = [
        DailyPricePointSchema(date=_d(740), price=90.0),   # ~2yr — must be trimmed
        DailyPricePointSchema(date=_d(400), price=120.0),  # >13mo — must be trimmed
        DailyPricePointSchema(date=_d(200), price=150.0),  # inside window — kept
        DailyPricePointSchema(date=_d(5), price=165.0),    # recent — kept
    ]

    sm = svc._build_congress_smart_money(
        senate_trades=[], house_trades=[], monthly_prices={}, daily_prices=daily,
    )

    assert sm.tab == "Congress"
    assert sm.daily_prices, "in-window daily points survive"
    assert all(dp.date >= cutoff_str for dp in sm.daily_prices)
    assert len(sm.daily_prices) == 2  # the 740- and 400-day points trimmed
    # Left edge of the price line lands within the trailing 12 months (matching
    # the leftmost bar), not ~2 years — the whole point of the fix.
    assert min(dp.date for dp in sm.daily_prices) == _d(200)
    assert len(sm.flow_data) == 13, "365 days touch up to 13 calendar months"


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_every_persona_has_narrative_lens(persona_key):
    """Phase 2 added narrative_lens — each persona must populate it."""
    p = get_persona_config(persona_key)
    assert p.narrative_lens, f"{persona_key} missing narrative_lens"
    assert len(p.narrative_lens) >= 20, (
        f"{persona_key} narrative_lens too short to give meaningful voice"
    )


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_every_persona_has_style_fields(persona_key):
    """Each persona must carry the structured style fields that drive BOTH the
    style-fit score (persona_scoring) and the narrative lens directives
    (narrative_prompts). An empty field silently collapses a persona back to
    generic behavior, so pin them."""
    p = get_persona_config(persona_key)
    assert p.key_metrics, f"{persona_key} missing key_metrics"
    assert p.bull_priority, f"{persona_key} missing bull_priority"
    assert p.bear_priority, f"{persona_key} missing bear_priority"
    assert p.red_flags, f"{persona_key} missing red_flags"
    assert p.score_rules and len(p.score_rules) >= 40, (
        f"{persona_key} score_rules too short to steer the score"
    )
    # The bias block must be wired into the system prompt, AFTER the identity rule.
    assert p.system_prompt.startswith("CRITICAL IDENTITY RULE"), persona_key
    assert "HOW TO BIAS YOUR VERDICT" in p.system_prompt, persona_key


def test_style_signals_nested_under_scoring_inputs_and_stripped():
    """The persona style-fit raw signals live nested INSIDE _scoring_inputs
    (never a new top-level key, which would break the iOS decoder) and are
    stripped from the serialized response by model_dump — mirroring the
    _scoring_inputs / _news_headlines strip."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    report = coll.assemble_report(out, stage_a_fallback())

    assert "_style_signals" not in report, "_style_signals must NOT be a top-level key"
    assert "_style_signals" in report.get("_scoring_inputs", {}), (
        "_style_signals must be nested inside _scoring_inputs"
    )

    dumped = TickerReportResponse.model_validate(report).model_dump()
    blob = json.dumps(dumped, default=str)
    assert "_style_signals" not in blob, "_style_signals leaked into the iOS response"
    assert "_scoring_inputs" not in blob, "_scoring_inputs leaked into the iOS response"


# ── Error contract tests ──────────────────────────────────────────────


def test_make_error_response_matches_ios_decoder_shape():
    """iOS APIErrorResponse decodes {error_code, message, user_message,
    action?, details?}. The structured error helper must emit exactly
    those keys at the body root."""
    resp = make_error_response(
        ErrorCode.FMP_RATE_LIMITED,
        message="FMP returned 429 on /quote",
        details={"ticker": "AAPL", "step": "collector"},
    )
    body = json.loads(resp.body.decode())
    assert set(body.keys()) == {
        "error_code", "message", "user_message", "action", "details"
    }
    assert body["error_code"] == "FMP_RATE_LIMITED"
    assert body["message"] == "FMP returned 429 on /quote"
    assert body["user_message"]  # non-empty default
    assert body["details"] == {"ticker": "AAPL", "step": "collector"}


def test_classify_exception_routes_value_error_to_ticker_not_found():
    code, status = classify_exception(
        ValueError("No company profile found for ticker: XYZ")
    )
    assert code == ErrorCode.TICKER_NOT_FOUND
    assert status == 404


def test_classify_exception_routes_quota_keyword_to_gemini():
    code, _ = classify_exception(
        RuntimeError("ResourceExhausted: 429 quota exceeded for free tier")
    )
    assert code == ErrorCode.GEMINI_QUOTA_EXCEEDED


def test_classify_exception_unknown_falls_back_to_generic():
    code, _ = classify_exception(KeyError("totalAssets"))
    assert code == ErrorCode.REPORT_GENERATION_FAILED


def test_error_body_from_exception_carries_underlying():
    body = error_body_from_exception(
        RuntimeError("kaboom"), ticker="AAPL", step="stage_a",
    )
    assert body["error_code"] == ErrorCode.REPORT_GENERATION_FAILED.value
    assert body["details"]["ticker"] == "AAPL"
    assert body["details"]["step"] == "stage_a"
    assert "RuntimeError" in body["details"]["underlying"]


# ── _split_structured_error round-trip ────────────────────────────────


def test_split_structured_error_decodes_json_blob():
    """The status endpoint helper must unpack a JSON-encoded blob into
    (code, user_message). Imported lazily so tests don't require
    Supabase deps."""
    from app.api.v1.endpoints.research import _split_structured_error

    body = {
        "error_code": "FMP_RATE_LIMITED",
        "user_message": "Try again in a minute.",
        "message": "FMP 429",
        "details": {"step": "collector"},
    }
    code, msg = _split_structured_error(json.dumps(body))
    assert code == "FMP_RATE_LIMITED"
    assert msg == "Try again in a minute."


def test_split_structured_error_passes_legacy_plain_string():
    from app.api.v1.endpoints.research import _split_structured_error

    legacy = "ValueError: No company profile found for ticker: ZZZ"
    code, msg = _split_structured_error(legacy)
    assert code is None
    assert msg == legacy


def test_split_structured_error_handles_none():
    from app.api.v1.endpoints.research import _split_structured_error

    code, msg = _split_structured_error(None)
    assert code is None
    assert msg is None


# ── Fundamentals & Growth snapshot-to-card parity ─────────────────────


def test_health_snapshot_carries_five_metrics_to_health_card():
    """When health snapshot includes Current Ratio (5 visible metrics), the
    assembled Health card on TickerReportView must surface all five with
    their exact backend names and values — including the sector-comparison
    suffix that drives the iOS asterisk."""
    health_snap = SnapshotItemResponse(
        category="Financial Health",
        rating=4,
        metrics=[
            SnapshotMetricResponse(name="Altman Z-Score", value="2.10"),
            SnapshotMetricResponse(name="Debt-to-Equity (vs sector 1.30)", value="4.21"),
            SnapshotMetricResponse(name="Current Ratio (vs sector 1.50)", value="0.95"),
            SnapshotMetricResponse(name="Interest Coverage", value="4.77"),
            SnapshotMetricResponse(name="Quick Ratio", value="1.21"),
        ],
        full_report_available=True,
    )
    card = _snapshot_to_card("Health", health_snap)

    assert card["star_rating"] == 4
    labels = [m["label"] for m in card["metrics"]]
    values = [m["value"] for m in card["metrics"]]
    assert labels == [
        "Altman Z-Score",
        "Debt-to-Equity (vs sector 1.30)",
        "Current Ratio (vs sector 1.50)",
        "Interest Coverage",
        "Quick Ratio",
    ]
    assert values == ["2.10", "4.21", "0.95", "4.77", "1.21"]


def test_valuation_snapshot_pfcf_neg_passes_through_verbatim():
    """P/FCF must surface "Neg." verbatim when free cash flow is negative
    (different signal from missing data → "—"). The sector-comparison
    suffix should still appear in the label so iOS renders the asterisk."""
    valuation_snap = SnapshotItemResponse(
        category="Price",
        rating=3,
        metrics=[
            SnapshotMetricResponse(name="P/E (1.20x sector avg 25)", value="32.50"),
            SnapshotMetricResponse(name="P/FCF (sector avg 24)", value="Neg."),
            SnapshotMetricResponse(name="EV/EBITDA (sector avg 18)", value="—"),
        ],
        full_report_available=True,
    )
    card = _snapshot_to_card("Valuation", valuation_snap)

    pfcf = next(m for m in card["metrics"] if m["label"].startswith("P/FCF"))
    ev = next(m for m in card["metrics"] if m["label"].startswith("EV/EBITDA"))

    # "Neg." must survive the assembly unchanged
    assert pfcf["value"] == "Neg."
    # The sector suffix must remain on the label (iOS regex looks for it)
    assert "sector" in pfcf["label"], "P/FCF must keep sector suffix so iOS renders '*'"
    assert ev["value"] == "—"
    assert "sector" in ev["label"], "EV/EBITDA must keep sector suffix so iOS renders '*'"


def test_fundamentals_section_order_is_stable():
    """The four cards must appear in the order iOS expects:
    Profitability, Growth, Valuation, Health."""
    snap = SnapshotItemResponse(
        category="x", rating=3, metrics=[], full_report_available=False,
    )
    cards = _build_fundamental_metrics_from_snapshots(snap, snap, snap, snap)
    titles = [c["title"] for c in cards]
    assert titles == ["Profitability", "Growth", "Valuation", "Health"]


def _annual_statements():
    """3 newest-first FMP-shaped annual rows for the history builder."""
    income = [
        {"calendarYear": "2024", "period": "FY", "date": "2024-09-30",
         "revenue": 400, "epsDiluted": 6.0, "operatingIncome": 120, "ebitda": 140},
        {"calendarYear": "2023", "period": "FY", "date": "2023-09-30",
         "revenue": 380, "epsDiluted": 5.5, "operatingIncome": 110, "ebitda": 130},
        {"calendarYear": "2022", "period": "FY", "date": "2022-09-30",
         "revenue": 350, "epsDiluted": 5.0, "operatingIncome": 100, "ebitda": 120},
    ]
    balance = [
        {"calendarYear": y, "date": f"{y}-09-30", "totalAssets": 1000,
         "totalLiabilities": 600, "totalCurrentAssets": 300,
         "totalCurrentLiabilities": 280, "retainedEarnings": 200}
        for y in ("2024", "2023", "2022")
    ]
    cash_flow = [
        {"calendarYear": y, "date": f"{y}-09-30", "freeCashFlow": 90,
         "depreciationAndAmortization": 20}
        for y in ("2024", "2023", "2022")
    ]
    key_metrics = [
        {"calendarYear": y, "date": f"{y}-09-30", "returnOnEquity": 0.30,
         "returnOnAssets": 0.12, "marketCap": 3000, "enterpriseValue": 3200}
        for y in ("2024", "2023", "2022")
    ]
    ratios = [
        {"calendarYear": "2024", "period": "FY", "date": "2024-09-30",
         "grossProfitMargin": 0.46, "operatingProfitMargin": 0.30,
         "netProfitMargin": 0.25, "priceToEarningsRatio": 35.8,
         "priceToBookRatio": 41.2, "priceToSalesRatio": 9.7,
         "currentRatio": 1.07, "quickRatio": 1.02, "debtToEquityRatio": 0.8,
         "interestCoverageRatio": 12.0, "earningsYield": 0.0279},
        {"calendarYear": "2023", "period": "FY", "date": "2023-09-30",
         "grossProfitMargin": 0.44, "operatingProfitMargin": 0.29,
         "netProfitMargin": 0.24, "priceToEarningsRatio": 30.1,
         "priceToBookRatio": 38.0, "priceToSalesRatio": 9.0,
         "currentRatio": 1.05, "quickRatio": 1.00, "debtToEquityRatio": 0.9,
         "interestCoverageRatio": 11.0, "earningsYield": 0.0331},
        {"calendarYear": "2022", "period": "FY", "date": "2022-09-30",
         "grossProfitMargin": 0.42, "operatingProfitMargin": 0.28,
         "netProfitMargin": 0.23, "priceToEarningsRatio": 28.0,
         "priceToBookRatio": 35.0, "priceToSalesRatio": 8.5,
         "currentRatio": 1.02, "quickRatio": 0.98, "debtToEquityRatio": 1.0,
         "interestCoverageRatio": 10.0, "earningsYield": 0.0357},
    ]
    return income, balance, cash_flow, key_metrics, ratios


def test_fundamentals_history_is_computed_and_oldest_first():
    """The history builder emits a per-metric series for every card metric,
    oldest→newest, with correct unit conversions."""
    income, balance, cash_flow, key_metrics, ratios = _annual_statements()
    out = CollectedTickerData(ticker="AAPL", persona_key="warren_buffett")
    out.profile = {"industry": "Consumer Electronics"}
    out.income, out.balance, out.cash_flow = income, balance, cash_flow
    out.key_metrics, out.ratios = key_metrics, ratios

    hist = _build_fundamentals_history(out)

    # All four cards' metrics are represented.
    for key in ("gross_margin", "roe", "pe", "ev_ebitda", "altman_z",
                "debt_to_equity", "revenue_growth", "earnings_yield"):
        assert key in hist, f"missing history key {key}"

    # Margins are fractions → percent, oldest first.
    gm = hist["gross_margin"]["annual"]
    assert [p["period"] for p in gm] == ["2022", "2023", "2024"]
    assert gm[-1]["value"] == 42.0 + 4.0  # 2024 = 46.0%
    assert hist["gross_margin"]["unit"] == "percent"

    # Multiples carry the "x" unit; raw value passthrough.
    assert hist["pe"]["unit"] == "x"
    assert hist["pe"]["annual"][-1]["value"] == 35.8

    # YoY growth uses a 1-year gap → the oldest year has no prior, so the
    # series is one shorter and starts at the second year.
    rg = hist["revenue_growth"]["annual"]
    assert [p["period"] for p in rg] == ["2023", "2024"]
    assert rg[-1]["value"] == 5.3  # 380 → 400


def test_fundamentals_history_attaches_and_validates_on_card():
    """Attached history survives DeepDiveMetricCardResponse.model_validate
    (the contract the iOS decoder mirrors), and the sector-suffix label still
    resolves to the right history key."""
    income, balance, cash_flow, key_metrics, ratios = _annual_statements()
    out = CollectedTickerData(ticker="AAPL", persona_key="warren_buffett")
    out.profile = {"industry": "Consumer Electronics"}
    out.income, out.balance, out.cash_flow = income, balance, cash_flow
    out.key_metrics, out.ratios = key_metrics, ratios
    hist = _build_fundamentals_history(out)

    prof = SnapshotItemResponse(
        category="Profitability", rating=4,
        metrics=[
            SnapshotMetricResponse(
                name="Gross Margin (1.20x sector avg 38.0%)", value="46.0%"),
            SnapshotMetricResponse(
                name="Return on Equity (ROE) (1.10x sector avg 27%)", value="30.0%"),
        ],
        full_report_available=True,
    )
    card_dict = _build_fundamental_metrics_from_snapshots(
        prof, None, None, None, history_lookup=hist,
    )[0]
    card = DeepDiveMetricCardResponse.model_validate(card_dict)

    gm_metric = card.metrics[0]
    assert gm_metric.history_key == "gross_margin"
    assert gm_metric.history_unit == "percent"
    assert gm_metric.annual_history is not None
    assert len(gm_metric.annual_history) == 3
    assert isinstance(gm_metric.annual_history[0], MetricHistoryPointResponse)
    assert card.metrics[1].history_key == "roe"


def test_fundamentals_card_validates_without_history():
    """Backward-compat: a card built with no history_lookup leaves the new
    fields None and still validates — exactly how legacy/cached reports and
    older iOS builds must keep working."""
    snap = SnapshotItemResponse(
        category="Profitability", rating=3,
        metrics=[SnapshotMetricResponse(name="Gross Margin", value="46.0%")],
        full_report_available=True,
    )
    card_dict = _build_fundamental_metrics_from_snapshots(snap, None, None, None)[0]
    card = DeepDiveMetricCardResponse.model_validate(card_dict)
    assert card.metrics[0].annual_history is None
    assert card.metrics[0].history_key is None


def test_fundamentals_history_survives_full_json_roundtrip():
    """The history must survive validate → dump(json) → json.dumps → loads →
    validate — i.e. the exact encode/decode the iOS JSONDecoder performs.
    Catches any snake_case / optional-field serialization drift."""
    income, balance, cash_flow, key_metrics, ratios = _annual_statements()
    out = CollectedTickerData(ticker="AAPL", persona_key="warren_buffett")
    out.profile = {"industry": "Consumer Electronics"}
    out.income, out.balance, out.cash_flow = income, balance, cash_flow
    out.key_metrics, out.ratios = key_metrics, ratios
    # Sector-average history (fractions for the margin metric → ×100 downstream).
    out.sector_benchmark_history = {
        "annual": {"gross_margin": {"2024": 0.38, "2023": 0.37, "2022": 0.36}},
        "quarterly": {},
    }
    hist = _build_fundamentals_history(out)

    prof = SnapshotItemResponse(
        category="Profitability", rating=4,
        metrics=[SnapshotMetricResponse(name="Gross Margin", value="46.0%")],
        full_report_available=True,
    )
    card_dict = _build_fundamental_metrics_from_snapshots(
        prof, None, None, None, history_lookup=hist)[0]

    card = DeepDiveMetricCardResponse.model_validate(card_dict)
    blob = json.dumps(card.model_dump(mode="json"))
    reparsed = DeepDiveMetricCardResponse.model_validate(json.loads(blob))

    metric = reparsed.metrics[0]
    assert metric.history_key == "gross_margin"
    assert metric.history_unit == "percent"
    assert metric.annual_history is not None and len(metric.annual_history) == 3
    # snake_case keys survived the JSON encode (the iOS CodingKey contract).
    assert '"annual_history"' in blob
    assert '"sector_annual_history"' in blob
    assert metric.annual_history[0].period == "2022"
    # Sector overlay survived round-trip, aligned + ×100.
    assert metric.sector_annual_history is not None
    assert [p.value for p in metric.sector_annual_history] == [36.0, 37.0, 38.0]


# ── Price action: volatility math + tier classification ──────────────


def _flat_prices(count: int, start: float = 100.0) -> list[float]:
    """A perfectly-flat baseline — σ_daily should be 0."""
    return [start] * count


def _gentle_walk(count: int, start: float = 100.0, daily_pct: float = 0.005) -> list[float]:
    """Deterministic ±0.5% alternating walk → ~0.5% daily σ baseline."""
    out = [start]
    for i in range(1, count):
        out.append(out[-1] * (1 + (daily_pct if i % 2 == 0 else -daily_pct)))
    return out


def test_tier_for_z_thresholds():
    """Z-score → tier mapping must match the design spec exactly."""
    assert _tier_for_z(None) == "Typical"
    assert _tier_for_z(0.5) == "Typical"
    assert _tier_for_z(0.99) == "Typical"
    assert _tier_for_z(1.0) == "Notable"
    assert _tier_for_z(1.5) == "Notable"
    assert _tier_for_z(2.0) == "Unusual"
    assert _tier_for_z(2.99) == "Unusual"
    assert _tier_for_z(3.0) == "Extreme"
    assert _tier_for_z(10.0) == "Extreme"


def test_z_score_uses_sqrt_n_scaling():
    """A 5% move over 7 days vs 30 days must scale by √N — not the same z."""
    sigma = 0.015  # 1.5% daily
    z_7 = _z_score_for_window(5.0, sigma, 7)
    z_30 = _z_score_for_window(5.0, sigma, 30)
    assert z_7 is not None and z_30 is not None
    # 7-day band ≈ 1.5 × √7 = 3.97% → z ≈ 5/3.97 ≈ 1.26
    # 30-day band ≈ 1.5 × √30 = 8.22% → z ≈ 5/8.22 ≈ 0.61
    assert 1.20 < z_7 < 1.30, f"7-day z out of range: {z_7}"
    assert 0.55 < z_30 < 0.65, f"30-day z out of range: {z_30}"
    # The same move is "more unusual" over a shorter window.
    assert z_7 > z_30


def test_z_score_returns_none_for_zero_sigma():
    assert _z_score_for_window(5.0, 0.0, 30) is None
    assert _z_score_for_window(5.0, None, 30) is None


def test_compute_price_volatility_with_insufficient_history():
    """Fewer than 30 closes → no σ, default 30-day window, Typical tier."""
    out = _compute_price_volatility(_flat_prices(20))
    assert out["sigma_daily"] is None
    assert out["chosen_window"] == 30
    assert out["tier"] == "Typical"
    assert out["windows"] == []


def test_compute_price_volatility_with_flat_baseline():
    """Zero σ (perfectly flat) → no z computable, default window, Typical."""
    out = _compute_price_volatility(_flat_prices(200))
    assert out["sigma_daily"] is None or out["sigma_daily"] == 0
    assert out["chosen_window"] == 30
    assert out["tier"] == "Typical"


def test_compute_price_volatility_picks_most_unusual_window():
    """Stock with quiet baseline then a single big drop on day 7 should
    trigger a Notable+ tier on the short window."""
    # Quiet baseline of 190 closes
    prices = _gentle_walk(190, start=100.0, daily_pct=0.005)
    # Now bolt on a 7-day window with a -8% cliff
    cliff_start = prices[-1]
    drop_path = [cliff_start * (1 - 0.012 * i) for i in range(1, 11)]
    prices.extend(drop_path)
    out = _compute_price_volatility(prices)
    assert out["sigma_daily"] is not None
    assert out["sigma_daily"] > 0
    # Should pick a short window (7 or 15) as most unusual.
    assert out["chosen_window"] in (7, 15)
    # Tier should be Notable, Unusual, or Extreme — definitely NOT Typical.
    assert out["tier"] in {"Notable", "Unusual", "Extreme"}


def test_compute_price_volatility_quiet_stock_defaults_to_30():
    """Stock whose every window is within ±1σ falls back to 30-day default."""
    prices = _gentle_walk(200, start=100.0, daily_pct=0.005)
    out = _compute_price_volatility(prices)
    assert out["sigma_daily"] is not None
    # All windows should be calm (|z| < 1) — fall through to 30-day default.
    assert out["chosen_window"] == 30
    assert out["tier"] == "Typical"


def test_build_price_action_emits_new_fields():
    """The assembled price_action dict must carry the four volatility fields
    so iOS can render the sub-label. Existing fields must also remain."""
    prices = _gentle_walk(200, start=100.0, daily_pct=0.005)
    out = _build_price_action(
        recent_prices=prices,
        current_price=prices[-1],
        earnings_dates=[],
        news=None,
    )
    # Existing contract
    assert "change_pct" in out
    assert "direction" in out
    assert "window_label" in out
    assert "tag" in out
    # New volatility fields
    assert "tier" in out and out["tier"] in {"Typical", "Notable", "Unusual", "Extreme"}
    assert "z_score" in out
    assert "sigma_daily_pct" in out
    assert "expected_band_pct" in out
    # Sparkline is trimmed to the chosen window (max 46 = 45+1), not the full 200
    assert len(out["prices"]) <= 46


def test_build_price_action_handles_empty_history():
    """Empty price array → honest empty state, all new fields present as None."""
    out = _build_price_action(
        recent_prices=[],
        current_price=100.0,
        earnings_dates=[],
        news=None,
    )
    assert out["prices"] == []
    assert out["tier"] == "Typical"
    assert out["z_score"] is None
    assert out["sigma_daily_pct"] is None
    assert out["expected_band_pct"] is None


def test_build_price_action_schema_validates():
    """Even the empty path must produce a Pydantic-valid PriceActionResponse."""
    from app.schemas.ticker_report import PriceActionResponse
    out = _build_price_action(
        recent_prices=_gentle_walk(200),
        current_price=110.0,
        earnings_dates=[],
        news=None,
    )
    # Pydantic strips _news_headlines; that's fine — it's the iOS contract.
    out_filtered = {k: v for k, v in out.items() if not k.startswith("_")}
    out_filtered["narrative"] = "test"  # required non-null in schema
    PriceActionResponse.model_validate(out_filtered)


def test_overall_assessment_averages_card_ratings():
    """The final score (overall_assessment.average_rating) is the mean of
    the four card star ratings — recomputed from the deterministic cards,
    not from any AI output."""
    from app.services.agents.ticker_report_data_collector import (
        _overall_assessment_from_cards,
    )
    cards = [
        {"star_rating": 4},  # Profitability
        {"star_rating": 3},  # Growth
        {"star_rating": 3},  # Valuation
        {"star_rating": 5},  # Health  (with new CR-aware blend)
    ]
    out = _overall_assessment_from_cards(cards, ai_text=None)
    assert out["average_rating"] == 3.8
    assert out["strong_count"] == 2   # Profitability=4 and Health=5
    assert out["weak_count"] == 0


# ── Wall Street Consensus: hedge-fund smart-money passthrough ─────────
# NAMING: "hedge fund" / `hedge_fund_*` = FMP 13F institutional data; the iOS UI
# labels it "Institutions" (SmartMoneyTab.hedgeFunds = "Institutions").


def _monthly_prices_12() -> list[dict]:
    return [{"month": f"{m:02d}/2025", "price": 200.0 + m} for m in range(1, 13)]


def test_wall_street_consensus_carries_hedge_fund_smart_money():
    """The report's WS Consensus must pass the Holders quarterly smart-money
    payload through verbatim (snake_case) so the iOS Institutions chart +
    net-flow badge mirror the Holders tab. Guards the nested shape iOS
    decodes via SmartMoneyDataDTO."""
    from app.schemas.holders import (
        HoldersResponse,
        SmartMoneyDataSchema,
        SmartMoneyFlowDataPointSchema,
        SmartMoneyFlowSummarySchema,
        StockPriceDataPointSchema,
    )
    from app.schemas.ticker_report import WallStreetConsensusResponse
    from app.services.agents.ticker_report_data_collector import (
        _build_wall_street_sections,
    )

    hedge = SmartMoneyDataSchema(
        tab="Institutions",
        price_data=[StockPriceDataPointSchema(month="Q3\n'25", price=210.0)],
        daily_prices=[],
        flow_data=[
            SmartMoneyFlowDataPointSchema(
                month="Q3\n'25", buy_volume=12.0, sell_volume=4.0, has_activity=True
            )
        ],
        summary=SmartMoneyFlowSummarySchema(
            total_net_flow=8.0, total_buy=12.0, total_sell=4.0,
            is_positive=True, period_description="2-Year",
        ),
    )
    holders = HoldersResponse(symbol="AAPL", hedge_funds_data=hedge)

    _, consensus = _build_wall_street_sections(
        analyst=None, holders=holders, current_price=215.0,
        fair_value=None, monthly_prices=_monthly_prices_12(),
    )

    sm = consensus["hedge_fund_smart_money"]
    assert sm is not None, "holders present → smart-money payload must be populated"
    assert set(sm.keys()) >= {"tab", "price_data", "daily_prices", "flow_data", "summary"}
    assert sm["summary"]["period_description"] == "2-Year"
    assert sm["flow_data"][0]["buy_volume"] == 12.0
    assert sm["flow_data"][0]["has_activity"] is True

    # The whole consensus block must still validate (note filled by AI later).
    consensus["wall_street_insight"] = "test note"
    WallStreetConsensusResponse.model_validate(consensus)


def test_wall_street_consensus_smart_money_none_without_holders():
    """Legacy / holders-missing path: optional field is None and the
    block still validates (iOS falls back to the monthly chart)."""
    from app.schemas.ticker_report import WallStreetConsensusResponse
    from app.services.agents.ticker_report_data_collector import (
        _build_wall_street_sections,
    )

    _, consensus = _build_wall_street_sections(
        analyst=None, holders=None, current_price=215.0,
        fair_value=None, monthly_prices=_monthly_prices_12(),
    )
    assert consensus["hedge_fund_smart_money"] is None
    # momentum_maintains + analyst distribution are forwarded (0 in the
    # analyst-less path) and validate.
    assert consensus["momentum_maintains"] == 0
    assert consensus["analyst_buy"] == 0 and consensus["analyst_strong_sell"] == 0
    consensus["wall_street_insight"] = None
    WallStreetConsensusResponse.model_validate(consensus)


# ── Wall Street Consensus: honest empty state for analyst targets ─────


def _analyst_with_targets(
    *, low: float = 200.0, avg: float = 260.0, high: float = 320.0,
    current: float = 215.0,
):
    """Minimal real AnalystAnalysisResponse carrying a price-target range."""
    from app.schemas.analyst import (
        AnalystActionsSummary,
        AnalystAnalysisResponse,
        AnalystConsensus,
        AnalystPriceTarget,
    )

    return AnalystAnalysisResponse(
        symbol="AAPL",
        total_analysts=30,
        updated_date="2026-01-01",
        consensus=AnalystConsensus.BUY,
        target_price=avg,
        target_upside=round((avg - current) / current * 100, 1),
        distributions=[],
        price_target=AnalystPriceTarget(
            low_price=low, average_price=avg, high_price=high, current_price=current,
        ),
        momentum_data=[],
        net_positive=20,
        net_negative=2,
        actions_summary=AnalystActionsSummary(upgrades=5, maintains=10, downgrades=1),
        actions=[],
    )


def test_wall_street_consensus_emits_real_analyst_targets():
    """With real FMP coverage, the consensus block carries the exact
    analyst Low / Avg / High — no rounding-away, no substitution."""
    from app.schemas.ticker_report import WallStreetConsensusResponse
    from app.services.agents.ticker_report_data_collector import (
        _build_wall_street_sections,
    )

    _, consensus = _build_wall_street_sections(
        analyst=_analyst_with_targets(low=200.0, avg=260.0, high=320.0),
        holders=None, current_price=215.0, fair_value=None,
        monthly_prices=_monthly_prices_12(),
    )
    assert consensus["target_price"] == 260.0
    assert consensus["low_target"] == 200.0
    assert consensus["high_target"] == 320.0
    consensus["wall_street_insight"] = None
    WallStreetConsensusResponse.model_validate(consensus)


def test_wall_street_consensus_targets_null_without_analyst_coverage():
    """Honest empty state: with no analyst coverage the three targets are
    null — NOT fabricated from current price or DCF fair value. The block
    must still validate (iOS renders a 'no analyst targets' state). A
    fair_value is supplied to prove we no longer fall back to it here."""
    from app.schemas.ticker_report import WallStreetConsensusResponse
    from app.services.agents.ticker_report_data_collector import (
        _build_wall_street_sections,
    )

    _, consensus = _build_wall_street_sections(
        analyst=None, holders=None, current_price=215.0,
        fair_value=300.0, monthly_prices=_monthly_prices_12(),
    )
    assert consensus["target_price"] is None
    assert consensus["low_target"] is None
    assert consensus["high_target"] is None
    consensus["wall_street_insight"] = None
    WallStreetConsensusResponse.model_validate(consensus)


def test_revenue_forecast_unknown_guidance_is_a_valid_wire_value():
    """E1 (TestFlight 2026-09-16): "unknown" = no transcript was read. It rides the
    SAME required `str` field so the shipped iOS build (required String, `.maintained`
    fallback) keeps decoding; the new build hides the badge on it. A None here would
    crash every older client on every new report."""
    from app.services.agents.ticker_report_data_collector import GUIDANCE_UNKNOWN
    rf = {
        "cagr": 0.0, "eps_growth": 0.0,
        "management_guidance": GUIDANCE_UNKNOWN,
        "projections": [],
        "guidance_quote": None, "guidance_speaker": None, "guidance_period": None,
    }
    model = RevenueForecastResponse.model_validate(rf)
    assert model.management_guidance == "unknown"
    assert isinstance(model.model_dump()["management_guidance"], str)
    # The field is still required and still a string — the contract iOS decodes.
    with pytest.raises(Exception):
        RevenueForecastResponse.model_validate({**rf, "management_guidance": None})


# ── Financials deep check (2026-09-30): the report's new optional wire fields ─────────
#
# Every field below is ADDITIVE and decoded as Optional on iOS (TickerReportResponse.swift),
# so a shipped build keeps decoding a new report and a new build keeps decoding an old one.
# These pin both directions through the real `assemble_report`, for EVERY persona.


def _with_financials_deepcheck_inputs(out: CollectedTickerData) -> CollectedTickerData:
    """Populate the inputs that exercise the new fields, then rebuild the sections:
    a GROSS revenue breakdown (eliminations), dated annual income (period_end / eps_basis)
    and an earnings track record with a MET quarter (result)."""
    from app.schemas.earnings import EarningsQuarterSchema, EarningsResponse
    from app.schemas.revenue_breakdown import RevenueBreakdownResponse, RevenueSourceSchema

    out.revenue_breakdown = RevenueBreakdownResponse(
        symbol=out.ticker, fiscal_year="2025",
        revenue_sources=[
            RevenueSourceSchema(name="Client", value=32.2e9),
            RevenueSourceSchema(name="Foundry", value=17.8e9),
            RevenueSourceSchema(name="Data Center", value=16.9e9),
            RevenueSourceSchema(name="Other", value=3.6e9),
        ],
        cost_of_sales=0.0, operating_expense=0.0, tax=0.0,
        reported_revenue=52.9e9, intersegment_eliminations=17.6e9,
    )
    out.income = [
        {"date": "2025-12-27", "fiscalYear": "2025", "calendarYear": 2025,
         "revenue": 52.9e9, "netIncome": 1.0e9, "operatingIncome": 2.0e9, "epsDiluted": 0.23},
        {"date": "2024-12-28", "fiscalYear": "2024", "calendarYear": 2024,
         "revenue": 53.1e9, "netIncome": -18.0e9, "operatingIncome": -11.0e9, "epsDiluted": -4.38},
    ]
    out.estimates = [
        {"date": "2026-12-26", "revenueAvg": 55.0e9, "epsAvg": 0.9, "numAnalystsRevenue": 20},
        {"date": "2027-12-25", "revenueAvg": 58.0e9, "epsAvg": 1.4},
    ]
    out.earnings = EarningsResponse(
        symbol=out.ticker, revenue_quarters=[], price_history=[],
        eps_quarters=[
            EarningsQuarterSchema(quarter="Q1 '25", actual_value=0.13, estimate_value=0.01,
                                  surprise_percent=1200.0, fiscal_date="2025-03-29"),
            EarningsQuarterSchema(quarter="Q2 '25", actual_value=0.10, estimate_value=0.10,
                                  surprise_percent=0.0, fiscal_date="2025-06-28"),
            EarningsQuarterSchema(quarter="Q3 '25", actual_value=0.23, estimate_value=0.05,
                                  surprise_percent=None, fiscal_date="2025-09-27",
                                  has_estimate=False),
        ],
    )
    coll = TickerReportDataCollector()
    coll._compute_metrics(out)
    coll._build_sections(out)
    return out


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_new_financials_fields_validate_for_every_persona(persona_key):
    coll = TickerReportDataCollector()
    out = _with_financials_deepcheck_inputs(_make_collected_data(persona=persona_key))
    report = coll.assemble_report(out, stage_a_fallback())
    model = TickerReportResponse.model_validate(report)  # must not raise

    engine = model.revenue_engine
    assert engine.total_revenue == 52900.0          # reported revenue, not the 70.5B gross
    assert engine.intersegment_eliminations == 17600.0
    assert engine.period == "FY 2025" and engine.revenue_unit == "Millions"

    rf = model.revenue_forecast
    assert [p.result for p in rf.earnings_track_record] == ["beat", "met"]
    assert [p.beat for p in rf.earnings_track_record] == [True, False]
    assert rf.beat_summary == "Beat 1 of 2 · 1 met"
    timeline = rf.annual_timeline
    assert [t.period for t in timeline] == ["2024", "2025", "2026", "2027"]
    assert all(t.period_end for t in timeline)
    assert [t.eps_basis for t in timeline] == ["gaap", "gaap", "consensus", "consensus"]
    assert timeline[2].eps_yoy_pct is None      # GAAP → consensus is not a growth rate
    assert timeline[0].eps_label == "-$4.38"

    # The iOS decoder's keys travel in the JSON the endpoint serializes.
    dumped = model.model_dump()
    assert "intersegment_eliminations" in dumped["revenue_engine"]
    assert {"period_end", "eps_basis"} <= set(dumped["revenue_forecast"]["annual_timeline"][0])
    assert "result" in dumped["revenue_forecast"]["earnings_track_record"][0]


def test_reports_without_the_new_fields_still_validate():
    """An already-cached report (written before the fields existed) must keep validating:
    no `intersegment_eliminations`, no `period_end` / `eps_basis`, no `result`."""
    coll = TickerReportDataCollector()
    out = _with_financials_deepcheck_inputs(_make_collected_data())
    report = coll.assemble_report(out, stage_a_fallback())
    report["revenue_engine"].pop("intersegment_eliminations")
    for row in report["revenue_forecast"]["annual_timeline"]:
        row.pop("period_end")
        row.pop("eps_basis")
    for point in report["revenue_forecast"]["earnings_track_record"]:
        point.pop("result")
    model = TickerReportResponse.model_validate(report)
    assert model.revenue_engine.intersegment_eliminations is None
    assert model.revenue_forecast.annual_timeline[0].period_end is None
    assert model.revenue_forecast.earnings_track_record[0].result is None


# ── Revenue Engine reporting currency (2026-10-08, additive) ──────────────────────────
#
# `revenue_engine.reporting_currency` is the ISO code the segment figures are reported in
# (the income statement's `reportedCurrency` for the engine's fiscal year, never converted),
# None when unknown. Report chat names it ("Millions of TWD"), and iOS decodes it as an
# OPTIONAL `RevenueEngineDTO.reportingCurrency` so the Revenue Engine card prefixes amounts
# with the code instead of "$" (formatters pinned in `test_ios_revenue_engine_currency.py`).
# Builds shipped before that ignore the key — the DTO is synthesized Codable, which ignores an
# unknown key and reads an absent Optional as nil (pinned below, with the guards proved
# non-vacuous on mutated source). Pinned through the REAL `_build_sections` +
# `assemble_report`: present, absent, garbage, and old stored reports.

_UNSET = object()


def _engine_currency_report(c2025=_UNSET, c2024=_UNSET, *, persona="warren_buffett"):
    """A TSM-shaped breakdown (FY2025, two segments) over annual income whose
    `reportedCurrency` is set per year (`_UNSET` = no key), then the real sections + report."""
    from app.schemas.revenue_breakdown import RevenueBreakdownResponse, RevenueSourceSchema

    coll = TickerReportDataCollector()
    out = _make_collected_data(ticker="TSM", persona=persona)
    out.revenue_breakdown = RevenueBreakdownResponse(
        symbol="TSM", fiscal_year="2025",
        revenue_sources=[RevenueSourceSchema(name="Wafers", value=2.9e12),
                         RevenueSourceSchema(name="Other", value=0.9e12)],
        cost_of_sales=0.0, operating_expense=0.0, tax=0.0, reported_revenue=3.8e12,
    )
    out.income = []
    for year, cur in (("2025", c2025), ("2024", c2024)):
        row = {"date": f"{year}-12-31", "fiscalYear": year, "calendarYear": int(year),
               "revenue": 3.8e12, "netIncome": 1.7e12, "operatingIncome": 1.9e12}
        if cur is not _UNSET:
            row["reportedCurrency"] = cur
        out.income.append(row)
    coll._build_sections(out)
    report = coll.assemble_report(out, stage_a_fallback())
    return out, report


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_revenue_engine_reporting_currency_present_reaches_the_wire(persona_key):
    out, report = _engine_currency_report("TWD", "TWD", persona=persona_key)
    assert out.revenue_engine_partial["reporting_currency"] == "TWD"
    model = TickerReportResponse.model_validate(report)
    assert model.revenue_engine.reporting_currency == "TWD"
    assert model.revenue_engine.period == "FY 2025" and model.revenue_engine.segments
    dumped = json.loads(json.dumps(model.model_dump(mode="json")))
    assert dumped["revenue_engine"]["reporting_currency"] == "TWD"


def test_revenue_engine_reporting_currency_follows_the_engine_year():
    _, report = _engine_currency_report("TWD", "USD")
    assert TickerReportResponse.model_validate(report).revenue_engine.reporting_currency == "TWD"


def test_revenue_engine_reporting_currency_absent_is_none_and_still_on_the_wire():
    out, report = _engine_currency_report()
    assert out.revenue_engine_partial["reporting_currency"] is None
    model = TickerReportResponse.model_validate(report)
    assert model.revenue_engine.reporting_currency is None
    assert "reporting_currency" in model.model_dump()["revenue_engine"]


@pytest.mark.parametrize("garbage", [
    "US$", "N/A", "", "  ", "TWDX", "ÜSD", "ßU", 840, True, None, float("nan"),
    ["TWD"], {"code": "TWD"}, "X" * 100_000,
])
def test_revenue_engine_reporting_currency_garbage_is_none_never_a_crash(garbage):
    _, report = _engine_currency_report(garbage, garbage)
    model = TickerReportResponse.model_validate(report)   # must not raise
    assert model.revenue_engine.reporting_currency is None


@pytest.mark.parametrize("raw", ["twd", " TWD ", "Twd\n"])
def test_revenue_engine_reporting_currency_non_canonical_case_is_normalised(raw):
    """The overview upper-cases the same feed value (`stock_overview_service._currency_code`),
    so the report does too: "twd" reaches the wire as "TWD", never as unknown or raw."""
    _, report = _engine_currency_report(raw, raw)
    assert TickerReportResponse.model_validate(report).revenue_engine.reporting_currency == "TWD"


def test_revenue_engine_reporting_currency_mixed_years_without_a_match_is_none():
    """No FY2025 row code (garbage) and the other years disagree → unknown, never a guess."""
    out, _ = _engine_currency_report("n/a", "USD")
    assert out.revenue_engine_partial["reporting_currency"] == "USD"   # unanimous among valid
    out.income.append({"date": "2023-12-31", "fiscalYear": "2023", "revenue": 3e12,
                       "reportedCurrency": "TWD"})
    TickerReportDataCollector()._build_sections(out)
    assert out.revenue_engine_partial["reporting_currency"] is None


def test_an_old_stored_report_and_collection_without_the_currency_still_validate():
    """Reports and collections cached before 2026-10-08 carry no `reporting_currency`."""
    from app.services.ticker_data_cache import _deserialize, _serialize
    import dataclasses

    out, report = _engine_currency_report("TWD", "TWD")
    report["revenue_engine"].pop("reporting_currency")
    assert TickerReportResponse.model_validate(report).revenue_engine.reporting_currency is None

    blob = _serialize(out)
    assert blob is not None
    blob["revenue_engine_partial"].pop("reporting_currency")
    back = _deserialize(blob, {f.name for f in dataclasses.fields(CollectedTickerData)})
    assert back is not None
    rebuilt = TickerReportDataCollector().assemble_report(back, stage_a_fallback())
    assert TickerReportResponse.model_validate(rebuilt).revenue_engine.reporting_currency is None


# ── iOS: RevenueEngineDTO decodes `reporting_currency` OPTIONALLY; older builds ignore it ──

_IOS_REPORT_DTOS = (
    __import__("pathlib").Path(__file__).resolve().parents[2]
    / "frontend/ios/ios/Models/TickerReportResponse.swift"
)


def _swift_decl_body(src: str, header: str) -> str:
    """The brace-bound body of the first declaration matching `header`, comments stripped
    (a `//` or `/* */` comment mentioning a decoder can never satisfy or trip the check)."""
    import re as _re

    code = _re.sub(r"/\*[\s\S]*?\*/", "", src)
    code = _re.sub(r"//[^\n]*", "", code)
    m = _re.search(header, code)
    assert m, f"declaration not found: {header}"
    start = m.end() - 1
    depth = 0
    for i in range(start, len(code)):
        depth += code[i] == "{"
        depth -= code[i] == "}"
        if depth == 0:
            return code[start:i + 1]
    raise AssertionError(f"unbalanced braces after {header}")


def _revenue_engine_dto_tolerates_unknown_keys(src: str) -> bool:
    """Synthesized Decodable ignores keys it does not know; only a hand-written decoder
    (`init(from:)`, or a check over `allKeys`) could refuse `reporting_currency`."""
    body = _swift_decl_body(src, r"struct\s+RevenueEngineDTO\s*:\s*(?:nonisolated\s+)?Codable\s*\{")
    return "init(from" not in body and "allKeys" not in body


def test_the_shipped_revenue_engine_dto_ignores_the_new_key():
    src = _IOS_REPORT_DTOS.read_text()
    assert _revenue_engine_dto_tolerates_unknown_keys(src)
    # No extension adds a decoder to it elsewhere in this file.
    assert "extension RevenueEngineDTO" not in src
    # Non-vacuous: a strict hand-written decoder inside the DTO trips the guard…
    header = "struct RevenueEngineDTO: nonisolated Codable {"
    assert header in src
    strict = src.replace(header, header + (
        "\n    init(from decoder: Decoder) throws {"
        "\n        let c = try decoder.container(keyedBy: CodingKeys.self)"
        "\n        precondition(c.allKeys.count == 6)\n        fatalError()\n    }"
    ), 1)
    assert not _revenue_engine_dto_tolerates_unknown_keys(strict)
    # …while a COMMENT that names one does not.
    commented = src.replace(header, header + "\n    // init(from decoder:) with allKeys\n", 1)
    assert _revenue_engine_dto_tolerates_unknown_keys(commented)


def _swift_dto_fields(body: str) -> dict[str, tuple[str, bool]]:
    """`{wire key: (swift name, optional?)}` for every stored `let` of a Codable DTO body,
    read from its `CodingKeys` (a case without a raw value uses the Swift name)."""
    import re as _re

    lets = {m.group(1): m.group(2).rstrip().endswith("?")
            for m in _re.finditer(r"\blet\s+(\w+)\s*:\s*([^\n=]+)", body)}
    keys_body = _swift_decl_body(body, r"enum\s+CodingKeys\s*:\s*String\s*,\s*CodingKey\s*\{")
    out: dict[str, tuple[str, bool]] = {}
    for m in _re.finditer(r"case\s+(\w+)(?:\s*=\s*\"([^\"]+)\")?", keys_body):
        name, wire = m.group(1), m.group(2) or m.group(1)
        assert name in lets, f"CodingKey {name} has no stored property"
        out[wire] = (name, lets[name])
    return out


def _revenue_engine_dto_decodes_currency_optionally(src: str) -> bool:
    fields = _swift_dto_fields(_swift_decl_body(src, r"struct\s+RevenueEngineDTO\s*:\s*(?:nonisolated\s+)?Codable\s*\{"))
    return fields.get("reporting_currency") == ("reportingCurrency", True)


def test_the_ios_revenue_engine_dto_decodes_reporting_currency_as_optional():
    src = _IOS_REPORT_DTOS.read_text()
    assert _revenue_engine_dto_decodes_currency_optionally(src)
    # Non-vacuous: REQUIRED would crash every report cached before 2026-10-08 on decode…
    assert not _revenue_engine_dto_decodes_currency_optionally(
        src.replace("let reportingCurrency: String?", "let reportingCurrency: String", 1))
    # …and a wrong wire key would silently read nil forever.
    assert not _revenue_engine_dto_decodes_currency_optionally(
        src.replace('case reportingCurrency = "reporting_currency"',
                    'case reportingCurrency = "reportingCurrency"', 1))


@pytest.mark.parametrize("case", ["twd", "absent", "null", "old_report"])
def test_every_required_ios_revenue_engine_field_is_on_the_wire(case):
    """Decode parity against the REAL dumped wire shape: every non-Optional iOS field is
    always present (a missing one = decode crash), `reporting_currency` is the only one an
    old report may lack, and when present it is a 3-letter code or null — the two shapes the
    Optional `String?` decodes."""
    fields = _swift_dto_fields(
        _swift_decl_body(_IOS_REPORT_DTOS.read_text(), r"struct\s+RevenueEngineDTO\s*:\s*(?:nonisolated\s+)?Codable\s*\{"))
    if case == "twd":
        _, report = _engine_currency_report("TWD", "TWD")
    elif case == "null":
        _, report = _engine_currency_report("N/A", "N/A")
    else:
        _, report = _engine_currency_report()
    wire = json.loads(json.dumps(
        TickerReportResponse.model_validate(report).model_dump(mode="json")))["revenue_engine"]
    if case == "old_report":
        wire.pop("reporting_currency")

    for key, (name, optional) in fields.items():
        if not optional:
            assert key in wire and wire[key] is not None, f"iOS requires {key} ({name})"
    if case == "old_report":
        assert "reporting_currency" not in wire and fields["reporting_currency"][1] is True
    else:
        value = wire["reporting_currency"]
        assert value is None or (isinstance(value, str) and len(value) == 3 and value.isupper())
        assert value == ("TWD" if case == "twd" else None)


def test_a_thin_placeholder_breakdown_reports_no_segments_and_no_top_segment():
    """Ford-shaped: the breakdown chose Total Revenue; the report must show the empty
    Revenue Engine (iOS "unavailable") and a "Primary" top segment — never the raw feed."""
    from app.schemas.revenue_breakdown import RevenueBreakdownResponse, RevenueSourceSchema

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.revenue_breakdown = RevenueBreakdownResponse(
        symbol="F", fiscal_year="2024",
        revenue_sources=[RevenueSourceSchema(name="Total Revenue", value=391e9)],
        cost_of_sales=0.0, operating_expense=0.0, tax=0.0, reported_revenue=391e9,
    )
    out.segments_raw = [{"date": "2024-12-31", "fiscalYear": 2024, "data": {"Ford Credit": 13.3e9}}]
    coll._build_sections(out)
    assert out.revenue_engine_partial["segments"] == []
    assert out.revenue_vital["top_segment"] == "Primary"
    report = coll.assemble_report(out, stage_a_fallback())
    assert TickerReportResponse.model_validate(report).revenue_engine.segments == []


def test_degraded_growth_and_earnings_are_not_frozen_into_the_report():
    from app.schemas.earnings import EarningsResponse
    from app.schemas.growth import GrowthResponse
    from app.services.agents.ticker_report_data_collector import _refuse_degraded_financials

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.growth_chart = GrowthResponse(
        symbol="AAPL", eps_annual=[], eps_quarterly=[], revenue_annual=[],
        revenue_quarterly=[], degraded=["quarterly_income"],
    )
    out.earnings = EarningsResponse(
        symbol="AAPL", eps_quarters=[], revenue_quarters=[], price_history=[],
        degraded=["earnings_feed"],
    )
    _refuse_degraded_financials(out)
    report = coll.assemble_report(out, stage_a_fallback())
    model = TickerReportResponse.model_validate(report)
    assert model.growth_chart is None
    assert model.revenue_forecast.earnings_track_record == []
    assert sorted(out.degraded_sections) == ["earnings:earnings_feed", "growth_chart:quarterly_income"]


def test_lost_sections_ride_the_report_as_an_internal_key_the_wire_never_carries():
    """Round 2 (R3/R5): `out.degraded_sections` lands on the assembled report under
    `_degraded_sections` (the doors read it to skip every shared cache) and the validated
    response drops it — iOS never sees it, and the report still decodes."""
    from app.services.agents.ticker_report_data_collector import DEGRADED_SECTIONS_KEY

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.degraded_sections = ["growth_chart:quarterly_income", "snap_health:health_check:ratios"]
    report = coll.assemble_report(out, stage_a_fallback())
    assert report[DEGRADED_SECTIONS_KEY] == [
        "growth_chart:quarterly_income", "snap_health:health_check:ratios",
    ]
    dumped = TickerReportResponse.model_validate(report).model_dump()
    assert DEGRADED_SECTIONS_KEY not in dumped

    clean = coll.assemble_report(_make_collected_data(), stage_a_fallback())
    assert DEGRADED_SECTIONS_KEY not in clean


def test_capital_allocation_block_flags_an_unmeasured_share_change_and_still_validates():
    """Round 2 (R21/R24): fewer than two reported share counts → the block says so, and the
    wire block (share_count_change still a float for shipped iOS) validates."""
    soc = _make_signal_of_confidence(share_count_change=0.0)
    for dp in soc.data_points:
        dp.shares_outstanding = None
    soc.summary.share_count_change_known = False
    block = _build_capital_allocation_block(soc)
    assert block["share_count_change_known"] is False
    assert isinstance(block["share_count_change"], float)
    model = CapitalAllocationResponse.model_validate(block)
    assert model.share_count_change == 0.0
    # The measured case keeps its flag True.
    assert _build_capital_allocation_block(_make_signal_of_confidence())["share_count_change_known"] is True


# ═══════════════════════════════════════════════════════════════════════════
# Competitors: order marker + per-row segment / score_basis (TestFlight #57, 2026-10-01)
#
# Every "most direct first" claim (chat lead, iOS caption, Stage-B prompts, PDF) keys off
# `moat_competition.competitor_order`, so it must survive the assembler AND the Pydantic
# re-dump the direct door does (undeclared keys are dropped there). The fixture above has
# no peers, so these tests populate them — otherwise `competitors` is [] and every field
# assertion is vacuous.
#
# 2026-10-02..12-20 a new report was always "threat" / "industry_peers" with no segment: the
# directness-ranked research list ("direct" / "research", per-row "competes in" segment)
# came from Google Search grounding, retired that day. Reports stored before then still
# carry it and must keep validating. Since 2026-12-21 a report whose competitor map was
# built is "direct" / "filing_map" again, with a segment and a basis per row; the
# industry-peer list is its fallback.
# ═══════════════════════════════════════════════════════════════════════════

_PEER_SYMS = ["MRVL", "QCOM", "INTC", "NVDA", "MSFT", "IBM", "GOOGL"]


def _with_peers(out: CollectedTickerData) -> CollectedTickerData:
    out.peer_profiles = [
        {"symbol": s, "companyName": f"{s} Corp", "mktCap": 2e11 + i * 1e11,
         "sector": "Technology"}
        for i, s in enumerate(_PEER_SYMS)
    ]
    out.peer_ratios = {
        s: {"returnOnCapitalEmployed": 0.10 + 0.05 * i} for i, s in enumerate(_PEER_SYMS)
    }
    out.peer_ranks = {s: i + 1 for i, s in enumerate(_PEER_SYMS)}
    out.focal_roic_ttm = 0.20
    return out


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_new_reports_carry_the_threat_marker_for_every_persona(persona_key):
    coll = TickerReportDataCollector()
    out = _with_peers(_make_collected_data(persona=persona_key))
    report = coll.assemble_report(out, stage_a_fallback())
    model = TickerReportResponse.model_validate(report)  # must not raise

    mc = model.moat_competition
    assert mc.competitor_order == "threat" and mc.competitor_source == "industry_peers"
    scores = [c.competitive_score for c in mc.competitors]
    assert len(scores) == 5 and scores == sorted(scores, reverse=True)
    # The 5 largest above the floor (market cap rises down `_PEER_SYMS`).
    assert {c.ticker for c in mc.competitors} == {"INTC", "NVDA", "MSFT", "IBM", "GOOGL"}
    assert all(c.segment is None for c in mc.competitors)
    assert {c.score_basis for c in mc.competitors} == {"relative"}

    # The keys iOS decodes travel in the JSON the endpoint serializes.
    dumped = model.model_dump()
    assert {"competitor_order", "competitor_source"} <= set(dumped["moat_competition"])
    assert {"segment", "score_basis"} <= set(dumped["moat_competition"]["competitors"][0])
    json.dumps(dumped)


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_a_stored_direct_report_with_segments_still_validates(persona_key):
    """A report stored before the retirement: the research list, most direct first, with a
    "competes in" segment on some rows. Nothing produces one now, but `research_reports`
    and the report caches serve them as stored, so the schema must keep every field."""
    coll = TickerReportDataCollector()
    out = _with_peers(_make_collected_data(persona=persona_key))
    report = coll.assemble_report(out, stage_a_fallback())
    mc = report["moat_competition"]
    mc["competitor_order"] = "direct"
    mc["competitor_source"] = "research"
    mc["competitors"][0]["segment"] = "Custom AI accelerators & networking"
    stored = json.loads(json.dumps(report))       # the JSONB round trip

    model = TickerReportResponse.model_validate(stored)  # must not raise
    mcm = model.moat_competition
    assert mcm.competitor_order == "direct" and mcm.competitor_source == "research"
    assert mcm.competitors[0].segment == "Custom AI accelerators & networking"
    assert all(c.segment is None for c in mcm.competitors[1:])
    dumped = model.model_dump()
    assert dumped["moat_competition"]["competitor_order"] == "direct"
    assert dumped["moat_competition"]["competitors"][0]["segment"] == (
        "Custom AI accelerators & networking"
    )
    json.dumps(dumped)


_MAP = [
    {"ticker": "QCOM", "name": "QUALCOMM Incorporated", "segment": "Arm PC processors",
     "basis": "filing"},
    {"ticker": "MRVL", "name": "Marvell Technology, Inc.", "segment": "Custom data center chips",
     "basis": "filing"},
    {"ticker": "GOOGL", "name": "Alphabet Inc.", "segment": "Cloud AI accelerators",
     "basis": "knowledge"},
    {"ticker": "INTC", "name": "Intel Corporation", "segment": None, "basis": "knowledge"},
    {"ticker": "NVDA", "name": "NVIDIA Corporation", "segment": "Data center GPUs",
     "basis": "knowledge"},
    {"ticker": "MSFT", "name": "Microsoft Corporation", "segment": "Cloud", "basis": "knowledge"},
]


def _with_mapped_names(out: CollectedTickerData) -> CollectedTickerData:
    """Today's profile of each mapped rival carries the company the map stored (the collector
    skips a ticker whose profile now names another company)."""
    names = {r["ticker"]: r["name"] for r in _MAP}
    for p in out.peer_profiles:
        if p["symbol"] in names:
            p["companyName"] = names[p["symbol"]]
    return out


@pytest.mark.parametrize("persona_key", sorted(PERSONA_KEYS))
def test_a_competitor_map_report_is_direct_for_every_persona(persona_key):
    """A report whose competitor map was built (2026-12-21): the map's order, not the five
    largest, marked "direct" / "filing_map", each row's segment and basis kept through the
    assembler, the Pydantic re-dump and the JSONB round trip."""
    coll = TickerReportDataCollector()
    out = _with_mapped_names(_with_peers(_make_collected_data(persona=persona_key)))
    out.competitor_map = [dict(r) for r in _MAP]
    out.peer_ranks = {r["ticker"]: i + 1 for i, r in enumerate(_MAP)}
    report = coll.assemble_report(out, stage_a_fallback())
    stored = json.loads(json.dumps(report))
    model = TickerReportResponse.model_validate(stored)  # must not raise

    mc = model.moat_competition
    assert mc.competitor_order == "direct" and mc.competitor_source == "filing_map"
    # QCOM and MRVL are the two SMALLEST peers: size did not choose or order the rows
    assert [c.ticker for c in mc.competitors] == ["QCOM", "MRVL", "GOOGL", "INTC", "NVDA"]
    assert [c.segment for c in mc.competitors] == [
        "Arm PC processors", "Custom data center chips", "Cloud AI accelerators", None,
        "Data center GPUs"]
    assert [c.basis for c in mc.competitors] == [
        "filing", "filing", "knowledge", "knowledge", "knowledge"]
    dumped = model.model_dump()
    row = dumped["moat_competition"]["competitors"][0]
    assert row["segment"] == "Arm PC processors" and row["basis"] == "filing"
    json.dumps(dumped)


def test_a_mapped_ticker_whose_profile_names_another_company_is_skipped():
    """A ticker reused by a new issuer since the map was built (90 days). Mutation: the
    name check in `_select_direct_survivors` removed (QCOM's row would lead)."""
    coll = TickerReportDataCollector()
    out = _with_mapped_names(_with_peers(_make_collected_data()))
    for p in out.peer_profiles:
        if p["symbol"] == "QCOM":
            p["companyName"] = "Quantum Computing Inc."
    out.competitor_map = [dict(r) for r in _MAP]
    out.peer_ranks = {r["ticker"]: i + 1 for i, r in enumerate(_MAP)}
    mc = TickerReportResponse.model_validate(
        coll.assemble_report(out, stage_a_fallback())).moat_competition
    assert [c.ticker for c in mc.competitors] == ["MRVL", "GOOGL", "INTC", "NVDA", "MSFT"]
    assert mc.competitor_source == "filing_map"


def test_a_spare_fills_in_for_a_rival_with_no_ratios():
    """MAX_ROWS keeps spares: a rival with no ratio today is passed over and the SIXTH mapped
    rival fills the table. Mutation: the cut to five before scoring (four rows, no MSFT)."""
    coll = TickerReportDataCollector()
    out = _with_mapped_names(_with_peers(_make_collected_data()))
    out.peer_ratios.pop("MRVL", None)
    out.competitor_map = [dict(r) for r in _MAP]
    out.peer_ranks = {r["ticker"]: i + 1 for i, r in enumerate(_MAP)}
    mc = TickerReportResponse.model_validate(
        coll.assemble_report(out, stage_a_fallback())).moat_competition
    assert [c.ticker for c in mc.competitors] == ["QCOM", "GOOGL", "INTC", "NVDA", "MSFT"]


def test_a_mapped_rival_that_stopped_trading_is_not_shown():
    coll = TickerReportDataCollector()
    out = _with_mapped_names(_with_peers(_make_collected_data()))
    for p in out.peer_profiles:
        if p["symbol"] == "GOOGL":
            p["isActivelyTrading"] = False
    out.competitor_map = [dict(r) for r in _MAP]
    out.peer_ranks = {r["ticker"]: i + 1 for i, r in enumerate(_MAP)}
    mc = TickerReportResponse.model_validate(
        coll.assemble_report(out, stage_a_fallback())).moat_competition
    assert [c.ticker for c in mc.competitors] == ["QCOM", "MRVL", "INTC", "NVDA", "MSFT"]


def test_a_knowledge_only_map_is_labelled_knowledge_map():
    """No row shown is named in the annual report: never explained as the annual report's list.
    Mutation: the source fixed to filing_map."""
    coll = TickerReportDataCollector()
    out = _with_mapped_names(_with_peers(_make_collected_data()))
    out.competitor_map = [{**r, "basis": "knowledge"} for r in _MAP]
    out.peer_ranks = {r["ticker"]: i + 1 for i, r in enumerate(_MAP)}
    mc = TickerReportResponse.model_validate(
        coll.assemble_report(out, stage_a_fallback())).moat_competition
    assert mc.competitor_order == "direct" and mc.competitor_source == "knowledge_map"
    # Only the filing rows: the first is QCOM, so filing_map
    out.competitor_map = [dict(r) for r in _MAP]
    mc = TickerReportResponse.model_validate(
        coll.assemble_report(out, stage_a_fallback())).moat_competition
    assert mc.competitor_source == "filing_map"


def test_a_map_with_no_usable_rival_is_not_called_direct():
    coll = TickerReportDataCollector()
    out = _with_peers(_make_collected_data())
    out.competitor_map = [{"ticker": "GONE", "name": "Gone Inc.", "segment": None,
                           "basis": "filing"}]
    report = coll.assemble_report(out, stage_a_fallback())
    mc = TickerReportResponse.model_validate(report).moat_competition
    assert mc.competitors == []
    assert mc.competitor_order == "threat" and mc.competitor_source == "industry_peers"


def test_reports_without_the_competitor_fields_still_validate():
    """A report stored before 2026-10-01 has no marker and no per-row segment/basis."""
    coll = TickerReportDataCollector()
    out = _with_peers(_make_collected_data())
    report = coll.assemble_report(out, stage_a_fallback())
    mc = report["moat_competition"]
    mc.pop("competitor_order")
    mc.pop("competitor_source")
    for row in mc["competitors"]:
        row.pop("segment", None)
        row.pop("score_basis")
    model = TickerReportResponse.model_validate(report)
    assert model.moat_competition.competitor_order is None
    assert model.moat_competition.competitor_source is None
    assert model.moat_competition.competitors[0].segment is None
    assert model.moat_competition.competitors[0].score_basis is None


def test_stage_b_jobs_build_on_a_report_with_competitors():
    coll = TickerReportDataCollector()
    out = _with_peers(_make_collected_data())
    report = coll.assemble_report(out, stage_a_fallback())
    jobs = build_narrative_jobs(
        get_persona_config("warren_buffett"), build_financial_context(out), report,
    )
    moat_prompts = [j.prompt for j in jobs if "KEY COMPETITORS" in j.prompt]
    assert len(moat_prompts) == 2
    for prompt in moat_prompts:
        assert "KEY COMPETITORS (highest threat score first)" in prompt
        assert "Biggest threat: " in prompt
        assert "Closest rival" not in prompt and "most direct first" not in prompt


# ── Market dynamics: the measured-only fields (owner decision 2026-10-22) ────


_OLD_BUILD_NON_OPTIONAL = ("industry", "concentration", "current_year", "future_year", "lifecycle_phase")


def test_market_dynamics_new_fields_survive_assembly_and_validation():
    """A measured A&D dossier through the real assembly: the new keys reach the
    validated response as ints / strings, and every field an old iOS build decodes
    NON-optionally is a non-null string."""
    from app.services.industry_dossier_service import IndustryDossier

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.industry_tam = IndustryDossier(
        current_tam=342.8, future_tam=359.3, current_year="2024", future_year="2029",
        source_label="US Census AIES — Aerospace & defense manufacturing (NAICS 3364, 334511)",
        cagr_5y_pct=0.9, cagr_start_year=2017, industry="Aerospace & Defense", sector="Industrials",
        hhi=866.8, top1_share_pct=15.17, top2_share_pct=30.01, concentration_label="fragmented",
        constituent_count=86, source_grain="industry", concentration_basis="revenue_share",
    )
    report = coll.assemble_report(out, stage_a_fallback())
    validated = TickerReportResponse.model_validate(report)
    md = validated.moat_competition.market_dynamics
    assert md.tam_basis == "measured" and md.tam_year == 2024
    assert (md.cagr_start_year, md.cagr_end_year) == (2017, 2024)
    assert md.concentration == "fragmented" and md.concentration_basis == "revenue_share"
    assert md.lifecycle_phase == "mature"
    dumped = validated.model_dump()["moat_competition"]["market_dynamics"]
    for key in ("tam_basis", "tam_year", "tam_target_year", "cagr_start_year", "cagr_end_year",
                "growth_source_label", "concentration_basis"):
        assert key in dumped, key
    for key in _OLD_BUILD_NON_OPTIONAL:
        assert isinstance(dumped[key], str) and dumped[key], key


def test_a_stored_market_dynamics_without_the_new_keys_still_validates():
    """A report stored before 2026-10-22 (raw JSONB served by research.py) has none of the
    new keys; it must validate unchanged."""
    from app.schemas.ticker_report import MarketDynamicsResponse

    old = {"industry": "Aerospace & Defense", "concentration": "fragmented", "cagr_5yr": -0.2,
           "current_tam": 247.0, "future_tam": 245.0, "current_year": "2024", "future_year": "2029",
           "lifecycle_phase": "declining", "tam_source_quote": None,
           "tam_source_label": "US Census AIES — Aerospace product and parts manufacturing (NAICS 3364)",
           "source_grain": "industry", "tam_scope": "us"}
    md = MarketDynamicsResponse.model_validate(old)
    assert md.tam_basis is None and md.cagr_start_year is None and md.concentration_basis is None


def test_worst_case_market_dynamics_never_nulls_an_old_build_field():
    """No dossier, no peers, no quote: concentration is the 'unknown' sentinel, never None
    (an old build would fail the whole report decode on a null)."""
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.industry_tam = None
    out.peer_profiles = []
    report = coll.assemble_report(out, stage_a_fallback())
    dumped = TickerReportResponse.model_validate(report).model_dump()["moat_competition"]["market_dynamics"]
    assert dumped["concentration"] == "unknown"
    for key in _OLD_BUILD_NON_OPTIONAL:
        assert isinstance(dumped[key], str) and dumped[key], key


_AD_FULL_LABEL = ("US Census AIES — Aerospace & defense manufacturing (NAICS 3364, 334511, 336992, "
                  "332992, 332993, 332994)")


def test_the_projection_survives_assembly_and_validation(monkeypatch):
    """The 2026 → 2031 projection (owner decisions 2026-10-22) through the real assembly: all
    seven keys reach the validated response, the header/scope keys ride along, and every legacy
    field keeps its MEASURED meaning for builds that read it."""
    import app.services.industry_tam_projection as proj
    from app.services.industry_dossier_service import IndustryDossier

    monkeypatch.setattr(proj, "current_year_et", lambda now=None: 2026)
    proj.reset_projection_table()
    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.industry_tam = IndustryDossier(
        current_tam=342.8, future_tam=359.3, current_year="2024", future_year="2029",
        source_label=_AD_FULL_LABEL, cagr_5y_pct=0.9, cagr_start_year=2017,
        industry="Aerospace & Defense", sector="Industrials", hhi=866.8, top1_share_pct=15.17,
        top2_share_pct=30.01, concentration_label="fragmented", constituent_count=86,
        source_grain="industry", concentration_basis="revenue_share",
    )
    report = coll.assemble_report(out, stage_a_fallback())
    md = TickerReportResponse.model_validate(report).model_dump()["moat_competition"]["market_dynamics"]
    assert (md["projection_basis"], md["projection_year"], md["projection_target_year"]) == ("bls_output", 2026, 2031)
    assert (md["projection_tam"], md["projection_target_tam"], md["projection_rate_pct"]) == (400.0, 494.6, 4.3)
    assert md["projection_source_label"].startswith("Projection: BLS Employment Projections")
    assert (md["projection_year_label"], md["projection_target_year_label"]) == ("2026e", "2031e")
    assert md["market_size_label"] == "US industry revenue"
    assert md["scope_note"].startswith("Revenue of US-located businesses")
    assert (md["current_tam"], md["future_tam"], md["current_year"], md["future_year"]) == \
        (342.8, 359.3, "2024", "2029")
    assert md["cagr_5yr"] == 0.9 and md["tam_year"] == 2024 and md["tam_target_year"] is None
    for key in _OLD_BUILD_NON_OPTIONAL:
        assert isinstance(md[key], str) and md[key], key


def test_a_stale_or_partial_composite_label_gets_the_header_but_no_projection():
    """The 2-code label above (and production's stale 3364-only row) is a Census row the table
    did not backtest: header and scope line, never a projection."""
    from app.services.industry_dossier_service import IndustryDossier

    coll = TickerReportDataCollector()
    out = _make_collected_data()
    out.industry_tam = IndustryDossier(
        current_tam=247.0, future_tam=245.0, current_year="2024", future_year="2029",
        source_label="US Census AIES — Aerospace product and parts manufacturing (NAICS 3364)",
        cagr_5y_pct=-0.2, cagr_start_year=2017, industry="Aerospace & Defense",
        sector="Industrials", source_grain="industry",
    )
    md = TickerReportResponse.model_validate(coll.assemble_report(out, stage_a_fallback())).model_dump(
    )["moat_competition"]["market_dynamics"]
    assert md["market_size_label"] == "US industry revenue"
    assert all(md[k] is None for k in ("projection_basis", "projection_year", "projection_tam",
                                       "projection_target_year", "projection_target_tam",
                                       "projection_rate_pct", "projection_source_label",
                                       "projection_year_label", "projection_target_year_label"))


def test_a_stored_payload_without_the_projection_keys_validates():
    from app.schemas.ticker_report import MarketDynamicsResponse

    stored = {"industry": "Aerospace & Defense", "concentration": "fragmented", "cagr_5yr": 0.9,
              "current_tam": 342.8, "future_tam": 359.3, "current_year": "2024", "future_year": "2029",
              "lifecycle_phase": "mature", "tam_basis": "measured", "tam_year": 2024}
    md = MarketDynamicsResponse.model_validate(stored)
    assert md.projection_tam is None and md.market_size_label is None and md.scope_note is None


def test_a_floored_price_action_with_its_internal_keys_validates_and_strips():
    """The size floor hides the band (`expected_band_pct` None — shipped iOS hides the
    sub-label then) and adds `_earnings` / `_market` / `_floor` / `_window_start` /
    `_last_bar`. The RAW dict (underscore keys included) is what the caches store; the
    validated response must drop every one of them and keep the iOS-required fields."""
    from datetime import date as _d, timedelta as _td
    from app.schemas.ticker_report import PriceActionResponse

    end = _d(2026, 10, 29)
    dates, d = [], end
    while len(dates) < 200:
        if d.weekday() < 5:
            dates.append(d)
        d -= _td(days=1)
    dates.reverse()
    prices = [100.0]
    for i in range(1, 178):
        prices.append(prices[-1] * (1.05 if i % 2 else 1 / 1.05))
    ref = prices[-1]
    for k in range(1, 23):
        prices.append(ref * (1 - 0.206 * k / 22))
    out = _build_price_action(
        prices, prices[-1], [], [], recent_price_dates=dates,
        earnings_rows=[{"date": "2026-10-29", "epsActual": 0.52, "epsEstimated": 0.41}],
        market_series=[(dates[0], 500.0), (_d(2026, 9, 29), 500.0), (end, 504.5)],
        today=_d(2026, 10, 30),
    )
    assert out["_floor"] is not None and out["expected_band_pct"] is None
    payload = dict(out, narrative="test")
    model = PriceActionResponse.model_validate(payload)
    dumped = model.model_dump()
    assert not any(k.startswith("_") for k in dumped)
    assert dumped["expected_band_pct"] is None
    for k in ("prices", "current_price", "narrative", "change_pct", "direction",
              "window_label", "tag"):
        assert dumped[k] is not None, k
    import json as _j
    _j.dumps(out, allow_nan=False)


# ── The drill-down's second legend line (2026-11-13): `current_*` on DeepDiveMetricResponse ──
#
# `current_period` (Growth, owner decision "Name the periods") joins `current_value` /
# `current_peer_median` / `current_score`. Every one is Optional on BOTH sides: a report
# generated before 2026-11-13 has none, a TTM row never has `current_period`, and a
# shipped build ignores a key it does not know.

_CURRENT_LINE_WIRE = {
    "current_value": "currentValue",
    "current_peer_median": "currentPeerMedian",
    "current_score": "currentScore",
    "current_period": "currentPeriod",
}
_DEEP_DIVE_METRIC_DTO = r"struct\s+DeepDiveMetricDTO\s*:\s*(?:nonisolated\s+)?Codable\s*\{"


def _current_line_decoded_optionally(src: str) -> bool:
    fields = _swift_dto_fields(_swift_decl_body(src, _DEEP_DIVE_METRIC_DTO))
    return all(fields.get(wire) == (name, True) for wire, name in _CURRENT_LINE_WIRE.items())


def test_the_ios_deep_dive_metric_dto_decodes_the_current_line_optionally():
    from app.schemas.ticker_report import DeepDiveMetricResponse

    for wire in _CURRENT_LINE_WIRE:
        field = DeepDiveMetricResponse.model_fields[wire]
        assert field.default is None and not field.is_required(), wire
    src = _IOS_REPORT_DTOS.read_text()
    assert _current_line_decoded_optionally(src)
    # Non-vacuous: a REQUIRED `currentPeriod` would crash every TTM row and every old report…
    assert not _current_line_decoded_optionally(
        src.replace("let currentPeriod: String?", "let currentPeriod: String", 1))
    # …a wrong wire key would read nil forever…
    assert not _current_line_decoded_optionally(
        src.replace('case currentPeriod = "current_period"',
                    'case currentPeriod = "currentPeriod"', 1))
    # …and a key living only in a comment is not decoded.
    assert not _current_line_decoded_optionally(
        src.replace('case currentPeriod = "current_period"',
                    '// case currentPeriod = "current_period"', 1))


@pytest.mark.parametrize("case", ["growth", "ttm", "old_report"])
def test_the_current_line_survives_the_wire_in_every_shape(case):
    """The exact encode iOS decodes: a Growth row names its fiscal year, a TTM row names none
    (null on the wire), and a report from before the fields existed lacks the keys."""
    from app.schemas.ticker_report import DeepDiveMetricResponse

    if case == "growth":
        snap = SnapshotItemResponse(category="Growth", rating=4, metrics=[
            SnapshotMetricResponse(name="Revenue Growth (YoY)", value="+34.3%",
                                   metric_key="revenue_growth", score=5,
                                   numeric_value=34.33, period_label="FY2026")])
        title, key = "Growth", "revenue_growth"
    else:
        snap = SnapshotItemResponse(category="Price", rating=4, metrics=[
            SnapshotMetricResponse(name="P/E (0.62x sector avg 29.3)", value="18.21",
                                   metric_key="pe", score=5, peer_level="industry",
                                   numeric_value=18.2134, peer_median=29.3172)])
        title, key = "Valuation", "pe"
    history = {key: {"unit": "percent" if case == "growth" else "x",
                     "annual": [{"period": "2026", "value": 1.0}], "quarterly": []}}
    from app.services.agents.ticker_report_data_collector import _snapshot_to_card

    card = DeepDiveMetricCardResponse.model_validate(
        _snapshot_to_card(title, snap, history_lookup=history))
    wire = json.loads(json.dumps(card.model_dump(mode="json"), allow_nan=False))
    row = wire["metrics"][0]
    if case == "old_report":
        for k in _CURRENT_LINE_WIRE:
            row.pop(k)
    back = DeepDiveMetricResponse.model_validate(row)
    if case == "growth":
        assert (back.current_value, back.current_peer_median, back.current_score,
                back.current_period) == (34.33, None, 5, "FY2026")
        assert row["current_peer_median"] is None, "present as null, never a made-up median"
    elif case == "ttm":
        assert (back.current_value, back.current_peer_median, back.current_score,
                back.current_period) == (18.2134, 29.3172, 5, None)
        assert "current_period" in row and row["current_period"] is None
    else:
        assert all(getattr(back, k) is None for k in _CURRENT_LINE_WIRE)


# ── The Congress lock pair (owner 2026-12-21, "Gate it like Holders") ─────────
#
# A plan without Congress gets the report's Hidden Market Signals card with `congress` and
# `congress_unavailable` null, `congress_locked` true, `congress_tier_required` "pro" and, when
# the stored block had rows, an empty `insight` (`report_congress_gate`). Paid plans and every
# report from before the gate carry no lock, so both keys are OPTIONAL on both sides: a required
# key on iOS would fail every report's decode.

_LOCK_WIRE = {"congress_locked": ("congressLocked", True),
              "congress_tier_required": ("congressTierRequired", True)}
_HMS_DTO = r"struct\s+HiddenMarketSignalsDTO\s*:\s*(?:nonisolated\s+)?Codable\s*\{"
_GATE_MEMBER = "Quill Featherstone"


def _report_with_congress_rows() -> dict:
    report = TickerReportDataCollector().assemble_report(_make_collected_data(), stage_a_fallback())
    report["hidden_market_signals"] = {
        "congress": {
            "num_buyers": 1, "num_sellers": 0, "total_buys_in_millions": 0.375,
            "total_sells_in_millions": 0.0, "net_direction": "buy", "period": "Last 12 Months",
            "trades": [{"name": _GATE_MEMBER, "role": "Representative (ZZ-99)",
                        "date": "2026-11-02", "change_in_millions": 0.375,
                        "amount_range": "$250,001 - $500,000", "amount_range_max_millions": 0.5,
                        "owner": "Spouse", "transaction_type": "Purchase",
                        "price_at_transaction": 0.0, "disclosure_date": "2026-11-20"}],
        },
        "short_interest": {"percent_of_float": 2.1, "days_to_cover": 1.4, "history": []},
        "insight": "Members of Congress were net buyers while short sellers sat still.",
        "congress_unavailable": True,
    }
    return report


@pytest.mark.parametrize("tier", ["free", None, "", "gold"])
def test_a_report_gated_for_a_locked_plan_validates_and_crosses_the_wire(tier):
    import app.api.v1.endpoints.ticker_report as tr

    # The direct door's own two steps: `_validate_report` dumps the stored report, and
    # `_for_caller` gates that dump on the way out.
    full, err = tr._validate_report(_report_with_congress_rows(), "AAPL", "warren_buffett")
    assert err is None
    gated = tr._for_caller(full, {"id": "u-parity", "tier": tier})
    wire = json.loads(json.dumps(
        TickerReportResponse.model_validate(gated).model_dump(mode="json"), allow_nan=False))
    hms = wire["hidden_market_signals"]
    assert hms["congress"] is None and hms["congress_unavailable"] is None
    assert hms["congress_locked"] is True and hms["congress_tier_required"] == "pro"
    assert hms["insight"] == ""
    assert hms["short_interest"]["percent_of_float"] == 2.1
    assert _GATE_MEMBER not in json.dumps(wire)
    # The dump the caches keep is whole.
    assert full["hidden_market_signals"]["congress"]["trades"][0]["name"] == _GATE_MEMBER


@pytest.mark.parametrize("tier", ["pro", "premium"])
def test_a_paid_report_carries_the_lock_pair_as_null(tier):
    from app.services.report_congress_gate import gate_report_congress

    full = TickerReportResponse.model_validate(_report_with_congress_rows()).model_dump()
    assert gate_report_congress(full, tier, user_id="u-parity") is full
    hms = json.loads(json.dumps(full))["hidden_market_signals"]
    assert hms["congress_locked"] is None and hms["congress_tier_required"] is None
    assert hms["congress"]["trades"][0]["name"] == _GATE_MEMBER


def _lock_pair_decoded_optionally(src: str) -> bool:
    fields = _swift_dto_fields(_swift_decl_body(src, _HMS_DTO))
    return all(fields.get(wire) == want for wire, want in _LOCK_WIRE.items())


def test_the_lock_pair_is_optional_on_both_sides():
    from app.schemas.ticker_report import HiddenMarketSignalsResponse

    for wire in _LOCK_WIRE:
        field = HiddenMarketSignalsResponse.model_fields[wire]
        assert field.default is None and not field.is_required(), wire
    src = _IOS_REPORT_DTOS.read_text()
    assert _lock_pair_decoded_optionally(src)
    # Non-vacuous: a REQUIRED key fails every paid and pre-gate report's decode…
    assert not _lock_pair_decoded_optionally(
        src.replace("let congressLocked: Bool?", "let congressLocked: Bool", 1))
    # …a wrong wire key reads nil forever (the lock card never shows)…
    assert not _lock_pair_decoded_optionally(
        src.replace('case congressLocked = "congress_locked"',
                    'case congressLocked = "congressLocked"', 1))
    # …and a key living only in a comment is not decoded.
    assert not _lock_pair_decoded_optionally(
        src.replace('case congressTierRequired = "congress_tier_required"',
                    '// case congressTierRequired = "congress_tier_required"', 1))


# ── iOS: CapitalAllocationDTO decodes `currency_mixed` OPTIONALLY (2026-12-22) ───────────────
# True when the capital block's amounts are in two currencies (a filer under four quarters past
# a change of reporting currency): the app prints them with no symbol. Every report stored
# before 2026-12-22 lacks the key, so the iOS field must be Optional. The service half and the
# app's use of it: test_soc_currency_mixed_2026_12_22.py.


def _capital_dto_fields(src: str) -> dict[str, tuple[str, bool]]:
    return _swift_dto_fields(_swift_decl_body(
        src, r"struct\s+CapitalAllocationDTO\s*:\s*(?:nonisolated\s+)?Codable\s*\{"))


def test_the_ios_capital_allocation_dto_decodes_currency_mixed_as_optional():
    src = _IOS_REPORT_DTOS.read_text()
    assert _capital_dto_fields(src).get("currency_mixed") == ("currencyMixed", True)
    # Non-vacuous: REQUIRED would fail every report stored before the field on decode…
    assert _capital_dto_fields(
        src.replace("let currencyMixed: Bool?", "let currencyMixed: Bool", 1)
    ).get("currency_mixed") == ("currencyMixed", False)
    # …and a wrong wire key would read nil forever.
    assert "currency_mixed" not in _capital_dto_fields(
        src.replace('case currencyMixed = "currency_mixed"', 'case currencyMixed = "currencyMixed"', 1))


@pytest.mark.parametrize("mixed", [True, False, None])
def test_every_required_ios_capital_field_is_on_the_wire(mixed):
    """Decode parity against the dumped block: every non-Optional iOS field is present and
    non-null; `currency_mixed` is a bool, or null for a payload built before the field."""
    soc = _make_signal_of_confidence().model_copy(update={
        "currency_mixed": mixed, "reporting_currency": None if mixed else "TWD"})
    block = _build_capital_allocation_block(soc)
    wire = json.loads(CapitalAllocationResponse.model_validate(block).model_dump_json())
    for key, (name, optional) in _capital_dto_fields(_IOS_REPORT_DTOS.read_text()).items():
        if not optional:
            assert key in wire and wire[key] is not None, f"iOS requires {key} ({name})"
    assert wire["currency_mixed"] is mixed
    assert wire["reporting_currency"] == (None if mixed else "TWD")
