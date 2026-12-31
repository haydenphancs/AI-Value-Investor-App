"""Key Management (2026-12-20): 13D/13G filings used only while they still describe the holder.

Production showed Gordon Moore (INTC) and J.R. Simplot (MU) as today's Top Holders from filings
two decades old, RKLB's CEO listed twice with two share counts, names filed first-name first
printed backwards, and CFOs missing from a table ordered CEO, CFO, COO. Pure functions.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.schemas.ticker_report import KeyManagementResponse
from app.services.agents import ticker_report_data_collector as C

TODAY = date(2026, 12, 20)
OUT = 1_000_000_000


def _f(name, shares, pct, day="2026-02-14", **extra):
    # `cik` is the ISSUER's on FMP's real rows: the same on every holder's filing.
    return {"cik": "0001326801", "typeOfReportingPerson": "IN", "soleVotingPower": shares,
            "percentOfClass": pct, "filingDate": day, "nameOfReportingPerson": name, **extra}


def _r(owner, title, shares):
    return {"owner": owner, "display_name": owner, "title": title, "typeOfOwner": title,
            "numberOfShares": shares}


def _km(roster, filings, out=OUT, price=10.0, today=TODAY, symbol="X"):
    km = C._build_key_management(roster, {"ceo": "Ann Lee"}, price, beneficial_owners=filings,
                                 shares_outstanding=out, symbol=symbol, today=today)
    KeyManagementResponse.model_validate({**km, "ownership_insight": "x"})
    return km


ROSTER = [_r("Ann Lee", "officer: Chief Executive Officer", 2_000_000)]


# ── which filing counts ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("day,listed", [
    ("2001-02-14", False), ("2024-12-19", False), ("2024-12-20", True), ("2026-12-18", True),
    (None, False), ("", False), ("not a date", False), (20260214, False),
    ("2099-01-01", False),                        # mistyped future date is no proof of age
])
def test_an_unlisted_filer_needs_a_recent_date(day, listed):
    km = _km(ROSTER, [_f("Gordon Earle Moore", 60_000_000, 6.0, day)])
    assert bool(km["top_holders"]) is listed


def test_an_exit_filing_never_revives_the_older_positive_one():
    rows = [_f("Peter Beck", 0, 0.0, "2026-02-14"),
            _f("Peter Beck", 75_000_000, 7.5, "2025-02-14")]
    for order in (rows, rows[::-1]):
        assert _km(ROSTER, order)["top_holders"] == []


def test_an_undated_row_never_beats_a_dated_one():
    km = _km(ROSTER, [_f("Sam Roe", 900_000_000, 90.0, None),
                      _f("Sam Roe", 70_000_000, 7.0, "2026-01-02")])
    assert km["top_holders"][0]["ownership"] == "70.0M"


def test_one_name_in_two_orders_keeps_the_newer_filing_not_the_larger():
    """ORCL's Ellison read 1,299.4M / 24.6% from the larger, older one."""
    roster = [_r("Lawrence Ellison", "10 percent owner", 3_000_000)]
    km = _km(roster, [_f("Lawrence J. Ellison", 500_000_000, 50.0, "2025-02-01"),
                      _f("ELLISON LAWRENCE J", 410_000_000, 41.0, "2026-02-01")])
    assert len(km["top_holders"]) == 1
    assert km["top_holders"][0]["ownership"] == "410.0M"
    assert km["top_holders"][0]["percent_ownership"] == 41.0


def test_the_aggregate_stake_is_read_before_sole_voting_power():
    row = _f("Lori Huang", 58_000, 7.0, amountBeneficiallyOwned=70_000_000)
    assert _km(ROSTER, [row])["top_holders"][0]["ownership"] == "70.0M"
    for junk in (None, 0, -5, "n/a", float("nan")):
        row = _f("Lori Huang", 70_000_000, 7.0, amountBeneficiallyOwned=junk)
        assert _km(ROSTER, [row])["top_holders"][0]["ownership"] == "70.0M"


