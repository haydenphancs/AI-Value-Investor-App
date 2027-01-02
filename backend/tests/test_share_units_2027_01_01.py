"""One company counted in two kinds of share (2027-01-01).

Mizuho's page said "Insiders 80.0%" and "1,805 shares at $86929.24". FMP counts the bank's free float in
ordinary shares and the bank itself in US shares, five of which are one ordinary share; eleven more
companies had that mistake in one form or the other. And the bank files what all the shares of a line were
worth where the price of one belongs: each was worth $48.16.

Hermetic: FMP's rows and the filed lines as they were on January 1, 2027, and fakes.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.integrations.fmp import FMPClient
from app.services import _insider_common as common
from app.services import chat_ownership_tool as cot
from app.services import corporate_actions_service as cas
from app.services import free_float as ff
from app.services import ownership_snapshot_service as oss
from app.services.agents import ticker_report_data_collector as C
from test_app_check_2026_12_28_short_interest import (
    _fallback, _home, _home_rows, _page as _key_stats, _short)
from test_app_check_2026_12_31_ownership import _day, _filed
from test_chat_ownership_blocks import _serve
from test_holders_institutional_plausibility import _wired
from test_ownership_of_todays_company_2026_12_31 import (  # noqa: F401 (the fixture is used by every test)
    _Adr, _DailyLook, _no_split_memory, _report)

NAN = float("nan")

# ── the float, in the shares the company is counted in ─────────────────────────────────

#: FMP's rows of January 1, 2027: its percentage, the free shares, all shares. Then the percentage in
#: FMP's own row of the home listing (DoubleDown has none: what its two large holders leave), and ours.
FMP_ROWS = {
    "BBAR": (99.9998, 204_236_258, 204_236_667, 33.86, 33.33),
    "BP": (16.66663, 429_284_583, 2_575_712_613, 97.76, 100.0),
    "CCU": (65.1879773641892, 120_435_766, 184_751_500, 32.60, 32.59),
    "DDI": (1.1969502016408953, 593_120, 49_553_440, 25.93, 23.94),
    "FANUY": (49.9925167589108, 924_774_676, 1_849_826_206, 93.15, 99.99),
    "KEP": (95.23401, 1_222_736_138, 1_283_928_000, 47.61, 47.62),
    "MFG": (19.997200912403873, 2_437_621_150, 12_189_811_785, 94.39, 99.99),
    "MNSO": (93.76455, 291_372_938, 310_749_581, 27.53, 23.44),
    "SIM": (43.82048546439787, 72_699_500, 165_903_000, 15.80, 14.61),
    "SKM": (38.35133425991369, 147_901_162, 385_648_025, 69.07, 69.03),
    "TME": (72.83979008896752, 1_090_794_438, 1_497_525_510, 35.31, 36.42),
}
ZHIHU = (33.3, 26_053_181, 78_237_781, 58.19, None)


def _row(symbol, percent=None, free=None, count=None, date="2027-01-01 05:16:25"):
    if percent is None:
        percent, free, count, *_ = {**FMP_ROWS, "ZH": ZHIHU}[symbol]
    return {"symbol": symbol, "date": date, "freeFloat": percent, "floatShares": free, "outstandingShares": count}


@pytest.mark.parametrize("symbol", FMP_ROWS)
def test_the_float_is_counted_in_the_shares_of_the_company(symbol):
    percent, free, count, home, ours = FMP_ROWS[symbol]
    sent = _row(symbol)
    got = ff.newest_float_row(symbol.lower(), sent)
    assert abs(percent - home) > 20 and round(got["freeFloat"], 2) == ours == pytest.approx(home, abs=7)
    assert got["floatShares"] == pytest.approx(got["freeFloat"] / 100 * count, rel=1e-4)
    assert got["outstandingShares"] == count and got["date"] == sent["date"]
    assert sent == _row(symbol), "the caller's row is its own"
    # Home reads it from the memory, and the page's stored row comes back through the chat.
    assert ff.remembered_float_row(symbol, 86_400) == got
    assert ff.newest_float_row(symbol, {**got, "date": "2027-01-01"}) == got
    assert ff.newest_float_row(symbol, dict(got)) == got == ff.remembered_float_row(symbol, 86_400)


@pytest.mark.parametrize("symbol", [*FMP_ROWS, "ZH"])
def test_a_row_fmp_has_put_right_is_left_alone(symbol):
    _, _, count, home, _ = {**FMP_ROWS, "ZH": ZHIHU}[symbol]
    for percent in (home - 5, home, min(home + 5, 100.0)):
        right = _row(symbol, percent, round(count * percent / 100), count)
        assert ff.newest_float_row(symbol, right) is right


def test_a_float_that_fits_nothing_is_no_figure():
    """Zhihu, three to one: 33.3% by FMP's row, so 99.9% in one unit, and 58.2% in Hong Kong."""
    got = ff.newest_float_row("ZH", _row("ZH"))
    assert (got["freeFloat"], got["floatShares"], got["outstandingShares"]) == (None, None, 78_237_781)
    # Nor is a row that has moved away from both: the company has changed, and nobody has looked.
    assert ff.newest_float_row("KEP", _row("KEP", 20.0, 256_785_600, 1_283_928_000))["freeFloat"] is None


