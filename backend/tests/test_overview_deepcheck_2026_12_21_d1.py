"""Overview deep check round 2 (2026-12-21) — contract D1 and the tile benchmark word.

D1 (decided by the owner's delegate; the numbers do NOT change): every Overview
Performance figure is a PRICE change — split-adjusted closes, no dividends reinvested, on
both columns. The card called it "Average annual return". The wording now follows the
basis: every `BenchmarkSummaryResponse` carries `return_basis` ("price" | "total") and
`basis_note` (one plain sentence, or None):

* stock and ETF: "price" + "Price change only. Excludes dividends."
* crypto and commodity: "price", no note (no distributions).
* index: sends no benchmark summary at all (an index IS the market), so nothing to label.

Both fields are Optional with a None default: an installed app ignores them, and None (an
older server, or an ETF `derived` row persisted before D1) keeps today's wording on a new
app — which is why the ETF read-back path stamps a missing basis.

Also pinned: BTC's own Performance tiles said "S&P 500: +x%" while every other tile with an
S&P line (stock, ETF, commodity) says "S&P: +x%".

Hermetic: no FMP, no Supabase, no CoinGecko — every upstream is a stub.
"""
from __future__ import annotations

import ast
import importlib
import inspect
import json
import re
import textwrap
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pytest

from app.schemas.etf import BenchmarkSummaryResponse as EtfSummary
from app.services import commodity_service as M
from app.services import crypto_service as cs
from app.services import etf_service as E
from app.services import stock_overview_service as sos

_NOTE = "Price change only. Excludes dividends."
_SCHEMA_MODULES = ("app.schemas.etf", "app.schemas.crypto", "app.schemas.commodity",
                   "app.schemas.index")
_SERVICES = Path(__file__).resolve().parents[1] / "app" / "services"
_IOS_TICKER_MODELS = (Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
                      / "Models" / "TickerDetailModels.swift")


def _series(start: date, end: date, n: int, first: float, last: float):
    span = (end - start).days
    ratio = (last / first) ** (1 / (n - 1))
    return [
        {"date": (start + timedelta(days=round(span * i / (n - 1)))).isoformat(),
         "close": first * (ratio ** i)}
        for i in range(n)
    ]


# ── 1. the shape: Optional, None by default, on every copy ───────────────────


@pytest.mark.parametrize("module", _SCHEMA_MODULES)
def test_every_benchmark_schema_declares_the_basis_fields_as_optional_none(module):
    model = getattr(importlib.import_module(module), "BenchmarkSummaryResponse")
    for name in ("return_basis", "basis_note"):
        field = model.model_fields.get(name)
        assert field is not None, f"{module}.BenchmarkSummaryResponse lacks {name}"
        assert field.annotation == Optional[str], f"{module}.{name} must be Optional[str]"
        assert field.default is None, (
            f"{module}.{name} must default to None — a default value would launder a row "
            "written before D1 into a claim nobody made"
        )


@pytest.mark.parametrize("module", _SCHEMA_MODULES)
def test_a_pre_d1_row_reads_back_as_unknown_basis_not_a_guess(module):
    """What a cached row lacking the new keys deserializes into: None, so the app keeps
    today's wording rather than printing a basis the row never stated."""
    model = getattr(importlib.import_module(module), "BenchmarkSummaryResponse")
    row = model(avg_annual_return=7.1, sp_benchmark=9.4)
    assert row.return_basis is None and row.basis_note is None
    body = json.loads(row.model_dump_json())
    assert body["return_basis"] is None and body["basis_note"] is None


@pytest.mark.parametrize("module", ("app.schemas.etf", "app.schemas.index"))
def test_the_note_is_one_constant_and_never_a_wire_field(module):
    """The etf copy serves the stock and ETF screens; the index copy exists so the guard's
    demanded `BenchmarkSummaryResponse.PRICE_ONLY_NOTE` resolves if the index ever sends a
    summary (it would build it from its OWN schema class). The two must say the same."""
    model = getattr(importlib.import_module(module), "BenchmarkSummaryResponse")
    assert model.PRICE_ONLY_NOTE == _NOTE == EtfSummary.PRICE_ONLY_NOTE
    assert "PRICE_ONLY_NOTE" not in model.model_fields
    dumped = model(avg_annual_return=1.0, sp_benchmark=2.0).model_dump()
    assert "PRICE_ONLY_NOTE" not in dumped