@pytest.mark.parametrize("name", ["Page 2 of 7", "page", "Holder 2", "", None, 7, "   "])
def test_a_name_that_is_no_person_is_skipped(name):
    row = _f("x", 70_000_000, 7.0)
    row["nameOfReportingPerson"] = name
    km = _km(ROSTER, [row, _f("Good Holder", 60_000_000, 6.0)])
    assert [t["name"] for t in km["top_holders"]] == ["Good Holder"]


def test_one_malformed_row_never_costs_the_table():
    junk = [None, "x", 5, {}, {"typeOfReportingPerson": 3}, {"typeOfReportingPerson": "IN"},
            _f("Bad Num", "lots", "many"), _f("Nan Man", float("nan"), float("inf")),
            _f("Neg Man", -5, -3)]
    km = _km(ROSTER, junk + [_f("Good Holder", 60_000_000, 6.0)])
    assert [t["name"] for t in km["top_holders"]] == ["Good Holder"]
    for rows in (None, [], {}, "x"):
        assert _km(ROSTER, rows)["top_holders"] == []


def test_more_shares_than_exist_is_an_old_share_basis_and_is_refused():
    rows = [_f("Ann Lee", 5_000_000_000, 8.0), _f("Other Man", 5_000_000_000, 8.0)]
    km = _km(ROSTER, rows)
    assert km["top_holders"] == [] and km["officers"][0]["ownership"] == "2.0M"


# ── many holders, one issuer CIK ────────────────────────────────────────────────────

def test_one_persons_exit_never_removes_another_holder():
    """META: Saverin's 0-share filing, a day newer, erased Zuckerberg's 366.9M / 13.6%."""
    roster = [_r("Mark Zuckerberg", "director, 10 percent owner, officer: CEO", 500_000)]
    rows = [_f("Mark Zuckerberg", 366_900_000, 13.6, "2026-02-14"),
            _f("Eduardo Saverin", 0, 0.0, "2026-02-15")]
    for order in (rows, rows[::-1]):
        km = _km(roster, order, out=2_700_000_000)
        assert [(t["name"], t["ownership"], t["percent_ownership"]) for t in km["top_holders"]] \
            == [("Mark Zuckerberg", "366.9M", 13.6)]
        assert km["officers"] == []


def test_every_founder_who_filed_is_listed():
    """CRWV: only the last of three founders to file was kept."""
    km = _km(ROSTER, [_f("Michael Intrator", 80_000_000, 8.0, "2026-02-12"),
                      _f("Brannin McBee", 65_000_000, 6.5, "2026-02-13"),
                      _f("Brian Venturo", 70_000_000, 7.0, "2026-02-14")])
    assert [t["name"] for t in km["top_holders"]] == [
        "Michael Intrator", "Brian Venturo", "Brannin McBee"]


@pytest.mark.parametrize("cik", [None, "", 0, "0001326801"])
def test_a_filing_needs_no_cik(cik):
    assert len(_km(ROSTER, [{**_f("Dan Loeb", 70_000_000, 7.0), "cik": cik}])["top_holders"]) == 1


@pytest.mark.parametrize("exit_name, older_name", [
    ("William Marshall", "William Spencer Marshall"), ("William Spencer Marshall", "William Marshall"),
    ("MARSHALL WILLIAM", "William S. Marshall"), ("David A. Siegel", "David Siegel, M.D."),
    ("J.R. Simplot", "J. R. Simplot"),
])
def test_an_exit_under_another_spelling_still_removes_the_older_filing(exit_name, older_name):
    rows = [_f(exit_name, 0, 0.0, "2026-02-14"), _f(older_name, 75_000_000, 7.5, "2025-02-14")]
    for order in (rows, rows[::-1]):
        assert _km(ROSTER, order)["top_holders"] == []


def test_two_spellings_of_one_roster_person_are_one_row():
    """Both spellings left standing made the match ambiguous: an officer row AND a holder row."""
    roster = [_r("Peter Joseph Beck", "officer: CEO", 1_000_000)]
    km = _km(roster, [_f("Peter Beck", 70_000_000, 7.0, "2026-02-14"),
                      _f("Peter J. T. Joseph Beck", 60_000_000, 6.0, "2025-02-14")])
    assert km["officers"] == [] and [t["ownership"] for t in km["top_holders"]] == ["70.0M"]


