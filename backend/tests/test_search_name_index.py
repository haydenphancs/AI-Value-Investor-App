"""Search finds a company by the name people type, the bigger one first.

Found on 2026-12-27 (whole-app check): "coca cola", "mcdonalds", "jp morgan", "facebook", "tsmc"
and "johnson and johnson" answered NOTHING, "google" one obscure fund, "gold" only Gold.com,
"nasdaq" ten funds without QQQ, "bitcoin" ten funds without the coin, "micr" MicroAlgo before
Microsoft. `app/services/search_name_index.py` says how that is closed without an extra FMP call.

The company list is `tests/data/search_name_universe.txt`; FMP is a fake that answers what a test
gives it. In the expectations a coin is marked "*" and a fund "~".
"""

from __future__ import annotations

import logging
import math
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

import app.api.v1.endpoints.stocks as stocks_ep
from app.integrations.fmp import FMPClient
from app.services.crypto_names import CRYPTO_NAMES
from app.schemas.stock import StockSearchResult
from app.services import price_service, stock_search_service
from app.services import search_name_index as names

_FULL_EXCHANGE = {
    "NASDAQ": "NASDAQ Global Select", "NYSE": "New York Stock Exchange",
    "AMEX": "New York Stock Exchange Arca",
}


def _universe() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    path = Path(__file__).parent / "data" / "search_name_universe.txt"
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        symbol, name, exchange, size, kind, volume, *industry = line.split("|")
        assert symbol not in out, f"{symbol} twice in {path.name}"
        out[symbol] = {
            "symbol": symbol, "companyName": name, "marketCap": float(size) * 1e9,
            "price": 1.0, "volume": 1, "avgVolume": float(volume) * 1e6,
            "exchange": _FULL_EXCHANGE[exchange], "exchangeShortName": exchange,
            "isEtf": kind == "etf", "isFund": False, "isActivelyTrading": True,
            "industry": industry[0] if industry else None,
        }
    return out


UNIVERSE = _universe()


class _FMP:
    """The provider: `search_stocks` answers ``rows``, whatever is asked."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.asked: List[str] = []

    async def search_stocks(self, query, limit=10, counts_as_symbol_match=None):
        self.asked.append(query)
        return list(self.rows)


def _fmp_row(symbol: str, name: str, exchange: str = "NASDAQ") -> Dict[str, Any]:
    return {"symbol": symbol, "name": name, "currency": "USD", "exchange": exchange,
            "exchangeFullName": _FULL_EXCHANGE.get(exchange, exchange)}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """No index, no list and no log memory from another test; the directory knows the fixture."""
    monkeypatch.setattr(names, "_index", None)
    monkeypatch.setattr(names, "_lost_names", frozenset())
    monkeypatch.setattr(names, "_logged_at", {})
    monkeypatch.setattr(price_service, "_cache", {})
    monkeypatch.setattr(
        stock_search_service, "get_active_listings",
        lambda: {s: r["companyName"] for s, r in UNIVERSE.items()},
    )


@pytest.fixture
def listed(monkeypatch):
    """The company list is in memory, as Home's sweep keeps it."""
    price_service._cache[price_service._UNIVERSE_KEY] = (time.time(), UNIVERSE)


def _shown(rows: List[StockSearchResult]) -> str:
    mark = {"crypto": "*", "etf": "~", "fund": "~"}
    return " ".join(r.symbol + mark.get(r.type, "") for r in rows)


async def _search(monkeypatch, query: str, rows=(), limit: int = 10) -> str:
    fmp = _FMP(rows)
    monkeypatch.setattr(stocks_ep, "get_fmp_client", lambda: fmp)
    out = await stocks_ep.search_stocks(q=query, limit=limit)
    assert len(out) <= limit
    assert len({(r.symbol, r.type) for r in out}) == len(out), "iOS builds its row id from the pair"
    assert fmp.asked == ([query] if query.strip() else []), "one provider search per text, never more"
    return _shown(out)


# ── What people type ──────────────────────────────────────────────────────────

