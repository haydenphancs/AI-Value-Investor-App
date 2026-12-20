"""The AI text on the crypto, ETF and index screens, the Saturday summary's opt-out and one starter
question (AI deep check 2026-12-20).

Every case here shipped: a model sentence with a lost or cut figure stored for good, an economic
claim nobody measured, a tag derived from the wrong fact, a summary written after the permission was
withdrawn. Each asserts the degraded answer: "not available", never a guess. Hermetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import settings
from app.schemas.index import SectorPerformanceEntryResponse
from app.services import chat_market_tools, chat_starters_service
from app.services import crypto_service as crypto
from app.services import etf_service as etf
from app.services import index_service as index
from app.services import portfolio_digest_schedule as job

REPO = Path(__file__).resolve().parents[2]


class _Gemini:
    """Answers `answers` in turn (the last one repeats); an exception is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[dict] = []

    async def generate_text(self, **kwargs):
        self.calls.append(kwargs)
        await asyncio.sleep(0)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, dict) else {"text": answer, "finish_reason": "STOP"}


async def _drain(mod):
    for _ in range(50):
        if not mod._background_tasks:
            return
        await asyncio.gather(*list(mod._background_tasks), return_exceptions=True)
        await asyncio.sleep(0)


@pytest.fixture(autouse=True)
def _clean_state():
    def reset():
        for mod in (crypto, etf, index):
            mod._cache.clear()
            mod._ai_refresh_inflight.clear()
            mod._background_tasks.clear()
        crypto._ai_bad_answer_until.clear()
    reset()
    yield
    reset()


# ══ Crypto ══════════════════════════════════════════════════════════════════════════════════

_SECTIONS = ("Origin and Technology", "Tokenomics", "Next Big Moves", "Risks")


def _four(body="A paragraph long enough to be kept by the parser."):
    return "".join(f"===CATEGORY==={name}\n{body}\n\n" for name in _SECTIONS)


def _crypto(monkeypatch, *answers):
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    gem = _Gemini(*answers)
    saved: list = []
    monkeypatch.setattr(crypto, "get_gemini_client", lambda: gem)
    monkeypatch.setattr(svc, "_load_snapshots_db", lambda symbol: None, raising=True)
    monkeypatch.setattr(svc, "_save_snapshots_db", lambda s, snaps: saved.append((s, snaps)) or True)
    return svc, gem, saved


@pytest.mark.parametrize("raw,expected", [
    ("2009 saw the first block of the chain.", "2009 saw the first block of the chain."),
    ("21 million coins is the hard cap.", "21 million coins is the hard cap."),
    ("51% attacks are the classic threat.", "51% attacks are the classic threat."),
    ("3.5% of supply is issued each year.", "3.5% of supply is issued each year."),
    ("-5% is the yearly change in supply.", "-5% is the yearly change in supply."),
    ("1. The chain launched with no sale.", "The chain launched with no sale."),
    ("2) 2026 is when the upgrade is planned.", "2026 is when the upgrade is planned."),
    ("- A bullet the model was told not to use.", "A bullet the model was told not to use."),
    ("**1. Staking** secures the whole network.", "Staking secures the whole network."),
])
def test_a_paragraph_keeps_the_figure_it_opens_with(raw, expected):
    """AISNAP-3: a bare lstrip of digits stored "saw the first block", "% attacks …"."""
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    assert svc._parse_ai_snapshots(f"===CATEGORY===Risks\n{raw}")[0].paragraphs == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["MAX_TOKENS", "SAFETY", "RECITATION", "OTHER"])
async def test_a_cut_answer_with_all_four_headings_is_never_stored(monkeypatch, caplog, finish):
    """AISNAP-4 / F4: four headings parse even when the last paragraph stops mid-sentence, and the
    row is stored."""
    caplog.set_level(logging.WARNING, logger=crypto.logger.name)
    svc, gem, saved = _crypto(monkeypatch, {"text": _four(), "finish_reason": finish})
    args = dict(symbol="BTC", crypto_name="Bitcoin", profile_meta=crypto._CRYPTO_PROFILES["BTC"])
    shown = await svc._build_snapshots(**args)
    await _drain(crypto)
    assert saved == [] and len(gem.calls) == 1
    assert crypto._cache_get("crypto_snapshots_BTC") == shown, "the defaults stand"
    assert any("BTC" in r.getMessage() and finish in r.getMessage() for r in caplog.records)

    # The defaults expire after five minutes; the next view must not buy the same cut answer.
    crypto._cache.clear()
    await svc._build_snapshots(**args)
    await _drain(crypto)
    assert len(gem.calls) == 1
    crypto._ai_bad_answer_until["BTC"] = 0.0          # …until the hold is over
    crypto._cache.clear()
    await svc._build_snapshots(**args)
    await _drain(crypto)
    assert len(gem.calls) == 2


