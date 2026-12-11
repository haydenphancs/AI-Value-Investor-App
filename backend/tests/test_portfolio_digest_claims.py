"""Weekly AI portfolio digest — do the model's sentences AGREE with the rows?
(`portfolio_digest_claims`, wired into `portfolio_digest_service.validate_answer`).

Pure: no network. The facts below are built by the production `build_facts`:

  movers (shown):   BTCUSD +7.5% (CoinGecko), NVDA -4.3%, AAPL +1.2%;  JNJ: no weekly figure
  weights:          NVDA 31, AAPL 29, JNJ 25, BTCUSD 15
  largest sector:   Technology (Healthcare also held); largest industry: Semiconductors
  quality (4 considered): Financial Health 2 Solid or High · 1 Moderate · 1 Not rated;
                          Growth 4 Not rated
  earnings:         AAPL Thu Dec 17 after the close; NVDA Mon Dec 14 time not announced

Every must-reject row names the code AND rule it must raise; every must-pass row is an honest
sentence the checks must leave alone (over-blocking costs a re-ask, then a degraded digest).
"""

from __future__ import annotations

import time
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from app.services import portfolio_digest_claims as c
from app.services import portfolio_digest_facts as f
from app.utils.market_hours import ET

_WEEK = f.covered_week(datetime(2026, 12, 12, 10, 0, tzinfo=ET))
_TODAY = date(2026, 12, 12)


def _insights(**over):
    base = dict(
        score=38, zone="red", effective_holdings=4.24, message="Somewhat concentrated",
        sector_count=2, holdings_count=4, total_value=987654.32,
        holdings=[
            SimpleNamespace(ticker="NVDA", status="scored", weight=31.0, sector="Technology",
                            size="Mega Cap"),
            SimpleNamespace(ticker="AAPL", status="scored", weight=29.0, sector="Technology",
                            size="Mega Cap"),
            SimpleNamespace(ticker="JNJ", status="scored", weight=25.0, sector="Healthcare",
                            size="Large Cap"),
            SimpleNamespace(ticker="BTCUSD", status="scored", weight=15.0, sector=None, size=None),
        ],
        concentration=SimpleNamespace(
            largest_ticker="NVDA", largest_pct=31.0, top3_pct=85.0, top5_pct=100.0,
            top_sector="Technology", top_sector_pct=60.0,
            top_sector_industries=[SimpleNamespace(name="Semiconductors", percentage=31.0)],
        ),
    )
    base.update(over)
    return SimpleNamespace(**base)


def _quality():
    return f.QualityMix(
        considered=4,
        dimensions=(
            ("Financial Health", (("Solid or High", 2), ("Moderate", 1), ("Soft or Low", 0),
                                  ("Not rated", 1))),
            ("Growth", (("Solid or High", 0), ("Moderate", 0), ("Soft or Low", 0),
                        ("Not rated", 4))),
        ),
        band_labels=("Solid or High", "Moderate", "Soft or Low", "Not rated"),
    )


def _facts(**over):
    kw = dict(
        week=_WEEK, today=_TODAY, entered_tickers=["NVDA", "AAPL", "JNJ", "BTCUSD"],
        moves=[f.WeeklyMove("NVDA", -4.31, f.SOURCE_FMP), f.WeeklyMove("AAPL", 1.2, f.SOURCE_FMP),
               f.WeeklyMove("JNJ", None, reason=f.REASON_NO_BARS),
               f.WeeklyMove("BTCUSD", 7.5, f.SOURCE_COINGECKO)],
        events=[f.EarningsEvent("AAPL", date(2026, 12, 17), f.TIMING_AFTER_CLOSE),
                f.EarningsEvent("NVDA", date(2026, 12, 14), None)],
        quality=_quality(),
    )
    kw.update(over)
    return f.build_facts(kw.pop("insights", _insights()), **kw)


def _found(text, facts=None, field="movers"):
    facts = facts or _facts()
    return [(v.code, v.rule) for v in c.check_claims({field: text}, (field,), facts.claims)]


# ── must reject ──────────────────────────────────────────────────────────────────────────