# Every line is one search on the phone: what must stand at the TOP, in this order.
TOP = """
coca cola             | KO CCEP KOF COKE
Coca-Cola             | KO
the coca-cola company | KO
coke                  | COKE KO
mcdonalds             | MCD
McDonald’s            | MCD
jp morgan             | JPM
jpmorgan              | JPM
chase                 | JPM
facebook              | META
instagram             | META
tsmc                  | TSM
johnson and johnson   | JNJ
johnson & johnson     | JNJ
j&j                   | JNJ
exxon mobil           | XOM
exxonmobil            | XOM
google                | GOOGL GOOG
goog                  | GOOG GOOGL
youtube               | GOOGL GOOG
at&t                  | T
att                   | T
p&g                   | PG
procter and gamble    | PG
proctor & gamble      | PG
disney                | DIS
the walt disney       | DIS
home depot            | HD
wal mart              | WMT
t mobile              | TMUS
jb hunt               | JBHT
t rowe                | TROW
estee lauder          | EL
itau                  | ITUB
o reilly              | ORLY
kohls                 | KSS
a o smith             | AOS
3m                    | MMM
m&t bank              | MTB
us bank               | USB
bank of america       | BAC
bofa                  | BAC
raytheon              | RTX
john deere            | DE
square                | XYZ
microstrategy         | MSTR
spacex                | SPCX
starlink              | SPCX
snapchat              | SNAP
united healthcare     | UNH
tj maxx               | TJX
booking.com           | BKNG
general electric      | GE GEV GEHC
hewlett packard       | HPQ HPE
hp                    | HP HPQ HPE
kfc                   | YUM
burger king           | QSR
venmo                 | PYPL
instacart             | CART
gold                  | GOLD GLD~ IAU~ GS
gold etf              | GLD~ IAU~
silver                | SLV~ PAAS
oil                   | USO~ IMO
s&p 500               | VOO~ IVV~ SPY~
sp500                 | VOO~ IVV~ SPY~
s&p 500 index         | VOO~ IVV~ SPY~
s&p 500 index fund    | VOO~ IVV~ SPY~
nasdaq index          | QQQ~ QQQM~ ONEQ~
dow jones index       | DIA~
russell 2000 index    | IWM~
spy                   | SPY~ SPYM~ SPYG~ SPYV~ SPYX~
spdr                  | SPY~ GLD~ SPYM~
treasury              | TLT~ VGIT~ GOVT~ SHY~
google class c        | GOOGL GOOG
berkshire hathaway class b | BRK-B BRK-A
tesla motors          | TSLA
apple computer        | AAPL
meta facebook         | META
google alphabet       | GOOGL GOOG
S and P 500           | VOO~ IVV~ SPY~
sp5                   | VOO~ IVV~ SPY~
s p 500               | VOO~ IVV~ SPY~
sp500 growth          | SPYG~ VOOG~
SP 500 Value          | SPYV~ VOOV~
sp500 equal weight    | RSP~
sp500 index fund      | VOO~ IVV~ SPY~
nasdaq                | NDAQ QQQ~ QQQM~
nasdaq 100 etf        | QQQ~ QQQM~
dow                   | DOW DIA~
dow jones             | DIA~
russell 2000          | IWM~
schwab                | SCHW SCHD~ SCHX~
schwab dividend etf   | SCHD~
apple                 | AAPL APLE
apple stock           | AAPL
aapl stock            | AAPL
tesla share price     | TSLA
micr                  | MSFT MU AMD
micro                 | MSFT MU AMD
mi                    | MSFT MU
motors                | GM
mobile                | TMUS MBLY
total                 | VTI~
block                 | XYZ HRB
sea                   | SE STX SEE
sand                  | SAND* SAND SNDK
northern              | NTRS
star                  | SBUX STWD SPCX
starl                 | SPCX
brk                   | BRK-B BRK-A
brk.b                 | BRK-B
brkb                  | BRK-B
BRK-A                 | BRK-A BRK-B
berkshire             | BRK-B BRK-A
fox                   | FOX FOXA
t                     | T TSM TSLA
t stock               | T TSM TSLA
$t                    | T TSM TSLA
ho                    | HD
ua                    | UA UAA UAL
nasda                 | QQQ~ QQQM~ NDAQ
et                    | ET ETH* ETN
bitcoin               | BTC* IBIT~ FBTC~ GBTC~ BTC~
bitcoin price         | BTC* IBIT~
bitcoin etf           | IBIT~ FBTC~ GBTC~ BTC~
bit                   | BTC* IBIT~
btc                   | BTC* BTC~
ether                 | ETH* ETHA~
ripple                | XRP*
binance               | BNB*
doge coin             | DOGE*
stellar               | XLM* STEL
bitcoins              | BTC*
btc price             | BTC* BTC~
BTC-USD               | BTC*
btcusd                | BTC*
BTC/USDT              | BTC*
btcusdt               | BTC*
$btc                  | BTC* BTC~
bitcoin crypto        | BTC*
solana coin           | SOL*
xrp coin              | XRP*
ethereums             | ETH*
op price              | OP*
cake price            | CAKE*
cake stock            | CAKE
verizon wireless      | VZ
starbucks coffee      | SBUX
shell oil             | SHEL
target stores         | TGT
walmart stores        | WMT
cvs pharmacy          | CVS
ford cars             | F
t mobile phone        | TMUS
facebook app          | META
warner brothers       | SKYD
warner bros           | SKYD
warner bros stock     | SKYD
warner bros movies    | SKYD
Warner Bros. Discovery, Inc. | SKYD
paramount             | SKYD PZG
paramount+            | SKYD PZG
paramount plus        | SKYD
paramount skydance    | SKYD
paramount gold        | PZG
warner music          | WMG
under armor           | UAA UA
pepsi cola            | PEP
proctor gamble        | PG
hr block              | HRB
ups store             | UPS
disney plus           | DIS
disney world          | DIS
prudential insurance  | PRU
chase credit card     | JPM
gm cars               | GM
vans                  | VFC
gaps                  | GAP
bank of america card  | BAC
chipotle restaurant   | CMG
exxon gas             | XOM
hp computers          | HPQ
google phone          | GOOGL GOOG
progressive insurance | PGR
target card           | TGT
amazon store          | AMZN
amazon music          | AMZN
shell oil company     | SHEL
starbucks coffee stock | SBUX
the home depot store  | HD
citi card             | C
citi credit card      | C
citi credit card stock | C
citi app              | C
citi clothing         | CTRN
citizens bank app     | CFG
citizens insurance    | CIA
amazon tv             | AMZN
hp laptop             | HPQ
dell laptop           | DELL
starbucks's stock     | SBUX
cvs's stock           | CVS
kfc's stock           | YUM
at&t’s stock          | T
p&g's stock           | PG
gm's stock            | GM
3m’s stock            | MMM
wells fargo bank's stock | WFC
kfcs                  | YUM
atts                  | T
p&gs                  | PG
p&gs stock            | PG
m&ts                  | MTB
h&rs                  | HRB
eli lillys and company | LLY
jpmorgans & co        | JPM
deeres & co           | DE
krogers stock and price | KR
bank of americas & co | BAC
""".strip().splitlines()


