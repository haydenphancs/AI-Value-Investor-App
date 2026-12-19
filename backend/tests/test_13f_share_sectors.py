"""The 13F Sector Exposure donut is built from the SHARE holdings (2026-12-10, version 5).

Found 2026-12-10 on Michael Burry's profile (Scion Asset Management, CIK 0001649339, last
13F = Q3 2025). His stock book is MOH 43.5% / LULU 32.4% / SLM 24.2%, but the donut read
"Technology 79.5%" and the AI summary said "strong emphasis on the Technology sector". The
donut came from FMP's `institutional-ownership/holder-industry-breakdown`, which weights put /
call rows at their UNDERLYING's notional, and Scion's biggest rows were PLTR and NVDA PUTS:
bets AGAINST technology. The holdings stopped counting option rows on 2026-10-09
(`thirteen_f_holdings`); the donut never followed. It is the free preview of every whale
profile, so every user saw it.

Owner approved the fix 2026-12-10 ("Yes, fix it too"). Both writers now bucket the stored
share holdings by each ticker's company-profile sector (`_whale_common.sectors_from_holdings`):
- ETF / fund / placeholder / unknown label / no ticker → "Other";
- a failed lookup over 5% of the book → NO donut and NO raw_hash (a missing donut, never a
  wrong one);
- summaries never quote "Other";
- a re-derivation of a group already stored for the quarter posts no new alert.

Hermetic: real Scion rows from FMP (recorded 2026-12-10) feed a fake FMP and the in-memory
Supabase of `test_thirteen_f_gap_quarter.py`. No network.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

import scripts.hydrate_whales as hw
from app.services import whale_service as wsvc
from app.services._whale_common import (
    SECTOR_OTHER,
    SECTOR_STAMP_VERSION,
    SECTOR_UNRESOLVED_MAX_PCT,
    THIRTEEN_F_DIFF_VERSION,
    carried_sector_map,
    profile_sector,
    sector_classify_prefix,
    sectors_from_holdings,
    stamp_holding_sectors,
    top_named_sectors,
    uncompared_13f_behavior,
    uncompared_13f_sentiment,
    select_13f_comparison,
)
from app.services.whale_service import WhaleService
from tests.test_thirteen_f_gap_quarter import _Actions, _MemSB, _Resp, _dates

SCION_CIK = "0001649339"
Q3_25, Q2_25 = (2025, 3), (2025, 2)


def _r(sym, name, cusip, shares, value, put_call="", cls="COM"):
    return {
        "symbol": sym, "nameOfIssuer": name, "securityCusip": cusip, "shares": shares,
        "value": value, "putCallShare": put_call, "sharesType": "SH", "titleOfClass": cls,
    }


# Scion's real 13F rows as FMP serves them (/stable/institutional-ownership/extract).
SCION = {
    Q3_25: [
        _r(None, "BRUKER CORP", "116794207", 48334, 13137181, cls="6.375 PREF SER A"),
        _r("LULU", "LULULEMON ATHLETICA INC", "550021109", 100000, 17793000),
        _r("MOH", "MOLINA HEALTHCARE INC", "60855R100", 125000, 23920000),
        _r("PLTR", "PALANTIR TECHNOLOGIES INC", "69608A108", 5000000, 912100000, "PUT", "CL A"),
        _r("PFE", "PFIZER INC", "717081103", 6000000, 152880000, "CALL"),
        _r("SLM", "SLM CORP", "78442P106", 480054, 13287895),
        _r("NVDA", "NVIDIA CORPORATION", "67066G104", 1000000, 186580000, "PUT"),
        _r("HAL", "HALLIBURTON CO", "406216101", 2500000, 61500000, "CALL"),
    ],
    Q2_25: [
        _r("EL", "LAUDER ESTEE COS INC", "518439104", 150000, 12120000, cls="CL A"),
        _r("EL", "LAUDER ESTEE COS INC", "518439104", 500000, 40400000, "CALL", "CL A"),
        _r("LULU", "LULULEMON ATHLETICA INC", "550021109", 400000, 95032000, "CALL"),
        _r("UNH", "UNITEDHEALTH GROUP INC", "91324P102", 20000, 6239400),
        _r("UNH", "UNITEDHEALTH GROUP INC", "91324P102", 350000, 109189500, "CALL"),
        _r("LULU", "LULULEMON ATHLETICA INC", "550021109", 50000, 11879000),
        _r("REGN", "REGENERON PHARMACEUTICALS", "75886F107", 15000, 7875000),
        _r("REGN", "REGENERON PHARMACEUTICALS", "75886F107", 200000, 105000000, "CALL"),
        _r("MELI", "MERCADOLIBRE INC", "58733R102", 3000, 7840890),
        _r("BRKR", "BRUKER CORP", "116794108", 250000, 10300000),
    ],
}
# Their real FMP profile sectors (/stable/profile, 2026-12-10).
PROFILES = {
    "MOH": {"symbol": "MOH", "sector": "Healthcare", "isEtf": False, "isFund": False},
    "LULU": {"symbol": "LULU", "sector": "Consumer Cyclical", "isEtf": False, "isFund": False},
    "SLM": {"symbol": "SLM", "sector": "Financial Services", "isEtf": False, "isFund": False},
    "PLTR": {"symbol": "PLTR", "sector": "Technology", "isEtf": False, "isFund": False},
    "NVDA": {"symbol": "NVDA", "sector": "Technology", "isEtf": False, "isFund": False},
}
BURRY_DONUT = [
    ("Healthcare", 43.5), ("Consumer Cyclical", 32.4), ("Financial Services", 24.2),
]
SCION_LISTED = (Q3_25, Q2_25)


class _FMP:
    """Fake FMP. ``fail`` = tickers whose profile fetch FAILS (counted like the real
    client's `request_failures`); a ticker absent from ``profiles`` simply has none."""

    def __init__(self, *, profiles=None, fail=(), extracts=None, listed=SCION_LISTED):
        self.profiles = PROFILES if profiles is None else profiles
        self.fail = set(fail)
        self.extracts = SCION if extracts is None else extracts
        self.listed = listed
        self.request_failures = 0
        self.profile_calls: List[str] = []

    async def get_institutional_filing_dates(self, cik, *, strict=False):
        return _dates(*self.listed)

    async def get_institutional_holdings(self, cik, year, quarter, *, strict=False):
        return copy.deepcopy(self.extracts.get((year, quarter), []))

    async def get_institutional_industry_breakdown(self, cik, year=0, quarter=0):
        raise AssertionError("holder-industry-breakdown counts option notional — never read")

    async def get_institutional_performance(self, cik):
        return []

    async def get_company_profiles_batch(self, tickers):
        out = []
        for t in tickers:
            self.profile_calls.append(t)
            if t in self.fail:
                self.request_failures += 1
                continue
            if t in self.profiles:
                out.append(copy.deepcopy(self.profiles[t]))
        return out


class _Gemini:
    """Records every prompt; answers like the model would."""

    def __init__(self):
        self.prompts: List[str] = []

    async def generate_json(self, prompt, system_instruction=None, **_):
        self.prompts.append(prompt)
        return {"text": json.dumps({
            "action": "Accumulating", "primaryFocus": "healthcare stocks",
            "secondaryAction": "Holding", "secondaryFocus": "consumer positions",
        })}

    async def generate_text(self, prompt, system_instruction=None, **_):
        self.prompts.append(prompt)
        return {"text": "Model summary."}


# ── drivers ────────────────────────────────────────────────────────────────────────────


def _live(monkeypatch, fmp: _FMP):
    async def _enrich(self, holdings):
        return holdings, {}

    async def _sync(self, *a, **k):
        return None

    async def _sb_exec(_q, *a, **k):
        return _Resp([])

    monkeypatch.setattr(WhaleService, "_enrich_from_profiles", _enrich)
    monkeypatch.setattr(WhaleService, "_sync_to_whale_tables", _sync)
    monkeypatch.setattr(wsvc, "get_supabase", lambda: _MemSB())
    monkeypatch.setattr(wsvc, "sb_exec", _sb_exec)
    wsvc._filing_dates_cache.clear()
    svc = WhaleService.__new__(WhaleService)
    svc.fmp = fmp
    svc.corporate_actions = _Actions()
    try:
        return asyncio.run(svc._process_13f_path("burry", SCION_CIK))
    finally:
        wsvc._filing_dates_cache.clear()


def _hydrate(monkeypatch, fmp: _FMP, *, stored: Optional[List[Dict[str, Any]]] = None,
             force=False, profile_cache=None, budget=None):
    """`_hydrate_one` end to end with the REAL summaries (a recording fake model)."""
    from app.services._whale_common import AnnualReturn, RETURN_OK, SOURCE_STOCK

    monkeypatch.setattr(hw, "FMP_SEMAPHORE", asyncio.Semaphore(5))
    monkeypatch.setattr(hw, "GEMINI_SEMAPHORE", asyncio.Semaphore(3))
    if budget is not None:
        monkeypatch.setattr(hw, "SECTOR_PROFILE_RUN_BUDGET", budget)
    h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
    h.fmp, h.gemini, h.corporate_actions = fmp, _Gemini(), _Actions()
    h.sb = _MemSB({"whale_filing_snapshots": stored or []})
    h.force, h.dry_run = force, False
    h.stats = {"processed": 0, "skipped": 0, "errors": 0, "no_data": 0, "upstream_failed": 0}
    h._profile_cache = dict(profile_cache or {})
    h._sector_profile_calls = 0
    persisted: Dict[str, Any] = {}

    async def _logos(self, holdings, existing):
        return holdings, {}            # a warm logo cache: no profile in memory

    async def _ytd(self, whale_id, total, perf, whale=None):
        return AnnualReturn(value=1.0, window_years=1, source=SOURCE_STOCK, status=RETURN_OK)

    async def _persist(self, whale_id, snapshot, annual_return, risk_profile=None,
                       associated_ticker=None, *, prune_stale_trades=False,
                       suppress_alert=False):
        persisted.update(snapshot=snapshot, suppress_alert=suppress_alert,
                         risk_profile=risk_profile)

    monkeypatch.setattr(hw.WhaleHydrator, "_enrich_logos", _logos)
    monkeypatch.setattr(hw.WhaleHydrator, "_compute_ytd_return", _ytd)
    monkeypatch.setattr(hw.WhaleHydrator, "_persist", _persist)
    whale = {"id": "burry", "name": "Michael Burry", "data_source": "13f", "cik": SCION_CIK}
    asyncio.run(h._hydrate_one(whale))
    return h, persisted


def _donut(sectors):
    return [(s["name"], s["allocation"]) for s in sectors]


# ── 1. Burry, end to end ───────────────────────────────────────────────────────────────


def test_burry_live_profile_draws_his_stock_book_not_his_puts(monkeypatch):
    snap = _live(monkeypatch, _FMP())
    assert _donut(snap["sector_data"]) == BURRY_DONUT
    assert all(s["name"] != "Technology" for s in snap["sector_data"])
    text = json.dumps(snap["behavior_summary"]) + snap["sentiment_text"]
    assert "Technology" not in text and "technology" not in text
    assert "Healthcare" in snap["sentiment_text"]
    assert snap["raw_hash"] is not None
    # Each holding carries its sector for the next derivation.
    assert {h["ticker"]: h.get("sector") for h in snap["holdings_data"]} == {
        "MOH": "Healthcare", "LULU": "Consumer Cyclical", "SLM": "Financial Services",
    }


def test_burry_nightly_sweep_draws_the_same_donut_and_tells_the_model(monkeypatch):
    h, persisted = _hydrate(monkeypatch, _FMP())
    snap = persisted["snapshot"]
    assert _donut(snap["sector_data"]) == BURRY_DONUT
    assert snap["raw_hash"] is not None
    assert h.gemini.prompts, "the compared quarter asks the model for its two summaries"
    for prompt in h.gemini.prompts:
        assert "Technology" not in prompt
        assert "Other (" not in prompt
        assert hw._SECTOR_SCOPE_NOTE in prompt
        assert "Healthcare (43.5%)" in prompt
    # Only the three stock tickers were looked up — never the option underlyings.
    assert sorted(h.fmp.profile_calls) == ["LULU", "MOH", "SLM"]


def test_both_writers_draw_the_same_donut(monkeypatch):
    live = _live(monkeypatch, _FMP())
    _h, persisted = _hydrate(monkeypatch, _FMP())
    assert live["sector_data"] == persisted["snapshot"]["sector_data"]


def test_the_derivation_version_was_bumped():
    # v5 re-derives every fund's stored quarter once, in the next sweep.
    assert THIRTEEN_F_DIFF_VERSION >= 5


# ── 2. The builder ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("profile, expected", [
    ({"sector": "Healthcare"}, "Healthcare"),
    ({"sector": "  Technology "}, "Technology"),
    ({"sector": "Technology", "isEtf": True}, SECTOR_OTHER),
    ({"sector": "Financial Services", "isFund": True}, SECTOR_OTHER),
    ({"sector": "N/A"}, SECTOR_OTHER),
    ({"sector": ""}, SECTOR_OTHER),
    ({"sector": None}, SECTOR_OTHER),
    ({}, SECTOR_OTHER),
    ({"sector": "Conglomerates"}, SECTOR_OTHER),
    (None, None),
    ("Healthcare", None),
    ([], None),
])
def test_profile_sector(profile, expected):
    assert profile_sector(profile) == expected