@pytest.mark.asyncio
async def test_an_outage_does_not_hold_the_coin(monkeypatch):
    svc, gem, saved = _crypto(monkeypatch, RuntimeError("down"), _four())
    args = dict(symbol="BTC", crypto_name="Bitcoin", profile_meta=crypto._CRYPTO_PROFILES["BTC"])
    for _ in range(2):
        crypto._cache.clear()
        await svc._build_snapshots(**args)
        await _drain(crypto)
    assert len(gem.calls) == 2 and len(saved) == 1


@pytest.mark.asyncio
async def test_the_permanent_text_is_dated_in_the_prompt_and_on_the_card(monkeypatch):
    """AISNAP-2: stored for good, "upcoming" upgrades were read long after they happened."""
    svc, gem, saved = _crypto(monkeypatch, _four())
    await svc._build_snapshots(
        symbol="ETH", crypto_name="Ethereum", profile_meta=crypto._CRYPTO_PROFILES["ETH"])
    await _drain(crypto)
    now = datetime.now(crypto.ET)
    prompt = gem.calls[0]["prompt"]
    assert f"Today's date: {now:%B} {now.day}, {now.year}." in prompt
    assert "before today is not upcoming" in prompt
    by_name = {s.category: s.paragraphs for s in saved[0][1]}
    assert by_name["Next Big Moves"][-1].startswith(f"Written in {now:%B %Y}.")
    assert all("Written in" not in p for n, ps in by_name.items() if n != "Next Big Moves" for p in ps)


_MEME_TOKEN = {
    "name": "Pepe", "asset_platform_id": "ethereum", "categories": ["Meme"],
    "description": {"en": ""}, "genesis_date": None, "market_data": {"max_supply": None},
}


@pytest.mark.parametrize("platform,expected", [
    ("ethereum", "Ethereum"), ("binance-smart-chain", "BNB Smart Chain"), ("solana", "Solana"),
    ("some-new-chain", "Some New Chain"), (None, "Pepe"), ("", "Unknown"), (7, "Unknown"),
])
def test_a_token_lives_on_its_platforms_chain(platform, expected):
    """AISNAP-7: an ERC-20 token was described as running on a blockchain of its own name."""
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    profile = svc._build_profile_from_coingecko("PEPE", {**_MEME_TOKEN, "asset_platform_id": platform})
    assert profile["blockchain"] == expected


def test_an_absent_platform_field_is_unknown_and_null_blocks_do_not_crash():
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    profile = svc._build_profile_from_coingecko(
        "X", {"name": None, "description": None, "links": None, "market_data": None,
              "categories": None})
    assert profile["blockchain"] == "Unknown" and profile["name"] == "X"


def test_the_defaults_state_only_known_facts():
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    text = lambda s, n, p: " ".join(  # noqa: E731
        x for snap in svc._default_snapshots(s, n, p) for x in snap.paragraphs)

    pepe = text("PEPE", "Pepe", svc._build_profile_from_coingecko("PEPE", _MEME_TOKEN))
    assert "Pepe runs on Ethereum." in pepe
    for claim in ("Unknown", "most recognized", "stak", "no hard cap", "Launched"):
        assert claim not in pepe, claim
    assert "Supply details for Pepe aren't available right now." in pepe

    btc = text("BTC", "Bitcoin", crypto._CRYPTO_PROFILES["BTC"])
    assert "21,000,000 BTC" in btc and "stake" not in btc, "Bitcoin is proof of work"
    eth = text("ETH", "Ethereum", crypto._CRYPTO_PROFILES["ETH"])
    assert "no hard cap" in eth and "holders can stake ETH" in eth
    uni = text("UNI", "Uniswap", crypto._CRYPTO_PROFILES["UNI"])
    assert "stake UNI" not in uni, "an ERC-20 token does not secure Ethereum"


def test_an_uncapped_supply_needs_the_sources_own_word():
    svc = crypto.CryptoService.__new__(crypto.CryptoService)
    for md, expected in (({"max_supply": None, "max_supply_infinite": True}, "no hard cap"),
                         ({"max_supply": None, "max_supply_infinite": False}, None),
                         ({"max_supply": None}, None), ({}, None),
                         ({"max_supply": 1_000_000.0}, "1,000,000 X"),
                         ({"max_supply": 0}, None), ({"max_supply": float("nan")}, None)):
        profile = svc._build_profile_from_coingecko("X", {"name": "X coin", "market_data": md})
        assert crypto._max_supply_text(profile, "X") == expected, md


@pytest.mark.asyncio
async def test_unknown_facts_are_left_out_of_the_prompt(monkeypatch):
    svc, gem, _ = _crypto(monkeypatch, _four())
    profile = svc._build_profile_from_coingecko("PEPE", _MEME_TOKEN)
    await svc._generate_ai_snapshots(
        symbol="PEPE", crypto_name="Pepe", profile_meta=profile, cache_key="k")
    prompt = gem.calls[0]["prompt"]
    assert "- Blockchain: Ethereum" in prompt
    for line in ("Consensus mechanism:", "Launch date:", "Max supply:", "Unknown", "None"):
        assert line not in prompt, line