@pytest.mark.asyncio
@pytest.mark.parametrize("line", TOP, ids=lambda line: line.split("|")[0].strip())
async def test_the_name_people_type_is_on_top(monkeypatch, listed, line):
    query, expected = (part.strip() for part in line.split("|"))
    shown = await _search(monkeypatch, query)
    want = expected.split()
    assert shown.split()[:len(want)] == want, shown


@pytest.mark.asyncio
@pytest.mark.parametrize("query,expected", [
    # Nothing found with every word, so without the ones a name does not have.
    ("chase bank", "JPM"), ("wells fargo bank", "WFC"), ("google inc", "GOOGL GOOG"),
    ("facebook.com", "META"), ("apple company", "AAPL APLE"), ("alphabet class a", "GOOGL GOOG"),
    ("krogers", "KR"), ("smuckers", "SJM"), ("ford motors", "F"),
    # ONLY when nothing was found: "bank of america" is not every name with an America in it.
    ("bank of america", "BAC"),
    # The start of a WORD, never the middle of one.
    ("isney", ""), ("oca cola", ""), ("tesl", "TSLA"),
    # Words every name has begin no search: "company" is not every company.
    ("company", ""), ("trust", ""), ("etf", ""),
    ("s&p", "VOO~ IVV~ SPY~ SPGI IJH~ SPYM~ RSP~ SPYG~ SPYV~ VOOG~"),
    # "index" and a share class are left out of the text only beside a name.
    ("index", "ONEQ~ FDN~ QTEC~"), ("class", "ETC*"), ("class a", ""),  # Ethereum Classic
    ("google class", "GOOGL GOOG"), ("google c", ""),
    ("zzqqx", ""), ("samsung", ""),
    # A word that says what is sold counts only behind a company's own name.
    ("new cars", ""), ("pet insurance", ""), ("home insurance", ""), ("gold card", ""),
    ("puma shoes", ""), ("general insurance", ""), ("wireless", ""), ("coffee", ""), ("news plus", ""),
    # … and only for a company in that trade: Ring Energy, The Gap, Delta Air Lines, Lee Enterprises.
    ("ring security", ""), ("gap insurance", ""), ("delta hotels", ""), ("lee jeans", ""),
    ("delta hotels app", ""),  # an airline has an app, but no hotels
    # Tortillas are not Mission Produce's avocados; "travel" and "business" begin a name, and are none.
    ("mission foods", ""), ("travel app", ""), ("business card", ""),
    ("chess's", ""), ("boss's", ""),
    ("veri phone", ""), ("v shoes", ""),  # a piece of a name, or a letter, is no name
    ("quantum computers", ""), ("pet insurance company", ""), ("hp computers", "HPQ"),
    # "boss" and "toys" are not "bos" and "toy", and "chess" is no plural.
    ("boss", ""), ("toys", ""), ("chess", ""),
    # Coins: a share or a fund is asked for, or nothing but the word itself was typed.
    ("coin", "COIN BRRR~ BCH* BTC* DOGE* FIL* JASMY* LTC* TON* WLD*"),
    ("alt coins", ""), ("cash coin", "BCH*"),  # not Official Trump
    ("bitcoin stock", "BTC* IBIT~ FBTC~ GBTC~ BTC~ ARKB~ BITB~ BITO~ HODL~ BCH*"),
])
async def test_the_whole_answer(monkeypatch, listed, query, expected):
    assert await _search(monkeypatch, query) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ["{symbol} price", "{symbol}-USD", "{name} coin", "{name} crypto", "{name}"])
async def test_every_coin_is_found_the_way_people_write_it(monkeypatch, listed, typed):
    """2026-12-31: "btc price" showed the fund with those letters and no coin, "solana coin" nothing."""
    missing = []
    for symbol, name in CRYPTO_NAMES.items():
        text = typed.format(symbol=symbol, name=name)
        if symbol + "*" not in (await _search(monkeypatch, text)).split():
            missing.append(text)
    assert not missing


@pytest.mark.asyncio
async def test_single_letters_are_no_two_words_in_any_order(monkeypatch, listed):
    assert "PAAS" not in (await _search(monkeypatch, "s&p", limit=50)).split(), "Pan American Silver"


@pytest.mark.asyncio
async def test_two_letters_find_only_the_beginning_of_a_name(monkeypatch, listed):
    shown = (await _search(monkeypatch, "mi", limit=50)).split()
    assert "MSFT" in shown and "AMD" not in shown, "'mi' is in Advanced MIcro Devices too"
    assert "META" not in (await _search(monkeypatch, "fa", limit=50)).split(), "nor of an everyday name"


@pytest.mark.asyncio
async def test_the_article_of_a_name_is_not_its_beginning(monkeypatch, listed):
    assert "HD" not in (await _search(monkeypatch, "t", limit=50)).split(), "The Home Depot is no 't'"


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["苹果", "%", "&", "...", "🍎", "'", "\x00", "\x01", "$"])
async def test_a_text_without_a_letter_or_digit_never_matches_everything(monkeypatch, listed, query):
    assert await _search(monkeypatch, query) == ""


