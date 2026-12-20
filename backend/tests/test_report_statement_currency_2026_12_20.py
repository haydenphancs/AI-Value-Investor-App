"""A market cap is put in the statements' currency before it meets a statement figure (2026-12-20).

FMP gives an ADR's cap in US dollars and its statements in the reporting currency. Three report
numbers divided one by the other: the dividend / buyback yields (TSM 22.09% for 0.78%), the
Altman Z (BABA 1.65 "Distress" for 2.89 "Grey Zone"), and the style score's free-cash-flow yield.
FMP's key-metrics-ttm cap is in the reporting currency, but only for a filer whose two currencies
DIFFER: INFY files in USD and its key-metrics cap is in INR.

The caps are FMP's own recorded answers (tests/fixtures/key_stats_pe/fmp_2026_10_09.json); the
balance sheets are illustrative. Hermetic: fake clients, no network.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import pytest

import tests.test_health_check_deepcheck as hcd
from app.integrations.fmp import FMPNotEntitledException, FMPRateLimitException
from app.schemas.signal_of_confidence import SignalOfConfidenceSummarySchema
from app.services import health_check_service as hc
from app.services import health_snapshot_service as hs
from app.services import signal_of_confidence_service as sos
from app.services.stock_overview_service import StockOverviewService
from app.services.valuation_snapshot_service import build_price_snapshot
from app.utils import market_cap_currency as mcc
from app.utils.market_cap_currency import (
    currencies_differ,
    statement_currency_market_cap,
    statement_currency_rate,
)
from tests.test_soc_deepcheck import _FMP, _QEND, _cf, _inc, _served, _wire

_FIX = json.loads(
    (Path(__file__).parent / "fixtures/key_stats_pe/fmp_2026_10_09.json").read_text())


def _rec(ticker):
    f = _FIX[ticker]
    profile = f["profile"][0] if isinstance(f["profile"], list) else f["profile"]
    return profile, f["income_quarterly"][0], f["key_metrics_ttm"]


_USD = {"currency": "USD", "mktCap": 2_000.0}
_TWD = {"reportedCurrency": "TWD"}


# ── the helper ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("ticker", ["TSM", "BABA", "HDB", "NVO", "SONY", "TM", "ASML", "SAP"])
def test_a_recorded_foreign_filer_gets_its_local_cap(ticker):
    profile, row, km = _rec(ticker)
    assert currencies_differ(profile, row)
    cap = statement_currency_market_cap(profile, row, km)
    assert cap == km[0]["marketCap"]
    assert statement_currency_rate(profile, row, km) == pytest.approx(cap / profile["marketCap"])


@pytest.mark.parametrize("ticker", ["INFY", "AAPL", "BHP"])
def test_a_filer_with_one_currency_keeps_the_profile_cap(ticker):
    """INFY is the trap: statements USD, key-metrics cap 4.14T INR beside a 43.7B USD cap."""
    profile, row, km = _rec(ticker)
    assert statement_currency_market_cap(profile, row, km) == profile["marketCap"]
    assert statement_currency_rate(profile, row, km) == 1.0


@pytest.mark.parametrize("profile, row", [
    ({"mktCap": 2_000.0}, _TWD), (_USD, {}), (_USD, None), (_USD, []),
    ({"currency": "US$", "mktCap": 2_000.0}, _TWD), (_USD, {"reportedCurrency": "N/A"}),
    (_USD, {"reportedCurrency": float("nan")}), (_USD, {"reportedCurrency": " usd "}),
    ([dict(_USD)], "garbage"),
])
def test_an_unknown_or_equal_currency_changes_nothing(profile, row):
    assert statement_currency_market_cap(profile, row, {"marketCap": 9e9}) == 2_000.0
    assert statement_currency_rate(profile, row, {"marketCap": 9e9}) == 1.0


@pytest.mark.parametrize("bad", [None, 0, -5.0, float("nan"), float("inf"), "n/a", True, [], {},
                                 10 ** 400])
def test_a_missing_or_malformed_local_cap_is_no_cap(bad, caplog):
    with caplog.at_level(logging.WARNING, logger=mcc.__name__):
        for km in ({"marketCap": bad}, [{"marketCap": bad}]):
            assert statement_currency_market_cap(_USD, _TWD, km, ticker="TSM") is None
            assert statement_currency_rate(_USD, _TWD, km, ticker="TSM") is None
    assert "[statement-currency-rate-missing] ticker=TSM" in caplog.text


@pytest.mark.parametrize("km", [None, [], {}, "x", [None], [[]], 5])
def test_a_malformed_key_metrics_answer_is_no_cap(km):
    assert statement_currency_market_cap(_USD, _TWD, km) is None


@pytest.mark.parametrize("local_cap", [2_000.0, 2_000.0 * 150, 2_000.0 * 3])
def test_an_impossible_exchange_rate_is_refused(local_cap, caplog):
    """A cap still in dollars (rate 1), one in yen, one with a dropped digit."""
    with caplog.at_level(logging.WARNING, logger=mcc.__name__):
        assert statement_currency_market_cap(_USD, _TWD, {"marketCap": local_cap}) is None
    assert "[statement-currency-rate-implausible]" in caplog.text
    assert statement_currency_market_cap(_USD, _TWD, {"marketCap": 2_000.0 * 28}) == 56_000.0
    # a currency with no listed rate is not checked, never refused
    assert statement_currency_market_cap(
        _USD, {"reportedCurrency": "ARS"}, {"marketCap": 3e6}) == 3e6


def test_statement_rows_in_two_currencies_have_no_cap(caplog):
    rows = [_TWD, {"reportedCurrency": "USD"}, None, "junk", {}]
    with caplog.at_level(logging.WARNING, logger=mcc.__name__):
        assert statement_currency_market_cap(_USD, rows, {"marketCap": 56_000.0}) is None
    assert "[statement-currency-mixed]" in caplog.text
    # one bad row among good ones is not a disagreement
    assert statement_currency_market_cap(
        _USD, [_TWD, None, {"reportedCurrency": 7}], {"marketCap": 56_000.0}) == 56_000.0


def test_the_callers_own_cap_and_a_missing_profile_cap():
    assert statement_currency_market_cap(_USD, {}, None, trading_cap=3_000.0) == 3_000.0
    assert statement_currency_market_cap(_USD, {}, None, trading_cap=float("nan")) == 2_000.0
    assert statement_currency_market_cap({"currency": "USD"}, {}, None) is None
    # no dollar cap: the local one stands alone, but no RATE can be derived
    bare = {"currency": "USD"}
    assert statement_currency_market_cap(bare, _TWD, {"marketCap": 56_000.0}) == 56_000.0
    assert statement_currency_rate(bare, _TWD, {"marketCap": 56_000.0}) is None


# ── Signal of Confidence ─────────────────────────────────────────────────────

_TSM_USD, _TSM_TWD = 2_347_867_631_200.0, 66_127_620_000_000.0


class _AdrFMP(_FMP):
    """A filer paying 129,650M a quarter in ``cur``; ``km`` is the key-metrics-ttm answer."""

    def __init__(self, km, *, cur="TWD", trading="USD", rows=None, shares=None, **kw):
        cash = rows or [
            dict(_cf(d, commonDividendsPaid=-129_650e6, commonStockRepurchased=-30_000e6),
                 reportedCurrency=cur) for d in _QEND]
        inc = [_inc(d, shares=(shares or {}).get(d, 4.3e9)) for d in _QEND]
        super().__init__(
            cashflow=cash, income=inc, quote={"marketCap": _TSM_USD},
            profile=[{"lastDividend": 3.0, "currency": trading, "marketCap": _TSM_USD}],
            hist=[{"date": d, "marketCap": _TSM_USD} for d in _QEND], **kw)
        self._km, self.km_calls = km, 0

    async def get_key_metrics_ttm(self, ticker):
        self.km_calls += 1
        if isinstance(self._km, BaseException):
            raise self._km
        return self._km


_GOOD_KM = [{"marketCap": _TSM_TWD}]


@pytest.mark.asyncio
async def test_a_foreign_payers_yields_are_in_one_currency(monkeypatch):
    """FAILS on the old code: 22.09%."""
    fmp = _AdrFMP(_GOOD_KM)
    out, writes = await _served(_wire(fmp), "TSM", monkeypatch)
    assert out.summary.dividend_yield == pytest.approx(0.78)
    assert out.summary.yields_known is None and out.degraded == []
    assert all(p.dividend_yield == pytest.approx(0.78) for p in out.data_points[3:])
    assert out.dividend_info.status == "Fair"
    assert out.dividend_info.five_year_avg_yield < 1.0
    # the chart's scale is in the amounts' own currency; the amounts are untouched
    assert out.data_points[-1].market_cap == pytest.approx(_TSM_TWD / 1e6)
    assert out.data_points[-1].dividend_amount == pytest.approx(129_650.0)
    assert fmp.km_calls == 1 and len(writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kw", [{"cur": "USD"}, {"trading": None}, {"cur": None}])
async def test_a_same_or_unknown_currency_build_is_unchanged_and_costs_no_call(kw):
    fmp = _AdrFMP([{"marketCap": 4e15}], **kw)
    resp, _, degraded = await _wire(fmp)._build_signal_of_confidence("INFY")
    assert fmp.km_calls == 0 and degraded == []
    assert resp.summary.dividend_yield == pytest.approx(22.09)
    assert resp.data_points[-1].market_cap == pytest.approx(_TSM_USD / 1e6)


def _assert_yields_unknown(resp):
    s = resp.summary
    assert s.yields_known is False
    assert (s.dividend_yield, s.buyback_yield, s.total_yield) == (0.0, 0.0, 0.0)
    assert s.buyback_status == "N/A" and resp.dividend_info.status == "N/A"
    assert resp.dividend_info.buyback_status == "N/A"
    assert all(p.dividend_yield == p.buyback_yield == 0.0 and p.market_cap is None
               for p in resp.data_points)
    assert resp.data_points[-1].dividend_amount == pytest.approx(129_650.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("km", [[], [{}], [{"marketCap": 0}], [{"marketCap": _TSM_USD}],
                                FMPNotEntitledException("402")])
async def test_no_safe_rate_is_unknown_and_cacheable(km, monkeypatch):
    """The vendor has no usable local cap: permanent, so the build persists and the report
    keeps the section — with its yields flagged, never a 22% one and never "Low"."""
    out, writes = await _served(_wire(_AdrFMP(km)), "TSM", monkeypatch)
    _assert_yields_unknown(out)
    assert out.degraded == [] and len(writes) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("km", [FMPRateLimitException("429"), RuntimeError("x"),
                                {"Error Message": "limit"}, None])
async def test_a_failed_rate_read_is_never_persisted(km, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=sos.__name__):
        out, writes = await _served(_wire(_AdrFMP(km)), "TSM", monkeypatch)
    _assert_yields_unknown(out)
    assert out.degraded == ["market_cap"] and writes == []
    assert "[soc-currency-rate-unavailable] ticker=TSM" in caplog.text


@pytest.mark.asyncio
async def test_dilution_stands_without_a_yield():
    fmp = _AdrFMP([], shares={d: 4.3e9 * (1 + i * 0.02) for i, d in enumerate(_QEND)})
    resp, _, _ = await _wire(fmp)._build_signal_of_confidence("TSM")
    assert resp.summary.yields_known is False
    assert resp.summary.buyback_status == "Diluting"


def _changed(n_old, old="USD", new="TWD", **new_cash):
    """12 quarters, the oldest ``n_old`` of them in ``old``."""
    return [dict(_cf(d, commonDividendsPaid=-129_650e6, commonStockRepurchased=-30_000e6),
                 reportedCurrency=old) if i < n_old
            else dict(_cf(d, **(new_cash or dict(commonDividendsPaid=-129_650e6,
                                                 commonStockRepurchased=-30_000e6))),
                      reportedCurrency=new)
            for i, d in enumerate(_QEND)]


@pytest.mark.asyncio
async def test_a_currency_change_keeps_the_quarters_since_it(caplog):
    """Every yield was "unknown" for years after the change, the trailing year's included."""
    for n_old in (1, 4, 6, 8):
        with caplog.at_level(logging.WARNING, logger=sos.__name__):
            resp, _, degraded = await _wire(
                _AdrFMP(_GOOD_KM, rows=_changed(n_old)))._build_signal_of_confidence("X")
        assert resp.summary.yields_known is None and degraded == [], n_old
        assert resp.summary.dividend_yield == pytest.approx(0.78), n_old
        # A quarter in the old currency is "not reported", never a figure over the wrong cap.
        shown = [p for p in resp.data_points if p.dividend_amount]
        assert len(shown) == min(len(resp.data_points), 12 - n_old), n_old
        assert all(p.dividend_yield < 1.0 for p in resp.data_points)
    assert "[soc-currency-change] ticker=X" in caplog.text
    # Too few quarters since the change: still unknown.
    for n_old in (9, 11):
        resp, _, degraded = await _wire(
            _AdrFMP(_GOOD_KM, rows=_changed(n_old)))._build_signal_of_confidence("X")
        _assert_yields_unknown(resp)
        assert degraded == []


