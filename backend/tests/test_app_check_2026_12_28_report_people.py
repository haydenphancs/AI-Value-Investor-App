"""People and owners in the ticker report (whole-app check of 2026-12-27, points R1, R2, R3).

* R1: Nextpower's card said "Abigail P. Johnson 11.2%, $1.3B": shares Fidelity's funds hold for
  their customers. Rocket Lab's listed one family trust three times. Somebody who only signs for
  a manager is not listed, a stake held through a fund names the fund, and people who report the
  same shares together are one row.
* R2: Arm's insight said "no dominant block" although only PEOPLE had been looked at. Both
  prompts say so now, and two figures about other owners are given when they are known.
* R3: Intel listed Patrick Gelsinger as CEO beside Lip-Bu Tan, Teradyne two finance chiefs.
  `former_insiders` names the people whose seat somebody else holds, and those gone silent.

The rows are shaped like the data provider's real ones, and the named filings are real. Pure
functions and offline reports: no network, no Supabase, no model.
"""

from __future__ import annotations

import logging
import re
import textwrap
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.schemas.holders import (
    HoldersResponse, InstitutionalHolderSchema, ShareholderBreakdownSchema,
)
from app.schemas.ticker_report import KeyManagementResponse, TickerReportResponse
from app.services import _insider_holdings as H
from app.services._insider_common import _display_name
from app.services._insider_holdings import (
    former_insiders, insider_holdings_from_rows, roster_name_key, without_former_insiders,
)
from app.services.agents import narrative_prompts as np_
from app.services.agents import ticker_report_data_collector as C
from app.services.agents.persona_config import get_persona_config
from app.services.agents.persona_scoring import compute_quality_score
from tests.test_ticker_report_schema_parity import _make_collected_data, _no_live_benchmark_lookup  # noqa: F401

NAN, INF = float("nan"), float("inf")
BUFFETT = get_persona_config("warren_buffett")


# ═══ R1: whose shares a 13D/13G reports ══════════════════════════════════════════════════════

TODAY = date(2026, 12, 28)
SHARES_OUT = 150_000_000


def _g(name, code, shares, doc="doc-1", day="2026-11-12", **extra):
    """One reporting person of one 13D/13G. Numbers arrive as text; alone, they vote it all."""
    count = str(shares)
    return {
        "cik": "0001852131", "url": doc and f"https://www.sec.gov/Archives/{doc}.xml",
        "filingDate": day, "nameOfReportingPerson": name, "typeOfReportingPerson": code,
        "percentOfClass": str(round(shares / SHARES_OUT * 100, 1)),
        "amountBeneficiallyOwned": count, "soleVotingPower": count, "sharedVotingPower": "0",
        "soleDispositivePower": count, "sharedDispositivePower": "0", **extra,
    }


NO_VOTES = {"soleVotingPower": "0", "sharedVotingPower": "0"}


def _together(shares, sole=0):
    """The four power boxes of somebody who votes `shares` with others and `sole` alone."""
    return {"soleVotingPower": str(sole), "sharedVotingPower": str(shares),
            "soleDispositivePower": str(sole), "sharedDispositivePower": str(shares)}


def _row(name, code, sole, shared, pct, doc="doc-1"):
    """One row as filed: the votes held alone, the votes shared with others, the filed percent."""
    return _g(name, code, sole + shared, doc, percentOfClass=str(pct), **_together(shared, sole))


def _card(filings, roster=(), out=SHARES_OUT):
    km = C._build_key_management(list(roster), {"ceo": "Ann Lee"}, 10.0, beneficial_owners=filings,
                                 shares_outstanding=out, symbol="X", today=TODAY)
    KeyManagementResponse.model_validate({**km, "ownership_insight": "x"})
    return km


def _holders(filings, roster=(), out=SHARES_OUT):
    return [(r["name"], r["title"], r["ownership"])
            for r in _card(filings, roster, out)["top_holders"]]


def _member(name, role, shares=None):
    """One row of the officer list, as `roster_from_holdings` builds it."""
    return {"owner": name, "display_name": name, "title": role, "typeOfOwner": role,
            "numberOfShares": shares}


# ── (a) somebody who only signs for a manager ───────────────────────────────────────────────

FIDELITY = [
    _g("FMR LLC", "HC", 17_024_479, soleVotingPower="16985444"),
    _g("Abigail P. Johnson", "IN", 17_024_479, **NO_VOTES),
]


@pytest.mark.parametrize("rows", [FIDELITY, FIDELITY[::-1], FIDELITY[1:]])
def test_fidelitys_shares_are_not_abigail_johnsons(rows, caplog):
    """Nextpower, 2026-11-05. The person's zero votes are enough when the firm's row is missing."""
    with caplog.at_level(logging.INFO, logger=C.__name__):
        km = _card(rows, [_member("Dan Shugar", "director, officer: CEO", 871_000)])
    assert km["top_holders"] == []
    assert [r["name"] for r in km["officers"]] == ["Dan Shugar"]
    assert "1 13D/13G filer(s) only sign for a manager" in caplog.text
    assert "Abigail P. Johnson" in caplog.text


@pytest.mark.parametrize("code,listed", [
    ("IA", False), ("HC", False), ("IV", False), ("IC", False), ("BK", False), ("BD", False),
    ("EP", False), ("SA", False), ("IA, OO", False), ("HC, CO", False), ("ia", False),
    ("PN", True), ("CO", True), ("OO", True), ("FI", True), ("", True), (None, True), (7, True),
])
def test_which_firms_hold_other_peoples_money(code, listed):
    """The person votes all of it here, so only the firm's own code can tell."""
    rows = [_g("Some Firm", code, 15_000_000), _g("Sam Roe", "IN", 15_000_000)]
    assert bool(_holders(rows)) is listed


@pytest.mark.parametrize("firm,listed", [
    (15_000_000, False), (13_500_000, False), (13_499_999, True), (40_000_000, False), (0, True),
])
def test_the_firm_must_report_the_persons_shares(firm, listed):
    rows = [_g("Some Advisers LP", "IA", firm), _g("Sam Roe", "IN", 15_000_000)]
    assert bool(_holders(rows)) is listed


@pytest.mark.parametrize("power,listed", [
    ({"soleVotingPower": "0", "sharedVotingPower": "0"}, False),
    ({"soleVotingPower": 0, "sharedVotingPower": 0.0}, False),
    ({"soleVotingPower": "0", "sharedVotingPower": "1"}, True),
    ({"soleVotingPower": "5000000", "sharedVotingPower": "0"}, True),
    # Not both present: nothing says that the person has no vote.
    ({"soleVotingPower": "0", "sharedVotingPower": None}, True),
    ({"soleVotingPower": None, "sharedVotingPower": "0"}, True),
    ({"soleVotingPower": "n/a", "sharedVotingPower": "0"}, True),
    ({"soleVotingPower": NAN, "sharedVotingPower": 0}, True),
    ({"soleVotingPower": "", "sharedVotingPower": ""}, True),
    # All four boxes at 0 is a form left blank (CRMD's 5.9% holder files it so).
    ({**NO_VOTES, "soleDispositivePower": "0", "sharedDispositivePower": "0"}, True),
])
def test_no_vote_on_any_share_means_signing_for_somebody_else(power, listed):
    assert bool(_holders([_g("Sam Roe", "IN", 15_000_000, **power)])) is listed


@pytest.mark.parametrize("firm,person,listed", [
    ({"doc": "doc-1"}, {"doc": "doc-1"}, False),
    ({"doc": "doc-1"}, {"doc": "doc-2"}, True),        # two filings of one day
    ({"doc": None}, {"doc": None}, True),              # a bare day names no filing
    ({"doc": "", "acceptedDate": "2026-11-12"}, {"doc": "", "acceptedDate": "2026-11-12"}, True),
    ({"doc": None, "acceptedDate": "2026-11-12 16:05:11"},
     {"doc": None, "acceptedDate": "2026-11-12 16:05:11"}, False),
    ({"doc": None, "acceptedDate": "2026-11-12 16:05:11"},
     {"doc": None, "acceptedDate": "2026-11-12 16:05:12"}, True),
])
def test_only_one_and_the_same_filing_counts(firm, person, listed):
    rows = [_g("Some Advisers LP", "IA", 15_000_000, **firm),
            _g("Sam Roe", "IN", 15_000_000, **person)]
    assert bool(_holders(rows)) is listed


@pytest.mark.parametrize("code,listed", [
    ("IN", True), ("in", True), ("HC, IN", False), ("IN, IA", False), ("IN, OO", False),
    ("IC, EP, IN, CO", False), ("OO", False), ("", False), (None, False),
])
def test_the_persons_own_code(code, listed):
    assert bool(_holders([_g("Sam Roe", code, 15_000_000)])) is listed


@pytest.mark.parametrize("newest", [
    _g("Adam Rodman", "HC, IN", 15_100_000, "doc-2", "2026-08-14"),
    _g("Adam Rodman", "IN", 15_100_000, "doc-2", "2026-08-14", **NO_VOTES),
])
def test_an_older_filing_of_their_own_does_not_come_back(newest):
    """XE, 2026: he filed for himself first, for his advisory firm since."""
    rows = [_g("Adam Rodman", "IN", 15_000_000, "doc-1", "2026-02-14"), newest]
    assert _holders(rows) == _holders(rows[::-1]) == []
    assert _holders(rows[:1]), "anti-vacuity: the older filing alone lists him"


def test_somebody_who_signs_for_a_manager_keeps_the_office_and_the_own_shares():
    """On the officer list the person stays, with the Form 4 count and never the firm's."""
    roster = [_member("Sam Roe", "director, officer: CEO", 40_000)]
    km = _card([_g("Roe Advisers LLC", "IA", 15_000_000), _g("Sam Roe", "IN", 15_000_000)], roster)
    assert km["top_holders"] == []
    assert [(r["name"], r["title"], r["ownership"]) for r in km["officers"]] == [
        ("Sam Roe", "director, CEO", "40K")]


# ── (b) a stake held through a partnership, company or trust ────────────────────────────────