_MUST_REJECT = [
    # direction
    ("BTCUSD fell over the week while NVDA rose.", c.CLAIM_DIRECTION, "wrong"),
    ("Every holding in this portfolio fell this week.", c.CLAIM_DIRECTION, "unanchored"),
    ("Every holding in this portfolio fell this week.", c.CLAIM_QUANTIFIER, "word"),
    ("The portfolio rose over the week.", c.CLAIM_DIRECTION, "unanchored"),
    ("Nvidia fell over the week.", c.CLAIM_DIRECTION, "unanchored"),        # a name, not a ticker
    ("JNJ fell over the week.", c.CLAIM_DIRECTION, "not_shown"),            # no weekly figure
    ("AAPL was unchanged over the week.", c.CLAIM_DIRECTION, "wrong"),      # +1.2%
    ("Gains came from NVDA and BTCUSD.", c.CLAIM_DIRECTION, "wrong"),       # NVDA fell
    ("BTCUSD rose, as did NVDA.", c.CLAIM_DIRECTION, "wrong"),
    ("NVDA and AAPL fell.", c.CLAIM_DIRECTION, "wrong"),                    # AAPL rose
    ("BTCUSD up, NVDA up.", c.CLAIM_DIRECTION, "wrong"),
    ("BTC rose while NVDA closed higher.", c.CLAIM_DIRECTION, "wrong"),
    ("NVDA ended the week in the green.", c.CLAIM_DIRECTION, "wrong"),
    ("NVDA rose, then fell.", c.CLAIM_DIRECTION, "unanchored"),
    # quantifiers
    ("NVDA rose the most over the week.", c.CLAIM_QUANTIFIER, "word"),
    ("Caydex rates all of the largest holdings Solid or High for Growth.", c.CLAIM_QUANTIFIER, "word"),
    ("The rest of the holdings carry the remaining value.", c.CLAIM_QUANTIFIER, "word"),
    ("Only NVDA fell.", c.CLAIM_QUANTIFIER, "word"),
    ("Technology holds much of the value.", c.CLAIM_QUANTIFIER, "word"),
    # rank
    ("NVDA had the largest move of the week.", c.CLAIM_RANK, "not_first"),      # BTCUSD did
    ("The largest gain was AAPL's.", c.CLAIM_RANK, "not_first"),               # BTCUSD's
    ("AAPL is the largest holding.", c.CLAIM_RANK, "not_first"),               # NVDA is
    ("The largest holdings are NVDA and JNJ.", c.CLAIM_RANK, "not_first"),     # NVDA, AAPL
    ("Healthcare is the largest sector.", c.CLAIM_RANK, "not_first"),
    ("Healthcare leads this portfolio.", c.CLAIM_RANK, "not_first"),
    ("NVDA had the smallest weekly move.", c.CLAIM_RANK, "bottom"),
    ("Technology had the largest moves.", c.CLAIM_RANK, "unsupported"),        # no sector moves
    # ratings
    ("Growth ratings include Solid or High.", c.CLAIM_RATING, "absent"),
    ("Caydex rates the largest holdings Solid or High for Growth.", c.CLAIM_RATING, "absent"),
    ("Financial Health is Solid or High.", c.CLAIM_RATING, "not_all"),         # 2 of 4
    ("The largest holdings are rated Solid or High.", c.CLAIM_RATING, "not_all"),
    ("Financial Health has no Moderate ratings.", c.CLAIM_RATING, "present"),
    ("NVDA is rated Solid or High for Financial Health.", c.CLAIM_RATING, "per_holding"),
    ("Caydex rates NVDA highly.", c.CLAIM_RATING, "per_holding"),
    # dates
    ("AAPL reports on Wednesday.", c.CLAIM_DATE, "wrong_day"),
    ("AAPL reports before the open.", c.CLAIM_DATE, "wrong_timing"),
    ("NVDA reports after the close.", c.CLAIM_DATE, "wrong_timing"),          # time not announced
    ("AAPL reports earnings tomorrow.", c.CLAIM_DATE, "relative"),
    ("AAPL reports next week.", c.CLAIM_DATE, "relative"),
    ("AAPL reports in December.", c.CLAIM_DATE, "month"),
    ("NVDA fell on Tuesday.", c.CLAIM_DATE, "daily_move"),
    ("AAPL reports after the open.", c.CLAIM_DATE, "timing_unknown"),
    # comparisons and size words
    ("NVDA carries more weight than AAPL.", c.CLAIM_COMPARISON, "comparison"),
    ("NVDA outweighs AAPL in this portfolio.", c.CLAIM_COMPARISON, "comparison"),
    ("BTCUSD rose sharply over the week.", c.CLAIM_MAGNITUDE, "word"),
    ("AAPL edged slightly higher.", c.CLAIM_MAGNITUDE, "word"),
    ("BTCUSD posted a solid gain.", c.CLAIM_MAGNITUDE, "band_word"),
    # binding across commas and lists
    ("NVDA, AAPL and BTCUSD rose.", c.CLAIM_DIRECTION, "wrong"),
    ("NVDA, AAPL, and BTCUSD rose.", c.CLAIM_DIRECTION, "wrong"),           # Oxford comma
    ("Gains came from NVDA, AAPL and BTCUSD.", c.CLAIM_DIRECTION, "wrong"),
    ("AAPL, the largest holding, rose.", c.CLAIM_RANK, "not_first"),
    ("The largest holding is AAPL.", c.CLAIM_RANK, "not_first"),
    ("The largest sector is Healthcare, and Technology holds NVDA.", c.CLAIM_RANK, "not_first"),
    ("NVDA and AAPL report on Thursday.", c.CLAIM_DATE, "wrong_day"),
    ("On Thursday AAPL reports, and on Thursday NVDA reports.", c.CLAIM_DATE, "wrong_day"),
    ("AAPL is listed for Thursday, and NVDA for Thursday too.", c.CLAIM_DATE, "wrong_day"),
]


@pytest.mark.parametrize("text,code,rule", _MUST_REJECT)
def test_must_reject(text, code, rule):
    found = _found(text)
    assert (code, rule) in found, (text, found)


# ── must pass ────────────────────────────────────────────────────────────────────────────

