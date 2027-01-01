"""Whole-app check 2026-12-27: one insider sale counted three times.

Neos Partners and its affiliates sold 43,650,000 Forgent (FPS) shares on 2026-07-06. The group is
too large for one Form 4, so it filed three on 2026-07-08, and FMP names the same first owner on
each. The app added them up: 131M shares and $6.2B shown for a $2.1B sale.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.services._insider_buys_common import extract_insider_buys
from app.services._insider_common import (
    distinct_trades,
    drop_copied_filings,
    supersede_form4_amendments,
)
from app.services.signals_service import _extract_ceo_buys


def _url(accession: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/2080126/{accession.replace('-', '')}/{accession}-index.htm"


def _row(accession="0001193125-26-298788", **over):
    row = {"symbol": "FPS", "companyCik": "0002080126", "reportingCik": "0001823018",
           "reportingName": "Neos Partners, LP", "typeOfOwner": "10 percent owner",
           "transactionDate": "2026-07-06", "filingDate": "2026-07-08", "transactionType": "S-Sale",
           "acquisitionOrDisposition": "D", "formType": "4", "directOrIndirect": "I",
           "securityName": "Class A Common Stock", "securitiesTransacted": 43_650_000, "price": 47.25,
           "securitiesOwned": 83_355_094, "url": _url(accession) if accession else None}
    row.update(over)
    return row


_THREE = ["0001193125-26-298788", "0001193125-26-298789", "0001193125-26-298798"]


def _shares(rows):
    return sum(r["securitiesTransacted"] for r in rows)


# ── one filer's copies in several filings ───────────────────────────────────────────────

def test_forgents_sale_is_one_sale():
    rows = [_row(a) for a in _THREE]
    for count in (drop_copied_filings, distinct_trades, supersede_form4_amendments):
        out = count(rows)
        assert _shares(out) == 43_650_000 and out[0] is rows[0], count.__name__


def test_the_same_line_twice_on_one_filing_is_two_fills():
    rows = [_row(), _row()]
    assert drop_copied_filings(rows) == rows
    assert _shares(distinct_trades(rows)) == 87_300_000


def test_of_a_repeated_line_the_filing_with_the_most_fills_is_kept():
    rows = [_row(_THREE[0]), _row(_THREE[1]), _row(_THREE[1]), _row(_THREE[2])]
    out = drop_copied_filings(rows)
    assert [r["url"] for r in out] == [_url(_THREE[1])] * 2


@pytest.mark.parametrize("over", [
    {"securitiesOwned": 39_705_094},        # another balance: a later fill of the same size
    {"securitiesOwned": None},              # no balance: cannot be matched
    {"securitiesOwned": "n/a"},
    {"securitiesTransacted": 43_650_001},
    {"price": 47.26},
    {"price": None},
    {"transactionDate": "2026-07-07"},
    {"filingDate": "2026-07-09"},           # another day: `supersede_form4_amendments` decides
    {"transactionType": "P-Purchase"},
    {"securityName": "Class B Common Stock"},
    {"directOrIndirect": "D"},
    {"formType": "4/A"},
    {"reportingCik": "0001999999", "reportingName": "Another Holder"},
    {"companyCik": "0000000001"},
    {"url": None},                          # which filing is not known
    {"url": "  "},
    {"url": 7},
])
def test_any_difference_keeps_both_lines(over):
    rows = [_row(_THREE[0]), _row(_THREE[1], **over)]
    assert drop_copied_filings(rows) == rows


@pytest.mark.parametrize("over", [
    {"securityName": " class a  COMMON stock "},
    {"directOrIndirect": "i"},
    {"companyCik": "2080126"},              # the CIK with and without its zeros
    {"securitiesTransacted": "43650000"},
    {"price": "47.25"},
])
def test_the_same_line_written_differently_is_still_a_copy(over):
    assert len(drop_copied_filings([_row(_THREE[0]), _row(_THREE[1], **over)])) == 1


@pytest.mark.parametrize("balance", [None, "n/a", float("nan")])
def test_lines_that_all_lack_a_balance_are_never_matched(balance):
    """Without the balance after it, two equal fills of one day look like a copy."""
    rows = [_row(a, securitiesOwned=balance) for a in _THREE]
    assert drop_copied_filings(rows) == rows


def test_an_address_without_a_filing_number_is_compared_whole():
    a, b = {"url": "https://example.test/a"}, {"url": "https://example.test/b"}
    assert len(drop_copied_filings([_row(**a), _row(**b)])) == 1
    assert len(drop_copied_filings([_row(**a), _row(**a)])) == 2


def test_order_and_identity_are_kept_and_odd_rows_pass_or_drop_quietly():
    other = _row("0001193125-26-300000", reportingCik="0000000009", reportingName="A Director",
                 securitiesTransacted=10, securitiesOwned=5)
    grant = _row("0001193125-26-300001", securitiesTransacted=0)
    rows = [other, _row(_THREE[2]), None, "x", grant, _row(_THREE[0]), _row(_THREE[1])]
    out = drop_copied_filings(rows)
    assert [id(r) for r in out] == [id(rows[0]), id(rows[1]), id(rows[4])]
    for junk in (None, {}, "rows", 5, [], ()):
        assert drop_copied_filings(junk) == []
    assert distinct_trades(None) == []


@pytest.mark.parametrize("corrected", [1, 3], ids=["one-correction", "a-correction-per-copy"])
def test_a_correction_replaces_the_sale_and_none_of_its_copies_stay(corrected):
    fixed = [_row(f"0001193125-26-31000{i}", formType="4/A", filingDate="2026-07-20",
                  securitiesTransacted=43_000_000, securitiesOwned=84_005_094)
             for i in range(corrected)]
    for rows in (fixed + [_row(a) for a in _THREE], [_row(a) for a in _THREE] + fixed):
        out = supersede_form4_amendments(rows)
        assert [(r["formType"], r["securitiesTransacted"]) for r in out] == [("4/A", 43_000_000)]


def test_a_correction_of_one_line_leaves_the_other_lines_once():
    other = dict(securitiesTransacted=1_000, securitiesOwned=83_354_094)
    rows = [_row(a) for a in _THREE] + [_row(a, **other) for a in _THREE] + [
        _row("0001193125-26-310000", formType="4/A", filingDate="2026-07-20",
             securitiesTransacted=43_000_000)]
    out = supersede_form4_amendments(rows)
    assert sorted(r["securitiesTransacted"] for r in out) == [1_000, 43_000_000]


# ── several people, one line ────────────────────────────────────────────────────────────

def _person(name, cik, own, accession, **over):
    return _row(accession, symbol="ALAB", companyCik="0001736297", reportingName=name,
                reportingCik=cik, typeOfOwner="officer", directOrIndirect=own,
                transactionDate="2025-09-15", filingDate="2025-09-17",
                securitiesTransacted=20_000, price=231.4, securitiesOwned=1_250_000, **over)


@pytest.mark.parametrize("people,trades", [
    # Two founders with equal stakes, each on a filing of their own: two sales.
    ([("Mohan", "1", "D", "0001-A"), ("Gajendra", "2", "D", "0001-B")], 2),
    # The same two named on ONE filing report one sale.
    ([("Trust", "1", "D", "0001-A"), ("Trustee", "2", "D", "0001-A")], 1),
    # A fund that holds the shares and the person behind it.
    ([("Fund", "1", "D", "0001-A"), ("Manager", "2", "I", "0001-B")], 1),
    ([("Manager", "1", "I", "0001-A"), ("Partner", "2", "I", "0001-B")], 1),
    # Three founders, one of whom also signs for a trust.
    ([("A", "1", "D", "0001-A"), ("B", "2", "D", "0001-B"), ("C", "3", "D", "0001-C"),
      ("C Trust", "4", "I", "0001-C")], 3),
    # Which filing it was is not known: never counted as a second trade.
    ([("A", "1", "D", "0001-A"), ("B", "2", "D", "")], 1),
])
def test_equal_lines_of_several_people(people, trades):
    rows = [dict(_person(name, cik, own, None), url=f"https://sec.test/{filing}" if filing else None)
            for name, cik, own, filing in people]
    out = distinct_trades(rows)
    assert len(out) == trades
    assert out[0] is rows[0]
    assert distinct_trades(list(out)) == out, "running it twice changes nothing"


def test_a_filer_who_reports_direct_and_indirect_is_not_a_second_owner():
    """Oklo: one person's line comes as D and as I; that alone never makes two trades."""
    rows = [dict(_person("A", "1", own, None), url=f"https://sec.test/{f}")
            for own, f in (("D", "1"), ("I", "1"))]
    rows.append(dict(_person("B", "2", "D", None), url="https://sec.test/2"))
    assert {r["reportingName"] for r in distinct_trades(rows)} == {"A"}