def test_the_prefix_covers_the_book_largest_first_and_skips_the_tail():
    holdings = [
        {"ticker": "B", "allocation": 50.0}, {"ticker": "A", "allocation": 30.0},
        {"ticker": "C", "allocation": 18.5}, {"ticker": "D", "allocation": 1.0},
        {"ticker": "E", "allocation": 0.5}, {"ticker": None, "allocation": 0.0},
        {"ticker": "", "allocation": 5.0}, {"ticker": "Z", "allocation": float("nan")},
    ]
    assert sector_classify_prefix(holdings) == ["B", "A", "C"]          # 98.5 ≥ 98
    assert sector_classify_prefix(holdings, coverage=100.0) == ["B", "A", "C", "D", "E"]
    assert sector_classify_prefix([]) == []


def test_other_is_last_ties_by_name_and_every_slice_is_in_range():
    holdings = [
        {"ticker": "SPY", "allocation": 40.0}, {"ticker": "X", "allocation": 20.0},
        {"ticker": "Y", "allocation": 20.0}, {"ticker": None, "allocation": 10.0},
        {"ticker": "T", "allocation": 10.0}, {"ticker": "NEG", "allocation": -5.0},
    ]
    sectors, unresolved = sectors_from_holdings(
        holdings,
        {"SPY": SECTOR_OTHER, "X": "Utilities", "Y": "Energy", "T": "Bogus", "NEG": "Energy"},
        ["SPY", "X", "Y", "T"],
    )
    assert _donut(sectors) == [("Energy", 20.0), ("Utilities", 20.0), (SECTOR_OTHER, 60.0)]
    assert unresolved == 0.0
    assert all(0.0 <= s["allocation"] <= 100.0 for s in sectors)
    assert all(re.fullmatch(r"[0-9A-F]{6}", s["color_hex"]) for s in sectors)