@pytest.mark.asyncio
async def test_a_filer_that_moved_to_dollars_is_read_in_dollars():
    """Diageo-shaped: GBP until mid-2023, the trading currency since. No rate call is needed."""
    fmp = _AdrFMP([], rows=_changed(4, "GBP", "USD", commonDividendsPaid=-10e9))
    resp, _, degraded = await _wire(fmp)._build_signal_of_confidence("DEO")
    assert resp.summary.yields_known is None and degraded == [] and fmp.km_calls == 0
    assert resp.summary.dividend_yield == pytest.approx(40e9 / _TSM_USD * 100, abs=0.01)


def test_where_the_currency_run_is_cut():
    run = sos.SignalOfConfidenceService._newest_currency_run

    def rows(*codes):                                     # newest first
        return [{"date": d, "reportedCurrency": c} for d, c in zip(_QEND[::-1], codes)]

    one = rows(*["USD"] * 6)
    assert run("X", one) is one
    for same in ([], [None, "x", 5], rows(None, None), rows("USD", None, "usd", "N/A")):
        assert run("X", same) is same
    mixed = rows("USD", None, "USD", "USD", "USD", "GBP", "USD", "GBP")
    for order in (mixed, mixed[::-1], mixed + [None, "junk"]):
        got = run("X", order)
        assert sorted(r["date"] for r in got) == sorted(r["date"] for r in mixed[:5])
    unnamed = rows(None, "USD", None, None, "GBP")
    assert len(run("X", unnamed)) == 4                    # a row naming no currency stays
    # Four ROWS on three dates are not four quarters, and a date in both currencies is not "since".
    dup = rows("USD", "USD", "USD", "GBP")
    dup.append(dict(dup[0]))
    assert run("X", dup) is dup
    twin = rows("USD", "USD", "USD", "USD", "USD") + [{"date": _QEND[-4], "reportedCurrency": "GBP"}]
    assert run("X", twin) is twin
    undated = rows("USD", "USD", "USD", "USD") + [{"reportedCurrency": "GBP"}]
    assert len(run("X", undated)) == 4