@pytest.mark.parametrize("coin_data,known", [
    ({}, False), (None, False), ({"name": ""}, False), ({"name": "Zed"}, False),
    ({"name": "Zed", "categories": [], "description": {"en": " "}, "asset_platform_id": None}, False),
    ({"name": "Zed", "categories": ["Meme"]}, True),
    ({"name": "Zed", "description": {"en": "A payments coin."}}, True),
    ({"name": "Zed", "asset_platform_id": "solana"}, True),
    ({"categories": ["Meme"]}, False),
])
def test_identity_needs_a_name_and_one_fact(coin_data, known):
    assert crypto._has_identity("ZED", coin_data) is known


@pytest.mark.asyncio
async def test_an_unidentified_coin_never_buys_permanent_text(monkeypatch, caplog):
    """AISNAP-8: a failed coin lookup sent the bare ticker, and the guess was stored for good."""
    caplog.set_level(logging.WARNING, logger=crypto.logger.name)
    svc, gem, saved = _crypto(monkeypatch, _four())
    args = dict(symbol="ZED", crypto_name="ZED",
                profile_meta=svc._build_profile_from_coingecko("ZED", {}))
    shown = await svc._build_snapshots(**args, identified=False)
    await _drain(crypto)
    assert [s.category for s in shown] == list(_SECTIONS) and all(s.paragraphs for s in shown)
    assert gem.calls == [] and saved == []
    assert any("ZED" in r.getMessage() for r in caplog.records)
    # Nothing pinned: the next view after the lookup recovers writes the real text.
    await svc._build_snapshots(**args, identified=True)
    await _drain(crypto)
    assert len(gem.calls) == 1 and len(saved) == 1


def test_the_detail_build_passes_the_identity_flag():
    import inspect
    src = re.sub(r"#.*", "", inspect.getsource(crypto.CryptoService))
    call = src[src.index("self._build_snapshots("):]
    assert "identified=_has_curated_profile or _has_identity(symbol, coin_data)" in call[:400]


# ══ ETF ═════════════════════════════════════════════════════════════════════════════════════

def _tags(name, index_tracked="—", asset_class="Equity"):
    return etf._strategy_tags(name=name, asset_class=asset_class, index_tracked=index_tracked)


@pytest.mark.parametrize("name,tracked,asset_class,expected", [
    # AISNAP-6: 1,381 holdings said "Large Cap, Blend"; ARKK's "Active (No Index)" said "Passive".
    ("Vanguard Small-Cap ETF", "CRSP US Small Cap", "Equity", ["Passive", "Index", "Small Cap"]),
    ("iShares Core S&P Small-Cap ETF", "S&P SmallCap 600", "Equity", ["Passive", "Index", "Small Cap"]),
    ("SPDR S&P 500 ETF Trust", "S&P 500", "Equity", ["Passive", "Index", "Large Cap"]),
    ("ARK Innovation ETF", "Active (No Index)", "Equity", ["Active"]),
    ("Some Equity ETF", "—", "Equity", []),
    ("Some Equity ETF", None, None, []),
    ("Vanguard Total Stock Market ETF", "CRSP US Total Market", "Equity", ["Passive", "Index"]),
    ("iShares iBoxx High Yield Corporate Bond ETF", "—", "Fixed Income", ["Bond"]),
    ("Global X Robotics & AI ETF", "—", "Equity", []),
    ("iShares Global Clean Energy ETF", "—", "Equity", ["International"]),
    ("Vanguard FTSE Emerging Markets ETF", "—", "Equity", ["International"]),
    ("Vanguard Dividend Appreciation ETF", "S&P US Dividend Growers", "Equity",
     ["Passive", "Index", "Dividend"]),
    ("Vanguard Small-Cap Value ETF", "—", "Equity", ["Small Cap", "Value"]),
    ("Schwab Small/Mid Cap Equity ETF Small Cap Mid Cap", "—", "Equity", []),
    ("SPDR Gold Shares", "Gold Spot Price", "Commodity", ["Passive", "Thematic"]),
])
def test_the_tags_state_only_what_the_names_say(name, tracked, asset_class, expected):
    assert _tags(name, tracked, asset_class) == expected


def _etf(monkeypatch, *answers, tier2=None):
    svc = etf.ETFService.__new__(etf.ETFService)
    gem = _Gemini(*answers)
    puts: list = []
    svc._tier2_get = lambda symbol, category: tier2
    svc._tier2_put = lambda symbol, category, payload: puts.append(payload)
    monkeypatch.setattr(etf, "get_gemini_client", lambda: gem)
    return svc, gem, puts


_ETF_ARGS = dict(symbol="ARKK", name="ARK Innovation ETF", description="", asset_class="Equity",
                 index_tracked="Active (No Index)", holdings_count=0, top_holdings=[], top_sectors=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [119, 121, 140])