def test_a_failed_prefix_lookup_is_unresolved_but_a_failed_tail_one_is_not():
    holdings = [{"ticker": "A", "allocation": 90.0}, {"ticker": "B", "allocation": 10.0}]
    sectors, unresolved = sectors_from_holdings(holdings, {"A": "Energy", "B": None}, ["A", "B"])
    assert unresolved == 10.0 and _donut(sectors) == [("Energy", 90.0), (SECTOR_OTHER, 10.0)]
    _s, unresolved = sectors_from_holdings(holdings, {"A": "Energy", "B": None}, ["A"])
    assert unresolved == 0.0


def test_top_named_sectors_never_quotes_other():
    sectors = [{"name": SECTOR_OTHER, "allocation": 70}, {"name": "Energy", "allocation": 20},
               {"name": "Energy"}, {"name": ""}, "junk", {"name": "Utilities"}]
    assert top_named_sectors(sectors, 3) == ["Energy", "Utilities"]
    assert top_named_sectors(None) == [] and top_named_sectors("Energy") == []


def test_an_all_other_book_reads_various_sectors_in_the_shared_texts():
    sectors = [{"name": SECTOR_OTHER, "allocation": 100.0, "color_hex": "6B7280"}]
    sel = select_13f_comparison(_dates(Q3_25))
    assert uncompared_13f_behavior(sectors)["secondaryFocus"] == "various sectors"
    text = uncompared_13f_sentiment([{"ticker": "SPY"}], sectors, sel)
    assert "concentrated in various sectors" in text and "Other" not in text