@pytest.mark.parametrize("others,title", [
    ([("Neos Partners GP, LLC", "OO"), ("Neos Partners, LP", "PN")], "Neos Partners, LP"),
    ([("Neos Partners, LP", "PN"), ("Neos Partners GP, LLC", "OO")], "Neos Partners, LP"),
    ([("VV Manager II LLC", "OO"), ("Vida Ventures II, LLC", "OO")], "Vida Ventures II, LLC"),
    ([("Roe GP LP", "PN"), ("Roe Growth LLC", "OO")], "Roe Growth LLC"),
    ([("Roe Growth Fund II LP", "PN"), ("Roe Growth LP", "PN")], "Roe Growth LP"),
    ([("Roe General Partner LLC", "OO")], "Roe General Partner LLC"),
    ([("The Roe Family Trust", "OO")], "The Roe Family Trust"),
    ([("ROE CAPITAL PARTNERS LP", "PN")], "ROE CAPITAL PARTNERS LP"),
    ([("Roe Growth  LP (a Delaware partnership)", "PN")], "Roe Growth LP"),
])
def test_the_entity_that_holds_the_shares_is_named(others, title):
    rows = [_g("Peter Jonna", "IN", 60_000_000)] + [_g(n, c, 60_000_000) for n, c in others]
    assert _holders(rows) == [("Peter Jonna", f"10% Owner through {title}", "60.0M")]


@pytest.mark.parametrize("stake,start", [(15_000_000, "10% Owner"), (14_900_000, "5%+ Owner")])
def test_the_size_word_stays_before_the_entity(stake, start):
    rows = [_g("Vinod Khosla", "IN", stake), _g("VK Services, LLC", "OO", stake)]
    assert _holders(rows)[0][1] == f"{start} through VK Services, LLC"


@pytest.mark.parametrize("held,named", [
    (15_000_000, True), (14_850_000, True), (14_849_999, False), (13_500_000, False),
    (15_151_515, True), (15_151_516, False), (16_666_666, False), (60_000_000, False), (0, False),
])
def test_only_an_entity_with_the_same_shares_is_named(held, named):
    rows = [_g("Sam Roe", "IN", 15_000_000), _g("Roe Growth LP", "PN", held)]
    assert _holders(rows)[0][1] == "10% Owner" + (" through Roe Growth LP" if named else "")


@pytest.mark.parametrize("shared,held,named", [
    (14_000_000, 14_000_000, True),
    (14_000_000, 13_860_000, True), (14_000_000, 13_859_999, False),
    (14_000_000, 14_141_414, True), (14_000_000, 14_141_415, False),
    # The entity must still hold nine tenths of all the shares.
    (13_500_000, 13_500_000, True), (13_499_999, 13_499_999, False), (5_000_000, 5_000_000, False),
    (None, 14_000_000, False), ("n/a", 14_000_000, False), (0, 14_000_000, False),
])
def test_or_one_with_the_votes_the_person_shares(shared, held, named):
    """A trust holds the shares, the founder a few more of his own (Rocket Lab's Peter Beck)."""
    person = _g("Sam Roe", "IN", 15_000_000, soleVotingPower="1000000", sharedVotingPower=shared)
    rows = [person, _g("Roe Growth LP", "PN", held)]
    assert _holders(rows)[0][1] == "10% Owner" + (" through Roe Growth LP" if named else "")


@pytest.mark.parametrize("name", ["Page 3 of 9", "None", "OO", "", "  ", None, 7, ["LLC"], "(a LLC)"])
def test_a_page_header_is_never_named_as_the_owner(name):
    rows = [_g("Sam Roe", "IN", 15_000_000), _g(name, "OO", 15_000_000)]
    assert _holders(rows) == [("Sam Roe", "10% Owner", "15.0M")]


def test_an_entity_of_another_filing_is_not_named():
    rows = [_g("Sam Roe", "IN", 15_000_000), _g("Roe Growth LP", "PN", 15_000_000, "doc-2")]
    assert _holders(rows)[0][1] == "10% Owner"


@pytest.mark.parametrize("role,title", [
    ("director, officer: CEO", "director, CEO"),
    ("director", "director"),
    ("10 percent owner", "10% Owner through Roe Growth LP"),
    ("10% owner", "10% Owner through Roe Growth LP"),
    ("10 percent owner:", "10% Owner through Roe Growth LP"),
])
def test_an_office_is_never_replaced_by_the_stake(role, title):
    rows = [_g("Sam Roe", "IN", 20_000_000), _g("Roe Growth LP", "PN", 20_000_000)]
    assert _holders(rows, [_member("Sam Roe", role, 5_000)]) == [("Sam Roe", title, "20.0M")]


# ── (c) people who report the same shares together ──────────────────────────────────────────

TPG = [
    _g(name, "IN", 11_250_000, **_together(11_250_000))
    for name in ("Coulter, James G", "Winkelried Jon", "Bonderman David")
]


def test_three_partners_with_one_stake_are_one_row():
    assert _holders(TPG) == [("James G. Coulter", "5%+ Owner, shared with 2 others", "11.2M")]
    assert _holders(TPG[:2])[0][1] == "5%+ Owner, shared with 1 other"
    assert _holders(TPG[:1])[0][1] == "5%+ Owner, votes shared with others"
    with_firm = [_g("TPG GP A, LLC", "OO", 11_250_000, **_together(11_250_000)), *TPG]
    assert _holders(with_firm)[0][1] == "5%+ Owner through TPG GP A, LLC, shared with 2 others"


def test_the_same_row_twice_is_one_person():
    assert _holders([*TPG, *TPG])[0][1] == "5%+ Owner, shared with 2 others"


def test_a_partner_who_has_left_is_not_counted():
    left = _g("Bonderman David", "IN", 0, "doc-9", "2026-12-01")
    assert _holders([*TPG, left])[0][1] == "5%+ Owner, shared with 1 other"


BECK_TRUST = [
    _g("Butler Warren", "IN", 45_951_250, percentOfClass="7.43", **_together(45_951_250)),
    _g("Beck Peter", "IN", 46_443_180, percentOfClass="7.51",
       **_together(45_951_250, sole=491_930)),
    _g("Beck Kerryn", "IN", 45_951_250, percentOfClass="7.43", **_together(45_951_250)),
    _g("Equatorial Trust", "OO", 45_951_250, percentOfClass="7.43"),
]


def test_rocket_labs_family_trust_is_listed_once():
    """2026-03-30: the CEO, his wife and their lawyer, 46.0M shares each, one trust."""
    ceo = [_member("Peter Beck", "director, officer: CEO", 15_000)]
    for rows in (BECK_TRUST, BECK_TRUST[::-1]):
        assert _holders(rows, ceo, out=618_000_000) == [
            ("Peter Beck", "director, CEO, 5%+ Owner through Equatorial Trust", "46.4M")]
    # Nobody of them on the officer list: the largest stake is shown.
    assert _holders(BECK_TRUST, out=618_000_000) == [
        ("Beck Peter", "5%+ Owner through Equatorial Trust, shared with 2 others", "46.4M")]


@pytest.mark.parametrize("change", [
    {"doc": "doc-2"},                                                     # another filing
    {"shares": 9_000_000, "extra": _together(9_000_000)},                 # another stake
    {"shares": 11_250_000, "extra": {}},                                  # votes it all alone
])
def test_two_stakes_stay_two_rows(change):
    first = _g("Coulter James", "IN", 11_250_000,
               **({} if change.get("extra") == {} else _together(11_250_000)))
    shares = change.get("shares", 11_250_000)
    second = _g("Winkelried Jon", "IN", shares, change.get("doc", "doc-1"),
                **change.get("extra", _together(shares)))
    alone = change.get("extra") == {}
    titles = [t for _, t, _ in _holders([first, second])]
    assert titles == ["5%+ Owner" + ("" if alone else ", votes shared with others")] * 2


@pytest.mark.parametrize("own,rows", [
    (100_000, 1),                   # the joint block is (almost) all the second person has
    (4_000_000, 2),                 # or not: then that is another stake
])
def test_a_joint_block_inside_a_larger_stake(own, rows):
    larger = _g("Ann Roe", "IN", 30_000_000, **_together(20_000_000, sole=10_000_000))
    second = _g("Bob Roe", "IN", 20_000_000 + own, **_together(20_000_000, sole=own))
    for filed in ([larger, second], [second, larger]):
        listed = _holders(filed)
        assert len(listed) == rows
        assert listed[0] == ("Ann Roe", "10% Owner", "30.0M"), "not the same shares: no 'shared'"


def test_one_votes_alone_what_the_other_reports_too():
    """A trustee with the vote and the one who appointed him report one count, one stake."""
    rows = [_g("Ann Roe", "IN", 20_000_000), _g("Bob Roe", "IN", 20_000_000, **_together(20_000_000))]
    assert _holders(rows) == [("Ann Roe", "10% Owner, shared with 1 other", "20.0M")]


def test_two_founders_with_one_stake_both_keep_their_office():
    """Oklo: the CEO shows the joint stake; the co-founder keeps the row of her own office."""
    rows = [_g(n, "IN", 20_559_091, **_together(20_559_091))
            for n in ("Caroline Cochran", "Jacob DeWitte")]
    roster = [_member("Caroline Cochran", "director, officer: Co-Founder, COO", 210_000),
              _member("Jacob DeWitte", "director, officer: Co-Founder, CEO", 90_000)]
    for people in (roster, roster[::-1]):
        km = _card(rows, people)
        assert [(r["name"], r["title"]) for r in km["top_holders"]] == [
            ("Jacob DeWitte", "director, Co-Founder, CEO")]
        assert [(r["name"], r["title"], r["ownership"]) for r in km["officers"]] == [
            ("Caroline Cochran", "director, Co-Founder, COO", "210K")]


def test_an_owner_without_an_office_is_not_listed_a_second_time():
    """KG: wife and husband file one stake; both are on the insider list as mere owners."""
    rows = [_g(n, "IN", 20_000_000, **_together(20_000_000)) for n in ("Terry Roe", "Reta Roe")]
    roster = [_member("Terry Roe", "10 percent owner", 9_000), _member("Reta Roe", "10 percent owner")]
    km = _card(rows, roster)
    assert [(r["name"], r["title"]) for r in km["top_holders"]] == [
        ("Terry Roe", "10% Owner, shared with 1 other")]
    assert [r["name"] for r in km["officers"]] == []