def test_a_name_that_fits_two_people_merges_neither():
    names = ["John Adam Smith", "John Brian Smith", "John Smith"]
    km = _km(ROSTER, [_f(n, 60_000_000 + i * 1_000_000, 6.0, f"2026-02-1{i}")
                      for i, n in enumerate(names)])
    assert sorted(t["name"] for t in km["top_holders"]) == names


def test_relatives_with_a_suffix_stay_two_holders():
    km = _km(ROSTER, [_f("John Smith", 70_000_000, 7.0), _f("John Smith Jr", 60_000_000, 6.0)])
    assert len(km["top_holders"]) == 2


# ── unmatched filers: floor, title, chip ────────────────────────────────────────────

@pytest.mark.parametrize("shares,pct,title,chip", [
    (120_000_000, 12.0, "10% Owner", 12.0),
    (70_000_000, 7.0, "5%+ Owner", 7.0),
    (49_000_000, 4.9, None, None),                # under 5%
    (70_000_000, None, "5%+ Owner", None),        # no filed percent: the computed one decides
    (30_000_000, None, None, None),
    (29_500_000, 5.8, "Shareholder", None),       # one class of two: listed, no chip; prints 2.95%
    (4_900_000, 8.1, None, None),                 # 0.49% of the company beside "8.1%"
    (55_200_000, 0.1, None, None),                # the "0% owner" row
])
def test_the_floor_title_and_chip_of_an_unlisted_filer(shares, pct, title, chip):
    km = _km(ROSTER, [_f("Dan Loeb", shares, pct)])
    if title is None:
        assert km["top_holders"] == []
        return
    (row,) = km["top_holders"]
    assert (row["title"], row["percent_ownership"]) == (title, chip)
    assert row["percent_owned"] == pytest.approx(shares / OUT * 100)


def test_with_no_share_count_the_filed_percent_is_all_there_is():
    (row,) = _km(ROSTER, [_f("Dan Loeb", 70_000_000, 7.0)], out=0)["top_holders"]
    assert row["percent_ownership"] == 7.0 and row["percent_owned"] is None


def test_holders_without_a_chip_still_sort_by_size():
    km = _km(ROSTER, [_f("Small One", 50_000_000, 5.0), _f("Big Class", 300_000_000, 80.0),
                      _f("Mid One", 100_000_000, 10.0)])
    assert [t["name"] for t in km["top_holders"]] == ["Big Class", "Mid One", "Small One"]


@pytest.mark.parametrize("filed,shown", [
    ("William H. Gates III", "William H. Gates III"),
    ("Daniel S. Loeb", "Daniel S. Loeb"),
    ("J.R. Simplot", "J.R. Simplot"),
    ('Irwin Federman ("Federman")', "Irwin Federman"),
    ("ELLISON LAWRENCE J", "Lawrence J. Ellison"),
    ("Ellison, Lawrence J", "Lawrence J. Ellison"),
    ("Ellison, Lawrence J.", "Lawrence J. Ellison"),
    ("William H. Gates, III", "William H. Gates III"),
    ("Donald Trump, Jr.", "Donald Trump Jr."),
    ("David A. Siegel, M.D.", "David A. Siegel M.D."),
    ("William H. Gates, III, as Trustee", "William H. Gates III as Trustee"),
    ("Smith, V", "V. Smith"),
    ("Dan Loeb,", C.normalize_insider_name("Dan Loeb,")),      # nothing after the comma: as before
])
def test_a_filed_name_is_not_reversed(filed, shown):
    assert _km(ROSTER, [_f(filed, 70_000_000, 7.0)])["top_holders"][0]["name"] == shown


# ── one person, one row ─────────────────────────────────────────────────────────────