# ── the two lists that read rows themselves ─────────────────────────────────────────────

def _ceo_buy(accession):
    return _row(accession, symbol="KEY", companyCik="0000091576", reportingName="GORMAN CHRISTOPHER M",
                reportingCik="0001184621", typeOfOwner="director, officer: Chairman, CEO & President",
                transactionType="P-Purchase", acquisitionOrDisposition="A", directOrIndirect="D",
                securityName="Common Shares", securitiesTransacted=25_000, price=21.5,
                securitiesOwned=900_000, transactionDate="2026-12-10", filingDate="2026-12-11")


def test_a_copied_ceo_purchase_counts_once_on_the_home_card():
    now = datetime(2026, 12, 28, tzinfo=timezone.utc)
    one = _extract_ceo_buys([_ceo_buy(_THREE[0])], now=now)
    assert one, "the row must count at all, or this test proves nothing"
    copied = _extract_ceo_buys([_ceo_buy(a) for a in _THREE], now=now)
    assert [b.dollars for b in copied] == [b.dollars for b in one]
    fills = _extract_ceo_buys([_ceo_buy(_THREE[0])] * 2, now=now)
    assert sum(b.dollars for b in fills) == pytest.approx(2 * sum(b.dollars for b in one))


def test_a_copied_purchase_counts_once_in_the_posts():
    from datetime import date
    window = dict(window_start=date(2026, 12, 1), window_end=date(2026, 12, 28),
                  roles=("ceo",))
    one = extract_insider_buys([_ceo_buy(_THREE[0])], **window)
    assert one, "the row must count at all, or this test proves nothing"
    copied = extract_insider_buys([_ceo_buy(a) for a in _THREE], **window)
    assert [b.shares for b in copied] == [b.shares for b in one]