@pytest.mark.asyncio
async def test_a_very_long_text_is_cut_before_anything_reads_it(monkeypatch, listed):
    assert await _search(monkeypatch, "coca cola " * 20_000) == "KO CCEP KOF COKE"
    assert await _search(monkeypatch, "x" * 100_000) == ""
    text = names.read_text("x" * 100_000)
    assert max(len(text.upper), *map(len, text.keys)) <= names._MAX_CHARS
    assert len("".join(names.words_of("x" * 100_000))) <= names._MAX_CHARS, "a listing's name is cut too"


@pytest.mark.parametrize("sign", "'\u2018\u2019\u02bc`\u00b4")
def test_a_row_of_apostrophes_reads_the_list_a_few_times_only(monkeypatch, sign):
    """Every read of the list holds up the one server process. U+02BC is a letter to Python, so each
    "ʼs" of 59 was cut off alone and the list read again: 0.3 seconds for one search."""
    index, reads, hits = names.build_index(UNIVERSE, 0.0), [], names._hits
    monkeypatch.setattr(names, "_hits", lambda text, idx: reads.append(text.upper) or hits(text, idx))
    for typed in ("x" + f"{sign}s" * 59, "abc def ghi " + f"{sign}s" * 54, "x " + f"{sign}s " * 39):
        reads.clear()
        names.find(names.read_text(typed), index)
        assert len(reads) <= 4, (typed[:12], len(reads))
    assert names._POSSESSIVE_RE.sub("", f"O{sign}SHEA{sign}S") == f"O{sign}SHEA", "only at the end of a word"


@pytest.mark.asyncio
async def test_every_company_is_found_by_its_own_name_however_it_is_written(monkeypatch, listed):
    """The promise itself, over the whole list: lower case, no punctuation, no spaces, no legal
    ending, with "stock" after it."""
    missing = []
    for symbol, row in UNIVERSE.items():
        if symbol.startswith("BAC-") or symbol in {"JPM-PC", "PUK-PA", "TBB", "DUKB", "SOJD", "AGNCL"}:
            continue  # a preferred or a note: hidden on purpose, by the listing rules
        name = row["companyName"]
        for typed in {
            name.lower(), name.replace(",", "").replace(".", "").replace("-", " ").replace("'", ""),
            name.removeprefix("The ").replace(" and ", "&").replace(" ", ""),
            names._full_name(names.words_of(name)), name + " stock",
        }:
            shown = (await _search(monkeypatch, typed)).replace("~", "").split()
            if symbol not in shown[:3]:
                missing.append((symbol, typed, shown))
    assert not missing


# ── The order ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_providers_rows_are_ordered_too_and_keep_their_own_words(monkeypatch, listed):
    """What production really answered for "micr": MicroAlgo, MicroVision, then Microsoft."""
    monkeypatch.setattr(stock_search_service, "get_active_listings", lambda: None)
    fmp = _FMP([
        _fmp_row("ODD", "Semicro Ltd."), _fmp_row("MLGO", "MicroAlgo Inc."), _fmp_row("TINY", "Microtiny Corp."),
        _fmp_row("MVIS", "MicroVision, Inc."), _fmp_row("MSFT", "Microsoft Corporation, as the provider spells it"),
    ])
    monkeypatch.setattr(stocks_ep, "get_fmp_client", lambda: fmp)
    out = await stocks_ep.search_stocks(q="micr", limit=20)
    # Bigger first; a match of unknown size after them; what merely contains the text last.
    assert _shown(out) == "MSFT MU AMD MCHP SMCI MVIS MLGO TINY MSTR ODD"
    assert out[0].name == "Microsoft Corporation, as the provider spells it"


def _row(symbol, name, kind="stock", exchange="NASDAQ"):
    return StockSearchResult(symbol=symbol, name=name, currency="USD",
                             exchange_short_name=exchange, type=kind)


def _coin(symbol):
    return _row(symbol, names.CRYPTO_NAMES[symbol], "crypto", "CRYPTO")


def test_without_a_list_the_text_alone_orders_and_ties_keep_the_providers_order():
    rows = [_row("DEPW", "Some Google Fund ETF", "etf"), _row("ZZZ", "Zebra Corp."),
            _row("GOOGL", "Alphabet Inc."), _row("GOOX", "Goo Inc."), _row("GOOY", "Goo Two Inc.")]
    page = names.arrange(rows, [], names.read_text("goo"), None, 10)
    assert [r.symbol for r in page] == ["GOOX", "DEPW", "GOOGL", "GOOY", "ZZZ"]


def test_the_best_candidates_survive_the_cut():
    """Only `CANDIDATES` rows go on to the listing rules, so the cut must come after the order."""
    many = {f"M{i:03d}": {**UNIVERSE["GS"], "companyName": f"Gold Mine {i} Corp.", "marketCap": 1e12 + i}
            for i in range(names.CANDIDATES + 40)}
    many["TOPS"] = {**UNIVERSE["GS"], "companyName": "Goldest Corp.", "marketCap": 9e12}
    many["FNDS"] = {**UNIVERSE["GLD"], "companyName": "Small Gold ETF", "marketCap": 1e6}
    index = names.build_index(many, 0.0)
    assert names.find(names.read_text("gold"), index)[0]["symbol"] == "TOPS"
    assert names.find(names.read_text("gold etf"), index)[0]["symbol"] == "FNDS", "a fund was asked for"
    assert len(names.find(names.read_text("gold"), index)) == names.CANDIDATES


