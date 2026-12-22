"""Crypto detail Overview deep check, 2026-12-21 (cluster B4).

Five defects on the crypto Overview tab, each confirmed against the code:

1. The 52-week band (`/ohlc?days=365`, cached 6 h) was never widened to the live price or
   the 24h range, so a breakout showed "52-Week High $126,080 / From 52W High +3.11%"
   beside a 24h High of $131,000: impossible by definition. CoinGecko's 24h High can also
   lag the header price.
2. An auto-profiled coin's whitepaper kept CoinGecko's "https://", and iOS prefixes its
   own, so the tap opened "https://https://…" (host "https").
3. `_fmt_supply` had no T tier: "589247.00B SHIB".
4. "Consensus" showed the hash function ("Scrypt", "SHA-256") instead of the mechanism.
5. A return in (-0.005, 0) rounded to -0.0, which iOS renders as a green "+-0.00%".

The YTD new-year rollover (index-overview-03) was audited and does NOT apply here: crypto
detail persists no derived bundle, and YTD is recomputed from dated rows with the live ET
clock on every request.

Hermetic: every upstream is stubbed.
"""
from __future__ import annotations

import inspect
import json
import logging
import math
import re
import textwrap

import pytest

from app.services import crypto_service as cs
from app.services.crypto_service import CryptoService, _contain_live_prints, _fmt_supply

DASH = "—"


def _svc() -> CryptoService:
    return CryptoService.__new__(CryptoService)


def _stats(**over):
    """Key statistics as {label: value}, healthy BTC defaults."""
    base = dict(
        price=79_093.0, market_cap=None, volume=None, avg_volume=None,
        day_high=None, day_low=None, year_high=126_080.0, year_low=57_779.0,
        circulating_supply=None, total_supply=None, max_supply=21_000_000,
        fdv=None, symbol="BTC", max_supply_known=True,
    )
    base.update(over)
    groups = _svc()._build_key_statistics(**base)
    return {i.label: i.value for g in groups for i in g.statistics}


def _money(text: str) -> float:
    return float(text.replace("$", "").replace(",", ""))


# ── 1. the price is never outside its own band ───────────────────────────────

def test_a_breakout_widens_the_52_week_high_to_the_24h_high():
    """The reproduced case: price 130k, 24h High 131k, cached band 126,080 / 57,779."""
    s = _stats(price=130_000.0, day_high=131_000.0, day_low=125_000.0)
    assert s["52-Week High"] == "$131,000.00"
    assert s["From 52W High"] == "-0.76%"
    assert s["24h High"] == "$131,000.00"
    assert s["52-Week Low"] == "$57,779.00", "the far end must not move"
    assert s["52-Week % Range"] == "126.73%"


def test_a_crash_widens_the_52_week_low_to_the_24h_low():
    s = _stats(price=50_000.0, day_high=52_000.0, day_low=49_000.0)
    assert s["52-Week Low"] == "$49,000.00"
    assert s["From 52W Low"] == "+2.04%"
    assert s["52-Week High"] == "$126,080.00"


def test_a_lagging_24h_high_is_widened_to_the_price():
    """CoinGecko's high_24h can sit below the header price."""
    s = _stats(price=130_000.0, day_high=129_000.0, day_low=128_000.0)
    assert s["24h High"] == "$130,000.00"
    assert s["52-Week High"] == "$130,000.00"
    assert s["From 52W High"] == "+0.00%"


def test_a_lagging_24h_low_is_widened_to_the_price():
    s = _stats(price=50_000.0, day_high=51_000.0, day_low=50_500.0)
    assert s["24h Low"] == "$50,000.00"
    assert s["52-Week Low"] == "$50,000.00"
    assert s["From 52W Low"] == "+0.00%"


def test_a_price_inside_the_band_changes_nothing():
    """Anti-vacuity: the healthy path is untouched."""
    s = _stats(price=79_093.0, day_high=79_500.0, day_low=78_100.0)
    assert s["52-Week High"] == "$126,080.00" and s["52-Week Low"] == "$57,779.00"
    assert s["24h High"] == "$79,500.00" and s["24h Low"] == "$78,100.00"
    assert s["From 52W High"].startswith("-") and s["From 52W Low"].startswith("+")


@pytest.mark.parametrize("hi,lo", [(None, 57_779.0), (126_080.0, None), (None, None),
                                   (0.0, 57_779.0), (126_080.0, 0.0)])
