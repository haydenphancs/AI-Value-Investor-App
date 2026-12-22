"""Overview final review, 2026-12-22 — cluster `etf` (`etf_service`).

1. backend-assets-2: the `derived` bundle's YTD tile and the year judged on read come from
   ONE instant. A cold build whose YTD read the clock at Dec 31 23:59:59 ET (the whole
   year's return) and was written a moment after midnight used to pass both write-time
   year checks and show last year under "YTD" on Jan 1. The bundle now stores the ET year
   its YTD was computed for (`ytd_et_year`); a missing or different year is a MISS in
   both tiers.
2. contract-drift-1: `etf_snapshot_cache` rows for `profile` / `holdings_risk` written
   before `_fund_identity` (the fund as its own issuer, "Equity", "United States", ~100%
   Equities) carry no payload version and must miss once after the deploy, rebuilding
   from the cached fundamentals bundle with zero FMP calls. A current row round-trips
   with the version key removed; other categories are untouched.

Hermetic: every FMP / Supabase leg is stubbed on the instance or behind a fake client.
"""
from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.services import etf_service as E
from app.utils.market_hours import ET


@pytest.fixture(autouse=True)
def _clean_caches():
    E._cache.clear()
    E._inflight.clear()
    E._fundamentals_inflight.clear()
    yield
    E._cache.clear()
    E._inflight.clear()
    E._fundamentals_inflight.clear()


def _bare():
    return E.ETFService.__new__(E.ETFService)


def _et(*args):
    return datetime(*args, tzinfo=ET)


# ── 1. The derived bundle's YTD year ─────────────────────────────────────────────────────

def _weekday_rows(end: date, n: int, *, start_price: float = 100.0, step: float = 0.001):
    days, d = [], end
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return [{"date": day.isoformat(), "close": round(start_price * (1 + step) ** i, 4)}
            for i, day in enumerate(days)]


class _Clock:
    """`time.time()` that sits at `before` until `tick()` moves it to `after` — the
    history fetch is what carries a cold build across ET midnight."""

    def __init__(self, before: datetime, after: datetime):
        self.at = before.timestamp()
        self._after = after.timestamp()

    def tick(self):
        self.at = self._after

    def __call__(self):
        return self.at


def _install_clock(monkeypatch, clock):
    real_cycle = E.current_close_cycle_start
    monkeypatch.setattr(E.time, "time", clock)
    monkeypatch.setattr(
        E, "current_close_cycle_start",
        lambda now=None: real_cycle(now or datetime.fromtimestamp(clock(), tz=timezone.utc)),
    )


def _derived_svc(histories, *, clock=None, tier2=None):
    """A real `_get_derived` with only the history fetch and Tier 2 stubbed. `tier2` is a
    dict standing in for `etf_snapshot_cache` (freshness is the real `_tier2_is_fresh`'s
    job and has its own tests; here the payload gate is under test)."""
    svc = _bare()
    calls = {"hist": [], "puts": []}
    store = tier2 if tier2 is not None else {}

    async def _hist(symbol):
        calls["hist"].append(symbol)
        if clock is not None:
            clock.tick()
        return list(histories.get(symbol, []))

    svc._get_history = _hist
    svc._tier2_get = lambda s, c: copy.deepcopy(store.get((s, c)))
    def _put(s, c, payload):
        calls["puts"].append((s, c, copy.deepcopy(payload)))
        store[(s, c)] = json.loads(json.dumps(payload))   # the JSON round trip of a row
    svc._tier2_put = _put
    return svc, calls, store


def _ytd(bundle):
    return next(p["change_percent"] for p in bundle["performance_periods"]
                if p["label"] == "YTD")


