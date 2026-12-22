"""The report's competitor list from the checked competitor map (2026-12-21).

Owner, on Intel's report (Micron, NVIDIA, TSMC, Broadcom, SK hynix): "the most competitor
should be TSM and MU ... fix them all. all companies." Decision: "10-K first, then AI".
`_build_competitors(direct_rows=...)` keeps the map's most-direct-first order instead of
picking the five largest by market cap, and pass 2 uses the map's tickers as the peers.
Hermetic: the map service is a stub.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

import app.services.competitor_map_service as cms
from app.services.agents import ticker_report_data_collector as C
from app.services.agents.ticker_report_data_collector import _build_competitors

# ── _build_competitors: direct mode ───────────────────────────────────

_INTC = {"symbol": "INTC", "companyName": "Intel Corporation", "cik": "0000050863",
         "mktCap": 1.0e11, "sector": "Technology"}


def _p(sym, cap, cik, name=None, **extra):
    return {"symbol": sym, "companyName": name or f"{sym} Corp", "mktCap": cap, "cik": cik,
            "sector": "Technology", **extra}


# The semiconductor universe by size: what the old list picked from.
_SEMIS = [
    _p("NVDA", 5.5e12, "1045810"), _p("AAPL", 3.9e12, "320193"), _p("TSM", 2.3e12, "1046179"),
    _p("AVGO", 1.7e12, "1730168"), _p("MU", 1.17e12, "723125"), _p("AMD", 3.0e11, "2488"),
    _p("QCOM", 1.8e11, "804328"), _p("MRVL", 9.0e10, "1835632"),
]
_RATIOS = {p["symbol"]: {"returnOnCapitalEmployed": 0.12} for p in _SEMIS}


def _map_row(ticker, segment="PC and server processors", basis="filing"):
    return {"ticker": ticker, "name": f"{ticker} Corp", "segment": segment, "basis": basis}


def _ranks(rows):
    return {r["ticker"]: i + 1 for i, r in enumerate(rows)
            if isinstance(r, dict) and isinstance(r.get("ticker"), str)}


def _build(direct_rows=None, profiles=None, ratios=None, focal=_INTC):
    rows = direct_rows or []
    return _build_competitors(
        my_ticker="INTC", my_profile=focal, my_ratios=[], my_revenue_growth=None,
        peer_profiles=profiles if profiles is not None else _SEMIS,
        peer_ratios=ratios if ratios is not None else _RATIOS,
        peer_ranks=_ranks(rows) if rows else {p["symbol"]: i + 1 for i, p in enumerate(_SEMIS)},
        n_total_peers=len(rows) if rows else len(_SEMIS),
        focal_roic_ttm=0.12, direct_rows=direct_rows,
    )


def test_intel_keeps_amd_first_although_it_is_not_among_the_five_largest():
    """The screenshot's bug and its fix in one: without the map the list is the five largest
    (AMD is sixth and cut); with it, the map's order, AMD first."""
    old = [r["ticker"] for r in _build()]
    assert "AMD" not in old and set(old) == {"NVDA", "AAPL", "TSM", "AVGO", "MU"}

    direct = [_map_row("AMD"), _map_row("TSM", "Contract chip manufacturing"),
              _map_row("QCOM", "Arm PC processors"), _map_row("AAPL", basis="knowledge"),
              _map_row("NVDA", "Data center accelerators", basis="knowledge"), _map_row("MRVL")]
    rows = _build(direct)
    assert [r["ticker"] for r in rows] == ["AMD", "TSM", "QCOM", "AAPL", "NVDA"]
    assert rows[0]["segment"] == "PC and server processors" and rows[0]["basis"] == "filing"
    assert rows[1]["segment"] == "Contract chip manufacturing"
    assert rows[3]["basis"] == "knowledge"
    # equal ROIC: the score is the directness of the map rank alone, highest first
    scores = [r["competitive_score"] for r in rows]
    assert scores == sorted(scores, reverse=True) and scores[0] > scores[-1]