@pytest.mark.parametrize("rows", [
    None, "x", 7, {}, [None, 7, "x", []], [{}], [{"typeOfReportingPerson": ["IN"]}],
    [{"typeOfReportingPerson": "IN", "nameOfReportingPerson": "Sam Roe"}],
    [_g("Sam Roe", "IN", 15_000_000, amountBeneficiallyOwned=None, soleVotingPower=None)],
    [_g("Sam Roe", "IN", 15_000_000, amountBeneficiallyOwned="abc", soleVotingPower=NAN)],
])
def test_malformed_filings_cost_only_themselves(rows):
    assert _holders(rows) == []
    if isinstance(rows, list):
        good = _g("Good Holder", "IN", 20_000_000, "doc-7")
        assert _holders([*rows, good]) == [("Good Holder", "10% Owner", "20.0M")]


# ═══ R2: the card shows people only ══════════════════════════════════════════════════════════

def _breakdown(insiders=0.0, holders=(), unknown=False):
    return SimpleNamespace(shareholder_breakdown=ShareholderBreakdownSchema(
        insiders_percent=insiders, insiders_unknown=unknown,
        top_holders=[InstitutionalHolderSchema(name=n, percent_ownership=p) for n, p in holders]))


@pytest.mark.parametrize("holders,base", [
    (_breakdown(39.7, [("Magnetar", 8.65), ("Vanguard", 6.1)]), (39.7, ["Magnetar", 8.65])),
    (_breakdown(8.5, [("Vanguard", 8.0), ("Berkshire Hathaway Inc", 14.06)]),
     (8.5, ["Berkshire Hathaway Inc", 14.06])),                          # the largest, not the first
    (_breakdown(0.0), (None, None)),                                     # placeholders, not facts
    (_breakdown(88.0, unknown=True), (None, None)),
    (_breakdown(100.0, [("A", 100.0)]), (100.0, ["A", 100.0])),
    (_breakdown(100.1, [("A", 100.1)]), (None, None)),
    (_breakdown(-3.0, [("A", -3.0)]), (None, None)),
    # The largest holder has no name: the second must not be called the largest.
    (_breakdown(8.5, [("", 30.0), ("Vanguard", 8.0)]), (8.5, None)),
    (_breakdown(8.5, [(" unknown ", 30.0), ("Vanguard", 8.0)]), (8.5, None)),
    (None, (None, None)), (SimpleNamespace(), (None, None)),
    (SimpleNamespace(shareholder_breakdown=None), (None, None)),
])
def test_what_is_known_about_other_owners(holders, base):
    assert C._ownership_base(holders) == dict(zip(("outside_float_pct", "largest_13f"), base))


def _prompt(top_holders=(), officers=(), base=None, **shell):
    if base is not None:
        shell["_scoring_inputs"] = {"ownership_base": base}
    km = {"top_holders": list(top_holders), "officers": list(officers)}
    return np_._key_management_insight_prompt(BUFFETT, "EV", {"key_management": km, **shell})


def _holder(title="10% Owner", pct=12.0, name="Sam Roe"):
    return {"name": name, "title": title, "percent_ownership": pct, "ownership_value": "$1.2B"}


NOT_ON_THE_LIST = "Companies, funds and governments are not on this list"
NEVER_NO_HOLDER = "never say there is no dominant, major or 5%+ holder"


def test_without_a_large_holder_the_prompt_says_whom_it_looked_at():
    officer = {"name": "Rene Haas", "title": "director, CEO", "percent_owned": 0.03}
    for prompt in (_prompt(), _prompt(officers=[officer])):
        line = next(l for l in prompt.splitlines() if l.startswith("DOMINANT HOLDER"))
        assert "among the PEOPLE listed, none holds 5%+" in line
        assert NOT_ON_THE_LIST in line and NEVER_NO_HOLDER in line
        assert "never call the ownership dispersed" in line
        assert "by aggregate buy/sell flow alone" not in prompt
    # With one, that person is the base, and nothing is said about who is not listed.
    assert NOT_ON_THE_LIST not in _prompt([_holder("director, CEO")])


@pytest.mark.parametrize("percent,words", [
    (90.4, "About 90% of the shares are held outside the public float"),
    (100.0, "About 100% of"), (20.0, "About 20% of"), (100, "About 100% of"),
    (19.9, None), (0.0, None), (-5.0, None), (100.1, None), (None, None), (NAN, None), (INF, None),
    ("90.4", None), (True, None), ([90.4], None),
])
def test_a_large_block_outside_the_float_is_told(percent, words):
    prompt = _prompt(base={"outside_float_pct": percent, "largest_13f": None})
    assert ("outside the public float" in prompt) is bool(words)
    if words:
        assert words in prompt
        assert "say that a large block is not freely traded" in prompt
        assert "never add them up" in prompt


@pytest.mark.parametrize("largest,words", [
    (["Berkshire Hathaway Inc", 14.06], "Berkshire Hathaway Inc with 14.1%"),
    (("  BlackRock, Inc. ", 4.96), "BlackRock, Inc. with 5.0%"),         # as the page prints it
    (["BlackRock, Inc.", 4.94], None), (["BlackRock, Inc.", 0], None), (["A", 100.1], None),
    (["A", "14.06"], None), (["A", True], None), (["A", NAN], None), (["A", None], None),
    ([None, 14.06], None), (["  ", 14.06], None), ([14.06, "A"], None),
    (["A"], None), (["A", 14.06, 1], None), ("AB", None), (14.06, None), (None, None),
])
def test_the_largest_13f_holder_is_told(largest, words):
    prompt = _prompt(base={"outside_float_pct": None, "largest_13f": largest})
    assert ("The largest holder in 13F filings is" in prompt) is bool(words)
    if words:
        assert (f"The largest holder in 13F filings is {words}. If it is a fund manager, the "
                "shares belong to its clients.") in prompt
        assert "never add them up" in prompt


@pytest.mark.parametrize("shell", [
    {}, {"_scoring_inputs": None}, {"_scoring_inputs": {}}, {"_scoring_inputs": "x"},
    {"_scoring_inputs": {"ownership_base": None}}, {"_scoring_inputs": {"ownership_base": [1]}},
    {"_scoring_inputs": {"ownership_base": {}}},
])
def test_nothing_known_adds_nothing(shell):
    prompt = _prompt(**shell)
    assert "public float" not in prompt and "13F filings" not in prompt
    assert "add them up" not in prompt and NEVER_NO_HOLDER in prompt


@pytest.mark.parametrize("title,noted", [
    ("10% Owner", True), ("5%+ Owner", True), ("10% Owner through Neos Partners, LP", True),
    ("5%+ Owner, shared with 2 others", True), ("director, 10 percent owner:", True),
    ("10 percent owner", True), ("director", True),
    ("director, CEO", False), ("director, 10 percent owner, Chairman", False),
    ("Chief Financial Officer", False), ("", False),
])
def test_a_filed_stake_is_never_called_personal_money(title, noted):
    prompt = _prompt([_holder(title)])
    assert ("never call it personal money, committed capital or conviction" in prompt) is noted
    assert (f'Listed as "{title}".' in prompt) is noted
    # The same words for a holder whose percent is not known.
    assert ("never call it personal money" in _prompt([_holder(title, pct=None)])) is noted
    # An officer row holds the person's own Form 4 shares.
    row = {"name": "Sam Roe", "title": title, "percent_owned": 12.0, "ownership_value": "$1B"}
    assert "never call it personal money" not in _prompt(officers=[row])


OWNERSHIP_LINE = "Ownership: no shareholder is named in this evidence."


@pytest.mark.parametrize("institutions", [False, True])
def test_the_shared_evidence_forbids_a_claim_nobody_checked(institutions, _no_live_benchmark_lookup):
    out = _make_collected_data()
    if institutions:
        out.holders_response = SimpleNamespace(hedge_funds_data=SimpleNamespace(
            summary=SimpleNamespace(is_positive=True, total_net_flow=1.0,
                                    period_description="Last quarter"), flow_data=[]))
    evidence = C.build_financial_context(out)
    assert ("Institutions (13F" in evidence) is institutions, "anti-vacuity"
    assert evidence.count(OWNERSHIP_LINE) == 1
    line = next(l for l in evidence.splitlines() if OWNERSHIP_LINE in l)
    assert "Never say that nobody holds a large or controlling stake" in line
    assert "never call the ownership dispersed" in line


def test_the_figures_reach_the_prompt_and_never_the_app(_no_live_benchmark_lookup):
    """The whole way: collected holders, the assembled report, the insight's own job."""
    out = _make_collected_data()
    out.holders_response = HoldersResponse(
        symbol="ARM",
        shareholder_breakdown=_breakdown(90.1, [("Vanguard", 5.5)]).shareholder_breakdown)
    report = C.TickerReportDataCollector().assemble_report(out, np_.stage_a_fallback())
    assert report["_scoring_inputs"]["ownership_base"] == {
        "outside_float_pct": 90.1, "largest_13f": ["Vanguard", 5.5]}
    job = next(j for j in np_.build_narrative_jobs(BUFFETT, "EV", report)
               if j.label == "key_management_insight")
    assert "About 90% of the shares are held outside the public float" in job.prompt
    # The guard against figures nobody gave (point R4) must let these two through.
    said = "About 90% of the shares are not freely traded, and Vanguard holds 5.5%."
    assert job.postprocess(said) == said
    served = TickerReportResponse.model_validate(report).model_dump_json()
    assert "ownership_base" not in served and "outside_float" not in served


def test_the_new_figures_do_not_move_the_quality_score(_no_live_benchmark_lookup):
    report = C.TickerReportDataCollector().assemble_report(
        _make_collected_data(), np_.stage_a_fallback())
    inputs = report["_scoring_inputs"]
    assert "ownership_base" in inputs, "anti-vacuity"
    without = {k: v for k, v in inputs.items() if k != "ownership_base"}
    assert compute_quality_score("warren_buffett", {"_scoring_inputs": inputs}) == \
        compute_quality_score("warren_buffett", {"_scoring_inputs": without})


# ═══ R3: who has left ════════════════════════════════════════════════════════════════════════

NEWEST = date(2026, 12, 1)               # the day of the company's newest filing
ISSUER = "0000050863"


def _before(days):
    return (NEWEST - timedelta(days=days)).isoformat()