@pytest.mark.asyncio
async def test_a_build_straddling_et_midnight_is_stamped_with_the_year_its_ytd_measured(
        monkeypatch):
    """Dec 31 2026 (Thu) 23:59:59.9 ET: the YTD is read; the history fetch lands after
    midnight, so the memory and Tier-2 stamps say 2027. The bundle must say 2026 and
    miss on Jan 1 in BOTH tiers, rebuilding to the honest new-year 0.0."""
    clock = _Clock(_et(2026, 12, 31, 23, 59, 59, 900_000), _et(2027, 1, 1, 0, 0, 0, 200_000))
    _install_clock(monkeypatch, clock)
    rows = _weekday_rows(date(2026, 12, 31), 400)
    spy = _weekday_rows(date(2026, 12, 31), 400, start_price=500.0, step=0.0007)
    svc, calls, store = _derived_svc({"QQQ": rows, "SPY": spy}, clock=clock)

    first = await svc._get_derived("QQQ")
    assert first["ytd_et_year"] == 2026, "the bundle must name the year its YTD measured"
    assert _ytd(first) > 20, "the build measured the whole of 2026 (the straddle)"
    # The memory entry was WRITTEN in 2027 ET — the write-time check alone would accept it.
    assert E._et_year(E._cache["etf:derived:QQQ"][0]) == 2027
    assert calls["puts"][-1][2]["ytd_et_year"] == 2026

    # Jan 1, memory tier: stamped 2027, computed for 2026 → a miss and a rebuild.
    second = await svc._get_derived("QQQ")
    assert second is not first and second["ytd_et_year"] == 2027
    assert _ytd(second) == 0.0, "last year's whole return reached Jan 1 under 'YTD'"
    assert len(calls["puts"]) == 2

    # Jan 1, Tier-2 tier: a cold process reading the 2026-computed row also rebuilds.
    store[("QQQ", "derived")] = json.loads(json.dumps(first))
    E._cache.clear()
    hist_before = len(calls["hist"])
    third = await svc._get_derived("QQQ")
    assert third["ytd_et_year"] == 2027 and _ytd(third) == 0.0
    assert len(calls["hist"]) > hist_before, "the 2026-computed Tier-2 row was served"


@pytest.mark.asyncio
async def test_the_ytd_tile_is_measured_at_the_build_instant_not_a_later_clock_read(
        monkeypatch):
    """`_build_performance_periods` receives the instant read at the top of the build."""
    clock = _Clock(_et(2026, 12, 31, 23, 59, 59, 900_000), _et(2027, 1, 1, 0, 0, 1))
    _install_clock(monkeypatch, clock)
    seen = []
    real = E.ETFService._build_performance_periods

    def _spy_periods(self, h, s, *, now=None):
        seen.append(now)
        return real(self, h, s, now=now)

    monkeypatch.setattr(E.ETFService, "_build_performance_periods", _spy_periods)
    rows = _weekday_rows(date(2026, 12, 31), 300)
    svc, _calls, _store = _derived_svc({"VTI": rows, "SPY": rows}, clock=clock)
    await svc._get_derived("VTI")
    assert seen and seen[0] is not None
    assert seen[0].astimezone(ET).year == 2026 and seen[0].astimezone(ET).day == 31


@pytest.mark.asyncio
async def test_a_tier2_row_written_before_the_year_key_is_a_miss_and_rebuilt():
    this_year = E._et_year(E.time.time())
    rows = _weekday_rows(date.today() - timedelta(days=3), 300)
    pre_fix = {"performance_periods": [], "benchmark_summary": None, "sma_50": 1.0}
    svc, calls, store = _derived_svc({"QQQ": rows, "SPY": rows},
                                     tier2={("QQQ", "derived"): pre_fix})
    out = await svc._get_derived("QQQ")
    assert calls["hist"], "a pre-year-key Tier-2 row was served"
    assert out["ytd_et_year"] == this_year and out["sma_50"] != 1.0
    assert store[("QQQ", "derived")]["ytd_et_year"] == this_year