def test_the_map_order_is_kept_even_when_a_later_rival_scores_higher():
    ratios = {**_RATIOS, "AMD": {"returnOnCapitalEmployed": -0.20},
              "TSM": {"returnOnCapitalEmployed": 0.60}}
    rows = _build([_map_row("AMD"), _map_row("TSM"), _map_row("QCOM")], ratios=ratios)
    assert [r["ticker"] for r in rows] == ["AMD", "TSM", "QCOM"]
    assert rows[1]["competitive_score"] > rows[0]["competitive_score"], "anti-vacuity"


def test_a_rival_without_a_profile_today_is_skipped_and_the_next_fills_in():
    direct = [_map_row(t) for t in ("GONE", "AMD", "TSM", "QCOM", "AAPL", "NVDA", "MRVL")]
    rows = _build(direct)
    assert [r["ticker"] for r in rows] == ["AMD", "TSM", "QCOM", "AAPL", "NVDA"]


def test_the_company_itself_and_a_second_listing_are_skipped():
    profiles = _SEMIS + [_p("INTCX", 1e9, "50863", name="Intel Corporation"),
                         _p("2330.TW", 7e13, "1046179", currency="TWD")]
    direct = [_map_row("INTCX"), _map_row("TSM"), _map_row("2330.TW"), _map_row("AMD")]
    rows = _build(direct, profiles=profiles)
    assert [r["ticker"] for r in rows] == ["TSM", "AMD"]


def test_size_never_chooses_a_direct_row_but_a_dead_listing_is_skipped():
    profiles = [
        _p("TINY", 3.0e8, "111"),                         # below the old $5B floor: kept
        _p("ZERO", 0, "222"),                              # no cap at all: skipped
        _p("FX", 5.0e12, "333", currency="XYZ"),           # no rate: size unknown, kept
        _p("AMD", 3.0e11, "2488"),
    ]
    ratios = {t: {"returnOnCapitalEmployed": 0.12} for t in ("TINY", "ZERO", "FX", "AMD")}
    rows = _build([_map_row(t) for t in ("TINY", "ZERO", "FX", "AMD")], profiles=profiles,
                  ratios=ratios)
    assert [r["ticker"] for r in rows] == ["TINY", "FX", "AMD"]
    assert all(r["market_share_percent"] == 0.0 for r in rows)


def test_no_usable_mapped_rival_is_an_empty_list():
    assert _build([_map_row("GONE"), _map_row("ALSO")]) == []


def test_garbage_map_rows_are_ignored_and_an_all_garbage_map_is_the_fallback():
    direct = [None, {"ticker": None}, {"ticker": "  "}, _map_row("AMD"), _map_row("AMD"),
              {"ticker": "tsm", "segment": None, "basis": None}]
    rows = _build(direct)
    assert [r["ticker"] for r in rows] == ["AMD", "TSM"]
    assert "segment" not in rows[1] and "basis" not in rows[1]
    fallback = _build([None, {"ticker": 5}])
    assert {r["ticker"] for r in fallback} == {"NVDA", "AAPL", "TSM", "AVGO", "MU"}


def test_a_long_or_odd_segment_and_basis_are_bounded():
    direct = [{"ticker": "AMD", "segment": "s" * 200, "basis": "web"},
              {"ticker": "TSM", "segment": ["x"], "basis": "knowledge"}]
    rows = _build(direct)
    assert len(rows[0]["segment"]) == 48 and "basis" not in rows[0]
    assert "segment" not in rows[1] and rows[1]["basis"] == "knowledge"


def test_the_fallback_rows_carry_no_segment_or_basis():
    assert all("segment" not in r and "basis" not in r for r in _build())


# ── pass 2: the map decides the peers ─────────────────────────────────

class _Fmp:
    def __init__(self, names: Dict[str, str] = None):
        self.profile_calls: List[List[str]] = []
        self.names = names or {}

    async def get_company_profiles_batch(self, tickers, failed=None):
        self.profile_calls.append(list(tickers))
        return [{"symbol": t, "companyName": self.names.get(t, t), "mktCap": 1e11}
                for t in tickers]

    async def get_ratios_ttm(self, sym):
        return [{"operatingProfitMarginTTM": 0.2}]

    async def get_key_metrics_ttm(self, sym):
        return [{"returnOnInvestedCapitalTTM": 0.15, "marketCap": 3.1e13}]

    async def _make_request(self, path, params=None):
        return [{"revenueGrowth": 0.1}]


