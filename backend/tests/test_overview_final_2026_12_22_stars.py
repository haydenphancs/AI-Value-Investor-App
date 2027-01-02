"""Overview final review, 2026-12-22 — cluster "stars" (finding backend-snapshots-3).

The Profitability and Price cards moved from Python's half-to-even ``round(weighted)`` to
``app.utils.snapshot_rating.star_rating`` (a half rounds UP) on 2026-12-21, but neither card's
``_SNAPSHOT_PAYLOAD_VERSION`` moved. Both Tier-2 readers return the STORED ``rating`` (never
recomputed from ``weighted_score``), so a row written before the deploy with a 2.5 mean kept
2★ "Soft" for up to 24 h beside a fresh build of the same inputs at 3★ "Moderate".

Fixed by bumping Profitability 8 → 9 and Price 13 → 14: a pre-fix row is a miss and is
rebuilt. Pinned here:

1. the versions moved (and the readers refuse every version but the current one — older,
   newer, missing, or the wrong type);
2. a 2.5 mean rates 3★ and a 4.5 mean 5★ on BOTH cards, through the real builders (the
   inputs are chosen so the old ``round`` would give 2★ / 4★: the case is not vacuous);
3. what a current build writes reads back with the half-up star.

Hermetic: stubbed FMP, Profit Power, peer lookup and Supabase tables (the existing harnesses,
imported, never copied).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.services import profitability_snapshot_service as ps
from app.services import valuation_snapshot_service as vss

from test_snapshot_cards_2026_10_07_profitability_health import (
    _Supabase as _ProfTable,
    _prof,
)
from tests.test_valuation_snapshot_earnings_stamp_2026_12_20 import _serve, _svc as _price_svc

# A stored row as a PRE-FIX build wrote it: the 2.5 mean with its half-to-even star.
_OLD_PROF_VERSION = 8
_OLD_PRICE_VERSION = 13


def _fresh(response_json, age=timedelta(hours=2)):
    cached_at = datetime.now(timezone.utc) - age
    return [{"response_json": dict(response_json), "cached_at": cached_at.isoformat()}]


# ══════════════════════════════════════════════════════════════════════════════════════
# 1. The versions moved, and only the current one is served
# ══════════════════════════════════════════════════════════════════════════════════════


def test_both_cards_bumped_their_payload_version_for_the_half_up_star():
    """Mutation: leaving either constant at its pre-fix value fails here, and the
    pre-fix-row tests below then SERVE the 2★ row."""
    assert ps._SNAPSHOT_PAYLOAD_VERSION == 9
    # 15 (2026-12-25): the multiples rest on a market cap that counts every share class.
    # 16 (2027-01-01): those of a foreign company whose US shares FMP counts wrong, on the right cap.
    assert vss._SNAPSHOT_PAYLOAD_VERSION == 16


def _prof_row(version, *, rating=2, weighted=2.5, stamp=None):
    body = {"category": "Profitability", "rating": rating, "metrics": [],
            "full_report_available": True, "weighted_score": weighted,
            ps._NEXT_EARNINGS_KEY: stamp}
    if version is not ...:
        body[ps._VERSION_KEY] = version
    return body


def _prof_reader(rows):
    svc = ps.ProfitabilitySnapshotService.__new__(ps.ProfitabilitySnapshotService)
    svc.supabase = _ProfTable(rows)
    return svc


@pytest.mark.parametrize("version", [
    _OLD_PROF_VERSION,          # the pre-fix row: half-to-even star
    7, 1,                       # anything older
    10,                         # a NEWER build's row (rolled-back web): rebuilt, never trusted
    ...,                        # no version key at all (pops to 1)
    "9", 9.5, None, True,       # the wrong type / shape of the current number
])
def test_a_profitability_row_of_any_other_version_is_a_miss(version):
    assert _prof_reader(_fresh(_prof_row(version)))._check_supabase_cache("MCD") is None


def test_a_current_profitability_row_is_served_as_stored():
    """Anti-vacuity for the miss above: the same body at the current version reads back."""
    got = _prof_reader(_fresh(_prof_row(ps._SNAPSHOT_PAYLOAD_VERSION, rating=3)))\
        ._check_supabase_cache("MCD")
    assert got is not None and (got.rating, got.weighted_score) == (3, 2.5)


def _price_row(version, *, rating=2, weighted=2.5):
    body = {"category": "Price", "rating": rating, "metrics": [],
            "full_report_available": True, "weighted_score": weighted,
            vss._DCF_SOURCE_KEY: False, vss._NEXT_EARNINGS_KEY: None}
    if version is not ...:
        body[vss._VERSION_KEY] = version
    return body


@pytest.mark.parametrize("version", [
    _OLD_PRICE_VERSION, 15, 14, 12, 1, 17, ..., "16", 16.5, None, True,
])
def test_a_price_row_of_any_other_version_is_a_miss(version, monkeypatch):
    svc = _price_svc(monkeypatch, rows=_fresh(_price_row(version)))
    assert svc._check_supabase_cache("NVDA") is None


def test_a_current_price_row_is_served_as_stored(monkeypatch):
    svc = _price_svc(monkeypatch, rows=_fresh(_price_row(vss._SNAPSHOT_PAYLOAD_VERSION, rating=3)))
    got = svc._check_supabase_cache("NVDA")
    assert got is not None and (got.rating, got.weighted_score) == (3, 2.5)


# ══════════════════════════════════════════════════════════════════════════════════════
# 2. A half rates UP on both cards, through the real builders
# ══════════════════════════════════════════════════════════════════════════════════════

# Profitability with no peer median scores each row on its absolute bands:
# ≥ 20% → 5, ≥ 12% → 4, ≥ 5% → 3, ≥ 0% → 2. Weights gross 0.15, operating 0.20, net 0.25,
# ROE 0.25, ROA 0.15.
_PCT_FOR_SCORE = {5: 0.25, 4: 0.15, 3: 0.08, 2: 0.02}


def _prof_for(gross, op, net, roe, roa, monkeypatch):
    p = _PCT_FOR_SCORE
    ratios = [{"revenuePerShareTTM": 36.0, "grossProfitMarginTTM": p[gross],
               "operatingProfitMarginTTM": p[op], "netProfitMarginTTM": p[net],
               "debtToEquityRatioTTM": 1.2}]
    km = [{"returnOnEquityTTM": p[roe], "returnOnAssetsTTM": p[roa]}]
    return _prof(monkeypatch, ratios=ratios, km=km, bench={})


@pytest.mark.asyncio
@pytest.mark.parametrize("scores,weighted,stars", [
    ((3, 3, 2, 2, 3), 2.5, 3),     # round(2.5) == 2 "Soft"
    ((5, 5, 4, 4, 5), 4.5, 5),     # round(4.5) == 4: "High" was unreachable at a half
])
async def test_a_profitability_card_on_a_half_rates_up(scores, weighted, stars, monkeypatch):
    snap, degraded = await _prof_for(*scores, monkeypatch)._compute_with_status("MCD")
    assert [m.score for m in snap.metrics] == list(scores), "the fixture no longer scores as meant"
    assert snap.weighted_score == weighted
    assert round(snap.weighted_score) == stars - 1, "not a half: the case proves nothing"
    assert snap.rating == stars
    assert "no_values" not in degraded


def _price_card(fr, bench=None):
    return vss.build_price_snapshot(fr=fr, km={}, cf={}, inc={}, bs={}, profile={},
                                    bench=bench or {}, ticker="XYZ")


def test_a_price_card_on_two_and_a_half_rates_three_stars():
    """P/E 60 on its no-peer bands scores 1; the four unscored multiples vote the neutral 3:
    0.25 + 0.45 + 0.45 + 0.60 + 0.75 = 2.5."""
    snap = _price_card({"priceToEarningsRatioTTM": 60.0})
    assert snap.weighted_score == 2.5 and round(snap.weighted_score) == 2
    assert snap.rating == 3


def test_a_price_card_on_four_and_a_half_rates_five_stars():
    """Against peer medians of 20: P/E and EV/EBITDA at 10 (0.5x) score 5, the rest at 17
    (0.85x) score 4: 1.25 + 0.6 + 0.6 + 0.8 + 1.25 = 4.5."""
    bench = {k: 20.0 for k in ("pe_ratio", "ps_ratio", "pb_ratio", "pfcf_ratio", "ev_ebitda")}
    snap = _price_card({"priceToEarningsRatioTTM": 10.0, "priceToSalesRatioTTM": 17.0,
                        "priceToBookRatioTTM": 17.0, "priceToFreeCashFlowRatioTTM": 17.0,
                        "enterpriseValueMultipleTTM": 10.0}, bench)
    assert [m.score for m in snap.metrics if m.metric_key != "earnings_yield"] == [5, 4, 4, 4, 5]
    assert snap.weighted_score == 4.5 and round(snap.weighted_score) == 4
    assert snap.rating == 5


# ══════════════════════════════════════════════════════════════════════════════════════
# 3. What a current build writes reads back with the half-up star
# ══════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_a_profitability_half_round_trips_at_three_stars(monkeypatch):
    snap, _ = await _prof_for(3, 3, 2, 2, 3, monkeypatch)._compute_with_status("MCD")
    writer = _prof_reader([])
    writer._upsert_supabase_cache("MCD", snap, None)
    (payload,) = writer.supabase.upserts
    body = payload["response_json"]
    assert body[ps._VERSION_KEY] == ps._SNAPSHOT_PAYLOAD_VERSION
    assert (body["rating"], body["weighted_score"]) == (3, 2.5)
    got = _prof_reader([{"response_json": dict(body), "cached_at": payload["cached_at"]}])\
        ._check_supabase_cache("MCD")
    assert got is not None and got.rating == 3


@pytest.mark.asyncio
async def test_a_price_half_round_trips_at_three_stars(monkeypatch):
    svc = _price_svc(monkeypatch, get_ratios_ttm=[{"priceToEarningsRatioTTM": 60.0}])
    snap, degraded, writes = await _serve(svc)
    assert degraded == [] and (snap.rating, snap.weighted_score) == (3, 2.5)
    (payload,) = writes
    body = payload["response_json"]
    assert body[vss._VERSION_KEY] == vss._SNAPSHOT_PAYLOAD_VERSION
    assert body["rating"] == 3
    reader = _price_svc(monkeypatch, rows=[{"response_json": dict(body),
                                            "cached_at": payload["cached_at"]}])
    got = reader._check_supabase_cache("NVDA")
    assert got is not None and got.rating == 3