@pytest.mark.asyncio
async def test_a_current_year_tier2_row_round_trips_with_no_history_pull():
    this_year = E._et_year(E.time.time())
    row = {"performance_periods": [], "benchmark_summary": None, "sma_50": 42.0,
           "ytd_et_year": this_year}
    svc, calls, _store = _derived_svc({}, tier2={("QQQ", "derived"): row})
    out = await svc._get_derived("QQQ")
    assert out["sma_50"] == 42.0 and calls["hist"] == [] and calls["puts"] == []
    # ...and the memory tier now answers on its own.
    svc._tier2_get = lambda s, c: pytest.fail("memory hit expected")
    assert (await svc._get_derived("QQQ"))["sma_50"] == 42.0


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_year", [
    "THIS_YEAR_AS_STR", "THIS_YEAR_AS_FLOAT", True, None, "LAST_YEAR", "NEXT_YEAR", [2026],
])
async def test_a_malformed_or_other_year_tier2_row_is_rebuilt_never_served(bad_year):
    this_year = E._et_year(E.time.time())
    bad = {"THIS_YEAR_AS_STR": str(this_year), "THIS_YEAR_AS_FLOAT": float(this_year),
           "LAST_YEAR": this_year - 1, "NEXT_YEAR": this_year + 1}.get(bad_year, bad_year) \
        if isinstance(bad_year, str) else bad_year
    row = {"performance_periods": [], "benchmark_summary": None, "sma_50": 42.0,
           "ytd_et_year": bad}
    rows = _weekday_rows(date.today() - timedelta(days=3), 300)
    svc, calls, _store = _derived_svc({"QQQ": rows, "SPY": rows},
                                      tier2={("QQQ", "derived"): row})
    out = await svc._get_derived("QQQ")
    assert calls["hist"], f"ytd_et_year={bad!r} was served as a hit"
    assert out["ytd_et_year"] == this_year and out["sma_50"] != 42.0


@pytest.mark.asyncio
async def test_a_memory_bundle_without_the_year_key_is_a_miss():
    rows = _weekday_rows(date.today() - timedelta(days=3), 300)
    E._cache_set("etf:derived:QQQ", {"sma_50": 1.0, "marker": "pre-fix"}, E._DERIVED_TTL)
    svc, calls, _store = _derived_svc({"QQQ": rows, "SPY": rows})
    out = await svc._get_derived("QQQ")
    assert "marker" not in out and calls["hist"]


@pytest.mark.asyncio
async def test_degraded_builds_still_carry_the_year_and_keep_their_gates():
    """No S&P → memory-only (300 s), never Tier 2; an empty history → nothing cached.
    Both still name their YTD year, and the memory-only bundle is a hit in that year."""
    this_year = E._et_year(E.time.time())
    rows = _weekday_rows(date.today() - timedelta(days=3), 300)
    svc, calls, _store = _derived_svc({"TLT": rows, "SPY": []})
    out = await svc._get_derived("TLT")
    assert out["ytd_et_year"] == this_year and calls["puts"] == []
    assert E._cache["etf:derived:TLT"][2] == E._FUNDAMENTALS_FAILED_LEG_TTL
    n = len(calls["hist"])
    assert (await svc._get_derived("TLT")) is out and len(calls["hist"]) == n

    svc2, calls2, _ = _derived_svc({"EMPTY": [], "SPY": rows})
    out2 = await svc2._get_derived("EMPTY")
    assert out2["ytd_et_year"] == this_year and calls2["puts"] == []
    assert "etf:derived:EMPTY" not in E._cache


@pytest.mark.parametrize("bundle,ok", [
    ({"ytd_et_year": 2027}, True),
    ({"ytd_et_year": 2026}, False),
    ({"ytd_et_year": "2027"}, False),
    ({"ytd_et_year": 2027.0}, False),
    ({"ytd_et_year": True}, False),
    ({}, False),
    (None, False),
    ([2027], False),
    ("2027", False),
])
def test_derived_is_for_year_is_exact(bundle, ok):
    assert E._derived_is_for_year(bundle, 2027) is ok


# ── 2. Versioned `profile` / `holdings_risk` snapshot rows ──────────────────────────────

class _FakeQuery:
    def __init__(self, rows):
        self._rows, self._eq, self._row = rows, {}, None

    def select(self, *_a, **_k):
        return self

    def eq(self, col, val):
        self._eq[col] = val
        return self

    def limit(self, _n):
        return self

    def upsert(self, row, on_conflict=None):
        assert on_conflict == "symbol,category"
        self._row = row
        return self

    def execute(self):
        if self._row is not None:
            stored = json.loads(json.dumps(self._row))   # what PostgREST would keep
            self._rows[(stored["symbol"], stored["category"])] = stored
            return SimpleNamespace(data=[stored])
        hit = self._rows.get((self._eq.get("symbol"), self._eq.get("category")))
        return SimpleNamespace(data=[copy.deepcopy(hit)] if hit else [])


class _FakeSupabase:
    def __init__(self):
        self.rows = {}

    def table(self, name):
        assert name == "etf_snapshot_cache", name
        return _FakeQuery(self.rows)