# ── the Holders tab's own list of insiders, without the people who have left ────────────────

def _holders_sheet(monkeypatch, rows, issuer="0000050863"):
    """The Top 10 Insiders of a REAL `_build_holders` run on `rows`."""
    import asyncio

    from app.services import holders_service as hs
    from tests._price_fakes import PriceFromFMPFake
    from tests.test_chat_ownership_tool import _Supabase
    from tests.test_report_score_bugs_2026_11_05 import _HoldersFmp

    for name, value in (("_cache", {}), ("_inflight", {}), ("_background_tasks", set())):
        monkeypatch.setattr(hs, name, value)

    class _Fmp(_HoldersFmp):
        async def get_stock_price_quote(self, t):
            return {"price": 20.0}

        async def get_institutional_ownership_summary(self, t):
            return {"cik": issuer}

    class _Source:
        async def get_split_rows(self, *a, **k):
            return []

        async def get_running_split_rows(self, *a, **k):
            return []

        async def get_unusual_split_rows(self, *a, **k):
            return [], []

        async def has_unclassified_adjustment(self, *a, **k):
            return False

    svc = object.__new__(hs.HoldersService)
    svc.fmp = _Fmp(rows, {"symbol": "INTC", "cik": issuer})
    svc.price, svc.corporate_actions, svc.supabase = PriceFromFMPFake(svc.fmp), _Source(), _Supabase()
    response, _ = asyncio.run(svc._build_holders("INTC"))
    return [i.name for i in response.shareholder_breakdown.top_10_owners.insiders]


def test_the_holders_tab_drops_who_has_left_like_the_report(monkeypatch):
    """Intel, 2026-12-27: Patrick Gelsinger as CEO beside Lip-Bu Tan. One rule for both screens."""
    from tests.test_app_check_2026_12_28_report_people import INTEL

    rows = [dict(r, companyCik="0000050863") for r in INTEL]
    names = _holders_sheet(monkeypatch, rows)
    assert not any("Gelsinger" in n for n in names), names
    assert any("Tan" in n for n in names) and any("Zinsner" in n for n in names), names
    # Without a successor on file he stays: a last balance alone never removes anybody.
    alone = [r for r in rows if "Tan" not in r["reportingName"]]
    assert any("Gelsinger" in n for n in _holders_sheet(monkeypatch, alone))