@pytest.mark.parametrize("symbol,percent,shown", [
    ("ADDYY", 46.30954, False), ("RHHBY", 10.137, False), ("BMWYY", 50.4, False),      # over the counter
    ("BASFY", 94.96063, True), ("TCEHY", 100.0, True), ("NSRGY", 50.6, True),
    ("CRESY", 50.44467, True), ("RYAAY", 12.0, True),  # on Nasdaq, as FORTY (test_large_owners_at_home_2027_01_01)
    ("DRD", 49.946277651001175, True),                # a US share of ten, and half of it really is free
    ("SONY", 40.0, True), ("EBAY", 5.0, True), ("BRK-B", 20.0, True), ("ACMEYY", 20.0, True), ("7203.T", 30.0, True),
])
def test_an_over_the_counter_share_with_little_free_is_not_believed(symbol, percent, shown):
    """Adidas, Roche and BMW are one half, one eighth and one third of a share each, and FMP's row does
    not say what it counts."""
    row = _row(symbol, percent, 1e6 * percent, 1e8)
    got = ff.newest_float_row(symbol, row)
    assert (got is row) if shown else (got == {**row, "freeFloat": None, "floatShares": None})


@pytest.mark.parametrize("row", [{}, {"freeFloat": None, "floatShares": None}, {"freeFloat": NAN, "floatShares": NAN},
                                 {"freeFloat": 0, "floatShares": 0}, {"freeFloat": "n/a"}, {"outstandingShares": 5}])
def test_a_row_without_a_percentage_is_the_callers_own(row):
    assert ff.newest_float_row("MFG", row) is row and ff.remembered_float_row("MFG", 86_400) is None


def test_a_failed_read_is_still_seen_as_one():
    """The page keeps no answer for a day whose float could not be read."""
    failed = FMPClient.SharesFloatAfterFailure()
    assert ff.newest_float_row("MFG", failed) is failed and failed.fetch_failed is True


def test_a_percentage_without_a_count_keeps_it_so():
    got = ff.newest_float_row("MFG", {"freeFloat": 19.9972, "floatShares": None})
    assert (got["freeFloat"], got["floatShares"]) == (pytest.approx(99.986), None)


def test_a_percentage_rounded_up_is_all_of_it():
    """More than 100% is no reading for the page: it would say "—"."""
    assert ff.newest_float_row("MFG", _row("MFG", 20.004, 2_438_449_949, 12_189_811_785))["freeFloat"] == 100.0


# ── every place that shows it ──────────────────────────────────────────────────────────


class _Abroad(_Adr):
    """A foreign company with FMP's own float row. Institutions hold 70% of it, the founder 1M shares."""

    def __init__(self, symbol, trades=(), **more):
        self.row = _row(symbol)
        super().__init__(price=9.62, count=self.row["outstandingShares"], held=1_000_000, **more)
        self.trades = [*self.trades, *trades]

    async def get_shares_float(self, t): return dict(self.row)


def _built(monkeypatch, fmp, symbol):
    """The ownership page of ``symbol``, built from FMP's answers."""
    monkeypatch.setattr(cas, "get_fmp_client", lambda: fmp)
    service = _wired(fmp)
    service.corporate_actions = _DailyLook([])
    page, degraded = asyncio.run(service._build_holders(symbol))
    json.dumps(page.model_dump(), allow_nan=False)
    assert degraded == []
    return page


#: (the insiders' percentage on the page, what it read before, the free float in the chat)
SHOWN = {"MFG": (0.0, 80.0, 99.99), "CCU": (67.4, 34.8, 32.59), "DDI": (76.1, 98.8, 23.94), "ZH": (None, 66.7, None)}