@pytest.mark.asyncio
async def test_a_currency_change_older_than_the_window_does_not_reach_the_yields():
    older = [dict(_cf(f"{y}-12-31", commonDividendsPaid=-1e9), reportedCurrency="USD")
             for y in range(2005, 2015)]
    older += [dict(_cf(f"{y}{md}", commonDividendsPaid=-1e9), reportedCurrency="TWD")
              for y in (2021, 2022) for md in ("-03-31", "-06-30", "-09-30", "-12-31")]
    resp, _, _ = await _wire(
        _AdrFMP(_GOOD_KM, rows=older + _changed(0)))._build_signal_of_confidence("X")
    assert resp.summary.yields_known is None
    assert resp.summary.dividend_yield == pytest.approx(0.78)


def test_the_flag_is_optional_and_an_old_payload_still_decodes():
    assert SignalOfConfidenceSummarySchema.model_validate(
        {"dividend_yield": 1.0}).yields_known is None


# ── Altman Z ─────────────────────────────────────────────────────────────────

_BABA_USD, _BABA_CNY = 264_231_182_178.0, 1_746_359_749_050.0
_BABA_BS = {"totalAssets": 1800e9, "totalLiabilities": 720e9, "totalCurrentAssets": 630e9,
            "totalCurrentLiabilities": 400e9, "retainedEarnings": 600e9,
            "totalStockholdersEquity": 1080e9, "reportedCurrency": "CNY"}