def _pass_two(monkeypatch, result: Any, *, raises: BaseException = None, fmp=None,
              map_wait: "asyncio.Event" = None, aggregates=None, universe=None,
              on_error=None):
    import app.services.ip_intel_service as ips

    class _NoIp:
        async def get_ip_intel(self, ticker, profile):
            return None

    asked: Dict[str, Any] = {}

    class _Map:
        async def get_map(self, ticker, profile, *, timeout=None):
            asked.update(ticker=ticker, profile=profile, timeout=timeout)
            if map_wait is not None:
                # A cold map: it only finishes once the independent reads have started.
                try:
                    await asyncio.wait_for(map_wait.wait(), 2)
                    asked["overlapped"] = True
                except asyncio.TimeoutError:
                    asked["overlapped"] = False
            if raises is not None:
                raise raises
            return result

    universe_reads: List[str] = []

    def _universe(industry, exclude):
        universe_reads.append(industry)
        if universe is not None:
            return universe(industry, exclude)
        return ["U1", "U2"]

    async def _no_history(industry, sector):
        return {}

    async def _no_rows(*a, **k):
        return []

    async def _same(ticker, si, **k):
        return si

    async def _no_aggregates(_sector):
        return None

    import app.services.industry_dossier_service as ids

    class _NoDossier:
        async def get_or_compute_dossier_with_status(self, *, industry, sector):
            return None, False

    monkeypatch.setattr(ids, "get_industry_dossier_service", lambda: _NoDossier())
    monkeypatch.setattr(ips, "get_ip_intel_service", lambda: _NoIp())
    monkeypatch.setattr(cms, "get_competitor_map_service", lambda: _Map())
    monkeypatch.setattr(C, "_industry_universe_peers", _universe)
    monkeypatch.setattr(C, "_note_universe_hole", lambda out, ticker, industry: None)
    monkeypatch.setattr(C, "get_sector_aggregates", aggregates or _no_aggregates)
    monkeypatch.setattr(C, "insider_split_rows", _no_rows)
    monkeypatch.setattr(C, "restate_short_interest_for_splits", _same)
    coll = C.TickerReportDataCollector.__new__(C.TickerReportDataCollector)
    monkeypatch.setattr(coll, "_fetch_sector_benchmark_history", _no_history)
    coll.fmp = fmp if fmp is not None else _Fmp()
    out = C.CollectedTickerData(ticker="INTC", persona_key="warren_buffett",
                                profile={"industry": "Semiconductors", "sector": "Technology"})
    out.peer_tickers = ["P1", "P2"]
    async def _run():
        try:
            await coll._fetch_dependent(out)
        except Exception:
            if on_error is not None:
                # Still inside the loop: let a cancel that was sent be delivered, then look
                # (asyncio.run cancels every leftover task on its way out, so looking after
                # it proves nothing).
                for _ in range(5):
                    await asyncio.sleep(0)
                on_error()
            raise

    asyncio.run(asyncio.wait_for(_run(), 10))
    return out, coll, asked, universe_reads


_ROWS = (_map_row("AMD"), _map_row("TSM"), _map_row("QCOM"))


def test_a_built_map_is_the_peer_list_in_its_order(monkeypatch):
    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS)
    out, coll, asked, universe = _pass_two(monkeypatch, result)
    assert out.competitor_map == [dict(r) for r in _ROWS]
    assert out.peer_ranks == {"AMD": 1, "TSM": 2, "QCOM": 3}
    assert coll.fmp.profile_calls == [["AMD", "TSM", "QCOM"]]
    assert universe == [], "the industry universe is not read when the map has rows"
    assert out.degraded_sections == []
    assert asked["ticker"] == "INTC" and asked["timeout"] == pytest.approx(
        C.settings.COMPETITOR_MAP_TIMEOUT_SECONDS)