def test_a_single_print_never_builds_an_unknown_end(hi, lo):
    """A half-known or zero band stays half-known: no "52-Week High" made of one price."""
    s = _stats(year_high=hi, year_low=lo, price=130_000.0, day_high=131_000.0,
               day_low=1.0)
    assert s["52-Week % Range"] == DASH
    if not hi:
        assert s["From 52W High"] == DASH
        assert s["52-Week High"] in (DASH, "$0.00")
    else:
        assert s["52-Week High"] == "$131,000.00", "the KNOWN end is still widened"
    if not lo:
        assert s["From 52W Low"] == DASH
        assert s["52-Week Low"] in (DASH, "$0.00")
    else:
        assert s["52-Week Low"] == "$1.00", "the KNOWN end is still widened"


def test_an_unknown_24h_range_is_not_built_from_the_price():
    s = _stats(price=130_000.0, day_high=None, day_low=None)
    assert s["24h High"] == DASH and s["24h Low"] == DASH
    assert s["52-Week High"] == "$130,000.00"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -5.0, 0.0, True, "130000", None])
def test_a_bad_print_never_moves_anything(bad):
    """A NaN in max() is order-dependent; a bool is an int; a string would TypeError."""
    out = _contain_live_prints(bad, 131_000.0, 125_000.0, 126_080.0, 57_779.0)
    assert out == (131_000.0, 125_000.0, 131_000.0, 57_779.0), out
    out = _contain_live_prints(130_000.0, bad, bad, 126_080.0, 57_779.0)
    assert out[2:] == (130_000.0, 57_779.0), out
    assert out[:2] == (bad, bad) or (out[0] is bad and out[1] is bad)


_GRID = [
    # price,    day_high,  day_low,   year_high, year_low
    (130_000.0, 131_000.0, 125_000.0, 126_080.0, 57_779.0),
    (50_000.0, 52_000.0, 49_000.0, 126_080.0, 57_779.0),
    (130_000.0, 129_000.0, 131_500.0, 126_080.0, 57_779.0),   # 24h pair malformed (swapped)
    (5.4e-06, 5.3e-06, 5.5e-06, 1.2e-05, 6.0e-06),            # SHIB-sized, all lagging
    (1e-11, None, None, 2e-11, 2e-11),                        # a dust coin under its band
    (2_000_000.0, None, 1.0, 1.5, 1.0),                       # an absurd spike
]


@pytest.mark.parametrize("price,dh,dl,yh,yl", _GRID)
def test_the_rendered_band_always_contains_the_price(price, dh, dl, yh, yl):
    day_high, day_low, year_high, year_low = _contain_live_prints(price, dh, dl, yh, yl)
    assert year_low <= price <= year_high
    if day_high is not None:
        assert day_high >= price and day_high <= year_high
    if day_low is not None:
        assert day_low <= price and day_low >= year_low
    s = _stats(price=price, day_high=dh, day_low=dl, year_high=yh, year_low=yl)
    assert not (s["From 52W High"].startswith("+") and s["From 52W High"] != "+0.00%"), s
    assert not s["From 52W Low"].startswith("-"), s


class _FakeCG:
    async def resolve_coin_id(self, base):
        return "bitcoin"


def _breakout_payload():
    return {
        "id": "bitcoin", "name": "Bitcoin",
        "market_data": {
            "current_price": {"usd": 130_000.0},
            "market_cap": {"usd": 2.6e12},
            "total_volume": {"usd": 6.0e10},
            "high_24h": {"usd": 131_000.0},
            "low_24h": {"usd": 125_000.0},
            "price_change_24h": 4_000.0,
            "price_change_percentage_24h": 3.17,
            "circulating_supply": 19_900_000.0,
            "total_supply": 19_900_000.0,
            "max_supply": 21_000_000.0,
        },
        "description": {"en": "durable prose"},
        "genesis_date": "2009-01-03",
    }