def _filed(name, role, *days, issuer=ISSUER, **extra):
    """One Form 4 line per day (days before the company's newest filing)."""
    cik = str(1_000_000 + sum(ord(c) * (i + 1) for i, c in enumerate(name)))
    return [{"companyCik": issuer, "reportingName": name, "reportingCik": cik, "typeOfOwner": role,
             "filingDate": _before(d), "transactionDate": _before(d), "formType": "4", **extra}
            for d in days]


def _others(count):
    """`count` directors who filed this year. Enough of them make a silent person stand out."""
    return [row for i in range(count)
            for row in _filed(f"DIRECTOR {chr(65 + i) * 3}", "director", 0, 200)]


def _listed(rows):
    """The insider list built from `rows`: a person's title is the one on their newest filing."""
    newest = {}
    for row in sorted(rows, key=lambda r: r["filingDate"]):
        newest[row["reportingName"]] = row
    return [_member(_display_name(n), row["typeOfOwner"]) for n, row in newest.items()]


def _gone(rows, **kwargs):
    """{display name: why} of the people off the list."""
    roster = _listed(rows)
    found = former_insiders(roster, rows, today=NEWEST, **kwargs)
    return {r["display_name"]: found[roster_name_key(r["display_name"])] for r in roster
            if roster_name_key(r["display_name"]) in found}


CEO, CFO, COO = "officer: Chief Executive Officer", "officer: CFO", "officer: Chief Operating Officer"


# ── somebody else holds the seat ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("old,new,who", [
    # The three reported cards, with the titles as filed.
    (("GELSINGER PATRICK P", "director, officer: CEO", 700, 640),
     ("Tan Lip Bu", "director, officer: CEO", 620, 300, 20), "Patrick P. Gelsinger"),
    (("MEHTA SANJAY", "officer: VP and Chief Financial Officer", 500, 330),
     ("Turner Michelle L.", "officer: Chief Financial Officer", 300, 10), "Sanjay Mehta"),
    (("Friend Matthew", "officer: EVP: CFO", 400, 120),
     ("Denton David M", "officer: EVP: CFO", 60), "Matthew Friend"),
])
def test_the_reported_companies(old, new, who):
    rows = _filed(*old) + _filed(*new) + _others(3)
    gone = _gone(rows)
    assert list(gone) == [who]
    assert re.fullmatch(r"last filed \d{4}-\d\d-\d\d; (?:CEO|CFO) since \d{4}-\d\d-\d\d: .+",
                        gone[who])
    assert _display_name(new[0]) in gone[who]


def test_only_the_newest_of_three_finance_chiefs_stays():
    rows = (_filed("Scarpelli Michael", CFO, 700, 500) + _filed("Interim Ivy", CFO, 450, 300)
            + _filed("Robbins Brian", CFO, 200, 5) + _others(3))
    assert set(_gone(rows)) == {"Michael Scarpelli", "Ivy Interim"}


@pytest.mark.parametrize("last,first,stays", [(100, 100, True), (100, 99, False), (99, 100, True)])
def test_the_successor_begins_after_the_last_filing(last, first, stays):
    """The same day is a handover somebody may have signed twice: nobody is taken off for it."""
    rows = _filed("Old Olga", CFO, 300, last) + _filed("New Nina", CFO, first, 0) + _others(3)
    assert bool(_gone(rows)) is not stays


@pytest.mark.parametrize("silent,stays", [(180, True), (181, False)])
def test_late_forms_of_a_former_finance_chief(silent, stays):
    """She still filed after he had begun. Half a year of his filings without hers settles it."""
    rows = _filed("Old Olga", CFO, 600, silent) + _filed("New Nina", CFO, silent + 30, 0)
    assert bool(_gone(rows + _others(3))) is not stays
    # Most officers file once a year, so the same silence says nothing about the other titles.
    legal = [dict(r, typeOfOwner="officer: Chief Legal Officer") for r in rows]
    assert _gone(legal + _others(3)) == {}


def test_the_one_who_was_there_first_is_the_one_who_left():
    """A new CFO who has filed once is not replaced by the old one's late forms."""
    rows = _filed("Old Olga", CFO, 380, 300, 0) + _filed("New Nina", CFO, 210) + _others(3)
    assert _gone(rows) == {}


def test_two_who_file_side_by_side_share_the_title():
    """Oracle has two plain "Chief Executive Officer"s."""
    together = _filed("Sicilia Mike", CEO, 700, 400, 190) + _filed("Magouyrk Clay", CEO, 690, 400, 0)
    assert _gone(together + _others(3)) == {}
    same_day = _filed("Sicilia Mike", CEO, 50) + _filed("Magouyrk Clay", CEO, 50)
    assert _gone(same_day + _others(3)) == {}


def test_an_interim_chief_and_the_permanent_one():
    interim = _filed("Interim Ivy", "officer: Interim CFO", 300, 200)
    rows = interim + _filed("New Nina", CFO, 150, 0) + _others(3)
    assert list(_gone(rows)) == ["Ivy Interim"]
    # The other way round: the permanent one left and an interim one signs.
    rows = _filed("Old Olga", CFO, 300, 200) + _filed("Interim Ivy", "officer: Interim CFO", 150, 0)
    assert list(_gone(rows + _others(3))) == ["Olga Old"]


def test_back_in_the_seat_counts_from_the_return():
    """GameStop: interim CFO, back to her old job, CFO again after somebody else had been it."""
    back = (_filed("Back Bea", "officer: Interim CFO", 900) + _filed("Back Bea", "officer: SVP", 600)
            + _filed("Back Bea", CFO, 100, 0))
    rows = back + _filed("Middle Mel", CFO, 800, 300) + _others(3)
    assert list(_gone(rows)) == ["Mel Middle"]


def test_somebody_who_comes_back_is_listed_again():
    """With the next filing. A late form would look the same, so nobody is taken off for it."""
    rows = _filed("Old Olga", CFO, 400, 300) + _filed("New Nina", CFO, 200, 100) + _others(3)
    assert list(_gone(rows)) == ["Olga Old"]
    assert _gone(rows + _filed("Old Olga", CFO, 0)) == {}


@pytest.mark.parametrize("role", [
    "director", "director:", "officer: President", "officer: Group President",
    "officer: Division President", "officer: Segment President", "officer: Regional President, EMEA",
    "officer: Executive Vice President", "officer: Senior Vice President", "officer: EVP",
    "officer: Vice President, Finance", "officer: Co-Chief Executive Officer", "officer: Co-CEO",
    "officer: Co-President; CEO CIB", "officer: Deputy Chief Financial Officer",
    "officer: Vice Chief Financial Officer", "officer: Assistant CFO", "officer: See Remarks",
    "officer: Former Chief Executive Officer", "officer:", "other: Former CEO", "", None, 7,
])
def test_a_title_several_people_can_hold_removes_nobody(role):
    rows = _filed("Old Olga", role, 300, 200) + _filed("New Nina", role, 150, 0) + _others(3)
    assert H._seats(role) == frozenset()
    assert _gone(rows) == {}


@pytest.mark.parametrize("theirs", [
    "officer: CEO, Intel Products", "officer: CEO Amazon Web Services", "officer: US CEO",
    "officer: CEO & President of North America", "officer: Chief Exec Officer - Cloud",
])
def test_the_head_of_a_part_never_replaces_the_head_of_the_company(theirs):
    rows = _filed("Boss Bob", CEO, 300, 200) + _filed("Part Pam", theirs, 150, 0) + _others(3)
    assert _gone(rows) == {}


@pytest.mark.parametrize("theirs", [
    "officer: SVP, CFO Europe", "officer: CFO, Data Center Group", "officer: VP Finance, CFO Cloud",
])
def test_the_finance_chief_of_a_part_is_not_the_finance_chief(theirs):
    rows = _filed("Boss Bob", CFO, 300, 200) + _filed("Part Pam", theirs, 150, 0) + _others(3)
    assert _gone(rows) == {}


def test_a_president_of_one_unit_is_replaced_in_that_unit_only():
    """Teradyne: Burns led Semiconductor Test before Poulin; Product Test is another seat."""
    rows = (_filed("BURNS RICHARD JOHN", "officer: President, Semiconductor Test", 400, 300)
            + _filed("Mills Regan", "officer: President, Product Test", 400, 300)
            + _filed("Poulin Shannon John", "officer: President, Semiconductor Test", 150, 0)
            + _others(3))
    assert list(_gone(rows)) == ["Richard John Burns"]


@pytest.mark.parametrize("first,second,same", [
    ("EVP: CFO", "Chief Financial Officer", True),
    ("VP and Chief Financial Officer", "CFO", True),
    ("Principal Financial Officer", "Exec. V.P. & CFO", True),
    ("President & CEO", "Chief Executive Officer", True),
    ("Co-Founder, CEO", "CEO", True),
    ("EVP, Chief Legal Officer", "EVP and Chief Legal Officer", True),
    ("Chief Legal Officer", "Chief Commercial Officer", False),
    ("Sr. V.P. - Chief People Officer", "SR VP, CHIEF PEOPLE OFFICER", True),
    # AbbVie: "Chief Operations Officer" runs the plants; the COO is Robert Michael.
    ("Pres & Chief Operating Officer", "EVP, Chief Operations Officer", False),
    ("Chief Accounting Officer", "Chief Financial Officer", False),
])
def test_when_two_titles_are_one_seat(first, second, same):
    rows = (_filed("Old Olga", f"officer: {first}", 300, 200)
            + _filed("New Nina", f"officer: {second}", 150, 0) + _others(3))
    assert list(_gone(rows)) == (["Olga Old"] if same else [])


def test_two_seats_must_both_be_taken():
    both = _filed("Old Olga", "officer: CFO & COO", 300, 200) + _others(3)
    nina, carl = _filed("New Nina", CFO, 150, 0), _filed("Coo Carl", COO, 150, 0)
    assert _gone(both + nina) == {}
    why = _gone(both + nina + carl)["Olga Old"]
    assert "CFO since" in why and "COO since" in why


# ── who is never taken off ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("profile,filed", [
    ("Lip-Bu Tan", "Tan Lip Bu"), ("Mr. Stéphane Bancel", "Bancel Stephane"),
    ("Carol B. Tomé", "TOME CAROL B"), ("Michael S. Dell", "DELL MICHAEL S"),
    ("Tim O'Hara", "OHARA TIM"), ("Sundar Pichai", "Pichai Sundar"),
])
def test_the_profiles_ceo_always_stays(profile, filed):
    """Whatever the filings say: silent for 500 days, and somebody else signs as CEO since."""
    sitting = _filed(filed, "director, officer: Chief Executive Officer", 900, 600, 500)
    rows = sitting + _filed("Other Otto", CEO, 400, 0) + _others(9)
    name = _display_name(filed)
    assert name in _gone(rows), "anti-vacuity: the filings alone would take him off"
    assert name not in _gone(rows, ceo_name=profile)