def test_a_map_built_while_a_source_was_down_is_used_and_does_not_degrade(monkeypatch):
    """Rows built from knowledge only (SEC unreachable) are a real list: used, and the
    report stays shareable — degrading would cost every later reader a whole report run.
    The service itself rebuilds such a map later. Mutation: the degraded mark applied to
    every transient result."""
    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS, transient=True)
    out, _, _, universe = _pass_two(monkeypatch, result)
    assert [r["ticker"] for r in out.competitor_map] == ["AMD", "TSM", "QCOM"]
    assert out.degraded_sections == [] and universe == []


@pytest.mark.parametrize("result, degraded", [
    (cms.CompetitorMap(status=cms.STATUS_UNAVAILABLE, reason="timeout", transient=True), True),
    (cms.CompetitorMap(status=cms.STATUS_UNAVAILABLE, reason="disabled"), False),
    (cms.CompetitorMap(status=cms.STATUS_EMPTY, reason="built"), False),
    (cms.CompetitorMap(status=cms.STATUS_EMPTY, reason="built", transient=True), True),
])
def test_no_map_falls_back_to_industry_peers(monkeypatch, result, degraded):
    out, coll, _, universe = _pass_two(monkeypatch, result)
    assert out.competitor_map == []
    assert universe == ["Semiconductors"]
    assert coll.fmp.profile_calls == [["P1", "P2", "U1", "U2"]]
    assert out.degraded_sections == (["competitor_map:transient"] if degraded else [])


def test_a_bug_in_the_map_service_degrades_to_the_fallback(monkeypatch):
    out, _, _, universe = _pass_two(monkeypatch, None, raises=KeyError("bug"))
    assert out.competitor_map == [] and universe == ["Semiconductors"]
    assert out.degraded_sections == ["competitor_map:transient"]


def test_the_map_survives_the_collection_cache_round_trip():
    """The real `ticker_data_cache` writer and reader (the collection is shared for the day):
    a report built from the cached collection keeps the direct list. Mutation: the field
    dropped from the serialized row (the reader rebuilds it as [] and the report falls back
    to industry peers until the close)."""
    import dataclasses
    import json

    from app.services import ticker_data_cache as tdc

    out = C.CollectedTickerData(ticker="INTC", persona_key="warren_buffett",
                                profile={"symbol": "INTC", "companyName": "Intel Corporation"})
    out.computed = {"x": 1.0}
    out.competitor_map = [dict(r) for r in _ROWS]
    row = tdc._serialize(out)
    assert row is not None and row["competitor_map"] == [dict(r) for r in _ROWS]
    back = tdc._deserialize(json.loads(json.dumps(row)),
                            {f.name for f in dataclasses.fields(out)})
    assert back is not None and back.competitor_map == [dict(r) for r in _ROWS]
    assert C.CollectedTickerData(ticker="X", persona_key="y").competitor_map == []


def test_a_cold_map_overlaps_the_reads_that_do_not_need_the_peer_list(monkeypatch):
    """The map waits up to COMPETITOR_MAP_TIMEOUT_SECONDS on a miss; the sector, TAM and
    insider reads must already be running. Mutation: those tasks awaited after the map (the
    map's wait never sees them start)."""
    started = asyncio.Event()

    async def _aggregates(_sector):
        started.set()
        return None

    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS)
    out, _, asked, _ = _pass_two(monkeypatch, result, map_wait=started, aggregates=_aggregates)
    assert asked["overlapped"] is True
    assert [r["ticker"] for r in out.competitor_map] == ["AMD", "TSM", "QCOM"]


def test_a_failure_after_the_map_cancels_the_reads_already_running(monkeypatch):
    """Nothing is left running after pass 2 fails. Mutation: no `finally` cancel."""
    seen: Dict[str, Any] = {}

    async def _aggregates(_sector):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            seen["cancelled"] = True
            raise

    def _boom(industry, exclude):
        raise RuntimeError("universe bug")

    result = cms.CompetitorMap(status=cms.STATUS_UNAVAILABLE, reason="disabled")
    in_time: Dict[str, Any] = {}
    with pytest.raises(RuntimeError, match="universe bug"):
        _pass_two(monkeypatch, result, aggregates=_aggregates, universe=_boom,
                  on_error=lambda: in_time.update(seen))
    assert in_time.get("cancelled") is True