async def test_a_hook_is_kept_whole_on_both_tiers(monkeypatch, length):
    """AISNAP-5: 121-140 characters were accepted, then cut at 120 mid-word and persisted."""
    hook = ("Owns young companies building the next wave of technology " * 4)[:length - 1].rstrip()
    hook = hook + "x" * (length - 1 - len(hook)) + "."
    svc, _, puts = _etf(monkeypatch, hook)
    await svc._build_strategy(**_ETF_ARGS)
    await _drain(etf)
    assert puts == [{"hook": hook}] and etf._cache_get("etf_hook_ARKK") == hook

    etf._cache.clear()
    svc, gem, _ = _etf(monkeypatch, "unused", tier2={"hook": hook})
    assert (await svc._build_strategy(**_ETF_ARGS)).hook == hook
    assert gem.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    {"text": "Owns young companies building the", "finish_reason": "MAX_TOKENS"}, "x" * 141, ""])
async def test_an_unusable_hook_is_not_stored(monkeypatch, answer):
    svc, gem, puts = _etf(monkeypatch, answer)
    strategy = await svc._build_strategy(**_ETF_ARGS)
    await _drain(etf)
    assert puts == [] and len(gem.calls) == 1
    assert strategy.hook == "An actively managed equity fund."
    assert etf._cache_get("etf_hook_ARKK") == strategy.hook


@pytest.mark.asyncio
@pytest.mark.parametrize("tracked,line", [
    ("Active (No Index)", "Index Tracked: none (actively managed)"),
    ("—", "Index Tracked: Unknown"), ("S&P 500", "Index Tracked: S&P 500")])
async def test_the_hook_prompt_never_states_an_unknown_as_a_fact(monkeypatch, tracked, line):
    svc, gem, _ = _etf(monkeypatch, "A hook.")
    await svc._build_strategy(**{**_ETF_ARGS, "index_tracked": tracked})
    await _drain(etf)
    prompt = gem.calls[0]["prompt"]
    assert line in prompt and "Holdings: Unknown" in prompt and "Holdings: 0" not in prompt


@pytest.mark.parametrize("kwargs,expected", [
    (dict(asset_class="Equity", index_tracked="Active (No Index)", holdings_count=35),
     "An actively managed equity fund, with 35 holdings."),
    (dict(asset_class="Equity", index_tracked="—", holdings_count=0), "An equity fund."),
    (dict(asset_class="", index_tracked="", holdings_count=0), "A fund."),
    (dict(asset_class="Equity", index_tracked="S&P 500", holdings_count=0), "Tracks the S&P 500."),
])
def test_the_fallback_hook_claims_nothing_unknown(kwargs, expected):
    assert etf.ETFService.__new__(etf.ETFService)._build_hook_fallback(**kwargs) == expected


def test_the_strategy_is_built_from_the_funds_name_not_the_issuers():
    """AISNAP-11: "SPDR" / "Vanguard" reached the tags and the prompt as the fund's name."""
    import inspect
    src = re.sub(r"#.*", "", inspect.getsource(etf.ETFService))
    call = src[src.index("self._build_strategy("):]
    call = call[:call.index("holdings_count=")]
    assert 'name=(etf_info.get("name") or profile.get("companyName") or etf_company)' in call


@pytest.mark.asyncio
async def test_two_treasury_lots_of_one_name_are_two_holdings():
    """CFT-3: lots with no ticker and one name collapsed into one, so the top ten was wrong."""
    def lot(cusip, weight, name="United States Treasury Bond", asset=""):
        return {"asset": asset, "name": name, "securityCusip": cusip, "weightPercentage": weight}

    svc = etf.ETFService.__new__(etf.ETFService)
    rows = [lot("912810TA6", 5.0), lot("912810TB4", 4.0), lot("912810TB4", 4.0),
            lot(None, 3.0), lot(None, 2.0), lot("X1", 1.5, "Apple Inc", "AAPL"),
            lot("X2", 1.5, "Apple Inc", "AAPL")]

    async def _fund(symbol):
        return {"profile": {}, "etf_info": {"name": "T", "assetClass": "Fixed Income"},
                "holders": rows, "sector_weights": [], "dividends": []}

    svc._get_fundamentals = _fund
    facts = json.loads(json.dumps(await svc.get_fund_facts("TLT"), default=str))
    weights = sorted(
        (float(re.sub(r"[^\d.]", "", str(v)))
         for h in facts["top_holdings"] for k, v in h.items() if "weight" in k), reverse=True)
    assert weights == [5.0, 4.0, 3.0, 2.0, 1.5]


# ══ Index ═══════════════════════════════════════════════════════════════════════════════════

def _sectors(up, down):
    return [SectorPerformanceEntryResponse(sector=f"Up{i}", change_percent=1.0 + i) for i in range(up)] + [
        SectorPerformanceEntryResponse(sector=f"Down{i}", change_percent=-1.0 - i) for i in range(down)]


