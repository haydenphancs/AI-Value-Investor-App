"""What a large owner holds is not free (2027-01-01).

NetEase's page said "Insiders 0.0%", and its founder has 45% of the company. FMP counts the US shares of
many foreign companies as almost all free, whoever holds them. Its row of the same company's share at
home knows the large owner, so 43 companies take the percentage from there. At five more that row does
not fit the owners either: they have no figure.

Hermetic: FMP's rows as they were on January 1, 2027, and fakes.
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import stocks
from app.integrations.fmp import FMPClient
from app.services import chat_ownership_tool as cot
from app.services import corporate_actions_service as cas
from app.services import free_float as ff
from app.services import ownership_snapshot_service as oss
from app.services.agents import ticker_report_data_collector as C
from app.utils.share_classes import CountedClass, WholeCount
from test_app_check_2026_12_28_short_interest import (
    _fallback, _home, _home_rows, _page as _key_stats, _short)
from test_chat_ownership_blocks import _serve
from test_holders_institutional_plausibility import _wired
from test_ownership_of_todays_company_2026_12_31 import (  # noqa: F401 (the fixture is used by every test)
    _Adr, _DailyLook, _no_split_memory)
from test_share_units_2027_01_01 import _built

DAY = 86_400

#: FMP's row of the US share: the percentage free, the free shares, all shares. Then the home listing and
#: the percentage in FMP's row of that.
PAIRS = {
    "ABEV": (97.2404, 15_416_506_583, 15_854_017_768, "ABEV3.SA", 26.2369),
    "AEG": (97.7176, 1_484_737_247, 1_519_416_755, "AGN.AS", 81.2088),
    "ASR": (90.1704, 27_704_972, 30_725_124, "ASURB.MX", 52.9365),
    "ATHM": (99.8907, 115_045_024, 115_170_906, "2518.HK", 55.3632),
    "BEKE": (89.7297, 1_035_575_917, 1_154_106_127, "2423.HK", 63.4072),
    "BMA": (99.8637, 62_817_674, 62_903_438, "BMA.BA", 63.8015),
    "BSAC": (99.9963, 471_098_040, 471_115_317, "BSANTANDER.SN", 32.8227),
    "BUD": (87.1188, 1_749_487_744, 2_008_163_066, "ABI.BR", 53.3749),
    "CDLR": (94.6598, 84_106_377, 88_851_206, "CADLR.OL", 63.9708),
    "CHT": (99.9999, 775_744_224, 775_744_655, "2412.TW", 60.9661),
    "E": (99.5444, 1_457_185_718, 1_463_854_430, "ENI.MI", 59.1818),
    "ENIC": (99.9993, 1_383_320_933, 1_383_331_144, "ENELCHILE.SN", 35.074),
    "EVO": (98.7052, 350_659_092, 355_258_986, "EVT.DE", 82.7626),
    "FMS": (96.6473, 513_403_040, 531_213_180, "FME.DE", 74.8682),
    "FORTY": (93.6105, 14_352_988, 15_332_667, "FORTY.TA", 62.1905),
    "HCM": (96.1287, 170_462_137, 177_326_909, "0013.HK", 60.761),
    "HDL": (98.3982, 57_894_167, 58_836_600, "9658.HK", 29.7976),
    "HSAI": (95.3486, 124_566_637, 130_643_363, "2525.HK", 75.7162),
    "HTHT": (99.7831, 306_856_800, 307_523_819, "1179.HK", 60.5422),
    "KC": (100, 307_456_991, 307_456_991, "3896.HK", 55.7642),
    "LPL": (99.993, 999_930_000, 1_000_000_000, "034220.KS", 62.0091),
    "LTM": (100, 285_233_741, 285_233_741, "LTM.SN", 74.7217),
    "LU": (97, 84_068_823, 86_668_889, "6623.HK", 26.158),
    "MT": (100, 754_041_698, 754_041_698, "MT.AS", 54.7253),
    "NTES": (99.9942, 638_712_233, 638_749_280, "9999.HK", 54.8361),
    "PAC": (82.708, 42_944_176, 51_922_658, "GAPB.MX", 64.758),
    "PAM": (99.72, 53_453_690, 53_603_771, "PAMP.BA", 73.2364),
    "PHG": (99.9561, 976_998_103, 977_427_685, "PHIA.AS", 81.0204),
    "RDY": (99.9999, 833_568_506, 833_569_340, "DRREDDY.NS", 71.9975),
    "SBS": (99.9997, 3_417_539_090, 3_417_549_345, "SBSP3.SA", 66.5876),
    "SID": (99.9921, 1_325_989_217, 1_326_093_976, "CSNA3.SA", 47.66),
    "SKHY": (740.3632, 52_555_045_000, 7_098_548_910, "000660.KS", 80.1428),
    "STM": (99.9982, 892_109_346, 892_125_494, "STMPA.PA", 72.2762),
    "SUZ": (97.9273, 1_206_036_498, 1_231_563_107, "SUZB3.SA", 53.7137),
    "TEF": (99.9505, 5_637_916_796, 5_640_706_418, "TEF.MC", 67.2458),
    "TIMB": (98.6175, 474_815_754, 481_472_168, "TIMS3.SA", 31.3776),
    "TS": (94.0825, 504_813_437, 536_564_622, "TEN.MI", 31.572),
    "TV": (88.3211, 475_155_125, 537_985_825, "TLEVISACPO.MX", 48.432),
    "UGP": (99.9989, 1_086_332_706, 1_086_344_656, "UGPA3.SA", 59.0586),
    "VIV": (99.0018, 1_581_853_835, 3_195_606_433, "VIVT3.SA", 22.086),
    "VOD": (99.9978, 2_317_019_024, 2_317_070_000, "VOD.L", 84.8483),
    "WRD": (92.7294, 276_597_366, 298_284_434, "0800.HK", 69.3065),
    "YPF": (99.9199, 392_945_998, 3_932_609_830, "YPFD.BA", 48.3838),
}
#: Both wrong: Weibo's row at home knows Sina's 36% and not Alibaba's 28%.
NO_FIGURE = {
    "CIB": (99.9543, 236_057_573, 236_165_501, "PFCIBEST.CL", 63.122),
    "GRFS": (98.6592, 671_524_794, 680_650_841, "GRF.MC", 69.8107),
    "KSPI": (80.0788, 152_171_531, 190_027_266, "KSPI.IL", 22.8662),
    "WB": (99.9565, 245_565_716, 245_672_584, "9898.HK", 62.8574),
    "ZTO": (99.1369, 747_888_460, 754_399_684, "2057.HK", 70.0575),
}


def _rows(symbol):
    """{symbol: FMP's answer} for the US share and the one at home"""
    percent, free, count, home, at_home = {**PAIRS, **NO_FIGURE}[symbol]
    return {
        symbol: {"symbol": symbol, "date": "2027-01-01 05:16:25", "freeFloat": percent, "floatShares": free,
                 "outstandingShares": count},
        home: {"symbol": home, "date": "2027-01-01 02:18:00", "freeFloat": at_home,
               "floatShares": round(1e9 * at_home / 100), "outstandingShares": 1_000_000_000}}


class _Fmp:
    def __init__(self, symbol, **answers):
        self.answers, self.asked = {**_rows(symbol), **answers}, []

    async def get_shares_float(self, t):
        self.asked.append(t)
        row = self.answers[t]
        return dict(row) if type(row) is dict else row


def _read(fmp, symbol):
    """What a page gets: the read, and then the newest row known."""
    return ff.newest_float_row(symbol, asyncio.run(ff.read_float_row(fmp, symbol)))


def _later(monkeypatch, seconds):
    """``seconds`` go by."""
    now = ff.time.time() + seconds
    monkeypatch.setattr(ff.time, "time", lambda: now)


def _restart():
    """The server starts anew: what it remembered is gone."""
    ff._rows.clear()
    ff._at_home.clear()


#: The read of the home listing failed.
FAILED = FMPClient.SharesFloatAfterFailure("429")
#: FMP answered, and there is no percentage that fits NetEase's owners: no such listing any more, a row
#: without one, or another one.
UNFIT = [{}, {"freeFloat": None, "floatShares": 1e9}, {"freeFloat": 0, "floatShares": 0},
         *({"freeFloat": percent, "floatShares": 1e9} for percent in (100.0, 65.5, 44.5))]


# ── the percentage ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("symbol", PAIRS)
def test_what_a_large_owner_holds_is_not_free(symbol):
    percent, free, count, home, at_home = PAIRS[symbol]
    sent = _rows(symbol)[symbol]
    fmp = _Fmp(symbol)
    got = _read(fmp, symbol)
    assert fmp.asked == [symbol, home]
    assert got == {**sent, "freeFloat": at_home, "floatShares": round(free * at_home / percent)}
    assert abs(percent - at_home) > 15, "the two rows do not agree"
    # The free shares stay US shares, also where FMP counts all of them in others (Telefonica Brasil, YPF).
    in_us_shares = {"VIV": count / 2, "YPF": count / 10}.get(symbol, count)
    assert got["floatShares"] == pytest.approx(at_home / 100 * in_us_shares, rel=2e-3)
    # Home reads it from the memory. A page's stored answer and the chat hand it in again.
    assert ff.remembered_float_row(symbol.lower(), DAY) == got
    assert ff.newest_float_row(symbol, dict(got)) == got == ff.newest_float_row(symbol, {**got, "date": "2027-01-01"})
    # Also after a restart, and FMP's own row in a bundle from before this change says nothing by itself.
    _restart()
    assert ff.newest_float_row(symbol, dict(got)) == got
    _restart()
    assert ff.newest_float_row(symbol, sent) == {**sent, "freeFloat": None, "floatShares": None}
    assert sent == _rows(symbol)[symbol], "the caller's row is its own"


@pytest.mark.parametrize("symbol", NO_FIGURE)
def test_where_the_row_at_home_is_wrong_too_there_is_no_figure(symbol):
    home, sent = NO_FIGURE[symbol][3], _rows(symbol)[symbol]
    ff.newest_float_row(home, _rows(symbol)[home])      # somebody looked at it
    fmp = _Fmp(symbol)
    assert _read(fmp, symbol) == {**sent, "freeFloat": None, "floatShares": None}
    assert fmp.asked == [symbol], "a row nobody believes is not paid for"
    assert ff.remembered_float_row(symbol, DAY)["freeFloat"] is None, "or Home asks FMP each time"


@pytest.mark.parametrize("symbol,shares", [("VIV", 1_597_803_176), ("YPF", 393_312_793), ("HSAI", 156_145_167)])
def test_the_count_can_be_put_right_as_well(monkeypatch, symbol, shares):
    """FMP counts twice the US shares of Telefonica Brasil: the count is then from its newest filing."""
    percent, free, count, home, at_home = PAIRS[symbol]
    whole = WholeCount(listed=count, classes=(CountedClass(shares=shares, matched=False),), us_shares=True)
    monkeypatch.setattr(ff, "get_company_shares_service", lambda: SimpleNamespace(
        peek=lambda key: whole if key == symbol else None))
    got = _read(_Fmp(symbol), symbol)
    assert got == {**_rows(symbol)[symbol], "freeFloat": at_home, "outstandingShares": shares,
                   "floatShares": round(shares * at_home / 100)}
    assert ff.remembered_float_row(symbol, DAY) == got == ff.newest_float_row(symbol, dict(got))
    # Without the row at home there is still no percentage, on any count.
    _restart()
    assert ff.newest_float_row(symbol, _rows(symbol)[symbol]) == {
        **_rows(symbol)[symbol], "freeFloat": None, "floatShares": None, "outstandingShares": shares}


def test_a_listed_share_is_not_taken_for_one_traded_over_the_counter():
    """FORTY has the five letters with a Y at the end, and is listed on Nasdaq."""
    assert _read(_Fmp("FORTY"), "FORTY")["freeFloat"] == 62.1905
    assert ff.newest_float_row("FORTY", {**_rows("FORTY")["FORTY"], "freeFloat": 33.0})["freeFloat"] == 62.1905


@pytest.mark.parametrize("symbol", [*PAIRS, *NO_FIGURE])
def test_a_us_row_fmp_has_put_right_is_left_alone(symbol):
    _, about = ff._HOME_LISTING[symbol]
    for percent in (about - 9, about, min(about + 9, 100.0)):
        right = {**_rows(symbol)[symbol], "freeFloat": percent}
        assert ff.newest_float_row(symbol, right) is right


def test_the_list_holds_these_companies_and_no_other():
    assert {s: home for s, (home, _) in ff._HOME_LISTING.items()} == {
        **{s: row[3] for s, row in PAIRS.items()}, **dict.fromkeys(NO_FIGURE)}
    assert all(abs(PAIRS[s][4] - ff._HOME_LISTING[s][1]) < 1 for s in PAIRS)
    assert not set(ff._HOME_LISTING) & set(ff._FLOAT_UNITS), "one row is put right in one way"


@pytest.mark.parametrize("symbol", ["AAPL", "HMC", "BBDO", "CIG-C", "CRESY", "ARM", "9999.HK"])
def test_every_other_row_is_fmps(symbol):
    """Honda: in Japan shares that companies hold in each other are not free either."""
    row = {**_rows("NTES")["NTES"], "symbol": symbol}
    fmp = _Fmp("NTES", **{symbol: row})
    assert asyncio.run(ff.read_float_row(fmp, symbol)) == row and fmp.asked == [symbol]
    assert ff.newest_float_row(symbol, row) is row


# ── the second request ─────────────────────────────────────────────────────────────────


@pytest.fixture
def _ntes():
    return _Fmp("NTES", ntes=_rows("NTES")["NTES"])


def test_the_home_listing_is_read_once_a_day(_ntes):
    for symbol in ("ntes", "NTES", "NTES"):
        assert _read(_ntes, symbol)["freeFloat"] == 54.8361
    assert _ntes.asked == ["ntes", "9999.HK", "NTES", "NTES"]


def test_it_is_read_again_the_next_day(monkeypatch, _ntes):
    _read(_ntes, "NTES")
    _later(monkeypatch, DAY - 60)
    _read(_ntes, "NTES")
    assert _ntes.asked == ["NTES", "9999.HK", "NTES"]
    _later(monkeypatch, 120)
    _ntes.answers["9999.HK"] = {**_ntes.answers["9999.HK"], "freeFloat": 57.0, "date": "2027-01-02 02:18:00"}
    assert _read(_ntes, "NTES")["freeFloat"] == 57.0
    assert _ntes.asked[3:] == ["NTES", "9999.HK"]


@pytest.mark.parametrize("us_row_moves", [True, False])
def test_a_home_row_that_fmp_does_not_touch_for_weeks_stays_good(monkeypatch, us_row_moves):
    """Cadeler's row in Oslo was a month old on January 1. It is read once a day like any other, and does
    not run out after two days."""
    fmp = _Fmp("CDLR", **{"CADLR.OL": {**_rows("CDLR")["CADLR.OL"], "date": "2026-12-01 19:16:40"}})
    for day in range(1, 5):
        if us_row_moves:
            fmp.answers["CDLR"] = {**fmp.answers["CDLR"], "date": f"2027-01-0{day} 16:24:05"}
        for _ in range(3):
            assert _read(fmp, "CDLR")["freeFloat"] == 63.9708
            _later(monkeypatch, 15)
        assert fmp.asked.count("CADLR.OL") == day
        _later(monkeypatch, DAY)


def test_readers_that_come_while_the_us_row_is_on_its_way_ask_once(monkeypatch):
    """The client sends one request for the same question at the same time. The home row can be back first."""
    client, sent, rows = FMPClient(), [], _rows("NTES")

    async def answer(endpoint, params):
        sent.append(params["symbol"])
        await asyncio.sleep(0.02 if params["symbol"] == "9999.HK" else 0.2)
        assert "9999.HK" in sent, "the two are asked for at the same time: no page waits twice"
        return [dict(rows[params["symbol"]])]

    async def reader(after):
        await asyncio.sleep(after)
        return (await ff.read_float_row(client, "NTES"))["freeFloat"]

    async def all_of_them():
        return await asyncio.gather(*(reader(after) for after in (0, 0.01, 0.06, 0.12, 0.3)))

    monkeypatch.setattr(client, "_make_request_impl", answer)
    assert asyncio.run(all_of_them()) == [54.8361] * 5
    assert sorted(sent) == ["9999.HK", "NTES", "NTES"]


def test_a_home_row_that_cannot_be_read_is_a_failed_read(monkeypatch, _ntes):
    """The figure is unknown, and a page that keeps its build for a day does not keep this one. The company's
    share count is known all the same."""
    good, sent = _ntes.answers["9999.HK"], _ntes.answers["NTES"]
    _ntes.answers["9999.HK"] = FAILED
    read = asyncio.run(ff.read_float_row(_ntes, "NTES"))
    assert read.fetch_failed is True and read == {**sent, "freeFloat": None, "floatShares": None} and FAILED == {}
    assert ff.newest_float_row("NTES", read) == read and ff.remembered_float_row("NTES", DAY) is None
    # The next reader asks again at once: a report ordered now keeps what it gets for good.
    _ntes.answers["9999.HK"] = good
    assert _read(_ntes, "NTES")["freeFloat"] == 54.8361 and _ntes.asked == ["NTES", "9999.HK"] * 2
    # Yesterday's stands in, as for any float row, and the page is kept. Not for longer than one more day.
    _ntes.answers["9999.HK"] = FAILED
    _later(monkeypatch, DAY + 60)
    read = asyncio.run(ff.read_float_row(_ntes, "NTES"))
    assert read["freeFloat"] == 54.8361 and not hasattr(read, "fetch_failed")
    _later(monkeypatch, DAY)
    assert asyncio.run(ff.read_float_row(_ntes, "NTES")).fetch_failed is True
    assert ff.newest_float_row("NTES", sent)["freeFloat"] is None


@pytest.mark.parametrize("unfit", UNFIT)
def test_an_answer_that_does_not_fit_the_owners_is_no_failed_read(monkeypatch, _ntes, caplog, unfit):
    """FMP answered: the page is kept, without the figure, and the log tells. A listing FMP has dropped for
    good would else have its company's pages built anew at every opening."""
    good, sent = _ntes.answers["9999.HK"], _ntes.answers["NTES"]
    _ntes.answers["9999.HK"] = unfit
    nothing = {**sent, "freeFloat": None, "floatShares": None}
    read = asyncio.run(ff.read_float_row(_ntes, "NTES"))
    assert read == sent and not hasattr(read, "fetch_failed")
    assert ff.newest_float_row("NTES", read) == nothing
    assert ff.remembered_float_row("NTES", DAY) == nothing, "or Home asks FMP each time"
    # It is asked for again ten minutes later, not by every reader until then.
    _later(monkeypatch, 590)
    read = asyncio.run(ff.read_float_row(_ntes, "NTES"))
    assert read == sent and not hasattr(read, "fetch_failed") and _ntes.asked == ["NTES", "9999.HK", "NTES"]
    assert caplog.text.count("[float-home-refused] NTES") == 1
    _ntes.answers["9999.HK"] = good
    _later(monkeypatch, 20)
    assert _read(_ntes, "NTES")["freeFloat"] == 54.8361 and _ntes.asked[3:] == ["NTES", "9999.HK"]
    assert caplog.text.count("[float-home-refused] NTES") == 1
    # The next day it does not fit again: yesterday's stands in on every screen, for one more day.
    _ntes.answers["9999.HK"] = unfit
    _later(monkeypatch, DAY + 60)
    assert _read(_ntes, "NTES")["freeFloat"] == 54.8361 == ff.newest_float_row("NTES", sent)["freeFloat"]
    _later(monkeypatch, DAY)
    assert asyncio.run(ff.read_float_row(_ntes, "NTES")) == sent and ff.newest_float_row("NTES", sent) == nothing


@pytest.mark.parametrize("home", [FAILED, *UNFIT])
def test_a_us_row_that_fits_the_owners_needs_no_other(_ntes, home):
    """FMP put it right. What comes back for the home listing takes nothing away from it."""
    _ntes.answers.update({"9999.HK": home, "NTES": {**_ntes.answers["NTES"], "freeFloat": 54.9}})
    read = asyncio.run(ff.read_float_row(_ntes, "NTES"))
    assert read == _ntes.answers["NTES"] and not hasattr(read, "fetch_failed")
    assert ff.newest_float_row("NTES", read) == read == ff.remembered_float_row("NTES", DAY)


@pytest.mark.parametrize("home", [{}, _rows("NTES")["9999.HK"], FAILED])
def test_a_us_row_that_cannot_be_read_is_a_failed_read_too(_ntes, home):
    _ntes.answers.update({"NTES": FMPClient.SharesFloatAfterFailure("503"), "9999.HK": home})
    assert asyncio.run(ff.read_float_row(_ntes, "NTES")) is _ntes.answers["NTES"]


def test_every_screen_moves_with_the_home_row(monkeypatch, _ntes):
    """The founder sells 5%. A page from an hour ago holds the percentage of before, beside the same stamp."""
    before = asyncio.run(ff.read_float_row(_ntes, "NTES"))
    ff.newest_float_row("NTES", before)
    _later(monkeypatch, DAY + 60)
    _ntes.answers["9999.HK"] = {**_ntes.answers["9999.HK"], "freeFloat": 59.8}
    now = _read(_ntes, "NTES")
    assert now["freeFloat"] == 59.8 and now["date"] == before["date"]
    for row in (before, dict(now), before, _ntes.answers["NTES"]):
        assert ff.newest_float_row("NTES", row) == now == ff.remembered_float_row("NTES", DAY)


def test_a_row_without_a_percentage(_ntes, caplog):
    sent = {"symbol": "NTES", "outstandingShares": 638_749_280}
    _ntes.answers["NTES"] = sent
    assert _read(_ntes, "NTES") == sent and not caplog.text
    _ntes.answers["NTES"] = {**sent, "freeFloat": 99.99}
    assert _read(_ntes, "NTES") == {**sent, "freeFloat": 54.8361, "floatShares": None}
    # FMP sends 124 such rows, none of these companies so far: what is free without the percentage is wrong too.
    _ntes.answers["NTES"] = {**sent, "freeFloat": None, "floatShares": 638_712_233}
    assert _read(_ntes, "NTES") == {**sent, "freeFloat": 54.8361, "floatShares": None}
    weibo = {**_rows("WB")["WB"], "freeFloat": None}
    assert _read(_Fmp("WB", WB=weibo), "WB") == {**weibo, "floatShares": None}


def test_every_reader_asks_through_the_one_that_knows():
    """A reader that asked FMP itself would have no figure at these companies."""
    app, uses = Path(ff.__file__).parents[1], []
    for path in app.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "get_shares_float" in text or "read_float_row" in text:
            uses += [(path.relative_to(app).as_posix(), getattr(node.func, "attr", getattr(node.func, "id", "")))
                     for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Call)]
    assert {name for name, called in uses if called == "get_shares_float"} == {"services/free_float.py"}
    assert sorted(name for name, called in uses if called == "read_float_row") == [
        "api/v1/endpoints/stocks.py", "api/v1/endpoints/stocks.py",
        "services/agents/ticker_report_data_collector.py", "services/holders_service.py",
        "services/home_dashboard_service.py", "services/stock_overview_service.py"]