# ── 2. stock ─────────────────────────────────────────────────────────────────


def _stock_svc():
    return sos.StockOverviewService.__new__(sos.StockOverviewService)


def test_stock_five_year_summary_says_price_and_carries_the_note():
    today = date.today()
    stock = _series(today - timedelta(days=365 * 12), today, 3000, 50.0, 300.0)
    spy = _series(today - timedelta(days=365 * 12), today, 3000, 300.0, 500.0)
    out = _stock_svc()._build_benchmark_summary(stock, spy, ticker="KO")
    assert out is not None and out.window_label == "5-year"
    assert out.return_basis == "price"
    assert out.basis_note == _NOTE


def test_stock_all_time_summary_for_a_young_listing_also_says_price():
    today = date.today()
    stock = _series(today - timedelta(days=400), today, 280, 10.0, 14.0)
    spy = _series(today - timedelta(days=400), today, 280, 500.0, 560.0)
    out = _stock_svc()._build_benchmark_summary(stock, spy, ticker="NEWCO")
    assert out is not None and out.window_label == "All-time"
    assert (out.return_basis, out.basis_note) == ("price", _NOTE)


@pytest.mark.parametrize("spy", [[], None, [{"date": "garbage", "close": "x"}]])
def test_stock_with_no_measurable_sp_still_states_its_basis(spy):
    """The degraded path (`benchmark_available=False`): the stock's own column is still a
    price change, so the wording must not fall back to "return" just because SPY failed."""
    today = date.today()
    stock = _series(today - timedelta(days=365 * 6), today, 1500, 20.0, 40.0)
    out = _stock_svc()._build_benchmark_summary(stock, spy, ticker="KO")
    assert out is not None
    assert out.benchmark_available is False and out.sp_benchmark == 0.0
    assert (out.return_basis, out.basis_note) == ("price", _NOTE)


@pytest.mark.parametrize("rows", [[], None, [{"date": "2026-01-02", "close": 1.0}] * 10])
def test_stock_with_too_little_history_publishes_no_summary_at_all(rows):
    assert _stock_svc()._build_benchmark_summary(rows or [], [], ticker="X") is None


# ── 3. ETF: fresh build, degraded build, and the persisted read-back ─────────


def _etf_svc():
    return E.ETFService.__new__(E.ETFService)


def test_etf_summary_says_price_and_carries_the_note():
    etf = _series(date(2014, 10, 31), date(2026, 8, 21), 2968, 20.38, 86.21)
    spy = _series(date(2006, 10, 5), date(2026, 8, 21), 5000, 135.18, 765.72)
    out = _etf_svc()._build_benchmark_summary(etf, spy, symbol="SCHD")
    assert (out.return_basis, out.basis_note) == ("price", _NOTE)


def test_etf_with_no_sp_series_still_states_its_basis():
    etf = _series(date(2014, 10, 31), date(2026, 8, 21), 2968, 20.38, 86.21)
    out = _etf_svc()._build_benchmark_summary(etf, [], symbol="SCHD")
    assert out.benchmark_available is False
    assert (out.return_basis, out.basis_note) == ("price", _NOTE)


def _pre_d1_row() -> dict:
    """A `derived["benchmark_summary"]` row exactly as a pre-D1 deploy persisted it."""
    etf = _series(date(2014, 10, 31), date(2026, 8, 21), 2968, 20.38, 86.21)
    spy = _series(date(2006, 10, 5), date(2026, 8, 21), 5000, 135.18, 765.72)
    row = json.loads(_etf_svc()._build_benchmark_summary(etf, spy, symbol="SCHD")
                     .model_dump_json())
    row.pop("return_basis")
    row.pop("basis_note")
    return row


def test_a_pre_d1_persisted_row_is_stamped_on_read_back():
    rows = E._revalidate_rows(E.BenchmarkSummaryResponse, [_pre_d1_row()], "SCHD", "benchmark")
    assert rows and rows[0].return_basis is None, "fixture no longer models a pre-D1 row"
    out = E.ETFService._stamp_price_basis(rows[0])
    assert (out.return_basis, out.basis_note) == ("price", _NOTE)
    # Everything else is the stored row, untouched.
    assert out.avg_annual_return == rows[0].avg_annual_return
    assert out.since_date == rows[0].since_date