@pytest.mark.parametrize("profile", [None, "", 7, "Josh D'Amaro", "  "])
def test_without_a_matching_name_the_newest_ceo_stays(profile):
    """Disney's profile says "Josh", the filings "Joshua": a nickname must not unseat him."""
    rows = (_filed("D'Amaro Joshua", "director, officer: CEO", 600, 480)
            + _filed("Iger Robert", CEO, 900, 700) + _others(9))
    assert list(_gone(rows, ceo_name=profile)) == ["Robert Iger"]


@pytest.mark.parametrize("role", [
    "10 percent owner", "director, 10 percent owner", "10% owner",
    "director, 10 percent owner, officer: CFO",
])
def test_a_ten_percent_owner_always_stays(role):
    """An owner files when shares move, which can be never."""
    rows = _filed("Owner Olaf", role, 900, 700) + _filed("New Nina", CFO, 300, 0) + _others(9)
    assert _gone(rows) == {}
    # The list can carry an older title: the newest filing counts as well.
    roster = [_member("Olaf Owner", "officer: CFO"), _member("Nina New", CFO)]
    assert former_insiders(roster, rows, today=NEWEST) == {}


def test_a_list_is_never_emptied():
    rows = _filed("Old Olga", CFO, 900, 700) + _filed("New Nina", CFO, 300, 0) + _others(9)
    olga, nina = _member("Olga Old", CFO), _member("Nina New", CFO)
    assert former_insiders([olga], rows, today=NEWEST) == {}
    assert list(former_insiders([olga, nina], rows, today=NEWEST)) == ["old olga"]


# ── gone silent ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("last,others,gone", [
    (400, 9, False), (401, 9, True), (700, 9, True), (401, 8, True), (401, 7, False), (700, 1, False),
])
def test_a_regular_filer_who_stopped(last, others, gone):
    """More than 400 days, and only where enough others kept filing (Berkshire has a handful)."""
    why = _gone(_filed("Quiet Quinn", "director", last + 300, last + 100, last) + _others(others))
    assert bool(why) is gone
    if gone:
        assert why["Quinn Quiet"] == (
            f"last filed {_before(last)}, {last} days before the company's newest filing")


@pytest.mark.parametrize("last,gone", [(365, True), (366, False)])
def test_only_people_who_filed_this_year_are_counted_as_others(last, gone):
    seven = [row for i in range(7) for row in _filed(f"DIRECTOR {chr(65 + i) * 3}", "director", last)]
    rows = _filed("Quiet Quinn", "director", 900, 700) + _filed("New Nina", "director", 0) + seven
    assert bool(_gone(rows)) is gone


@pytest.mark.parametrize("days,gone", [
    ((500,), False),                                  # one filing ever
    ((500, 501, 502), False),                         # one quarter
    ((500, 900), False),                              # two filings, more than a year apart
    ((500, 600), True),                               # two quarters of the last year on file
])
def test_somebody_who_rarely_files_is_not_silent(days, gone):
    assert bool(_gone(_filed("Rare Rita", "director", *days) + _others(9))) is gone


def test_an_option_grant_is_a_sign_of_life():
    rows = _filed("Quiet Quinn", "director", 900, 700) + _others(9)
    assert list(_gone(rows)) == ["Quinn Quiet"]
    grant = _filed("Quiet Quinn", "director", 100, securityName="Stock Option (right to buy)",
                   transactionType="A-Award")
    assert _gone(rows + grant) == {}


def test_two_people_of_one_name_are_judged_by_the_newest_filing():
    father = _filed("Knight Travis", "director", 900, 700)
    son = [dict(r, reportingCik="1999999") for r in _filed("Knight Travis", "director", 100)]
    assert _gone(father + son + _others(9)) == {}
    assert list(_gone(father + _others(9))) == ["Travis Knight"], "anti-vacuity"


# ── input that is missing, broken or about another company ──────────────────────────────────

GONE_ROWS = _filed("Old Olga", CFO, 300, 200) + _filed("New Nina", CFO, 150, 0) + _others(3)


@pytest.mark.parametrize("rows", [None, "x", 7, {}, [], [None, 7, "x", {}], [{"filingDate": _before(3)}]])
def test_without_usable_filings_everybody_stays(rows):
    roster = _listed(GONE_ROWS)
    assert former_insiders(roster, rows, today=NEWEST) == {}
    assert without_former_insiders(roster, rows, ISSUER, today=NEWEST) == roster


@pytest.mark.parametrize("roster", [None, "x", 7, {}, [], [None, 7, {}], [{"display_name": None}]])
def test_a_broken_list_is_answered_with_nobody(roster):
    assert former_insiders(roster, GONE_ROWS, today=NEWEST) == {}
    if isinstance(roster, list):
        assert without_former_insiders(roster, GONE_ROWS, ISSUER, today=NEWEST) == roster


@pytest.mark.parametrize("junk", [
    {"filingDate": None}, {"filingDate": ""}, {"filingDate": "soon"}, {"filingDate": 20261201},
    {"filingDate": "2026-02-30"}, {"filingDate": _before(-2)}, {"filingDate": "2099-01-01"},
    {"reportingName": None, "reportingCik": None}, {"reportingName": "", "reportingCik": "0"},
])
def test_a_broken_line_proves_nothing(junk):
    """A mistyped 2099 date must neither make somebody the newest filer nor all others silent."""
    old = _filed("Old Olga", CFO, 300, 200) + _others(9)
    broken = dict(_filed("New Nina", CFO, 0)[0], **junk)
    assert _gone(old) == {}
    roster = _listed(old) + [_member("Nina New", CFO)]
    assert former_insiders(roster, old + [broken], today=NEWEST) == {}


def test_the_filing_of_tomorrow_counts():
    """Filed late in New York, dated the next day in London: not a mistyped date."""
    rows = _filed("Old Olga", CFO, 300, 200) + _filed("New Nina", CFO, -1) + _others(3)
    assert list(_gone(rows)) == ["Olga Old"]


def test_somebody_the_filings_do_not_name_stays():
    roster = _listed(GONE_ROWS) + [_member("Ghost Gale", CFO), _member("", CFO)]
    assert list(former_insiders(roster, GONE_ROWS, today=NEWEST)) == ["old olga"]


def test_another_companys_officers_take_no_seat():
    """The feed also holds filings the company made as an owner of OTHER companies (Berkshire)."""
    foreign = _filed("New Nina", CFO, 150, 0, issuer="0000021344")
    rows = _filed("Old Olga", CFO, 300, 200) + foreign + _others(3)
    roster = _listed([r for r in rows if r not in foreign])
    assert without_former_insiders(roster, rows, ISSUER, today=NEWEST) == roster
    # They do not stop the check of this company's own people either.
    kept = without_former_insiders(_listed(GONE_ROWS), GONE_ROWS + foreign, ISSUER, today=NEWEST)
    assert "Olga Old" not in [r["display_name"] for r in kept]
    # No issuer to tell them apart: nobody can be judged.
    assert former_insiders(_listed(rows), rows, today=NEWEST) == {}
    assert without_former_insiders(roster, rows, None, today=NEWEST) == roster


def test_the_removal_is_logged_with_its_reason(caplog):
    roster = _listed(GONE_ROWS)
    before = [dict(r) for r in roster]
    with caplog.at_level(logging.INFO, logger=H.__name__):
        kept = without_former_insiders(roster, GONE_ROWS, ISSUER, symbol="INTC", today=NEWEST)
    assert [r["display_name"] for r in kept] == [
        r["display_name"] for r in roster if r["display_name"] != "Olga Old"]
    assert roster == before, "the caller's list is not changed"
    assert (f"[insider-roster] INTC: 1 of 5 people no longer hold the post on file and are not "
            f"listed: Olga Old (last filed {_before(200)}; CFO since {_before(150)}: Nina New)"
            ) in caplog.text


def test_a_defect_in_the_check_costs_nobody_their_row(monkeypatch, caplog):
    def boom(*a, **k):
        raise ValueError("bad row")
    monkeypatch.setattr(H, "former_insiders", boom)
    roster = _listed(GONE_ROWS)
    assert without_former_insiders(roster, GONE_ROWS, ISSUER, symbol="INTC") == roster
    assert "[insider-roster] INTC: could not tell who has left" in caplog.text
    assert "ValueError: bad row" in caplog.text


# ── the report uses it, on both ways to its roster ──────────────────────────────────────────