# ── every place that shows it ──────────────────────────────────────────────────────────


class _Abroad(_Adr):
    """A foreign company with FMP's two float rows. Institutions hold 20% of it, its founder 1M shares."""

    def __init__(self, symbol, **answers):
        self.fmp = _Fmp(symbol, **answers)
        count = self.fmp.answers[symbol]["outstandingShares"]
        super().__init__(price=110.0, count=count, held=1_000_000)
        self.summary = {**self.summary, "ownershipPercent": 20.0, "numberOf13Fshares": round(0.2 * count)}

    async def get_shares_float(self, t): return await self.fmp.get_shares_float(t)


#: (the insiders on the page, what it read before, the percentage free in the chat)
SHOWN = {"NTES": (45.2, 0.0, 54.84), "VOD": (15.2, 0.0, 84.85), "BUD": (46.6, 12.9, 53.37), "WB": (None, 0.0, None)}


@pytest.mark.parametrize("symbol", SHOWN)
def test_page_overview_report_and_chat_state_one_percentage(monkeypatch, symbol):
    insiders, before, free = SHOWN[symbol]
    fmp = _Abroad(symbol)
    assert before == pytest.approx(100 - fmp.fmp.answers[symbol]["freeFloat"], abs=0.05)
    page = _built(monkeypatch, fmp, symbol)
    card = page.shareholder_breakdown
    assert (card.insiders_percent, card.insiders_unknown) == (insiders or 0.0, insiders is None)
    assert card.institutions_percent == 20.0
    assert card.public_other_percent == pytest.approx(80.0 - (insiders or 0.0), abs=0.06)
    assert fmp.fmp.asked == [symbol, *([PAIRS[symbol][3]] if insiders else [])]

    item = object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(page)
    assert {m.name: m.value for m in item.metrics}["Insider Ownership"] == (f"{insiders:.1f}%" if insiders else "—")
    assert C._ownership_base(page)["outside_float_pct"] == (insiders or None)

    async def nothing(sym): return None

    monkeypatch.setattr(cot, "_load_short_interest", nothing)
    monkeypatch.setattr(cot, "_issuer_profile_flags", nothing)
    _serve(monkeypatch, page)
    for _ in range(2):      # the second time after a restart: the page's stored answer is all there is
        said = asyncio.run(cot.fetch_ownership(symbol))
        assert said["float"].get("free_float_percent") == (free and pytest.approx(free, abs=0.01))
        assert said["institutions"].get("insiders_percent") == (insiders and pytest.approx(insiders, abs=0.06))
        _restart()