def test_a_stored_basis_is_kept_and_none_stays_none():
    stored = E.BenchmarkSummaryResponse(avg_annual_return=5.0, sp_benchmark=6.0,
                                        return_basis="total", basis_note=None)
    assert E.ETFService._stamp_price_basis(stored).return_basis == "total"
    assert E.ETFService._stamp_price_basis(None) is None


def _etf_build_svc(derived_bench):
    """A real ETFService with only its fan-out stubbed (the harness of
    test_etf_priceless_build_outliers.py); `_get_derived` returns `derived_bench`."""
    E._cache.clear()
    E._inflight.clear()
    svc = E.ETFService.__new__(E.ETFService)

    async def _quote(symbol): return {"symbol": symbol, "price": 30.0, "change": 0.1,
                                      "changePercentage": 0.3, "previousClose": 29.9}
    async def _fund(symbol): return {"profile": {"companyName": "Test ETF"}}
    async def _chart(symbol, chart_range, interval, fast_only=False): return []
    async def _related(symbol): return []
    async def _hist(symbol): return [{"date": "2026-09-16", "close": 30.0}]
    async def _derived(symbol, index_tracked=""):
        return {"performance_periods": [], "benchmark_summary": derived_bench, "sma_50": None}
    async def _hook(**kw): return kw.get("fallback") or "hook"

    class _NoCorporateActions:
        async def get_ex_dividend_dates(self, *a, **k): return []
        async def get_dividend_events(self, *a, **k): return []

    svc._get_quote, svc._get_fundamentals, svc._get_chart = _quote, _fund, _chart
    svc._get_related, svc._get_history, svc._get_derived = _related, _hist, _derived
    svc._generate_hook_text = _hook
    svc.corporate_actions = _NoCorporateActions()
    return svc


@pytest.mark.asyncio
async def test_the_etf_screen_built_from_a_pre_d1_bundle_says_price():
    resp = await _etf_build_svc(_pre_d1_row())._build_etf_detail("SCHD", "3M", None)
    body = json.loads(resp.model_dump_json())
    assert body["benchmark_summary"]["return_basis"] == "price"
    assert body["benchmark_summary"]["basis_note"] == _NOTE
    E._cache.clear()
    E._inflight.clear()


@pytest.mark.asyncio
async def test_the_etf_screen_with_no_summary_stays_without_one():
    resp = await _etf_build_svc(None)._build_etf_detail("SCHD", "3M", None)
    assert resp.benchmark_summary is None
    E._cache.clear()
    E._inflight.clear()


# ── 4. commodity ─────────────────────────────────────────────────────────────


async def _commodity_detail(monkeypatch, derived: dict, price: float = 382.76):
    M._cache.clear()
    M._inflight.clear()
    svc = M.CommodityService.__new__(M.CommodityService)

    async def _q(sym): return {"price": price, "change": 1.9, "changePercentage": 0.5,
                               "previousClose": price - 1.9}
    async def _d(sym): return dict(derived)
    async def _c(sym, rng, interval, *a, **k): return []
    async def _r(root, related): return []
    async def _o(sym): return {}

    monkeypatch.setattr(svc, "_get_quote", _q)
    monkeypatch.setattr(svc, "_get_derived", _d)
    monkeypatch.setattr(svc, "_get_chart", _c)
    monkeypatch.setattr(svc, "_get_related", _r)
    monkeypatch.setattr(svc, "_get_session_ohl", _o)
    try:
        return await svc._build_commodity_detail("GC", chart_range="3M", interval=None)
    finally:
        M._cache.clear()
        M._inflight.clear()


_BASE = {"bench_base": {"close": 657.2, "date": "2007-05-29"}, "bench_since": "2007-05-29"}


@pytest.mark.asyncio
async def test_commodity_summary_says_price_with_no_note(monkeypatch):
    resp = await _commodity_detail(monkeypatch, {**_BASE, "bench_sp_cagr": 9.1})
    b = resp.benchmark_summary
    assert b is not None and b.benchmark_available is True
    assert (b.return_basis, b.basis_note) == ("price", None)