@pytest.mark.parametrize("symbol", SHOWN)
def test_page_overview_report_and_chat_state_one_percentage(monkeypatch, symbol):
    insiders, before, free = SHOWN[symbol]
    page = _built(monkeypatch, _Abroad(symbol), symbol)
    card = page.shareholder_breakdown
    assert before == pytest.approx(100 - _row(symbol)["freeFloat"], abs=0.05)
    assert (card.insiders_percent, card.insiders_unknown) == (insiders or 0.0, insiders is None)
    assert card.institutions_percent == 70.0
    assert card.public_other_percent == pytest.approx(max(0.0, 30.0 - (insiders or 0.0)), abs=0.06)

    item = object.__new__(oss.OwnershipSnapshotService)._compute_from_holders(page)
    shown = {m.name: m.value for m in item.metrics}
    assert shown["Insider Ownership"] == (f"{insiders:.1f}%" if insiders else "—"), "it draws no 0%"
    assert C._ownership_base(page)["outside_float_pct"] == (insiders or None)

    async def nothing(sym): return None

    monkeypatch.setattr(cot, "_load_short_interest", nothing)
    monkeypatch.setattr(cot, "_issuer_profile_flags", nothing)
    _serve(monkeypatch, page)
    said = asyncio.run(cot.fetch_ownership(symbol))
    if insiders is None:
        assert not {"insiders_percent", "public_and_other_percent"} & set(said["institutions"])
        assert "free_float_percent" not in said["float"] and "100 minus" not in json.dumps(said)
    else:
        assert said["institutions"]["insiders_percent"] == pytest.approx(insiders, abs=0.06)
        assert said["float"]["free_float_percent"] == pytest.approx(free, abs=0.01)


@pytest.mark.parametrize("symbol,shorted,percent,free", [
    ("MFG", 24_376_212, 0.2, "12.19B"),      # it read 1.00% of 2.44B
    ("CCU", 1_204_358, 2.0, "60.22M"),       # and 1.00% of 120.44M
    ("ZH", 260_532, None, "—"),
])
def test_short_interest_is_a_share_of_that_float(monkeypatch, symbol, shorted, percent, free):
    row, quote = _row(symbol), {"symbol": symbol, "name": symbol, "price": 9.62, "changesPercentage": 1.0,
                                "marketCap": 9.62 * _row(symbol)["outstandingShares"]}
    shown = _key_stats(symbol, row, shorted, quote)
    assert (shown["Short % of Float"], shown["Free Float"]) == (
        "N/A" if percent is None else f"{percent:.2f}%", free)
    stands_in = asyncio.run(_fallback(monkeypatch, quote, row, _short(shorted)))
    assert stands_in.get("short_percent_float") == percent
    assert stands_in.get("percent_insiders") == (
        None if percent is None else pytest.approx(100 - ff.newest_float_row(symbol, row)["freeFloat"], abs=1e-3))
    ff._rows.clear()
    home = _home(monkeypatch, {symbol: _short(shorted)}, {symbol: row}, [quote])
    for _ in range(2):
        assert asyncio.run(_home_rows(home)) == ([] if percent is None else [(symbol, percent)])
    assert home.fmp.reads == [symbol], "a refused row is remembered too, or Home asks FMP each time"


# ── a line filed with what all its shares were worth ───────────────────────────────────

#: Mizuho's lines of 2026, as filed: (shares, the amount where the price of one belongs).
JULY = [(1805, 86929.24), (526, 25332.29), (526, 25332.29), (8190, 394432.41), (2642, 127239.37), (2505, 120641.41),
        (2422, 116644.11), (2114, 101810.76), (1598, 76960.07), (1228, 59140.78), (1228, 59140.78), (1038, 49990.33),
        (445, 21431.31)]
JUNE = [(682, 30768.37), (420, 18948.26), (312, 14075.85), (288, 12993.09), (264, 11910.34)]


def _line(day, shares, price, kind="D-Return", who="Return Rita", security="Common Stock", acquired="D"):
    return {**_filed(who, day, 50_000, price, "Officer", kind), "securitiesTransacted": shares,
            "securityName": security, "acquisitionOrDisposition": acquired}


def _closes(**by_day):
    return common.close_lookup((day.strip("d").replace("_", "-"), close) for day, close in by_day.items())


def test_mizuhos_amounts_become_the_price_of_a_share():
    rows = [_line("2026-07-01", *line) for line in JULY] + [_line("2026-06-01", *line) for line in JUNE]
    filed = [dict(row) for row in rows]
    got = common.prices_per_share(rows, _closes(d2026_07_01=9.80, d2026_06_01=9.03), "MFG", 0.2)
    assert [round(row["price"], 2) for row in got] == [48.16] * 13 + [45.11] * 5
    for row, before in zip(got, filed):
        assert row["securitiesTransacted"] * row["price"] == pytest.approx(before["price"]), "the same dollars"
        assert {**row, "price": before["price"]} == before
    assert rows == filed, "the rows handed in are not changed"


def test_a_count_filed_below_zero_is_a_count():
    (got,) = common.prices_per_share(
        [_line("2026-07-01", -1805, 86929.24)], _closes(d2026_07_01=9.80), "MFG", 0.2)
    assert got["price"] == pytest.approx(48.16, abs=0.001)