def test_a_ceo_who_filed_a_13g_is_listed_once_as_top_holder():
    """ACHR: Goldstein was '10% Owner 11.5M' and 'CEO 8.5M'."""
    roster = [_r("Adam D. Goldstein", "director, officer: Chief Executive Officer", 60_000_000)]
    km = _km(roster, [_f("Adam Goldstein", 90_000_000, 9.0)])
    assert km["officers"] == []
    (row,) = km["top_holders"]
    assert row["name"] == "Adam D. Goldstein" and "Chief Executive Officer" in row["title"]
    assert (row["ownership"], row["percent_ownership"]) == ("90.0M", 9.0)


def test_a_filing_smaller_than_the_form_4_balance_is_ignored_and_not_relisted():
    """RKLB: Beck's 492K sole-voting shares beside 7.5%, against 884K on Form 4."""
    roster = [_r("Peter Beck", "director, officer: CEO", 884_000)]
    km = _km(roster, [_f("Peter Beck", 492_000, 7.5)], out=630_000_000)
    assert km["top_holders"] == []
    (row,) = km["officers"]
    assert row["ownership"] == "884K" and row["percent_ownership"] is None


def test_a_full_middle_name_is_the_same_person():
    roster = [_r("William Spencer Marshall", "officer: CEO", 2_500_000)]
    km = _km(roster, [_f("William Marshall", 16_700_000, 5.2)], out=330_000_000)
    assert len(km["top_holders"]) == 1 and km["officers"] == []


@pytest.mark.parametrize("roster_names,filer", [
    (["John Smith Jr"], "John Smith"),
    (["William Gates II"], "William Gates III"),
    (["John Adam Smith", "John Brian Smith"], "John Smith"),    # two candidates
    (["Smith Ann"], "J. Smith"),                                 # one shared token
])
def test_a_relative_never_receives_the_stake(roster_names, filer):
    roster = [_r(n, "10 percent owner", 1_000_000 + i) for i, n in enumerate(roster_names)]
    km = _km(roster, [_f(filer, 90_000_000, 9.0)])
    assert all(o["percent_ownership"] is None and o["ownership"] == "1.0M"
               for o in km["officers"])
    assert len(km["officers"]) == len(roster_names)


def test_two_people_whose_key_is_only_a_surname_are_never_one():
    km = _km([_r("K Smith", "10 percent owner", 1_000_000)], [_f("J. Smith", 90_000_000, 9.0)])
    assert km["officers"][0]["ownership"] == "1.0M"
    assert km["top_holders"][0]["name"] == "J. Smith"


def test_two_filers_who_share_a_surname_key_stay_two_rows():
    km = _km(ROSTER, [_f("J.R. Simplot", 90_000_000, 9.0), _f("T. Simplot", 60_000_000, 6.0)])
    assert [t["name"] for t in km["top_holders"]] == ["J.R. Simplot", "T. Simplot"]


def test_a_bare_surname_filing_is_never_given_to_a_roster_person():
    km = _km([_r("Simplot J.R.", "10 percent owner", 1_000)], [_f("Simplot", 90_000_000, 9.0)])
    assert km["officers"][0]["percent_ownership"] is None
    assert C._match_filers(["simplot"], ["simplot"]) == {}


def test_two_possible_filers_are_no_match():
    keys = ["john smith"]
    assert C._match_filers(keys, ["adam john smith", "brian john smith"]) == {}
    assert C._match_filers(keys, ["adam john smith"]) == {0: "adam john smith"}


def test_zero_shares_is_an_exit_whatever_percent_the_row_still_carries():
    for out in (OUT, 0):
        assert _km(ROSTER, [_f("Gone Holder", 0, 9.0)], out=out)["top_holders"] == []


def test_an_impossible_filed_percent_is_not_read():
    (row,) = _km(ROSTER, [_f("Big Typo", 70_000_000, 700.0)])["top_holders"]
    assert row["title"] == "5%+ Owner" and row["percent_ownership"] is None


def test_an_old_filing_that_still_adds_up_keeps_a_long_term_founder():
    """A 13G needs no amendment while the stake is unchanged."""
    roster = [_r("Lawrence J. Ellison", "director, 10 percent owner, officer: CTO", 3_000_000)]
    km = _km(roster, [_f("ELLISON LAWRENCE J", 430_000_000, 43.0, "2019-02-14")])
    assert km["top_holders"][0]["percent_ownership"] == 43.0