@pytest.mark.parametrize("sp", [None, float("nan"), float("inf"), "garbage"])
@pytest.mark.asyncio
async def test_commodity_with_no_measurable_sp_still_states_its_basis(monkeypatch, sp):
    resp = await _commodity_detail(monkeypatch, {**_BASE, "bench_sp_cagr": sp})
    b = resp.benchmark_summary
    assert b is not None and b.benchmark_available is False
    assert (b.return_basis, b.basis_note) == ("price", None)


@pytest.mark.parametrize("base", [{}, {"close": None, "date": "2007-05-29"},
                                  {"close": -1.0, "date": "2007-05-29"},
                                  {"close": 657.2, "date": "not-a-date"}])
@pytest.mark.asyncio
async def test_commodity_with_no_measurable_base_has_no_summary_to_label(monkeypatch, base):
    resp = await _commodity_detail(monkeypatch, {"bench_base": base, "bench_sp_cagr": 9.1})
    assert resp.benchmark_summary is None


# ── 5. crypto: the summary's basis, and BTC's tile word ─────────────────────


def _daily(start: date, end: date, first: float, last: float):
    days = (end - start).days
    ratio = (last / first) ** (1 / days)
    return [{"date": (start + timedelta(days=i)).isoformat(), "close": first * ratio ** i,
             "volume": 1.0e9, "open": None, "high": None, "low": None}
            for i in range(days + 1)]


@pytest.fixture
def crypto_svc(monkeypatch):
    """A real CryptoService with every collaborator stubbed. The plan cap is raised to six
    years so the benchmark card is not suppressed (CoinGecko Basic's two years cannot
    express a 5-year CAGR, so production hides it today)."""
    cs._cache.clear()
    monkeypatch.setattr(cs, "get_supabase", lambda: None, raising=True)
    monkeypatch.setattr(cs, "get_fmp_client", lambda: None, raising=True)
    monkeypatch.setattr(cs.settings, "CRYPTO_HISTORY_YEARS", 6, raising=True)
    monkeypatch.setattr(cs.settings, "CRYPTO_PRICE_SOURCE", "coingecko", raising=True)
    s = cs.CryptoService()
    today = date.today()
    coin = _daily(today - timedelta(days=365 * 6), today - timedelta(days=1), 400.0, 90_000.0)
    spy_rows = [r for r in _daily(today - timedelta(days=365 * 6), today - timedelta(days=1),
                                  200.0, 600.0)
                if date.fromisoformat(r["date"]).weekday() < 5]

    async def fake_history(symbol, days, intraday=False):
        return [dict(r) for r in coin]

    async def fake_fundamentals(symbol):
        return {"id": "bitcoin", "name": "Bitcoin",
                "market_data": {"current_price": {"usd": 90_000.0}, "circulating_supply": 1.0,
                                "total_supply": 1.0, "max_supply": 1.0}}

    async def fake_related(symbols): return []
    async def fake_band(symbol): return (None, None)
    async def fake_snapshots(*a, **k): return []

    monkeypatch.setattr(s, "_cg_history", fake_history)
    monkeypatch.setattr(s, "_get_coin_fundamentals", fake_fundamentals)
    monkeypatch.setattr(s, "_cg_related_quotes", fake_related)
    monkeypatch.setattr(s, "_cg_52_week_band", fake_band)
    monkeypatch.setattr(s, "_build_snapshots", fake_snapshots)

    class _FMP:
        spy: list = spy_rows

        async def get_historical_prices(self, symbol, *a, **k):
            assert symbol == "SPY", f"unexpected FMP history read for {symbol}"
            return [dict(r) for r in self.spy]

    s.fmp = _FMP()
    yield s
    cs._cache.clear()


@pytest.mark.asyncio
async def test_btc_summary_says_price_with_no_note(crypto_svc):
    out = await crypto_svc.get_crypto_detail("BTC", chart_range="3M", interval="daily")
    b = out.benchmark_summary
    assert b is not None, "the fixture no longer reaches the benchmark builder"
    assert b.benchmark_available is True
    assert (b.return_basis, b.basis_note) == ("price", None)
    # The TABLE's column keeps the index's full name; only the tile word is short.
    assert b.benchmark_name == "S&P 500"