_READINGS = {
    "interest_rates": "The effective federal funds rate averaged 3.63% in November 2026.",
    "inflation": "Consumer prices (CPI) were 2.7% higher than a year earlier in November 2026.",
}


def _index(monkeypatch, *answers, readings=None, macro=None):
    svc = index.IndexService.__new__(index.IndexService)
    gem = _Gemini(*answers)
    store = SimpleNamespace(macro=macro, puts=[], macro_puts=[])
    svc._tier2_get = lambda symbol, category: pytest.fail("no story is read from tier 2")
    svc._tier2_put = lambda symbol, category, payload: store.puts.append((symbol, category, payload))
    svc._check_macro_cache = lambda symbol: store.macro
    svc._upsert_macro_cache = lambda symbol, story, items: store.macro_puts.append((symbol, story, items))
    monkeypatch.setattr(index, "get_gemini_client", lambda: gem)

    async def _read():
        return dict(readings or {})

    monkeypatch.setattr(index, "_read_macro_readings", _read)
    return svc, gem, store


async def _stories(svc, sectors, symbol="^GSPC"):
    return await svc._generate_ai_stories(symbol=symbol, index_name="any", sectors=sectors)


# ── the macro card (AISNAP-1) ──

def _macro_answer(**over):
    rows = [{"id": "interest_rates", "signal": "neutral"}, {"id": "inflation", "signal": "cautious"}]
    for row in rows:
        row.update(over.get(row["id"], {}))
    return json.dumps(rows)


@pytest.mark.asyncio
async def test_with_no_official_reading_the_card_says_so_and_buys_nothing(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger=index.logger.name)
    svc, gem, store = _index(monkeypatch, _macro_answer(), readings={})
    _, macro, indicators = await _stories(svc, [])
    await _drain(index)
    assert macro == index._NO_MACRO_STORY and indicators == []
    assert gem.calls == [] and store.macro_puts == []
    assert any("no official reading" in r.getMessage() for r in caplog.records)
    # Held for the short TTL, so a view a second later does not read FRED again.
    await _stories(svc, [])
    assert not index._background_tasks


@pytest.mark.asyncio
async def test_the_macro_card_is_the_readings_the_signals_and_a_counted_lead(monkeypatch):
    svc, gem, store = _index(monkeypatch, _macro_answer(), readings=_READINGS)
    await _stories(svc, [])
    await _drain(index)
    assert len(gem.calls) == 1
    for sentence in _READINGS.values():
        assert sentence in gem.calls[0]["prompt"]

    _, lead, items = await _stories(svc, [], symbol="^DJI")       # one story for every index
    assert len(gem.calls) == 1
    assert [(i.title, i.signal) for i in items] == [("Interest Rates", "neutral"), ("Inflation", "cautious")]
    assert items[0].description == (
        _READINGS["interest_rates"] + " " + index._MACRO_COMMENTS["interest_rates"]["neutral"])
    assert lead.startswith("The macro picture leans cautious: of 2 indicators, 0 positive, 1 neutral and 1 cautious.")
    assert [(p[0], p[1]) for p in store.macro_puts] == [(index._MACRO_ROW_KEY, lead)]


@pytest.mark.parametrize("comment", [
    # Each of these four passed a filter of banned words and stood beside an official figure.
    "Rates are at a two-decade high.", "Bond yields have come down a lot lately.",
    "Inflation has been increasing, so the Fed will not cut soon.", "Job losses are piling up.",
    "CPI at 2.4% is close to target.", "GDP growth helps.", "", None, 7, ["x"],
])
@pytest.mark.parametrize("signal", ["positive", "neutral", "cautious"])
def test_no_word_of_the_models_reaches_the_card(comment, signal):
    items = index._macro_indicators(
        _macro_answer(inflation={"comment": comment, "title": comment, "signal": signal}), _READINGS)
    assert (items[1].title, items[1].signal) == ("Inflation", signal)
    assert items[1].description == f"{_READINGS['inflation']} {index._MACRO_COMMENTS['inflation'][signal]}"


def test_every_group_and_signal_has_a_sentence_that_claims_no_fact():
    """The sentences are shown for weeks, whatever the next reading is."""
    assert set(index._MACRO_COMMENTS) == {g for g, _, _ in index._MACRO_GROUPS}
    for by_signal in index._MACRO_COMMENTS.values():
        assert set(by_signal) == {"positive", "neutral", "cautious"}
        for text in by_signal.values():
            assert text.endswith(".") and len(text) <= 100
            assert not re.search(
                r"[\d%]|\b(has|have been|is|are now|was|rose|fell|rising|falling|record|will|soon"
                r"|lately|today|fed|recession)\b", text, re.I), text


@pytest.mark.parametrize("text", [
    None, "", "not json", "[", "{}", "[]", "[1, null]", '[{"id": "inflation", "signal": "positive"}]',
    _macro_answer(inflation={"signal": "bullish"}), _macro_answer(inflation={"signal": None}),
    _macro_answer(inflation={"id": "gdp"}),
])
def test_an_answer_that_skips_or_misgrades_a_reading_is_unusable(text):
    assert index._macro_indicators(text, _READINGS) == []