_MUST_PASS = [
    "BTCUSD rose over the week while NVDA fell.",
    "BTC rose while NVDA fell.",                          # the crypto pair's base form
    "BTCUSD rose, as did AAPL.",
    "NVDA fell, and BTCUSD and AAPL rose.",
    "NVDA's shares fell over the week.",
    "Gains came from BTCUSD and AAPL, while NVDA declined.",
    "NVDA closed the week lower.",
    "BTCUSD had the largest move of the week.",
    "The largest decline was NVDA's.",
    "The largest gain was BTCUSD's, and NVDA fell.",
    "NVDA is the largest holding and Technology is the largest sector.",
    "The largest holdings are NVDA and AAPL.",
    "Technology is the largest sector, led by NVDA, and the Caydex label reads Somewhat concentrated.",
    "Semiconductors is the largest industry in Technology.",
    "Technology carries the largest share of this portfolio's value this week.",
    "This portfolio is made up of NVDA, AAPL, JNJ and BTCUSD.",
    "Financial Health ratings include Solid or High, Moderate and Not rated.",
    "Financial Health is Solid or High, Moderate and Not rated.",   # unhedged but covers all
    "Growth is Not rated for the largest holdings.",
    "Growth has no Solid or High ratings.",
    "AAPL has an earnings date listed for Thursday, after the close.",
    "NVDA has an earnings date listed for Monday.",
    "AAPL reports after the close on Thursday, and NVDA on Monday.",
    "Healthcare is held through JNJ.",
    "NVDA, the largest holding, fell.",
    "Technology, the largest sector, holds NVDA and AAPL.",
    "AAPL rose, and NVDA had the largest drop.",
    "The value sits across Technology and Healthcare, with NVDA as the largest holding.",
    "BTCUSD gained over the week, AAPL edged higher and NVDA fell.",
    "AAPL is listed to report on Thursday after the close, and NVDA on Monday with no time announced.",
    "Thursday brings the AAPL report, after the close.",
    "Financial Health ratings include Solid or High, Moderate and Not rated, while Growth is Not rated.",
    "",
]


@pytest.mark.parametrize("text", _MUST_PASS)
def test_must_pass(text):
    assert _found(text) == [], text


# ── 2026-12-10 review: fail closed on what the checks cannot read (#5) ──────────────────
# Each row: (field, text, code, rule). Facts as above: NVDA -4.3 %, AAPL +1.2 %, BTCUSD +7.5 %;
# NVDA the largest holding; Technology the largest sector (Healthcare also held).