@pytest.mark.parametrize("home,lost", [(FAILED, ["Shares float"]), ({}, []), ({"freeFloat": 70.0}, [])])
def test_only_a_page_built_after_a_failed_read_is_not_kept(monkeypatch, home, lost):
    fmp = _Abroad("NTES", **{"9999.HK": home})
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    service = _wired(fmp)
    service.corporate_actions = _DailyLook([])
    page, degraded = asyncio.run(service._build_holders("NTES"))
    assert degraded == lost and page.shareholder_breakdown.insiders_unknown is True


@pytest.mark.parametrize("home", [None, {}, FAILED])
def test_the_share_count_does_not_go_with_the_home_row(monkeypatch, home):
    """Overview and the price poll show the count of FMP's US row, whatever the other request brings."""
    fmp = _Fmp("NTES", **({} if home is None else {"9999.HK": home}))
    quote = {"symbol": "NTES", "name": "NetEase", "price": 110.0, "marketCap": 110.0 * 638_749_280}
    shown = _key_stats("NTES", asyncio.run(ff.read_float_row(fmp, "NTES")), 7_005_334, quote)
    assert shown["Shares Outstanding"] == "638.75M"
    assert shown["Free Float"] == ("350.27M" if home is None else "—")

    async def answer(value=None, *args, **kwargs): return value

    monkeypatch.setattr(stocks, "get_fmp_client", lambda: SimpleNamespace(
        get_income_statement=lambda *a, **k: answer([]), get_shares_float=fmp.get_shares_float,
        get_company_profile=lambda *a: answer({"symbol": "NTES", "currency": "USD"})))
    monkeypatch.setattr(stocks, "price_source", lambda: SimpleNamespace(get_quote=lambda t: answer(dict(quote))))
    monkeypatch.setattr(stocks, "get_delisted", lambda *a, **k: answer())
    monkeypatch.setattr(stocks, "get_stock_overview_service", lambda: SimpleNamespace(
        quote_valuation=lambda *a, **k: answer({})))
    assert asyncio.run(stocks.get_stock_quote("NTES"))["shares_outstanding"] == 638_749_280