def test_a_reading_the_model_invents_is_never_shown():
    rows = json.loads(_macro_answer()) + [{"id": "gdp", "signal": "positive"}]
    items = index._macro_indicators("```json\n" + json.dumps(rows) + "\n```", _READINGS)
    assert [i.title for i in items] == ["Interest Rates", "Inflation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    "no json", {"text": _macro_answer(), "finish_reason": "MAX_TOKENS"}])
async def test_an_unusable_macro_answer_is_held_an_hour_not_stored(monkeypatch, answer):
    ttls: list = []
    real = index._cache_set
    monkeypatch.setattr(index, "_cache_set", lambda k, v, ttl=300: (ttls.append((k, ttl)), real(k, v, ttl)))
    svc, gem, store = _index(monkeypatch, answer, readings=_READINGS)
    await _stories(svc, [])
    await _drain(index)
    assert store.macro_puts == [] and len(gem.calls) == 1
    assert ttls[-1] == (index._MACRO_OUTLOOK_KEY, 3600)
    _, lead, items = await _stories(svc, [])
    assert lead == index._NO_MACRO_STORY and items == []


@pytest.mark.parametrize("signals,phrase", [
    (["positive"] * 3 + ["cautious"], "leans positive"), (["cautious"] * 2 + ["neutral"], "leans cautious"),
    (["positive", "cautious"], "looks mixed"), (["neutral"] * 4, "looks neutral"),
])
def test_the_lead_is_counted_from_the_signals_under_it(signals, phrase):
    """The old template said "constructive" whatever the signals were."""
    items = [index.MacroForecastItemResponse(title="t", description="d", signal=s) for s in signals]
    assert phrase in index._macro_lead(items)


@pytest.mark.asyncio
async def test_the_readings_come_from_the_chat_tools_table_and_are_dated(monkeypatch):
    labels = {spec[0]: spec[1] for spec in chat_market_tools._MACRO_SERIES}
    for _, _, members in index._MACRO_GROUPS:
        assert set(members) <= set(labels), "a series the shared table no longer holds"
    rows = [
        {"label": labels["FEDFUNDS"], "value": 3.63, "unit": "%", "as_of": "2026-11-01", "period": "November 2026"},
        {"label": labels["T10Y2Y"], "value": -0.35, "unit": "pp", "as_of": "2026-12-17"},
        {"label": labels["CPIAUCSL"], "value": float("nan"), "unit": "%", "as_of": "2026-11-01"},
        {"label": labels["UNRATE"], "value": 4.4, "unit": "%", "as_of": None},
        {"label": "Something else", "value": 1, "unit": "%", "as_of": "2026-12-17"},
        {"value": 1}, None, "junk",
    ]

    async def _block():
        return {"readings": rows}

    monkeypatch.setattr(chat_market_tools, "_fetch_macro_block", _block)
    out = await index._read_macro_readings()
    assert out == {
        "interest_rates": "The effective federal funds rate averaged 3.63% in November 2026.",
        "treasury_yields": "The 10-year yield was 0.35 percentage points below the 2-year on "
                           "December 17, 2026 (an inverted curve).",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("block", [None, {}, {"available": False}, {"readings": None}, RuntimeError("x")])
async def test_an_unreadable_macro_block_is_no_readings(monkeypatch, block):
    async def _block():
        if isinstance(block, Exception):
            raise block
        return block

    monkeypatch.setattr(chat_market_tools, "_fetch_macro_block", _block)
    assert await index._read_macro_readings() == {}


@pytest.mark.parametrize("series,value,expected", [
    ("CPIAUCSL", -0.2, "0.2% lower than a year earlier"), ("CPIAUCSL", 0.0, "unchanged from a year earlier"),
    ("T10Y2Y", 0.0, "were equal"), ("T10Y2Y", 0.5, "0.50 percentage points above"),
    ("DGS10", 4.1, "4.10% on November 3, 2026"), ("UNRATE", 4.4, "4.4% in November 2026"),
])
def test_a_reading_is_worded_with_its_sign_and_date(series, value, expected):
    assert expected in index._macro_sentence(series, value, date(2026, 11, 3))


# ── the stored card while it is rebuilt ──

_STORED = ("Stored lead.", [index.MacroForecastItemResponse(
    title="Interest Rates", description=_READINGS["interest_rates"], signal="neutral")])


@pytest.mark.asyncio
async def test_an_expired_card_is_shown_while_the_new_one_is_written(monkeypatch):
    """The first viewer of each week used to read "not available" over dated readings we held."""
    svc, gem, store = _index(monkeypatch, _macro_answer(), readings=_READINGS, macro=(*_STORED, False))
    assert (await _stories(svc, []))[1:] == _STORED
    await _drain(index)
    assert len(gem.calls) == 1 and len(store.macro_puts) == 1
    _, lead, items = await _stories(svc, [])
    assert lead.startswith("The macro picture") and len(items) == 2


@pytest.mark.asyncio
async def test_a_fresh_card_starts_no_work(monkeypatch):
    svc, gem, _ = _index(monkeypatch, _macro_answer(), readings=_READINGS, macro=(*_STORED, True))
    assert (await _stories(svc, []))[1:] == _STORED
    assert not index._background_tasks and gem.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,readings,ttl", [
    ("no json", _READINGS, 3600),                       # an unusable answer is held an hour
    (_macro_answer(), {}, 300),                         # the official source is down
    (RuntimeError("down"), _READINGS, 300),             # the model is down
])
async def test_a_failed_rebuild_leaves_the_expired_card_up(monkeypatch, caplog, answer, readings, ttl):
    caplog.set_level(logging.WARNING, logger=index.logger.name)
    ttls: list = []
    real = index._cache_set
    monkeypatch.setattr(index, "_cache_set", lambda k, v, ttl=300: (ttls.append(ttl), real(k, v, ttl)))
    svc, _, store = _index(monkeypatch, answer, readings=readings, macro=(*_STORED, False))
    await _stories(svc, [])
    await _drain(index)
    assert (await _stories(svc, []))[1:] == _STORED and store.macro_puts == []
    assert ttls[-1] == ttl
    assert any("the stored card stands" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("missing,days,expected", [
    (0, 3, True), (0, 7.01, False), (0, 34, False), (0, 36, None),
    (1, 0.5, True), (1, 2, False), (1, 36, None),       # a partial card is asked for again next day
])
def test_a_stored_card_is_fresh_then_shown_while_rebuilt_then_gone(missing, days, expected):
    row = {"story_template": "lead", "cached_at":
           (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(),
           "indicators_json": [{"title": "t", "description": "d", "signal": "neutral"}]
           * (len(index._MACRO_GROUPS) - missing)}
    q = SimpleNamespace(execute=lambda: SimpleNamespace(data=[row]))
    for name in ("select", "eq", "limit"):
        setattr(q, name, lambda *a, **k: q)
    svc = index.IndexService.__new__(index.IndexService)
    svc.supabase = SimpleNamespace(table=lambda name: q)
    got = svc._check_macro_cache(index._MACRO_ROW_KEY)
    assert (got and got[2]) is expected


def test_the_stored_card_has_its_own_versioned_row():
    """Rows under the index symbols hold the old undated claims, and "US_MARKET" may hold a card
    with sentences the model wrote."""
    assert index._MACRO_ROW_KEY not in {"US_MARKET", *index._INDEX_PROFILES}


# ── the sector sentence (AISNAP-9, AISNAP-10) ──

@pytest.mark.asyncio
async def test_no_sector_data_is_said_plainly_with_no_tokens(monkeypatch):
    svc, gem, store = _index(monkeypatch, _macro_answer())
    sector, _, _ = await _stories(svc, [])
    await _drain(index)
    assert sector == index._NO_SECTORS_STORY and "{" not in sector
    assert gem.calls == [] and store.puts == []


@pytest.mark.asyncio
async def test_the_sector_sentence_is_codes_own_and_follows_the_live_sectors(monkeypatch):
    """No model wording: it is shown no value, so "a broad rally" beside 1 of 11 up was a guess,
    stored for twelve hours."""
    svc, gem, store = _index(
        monkeypatch, "Most sectors finished higher, with {TOP_SECTOR} leading and {ADVANCING_COUNT} up.")
    for up, down, verdict in ((9, 2, "solid"), (1, 10, "narrow"), (7, 4, "narrow"), (0, 11, "narrow")):
        story, _, _ = await _stories(svc, _sectors(up, down))
        assert story == (
            "{TOP_SECTOR} led the way at {TOP_SECTOR_CHANGE}, while {BOTTOM_SECTOR} lagged at "
            "{BOTTOM_SECTOR_CHANGE}. {ADVANCING_COUNT} of 11 sectors finished in the green and "
            f"{{DECLINING_COUNT}} declined — breadth is {verdict}.")
        await _drain(index)
        index._cache.clear()
    assert gem.calls == [] and store.puts == []


# ══ The Saturday summary: a withdrawal during the run ═══════════════════════════════════════

@pytest.fixture
def digest(monkeypatch):
    for name, value in (("PORTFOLIO_DIGEST_ENABLED", True), ("PORTFOLIO_DIGEST_SCHEDULE_ENABLED", True),
                        ("PORTFOLIO_DIGEST_MIN_CONSENT_VERSION", 5),
                        ("PORTFOLIO_AI_MIN_CONSENT_VERSION", 4),
                        ("PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY", 1),
                        ("PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS", 500)):
        monkeypatch.setattr(settings, name, value)
    state = SimpleNamespace(
        records=[{"user_id": "u1", "consent_version": 5}], tiers={"u1": "pro"}, fail=False, built=[],
        after_first=lambda: None)

    async def records():
        return list(state.records)

    async def one(user_id):
        if state.fail:
            raise RuntimeError("record down")
        return [r for r in state.records if r["user_id"] == user_id]

    async def tiers(ids):
        return dict(state.tiers)

    async def portfolios(ids):
        return [{"id": f"p{i}", "user_id": "u1", "sort_order": i} for i in (1, 2, 3)]

    async def build(user_id, portfolio_id, *, tried_since):
        state.built.append(portfolio_id)
        if len(state.built) == 1:
            state.after_first()
        return SimpleNamespace(status="ready")

    for name, fn in (("_read_records", records), ("_read_one_record", one), ("_read_tiers", tiers),
                     ("_read_portfolios", portfolios)):
        monkeypatch.setattr(job, name, fn)
    state.run = lambda: job.run_scheduled_digests(
        datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc), service=SimpleNamespace(build_scheduled=build))
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["deleted", "older_consent", "plan_lapsed"])
async def test_a_withdrawal_during_the_run_stops_the_rest(digest, caplog, change):
    caplog.set_level(logging.ERROR, logger=job.__name__)
    digest.after_first = {
        "deleted": lambda: digest.records.clear(),
        "older_consent": lambda: digest.records.__setitem__(0, {"user_id": "u1", "consent_version": 4}),
        "plan_lapsed": lambda: digest.tiers.__setitem__("u1", "free"),
    }[change]
    out = await digest.run()
    assert len(digest.built) == 1, "a summary was written after the permission ended"
    assert out["counts"][job.OPTED_OUT] == 2
    assert out["ok"] is True and not caplog.records, "an opt-out is not a failure and is not retried"