@pytest.mark.asyncio
async def test_the_detail_build_widens_a_stale_cached_band(monkeypatch):
    """End to end: the 6-h /ohlc band is stale; the live fundamentals carry the breakout."""
    cs._cache.clear()
    monkeypatch.setattr(cs, "get_supabase", lambda: None, raising=True)
    monkeypatch.setattr(cs, "get_fmp_client", lambda: None, raising=True)
    monkeypatch.setattr(cs, "get_coingecko_client", lambda: _FakeCG(), raising=True)
    svc = cs.CryptoService()
    daily = [{"date": f"2026-12-{d:02d}", "close": 120_000.0 + d * 100, "volume": 1.0e9}
             for d in range(1, 21)]

    async def fake_history(symbol, days, intraday=False):
        return list(daily)

    async def fake_fundamentals(symbol):
        return _breakout_payload()

    async def fake_related(symbols):
        return []

    async def fake_band(symbol):
        return (126_080.0, 57_779.0)

    async def fake_snapshots(*a, **k):
        return []

    class _NoFMP:
        async def get_historical_prices(self, *a, **k):
            raise RuntimeError("fmp not used in this test")

    monkeypatch.setattr(svc, "_cg_history", fake_history)
    monkeypatch.setattr(svc, "_get_coin_fundamentals", fake_fundamentals)
    monkeypatch.setattr(svc, "_cg_related_quotes", fake_related)
    monkeypatch.setattr(svc, "_cg_52_week_band", fake_band)
    monkeypatch.setattr(svc, "_build_snapshots", fake_snapshots)
    svc.fmp = _NoFMP()
    try:
        out = await svc.get_crypto_detail("BTC", chart_range="3M")
    finally:
        cs._cache.clear()
    rows = {i.label: i.value for g in out.key_statistics_groups for i in g.statistics}
    assert out.current_price == 130_000.0
    assert rows["52-Week High"] == "$131,000.00", rows
    assert rows["From 52W High"] == "-0.76%", rows
    assert _money(rows["24h High"]) <= _money(rows["52-Week High"])


# ── 2. links are scheme-less, like the curated profiles ──────────────────────

@pytest.mark.parametrize("raw,expected", [
    ("https://litecoin.org/litecoin.pdf", "litecoin.org/litecoin.pdf"),
    ("HTTPS://a.io/wp.pdf", "a.io/wp.pdf"),
    ("http://x.org/wp.pdf/", "x.org/wp.pdf"),
    ("  https://a.io/wp  ", "a.io/wp"),
    ("https://https://x.org/a", "x.org/a"),
    ("//cdn.x.org/w.pdf", "cdn.x.org/w.pdf"),
    ("x.org/wp.pdf", "x.org/wp.pdf"),             # already bare: unchanged
    ("x.org:8080/wp.pdf", "x.org:8080/wp.pdf"),   # a port is not a scheme
    ("x.org/r?u=https://y.org", "x.org/r?u=https://y.org"),  # only the LEADING scheme
    ("ipfs://QmHash", None),                      # iOS would open "https://ipfs://…"
    ("mailto:team@x.org", None),
    ("javascript:alert(1)", None),
    ("https://", None),
    ("", None), ("   ", None), (None, None), (7, None), (["https://a.io"], None),
])
def test_the_whitepaper_never_keeps_a_scheme(raw, expected):
    profile = _svc()._build_profile_from_coingecko("LTC", {
        "name": "Litecoin", "links": {"homepage": ["https://litecoin.org/"], "whitepaper": raw},
    })
    assert profile["whitepaper"] == expected
    assert profile["website"] == "litecoin.org"
    if profile["whitepaper"]:
        assert "://" not in profile["whitepaper"].split("?")[0]
        assert not profile["whitepaper"].lower().startswith(("http", "/"))


@pytest.mark.parametrize("links,expected", [
    ({"homepage": ["https://a.io/"]}, "a.io"),
    ({"homepage": ["", "   ", None, "HTTP://B.io/"]}, "B.io"),   # first USABLE homepage
    ({"homepage": ["ipfs://Qm", "https://c.io"]}, "c.io"),
    ({"homepage": "https://d.io/"}, "d.io"),                      # a bare string, not chars
    ({"homepage": None}, ""), ({"homepage": 7}, ""), ({}, ""),
])
def test_the_website_takes_the_first_usable_homepage(links, expected):
    assert _svc()._build_profile_from_coingecko("X", {"links": links})["website"] == expected


@pytest.mark.parametrize("links", [None, [], "https://a.io", 7])
def test_a_malformed_links_block_does_not_crash(links):
    profile = _svc()._build_profile_from_coingecko("X", {"links": links})
    assert profile["website"] == "" and profile["whitepaper"] is None