def _recent(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")


def _form4(name, role, days, security="Common Stock"):
    row = _filed(name, role, 0)[0]
    return dict(row, filingDate=_recent(days), transactionDate=_recent(days + 2), symbol="INTC",
                transactionType="S-Sale", acquisitionOrDisposition="D", directOrIndirect="D",
                securityName=security, securitiesTransacted=100, price=20.0,
                securitiesOwned=50_000)


INTEL = [
    _form4("GELSINGER PATRICK P", "director, officer: CEO", 640),
    _form4("Tan Lip Bu", "director, officer: CEO", 600), _form4("Tan Lip Bu", "director, officer: CEO", 9),
    _form4("Zinsner David", "officer: EVP, CFO", 30),
    # Options only, so the holdings carry neither: `_km_unlisted` adds this year's other filers.
    _form4("Chips Carl", "officer: Chief Technology Officer", 200, "Employee Stock Option"),
    _form4("Chips Cora", "officer: Chief Technology Officer", 100, "Employee Stock Option"),
]


@pytest.mark.parametrize("holders", [
    None,                                               # derived from the report's own rows
    SimpleNamespace(ownership_detail=SimpleNamespace(   # read from the Holders tab's build
        insider_holdings=insider_holdings_from_rows(INTEL))),
])
def test_the_reports_officer_list_drops_who_has_left(holders):
    def names(rows):
        out = SimpleNamespace(ticker="INTC", holders_response=holders, insider_trades=rows,
                              insider_unavailable=False)
        listed = C._key_management_roster(out, INTEL, ISSUER, "Lip-Bu Tan")
        return sorted(r["display_name"] for r in listed)

    assert names(INTEL) == ["Cora Chips", "David Zinsner", "Lip Bu Tan"]
    # The raw filings of the year are what tells. Without them everybody stays.
    assert names(None) == ["David Zinsner", "Lip Bu Tan", "Patrick P. Gelsinger"]


def test_the_report_hands_over_the_profiles_ceo():
    """Built through the report's own section builder: whom the profile names stays."""
    out = _make_collected_data(ticker="INTC")
    out.insider_trades = INTEL
    listed = {}
    for ceo in ("Lip-Bu Tan", "Patrick Gelsinger"):
        out.profile = {**out.profile, "ceo": ceo, "cik": ISSUER}
        C.TickerReportDataCollector()._build_sections(out)
        listed[ceo] = {r["name"] for r in out.key_management_partial["officers"]}
    assert "Lip Bu Tan" in listed["Lip-Bu Tan"]
    assert "Patrick P. Gelsinger" not in listed["Lip-Bu Tan"]
    assert "Patrick P. Gelsinger" in listed["Patrick Gelsinger"]


# ── (d) one person, many funds ───────────────────────────────────────────────────────────────

AKTS = [                                                 # 2026-01-20, every row as filed
    _row("MPM Bioventures 2018 (B), L.P.", "PN", 206_964, 0, 0.4),
    _row("Luke Evnin", "IN", 0, 5_082_483, 9.5),
    _row("Todd Foley", "IN", 2_103, 4_235_403, 8),
    _row("MPM BioVentures 2018 LLC", "OO", 0, 4_235_403, 7.9),
    _row("Ansbert Gadicke", "IN", 0, 10_260_064, 19.3),
    _row("MPM Asset Management LLC", "OO", 341_709, 0, 0.6),
    _row("MPM Bioventures 2018, L.P.", "PN", 3_950_528, 0, 7.4),
    _row("MPM Asset Management Investors BV2018 LLC", "OO", 77_911, 0, 0.1),
    _row("MPM Oncology Innovations Fund LP", "PN", 847_080, 0, 1.6),
    _row("Oncology Impact Private Investment Fund 2, L.P.", "PN", 4_835_872, 0, 9.1),
    _row("MPM Oncology Investments 2 LLC", "OO", 0, 4_835_872, 9.1),
    _row("MPM Oncology Innovations Fund GP LLC", "OO", 0, 847_080, 1.6),
    _row("MPM BioVentures 2018 GP LLC", "OO", 0, 4_157_492, 7.8),
]


@pytest.mark.parametrize("order", [1, -1])
def test_a_fund_of_another_signer_is_not_named(order):
    """AKTS: the Oncology Impact fund has 95% as many shares as Luke Evnin reports, and they are
    Ansbert Gadicke's. Evnin's are two other funds' together (4,235,403 + 847,080), Todd Foley's
    are the first one's."""
    assert _holders(AKTS[::order], out=53_372_941) == [
        ("Ansbert Gadicke", "10% Owner through several entities", "10.3M"),
        ("Luke Evnin", "5%+ Owner through several entities", "5.1M"),
        ("Todd Foley", "5%+ Owner through MPM BioVentures 2018 LLC", "4.2M"),
    ]


def test_the_manager_of_two_funds_is_named_when_it_reports_both():
    """AKTS, 2026-01-14: one fund alone is 97% of Helen Kim's shares, their manager has them all."""
    rows = [
        _row("Vida Ventures II-A, LLC", "OO", 0, 157_387, 0.3),
        _row("Vida Ventures II, LLC", "OO", 0, 5_671_825, 10.6),
        _row("VV Manager II LLC", "OO", 0, 5_829_212, 10.9),
        _row("Helen Kim", "IN", 2_103, 5_829_212, 10.9),
    ]
    assert _holders(rows, out=53_372_941) == [
        ("Helen Kim", "10% Owner through VV Manager II LLC", "5.8M")]


def test_a_company_that_shares_only_part_of_the_votes_is_not_named():
    """KG, 2025-05-30: AmTrust reports exactly the votes Leah Karfunkel shares, but she votes 30%
    of her stake alone."""
    rows = [
        _row("Leah Karfunkel", "IN", 339_630, 776_040, 11.2),
        _row("George Karfunkel", "IN", 80_000, 776_040, 8.6),
        _row("Barry D. Zyskind", "IN", 318_714, 776_040, 11),
        _row("Amtrust Financial Services, Inc.", "CO", 776_040, 0, 7.8),
    ]
    assert _holders(rows, out=8_409_819) == [
        ("Leah Karfunkel", "10% Owner", "1.1M"), ("Barry D. Zyskind", "10% Owner", "1.1M")]


SPCX_OUT = 13_180_857_178
THIEL = [                                                # 2026-08-14, the largest of 28 entities
    _row("The Founders Fund II Management, LLC", "OO", 0, 175_152_700, 2.3),
    _row("The Founders Fund II, LP", "PN", 0, 155_393_350, 2),
    _row("The Founders Fund IV Management, LLC", "OO", 0, 74_266_970, 1),
    _row("Peter Thiel", "IN", 17_446_745, 409_859_280, 5.5),
    _row("Lembas II, LP", "PN", 0, 52_969_150, 0.7),
    _row("The Founders Fund IV, LP", "PN", 0, 50_546_855, 0.7),
    _row("FF Upper Tier GP, LLC", "OO", 0, 43_221_060, 0.6),
]
WILSON = [                                               # LULU, 2026-09-03
    _row("Wilson 5 Foundation Management Ltd.", "CO", 0, 823_612, 0.7),
    _row("Five Boys Investments ULC", "OO", 0, 91_760, 0.1),
    _row("Shannon Wilson", "IN", 0, 1_092_596, 1),
    _row("Low Tide Properties Ltd.", "CO", 0, 225_830, 0.2),
    _row("House of Wilson Ltd.", "CO", 0, 0, 0),
    _row("Dennis J. Wilson", "IN", 3_852, 9_566_999, 8.6),
    _row("Anamered Investments Inc.", "CO", 0, 4_755_217, 4.3),
    _row("Wilson 5 Foundation", "OO", 0, 823_612, 0.7),
    _row("LIPO Investments (USA), Inc.", "CO", 0, 3_401_596, 3.1),
]


def test_a_stake_spread_over_several_funds_says_so():
    """SpaceX printed "Peter Thiel, 427.3M, $56.7B": his funds' shares, he votes 4% of them alone."""
    assert _holders(WILSON, out=116_282_724) == [
        ("Dennis J. Wilson", "5%+ Owner through several entities", "9.6M")]
    [(name, title, shares)] = _holders(THIEL, out=SPCX_OUT)
    assert (name, shares) == ("Peter Thiel", "427.3M") and title.endswith(" through several entities")


MAS = [                                                  # MTZ, 2026-08-13
    _row("Mas Equity Partners III, LLC", "CO", 0, 276_000, 0.3),
    _row("Jorge Mas", "IN", 10_222_170, 1_649_941, 14.8),
    _row("Jorge Mas Holdings I, LLC", "CO", 5_665_484, 0, 7.1),
    _row("Jorge Mas Holdings, LLC", "CO", 5_665_484, 0, 7.1),
    _row("Jorge Mas Irrevocable Family Trust", "OO", 0, 848_941, 1.1),
    _row("Jose Ramon Mas Irrevocable Family Trust", "OO", 0, 425_000, 0.5),
    _row("Mas Equity Partners, LLC", "CO", 0, 276_000, 0.3),
    _row("Mas Family Foundation Inc.", "CO", 0, 100_000, 0.1),
]
INTRATOR = [                                             # CRWV, 2026-08-14
    _row("Omnadora Management LLC", "OO", 0, 23_449_276, 4.7),
    _row("Omnadora Capital LLC", "OO", 0, 23_449_276, 4.7),
    _row("Intrator Family Trust", "OO", 0, 2_290_320, 0.5),
    _row("Intrator Family GST-Exempt Trust", "OO", 0, 4_576_000, 0.9),
    _row("Michael N Intrator", "IN", 27_531_884, 23_449_276, 10.1),
]


@pytest.mark.parametrize("rows,out,shown", [
    (MAS, 80_493_595, "11.9M"), (INTRATOR, 563_333_796, "51.0M"),
])
def test_shares_counted_twice_do_not_make_several_entities(rows, out, shown):
    """A company and its parent report the same shares, so the rows add up to the whole stake
    although both men hold a third or more of it in their own name."""
    assert [(t, n) for _, t, n in _holders(rows, out=out)] == [("10% Owner", shown)]


def _spread(*entities, sole=0, shares=15_000_000, role=None):
    """The title of somebody with 10% of the company who shares the votes with these entities."""
    rows = [_g("Sam Roe", "IN", shares, **_together(shares - sole, sole)),
            *(_g(name, code, held) for name, code, held in entities)]
    roster = [_member("Sam Roe", role, 5_000)] if role else []
    return _holders(rows, roster)[0][1]


SEVERAL = "10% Owner through several entities"


@pytest.mark.parametrize("entities,title", [
    ([("Roe One LP", "PN", 7_000_000), ("Roe Two LP", "PN", 6_500_000)], SEVERAL),   # nine tenths
    ([("Roe One LP", "PN", 7_000_000), ("Roe Two LP", "PN", 6_499_999)], "10% Owner"),
    ([("Roe 2020 Trust", "OO", 7_500_000), ("Roe 2021 Trust", "OO", 7_500_000)], SEVERAL),
    ([("Roe One LP", "PN", 14_800_000)], "10% Owner"),                               # only one
    # One row served twice is one entity, two sister funds are two.
    ([("Roe One LP", "PN", 7_500_000)] * 2, "10% Owner"),
    ([("Roe Fund (A), LP", "PN", 7_500_000), ("Roe Fund (B), LP", "PN", 7_500_000)], SEVERAL),
    # Only what holds fewer shares than the person can be a part of them.
    ([("Roe One LP", "PN", 60_000_000), ("Roe Two LP", "PN", 7_500_000)], "10% Owner"),
    ([("Roe One LP", "PN", 14_800_000), ("Roe Two LP", "PN", 0)], "10% Owner"),
    # A person, a manager and a page header are no entity that holds them.
    ([("Roe One LP", "PN", 7_500_000), ("Ann Roe", "IN", 7_500_000)], "10% Owner"),
    ([("Roe One LP", "PN", 7_500_000), ("Grace Bank", "IN", 7_500_000)], "10% Owner"),
    ([("Roe One LP", "PN", 7_500_000), ("Roe Advisers LLC", "IA", 7_500_000)], "10% Owner"),
    ([("Roe One LP", "PN", 7_500_000), ("Page 3 of 9", "OO", 7_500_000)], "10% Owner"),
    # One that reports all of them is named instead.
    ([("Roe One LP", "PN", 7_500_000), ("Roe Two LP", "PN", 7_500_000),
      ("Roe Holdings LLC", "OO", 15_000_000)], "10% Owner through Roe Holdings LLC"),
])
def test_when_several_entities_hold_the_stake(entities, title):
    assert _spread(*entities) == title
    assert _spread(*entities[::-1]) == title


HALVES = [("Roe One LP", "PN", 7_500_000), ("Roe Two LP", "PN", 7_500_000)]


@pytest.mark.parametrize("count", [None, "", "n/a", "0", "-7500000", NAN, INF, "nan", "1e400", [], {}])
def test_an_entity_with_a_broken_count_holds_nothing(count):
    broken = _g("Roe Two LP", "PN", 7_500_000, amountBeneficiallyOwned=count, soleVotingPower=count)
    person = _g("Sam Roe", "IN", 15_000_000, **_together(15_000_000))
    for others in ([broken], [_g(*HALVES[0]), broken]):
        assert _holders([person, *others]) == [("Sam Roe", "10% Owner", "15.0M")]


@pytest.mark.parametrize("sole,title", [
    (1_499_999, SEVERAL), (1_500_000, "10% Owner"), (15_000_000, "10% Owner"),
])
def test_somebody_who_votes_a_tenth_alone_does_not_hold_it_through_several(sole, title):
    assert _spread(*HALVES, sole=sole) == title


@pytest.mark.parametrize("role,title", [
    ("director", "director, 10% Owner through several entities"),
    ("director, officer: CEO", "director, CEO, 10% Owner through several entities"),
    ("10 percent owner", SEVERAL),
])
def test_several_entities_are_told_as_one_is(role, title):
    assert _spread(*HALVES, role=role) == title


# ── (e) all votes shared, and the filing names nobody who holds the shares ──────────────────

GRACIAS = [_row("Antonio J. Gracias", "IN", 0, 503_414_530, 6.5)]            # SPCX, 2026-08-11
DAVIS = [_row("Charles A. Davis", "IN", 111_670, 16_410_463, 7.3)]           # BETA, 2026-08-14
WOOD = [_row("Anthony J. Wood", "IN", 1_343_156, 17_178_111, 12.83)]         # ROKU


def test_votes_shared_with_somebody_the_filing_does_not_name():
    """SpaceX's card gave one director 503.4M shares, $66.8B; he votes none of them alone."""
    [(_, title, shares)] = _holders(GRACIAS, [_member("Antonio Gracias", "director", 5_000)], SPCX_OUT)
    assert (title, shares) == ("director, votes shared with others", "503.4M")
    assert _holders(DAVIS, out=226_018_350) == [
        ("Charles A. Davis", "5%+ Owner, votes shared with others", "16.5M")]


@pytest.mark.parametrize("role,title", [
    ("director", "director, votes shared with others"),
    ("director:", "director, votes shared with others"),
    ("director, 10 percent owner", "director, 10 percent owner, votes shared with others"),
    ("10 percent owner", "10% Owner, votes shared with others"),
    # An office: a founder shares the votes with his own family's trusts (ROKU, OKLO).
    ("director, 10 percent owner, officer: CEO and Chairman BOD",
     "director, 10 percent owner, CEO and Chairman BOD"),
    ("director, officer: Co-Founder", "director, Co-Founder"), ("officer: CFO", "CFO"),
    ("director, other: See Remarks", "director, other: See Remarks"),
    ("director emeritus", "director emeritus"), ("managing director", "managing director"),
])
def test_shared_votes_are_told_only_of_somebody_without_an_office(role, title):
    assert _holders(WOOD, [_member("Anthony Wood", role, 5_000)], 133_989_884)[0][1] == title


@pytest.mark.parametrize("sole,shared,told", [
    (0, 15_000_000, True), (None, 15_000_000, True), (1_499_999, 13_500_001, True),
    (1_500_000, 13_500_000, False), (0, 13_500_000, True), (0, 13_499_999, False),
    (15_000_000, 0, False), (0, None, False), (0, "n/a", False), (0, NAN, False),
    (None, None, False),
])
def test_how_many_votes_are_shared(sole, shared, told):
    person = _g("Sam Roe", "IN", 15_000_000, soleVotingPower=sole, sharedVotingPower=shared)
    assert _holders([person])[0][1] == "10% Owner" + (", votes shared with others" if told else "")


@pytest.mark.parametrize("name,code,held,told", [
    ("Roe Growth LP", "PN", 5_000_000, False), ("Roe Growth LP", "PN", 0, False),
    ("Roe Growth LP", "PN", 60_000_000, False), ("Roe Advisers LLC", "IA", 5_000_000, False),
    ("Ann Roe", "IN", 5_000_000, True), ("Grace Bank", "IN", 5_000_000, True),
    ("Page 3 of 9", "OO", 5_000_000, True),
    (None, "OO", 5_000_000, True),
])
def test_a_filing_that_names_an_entity_does_not_speak_of_others(name, code, held, told):
    rows = [_g("Sam Roe", "IN", 15_000_000, **_together(15_000_000)), _g(name, code, held)]
    assert _holders(rows)[0][1] == "10% Owner" + (", votes shared with others" if told else "")


# ── (f) the words follow the percent the row prints ─────────────────────────────────────────

USAR = [                                                 # 2026-06-09
    _row("Gutnick Mordechai Zev", "IN", 30_483, 15_550_262, 6.8),
    _row("Springfield Six One Three LLC", "OO", 0, 3_877_565, 1.7),
    _row("Critical Minerals Trust", "OO", 0, 15_550_262, 6.8),
]


def test_a_title_does_not_say_five_percent_beside_four():
    """USA Rare Earth: 6.8% when filed, 4.15% of today's shares, and the row prints 4.15%."""
    km = _card(USAR, [_member("Mordechai Zev Gutnick", "director", 5_000)], 375_783_726)
    [row] = km["top_holders"]
    assert row["title"] == "director, shares held through Critical Minerals Trust"
    assert row["percent_ownership"] is None and round(row["percent_owned"], 2) == 4.15
    [mere] = _card(USAR, out=375_783_726)["top_holders"]
    assert mere["title"] == "shares held through Critical Minerals Trust"


@pytest.mark.parametrize("filed,company,words", [
    (45, 3.0, "shares held"),                            # one share class, all of the company
    (45, 4.999, "shares held"), (45, 5.0, "5%+ Owner"), (45, 9.999, "5%+ Owner"),
    (45, 10.0, "10% Owner"), (45, 44.0, "10% Owner"),
    (12, 8.5, "10% Owner"), (6, 4.5, "5%+ Owner"),       # near enough: the filed one is printed
    (6, 12.0, "10% Owner"),                              # printed again as computed
])
def test_the_words_use_the_printed_percent(filed, company, words):
    shares = 15_000_000
    rows = [_g("Ann Jones", "IN", shares, percentOfClass=str(filed), **_together(shares)),
            _g("Jones Trust", "OO", shares, percentOfClass=str(filed), **_together(shares))]
    out = shares / (company / 100)
    [row] = _card(rows, [_member("Ann Jones", "director", 5_000)], out)["top_holders"]
    assert row["title"] == f"director, {words} through Jones Trust"
    printed = row["percent_ownership"] or row["percent_owned"]
    assert (printed >= 10, printed >= 5) == ("10%" in words, "Owner" in words)
    assert _holders(rows, out=out)[0][1] == f"{words} through Jones Trust"


@pytest.mark.parametrize("filed,title", [("12", "10% Owner"), ("6", "5%+ Owner")])
def test_without_a_share_count_the_filed_percent_is_printed(filed, title):
    [row] = _card([_g("Sam Roe", "IN", 15_000_000, percentOfClass=filed)], out=0)["top_holders"]
    assert (row["title"], row["percent_ownership"]) == (title, float(filed))


@pytest.mark.parametrize("power,title", [
    (_together(0, 15_000_000), "Shareholder"),
    (_together(15_000_000), "Shareholder, votes shared with others"),
])
def test_a_small_stake_of_no_named_entity_claims_no_size(power, title):
    """45% of one share class, 3% of the company."""
    rows = [_g("Sam Roe", "IN", 15_000_000, percentOfClass="45", **power)]
    assert _holders(rows, out=500_000_000)[0][1] == title
    owner = [_member("Sam Roe", "10 percent owner", 5_000)]
    assert _holders(rows, owner, 500_000_000)[0][1] == title


# ── (g) a title fits the row ────────────────────────────────────────────────────────────────

LONG_NAMES = [                                           # the longest of 300 real ones, and worse
    "Flagship Pioneering Special Opportunities Fund II General Partner LLC",
    "Terry Lee Ledbetter and Reta Laurie Ledbetter 2000 Revocable Trust",
    "The Energy & Minerals Group Fund V Accordion, LP", "Roe Trust " + "X" * 200,
    "Donaudampfschifffahrtselektrizitätenhauptbetriebswerkbauunterbeamten-Trust Holdings LP",
]


@pytest.mark.parametrize("name", LONG_NAMES)
@pytest.mark.parametrize("role", [
    None, "10 percent owner", "director", "director, officer: President, CEO and Chairman",
    "director, 10 percent owner, officer: Chairman and Chief Executive Officer",
    "director, 10 percent owner, officer, other: President, Chairman",
])
def test_a_long_entity_name_is_cut_at_a_word(name, role):
    rows = [_g("Sam Roe", "IN", 15_000_000, **_together(15_000_000)),
            _g("Ann Roe", "IN", 15_000_000, **_together(15_000_000)), _g(name, "OO", 15_000_000)]
    title = _holders(rows, [_member("Sam Roe", role, 5_000)] if role else [])[0][1]
    assert len(textwrap.wrap(title, 30)) <= 3
    before, _, rest = title.partition(" through ")
    named, cut, end = rest.partition("…")
    assert before.endswith("10% Owner") and cut
    assert len(named) >= 6 and name.startswith(named) and not named.endswith((" ", ",", "&"))
    # The end of a title is never what is cut off.
    assert end == ("" if role and "director" in role else ", shared with 1 other")


@pytest.mark.parametrize("role,name,title", [
    (None, LONG_NAMES[0], "10% Owner through Flagship Pioneering Special Opportunities Fund II…"),
    ("director, officer: CEO", LONG_NAMES[0],
     "director, CEO, 10% Owner through Flagship Pioneering Special…"),
    ("director, officer: Chief Executive Officer", LONG_NAMES[2],
     "director, Chief Executive Officer, 10% Owner through The Energy…"),
])
def test_what_is_left_of_a_long_name(role, name, title):
    rows = [_g("Sam Roe", "IN", 15_000_000, **_together(15_000_000)), _g(name, "OO", 15_000_000)]
    assert _holders(rows, [_member("Sam Roe", role, 5_000)] if role else [])[0][1] == title


@pytest.mark.parametrize("role,name", [
    ("director, officer: CEO", "Soleus Capital Management, L.P."),
    ("director, officer: Chairman and CEO", "Critical Minerals Trust"),
    (None, "Flagship Pioneering Fund VII General Partner LLC"),
    # Beside a long office the name keeps 16 characters.
    ("director, officer: President and Chief Executive Officer", "Equatorial Trust"),
])
def test_a_name_that_fits_is_left_whole(role, name):
    rows = [_g("Sam Roe", "IN", 15_000_000, **_together(15_000_000)), _g(name, "OO", 15_000_000)]
    title = _holders(rows, [_member("Sam Roe", role, 5_000)] if role else [])[0][1]
    assert title.endswith(f"10% Owner through {name}") and len(textwrap.wrap(title, 30)) <= 3


@pytest.mark.parametrize("role", [
    "director, officer: President and Chief Executive Officer",
    "director, 10 percent owner, officer, other: President, Chairman",
])
def test_several_entities_is_never_cut(role):
    title = _spread(*HALVES, role=role)
    assert title.endswith(", 10% Owner through several entities") and len(textwrap.wrap(title, 30)) <= 3


def test_the_row_in_the_app_has_room_for_every_title():
    """Three lines of small text beside the 120 points of the share count: 183 points on the
    narrowest phone. Of a million titles made from real roles and names, none needs a fourth line
    at 70 characters, the first ones do at 71."""
    assert C._KM_TITLE_CHARS <= 70
    swift = (Path(__file__).resolve().parents[2]
             / "frontend/ios/ios/Views/Molecules/ReportKeyManagementTable.swift").read_text("utf-8")
    row = re.sub(r"//.*", "", swift).split("Text(manager.title)")[1].split("Divider()")[0]
    title, count = row.split(".frame(maxWidth: .infinity, alignment: .leading)")
    assert ".font(AppTypography.caption)" in title and ".lineLimit(3)" in title
    assert ".frame(width: 120, alignment: .trailing)" in count


# ── (h) somebody with an office whose stake is an entity's ──────────────────────────────────

LUCID = [
    _g("Turqi A. Alnowaiser", "IN", 280_420_612, **_together(280_188_185, sole=232_427)),
    _g("Public Investment Fund", "OO", 280_992_324, **_together(280_188_185, sole=804_139)),
    _g("Ayar Third Investment Company", "OO", 280_188_185, **_together(280_188_185)),
]


def test_a_directors_stake_names_the_fund_that_holds_it():
    """Lucid, 2026-12-28: "Turqi A. Alnowaiser, director, 280.4M, $802.0M" are the shares of
    Saudi Arabia's state fund, whose seat on the board he has."""
    roster = [_member("Turqi A. Alnowaiser", "director, 10 percent owner:", 500_000)]
    [(name, title, shares)] = _holders(LUCID, roster, out=317_000_000)
    assert (name, title, shares) == (
        "Turqi A. Alnowaiser", "director, 10% Owner through Public Investment Fund", "280.4M")
    assert np_._NO_OFFICE_TITLE_RE.fullmatch(title), "the prompt never calls it personal money"


@pytest.mark.parametrize("role,shown", [
    ("director, officer: CEO", "director, CEO, 5%+ Owner through Equatorial Trust"),
    ("10 percent owner, officer: CFO", "CFO, 5%+ Owner through Equatorial Trust"),
])
def test_an_officers_office_stays_in_front(role, shown):
    filings = [_g("Beck Peter", "IN", 11_300_000, **_together(11_180_000, sole=120_000)),
               _g("Equatorial Trust", "OO", 11_180_000, **_together(11_180_000))]
    [(_, title, _)] = _holders(filings, [_member("Peter Beck", role, 120_000)])
    assert title == shown
    assert not np_._NO_OFFICE_TITLE_RE.fullmatch(title), "a founder's own stake"


@pytest.mark.parametrize("sole,through", [(1_199_999, True), (1_200_000, False), (9_000_000, False)])
def test_whoever_votes_a_tenth_alone_owns_it_himself(sole, through):
    filings = [_g("Kyle Clark", "IN", 12_000_000, **_together(12_000_000 - sole, sole=sole)),
               _g("Clark Family Trust", "OO", 12_000_000, **_together(12_000_000))]
    [(_, title, _)] = _holders(filings, [_member("Kyle Clark", "director, officer: CEO", 100)])
    assert title == ("director, CEO, 5%+ Owner through Clark Family Trust" if through
                     else "director, CEO")


def test_an_officer_without_an_entity_keeps_the_plain_title():
    filings = [_g("Ann Lee", "IN", 20_000_000, **_together(20_000_000))]
    [(_, title, _)] = _holders(filings, [_member("Ann Lee", "director, officer: CEO", 100)])
    assert title == "director, CEO"


@pytest.mark.parametrize("raw,shown", [
    ("director, 10 percent owner:", "director, 10 percent owner"),
    ("10 percent owner: ", "10 percent owner"),
    ("director, officer: Chief Executive Officer", "director, Chief Executive Officer"),
    ("officer: Chief Operating Officer: Ops", "Chief Operating Officer: Ops"),
    (", director", "director"), ("officer:", "Officer"), (":", "Officer"), ("  ", "Officer"),
])
def test_a_title_never_ends_in_the_tag_s_colon(raw, shown):
    from app.services._insider_common import clean_role_title

    assert clean_role_title(raw) == shown


def test_the_table_of_people_is_not_called_the_top_holders():
    """Companies and funds are never on that list, so "Top Holders" said more than it holds."""
    root = Path(__file__).resolve().parents[2]
    for path in ("backend/app/templates/pdf/report.html",
                 "frontend/ios/ios/Views/Molecules/ReportKeyManagementTable.swift"):
        text = (root / path).read_text(encoding="utf-8")
        assert "Top Individual Holders" in text and "Top Holders" not in text, path


def test_ask_cay_ai_reads_a_role_as_the_one_on_that_filing():
    from app.services import chat_ownership_tool

    how = " ".join(chat_ownership_tool._HOW_TO_READ.split())
    assert "A role is the one on that filing, and people who have left stay listed" in how
    assert "never that they hold the post now" in how


def test_report_chat_keeps_every_holder_with_a_fund_in_the_title():
    """Three holders with the longer titles; at 260 characters the last one was dropped."""
    from app.services import chat_context_resolver as C

    title = "10% Owner through Soleus Capital Management, L.P., shared"
    rows = [{"name": f"Person Number {i}", "title": title, "ownership": "12.3M", "ownership_value": "$1.2B"}
            for i in range(3)]
    [(head, items, cap)] = C._management_figures({"key_management": {"top_holders": rows, "officers": []}})
    line, kept = C._fit_items_counted(head, items, cap)
    assert kept == 3 and line.count("Soleus Capital Management, L.P.") == 3, line


def test_under_five_percent_the_title_stays_the_role():
    """A tagged 10% owner is listed at any filed stake; the stake itself is too small to name."""
    small = int(SHARES_OUT * 0.03)
    filings = [_g("Kim Lee", "IN", small, **_together(small)),
               _g("Lee Family Trust", "OO", small, **_together(small))]
    roster = [_member("Kim Lee", "director, 10 percent owner:", 10_000)]
    assert _holders(filings, roster)[0][1] == "director, 10 percent owner"
    # Whose votes they are can be told of any stake.
    assert _holders(filings[:1], roster)[0][1] == (
        "director, 10 percent owner, votes shared with others")


def test_a_missing_sole_vote_is_none_of_the_shares():
    rows = [{**LUCID[0], "soleVotingPower": None}, *LUCID[1:]]
    roster = [_member("Turqi A. Alnowaiser", "director, 10 percent owner:", 500_000)]
    [(_, title, _)] = _holders(rows, roster, out=317_000_000)
    assert title == "director, 10% Owner through Public Investment Fund"


# ── (i) nobody files for the company: the chief from its profile ────────────────────────────

@pytest.mark.parametrize("ceo,name,title", [
    ("Mr. Daniel G. Ek", "Daniel G. Ek", "CEO"),            # read "Daniel G. Ek Mr"
    ("Ricardo Ramos Rodriguez", "Ricardo Ramos Rodriguez", "CEO"),
    ("  Dr.  Lisa T. Su  Ph.D. ", "Lisa T. Su Ph.D.", "CEO"),
    ("H. Lawrence Culp Jr.", "H. Lawrence Culp Jr.", "CEO"),
    ("Drew Houston", "Drew Houston", "CEO"),                 # "Dr" only as a word of its own
    ("Ms. Lynn J. Good", "Lynn J. Good", "CEO"), ("MRS Jane Fraser", "Jane Fraser", "CEO"),
    ("Mr.", "Data unavailable", "Officer"),
    ("", "Data unavailable", "Officer"),
    ("   ", "Data unavailable", "Officer"),
    (None, "Data unavailable", "Officer"),
    (["Ann Lee"], "Data unavailable", "Officer"),
])
def test_the_chief_of_the_profile_keeps_the_order_of_the_name(ceo, name, title):
    [row] = C._build_key_management([], {"ceo": ceo}, 10.0, symbol="X", today=TODAY)["officers"]
    assert (row["name"], row["title"]) == (name, title)