@pytest.mark.asyncio
async def test_a_failed_opt_in_read_builds_nothing_and_is_retried(digest):
    digest.fail = True
    out = await digest.run()
    assert digest.built == [] and out["ok"] is False


# ══ START-2: a question that made no sense on the Bitcoin screen ════════════════════════════

def test_an_unreseeded_row_is_served_with_the_new_wording(monkeypatch):
    rows = [{"text": t, "scope": "crypto"} for t in (
        "How does {symbol} differ from Bitcoin?", " how does {SYMBOL}  differ from bitcoin? ",
        "What makes {symbol} different from other coins?", "What is {symbol} used for?")]
    query = SimpleNamespace(execute=lambda: SimpleNamespace(data=rows))
    for name in ("select", "eq", "limit"):
        setattr(query, name, lambda *a, **k: query)
    monkeypatch.setattr(chat_starters_service, "get_supabase",
                        lambda: SimpleNamespace(table=lambda name: query))
    pools = chat_starters_service.ChatStartersService.__new__(
        chat_starters_service.ChatStartersService)._read_pool_rows()
    assert sorted(pools["crypto"]) == [
        "What is {symbol} used for?", "What makes {symbol} different from other coins?"]


def test_no_shipped_catalogue_compares_a_coin_with_bitcoin():
    for path in ("backend/data/chat_starters.json",
                 "frontend/ios/ios/Resources/ChatStarters/chat_starters.json"):
        text = (REPO / path).read_text()
        assert "What makes {symbol} different from other coins?" in text
        assert "differ from bitcoin" not in text.lower(), path