class _NoFMP:
    """Any FMP call is a failure of the 'zero extra FMP calls' promise."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def _call(*a, **k):
            self.calls.append(name)
            raise AssertionError(f"unexpected FMP call {name}")
        return _call


def _row(symbol, category, payload, *, age=timedelta(hours=1)):
    return {"symbol": symbol, "category": category, "response_json": payload,
            "cached_at": (datetime.now(timezone.utc) - age).isoformat()}


# etf/info SILENT on issuer / class / domicile (a gold or foreign fund): the pre-fix
# builder stored the fund as its own issuer, "Equity", "United States", ~100% Equities.
_SILENT_FUND = {
    "profile": {"companyName": "ZZZQ Fund Trust", "description": "A fund.",
                "ipoDate": "2010-05-03", "website": "https://zzzq.example"},
    "etf_info": {"symbol": "ZZZQ", "assetsUnderManagement": 2.5e9,
                 "sectorsList": [{"industry": "Cash & Others", "exposure": 1.0}]},
    "holders": [{"asset": "GOLD", "name": "Gold bullion", "weightPercentage": 99.0}],
    "sector_weights": [],
    "dividends": [],
}

_PRE_FIX_PROFILE = {
    "description": "A fund.", "symbol": "ZZZQ", "etf_company": "ZZZQ Fund Trust",
    "asset_class": "Equity", "inception_date": "May 3, 2010", "domicile": "United States",
    "index_tracked": "—", "website": "zzzq.example",
}

_PRE_FIX_HOLDINGS = {
    "asset_allocation": {"equities": 99.0, "bonds": 0.0, "crypto": 0.0,
                         "commodities": 0.0, "cash": 1.0, "total_assets": "$2.50B"},
    "top_sectors": [],
    "top_holdings": [],
    "concentration": {"top_n": 1, "weight": 99.0, "insight": "Highly concentrated."},
}

# Both pre-fix rows VALIDATE against today's schemas (the schemas never changed): without
# the version gate they would be served, so these tests are not vacuous.
from app.schemas.etf import ETFHoldingsRiskResponse, ETFProfileResponse  # noqa: E402

ETFProfileResponse(**_PRE_FIX_PROFILE)
ETFHoldingsRiskResponse(**_PRE_FIX_HOLDINGS)


def _snap_svc():
    svc = _bare()
    svc.supabase = _FakeSupabase()
    svc.fmp = _NoFMP()
    return svc


@pytest.mark.asyncio
async def test_a_pre_version_profile_row_misses_and_rebuilds_from_cached_fundamentals():
    svc = _snap_svc()
    svc.supabase.rows[("ZZZQ", "profile")] = _row("ZZZQ", "profile", dict(_PRE_FIX_PROFILE))
    E._cache_set("etf:fund:ZZZQ", copy.deepcopy(_SILENT_FUND), E._FUNDAMENTALS_TTL)

    out = await svc.get_profile("zzzq")

    assert svc.fmp.calls == [], "the rebuild must reuse the cached fundamentals bundle"
    assert (out.etf_company, out.asset_class, out.domicile) == ("—", "—", "—"), \
        "the pre-fix row's made-up issuer / class / domicile was served"
    stored = svc.supabase.rows[("ZZZQ", "profile")]["response_json"]
    assert stored["_v"] == E.ETFService._SNAPSHOT_PAYLOAD_VERSIONS["profile"] == 2
    assert stored["etf_company"] == "—" and stored["asset_class"] == "—"


@pytest.mark.asyncio
async def test_a_pre_version_holdings_row_misses_and_rebuilds_from_tier2_fundamentals(
        monkeypatch):
    """The fundamentals bundle comes from its OWN Tier-2 row (a cold process): still zero
    FMP calls, and the allocation is the honest all-zero bar, not ~100% Equities."""
    svc = _snap_svc()
    sb = svc.supabase
    sb.rows[("ZZZQ", "holdings_risk")] = _row("ZZZQ", "holdings_risk",
                                              copy.deepcopy(_PRE_FIX_HOLDINGS))
    sb.rows[("ZZZQ", "fundamentals")] = _row("ZZZQ", "fundamentals",
                                             copy.deepcopy(_SILENT_FUND))
    import app.database as db_mod
    monkeypatch.setattr(db_mod, "get_supabase", lambda: sb)

    out = await svc.get_holdings_risk("ZZZQ")

    assert svc.fmp.calls == []
    alloc = out.asset_allocation
    assert (alloc.equities, alloc.bonds, alloc.cash) == (0.0, 0.0, 0.0), \
        "the pre-fix ~100% Equities row was served"
    stored = sb.rows[("ZZZQ", "holdings_risk")]["response_json"]
    assert stored["_v"] == 2 and stored["asset_allocation"]["equities"] == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize("category", ["profile", "holdings_risk"])
async def test_a_current_version_row_round_trips_without_its_version_key(category):
    svc = _snap_svc()
    E._cache_set("etf:fund:ZZZQ", copy.deepcopy(_SILENT_FUND), E._FUNDAMENTALS_TTL)
    method = getattr(svc, "get_profile" if category == "profile" else "get_holdings_risk")
    built = await method("ZZZQ")
    assert svc.supabase.rows[("ZZZQ", category)]["response_json"]["_v"] == 2

    # The helper hands back the payload WITHOUT `_v`, equal to what was built.
    read = svc._check_snapshot_cache("ZZZQ", category)
    assert read is not None and "_v" not in read
    assert read == built.model_dump()

    # A cold process (memory empty) is served from Tier 2 alone: no fundamentals read.
    E._cache.clear()

    async def _no_fund(symbol):
        raise AssertionError("a current-version Tier-2 row was not served")

    svc._get_fundamentals = _no_fund
    again = await method("ZZZQ")
    assert again.model_dump() == built.model_dump()
    assert svc.fmp.calls == []


@pytest.mark.parametrize("version", [None, 1, 3, "2", True, 2.0, [2], {"v": 2}])
@pytest.mark.parametrize("category", ["profile", "holdings_risk"])
def test_a_row_with_a_missing_or_other_version_is_a_miss(category, version):
    svc = _snap_svc()
    payload = copy.deepcopy(_PRE_FIX_PROFILE if category == "profile" else _PRE_FIX_HOLDINGS)
    if version is not None:
        payload["_v"] = version
    svc.supabase.rows[("ZZZQ", category)] = _row("ZZZQ", category, payload)
    assert svc._check_snapshot_cache("ZZZQ", category) is None


@pytest.mark.parametrize("category", ["profile", "holdings_risk"])
def test_a_current_version_row_past_24h_is_still_stale(category):
    svc = _snap_svc()
    payload = copy.deepcopy(_PRE_FIX_PROFILE if category == "profile" else _PRE_FIX_HOLDINGS)
    payload["_v"] = 2
    svc.supabase.rows[("ZZZQ", category)] = _row("ZZZQ", category, payload,
                                                 age=timedelta(hours=25))
    assert svc._check_snapshot_cache("ZZZQ", category) is None


def test_unversioned_categories_are_written_and_read_exactly_as_before():
    svc = _snap_svc()
    payload = {"symbol": "ZZZQ", "dividends": [], "note": "kept"}
    svc._upsert_snapshot_cache("ZZZQ", "dividend_history", payload)
    assert "_v" not in svc.supabase.rows[("ZZZQ", "dividend_history")]["response_json"]
    assert svc._check_snapshot_cache("ZZZQ", "dividend_history") == payload
    # A dividend row from before the version existed is still a hit.
    svc.supabase.rows[("OLD", "dividend_history")] = _row("OLD", "dividend_history",
                                                          {"symbol": "OLD"})
    assert svc._check_snapshot_cache("OLD", "dividend_history") == {"symbol": "OLD"}


def test_the_version_stamp_never_mutates_the_callers_payload():
    svc = _snap_svc()
    payload = copy.deepcopy(_PRE_FIX_PROFILE)
    svc._upsert_snapshot_cache("ZZZQ", "profile", payload)
    assert "_v" not in payload
    assert svc.supabase.rows[("ZZZQ", "profile")]["response_json"]["_v"] == 2


def test_a_failing_snapshot_write_is_logged_not_raised(caplog):
    svc = _bare()

    class _Boom:
        def table(self, _name):
            raise RuntimeError("supabase down")

    svc.supabase = _Boom()
    with caplog.at_level("WARNING"):
        svc._upsert_snapshot_cache("ZZZQ", "profile", dict(_PRE_FIX_PROFILE))
    assert any("upsert failed (profile) for ZZZQ" in r.getMessage() for r in caplog.records)