def test_an_old_filing_that_no_longer_adds_up_is_dropped_for_a_roster_person():
    roster = [_r("Larry Roe", "10 percent owner", 3_000_000)]
    km = _km(roster, [_f("Larry Roe", 20_000_000, 43.0, "2019-02-14")])
    assert km["top_holders"] == [] and km["officers"][0]["ownership"] == "3.0M"


def test_an_agreeing_filing_the_form_4_already_overtook_is_dropped():
    roster = [_r("Larry Roe", "10 percent owner", 150_000_000)]
    km = _km(roster, [_f("Larry Roe", 50_000_000, 5.0, "2019-02-14")])
    assert km["officers"][0]["ownership"] == "150.0M"


def test_a_dual_class_founder_keeps_the_row_without_a_chip():
    roster = [_r("Sergey Brin", "director, 10 percent owner", 1_000_000)]
    (row,) = _km(roster, [_f("Sergey Brin", 29_500_000, 5.8)])["top_holders"]
    assert row["percent_ownership"] is None and row["percent_owned"] == pytest.approx(2.95)


def test_a_small_matched_filing_leaves_the_officer_row_alone():
    km = _km(ROSTER, [_f("Ann Lee", 30_000_000, 3.0)])
    assert km["top_holders"] == []
    (row,) = km["officers"]
    assert row["ownership"] == "2.0M" and row["percent_ownership"] is None


def test_an_unknown_form_4_count_takes_the_filing():
    km = _km([_r("Ann Lee", "officer: CEO", None)], [_f("Ann Lee", 90_000_000, 9.0)])
    assert km["top_holders"][0]["ownership"] == "90.0M"


def test_a_class_a_filing_never_replaces_the_priced_form_4_stake():
    """188,290 Class A shares are 282M in BRK-B terms; a 199K filing is the smaller one."""
    roster = [dict(_r("Warren Buffett", "director, 10 percent owner, officer: CEO", 188_290),
                   security="Class A Common Stock")]
    km = _km(roster, [_f("Warren E. Buffett", 199_000, 38.4)], out=2_140_000_000, price=579.0,
             symbol="BRK-B")
    assert km["top_holders"] == [] and km["officers"][0]["ownership_value"].endswith("B")


def test_an_empty_table_still_has_its_ceo_row():
    km = _km([], [])
    assert km["officers"][0]["title"] == "CEO"


# ── officer order ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("title,rank", [
    ("officer: EVP & CFO", 2), ("officer: EVP, CFO", 2), ("officer: Interim CFO", 2),
    ("officer: EVP, Principal Financial Offcr", 2), ("officer: President & CFO", 2),
    ("officer: Chief Financial Officer", 2),
    ("director, 10 percent owner, officer: Co-Founder, COO", 3),
    ("officer: Chief Operations Officer", 3), ("officer: Chief Operating Officer", 3),
    ("officer: Vice Chair and President", 4), ("officer: President", 4),
    ("officer: Vice President, Controller", 10), ("officer: Senior Vice President", 10),
    ("officer: Chief Technology Officer", 6), ("director", 7),
    ("officer: Former CFO", 10), ("officer: Former Chief Executive Officer", 10),
    ("officer: Deputy CFO", 10), ("officer: Assistant to the CFO", 10),
    ("officer: Executive Chairman", 5), ("", 99), (None, 99),
])
def test_role_rank_reads_filed_abbreviations(title, rank):
    cleaned = C._clean_role_title(title) if title else ""
    assert C._role_rank(cleaned, title or "", ceo=C.is_ceo_role(title)) == rank


def test_the_cfo_stays_on_a_table_full_of_directors():
    roster = [_r(f"Dir Number{c}", "director", 9_000_000) for c in "abcdef"]
    roster.append(_r("Dave Zinsner", "officer: EVP, CFO", 10))
    assert _km(roster, [])["officers"][0]["name"] == "Dave Zinsner"