def test_carry_and_stamp_round_trip():
    holdings = [{"ticker": "A"}, {"ticker": "B"}, {"ticker": "C"}]
    stamp_holding_sectors(holdings, {"A": "Energy", "B": None})
    assert holdings == [
        {"ticker": "A", "sector": "Energy", "sector_v": SECTOR_STAMP_VERSION},
        {"ticker": "B"}, {"ticker": "C"},
    ]
    assert carried_sector_map(holdings) == {"A": "Energy"}
    assert carried_sector_map([{"ticker": "X", "sector": "Renamed"}, "junk", None]) == {
        "X": SECTOR_OTHER,
    }
    assert carried_sector_map(None) == {} and carried_sector_map("x") == {}


def test_an_unversioned_financial_services_stamp_is_looked_up_again():
    """It may be SPY: FMP's sector for a fund, stamped from a profile row that did not say it
    is one. Every other old stamp is right whichever row it came from."""
    old = [{"ticker": "SPY", "sector": "Financial Services"}, {"ticker": "XOM", "sector": "Energy"}]
    assert carried_sector_map(old) == {"XOM": "Energy"}
    stamp_holding_sectors(old, {"SPY": SECTOR_OTHER, "XOM": "Energy"})
    assert carried_sector_map(old) == {"SPY": SECTOR_OTHER, "XOM": "Energy"}
    bank = [{"ticker": "JPM", "sector": "Financial Services", "sector_v": SECTOR_STAMP_VERSION}]
    assert carried_sector_map(bank) == {"JPM": "Financial Services"}