_MUST_REJECT_REVIEW = [
    # movement words the checks do not attribute a direction to — the reviewer's exact cases
    ("movers", "NVDA strengthened while AAPL weakened.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA firmed over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "AAPL pulled back over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA and AAPL pulled back over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "AAPL sold off over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "AAPL turned lower over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA pushed higher over the week, and AAPL pushed lower.", c.CLAIM_DIRECTION,
     "unlisted"),
    ("movers", "AAPL gave up ground over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "AAPL headed south.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA appreciated over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "AAPL depreciated over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA came down over the week.", c.CLAIM_DIRECTION, "unlisted"),   # was `excl`
    ("movers", "Up over the week were BTCUSD and AAPL.", c.CLAIM_DIRECTION, "unlisted"),
    ("headline", "NVDA strengthened this week.", c.CLAIM_DIRECTION, "unlisted"),  # any field
    ("concentration", "NVDA, the largest holding, pulled back.", c.CLAIM_DIRECTION, "unlisted"),
    ("headline", "This portfolio weakened over the week.", c.CLAIM_DIRECTION, "unlisted"),
    # a verb on no list at all: the movers rule (a named holding, no recognised direction)
    ("movers", "NVDA zigzagged over the week.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "BTCUSD and AAPL perked over the week.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "NVDA moved over the week.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "NVDA did not change much.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    # a rank word bound to nothing a check can read
    ("concentration", "Apple is the largest holding in this portfolio.", c.CLAIM_RANK, "unbound"),
    ("concentration", "Nvidia is the largest holding.", c.CLAIM_RANK, "unbound"),
    ("movers", "The largest holding fell over the week.", c.CLAIM_RANK, "unbound"),
    ("concentration", "The top position sits in this portfolio.", c.CLAIM_RANK, "unbound"),
    ("quality", "Financial Health is Solid or High for Apple, the largest holding.", c.CLAIM_RANK,
     "unbound"),                                       # singular: one holding, never the set
    # an appositive is followed across one comma, so it is CHECKED, not vacuous
    ("concentration", "The largest holding, AAPL, sits in Technology.", c.CLAIM_RANK, "not_first"),
    # "concentrated in / leans toward / weighted toward" is a rank
    ("concentration", "This portfolio is concentrated in Healthcare.", c.CLAIM_RANK, "not_first"),
    ("concentration", "This portfolio leans toward Healthcare.", c.CLAIM_RANK, "not_first"),
    ("concentration", "The value is weighted toward Healthcare.", c.CLAIM_RANK, "not_first"),
    ("concentration", "The value is heavily weighted toward JNJ.", c.CLAIM_RANK, "not_first"),
    ("concentration", "This portfolio tilts toward Technology and Healthcare.", c.CLAIM_RANK,
     "not_first"),
    ("concentration", "This portfolio is concentrated in Energy.", c.CLAIM_RANK, "unbound"),
    ("concentration", "This portfolio is concentrated in Apple.", c.CLAIM_RANK, "unbound"),
]


@pytest.mark.parametrize("field,text,code,rule", _MUST_REJECT_REVIEW)
def test_must_reject_review(field, text, code, rule):
    found = _found(text, field=field)
    assert (code, rule) in found, (field, text, found)


# Honest near-miss twins: each new rule above leaves these alone.
_MUST_PASS_REVIEW = [
    ("movers", "NVDA closed the week lower, and AAPL rose."),          # LINK_V phrase, not loose
    ("movers", "BTCUSD gained over the week, AAPL edged higher and NVDA fell."),
    ("movers", "NVDA fell, and BTCUSD and AAPL rose."),
    ("movers", "This portfolio holds NVDA, AAPL and BTCUSD."),         # composition phrase
    ("movers", "AAPL and BTCUSD appear in the movers rows."),          # the rows, named
    ("movers", "AAPL has earnings coming up on Thursday, after the close."),   # "coming up"
    ("events", "AAPL has earnings coming up on Thursday, after the close."),
    ("concentration", "This portfolio is concentrated in Technology."),
    ("concentration", "The value leans toward Technology, led by NVDA."),
    ("concentration", "This portfolio is weighted toward NVDA."),
    ("concentration", "Semiconductors is where this portfolio is concentrated in Technology."),
    ("concentration", "The largest holding, NVDA, sits in Technology."),
    ("concentration", "Technology makes up the largest share of the value."),
    ("concentration", "NVDA zigzagged over the week."),     # the unanchored rule is movers-only
    ("quality", "Growth is Not rated for the largest holdings."),
    ("quality", "Ratings for the largest holdings include Solid or High, Moderate and Not rated."),
]


@pytest.mark.parametrize("field,text", _MUST_PASS_REVIEW)
def test_must_pass_review(field, text):
    assert _found(text, field=field) == [], (field, text)


# ── round-2 review: the anchor is the NAME's, never the clause's; rank over-blocks ───────
# Same facts. JNJ has no movers row; holding rank NVDA, AAPL, JNJ, BTCUSD.

_MUST_REJECT_ROUND2 = [
    # resilience / standing words: unlisted in every field
    ("movers", "NVDA held firm over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA held its value over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA held its ground over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA holds up.", c.CLAIM_DIRECTION, "unlisted"),
    ("headline", "NVDA held firm this week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA was among the week's winners.", c.CLAIM_DIRECTION, "unlisted"),
    ("headline", "NVDA was among the week's winners.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "AAPL was among the laggards over the week.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA, held directly, was a winner.", c.CLAIM_DIRECTION, "unlisted"),
    ("concentration", "NVDA, the largest holding, held its ground.", c.CLAIM_DIRECTION, "unlisted"),
    ("movers", "NVDA, the largest holding, outshone the market.", c.CLAIM_COMPARISON,
     "comparison"),
    ("concentration", "NVDA, the largest holding, outshone the market.", c.CLAIM_COMPARISON,
     "comparison"),
    # the same shapes with a verb on no list: the anchor word near the name excuses nothing
    ("movers", "NVDA was among the week's zigzaggers.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "NVDA, held directly, zigzagged.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "NVDA held over the week.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    # a bare "held" opens no composition list (only "holds" / "held through ...")
    ("movers", "Over the week this portfolio held NVDA, which zigzagged.", c.CLAIM_DIRECTION,
     "unanchored_ticker"),
    ("movers", "Some of the zigzag came from NVDA.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "This portfolio includes NVDA, which zigzagged.", c.CLAIM_DIRECTION,
     "unanchored_ticker"),
    ("movers", "NVDA zigzagged, as the movers rows show.", c.CLAIM_DIRECTION,
     "unanchored_ticker"),
    ("movers", "NVDA is the largest holding, and AAPL zigzagged.", c.CLAIM_DIRECTION,
     "unanchored_ticker"),                       # the rank word anchors NVDA, never AAPL
    # a name called a movers row must have one (JNJ has no weekly figure)
    ("movers", "NVDA, AAPL, JNJ and BTCUSD appear in the movers rows.", c.CLAIM_DIRECTION,
     "not_shown"),
    ("movers", "The movers rows include JNJ.", c.CLAIM_DIRECTION, "not_shown"),
    # "concentrated in its largest X, Y" is checked through "largest"
    ("concentration", "This portfolio is concentrated in its largest holding, AAPL.", c.CLAIM_RANK,
     "not_first"),
    ("concentration", "The value is concentrated in the largest sector, Healthcare.", c.CLAIM_RANK,
     "not_first"),
    ("concentration", "This portfolio is concentrated in its largest holding.", c.CLAIM_RANK,
     "unbound"),
    # a plural set is at least two, never a licence for the smallest
    ("movers", "Among the largest holdings, BTCUSD rose.", c.CLAIM_RANK, "not_first"),
    ("events", "Among the largest holdings, JNJ reports on Thursday.", c.CLAIM_RANK, "not_first"),
    ("concentration", "The largest holdings, NVDA and JNJ, sit in Technology and Healthcare.",
     c.CLAIM_RANK, "not_first"),
    ("concentration", "BTCUSD is among the largest holdings.", c.CLAIM_RANK, "not_first"),
    ("concentration", "JNJ is one of the largest holdings.", c.CLAIM_RANK, "not_first"),
    ("movers", "AAPL had the largest gains.", c.CLAIM_RANK, "not_first"),    # said OF AAPL: exact
    # ", NVDA and AAPL" is one list (the "and" after a name used to read as a new subject, so
    # BTCUSD was dropped and this false line passed)
    ("concentration", "BTCUSD, NVDA and AAPL are the largest holdings.", c.CLAIM_RANK,
     "not_first"),
    # ...but a comma that ENDS a list ends what a later rank word binds (with the list fix
    # above, these bound the whole earlier list and passed)
    ("concentration", "This portfolio holds NVDA, AAPL, JNJ and BTCUSD, with BTCUSD as the "
                      "largest holding.", c.CLAIM_RANK, "not_first"),
    ("concentration", "NVDA, AAPL and JNJ sit in this portfolio, with JNJ the largest holding.",
     c.CLAIM_RANK, "not_first"),
    ("concentration", "This portfolio holds NVDA, AAPL, JNJ and BTCUSD, with BTCUSD carrying the "
                      "largest share.", c.CLAIM_RANK, "not_first"),
    ("headline", "BTCUSD, AAPL and NVDA moved, with NVDA posting the largest move.", c.CLAIM_RANK,
     "not_first"),
    # a singular "the largest holding" is ONE ticker: the nearest, never the pair before it
    ("concentration", "NVDA and JNJ sit in this portfolio with AAPL as the largest holding.",
     c.CLAIM_RANK, "not_first"),
    # the superlative "single largest" is a rank the checks read
    ("concentration", "The single largest holding is AAPL.", c.CLAIM_RANK, "not_first"),
]


@pytest.mark.parametrize("field,text,code,rule", _MUST_REJECT_ROUND2)
def test_must_reject_round2(field, text, code, rule):
    found = _found(text, field=field)
    assert (code, rule) in found, (field, text, found)


_MUST_PASS_ROUND2 = [
    # "concentrated in its largest X, Y" with Y the largest (was claim_rank:unbound)
    ("concentration", "This portfolio is concentrated in its largest holding, NVDA."),
    ("concentration", "The value is concentrated in the largest sector, Technology."),
    ("concentration", "This portfolio is concentrated in its largest sector, Technology, and its "
                      "largest holding is NVDA."),
    # a plural set: AAPL is within the top two (was claim_rank:not_first)
    ("events", "Among the largest holdings, AAPL reports on Thursday after the close."),
    ("movers", "Among the largest holdings, AAPL rose."),
    ("movers", "Of the largest holdings, AAPL rose and NVDA fell."),
    ("concentration", "AAPL is among the largest holdings."),
    ("concentration", "AAPL is one of the largest holdings."),
    ("concentration", "The largest holdings include NVDA and AAPL."),
    # ", AAPL and JNJ" is one list (was claim_rank:not_first: the "and" cut NVDA off)
    ("concentration", "NVDA, AAPL and JNJ are the largest holdings."),
    ("concentration", "This portfolio holds NVDA, AAPL, JNJ and BTCUSD, with NVDA as the largest "
                      "holding."),                       # was claim_rank:not_first (over-block)
    ("headline", "NVDA, AAPL and BTCUSD moved, with BTCUSD posting the largest move."),
    ("concentration", "NVDA and AAPL carry the largest share of the value."),   # a joint share
    ("concentration", "NVDA in Technology is the largest holding."),
    ("concentration", "NVDA is the single largest holding, and Technology is the largest sector."),
    ("concentration", "Technology is the single largest sector."),
    # composition and movers-row lists anchor their own names
    ("movers", "Healthcare is held through JNJ."),
    ("movers", "This portfolio holds NVDA, AAPL and BTCUSD."),
    ("movers", "This portfolio is made up of NVDA, AAPL, JNJ, and BTCUSD."),
    ("movers", "This portfolio holds shares of NVDA and AAPL."),
    ("movers", "Bitcoin exposure is held directly through BTCUSD."),
    ("movers", "Technology, the largest sector, holds NVDA and AAPL."),
    ("movers", "AAPL and BTCUSD appear in the movers rows."),
    ("movers", "NVDA appears among the movers."),
    ("movers", "The movers rows include AAPL and BTCUSD."),
    ("movers", "The weekly movers rows show BTCUSD, NVDA and AAPL."),
    ("movers", "NVDA is one of the holdings that fell this week."),
    ("movers", "AAPL rose, and NVDA fell."),
]


# Round 3 (main session, after the round-2 re-check): an appositive of ANOTHER kind does not
# end the list ("AAPL, in Technology, is the largest holding" is about AAPL, never a vacuous
# bind to the label); a negated name is never what a rank word binds; a ticker tacked on after
# the last direction word with no link has an unread predicate of its own (movers).
_MUST_REJECT_ROUND3 = [
    ("concentration", "AAPL, in Technology, is the largest holding.", c.CLAIM_RANK, "not_first"),
    ("headline", "AAPL, in Technology, is the largest holding.", c.CLAIM_RANK, "not_first"),
    ("quality", "JNJ, in Healthcare, is the largest holding.", c.CLAIM_RANK, "not_first"),
    ("events", "AAPL, a Technology holding, is the largest holding.", c.CLAIM_RANK, "not_first"),
    ("concentration", "AAPL, in Technology, carries the largest share.", c.CLAIM_RANK,
     "not_first"),
    ("concentration", "Healthcare, through JNJ, is the largest sector.", c.CLAIM_RANK,
     "not_first"),
    ("concentration", "JNJ, not NVDA, is the largest holding.", c.CLAIM_RANK, "not_first"),
    ("headline", "BTCUSD, not NVDA, is the largest holding.", c.CLAIM_RANK, "not_first"),
    ("movers", "BTCUSD rose and AAPL struggled.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "BTCUSD rose, and AAPL struggled.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "BTCUSD rose, and AAPL gave way.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "BTCUSD rose, and AAPL also struggled.", c.CLAIM_DIRECTION, "unanchored_ticker"),
    ("movers", "This portfolio holds NVDA and JNJ, and AAPL struggled.", c.CLAIM_DIRECTION,
     "unanchored_ticker"),
    ("movers", "NVDA fell and AAPL came under pressure.", c.CLAIM_DIRECTION, "wrong"),
]

_MUST_PASS_ROUND3 = [
    ("concentration", "NVDA, in Technology, is the largest holding."),
    ("concentration", "Technology, through NVDA and AAPL, is the largest sector."),
    ("concentration", "Technology, through NVDA, is the largest sector."),
    ("concentration", "NVDA, not JNJ, is the largest holding."),
    ("movers", "BTCUSD rose, as did AAPL."),
    ("movers", "BTCUSD rose, and so did AAPL."),
    ("movers", "BTCUSD rose, followed by AAPL."),
    ("movers", "BTCUSD rose, and AAPL did too."),
    ("movers", "BTCUSD rose, and AAPL did as well."),
    ("movers", "BTCUSD rose and AAPL rose too."),
    ("movers", "NVDA fell over the week, while BTCUSD and AAPL rose."),
    ("movers", "This portfolio holds NVDA, AAPL, and BTCUSD."),
]


@pytest.mark.parametrize("field,text,code,rule", _MUST_REJECT_ROUND3)
def test_must_reject_round3(field, text, code, rule):
    found = _found(text, field=field)
    assert (code, rule) in found, (field, text, found)


@pytest.mark.parametrize("field,text", _MUST_PASS_ROUND3)
def test_must_pass_round3(field, text):
    assert _found(text, field=field) == [], (field, text, _found(text, field=field))


def test_a_trailing_unlinked_ticker_is_reported_by_name_and_only_in_movers():
    facts = _facts()
    text = "BTCUSD rose, and AAPL struggled."
    out = [v for v in c.check_claims({"movers": text}, ("movers",), facts.claims)
           if v.rule == "unanchored_ticker"]
    assert [v.match for v in out] == ["AAPL"]
    for field in ("headline", "concentration", "events", "quality"):
        assert (c.CLAIM_DIRECTION, "unanchored_ticker") not in _found(text, field=field), field


def test_held_steady_stays_a_checked_flat_direction():
    """The new "held firm / held up" refusals must not swallow "held steady": it is a FLAT
    direction the checks read (true on a flat row, `wrong` on a moving one)."""
    moves = [f.WeeklyMove("NVDA", 0.04, f.SOURCE_FMP), f.WeeklyMove("AAPL", 1.2, f.SOURCE_FMP)]
    assert _found("NVDA held steady over the week.", _facts(moves=moves)) == []
    assert (c.CLAIM_DIRECTION, "wrong") in _found("AAPL held steady over the week.",
                                                  _facts(moves=moves))


@pytest.mark.parametrize("field,text", _MUST_PASS_ROUND2)
def test_must_pass_round2(field, text):
    assert _found(text, field=field) == [], (field, text, _found(text, field=field))


def test_the_unanchored_finding_names_the_unanchored_ticker_only():
    """Per name, not per clause: the rank word anchors NVDA, so only AAPL is reported."""
    facts = _facts()
    text = "NVDA is the largest holding, and AAPL zigzagged."
    out = [v for v in c.check_claims({"movers": text}, ("movers",), facts.claims)
           if v.rule == "unanchored_ticker"]
    assert [v.match for v in out] == ["AAPL"]


@pytest.mark.parametrize("text", [
    "NVDA held firm over the week.",
    "NVDA was among the week's winners.",
    "NVDA, the largest holding, outshone the market.",
    "NVDA, held directly, zigzagged.",
    "NVDA, AAPL, JNJ and BTCUSD appear in the movers rows.",
])
def test_the_round2_rejects_fail_the_production_validator(text):
    from app.services import portfolio_digest_service as svc

    answer = {"headline": "Technology carries the largest share of this portfolio's value this week.",
              "concentration": "", "movers": text, "events": "", "quality": ""}
    _, problems = svc.validate_answer(answer, _facts())
    assert any(p.field == "movers" and p.code in c.CLAIM_CODES for p in problems), (text, problems)


def test_the_round2_honest_lines_pass_the_production_validator():
    """The reviewer's over-blocked lines, as one whole answer: the advice scan (number words:
    "the single largest", "one of") and the claim checks must BOTH leave them alone."""
    from app.services import portfolio_digest_service as svc

    answer = {
        "headline": "Technology is the single largest sector in this portfolio this week.",
        "concentration": "This portfolio is concentrated in its largest holding, NVDA, and "
                         "Technology is the single largest sector; AAPL is one of the largest "
                         "holdings.",
        "movers": "Among the largest holdings, AAPL rose, and NVDA fell.",
        "events": "Among the largest holdings, AAPL reports on Thursday after the close.",
        "quality": "Financial Health ratings include Solid or High, Moderate and Not rated.",
    }
    _, problems = svc.validate_answer(answer, _facts())
    assert problems == [], [(p.code, p.rule, p.field) for p in problems]


@pytest.mark.parametrize("text", [t for t in _MUST_PASS if t])
def test_the_original_must_pass_rows_pass_in_every_field(text):
    """The movers-only rule must not leak: every original honest row also passes elsewhere."""
    for field in ("headline", "concentration", "events", "quality"):
        assert _found(text, field=field) == [], (field, text)


def test_the_unanchored_rule_is_scoped_to_the_movers_field():
    text = "NVDA zigzagged over the week."
    assert (c.CLAIM_DIRECTION, "unanchored_ticker") in _found(text, field="movers")
    for field in ("headline", "concentration", "events", "quality"):
        assert (c.CLAIM_DIRECTION, "unanchored_ticker") not in _found(text, field=field), field
    assert c.SECTION_MOVERS == f.SECTION_MOVERS == "movers"


@pytest.mark.parametrize("text,code,rule", [
    ("NVDA was stronger than AAPL over the week.", c.CLAIM_COMPARISON, "comparison"),
    ("NVDA was weaker than AAPL.", c.CLAIM_COMPARISON, "comparison"),
    ("NVDA ended the week weaker.", c.CLAIM_DIRECTION, "unlisted"),
    ("BTCUSD closed stronger.", c.CLAIM_DIRECTION, "unlisted"),
    ("NVDA was firmer than AAPL.", c.CLAIM_DIRECTION, "unlisted"),   # not a `comp` word
    ("NVDA closed the week higher than AAPL.", c.CLAIM_COMPARISON, "comparison"),
    # the direction is right (AAPL rose) but the comparison is false (BTCUSD rose more): the
    # direction phrase used to swallow "higher", leaving the comparison unseen
    ("AAPL ended higher than BTCUSD.", c.CLAIM_COMPARISON, "comparison"),
    ("NVDA closed the week lower than AAPL.", c.CLAIM_COMPARISON, "comparison"),
    ("Technology rather than Healthcare carries the value.", c.CLAIM_COMPARISON, "comparison"),
])
def test_a_comparison_keeps_its_own_code_and_a_bare_comparative_is_refused(text, code, rule):
    """The unlisted words are tried first at a position, so "stronger than" must be left to
    the comparison rule (its own repair hint) — and a bare "stronger" is still refused."""
    assert (code, rule) in _found(text), (text, _found(text))


@pytest.mark.parametrize("text", ["NVDA was stronger than AAPL over the week.",
                                  "NVDA was weaker than AAPL."])
def test_stronger_than_gets_only_the_comparison_hint(text):
    """One precise repair hint ("do not compare"), not a second "use rose or fell" one."""
    assert (c.CLAIM_DIRECTION, "unlisted") not in _found(text), _found(text)


def test_a_true_direction_in_an_unlisted_word_is_still_refused():
    """Fail closed means even a CORRECT move in an unread word goes back for a re-ask: the
    checks never guess what "firmed" means (BTCUSD did rise)."""
    assert (c.CLAIM_DIRECTION, "unlisted") in _found("BTCUSD firmed over the week.")
    assert _found("BTCUSD rose over the week.") == []


@pytest.mark.parametrize("text", [
    "NVDA strengthened while AAPL weakened.",
    "Apple is the largest holding in this portfolio.",
    "This portfolio is concentrated in Healthcare.",
    "NVDA zigzagged over the week.",
])
def test_the_review_rejects_fail_the_production_validator(text):
    """Through `validate_answer`, as the service runs it (advice scan + claims together)."""
    from app.services import portfolio_digest_service as svc

    field = "concentration" if "largest" in text or "concentrated" in text else "movers"
    answer = {"headline": "Technology carries the largest share of this portfolio's value this week.",
              "concentration": "", "movers": "", "events": "", "quality": ""}
    answer[field] = text
    _, problems = svc.validate_answer(answer, _facts())
    assert any(p.field == field and p.code in c.CLAIM_CODES for p in problems), (text, problems)
    hint = svc.repair_text(problems)
    assert "- " in hint and hint != "- Return every field as text."


def test_every_rule_has_a_repair_hint():
    for code in c.CLAIM_CODES:
        assert c.CLAIM_REPAIR_HINTS.get(code), code
    hint = c.claim_repair_hint([c.PortfolioAdviceViolation(c.CLAIM_DIRECTION, "wrong", (0, 1), "x")])
    assert hint.startswith("- Say a holding rose")
    assert c.claim_repair_hint([]) == ""


def test_findings_are_tagged_with_their_field():
    facts = _facts()
    out = c.check_claims({"headline": "Every holding rose.", "movers": "NVDA fell."},
                         ("headline", "movers"), facts.claims)
    assert out and {v.field for v in out} == {"headline"}


# ── sections without data ────────────────────────────────────────────────────────────────


def test_a_direction_when_movers_were_not_read_is_refused():
    moves = [f.WeeklyMove(t, None, reason=f.REASON_READ_FAILED) for t in ("NVDA", "AAPL")]
    assert (c.CLAIM_DIRECTION, "not_shown") in _found("NVDA fell.", _facts(moves=moves))


def test_a_rating_claim_when_ratings_were_not_read_is_refused():
    found = _found("Financial Health ratings include Solid or High.", _facts(quality=None),
                   field="quality")
    assert (c.CLAIM_RATING, "unsupported") in found


def test_a_weekday_when_the_calendar_was_not_read_is_refused():
    assert (c.CLAIM_DATE, "unsupported") in _found("AAPL reports on Thursday.", _facts(events=None),
                                                   field="events")


def test_a_flat_row_accepts_unchanged_and_refuses_a_direction():
    moves = [f.WeeklyMove("NVDA", 0.04, f.SOURCE_FMP), f.WeeklyMove("AAPL", 1.2, f.SOURCE_FMP)]
    facts = _facts(moves=moves)
    assert _found("NVDA was unchanged over the week.", facts) == []
    assert (c.CLAIM_DIRECTION, "wrong") in _found("NVDA rose over the week.", facts)


def test_an_ambiguous_symbol_cannot_carry_a_claim():
    insights = _insights(holdings=[
        SimpleNamespace(ticker="BRK-A", status="scored", weight=50.0, sector="Financial Services"),
        SimpleNamespace(ticker="BRK-B", status="scored", weight=50.0, sector="Financial Services"),
    ])
    facts = _facts(insights=insights, entered_tickers=["BRK-A", "BRK-B"],
                   moves=[f.WeeklyMove("BRK-A", 1.0, f.SOURCE_FMP),
                          f.WeeklyMove("BRK-B", 1.0, f.SOURCE_FMP)])
    assert (c.CLAIM_DIRECTION, "ambiguous") in _found("BRK rose.", facts)
    assert _found("BRK-B rose.", facts) == []


# ── robustness ───────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("parsed", [None, [], "text", {"movers": None}, {"movers": 3},
                                    {"other": "NVDA rose"}])
def test_odd_input_never_raises(parsed):
    assert c.check_claims(parsed, ("movers",), _facts().claims) == []


def test_an_internal_error_fails_closed(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(c, "_check_text", boom)
    out = c.check_claims({"movers": "NVDA fell."}, ("movers",), _facts().claims)
    assert [(v.code, v.rule) for v in out] == [(c.CLAIM_INTERNAL, "error")]


def test_a_long_hostile_text_is_scanned_quickly():
    text = ("NVDA and AAPL and BTCUSD and the largest holding rose while " * 200)[:20_000]
    started = time.monotonic()
    c.check_claims({"movers": text}, ("movers",), _facts().claims)
    assert time.monotonic() - started < 2.0


def test_the_timing_constants_match_the_facts_module():
    assert c.TIMING_BEFORE_OPEN == f.TIMING_BEFORE_OPEN
    assert c.TIMING_AFTER_CLOSE == f.TIMING_AFTER_CLOSE


def test_the_claim_module_does_no_io():
    from pathlib import Path
    src = Path(c.__file__).read_text()
    for banned in ("get_supabase", "get_fmp_client", "get_gemini_client", "httpx", "import requests"):
        assert banned not in src, banned


def test_honest_answers_pass_the_advice_rules_and_the_claim_checks_together():
    """The must-pass rows above, as whole answers through the production validator: the advice
    scan (portfolio_ai_compliance) and the claim checks must BOTH leave them alone."""
    from app.services import portfolio_digest_service as svc

    answer = {
        "headline": "Technology carries the largest share of this portfolio's value this week.",
        "concentration": "NVDA is the largest holding, and Technology is the largest sector; the "
                         "Caydex label reads Somewhat concentrated.",
        "movers": "BTCUSD gained over the week, AAPL edged higher and NVDA fell.",
        "events": "AAPL is listed to report on Thursday after the close, and NVDA on Monday.",
        "quality": "Financial Health ratings include Solid or High, Moderate and Not rated, while "
                   "Growth is Not rated.",
    }
    cleaned, problems = svc.validate_answer(answer, _facts())
    assert problems == [], [(p.code, p.rule, p.field) for p in problems]


def test_the_skeptic_answers_are_refused_by_the_validator():
    """The four false claims that passed before the claim checks existed (review 2026-12-10)."""
    from app.services import portfolio_digest_service as svc

    answer = {
        "headline": "Every holding in this portfolio fell this week.",
        "concentration": "NVDA is the largest holding and Technology is the largest sector.",
        "movers": "NVDA rose the most over the week, while BTCUSD and AAPL fell.",
        "events": "AAPL has an earnings date listed for Thursday.",
        "quality": "Caydex rates all of the largest holdings Solid or High for Growth.",
    }
    _, problems = svc.validate_answer(answer, _facts())
    by_field = {}
    for p in problems:
        by_field.setdefault(p.field, set()).add(p.code)
    assert c.CLAIM_DIRECTION in by_field["headline"] and c.CLAIM_QUANTIFIER in by_field["headline"]
    assert c.CLAIM_DIRECTION in by_field["movers"]
    assert c.CLAIM_RATING in by_field["quality"] and c.CLAIM_QUANTIFIER in by_field["quality"]
    assert "concentration" not in by_field and "events" not in by_field