def _baba(**over):
    income = [dict(r, operatingIncome=35e9, revenue=250e9, reportedCurrency="CNY")
              for r in hcd._income()]
    base = dict(
        profile=dict(hcd._PROFILE, currency="USD", mktCap=_BABA_USD), bs=[dict(_BABA_BS)],
        income=income, key_metrics=[dict(hcd._KEY_METRICS, marketCap=_BABA_CNY)])
    base.update(over)
    return hcd._answers(**base)


@pytest.mark.asyncio
async def test_the_health_check_z_of_a_foreign_filer_is_not_distress(monkeypatch):
    resp = await hcd._build(monkeypatch, _baba())
    z = hcd._metric(resp, "altman_z_score")
    assert z.value == pytest.approx(2.89, abs=0.01) and z.status == "neutral"


@pytest.mark.asyncio
async def test_the_health_check_omits_a_z_it_cannot_put_in_one_currency(monkeypatch):
    for km in ([dict(hcd._KEY_METRICS)], [dict(hcd._KEY_METRICS, marketCap=_BABA_USD)],
               [dict(hcd._KEY_METRICS, marketCap=float("nan"))]):
        resp = await hcd._build(monkeypatch, _baba(key_metrics=km))
        assert hcd._metric(resp, "altman_z_score") is None
        assert hcd._metric(resp, "current_ratio") is not None and resp.degraded == []
    resp = await hcd._build(monkeypatch, _baba(key_metrics=FMPRateLimitException("429")))
    assert hcd._metric(resp, "altman_z_score") is None and "key_metrics" in resp.degraded