# ══ iOS: the cards with nothing to count ════════════════════════════════════════════════════

def _swift(path, declaration):
    """One declaration's body, comments stripped, brace-bounded."""
    src = re.sub(r"//[^\n]*", "", (REPO / "frontend/ios/ios/Views/Organisms" / path).read_text())
    start = src.index(declaration)
    depth = 0
    for i in range(src.index("{", start), len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return " ".join(src[start:i].split())
    raise AssertionError(declaration)


def test_ios_hides_the_count_badges_when_there_is_nothing_to_count():
    macro = _swift("IndexDetailSnapshotsSection.swift", "struct MacroForecastSnapshotCard")
    assert re.search(r"if count > 0 \{ Text\(count == 1 \? \"1 indicator\"", macro)
    assert '.indicators.count) indicators")' not in macro
    sector = _swift("IndexDetailSnapshotsSection.swift", "struct SectorPerformanceSnapshotCard")
    assert re.search(r"if !sectorPerformance\.sectors\.isEmpty \{ HStack\([^)]*\) \{ Text\(\"\\\(sectorPerformance\.advancingSectors\) up", sector)
    tags = _swift("ETFDetailSnapshotsSection.swift", "struct ETFStrategyCard")
    assert re.search(r"if !strategy\.tags\.isEmpty \{ HStack\([^)]*\) \{ ForEach\(strategy\.tags", tags)


def test_ios_describes_the_macro_card_as_what_it_is():
    sheet = _swift("IndexDetailSnapshotsSection.swift", "struct IndexSnapshotsInfoSheet")
    assert "Official US readings" in sheet
    assert "GDP" not in sheet and "geopolitical" not in sheet