_PHONES = "Telecommunications Services"


@pytest.mark.parametrize("rows, found", [
    ([("VZ", "Verizon Communications Inc.", _PHONES)], ["VZ"]),
    ([("VZ", "Verizon Communications Inc.", _PHONES), ("ACF", "Verizon Foods, Inc.", _PHONES)], []),
    ([("VZ", "Verizon Communications Inc.", _PHONES), ("VZW", "Verizon Wireless Partners", _PHONES)], []),
    ([("VZW", "Verizon Wireless Partners", _PHONES)], ["VZW"]),
    # A trade that sells no phones, or none given: nobody is guessed at.
    ([("VZ", "Verizon Communications Inc.", "Auto - Parts")], []),
    ([("VZ", "Verizon Communications Inc.", None)], []),
    ([("VZ", "Verizon", "Auto - Parts")], []), ([("VZ", "Verizon", _PHONES)], ["VZ"]),
    # One class without a trade leans on the other one.
    ([("VZ", "Verizon Communications Inc.", _PHONES), ("VZ-B", "Verizon Communications Inc.", None)], ["VZ", "VZ-B"]),
])
def test_what_is_sold_leads_to_a_company_only_when_it_is_the_one_with_that_name(rows, found):
    index = names.build_index({
        s: {**UNIVERSE["GS"], "symbol": s, "companyName": n, "industry": i} for s, n, i in rows}, 0.0)
    assert [r["symbol"] for r in names.find(names.read_text("verizon phone"), index)] == found


# FMP's own names of the trades (company-screener, October 2026), in small letters.
_FMP_INDUSTRIES = """
agricultural - machinery|agricultural farm products|airlines, airports & air services|apparel - footwear & accessories
apparel - manufacturers|apparel - retail|auto - dealerships|auto - manufacturers|auto - parts|banks - diversified
banks - regional|beverages - alcoholic|beverages - non-alcoholic|broadcasting|chemicals - specialty|computer hardware
consumer electronics|department stores|discount stores|diversified utilities|electronic gaming & multimedia
entertainment|financial - credit services|financial - mortgages|food confectioners|food distribution
furnishings, fixtures & appliances|gambling, resorts & casinos|grocery stores|home improvement
household & personal products|industrial - machinery|insurance - property & casualty
internet content & information|leisure|luxury goods|manufacturing - tools & accessories
medical - healthcare plans|medical - pharmaceuticals|oil & gas integrated|packaged foods|publishing
regulated electric|regulated gas|reit - hotel & motel|rental & leasing services|restaurants
security & protection services|semiconductors|software - application|solar|specialty retail
telecommunications services|travel lodging|travel services
""".replace("\n", "|").strip("|").split("|")


def test_every_trade_in_the_table_is_one_the_provider_uses():
    """A misspelled trade would switch its words off without a sound."""
    unknown = {t for trades in names._SOLD.values() for t in trades if not any(t in i for i in _FMP_INDUSTRIES)}
    assert not unknown
    assert all(trades for trades in names._SOLD.values())


@pytest.mark.parametrize("typed, found", [("bdcs", ["BDC", "GBDC"]), ("bdc", ["BDC", "GBDC", "BDCO"]), ("toys", [])])
def test_three_letters_left_of_a_plural_are_a_ticker_or_a_whole_word(typed, found):
    rows = [("BDC", "Belden Inc."), ("GBDC", "Golub Capital BDC, Inc."), ("BDCO", "Blue Dolphin Company"),
            ("TM", "Toyota Motor Corporation")]
    index = names.build_index({
        s: {**UNIVERSE["GS"], "symbol": s, "companyName": n, "marketCap": 1e9 - i} for i, (s, n) in enumerate(rows)}, 0.0)
    assert [r["symbol"] for r in names.find(names.read_text(typed), index)] == found


def test_the_share_classes_of_the_typed_root_come_before_a_bigger_stranger():
    index = names.build_index({
        "BRKX": {**UNIVERSE["AAPL"], "companyName": "Brakes Extra Corp."}, "BRK-B": UNIVERSE["BRK-B"]}, 0.0)
    rows = [_row("BRKX", "Brakes Extra Corp."), _row("BRK-B", "Berkshire Hathaway Inc.")]
    assert _shown(names.arrange(rows, [], names.read_text("brk"), index, 10)) == "BRK-B BRKX"


def test_share_classes_stay_together_whichever_is_a_little_larger_today():
    universe = {s: dict(UNIVERSE[s]) for s in ("GOOGL", "GOOG", "AMZN")}
    for googl, amazon, goog in ((3.0, 2.0, 1.0), (1.0, 2.0, 3.0)):
        universe["GOOGL"].update(marketCap=googl, companyName="Alpha Beta Inc.")
        universe["GOOG"].update(marketCap=goog, companyName="Alpha Beta Inc.")
        universe["AMZN"].update(marketCap=amazon, companyName="Alpha Centauri Inc.")
        index = names.build_index(universe, 0.0)
        rows = [_row(s, universe[s]["companyName"]) for s in ("AMZN", "GOOG", "GOOGL")]
        page = names.arrange(rows, [], names.read_text("alpha"), index, 10)
        assert [r.symbol for r in page] == ["GOOGL", "GOOG", "AMZN"], "the more traded class first"