def test_the_unbound_call_shape_from_the_review_still_works():
    profile = CryptoService._build_profile_from_coingecko(None, "RNDR", {"links": {
        "homepage": ["https://rendernetwork.com/"],
        "whitepaper": "https://renderfoundation.com/whitepaper"}})
    assert profile["website"] == "rendernetwork.com"
    assert profile["whitepaper"] == "renderfoundation.com/whitepaper"


def test_the_curated_whitepapers_are_already_bare():
    """The convention the auto profile now matches; iOS relies on it."""
    for symbol, profile in cs._CRYPTO_PROFILES.items():
        wp = profile.get("whitepaper")
        assert wp is None or "://" not in wp, symbol


# ── 3. supply has a T tier ───────────────────────────────────────────────────

@pytest.mark.parametrize("value,expected", [
    (589_247e9, "589.25T SHIB"),
    (420_690e9, "420.69T SHIB"),
    (9.6e12, "9.60T SHIB"),
    (1e12, "1.00T SHIB"),
    (999.99e9, "999.99B SHIB"),          # the boundary stays at B
    (999_999_999_999, "1.00T SHIB"),     # never "1000.00B"
    (999_999_999.9, "1.00B SHIB"),       # never "1000.00M"
    (4.2e17, "420,000.00T SHIB"),        # grouped, no invented quadrillion unit
    (21e6, "21.00M SHIB"),
    (19_900_000, "19.90M SHIB"),
    (123_456, "123,456 SHIB"),
    (0, "0 SHIB"),
])
def test_supply_tiers(value, expected):
    assert _fmt_supply(value, "SHIB") == expected


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), float("-inf"), True, "5e12"])
def test_an_unusable_supply_is_a_dash(bad):
    assert _fmt_supply(bad, "BTC") == DASH


def test_the_key_statistics_supply_column_uses_the_t_tier():
    s = _stats(circulating_supply=589_247e9, total_supply=589_500e9,
               max_supply=None, max_supply_known=True, symbol="SHIB")
    assert s["Circulating Supply"] == "589.25T SHIB"
    assert s["Total Supply"] == "589.50T SHIB"
    assert s["Max Supply"] == "No Cap"


# ── 4. consensus is a mechanism, never a bare hash function ──────────────────

@pytest.mark.parametrize("coin,expected", [
    ({"hashing_algorithm": "Scrypt", "categories": ["Proof of Work (PoW)"]},
     "Proof of Work (Scrypt)"),
    ({"hashing_algorithm": "SHA-256", "categories": ["Proof of Work (PoW)", "Meme"]},
     "Proof of Work (SHA-256)"),
    ({"hashing_algorithm": "  ", "categories": ["Proof of Work (PoW)"]}, "Proof of Work (PoW)"),
    ({"hashing_algorithm": 7, "categories": ["Proof of Work (PoW)"]}, "Proof of Work (PoW)"),
    ({"categories": ["Proof of Work (PoW)"]}, "Proof of Work (PoW)"),
    ({"categories": ["Proof of Stake (PoS)"]}, "Proof of Stake (PoS)"),
    # A hash left on a coin that moved to staking is not its consensus.
    ({"hashing_algorithm": "Ethash", "categories": ["Proof of Stake (PoS)"]},
     "Proof of Stake (PoS)"),
    ({"categories": ["Proof of Work (PoW)", "Proof of Stake (PoS)"]}, "Hybrid PoW/PoS"),
    # A hash with no category is unknown, never presented as the consensus.
    ({"hashing_algorithm": "SHA-256", "categories": []}, "Unknown"),
    ({"hashing_algorithm": "RandomX"}, "Unknown"),
    ({"categories": None}, "Unknown"),
    ({"categories": "Proof of Work"}, "Unknown"),              # not a list: no char walk
    ({"categories": [None, 7, "Proof of Work (PoW)"]}, "Proof of Work (PoW)"),
    ({}, "Unknown"),
])
def test_consensus_comes_from_the_categories(coin, expected):
    profile = _svc()._build_profile_from_coingecko("X", {"name": "X coin", **coin})
    assert profile["consensus_mechanism"] == expected
    assert profile["consensus_mechanism"] not in {"Scrypt", "SHA-256", "Ethash", "RandomX"}


def _snapshot_text(symbol, name, profile):
    return " ".join(p for snap in _svc()._default_snapshots(symbol, name, profile)
                    for p in snap.paragraphs)