@pytest.mark.parametrize("symbol,shorted,percent,free", [
    ("VIV", 7_058_232, 2.0, "352.89M"),      # it read 0.45% of 1.58B
    ("NTES", 7_005_334, 2.0, "350.27M"),     # and 1.10% of 638.71M
    ("ZTO", 7_478_885, None, "—"),
])
def test_short_interest_is_a_share_of_what_is_free(monkeypatch, symbol, shorted, percent, free):
    fmp = _Fmp(symbol)
    row = asyncio.run(ff.read_float_row(fmp, symbol))
    quote = {"symbol": symbol, "name": symbol, "price": 12.42, "changesPercentage": 1.0,
             "marketCap": 12.42 * row["outstandingShares"]}
    _restart()
    shown = _key_stats(symbol, row, shorted, quote)
    assert (shown["Short % of Float"], shown["Free Float"]) == (
        "N/A" if percent is None else f"{percent:.2f}%", free)
    _restart()
    stands_in = asyncio.run(_fallback(monkeypatch, quote, fmp.answers.get, _short(shorted)))
    assert stands_in.get("short_percent_float") == percent
    assert stands_in.get("percent_insiders") == (
        None if percent is None else pytest.approx(100 - PAIRS[symbol][4], abs=1e-3))
    _restart()
    home = _home(monkeypatch, {symbol: _short(shorted)}, fmp.answers, [quote])
    for _ in range(2):
        assert asyncio.run(_home_rows(home)) == ([] if percent is None else [(symbol, percent)])
    assert home.fmp.reads == [symbol, *([PAIRS[symbol][3]] if percent else [])]


def test_home_asks_again_after_a_failed_home_row(monkeypatch):
    answers = {**_rows("VIV"), "VIVT3.SA": FAILED}
    quote = {"symbol": "VIV", "name": "VIV", "price": 12.42, "changesPercentage": 1.0, "marketCap": 3.97e10}
    home = _home(monkeypatch, {"VIV": _short(7_058_232)}, answers, [quote])
    assert asyncio.run(_home_rows(home)) == []
    answers.update(_rows("VIV"))
    assert asyncio.run(_home_rows(home)) == [("VIV", 2.0)]
    assert home.fmp.reads == ["VIV", "VIVT3.SA"] * 2