def test_a_fund_stands_by_its_own_size_not_by_its_familys_biggest():
    """`_issuer_key` ends a name at its first number: "Vanguard S&P 500 Growth" and "Vanguard S&P
    500" are one key, and the small one stood above every other family's giants."""
    universe = {
        "BIGG": {**UNIVERSE["VOO"], "companyName": "Acme 500 ETF", "marketCap": 9.0},
        "TINY": {**UNIVERSE["VOO"], "companyName": "Acme 500 Tiny ETF", "marketCap": 1.0},
        "MIDD": {**UNIVERSE["VOO"], "companyName": "Acme Bank ETF", "marketCap": 5.0},
        "KNOWN": {**UNIVERSE["VOO"], "companyName": "Acme 500 Trust", "marketCap": 2.0},
        "FIRM": {**UNIVERSE["AAPL"], "companyName": "Acme Works 9 Corp.", "marketCap": 7.0},
        "FIRM-B": {**UNIVERSE["AAPL"], "companyName": "Acme Works 9 Corp.", "marketCap": 0.5},
    }
    index = names.build_index(universe, 0.0)
    # KNOWN carries no fund word, so its row says "stock": the list in memory knows better.
    rows = [_row(s, r["companyName"], "etf" if s in ("BIGG", "TINY", "MIDD") else "stock")
            for s, r in universe.items()]
    assert [r.symbol for r in names.arrange(rows, [], names.read_text("acme"), index, 10)] == [
        "BIGG", "FIRM", "FIRM-B", "MIDD", "KNOWN", "TINY"], "a company's classes still stand together"
    known = [_row("KNOWN", "Acme Works 500 Trust"), *(r for r in rows if r.symbol != "KNOWN")]
    assert [r.symbol for r in names.arrange(known, [], names.read_text("acme"), index, 10)][-2:] == ["KNOWN", "TINY"]


def test_a_fund_typed_by_its_ticker_brings_no_company_along():
    """Its key can be a company's: "Invesco 500 …" ends at "invesco", the manager's own stock."""
    rows = [_row("IVZ", "Invesco Ltd."), _row("BIGGER", "Bigger Corp."), _row("BIGG", "Invesco 500 ETF", "etf")]
    assert [r.symbol for r in names.arrange(rows, [], names.read_text("bigg"), None, 10)] == ["BIGG", "BIGGER", "IVZ"]


def test_ten_funds_cannot_push_out_the_coins_that_begin_with_the_text():
    funds = [_row(f"F{i}", "Bitty Fund", "etf") for i in range(12)]
    coins = [_coin(s) for s in ("BCH", "BGB", "BTC", "TAO")]
    for limit, expected in ((1, "BTC*"), (10, "BTC* F0~ F1~ F2~ F3~ F4~ F5~ BCH* BGB* TAO*")):
        assert _shown(names.arrange(funds, coins, names.read_text("bit"), None, limit)) == expected


def test_a_coin_that_is_named_stays_beside_the_listing_that_owns_its_ticker():
    seagate = _row("STX", "Seagate Technology Holdings plc")
    for typed, coins in (("stacks", True), ("stac", True), ("stx", True), ("tx", False)):
        page = names.arrange([seagate], [_coin("STX")], names.read_text(typed), None, 10)
        assert ("crypto" in {r.type for r in page}) is coins, typed
        assert "stock" in {r.type for r in page}, "the company is never shadowed"


def test_a_fund_is_asked_for_so_no_coin_answers():
    for typed, coin in (("bitcoin etf", False), ("bitcoin funds", False), ("bitcoin index", False),
                        ("bitcoin price", True), ("bitcoin", True)):
        assert names.coin_matches(names.read_text(typed), "BTC") is coin, typed


# ── One set of listing rules ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_what_the_listing_rules_hide_does_not_come_back_from_memory(monkeypatch, listed):
    assert await _search(monkeypatch, "bank of america") == "BAC", "no preferred"
    assert await _search(monkeypatch, "duke") == "DUK", "no note"
    assert await _search(monkeypatch, "at&t") == "T"
    assert await _search(monkeypatch, "southern") == "SO"
    assert await _search(monkeypatch, "bac-pe") == "BAC-PE", "typed exactly it is shown, as before"
    # A listing the provider's active list no longer has is dead, whatever the list in memory says.
    alive = {s: r["companyName"] for s, r in UNIVERSE.items() if s != "KO"}
    monkeypatch.setattr(stock_search_service, "get_active_listings", lambda: alive)
    assert "KO" not in (await _search(monkeypatch, "coca cola")).split()


@pytest.mark.asyncio
async def test_a_row_from_memory_is_a_complete_search_row_with_the_right_type(monkeypatch, listed):
    fmp = _FMP()
    monkeypatch.setattr(stocks_ep, "get_fmp_client", lambda: fmp)
    got = {}
    for query in ("coca cola", "gold etf", "oil", "invesco", "direct lending", "spy"):
        for r in await stocks_ep.search_stocks(q=query, limit=10):
            got[r.symbol] = r
    ko = got["KO"]
    assert (ko.name, ko.currency, ko.exchange_short_name, ko.exchange_full_name, ko.type) == (
        "The Coca-Cola Company", "USD", "NYSE", "New York Stock Exchange", "stock")
    assert {s: got[s].type for s in ("GLD", "IAU", "SPY", "IVZ", "MSDL", "GFI")} == {
        "GLD": "etf", "IAU": "etf", "SPY": "etf", "IVZ": "stock", "MSDL": "stock", "GFI": "stock"}
    assert got["USO"].type in ("etf", "fund")