@pytest.mark.parametrize("shares,price,close,ratio,symbol,security", [
    (1805, 48.16, 9.80, 0.2, "MFG", "Common Stock"),                  # a price
    (1805, 86929.24, None, 0.2, "MFG", "Common Stock"),               # no close that day
    (1805, 86929.24, 9.80, None, "MFG", "Common Stock"),              # nobody knows what the US share is,
    (1805, 1805 * 9.80, 9.80, None, "ACME", "Common Stock"),          # also where one for one would fit
    (1805, 86929.24, 9.80, 1.0, "ACME", "Common Stock"),              # five times that close: no explanation
    (40, 40 * 48.16, 9.80, 0.2, "MFG", "Common Stock"),               # few shares: it could be a 40-for-1
    (6, 861.87, 172.37, 1.0, "NOW", "Common Stock"),                  # ServiceNow before its 5-for-1
    (519, 664.16, 19.02, 1.0, "RJET", "Common Stock"),                # Republic Airways, 35 for one
    (4512, 2213.37, 241.16, 1.0, "KLAC", "Common Stock"),             # KLA, ten for one
    (519, 1500.0, 19.02, 1.0, "ACME", "Common Stock"),                # one for eighty: no split says so
    (1500, 700_500.0, 467.0, 1.0, "BRK-B", "Class A Common Stock"),   # one Class A is 1,500 Class B
    (1805, 0.0, 9.80, 0.2, "MFG", "Common Stock"), (1805, None, 9.80, 0.2, "MFG", "Common Stock"),
    (1805, NAN, 9.80, 0.2, "MFG", "Common Stock"), (0, 86929.24, 9.80, 0.2, "MFG", "Common Stock"),
    (None, 86929.24, 9.80, 0.2, "MFG", "Common Stock"),
])
def test_every_other_price_stays_as_filed(shares, price, close, ratio, symbol, security):
    row = _line("2026-07-01", shares, price, security=security)
    (got,) = common.prices_per_share(
        [row], _closes(**({"d2026_07_01": close} if close else {})), symbol, ratio)
    assert got is row


def test_a_class_a_line_filed_with_its_total_is_read_in_its_own_class():
    row = _line("2026-07-01", 200, 200 * 701_000.0, security="Class A Common Stock")
    (got,) = common.prices_per_share([row], _closes(d2026_07_01=467.0), "BRK-B")
    assert got["price"] == pytest.approx(701_000.0)


def test_the_page_shows_what_one_share_was_worth(monkeypatch):
    fmp = _Abroad("MFG", trades=[_line(_day(30), 1805, 1805 * 48.16), _line(_day(30), 200, 9_500.0, who="Gwen Gift"),
                                 _line(_day(500), 1805, 86929.24, who="Olden Olga")])
    fmp.traded[_day(30)] = 9.80
    page = _built(monkeypatch, fmp, "MFG")
    told = {a.name: (a.change_in_millions, a.price_at_transaction)
            for a in page.recent_activities.insider_activities.activities}
    assert told == {"Rita Return": (-0.001805, 48.16), "Gift Gwen": (-0.0002, 47.5)}
    # What somebody holds since an older filing stays theirs.
    assert {"Olga Olden", "Rita Return"} <= {i.name for i in page.shareholder_breakdown.top_10_owners.insiders}


@pytest.mark.parametrize("ratio", [1, 10])
def test_a_purchase_filed_with_its_total_is_counted_once(monkeypatch, ratio):
    """Terra Property Trust, 2020: 49,428 shares "at $400,000", so $8.09 each. Multiplied again it is a
    purchase of $19.8 billion, for the chart's verdict, the chat and the paid report."""
    others = [(ago, 8.2, 8.2 * ratio) for ago in (20, 50, 90)] if ratio > 1 else []      # Sue's tell the ratio
    fmp = _Adr(others, price=8.2 * ratio, count=20e6, held=1_000, adr=ratio > 1)
    fmp.trades.append(_line(_day(30), 49_428, 400_000.0, "P-Purchase", acquired="A"))
    fmp.traded[_day(30)] = 8.2 * ratio
    page = _built(monkeypatch, fmp, "ACME")
    (bought,) = [a for a in page.recent_activities.insider_activities.activities if a.name == "Rita Return"]
    assert (bought.transaction_type, bought.price_at_transaction) == ("Informative Buy", 8.09)
    assert page.insider_data.summary.net_flow_usd_millions == pytest.approx(0.4, abs=0.001)
    told = {p["name"]: p["latest_transaction"] for p in cot._insiders_block(page.ownership_detail)["people"]}
    assert "$8.09" in told["Rita Return"], told
    for held in (page, None):
        report = _report(monkeypatch, fmp, held, adr=ratio > 1)
        buys = report.insider_data_partial["transactions"][0]
        assert (buys["count"], buys["shares"], buys["value"]) == (1, "49K", "$400K")