# ── 3. Degraded: a missing donut, never a wrong one ────────────────────────────────────


def _book(weights: Dict[str, float]):
    """One quarter whose share positions have exactly these % weights (of $1,000,000)."""
    return {Q3_25: [_r(t, f"{t} INC", f"C{t}", 100, int(w * 10_000)) for t, w in weights.items()]}


def test_failures_over_the_threshold_publish_no_donut_and_no_hash(monkeypatch):
    extracts = _book({"MOH": 90.0, "SLM": 10.0})
    _h, persisted = _hydrate(
        monkeypatch, _FMP(fail={"SLM"}, extracts=extracts, listed=(Q3_25,)),
    )
    snap = persisted["snapshot"]
    assert snap["sector_data"] == [] and snap["raw_hash"] is None
    live = _live(monkeypatch, _FMP(fail={"SLM"}, extracts=extracts, listed=(Q3_25,)))
    assert live["sector_data"] == [] and live["raw_hash"] is None


def test_failures_under_the_threshold_still_publish(monkeypatch):
    extracts = _book({"MOH": 97.0, "SLM": 3.0})
    _h, persisted = _hydrate(
        monkeypatch, _FMP(fail={"SLM"}, extracts=extracts, listed=(Q3_25,)),
    )
    snap = persisted["snapshot"]
    assert _donut(snap["sector_data"]) == [("Healthcare", 97.0), (SECTOR_OTHER, 3.0)]
    assert snap["raw_hash"] is not None
    assert 3.0 <= SECTOR_UNRESOLVED_MAX_PCT


def test_no_profile_and_no_failure_is_other_not_degraded(monkeypatch):
    extracts = _book({"MOH": 60.0, "XYZQ": 40.0})
    _h, persisted = _hydrate(monkeypatch, _FMP(extracts=extracts, listed=(Q3_25,)))
    snap = persisted["snapshot"]
    assert _donut(snap["sector_data"]) == [("Healthcare", 60.0), (SECTOR_OTHER, 40.0)]
    assert snap["raw_hash"] is not None