@pytest.mark.asyncio
async def test_btc_with_a_failed_sp_read_still_states_its_basis(crypto_svc):
    crypto_svc.fmp.spy = []
    out = await crypto_svc.get_crypto_detail("BTC", chart_range="3M", interval="daily")
    b = out.benchmark_summary
    assert b is not None and b.benchmark_available is False
    assert (b.return_basis, b.basis_note) == ("price", None)


@pytest.mark.asyncio
async def test_btc_tiles_name_the_sp_line_like_every_other_tile(crypto_svc):
    out = await crypto_svc.get_crypto_detail("BTC", chart_range="3M", interval="daily")
    assert out.performance_periods, "no tiles built"
    assert {p.benchmark_label for p in out.performance_periods} == {"S&P"}
    assert any(p.sp_return_percent is not None for p in out.performance_periods), (
        "no tile carried an S&P line — the label was never exercised"
    )


@pytest.mark.asyncio
async def test_btc_tiles_keep_the_word_when_the_sp_read_fails(crypto_svc):
    crypto_svc.fmp.spy = []
    out = await crypto_svc.get_crypto_detail("BTC", chart_range="3M", interval="daily")
    for p in out.performance_periods:
        assert p.benchmark_label == "S&P"
        assert p.sp_return_percent is None and p.vs_market_percent is None


def _strip_swift_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(line.split("//")[0] for line in src.splitlines())


def _swift_struct(src: str, header: str) -> str:
    start = src.find(header)
    assert start != -1, f"{header!r} not found — repoint this test, never let it skip"
    depth, i0 = 0, src.index("{", start)
    for i in range(i0, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[i0:i + 1]
    raise AssertionError(f"{header!r}: unbalanced braces")


def _detail_tree(fn) -> ast.AST:
    return ast.parse(textwrap.dedent(inspect.getsource(fn)))


def test_every_s_and_p_tile_word_is_the_one_the_stock_and_etf_tiles_use():
    """Stock and ETF send no `benchmark_label`; iOS prints `PerformancePeriod.init`'s
    default. The commodity constant and BTC's label must equal that default, so no tile
    reads "S&P 500: …" beside "S&P: …"."""
    body = _swift_struct(_strip_swift_comments(_IOS_TICKER_MODELS.read_text(encoding="utf-8")),
                         "struct PerformancePeriod: Identifiable")
    hit = re.search(r'\binit\([^)]*\bbenchmarkLabel:\s*String\s*=\s*"([^"]*)"', body)
    assert hit, "PerformancePeriod.init lost its benchmarkLabel default"
    ios_default = hit.group(1)
    assert M._PERFORMANCE_BENCHMARK_LABEL == ios_default

    labels = {
        node.value.value
        for node in ast.walk(_detail_tree(cs.CryptoService.get_crypto_detail))
        if isinstance(node, ast.Assign)
        and any(getattr(t, "id", None) == "benchmark_label" for t in node.targets)
        and isinstance(node.value, ast.Constant)
    }
    assert labels == {ios_default, "BTC"}, (
        f"crypto tile words {labels}: BTC's S&P line must read {ios_default!r}, "
        "altcoins keep 'BTC'"
    )


# ── 6. the guard: no producer may omit the basis ─────────────────────────────


_EXPECTED_NOTE = {
    # service file -> the AST of the `basis_note=` value every summary there must pass
    "stock_overview_service.py": "BenchmarkSummaryResponse.PRICE_ONLY_NOTE",
    "etf_service.py": "BenchmarkSummaryResponse.PRICE_ONLY_NOTE",
    "commodity_service.py": "None",
    "crypto_service.py": "None",
    # Sends none today (`benchmark = None`); a price index if it ever does.
    "index_service.py": "BenchmarkSummaryResponse.PRICE_ONLY_NOTE",
}


def _summary_calls(service_file: str):
    tree = ast.parse((_SERVICES / service_file).read_text(encoding="utf-8"))
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func).endswith("BenchmarkSummaryResponse")
    ]