def test_the_template_snapshot_states_the_mechanism():
    ltc = _svc()._build_profile_from_coingecko("LTC", {
        "name": "Litecoin", "hashing_algorithm": "Scrypt",
        "categories": ["Proof of Work (PoW)"], "asset_platform_id": None,
    })
    text = _snapshot_text("LTC", "Litecoin", ltc)
    assert "Consensus mechanism: Proof of Work (Scrypt)." in text
    assert "Consensus mechanism: Scrypt." not in text
    assert "stake" not in text, "a proof-of-work coin is not secured by staking"

    bare_hash = _svc()._build_profile_from_coingecko("BCH", {
        "name": "Bitcoin Cash", "hashing_algorithm": "SHA-256", "categories": [],
    })
    text = _snapshot_text("BCH", "Bitcoin Cash", bare_hash)
    assert "Consensus mechanism:" not in text and "SHA-256" not in text


# ── 5. a rounded return is never a signed zero ───────────────────────────────

def _periods(**over):
    base = dict(
        one_month=None, ytd=None, one_year=None, three_year=None, five_year=None,
        all_time=None, bench_1m=None, bench_ytd=None, bench_1y=None, bench_3y=None,
        bench_5y=None, bench_all_time=None, benchmark_label="BTC", symbol="ETH",
    )
    base.update(over)
    return {p.label: p for p in _svc()._build_performance_periods(**base)}


def _positive_zero(x) -> bool:
    return x == 0 and math.copysign(1.0, x) == 1.0


def test_a_tiny_loss_is_a_positive_zero_on_every_field():
    rows = _periods(one_month=-0.004, bench_1m=0.002, ytd=-0.0, bench_ytd=-0.003)
    m, y = rows["1 Month"], rows["YTD"]
    assert _positive_zero(m.change_percent)
    # -0.0 - 0.0 is -0.0: the vs-market delta inherited the sign bit before the fix.
    assert _positive_zero(m.vs_market_percent)
    assert _positive_zero(m.sp_return_percent)
    assert _positive_zero(y.change_percent) and _positive_zero(y.sp_return_percent)
    assert _positive_zero(y.vs_market_percent)
    body = json.dumps([p.model_dump() for p in rows.values()])
    assert "-0.0" not in body, body


def test_a_real_loss_keeps_its_sign():
    """Anti-vacuity: only the zero is folded."""
    rows = _periods(one_month=-1.234, bench_1m=0.5, one_year=-0.006)
    assert rows["1 Month"].change_percent == -1.23
    assert rows["1 Month"].vs_market_percent == -1.73
    assert rows["1 Year"].change_percent == -0.01


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "8.1", True])
def test_a_non_finite_return_omits_its_row(bad, caplog):
    caplog.set_level(logging.WARNING, logger=cs.logger.name)
    rows = _periods(one_month=bad, one_year=12.0)
    assert "1 Month" not in rows and rows["1 Year"].change_percent == 12.0
    assert any("ETH" in r.getMessage() and "1 Month" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("bad", [float("nan"), float("-inf"), "0.5"])
def test_a_non_finite_benchmark_leaves_vs_market_empty(bad):
    row = _periods(one_month=3.0, bench_1m=bad)["1 Month"]
    assert row.change_percent == 3.0
    assert row.sp_return_percent is None and row.vs_market_percent is None


# ── the YTD audit: nothing persisted, so nothing to roll over ────────────────

def _code(fn) -> str:
    src = textwrap.dedent(inspect.getsource(fn))
    return "\n".join(re.sub(r"#.*", "", line) for line in src.splitlines())


def test_crypto_ytd_is_recomputed_per_request_from_dated_rows():
    """index-overview-03 was a YTD frozen into a close-cycle-fresh bundle. Crypto detail has
    no such bundle: YTD is derived from the dated history on every call, on the live ET
    clock. If a derived or response cache is ever added here it inherits the new-year bug;
    this test is the tripwire."""
    code = _code(CryptoService.get_crypto_detail)
    assert "ytd_return = _compute_ytd_return(historical)" in code
    module = _code(cs)
    writes = [ln for ln in module.splitlines()
              if re.search(r"_cache_set\(|\.upsert\(|\.insert\(", ln)
              and "def _cache_set" not in ln]
    assert len(writes) >= 5, "anti-vacuity: the write scan found nothing"
    assert not [ln for ln in writes if re.search(r"ytd|perf|detail", ln, re.I)], writes