def test_an_exhausted_run_budget_degrades_instead_of_guessing(monkeypatch):
    h, persisted = _hydrate(monkeypatch, _FMP(), budget=0)
    assert persisted["snapshot"]["sector_data"] == []
    assert persisted["snapshot"]["raw_hash"] is None
    assert h.fmp.profile_calls == []


# ── 4. Sources: carried → memory → table → FMP ─────────────────────────────────────────


def _stored(holdings=None, group_date=None):
    return [{
        "whale_id": "burry", "filing_period": "2025-Q3", "raw_hash": "an-older-version",
        "logo_cache": {}, "holdings_data": holdings or [],
        "trade_group": {"date": group_date, "trades": []} if group_date else None,
    }]


def test_carried_sectors_cost_no_profile_calls(monkeypatch):
    carried = [{"ticker": "MOH", "sector": "Healthcare"},
               {"ticker": "LULU", "sector": "Consumer Cyclical"},
               {"ticker": "SLM", "sector": "Financial Services",
                "sector_v": SECTOR_STAMP_VERSION}]
    h, persisted = _hydrate(monkeypatch, _FMP(profiles={}), stored=_stored(carried))
    assert h.fmp.profile_calls == []
    assert _donut(persisted["snapshot"]["sector_data"]) == BURRY_DONUT


def test_force_ignores_carried_sectors(monkeypatch):
    carried = [{"ticker": "MOH", "sector": "Energy"}]
    h, persisted = _hydrate(monkeypatch, _FMP(), stored=_stored(carried), force=True)
    assert sorted(h.fmp.profile_calls) == ["LULU", "MOH", "SLM"]
    assert _donut(persisted["snapshot"]["sector_data"]) == BURRY_DONUT


def test_this_runs_profiles_and_the_profile_table_are_read_before_fmp(monkeypatch):
    original = _MemSB.__init__

    def _seeded(self, tables=None, **k):
        tables = dict(tables or {})
        tables["company_profile_cache"] = [
            {"ticker": "SLM", "profile_json": {"symbol": "SLM", "sector": "Financial Services",
                                               "isEtf": False, "isFund": False}},
            {"ticker": "LULU", "profile_json": {"symbol": "LULU", "sector": "N/A",
                                                "isEtf": False}},
        ]
        original(self, tables, **k)

    monkeypatch.setattr(_MemSB, "__init__", _seeded)
    h, persisted = _hydrate(
        monkeypatch, _FMP(),
        profile_cache={"MOH": {"symbol": "MOH", "sector": "Healthcare"}},
    )
    # MOH from memory, SLM from the table; LULU's table row is a placeholder ("N/A" →
    # Other is still a resolved answer), so FMP is never asked.
    assert h.fmp.profile_calls == []
    assert ("company_profile_cache", "upsert") not in h.sb.ops
    assert _donut(persisted["snapshot"]["sector_data"]) == [
        ("Healthcare", 43.5), ("Financial Services", 24.2), (SECTOR_OTHER, 32.4),
    ]


# ── 5. No alert for a group already announced ──────────────────────────────────────────


def test_a_re_derived_group_posts_no_alert(monkeypatch):
    _h, persisted = _hydrate(monkeypatch, _FMP(), stored=_stored(group_date="2025-09-30"))
    assert persisted["snapshot"]["trade_group"]["date"] == "2025-09-30"
    assert persisted["suppress_alert"] is True


@pytest.mark.parametrize("group_date", [None, "2025-06-30"])
def test_a_new_group_still_alerts(monkeypatch, group_date):
    _h, persisted = _hydrate(monkeypatch, _FMP(), stored=_stored(group_date=group_date))
    assert persisted["suppress_alert"] is False


def test_a_first_derivation_alerts(monkeypatch):
    _h, persisted = _hydrate(monkeypatch, _FMP())
    assert persisted["suppress_alert"] is False