@pytest.mark.asyncio
async def test_the_health_check_never_reads_a_rupee_cap_for_a_dollar_filer(monkeypatch):
    """INFY-shaped: one currency, key-metrics cap ~95x."""
    bs = dict(hcd._BS, reportedCurrency="USD")
    prof = dict(hcd._PROFILE, currency="USD")
    base = await hcd._build(monkeypatch, hcd._answers(profile=prof, bs=[bs]))
    trap = await hcd._build(monkeypatch, hcd._answers(
        profile=prof, bs=[bs], key_metrics=[dict(hcd._KEY_METRICS, marketCap=1.9e14)]))
    assert hcd._metric(trap, "altman_z_score").value == hcd._metric(base, "altman_z_score").value


@pytest.mark.asyncio
@pytest.mark.parametrize("km, expected", [
    ([{"marketCap": _BABA_CNY}], "2.89"), ([], "—"), (FMPRateLimitException("429"), "—"),
])
async def test_the_snapshot_fallback_z(km, expected, monkeypatch):
    import tests.test_health_snapshot_parity_2026_11_14 as hp

    answers = _baba(key_metrics=km)
    fmp = hp._RecordingFMP(answers)
    monkeypatch.setattr(hs, "get_sector_benchmark_lookup", lambda: hp._NoPeers())
    monkeypatch.setattr(hc, "get_health_check_service",
                        lambda: hp._FakeHC(RuntimeError("health check down")))
    svc = hs.HealthSnapshotService.__new__(hs.HealthSnapshotService)
    svc.fmp, svc.supabase = fmp, None
    snap, degraded = await svc._compute_with_status("BABA")
    row = next(m for m in snap.metrics if m.name.startswith("Altman"))
    assert row.value == expected
    assert (row.score is None) == (expected == "—")
    assert ("key_metrics" in degraded) == isinstance(km, Exception)
    assert [c[0] for c in fmp.calls].count("get_key_metrics_ttm") == 1