@pytest.mark.asyncio
async def test_a_fund_with_no_fund_word_in_its_name_is_a_fund(monkeypatch):
    """Its page is not a company's page, and only the list in memory knows it is a fund."""
    odd = {"ODDX": {**UNIVERSE["GLD"], "symbol": "ODDX", "companyName": "Teucrium Wheat"}}
    price_service._cache[price_service._UNIVERSE_KEY] = (time.time(), odd)
    monkeypatch.setattr(stock_search_service, "get_active_listings", lambda: None)
    assert await _search(monkeypatch, "wheat") == "ODDX~"


@pytest.mark.asyncio
async def test_the_list_in_memory_costs_no_call_to_the_provider(monkeypatch, listed):
    """Driven through the REAL `FMPClient.search_stocks`: the same calls as without the list."""
    calls: List[str] = []

    class _Client:
        search_stocks = FMPClient.search_stocks
        _has_symbol_prefix_match = staticmethod(FMPClient._has_symbol_prefix_match)

        async def _make_request(self, endpoint, params=None):
            calls.append(endpoint)
            ko = [_fmp_row("KO", "The Coca-Cola Company", "NYSE")]
            return ko if endpoint == "search-symbol" and params["query"] == "KO" else []

    monkeypatch.setattr(stocks_ep, "get_fmp_client", lambda: _Client())
    assert _shown(await stocks_ep.search_stocks(q="KO", limit=10)).startswith("KO")
    assert calls == ["search-symbol"]
    calls.clear()
    assert _shown(await stocks_ep.search_stocks(q="coca cola", limit=10)).startswith("KO")
    assert calls == ["search-symbol", "search-name"]


# ── The list in memory ────────────────────────────────────────────────────────

def test_peek_reads_the_list_however_old_and_never_drops_it():
    assert price_service.peek_universe() is None
    price_service._cache[price_service._UNIVERSE_KEY] = (0.0, UNIVERSE)
    assert price_service.peek_universe() is UNIVERSE
    assert price_service._cache[price_service._UNIVERSE_KEY] == (0.0, UNIVERSE)


def test_the_index_follows_the_list_every_quarter_hour_and_survives_its_absence(monkeypatch, caplog):
    clock = [1_000_000.0]
    monkeypatch.setattr(names.time, "time", lambda: clock[0])
    with caplog.at_level(logging.WARNING, logger=names.logger.name):
        assert names.current_index() is None and names.current_index() is None
    assert [r.levelname for r in caplog.records] == ["WARNING"], "said once, not on every keystroke"

    price_service._cache[price_service._UNIVERSE_KEY] = (clock[0], {"KO": UNIVERSE["KO"], "PEP": UNIVERSE["PEP"]})
    first = names.current_index()
    assert set(first.by_symbol) == {"KO", "PEP"}

    renamed = {**UNIVERSE["PEP"], "companyName": "Pepsi Renamed, Inc."}
    price_service._cache[price_service._UNIVERSE_KEY] = (
        clock[0], {"KO": {**UNIVERSE["KO"], "marketCap": 5.0}, "PEP": renamed, "MCD": UNIVERSE["MCD"]})
    clock[0] += names._REBUILD_SECONDS - 1
    assert names.current_index() is first, "not rebuilt with every refresh of the prices"
    clock[0] += 1
    second = names.current_index()
    assert set(second.by_symbol) == {"KO", "PEP", "MCD"}
    assert second.by_symbol["KO"].haystack is first.by_symbol["KO"].haystack, "an unchanged name is not folded again"
    assert second.by_symbol["KO"].size == 5.0
    assert second.by_symbol["PEP"].haystack != first.by_symbol["PEP"].haystack
    assert second.by_symbol["PEP"].row["name"] == "Pepsi Renamed, Inc."

    price_service._cache.clear()
    clock[0] += 10 * names._REBUILD_SECONDS
    assert names.current_index() is second, "the last list still names companies"
    price_service._cache[price_service._UNIVERSE_KEY] = (clock[0], {"KO": UNIVERSE["KO"]})
    assert set(names.current_index().by_symbol) == {"KO"}, "a listing that left the list is gone"


def test_malformed_rows_are_skipped_and_odd_sizes_only_lose_the_order():
    good = UNIVERSE["KO"]
    index = names.build_index({
        "KO": good, "A": None, "B": "text", "C": {}, "D": {**good, "companyName": None},
        "E": {**good, "companyName": "  "}, "F": {**good, "companyName": 7}, "": good, 5: good,
        "SHOP.TO": good, "nan": {**good, "marketCap": math.nan}, "INF": {**good, "marketCap": math.inf},
        "NEG": {**good, "marketCap": -5}, "TXT": {**good, "marketCap": "9e9"}, "BOOL": {**good, "marketCap": True},
        "NONE": {**good, "marketCap": None, "avgVolume": None, "volume": None}, "苹果": {**good, "companyName": "苹果"},
    }, 0.0)
    assert set(index.by_symbol) == {"KO", "NAN", "INF", "NEG", "TXT", "BOOL", "NONE", "苹果"}
    assert {s: e.size for s, e in index.by_symbol.items() if s != "KO" and s != "苹果"} == dict.fromkeys(
        ("NAN", "INF", "NEG", "TXT", "BOOL", "NONE"), 0.0)
    assert [r["symbol"] for r in names.find(names.read_text("coca"), index)][0] == "KO"
    assert names.find(names.read_text("苹果"), index) == [], "a name in another script is never 'everything'"