def test_no_usable_mapped_rival_falls_back_to_industry_peers_for_this_report(monkeypatch):
    """Every mapped ticker's profile now names another company: an empty Competitors section
    would be shared until the close, so this report takes the industry-peer list, read
    afresh. Mutation: no fallback (out.competitor_map kept, an empty table)."""
    fmp = _Fmp(names={"AMD": "Amdocs Limited", "TSM": "Tsingtao Mining", "QCOM": "Q Comm"})
    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS)
    out, coll, _, universe = _pass_two(monkeypatch, result, fmp=fmp)
    assert out.competitor_map == []
    assert universe == ["Semiconductors"]
    assert coll.fmp.profile_calls == [["AMD", "TSM", "QCOM"], ["P1", "P2", "U1", "U2"]]
    assert out.peer_ranks == {"P1": 1, "P2": 2, "U1": 3, "U2": 4}
    assert [p["symbol"] for p in out.peer_profiles] == ["P1", "P2", "U1", "U2"]
    assert out.degraded_sections == []


def test_one_usable_mapped_rival_keeps_the_map(monkeypatch):
    fmp = _Fmp(names={"AMD": "Amdocs Limited", "TSM": "Tsingtao Mining"})
    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS)
    out, coll, _, universe = _pass_two(monkeypatch, result, fmp=fmp)
    assert [r["ticker"] for r in out.competitor_map] == ["AMD", "TSM", "QCOM"]
    assert universe == [] and coll.fmp.profile_calls == [["AMD", "TSM", "QCOM"]]


def test_a_class_share_rival_joins_its_profile_whichever_separator_fmp_echoes():
    """The map holds BRK-B; FMP's profile echoes BRK.B. Mutation: an exact-symbol lookup."""
    profiles = [_p("BRK.B", 1.0e12, "1067983", name="BRK-B Corp"), _p("AMD", 3e11, "2488")]
    ratios = {"BRK-B": {"returnOnCapitalEmployed": 0.12},
              "AMD": {"returnOnCapitalEmployed": 0.12}}
    rows = _build([_map_row("BRK-B"), _map_row("AMD")], profiles=profiles, ratios=ratios)
    assert [r["ticker"] for r in rows] == ["BRK-B", "AMD"]


def test_a_rival_that_stopped_trading_is_skipped():
    profiles = [_p("DEAD", 2e11, "999", isActivelyTrading=False), _p("AMD", 3e11, "2488")]
    ratios = {t: {"returnOnCapitalEmployed": 0.12} for t in ("DEAD", "AMD")}
    rows = _build([_map_row("DEAD"), _map_row("AMD")], profiles=profiles, ratios=ratios)
    assert [r["ticker"] for r in rows] == ["AMD"]


def test_direct_rows_usable_needs_a_ratio_to_score():
    rows = [_map_row("AMD")]
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, _RATIOS, rows) is True
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, {"AMD": {}}, rows) is False
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, {"AMD": {"revenueGrowth": "x"}},
                                 rows) is False
    assert C._direct_rows_usable("INTC", _INTC, [], _RATIOS, rows) is False
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, _RATIOS, [None, {}]) is False


# ── Review of the fix pass (2026-12-21) ───────────────────────────────

class _RateLimitedOnMap(_Fmp):
    """FMP answers 429 to every mapped rival's profile (the batch call names what it lost in
    `failed`, as `fmp.get_company_profiles_batch` does), then recovers for the industry peers."""

    async def get_company_profiles_batch(self, tickers, failed=None):
        from app.integrations.fmp import FMPRateLimitException
        if "AMD" in tickers:
            self.profile_calls.append(list(tickers))
            for _ in tickers:
                failed.append(FMPRateLimitException("429 Too Many Requests"))
            return []
        return await super().get_company_profiles_batch(tickers, failed)