@pytest.mark.asyncio
async def test_the_snapshot_fallback_makes_no_extra_call_for_a_dollar_filer(monkeypatch):
    import tests.test_health_snapshot_parity_2026_11_14 as hp

    fmp = hp._RecordingFMP(hcd._answers(profile=dict(hcd._PROFILE, currency="USD"),
                                        bs=[dict(hcd._BS, reportedCurrency="USD")]))
    monkeypatch.setattr(hs, "get_sector_benchmark_lookup", lambda: hp._NoPeers())
    monkeypatch.setattr(hc, "get_health_check_service",
                        lambda: hp._FakeHC(RuntimeError("health check down")))
    svc = hs.HealthSnapshotService.__new__(hs.HealthSnapshotService)
    svc.fmp, svc.supabase = fmp, None
    snap, _ = await svc._compute_with_status("TEST")
    assert next(m for m in snap.metrics if m.name.startswith("Altman")).value != "—"
    assert "get_key_metrics_ttm" not in [c[0] for c in fmp.calls]


def test_the_overview_fallback_omits_a_foreign_filers_z():
    svc = StockOverviewService.__new__(StockOverviewService)
    inc = {"operatingIncome": 140e9, "revenue": 1000e9, "reportedCurrency": "CNY"}

    def card(currency, cap=_BABA_USD, **kw):
        return svc._build_health_snapshot(
            dict(_BABA_BS, reportedCurrency=currency), dict(inc, reportedCurrency=currency),
            {}, {}, {"marketCap": _BABA_CNY}, cap, sector="Technology",
            industry="Software - Infrastructure", **kw)

    usd = {"currency": "USD", "mktCap": _BABA_USD}
    foreign = card("CNY", profile=usd)
    assert foreign.metrics[0].value == "—" and foreign.rating == 0
    assert card("USD", profile=usd).metrics[0].value not in ("—", None)
    assert card("CNY").metrics[0].value != "—", "no profile: unknown, as before"
    assert card("USD", cap=0.0).rating == 0, "a zero cap is not a cap"


def test_the_overview_passes_the_profile_to_its_health_fallback(monkeypatch):
    seen = {}
    svc = StockOverviewService.__new__(StockOverviewService)
    real = svc._build_health_snapshot
    monkeypatch.setattr(svc, "_build_health_snapshot",
                        lambda *a, **k: seen.update(k) or real(*a, **k), raising=True)
    prof = {"currency": "USD", "mktCap": _BABA_USD}
    dummy = real({}, {}, {}, {}, {}, 0.0)
    svc._build_snapshots([], [], [], [dict(_BABA_BS)], [], 1.0, _BABA_USD, "Technology",
                         profitability_snapshot=dummy, growth_snapshot=dummy,
                         valuation_snapshot=dummy, ownership_snapshot=dummy, profile=prof)
    assert seen["profile"] is prof


# ── the Price card's last-fiscal-year rungs ──────────────────────────────────


def _pfcf(profile, km, cur):
    card = build_price_snapshot(
        fr={}, km=km, cf={"freeCashFlow": 1.0e12, "reportedCurrency": cur}, inc={}, bs={},
        profile=profile, bench={})
    return next(m.value for m in card.metrics if m.name.startswith("P/FCF"))


def test_the_price_cards_fiscal_year_pfcf_is_in_one_currency():
    adr = {"currency": "USD", "mktCap": _TSM_USD}
    assert _pfcf(adr, {"marketCap": _TSM_TWD}, "TWD") == "66.13"
    assert _pfcf(adr, {}, "TWD") == "—", "a dollar cap over TWD cash read 2.35"
    assert _pfcf(adr, {"marketCap": _TSM_USD * 95}, "USD") == "2.35", "the INFY trap"
    assert _pfcf({"mktCap": _TSM_USD}, {}, None) == "2.35", "unknown: as before"


# ── cached rows of the old meaning ───────────────────────────────────────────


def test_every_payload_whose_meaning_changed_was_bumped():
    assert sos._PAYLOAD_VERSION >= 16
    assert hc._HC_PAYLOAD_VERSION >= 12
    assert hs._SNAPSHOT_PAYLOAD_VERSION >= 12
    assert math.isfinite(mcc._RATE_BAND) and mcc._RATE_BAND > 1