@pytest.mark.parametrize("service_file", sorted(_EXPECTED_NOTE))
def test_every_summary_a_service_builds_states_price_and_its_note(service_file):
    """AST, not grep: the comment beside each call names every token a text scan looks
    for. Every constructor call — the degraded `benchmark_available=False` branch included,
    since it is the same call — must pass `return_basis="price"` and an explicit note."""
    calls = _summary_calls(service_file)
    if service_file != "index_service.py":
        assert calls, f"no BenchmarkSummaryResponse(...) in {service_file} — repoint the guard"
    for call in calls:
        kw = {k.arg: k.value for k in call.keywords}
        assert "return_basis" in kw, (
            f"{service_file}:{call.lineno} builds a benchmark summary without return_basis"
        )
        assert isinstance(kw["return_basis"], ast.Constant) and kw["return_basis"].value == "price", (
            f"{service_file}:{call.lineno} return_basis must be the literal 'price' (contract D1)"
        )
        assert "basis_note" in kw, f"{service_file}:{call.lineno} must pass basis_note explicitly"
        assert ast.unparse(kw["basis_note"]) == _EXPECTED_NOTE[service_file], (
            f"{service_file}:{call.lineno} basis_note={ast.unparse(kw['basis_note'])}, "
            f"expected {_EXPECTED_NOTE[service_file]}"
        )


# The schema module each service takes its benchmark shapes from — the class the guard's
# demanded `basis_note` expression resolves against at runtime.
_SERVICE_SCHEMA = {
    "stock_overview_service.py": "app.schemas.etf",
    "etf_service.py": "app.schemas.etf",
    "commodity_service.py": "app.schemas.commodity",
    "crypto_service.py": "app.schemas.crypto",
    "index_service.py": "app.schemas.index",
}


@pytest.mark.parametrize("service_file", sorted(_EXPECTED_NOTE))
def test_the_note_the_guard_demands_resolves_on_that_services_own_schema(service_file):
    """The guard above checks the `basis_note=` TEXT. This checks the text would run: an
    expression naming a ClassVar its schema class lacks passes an AST scan and raises
    AttributeError on the first request that builds the summary."""
    tree = ast.parse((_SERVICES / service_file).read_text(encoding="utf-8"))
    sources = {
        node.module for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
        and node.module.startswith("app.schemas.")
        and any(a.name in {"BenchmarkSummaryResponse", "PerformancePeriodResponse"}
                for a in node.names)
    }
    assert sources == {_SERVICE_SCHEMA[service_file]}, (
        f"{service_file} takes its benchmark shapes from {sources} — repoint _SERVICE_SCHEMA"
    )
    expected = _EXPECTED_NOTE[service_file]
    if expected == "None":
        return
    owner, attr = expected.split(".", 1)
    assert owner == "BenchmarkSummaryResponse"
    model = getattr(importlib.import_module(_SERVICE_SCHEMA[service_file]), owner)
    assert getattr(model, attr, None) == _NOTE, (
        f"{_SERVICE_SCHEMA[service_file]}.{owner} has no {attr} equal to the D1 note"
    )


def test_the_index_screen_still_sends_no_summary():
    """If the index ever starts sending one, the guard above covers it — but it must then
    be a reviewed change, not a silent one."""
    assert _summary_calls("index_service.py") == []
    tree = ast.parse((_SERVICES / "index_service.py").read_text(encoding="utf-8"))
    sent = [
        ast.unparse(k.value)
        for node in ast.walk(tree) if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "IndexDetailResponse"
        for k in node.keywords if k.arg == "benchmark_summary"
    ]
    assert sent == ["benchmark"]
    assigned = [
        ast.unparse(node.value)
        for node in ast.walk(tree) if isinstance(node, ast.Assign)
        and any(getattr(t, "id", None) == "benchmark" for t in node.targets)
    ]
    assert assigned == ["None"], f"index benchmark is now {assigned} — label it (contract D1)"


def test_the_etf_read_back_path_stamps_the_basis():
    """Pins the step-14 call itself (the behavioural test above needs the whole build)."""
    tree = _detail_tree(E.ETFService._build_etf_detail)
    values = [
        ast.unparse(node.value)
        for node in ast.walk(tree) if isinstance(node, ast.Assign)
        and any(getattr(t, "id", None) == "benchmark" for t in node.targets)
    ]
    assert values and all(v.startswith("self._stamp_price_basis(") for v in values), values