@pytest.mark.parametrize("value,words", [
    (None, []), (5, []), ("", []), ("   ", []), ("苹果", []), ("Café & Crème, Inc.", ["cafe", "&", "creme", "inc"]),
    ("O’Reilly's", ["oreillys"]), ("AT&T", ["at", "&", "t"]), ("S and P", ["s", "&", "p"]), ("™ C3.ai", ["c3", "ai"]),
])
def test_words_of(value, words):
    assert names.words_of(value) == words


def test_only_s_and_p_500_is_typed_without_its_sign():
    for typed in ("sp500", "SP 500", "s p 500", "S&P 500"):
        assert names.read_text(typed).keys == ("s&p500",), typed
    for typed in ("sp5000", "wasp500", "sp50"):
        assert names.read_text(typed).keys == (typed,), "another word, left as it is"


@pytest.mark.parametrize("name,full", [
    ("Sea Limited", "sea"), ("The Gap, Inc.", "gap"), ("BP p.l.c.", "bp"), ("Carnival Corporation & plc", "carnival"),
    ("Alphabet Inc. Class A Common Stock", "alphabet"), ("Alibaba Group Holding Limited", "alibaba"),
    ("Northern Trust Corporation", "northerntrust"), ("The Company", "company"), ("Inc.", "inc"), ("", ""),
])
def test_the_whole_name_is_the_name_without_its_legal_ending(name, full):
    assert names._full_name(names.words_of(name)) == full


# ── The everyday names ────────────────────────────────────────────────────────

def test_every_everyday_name_points_at_a_listing_and_is_answered_on_top(caplog):
    """The fixture spells each company as FMP does, so a typo in the table fails here."""
    index = names.build_index(UNIVERSE, 0.0)
    with caplog.at_level(logging.WARNING, logger=names.logger.name):
        names._report_lost_names(index)
    assert not caplog.records, caplog.text

    by_full_name: Dict[str, List[str]] = {}
    for e in index.entries:
        by_full_name.setdefault(e.full_name, []).append(e.symbol)
    for typed, companies in names.EVERYDAY_COMPANIES.items():
        want = [by_full_name[names._full_name(names.words_of(c))] for c in companies]
        rows = [r["symbol"] for r in names.find(names.read_text(typed), index)][:1 + sum(map(len, want))]
        assert all(set(symbols) & set(rows) for symbols in want), (typed, rows)
    for typed, funds in names.EVERYDAY_FUNDS.items():
        rows = [r["symbol"] for r in names.find(names.read_text(typed), index)]
        assert [s for s in rows if s in funds] == sorted(funds, key=rows.index)
        assert rows.index(funds[0]) <= 1, (typed, rows[:4])


def test_the_everyday_table_holds_only_what_the_registered_name_does_not_say():
    assert len(names._EVERYDAY) == len(names.EVERYDAY_COMPANIES) + len(names.EVERYDAY_FUNDS), "two entries fold alike"
    for typed, companies in names.EVERYDAY_COMPANIES.items():
        key = "".join(names.words_of(typed))
        assert key and any(
            names._NAME_MARK + key not in names._haystack(names.words_of(c)) for c in companies
        ), f"{typed!r} is found by the name itself: drop the entry"
    for coin in names.EVERYDAY_COINS.values():
        assert coin in names.CRYPTO_NAMES


def test_an_everyday_name_that_lost_its_company_is_said_once_per_change(caplog):
    without = {s: r for s, r in UNIVERSE.items() if s != "TSM"}
    with caplog.at_level(logging.WARNING, logger=names.logger.name):
        for universe in (without, without, UNIVERSE, without):
            names._report_lost_names(names.build_index(universe, 0.0))
    assert len(caplog.records) == 2, "said when it is lost, silent while nothing changes"
    assert "taiwansemiconductormanufacturing" in caplog.text


# ── A fault costs the names, never the search ─────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["_hits", "_page", "build_index"])
async def test_a_fault_costs_the_names_never_the_search(monkeypatch, listed, caplog, broken):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(names, broken, boom)
    rows = [_fmp_row("KO", "The Coca-Cola Company", "NYSE"), _fmp_row("COKE", "Coca-Cola Consolidated, Inc.")]
    with caplog.at_level(logging.ERROR, logger=names.logger.name):
        first = await _search(monkeypatch, "coca", rows)
        again = await _search(monkeypatch, "coca", rows)
    assert set(first.split()) >= {"KO", "COKE"} and first == again
    assert len(caplog.records) == 1 and caplog.records[0].exc_info, "one ERROR with its stack, not one per keystroke"


def test_the_order_without_the_page_rules_keeps_the_exact_coin_first(monkeypatch):
    monkeypatch.setattr(names, "_page", lambda *a: 1 / 0)
    page = names.arrange([_row("BTC", "Some Fund", "etf"), _row("KO", "Coke")], [_coin("BCH"), _coin("BTC")],
                         names.read_text("btc"), None, 10)
    assert [(r.symbol, r.type) for r in page] == [("BTC", "crypto"), ("BTC", "etf"), ("KO", "stock"), ("BCH", "crypto")]