def test_persist_skips_the_alert_only_when_told(monkeypatch):
    from types import SimpleNamespace
    from app.services._whale_common import AnnualReturn, RETURN_OK, SOURCE_STOCK
    from app.utils import supabase_errors as se

    calls: List[str] = []
    monkeypatch.setattr(
        hw.WhaleHydrator, "_maybe_generate_alert", lambda self, wid, snap: calls.append(wid),
    )
    monkeypatch.setattr(se.time, "sleep", lambda *_a, **_k: None)
    snapshot = {
        "whale_id": "w1", "filing_period": "2025-Q3", "filing_date": "2025-09-30",
        "total_value": 1.0, "behavior_summary": {}, "sentiment_text": "", "raw_hash": "h",
        "holdings_data": [], "sector_data": [], "trade_group": None, "trade_groups": [],
    }
    ret = AnnualReturn(value=1.0, window_years=1, source=SOURCE_STOCK, status=RETURN_OK)
    for suppress in (True, False):
        h = hw.WhaleHydrator.__new__(hw.WhaleHydrator)
        h.sb, h.fmp = _MemSB(), SimpleNamespace(request_failures=0)
        asyncio.run(h._persist("w1", copy.deepcopy(snapshot), ret,
                               prune_stale_trades=True, suppress_alert=suppress))
    assert calls == ["w1"]


# ── 6. Source scans (comments stripped) ────────────────────────────────────────────────


def _code(path: str) -> str:
    """The file's code with comments and docstrings removed."""
    src = Path(path).read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            if node.body and isinstance(node.body[0], ast.Expr) and \
                    isinstance(getattr(node.body[0], "value", None), ast.Constant) and \
                    isinstance(node.body[0].value.value, str):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def test_neither_writer_reads_the_industry_breakdown():
    for path in ("app/services/whale_service.py", "scripts/hydrate_whales.py"):
        assert "get_institutional_industry_breakdown" not in _code(path), path


def test_the_hydrator_script_scrubs_its_console_logs():
    tree = ast.parse(_code("scripts/hydrate_whales.py"))
    main = next(
        n for n in tree.body
        if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)
    )
    body = ast.unparse(main)
    assert "SecretRedactingFilter()" in body and "addFilter" in body
    assert "getLogger('httpx').setLevel(logging.WARNING)" in body


# ── 2026-12-19: one security under two symbols, through both writers ───────────────────


@pytest.mark.parametrize("writer", ["night", "live"])
def test_a_lost_symbol_keeps_its_holding_and_is_no_trade(monkeypatch, writer):
    """Bank of New York lost its FMP symbol in 2026-Q3: 11 holders read as having sold it, and
    it left their portfolio total. The hash stays on the rows as FMP served them."""
    prev = [_r("LOST", "LOST CORP", "123456AB9", 1_000, 100_000),
            _r("MOH", "MOLINA HEALTHCARE", "60855R100", 100, 50_000)]
    curr = [_r(None, "LOST CORP", "123456AB9", 1_000, 120_000),
            _r("MOH", "MOLINA HEALTHCARE", "60855R100", 200, 100_000)]
    fmp = _FMP(extracts={Q3_25: curr, Q2_25: prev}, profiles={})
    if writer == "night":
        snap = _hydrate(monkeypatch, fmp)[1]["snapshot"]
    else:
        snap = _live(monkeypatch, fmp)
    assert snap["total_value"] == 220_000
    assert {h["ticker"]: h["company_name"] for h in snap["holdings_data"]} == {
        "LOST": "LOST CORP", "MOH": "MOLINA HEALTHCARE"}
    group = snap["trade_group"]
    assert [(t["ticker"], t["trade_type"]) for t in group["trades"]] == [("MOH", "Increased")]
    assert group["trades"][0]["company_name"] == "MOLINA HEALTHCARE"
    assert "flows" not in group, "thousands of entries that only the behaviour text needs"
    assert group["adds"] == [{"ticker": "MOH", "amount": 50_000, "type": "Increased"}]
    change = {h["ticker"]: h["change_percent"] for h in snap["holdings_data"]}
    assert change["LOST"] == round(120 / 220 * 100 - 100 / 150 * 100, 2)
    from app.services._whale_common import thirteen_f_raw_hash
    selection = select_13f_comparison(_dates(*SCION_LISTED))
    assert snap["raw_hash"] in (None, thirteen_f_raw_hash(
        curr, basis=selection.basis, previous_raw=prev))