def test_mapped_rivals_lost_to_an_outage_fall_back_but_are_never_shared(monkeypatch):
    """The industry-peer list shown after a 429 burst on the mapped rivals is for this reader
    only: shared until the close, every reader would get the old 'largest same-industry' list
    (Micron for Intel). Mutation: the transient failures cleared without a degraded mark."""
    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS)
    out, coll, _, universe = _pass_two(monkeypatch, result, fmp=_RateLimitedOnMap())
    assert out.competitor_map == [] and universe == ["Semiconductors"]
    assert coll.fmp.profile_calls == [["AMD", "TSM", "QCOM"], ["P1", "P2", "U1", "U2"]]
    assert out.degraded_sections == ["competitor_map:transient"]


class _RoicOnly(_Fmp):
    """Every company answers ROIC and nothing else, and the focal company has none."""

    async def get_ratios_ttm(self, sym):
        return [{}]

    async def get_key_metrics_ttm(self, sym):
        return [] if sym == "INTC" else [{"returnOnInvestedCapitalTTM": 0.15}]

    async def _make_request(self, path, params=None):
        return []


def test_rivals_with_roic_alone_and_no_focal_roic_are_not_usable(monkeypatch):
    """`_build_competitors` scores ROIC only against the focal ROIC: with none, ROIC-only
    rivals all drop and an empty section would be shared. Mutation: ROIC counted whatever the
    focal has (the map kept, an empty table)."""
    result = cms.CompetitorMap(status=cms.STATUS_OK, rows=_ROWS)
    out, coll, _, universe = _pass_two(monkeypatch, result, fmp=_RoicOnly())
    assert out.competitor_map == [] and universe == ["Semiconductors"]
    assert out.degraded_sections == []


def test_direct_rows_usable_counts_roic_only_when_the_focal_roic_scores():
    rows = [_map_row("AMD")]
    roic_only = {"AMD": {"returnOnCapitalEmployed": 0.12}}
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, roic_only, rows) is True
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, roic_only, rows,
                                 roic_scorable=False) is False
    margin = {"AMD": {"operatingProfitMargin": 0.2}}
    assert C._direct_rows_usable("INTC", _INTC, _SEMIS, margin, rows,
                                 roic_scorable=False) is True


def test_focal_roic_scorable_reads_every_figure_the_scorer_reads(monkeypatch):
    out = C.CollectedTickerData(ticker="INTC", persona_key="warren_buffett",
                                profile={"industry": "Semiconductors"})
    assert C._focal_roic_scorable(out, None) is False
    assert C._focal_roic_scorable(out, [{"returnOnInvestedCapitalTTM": 0.1}]) is True
    assert C._focal_roic_scorable(out, [{"returnOnInvestedCapitalTTM": float("nan")}]) is False
    out.key_metrics = [{"returnOnInvestedCapital": 0.1}]
    assert C._focal_roic_scorable(out, None) is True
    out.key_metrics = []
    out.ratios = [{"returnOnCapitalEmployed": 0.1}]
    assert C._focal_roic_scorable(out, None) is True
    monkeypatch.setattr(C, "_score_excluded", lambda _out: frozenset({"roic"}))
    assert C._focal_roic_scorable(out, [{"returnOnInvestedCapitalTTM": 0.1}]) is False


def test_reads_cancelled_by_a_failure_log_no_unretrieved_exception(monkeypatch, caplog):
    """The independent gather is cancelled and never awaited when pass 2 fails: asyncio would
    log 'exception was never retrieved' at ERROR (a Sentry event). Mutation: no done callback."""
    import gc
    import logging

    async def _slow(_sector):
        await asyncio.sleep(30)

    def _boom(industry, exclude):
        raise RuntimeError("universe bug")

    result = cms.CompetitorMap(status=cms.STATUS_UNAVAILABLE, reason="disabled")
    caplog.set_level(logging.ERROR, logger="asyncio")
    with pytest.raises(RuntimeError, match="universe bug"):
        _pass_two(monkeypatch, result, aggregates=_slow, universe=_boom, on_error=lambda: None)
    gc.collect()
    assert not [r for r in caplog.records if "never retrieved" in r.getMessage()]
