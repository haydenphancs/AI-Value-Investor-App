"""Code's checks on the lines Cay AI writes in the weekly summary's Top Movers
(`app/services/portfolio_digest_writing.py`, owner 2026-12-13: "Cay AI writes it", "Summary and
rows"). Every refusal has a must-reject case AND an honest twin that must pass, so a rule that
grows to block honest lines fails here."""

from __future__ import annotations

import json
import re

import _digest_writing_guard as guard
import pytest

from app.services import portfolio_digest_writing as w

# The live sources of 2026-12-12/13 (FMP headlines + snippets, an Updates card).
_CRWV = ("CoreWeave and Nebius Stocks Drop. Blame Musk—and This Little-Known British Neocloud. "
         "Shares of AI cloud providers CoreWeave and Nebius fell after Elon Musk's xAI signed a "
         "deal with a British data-center company, raising worries about competition for AI "
         "computing capacity.")
_ORCL = ("Oracle shares slide as OpenAI revenue concerns revive fears over AI spending. Oracle "
         "fell as investors questioned whether OpenAI can pay for its cloud contracts.")
_INTC = ("Intel Slides 5% as Chip Stocks Extend Their Selloff, Leaving It Down 10% for the Week "
         "but Still Up 48% This Year. Chipmakers fell for a third day as investors took profits "
         "after a strong run.")
_CRM = ("Salesforce gains after its quarterly results topped forecasts. Salesforce rose as "
        "subscription revenue grew and the company raised its full-year outlook.")
_CONTEXT = ["Technology stocks fell this week.", "The broad US stock market rose this week.",
            "CRWV is in the Technology sector.", "INTC is in the Technology sector."]
_HELD = ["CRWV", "INTC", "CRM", "ORCL", "NVDA"]
# The week the sources describe: the four movers, technology down, the broad market up.
_DIRS = {"CRWV": -1, "INTC": -1, "CRM": 1, "ORCL": -1, "NVDA": -1,
         w.GROUP_PREFIX + "Technology": -1, w.GROUP_MARKET: 1}


def _reason(text, src=_CRWV, sign=-1, **kw):
    kw.setdefault("held", _HELD)
    kw.setdefault("names", ["CRWV", "Technology stocks"])
    kw.setdefault("directions", _DIRS)
    return w.check_reason(text, sign=sign, sources=[src], **kw)


def _summary(text, **kw):
    kw.setdefault("held", _HELD)
    kw.setdefault("names", ["Technology stocks", "Bitcoin", "The broad US stock market"])
    kw.setdefault("directions", _DIRS)
    return w.check_summary(text, sources=[_CRWV, _ORCL, _INTC, _CRM, *_CONTEXT], **kw)


# ── Honest lines pass ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, src, sign", [
    ("Fell as AI cloud stocks dropped on worries about new competition for computing capacity.",
     _CRWV, -1),
    ("Fell after a rival data-center deal raised worries about competition.", _CRWV, -1),
    ("Fell as investors worried about rising competition after xAI signed a deal with a "
     "British data-center company.", _CRWV, -1),
    ("Fell as concerns about OpenAI's revenue revived fears over AI spending.", _ORCL, -1),
    ("Fell as chip stocks extended their selloff and investors took profits after a strong run.",
     _INTC, -1),
    ("Rose after quarterly results topped forecasts and the company raised its outlook.",
     _CRM, 1),
])
def test_an_honest_reason_passes(text, src, sign):
    assert _reason(text, src=src, sign=sign, names=["CRWV", "ORCL", "INTC", "CRM"]) == []


@pytest.mark.parametrize("text", [
    "Chip and AI-infrastructure stocks sold off this week, and technology stocks fell broadly, "
    "pulling down CRWV and INTC.",
    "Technology stocks fell broadly, pulling down CRWV and INTC, while CRM rose after its results "
    "topped forecasts.",
    "Technology stocks fell this week while the broad market rose, as chip stocks extended their "
    "selloff.",
    "AI cloud and chip stocks fell on worries about competition and spending. CRM rose after its "
    "results topped forecasts.",
])
def test_an_honest_summary_passes(text):
    assert _summary(text) == []


# ── Shape ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, code", [
    ("", w.SHAPE_EMPTY), ("   ", w.SHAPE_EMPTY), (None, w.SHAPE_EMPTY), (7, w.SHAPE_EMPTY),
    ("Fell as AI cloud stocks dropped? ", w.SHAPE_PUNCTUATION),
    ("Fell as AI cloud stocks dropped!", w.SHAPE_PUNCTUATION),
    ("Fell as AI cloud stocks dropped.\nWorries grew.", w.SHAPE_LINE_BREAK),
    ("Fell as AI cloud stocks dropped. Worries about competition grew.", w.SHAPE_SENTENCES),
    ("Fell as " + "AI cloud stocks dropped and " * 8 + "worries grew.", w.SHAPE_TOO_LONG),
])
def test_a_reason_of_the_wrong_shape_is_refused(text, code):
    assert code in _reason(text)


def test_the_summary_may_take_up_to_four_sentences_never_five():
    """Owner 2026-12-13: "we can have 2-3 sentences or even 4 if need" (it was one or two)."""
    assert (w.SUMMARY_MAX_SENTENCES, w.SUMMARY_MAX_CHARS) == (4, 500)
    one = "AI cloud stocks fell on worries about competition."
    four = one + " CRM rose after its results. Chip stocks fell. Bitcoin fell too."
    assert w.SHAPE_SENTENCES not in _summary(one)
    assert w.SHAPE_SENTENCES not in _summary(four)
    assert w.SHAPE_SENTENCES in _summary(four + " Oil stocks rose.")
    # A reason stays ONE sentence.
    assert w.SHAPE_SENTENCES in _reason("Fell as AI cloud stocks dropped. Worries about competition grew.")


def test_the_summary_length_cap_is_500_characters_at_the_edge():
    head = "AI cloud stocks fell on worries about competition "
    at = head + "x" * (w.SUMMARY_MAX_CHARS - len(head) - 1) + "."
    assert len(at) == w.SUMMARY_MAX_CHARS
    assert w.SHAPE_TOO_LONG not in _summary(at)
    assert w.SHAPE_TOO_LONG in _summary(at[:-1] + "x.")


def test_the_re_ask_hint_states_the_new_sentence_limit():
    assert "at most four for the summary" in w.repair_hint(w.SHAPE_SENTENCES)
    assert "one or two" not in w.repair_hint(w.SHAPE_SENTENCES)


def test_an_abbreviation_inside_a_sentence_is_not_a_second_sentence():
    assert w.SHAPE_SENTENCES not in _reason("Fell as U.S. data-center worries grew.")


# ── Numbers, outlets, days (owner: "don't use a specific %", "no need to show sources …
#    no need to show date or time") ─────────────────────────────────────────────────────

@pytest.mark.parametrize("text, family", [
    ("Slid 5% as chip stocks extended their selloff.", "advice:digits"),
    ("Fell as chip stocks extended their selloff for a third day.", "advice:number_word"),
    ("Fell half a point as chip stocks extended their selloff.", "advice:number_word"),
    ("Fell as chip stocks extended their selloff, Barron's said.", w.OUTLET),
    ("Fell as chip stocks extended their selloff, according to analysts.", w.OUTLET),
    ("Fell as chip stocks extended their selloff on Thursday.", w.CALENDAR),
    ("Fell as chip stocks extended their selloff in December.", w.CALENDAR),
    ("Fell as chip stocks extended their selloff today.", w.CALENDAR),
])
def test_a_number_outlet_or_day_is_refused(text, family):
    codes = _reason(text, src=_INTC, names=["INTC"])
    assert any(c == family or c.startswith(family) for c in codes), codes


def test_an_offered_articles_own_outlet_is_refused_unless_the_news_names_it():
    src = "Acme wins a large contract. Acme said a new customer signed a supply deal."
    text = "Rose after Acme Wire signed a new supply deal."
    assert w.OUTLET in w.check_reason(text, sign=1, sources=[src], outlets=["Acme Wire"],
                                      held=["ACME"], names=["ACME"])
    named = "Acme Wire signed a new supply deal with a large customer."
    assert w.OUTLET not in w.check_reason(text, sign=1, sources=[named], outlets=["Acme Wire"],
                                          held=["ACME"], names=["ACME"])


@pytest.mark.parametrize("text", [
    "Rose after Acme Wire reported a new supply deal.",
    "Rose as Acme Wire said a new customer signed a supply deal.",
    "Rose on a new supply deal, Acme Wire noted.",
    "Rose on a new supply deal reported by Acme Wire.",
    "Rose on a new supply deal cited by Acme Wire.",
])
def test_an_outlet_named_as_the_one_who_reported_is_refused_even_when_the_news_names_it(text):
    """2026-12-13 review: an offered outlet passed whenever its own article named it — and
    articles name their outlet in their credit ("Acme Wire reported …")."""
    named = "Acme Wire reported that Acme signed a new supply deal with a large customer."
    assert w.OUTLET in w.check_reason(text, sign=1, sources=[named], outlets=["Acme Wire"],
                                      held=["ACME"], names=["ACME"])


@pytest.mark.parametrize("name", [
    "The New York Times", "Morningstar", "MarketBeat", "Electrek", "Teslarati",
    "Simply Wall St", "Investing.com", "PR Newswire", "Nikkei Asia", "24/7 Wall St", "Barchart",
    "ZeroHedge", "Finbold", "TheFly", "Seeking Alpha", "MSN", "Politico", "BBC", "The Guardian",
    "Fierce Biotech", "STAT News", "The Motley Fool", "Globe Newswire", "Semafor",
    "Endpoints News", "Dow Jones Newswires",
])
def test_a_listed_outlet_is_refused_whatever_the_sources_say(name):
    src = f"{name} said Acme fell after a weak quarter and a supplier warning."
    assert w.OUTLET in _reason(f"Fell after a weak quarter, {name} said.", src=src,
                               names=["CRWV"])


def test_the_modal_may_is_no_month_but_a_capital_may_is():
    assert w.CALENDAR not in _reason("Fell on worries that competition may grow.")
    assert w.CALENDAR in _reason("Fell on worries that grew in May.")


# ── Tone (owner: "'Blame Musk' … sounds offensive!") ─────────────────────────────────────

@pytest.mark.parametrize("word", [
    "Blame Musk as AI cloud stocks dropped", "Tanked as AI cloud stocks dropped",
    "Plunged as AI cloud stocks dropped", "Crashed as AI cloud stocks dropped",
    "Fell in a bloodbath for AI cloud stocks", "Fell as panic hit AI cloud stocks",
    "Fell as rivals crushed AI cloud stocks", "Nosedived as AI cloud stocks dropped",
])
def test_blame_and_dramatic_words_are_refused(word):
    assert w.TONE in _reason(word + ".")


@pytest.mark.parametrize("text", [
    "Fell as AI cloud stocks dropped on worries about competition.",
    "Slipped as AI cloud stocks dropped on worries about competition.",
])
def test_neutral_verbs_pass_the_tone_check(text):
    assert w.TONE not in _reason(text)


# ── Advice, forecasts, comparison, voice ─────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Fell as AI cloud stocks dropped, a chance to buy.",
    "Fell as AI cloud stocks dropped and may keep falling.",
    "Fell as AI cloud stocks dropped and now looks cheap.",
    "Fell more than the S&P as AI cloud stocks dropped.",
    "Fell as AI cloud stocks dropped, so you should watch it.",
    "Fell as I expected when AI cloud stocks dropped.",
])
def test_advice_forecasts_comparison_and_voice_are_refused(text):
    codes = _reason(text)
    assert any(c.startswith(w.ADVICE_PREFIX) or c == w.FORECAST for c in codes), codes


@pytest.mark.parametrize("text, refused", [
    ("Fell as AI cloud stocks dropped and may keep falling.", True),
    ("Fell as AI cloud stocks dropped and could rebound.", True),
    ("Fell as AI cloud stocks dropped and is likely to fall further.", True),
    ("Fell as AI cloud stocks dropped and will continue to decline.", True),
    ("Fell on worries that competition may grow.", False),          # a worry, not a forecast
    ("Fell on worries that a rival could win AI computing capacity.", False),
])
def test_a_price_forecast_is_refused_but_a_reported_worry_is_not(text, refused):
    assert (w.FORECAST in _reason(text)) is refused


def test_a_cause_is_the_point_now_so_move_cause_never_refuses():
    codes = _reason("Fell as AI cloud stocks dropped on worries about competition.")
    assert "advice:move_cause" not in codes and codes == []


def test_a_model_or_company_name_passes_only_when_its_own_sources_name_it():
    ok = "Fell as concerns about OpenAI's revenue revived fears over AI spending."
    assert _reason(ok, src=_ORCL, names=["ORCL"]) == []
    bad = "Fell as concerns about Google's chips revived fears over AI spending."
    assert "advice:identity" in _reason(bad, src=_ORCL, names=["ORCL"])
    assert "advice:identity" in _reason("Fell as an AI would expect, on spending fears.",
                                        src=_ORCL, names=["ORCL"])


# ── Topic (Price / Insiders / ratings never in AI words) ─────────────────────────────────

@pytest.mark.parametrize("text", [
    "Fell after an analyst downgrade as AI cloud stocks dropped.",
    "Fell as its rating slipped and AI cloud stocks dropped.",
    "Fell as insiders sold and AI cloud stocks dropped.",
    "Fell as its valuation worried investors in AI cloud stocks.",
    "Fell as AI cloud stocks dropped and its Snapshot weakened.",
])
def test_ratings_insiders_and_valuation_are_refused(text):
    assert w.TOPIC in _reason(text)


# ── Direction and grounding ──────────────────────────────────────────────────────────────

def test_a_reason_stating_only_the_other_way_is_refused():
    assert w.DIRECTION in _reason("Rose as chip stocks extended their selloff.", src=_INTC,
                                  names=["INTC"])
    assert w.DIRECTION not in _reason("Fell as chip stocks extended their selloff.", src=_INTC,
                                      names=["INTC"])
    assert w.DIRECTION not in _reason("Results topped forecasts.", src=_CRM, sign=-1,
                                      names=["CRM"])          # no move word: not this check
    # A rise "despite" a fall elsewhere: the FIRST move word is the row's own.
    assert w.DIRECTION not in w.check_reason(
        "Rose even as chip stocks fell, after results topped forecasts.", sign=1,
        sources=[_CRM + " Chip stocks fell."], held=_HELD, names=["CRM"])


@pytest.mark.parametrize("text", [
    "Fell after Microsoft cut its cloud orders.",                # a name no source states
    "Fell after the FTC opened an inquiry into AI cloud providers.",
    "Fell as AI cloud stocks dropped after weak quarterly earnings guidance.",   # new facts
])
def test_a_name_or_fact_the_source_does_not_state_is_refused(text):
    assert w.UNGROUNDED in _reason(text)


def test_the_summary_is_grounded_in_the_sources_and_the_context_only():
    assert w.UNGROUNDED in _summary("Rate fears hit growth stocks as bond yields climbed.")
    assert w.UNGROUNDED in _summary("Microsoft pulled technology stocks lower.")
    assert w.UNGROUNDED not in _summary("Technology stocks fell while the broad market rose.")


def test_a_ticker_not_held_is_refused_in_the_summary():
    codes = _summary("Technology stocks fell, and AMD fell with them.")
    assert "advice:not_held" in codes or w.UNGROUNDED in codes


# ── Re-ask hints are code's words for every code ─────────────────────────────────────────

def test_every_refusal_code_has_a_repair_hint():
    for code in (*w.CODES, "advice:digits", "advice:number_word", "advice:forecast"):
        assert w.repair_hint(code) and w.repair_hint(code) != w._FALLBACK_HINT, code
    for code in (w.EVENT, w.RELATIVE, w.FIGURE, w.PRICE_ACTION, w.HISTORY, w.PORTFOLIO_TOTAL):
        assert code in w.CODES and code in w.REPAIR_HINTS, code
    assert w.repair_hint("advice:digits") == w.REPAIR_HINTS["advice:digits"]
    # An unknown code still gets a usable line (2026-12-13 review: None left the re-ask with no
    # hint for that mover at all).
    assert w.repair_hint("nonsense") == w._FALLBACK_HINT


def test_the_checks_never_raise_on_odd_input():
    for bad in (None, 0, [], {}, "", " ", "\x00", "€" * 400):
        assert isinstance(w.check_reason(bad, sign=1, sources=[]), list)
        assert isinstance(w.check_summary(bad, sources=[None, 3]), list)  # type: ignore[list-item]


@pytest.mark.parametrize("verb", [v.capitalize() for v in w.MOVE_VERBS
                                  if v not in ("lower", "higher", "up", "down")])
def test_a_reason_may_open_on_any_neutral_move_verb(verb):
    """2026-12-13: a leading "Fell" read as a new capitalised name was refused as ungrounded."""
    sign = 1 if verb.lower() in ("rose", "gained", "climbed", "rallied", "rebounded", "edged",
                                 "advanced", "moved") else -1
    src = _CRM if sign == 1 else _CRWV
    rest = ("after quarterly results topped forecasts." if sign == 1
            else "as worries about competition grew.")
    assert _reason(f"{verb} {rest}", src=src, sign=sign) == []


def test_a_summary_in_words_no_source_uses_is_refused_its_grounded_twin_passes():
    """No new name, but the wording is the model's own story (`SUMMARY_COVERAGE`)."""
    assert _summary("Technology stocks fell while traders rotated toward defensive corners of "
                    "the market.") == [w.UNGROUNDED]
    assert _summary("Technology stocks fell on worries about competition and spending, while CRM "
                    "rose.") == []


def test_a_capital_buy_or_sell_from_the_source_is_never_exempt():
    """The source's own capitals are exempt from the advice scan (company names, tickers) —
    never BUY / SELL / HOLD, which would let a call through as "the source said it"."""
    src = "Acme shares fell after an analyst moved the stock to SELL on weaker demand."
    codes = w.check_reason("Fell after an analyst moved the stock to SELL on weaker demand.",
                           sign=-1, sources=[src], held=["ACME"], names=["ACME"])
    assert "advice:advice_word" in codes


# ── 2026-12-13 live dry run: dramatic idioms and the move restated as its cause ────────────

_ETH = ("Ethereum falls below $3,000 as intraday losses deepen. Ether dropped below the "
        "milestone level as crypto markets slid.")


@pytest.mark.parametrize("text", [
    "Fell as rate worries and AI financing jitters hammered chip stocks.",
    "Rose after AI cloud providers struck gold.",
    "Fell as a rout in chip stocks deepened.",
    "Rose as AI mania lifted chip stocks.",
    "Fell as chip stocks were pummeled.",
])
def test_violent_or_hype_idioms_are_refused(text):
    assert w.TONE in _reason(text, src=_INTC + " " + text, sign=1 if text.startswith("Rose") else -1)


@pytest.mark.parametrize("text", [
    "Fell as intraday losses crossed below the milestone level.",
    "Fell after Ether broke below the key support level.",
    "Fell as Ether dropped below the milestone level.",
    "Fell as the token looked overbought after a long run.",
    "Fell on technical selling as crypto markets slid.",
    "Rose after a breakout above its moving average.",
    # One pattern each, so no line passes on another's match.
    "Fell on steep intraday losses as crypto markets slid.",
    "Fell after Ether gave up a milestone as crypto markets slid.",
    "Fell after Ether crossed under a round number as crypto markets slid.",
])
def test_the_move_restated_as_its_own_cause_is_refused(text):
    sign = 1 if text.startswith("Rose") else -1
    assert w.PRICE_ACTION in w.check_reason(text, sign=sign, sources=[_ETH + " " + text],
                                            held=["ETHUSD"], names=["ETHUSD", "Ether"])


@pytest.mark.parametrize("text", [
    "Fell as demand at the price level of its products weakened.",
    "Rose after the company raised its outlook on a record level of demand.",
    "Rose as a data-center deal lifted demand for its routers.",
    "Fell as investors worried about the route to profit.",
    "Fell as the company cut its guidance on weaker demand.",
])
def test_honest_lines_near_those_words_pass_both_checks(text):
    assert not w._PRICE_ACTION_RE.search(text) and not w._TONE_RE.search(text)


def test_the_task_says_the_price_action_is_no_cause_and_idioms_stay_out():
    from app.services import portfolio_digest_service as svc
    assert "neither is the price action itself" in svc._DIGEST_TASK
    assert "struck gold" in svc._DIGEST_TASK and "hammered" in svc._DIGEST_TASK
    assert w.repair_hint(w.PRICE_ACTION) == w.REPAIR_HINTS[w.PRICE_ACTION]


# ── 2026-12-13 live dry run: "The portfolio fell as …" — the total is never given ──────────

@pytest.mark.parametrize("text", [
    "The portfolio fell as technology stocks dropped on worries about new competition.",
    "Your portfolio was down as technology stocks dropped on worries about new competition.",
    "The portfolio as a whole slipped as technology stocks dropped on worries about competition.",
    "The whole portfolio ended lower as technology stocks dropped on worries about competition.",
])
def test_a_summary_stating_the_whole_portfolios_move_is_refused(text):
    assert w.PORTFOLIO_TOTAL in _summary(text)


@pytest.mark.parametrize("text", [
    "Technology stocks dropped on worries about new competition, pulling down CRWV and INTC.",
    "Holdings in the portfolio fell as technology stocks dropped on worries about competition.",
    "The portfolio's technology stocks dropped on worries about new competition.",
])
def test_a_summary_about_the_movers_or_their_group_is_not_a_portfolio_total(text):
    assert w.PORTFOLIO_TOTAL not in _summary(text)


def test_a_reason_is_never_checked_for_the_portfolio_total_and_the_task_says_why():
    from app.services import portfolio_digest_service as svc
    assert "Never say how the whole portfolio moved" in svc._DIGEST_TASK
    assert w.repair_hint(w.PORTFOLIO_TOTAL) == w.REPAIR_HINTS[w.PORTFOLIO_TOTAL]


# ── 2026-12-13 live dry run: the company's long record given as the week's cause ───────────

_PLUG = ("Plug Power's decades of losses fueled repeated stock sales, diluting shareholders. "
         "The company has a long history of losses and a poor track record of meeting targets.")


@pytest.mark.parametrize("text", [
    "Fell as Plug Power's decades of losses fueled repeated stock sales.",
    "Fell as years of losses fueled repeated stock sales.",
    "Fell as the company's long history of losses weighed on shareholders.",
    "Fell as a poor track record of meeting targets weighed on shareholders.",
    "Fell as its troubled record weighed on shareholders.",   # this pattern alone
])
def test_a_reason_resting_on_the_companys_long_record_is_refused(text):
    assert w.HISTORY in w.check_reason(text, sign=-1, sources=[_PLUG], held=["PLUG"],
                                       names=["PLUG", "Plug Power"])


@pytest.mark.parametrize("text", [
    "Fell after the company cut its dividend for the first time in decades.",
    "Fell as the company sold new shares to fund its plants.",
    "Rose after the company reported its first profit in years.",
])
def test_a_this_week_event_that_mentions_years_is_not_history(text):
    assert not w._HISTORY_RE.search(text)
    # Round 3 (TV12): the whole check passes it too, not only the history rule.
    sign = 1 if text.startswith("Rose") else -1
    assert w.check_reason(text, sign=sign, sources=["Shares " + text[0].lower() + text[1:]],
                          held=["ACME"], names=["ACME"]) == []


# ── 2026-12-13 review: the rules the adversarial review found missing ────────────────────

# No word an event family's source side accepts ("weak" carries guidance_down and miss).
_NEUTRAL_FALL = "Shares of the company fell this week as orders slowed."
_NEUTRAL_RISE = "Shares of the company rose this week as orders grew."


def _plain(text, src=_NEUTRAL_FALL, sign=-1, **kw):
    kw.setdefault("held", ["ACME"])
    kw.setdefault("names", ["ACME"])
    return w.check_reason(text, sign=sign, sources=[src], **kw)


# Each event family: (a written line stating it, a source that reports it, the sign).
_EVENTS = [
    ("leadership_exit", "Fell after its chief executive resigned.",
     "Shares fell after its chief executive resigned.", -1),
    ("probe", "Fell after regulators opened a probe.",
     "Shares fell after regulators opened a probe of its accounting.", -1),
    ("lawsuit", "Fell after customers sued the company.",
     "Shares fell after customers sued the company over refunds.", -1),
    ("recall", "Fell after a recall of its cars.",
     "Shares fell after the company announced a recall of its cars.", -1),
    ("cancellation", "Fell after a large order was cancelled.",
     "Shares fell after a large order was cancelled by a customer.", -1),
    ("halt", "Fell after the company suspended production.",
     "Shares fell after the company suspended production at its plant.", -1),
    ("bankruptcy", "Fell on worries about a default.",
     "Shares fell on worries about a default on its loans.", -1),
    ("layoffs", "Fell after the company announced layoffs.",
     "Shares fell after the company announced layoffs at its plants.", -1),
    ("breach", "Fell after a breach of its customer data.",
     "Shares fell after a breach of its customer data.", -1),
    ("penalty", "Fell after regulators fined the company.",
     "Shares fell after regulators fined the company over safety.", -1),
    ("lost_business", "Fell after it lost a major customer.",
     "Shares fell after it lost a major customer to a rival.", -1),
    ("deal", "Rose after a takeover offer.",
     "Shares rose after a rival made a takeover offer for the company.", 1),
    ("share_sale", "Fell after a stock offering.",
     "Shares fell after the company priced a stock offering.", -1),
    ("strike", "Fell as a strike shut its plants.",
     "Shares fell as a strike by workers shut its plants.", -1),
    ("delay", "Fell after a delay to its new product.",
     "Shares fell after a delay to its new product.", -1),
    ("approval", "Rose after regulators approved its drug.",
     "Shares rose after regulators approved its drug.", 1),
    ("rejection", "Fell after regulators rejected its drug.",
     "Shares fell after regulators rejected its drug.", -1),
    ("guidance_up", "Rose after the company raised its outlook.",
     "Shares rose after the company raised its outlook.", 1),
    ("guidance_down", "Fell after the company cut its outlook.",
     "Shares fell after the company cut its outlook.", -1),
    ("beat", "Rose after results topped forecasts.",
     "Shares rose after results topped forecasts.", 1),
    ("miss", "Fell after results missed forecasts.",
     "Shares fell after results missed forecasts.", -1),
]


def test_every_event_family_has_a_case():
    assert [n for n, *_ in _EVENTS] == [n for n, _, _ in w._EVENT_FAMILIES]


@pytest.mark.parametrize("family, text, src, sign", _EVENTS, ids=[e[0] for e in _EVENTS])
def test_an_event_the_source_does_not_report_is_refused_its_reported_twin_passes(
        family, text, src, sign):
    """2026-12-13 review: grounding counted words, so "resigned" passed on a source about a
    weak quarter (an invented event in Cay AI's words)."""
    bare = _NEUTRAL_FALL if sign < 0 else _NEUTRAL_RISE
    assert w.EVENT in _plain(text, src=bare, sign=sign), family
    assert w.EVENT not in _plain(text, src=src, sign=sign), family


@pytest.mark.parametrize("text, src", [
    # Near misses the event lists must not catch.
    ("Fell as gold miners dropped after a strike price change.", _NEUTRAL_FALL),
    ("Fell as a price drop in its chips hurt margins.", "Shares fell as a price drop hurt margins."),
    ("Fell as share sales slowed.", "Shares fell as share sales slowed in the quarter."),
])
def test_event_near_misses_are_not_events(text, src):
    assert w.EVENT not in _plain(text, src=src)


@pytest.mark.parametrize("text", [
    "Fell as investors looked for a culprit in weak orders.",
    "Fell as investors made the supplier a scapegoat.",
    "Fell as investors held the supplier responsible.",
    "Fell as investors said the supplier was at fault.",
    "Fell as rivals torched its margins.", "Fell as weak orders decimated its margins.",
    "Fell as the stock took a beating on weak orders.", "Fell as investors dumped the stock.",
    "Fell as investors fled the stock.", "Fell as weak orders spooked investors.",
    "Fell as weak orders dealt a heavy blow to margins.", "Fell in a blow to its margins.",
    "Fell as weak orders pounded the stock.", "Fell in a drubbing on weak orders.",
    "Fell as investors punished weak orders.", "Fell as weak orders upended its plans.",
    "Fell as weak orders wreaked havoc on margins.",
])
def test_blame_and_violent_words_are_refused(text):
    assert w.TONE in _plain(text)


@pytest.mark.parametrize("text", [
    "Fell as Musk sank the shares.", "Fell as Musk hurt the shares.",
    "Fell as Powell sent the shares lower.", "Fell as Musk dragged down the shares.",
    "Fell because of Musk.", "Fell, blamed on Powell.", "Fell due to Musk.",
])
def test_a_person_made_the_cause_is_refused(text):
    src = "Shares fell after Elon Musk and Jerome Powell spoke this week."
    assert w.TONE in _plain(text, src=src)


@pytest.mark.parametrize("text", [
    "Fell after Elon Musk's xAI signed a deal with a British data-center company.",
    "Fell because of worries about competition.",
    "Fell as weak orders hurt margins.",
])
def test_a_named_company_or_a_plain_cause_is_not_blame(text):
    assert w.TONE not in _reason(text, src=_CRWV)


@pytest.mark.parametrize("text", [
    "Fell as weak orders came on Thu. after a warning.", "Fell in after-hours trading.",
    "Fell overnight on weak orders.", "Fell in premarket trading.", "Fell at the open.",
    "Fell before the bell.", "Fell in the afternoon on weak orders.", "Fell at midday.",
    "Fell in extended trading.", "Fell in late trading.",
])
def test_a_day_or_time_of_day_is_refused(text):
    assert w.CALENDAR in _plain(text)


@pytest.mark.parametrize("text", [
    "Fell as Sun Communities said weak orders hurt margins.",
    "Fell as an open-source rival won orders.",
])
def test_a_name_or_word_like_a_day_or_time_is_not_one(text):
    src = "Shares fell as Sun Communities said weak orders hurt margins and an open-source rival won orders."
    assert w.CALENDAR not in _plain(text, src=src, names=["ACME", "Sun Communities"])


@pytest.mark.parametrize("text", [
    "Fell after its chief executive bought shares.", "Fell after directors sold stock.",
    "Fell after executives sold part of their stake.", "Fell after a Form 4 filing.",
    "Fell after analysts called it a top pick for next year.", "Fell after a broker cut its price target.",
    "Fell after an analyst lifted its target.", "Fell as one firm turned bearish.",
    "Fell after a downgrade to underweight.", "Fell after a move to equal-weight.",
    "Fell after a broker initiated coverage.", "Fell as analysts said demand was slowing.",
    "Fell as Wall Street said demand was slowing.", "Fell as its multiples looked stretched.",
    "Fell as the stock looked lofty.", "Fell as the stock looked frothy.",
    "Fell as the shares looked pricey.", "Fell as the stock looked overvalued.",
    "Rose as the shares looked cheap.", "Rose as investors saw a bargain.",
])
def test_an_analyst_call_an_executive_trade_or_a_valuation_word_is_refused(text):
    codes = _plain(text, sign=1 if text.startswith("Rose") else -1,
                   src=_NEUTRAL_RISE if text.startswith("Rose") else _NEUTRAL_FALL)
    assert w.TOPIC in codes or any(c.startswith("advice:") for c in codes), codes


@pytest.mark.parametrize("text, src", [
    ("Fell after the company sold a unit to a rival.",
     "Shares fell after the company sold a unit to a rival."),
    ("Fell after the company missed its own sales target.",
     "Shares fell after the company missed its own sales target."),
    ("Fell as the board approved a plan to close plants.",
     "Shares fell as the board approved a plan to close plants."),
])
def test_company_actions_near_those_words_pass(text, src):
    codes = _plain(text, src=src)
    assert w.TOPIC not in codes and not any(c.startswith("advice:") for c in codes), codes


@pytest.mark.parametrize("text", [
    "Fell as weak orders are likely to continue.", "Fell, and more pressure is possible ahead.",
    "Fell as further declines look likely.", "Fell in a selloff that looks overdone.",
    "Fell, though patient investors may see it pay off.", "Fell, though the story is intact.",
    "Fell in what looks like a temporary dip.", "Fell in a blip on weak orders.",
    "Fell, which some see as a buying opportunity.", "Fell, with no need to worry.",
    "Fell as weak orders cut the upside.",
])
def test_an_outlook_or_reassurance_is_refused(text):
    codes = _plain(text)
    assert w.FORECAST in codes or any(c.startswith("advice:") for c in codes), codes


@pytest.mark.parametrize("text, src", [
    ("Rose ahead of its quarterly results.", "Shares rose ahead of its quarterly results."),
    ("Fell as investors waited for its results.", "Shares fell as investors waited for its results."),
])
def test_ahead_of_an_event_is_no_outlook(text, src):
    sign = 1 if text.startswith("Rose") else -1
    assert w.FORECAST not in _plain(text, src=src, sign=sign)


@pytest.mark.parametrize("text", [
    "Fell, underperforming its peers.", "Fell, outpacing the broader declines.",
    "Fell, lagging the market.", "Fell and trailed its rivals.",
    "Fell as one of the worst performers.", "Fell, faring worse than the sector.",
    "Fell more than the market.", "Fell, held up worse than peers.",
    "Fell and led the declines.", "Fell behind the market.",
])
def test_a_comparison_with_the_market_or_peers_is_refused(text):
    codes = _plain(text)
    assert w.RELATIVE in codes or "advice:benchmark" in codes, codes


@pytest.mark.parametrize("text", [
    "Fell after its losses doubled.", "Fell as costs tripled.", "Fell as orders halved.",
    "Fell after a tenfold rise in costs.", "Fell as costs rose twice as fast.",
    "Fell as costs grew several-fold.",
])
def test_a_multiple_is_a_figure_and_is_refused(text):
    codes = _plain(text)
    assert w.FIGURE in codes or "advice:number_word" in codes, codes


def test_a_word_like_a_multiple_is_not_one():
    src = "Shares fell after the twin-engine jet program slipped."
    assert w.FIGURE not in _plain("Fell after the twin-engine jet program slipped.", src=src)


@pytest.mark.parametrize("text", [
    "Fell to a new low.", "Fell to its lowest level since spring.", "Fell to a record low.",
    "Fell and erased its gains.", "Fell and gave back its gains.", "Fell and extended its losses.",
    "Fell for a losing streak.", "Fell for days in a row.", "Fell below a round number.",
    "Fell but is still up sharply this year.", "Fell and bottomed out.",
    "Fell below a key level.",
])
def test_more_price_action_is_refused(text):
    codes = _plain(text)
    assert w.PRICE_ACTION in codes or any(c.startswith("advice:") for c in codes), codes


@pytest.mark.parametrize("text", [
    "Fell on historical losses.", "Fell on long-standing concerns about margins.",
    "Fell on years-long losses.", "Fell after a string of quarterly losses.",
    "Fell as the company has never turned a profit.", "Fell on losses since its listing.",
    "Fell on past losses.",
])
def test_more_history_is_refused(text):
    assert w.HISTORY in _plain(text)


@pytest.mark.parametrize("text", [
    "Chip stocks slid, and the portfolio slid with them.",
    "Chip stocks fell, and the portfolio ended the week lower.",
    "Chip stocks fell, dragging down the whole portfolio.",
    "Chip stocks fell, weighing on the portfolio.",
    "Chip stocks fell, cutting into the portfolio's value.",
    "Chip stocks fell, hurting your portfolio.",
    "Chip stocks fell in a hard week for the portfolio.",
])
def test_more_portfolio_totals_are_refused(text):
    assert w.PORTFOLIO_TOTAL in _summary(text)


@pytest.mark.parametrize("text", [
    "Chip stocks in the portfolio fell on worries about competition.",
    "Chip stocks fell on worries about competition, weighing on the portfolio's chip holdings.",
])
def test_a_part_of_the_portfolio_is_no_portfolio_total(text):
    assert w.PORTFOLIO_TOTAL not in _summary(text)


# ── Direction of every name (2026-12-13 review: "pulling down … CRM" when CRM rose) ──────

@pytest.mark.parametrize("text", [
    "Technology stocks fell, pulling down CRWV, INTC and CRM.",
    "Technology stocks rose as chip stocks extended their selloff.",
    "The broad market fell while technology stocks slid.",
    "CRWV rose after a rival data-center deal raised worries about competition.",
    "Technology stocks fell, while CRWV rose on worries about competition.",
])
def test_a_summary_naming_a_holding_or_group_against_its_figure_is_refused(text):
    assert w.DIRECTION in _summary(text)


@pytest.mark.parametrize("text", [
    "Technology stocks fell, pulling down CRWV and INTC, while CRM rose after its results "
    "topped forecasts.",
    "Technology stocks fell this week while the broad market rose.",
    "AI cloud and chip stocks fell on worries about competition. CRM rose after its results "
    "topped forecasts.",
])
def test_a_summary_naming_each_one_its_own_way_passes(text):
    assert w.DIRECTION not in _summary(text)


def test_a_flat_group_may_not_be_said_to_move():
    flat = {**_DIRS, w.GROUP_MARKET: 0}
    assert w.DIRECTION in _summary("Technology stocks fell while the broad market rose.",
                                   directions=flat)
    assert w.DIRECTION in _summary("Technology stocks fell as the broad market slipped.",
                                   directions=flat)
    assert w.DIRECTION not in _summary("Technology stocks fell on worries about competition.",
                                       directions=flat)


def test_a_group_with_no_figure_must_come_from_the_sources():
    # Energy has no figure and no source names it; Technology has one.
    codes = _summary("Energy stocks fell on worries about competition.")
    assert w.UNGROUNDED in codes
    got = w._direction_problems("Energy stocks fell.", _DIRS, "Oil and energy companies fell.")
    assert got == []                                       # the source names energy
    got = w._direction_problems("Energy stocks fell.", _DIRS, "Chipmakers fell.")
    assert got == [w.UNGROUNDED]


def test_a_reasons_opening_move_is_the_movers_own():
    # "Fell as technology stocks rose": the opening "Fell" is the mover's; technology's verb
    # is "rose", against its figure.
    assert w.DIRECTION in _reason("Fell as technology stocks rose on worries about competition.")
    assert w.DIRECTION not in _reason("Fell as technology stocks slid on worries about competition.")
    # A held ticker named before the opening move takes it.
    assert w._direction_problems("NVDA fell as chip stocks slid.", {"NVDA": 1}, "") == [
        w.DIRECTION]
    assert w._direction_problems("Fell as NVDA slid.", {"NVDA": -1}, "") == []
    # The opening move binds a name only across list words (round 3: a blanket skip of the
    # opening word hid "Fell along with CRM" over a rising CRM).
    assert w.DIRECTION in w.check_reason("Fell along with CRM on chip worries.", sign=-1,
                                         sources=["Shares fell along with CRM on chip worries."],
                                         held=["NVDA", "CRM"], names=["NVDA", "CRM"],
                                         directions={"NVDA": -1, "CRM": 1})
    assert w._direction_problems("Fell as CRM rose on its results.", {"CRM": 1}, "") == []


def test_a_name_takes_the_move_in_its_own_clause():
    d = {"CRWV": -1, "CRM": 1}
    assert w._direction_problems("CRWV fell, while CRM rose.", d, "") == []
    assert w._direction_problems("CRWV fell; CRM rose.", d, "") == []
    assert w._direction_problems("CRWV rose, while CRM fell.", d, "") == [
        w.DIRECTION, w.DIRECTION]
    # No move word in its clause: the last one before it.
    assert w._direction_problems("Chip stocks fell, hitting CRWV.", d, "") == []
    assert w._direction_problems("Chip stocks rose, lifting CRWV.", d, "") == [w.DIRECTION]
    # A ticker inside a longer word is no mention.
    assert w._direction_problems("CRWVX rose.", d, "") == []


def test_no_directions_means_no_direction_check():
    assert w.DIRECTION not in w.check_summary(
        "Technology stocks rose, pulling CRM higher.", sources=[*_CONTEXT, _CRM],
        held=_HELD, names=["Technology stocks"])


# ── Every alternative, at every depth, of every pattern has a FIXED case (2026-12-13 review:
#    deleting one alternative left every test green; round 2 pinned the top-level lists of
#    hand-picked patterns; round 3, TV1: every alternation group of every pattern the module
#    checks with, lookarounds and the event families and group patterns included). The cases
#    are data (`tests/data/portfolio_digest_writing_cases_v1.json`), generated offline by
#    `tests/_digest_writing_guard.py --write` and never derived from the patterns at test time.

_FIXTURE = json.loads(guard.FIXTURE.read_text())["patterns"]


def _live_alternatives(rx):
    p = rx.pattern
    return {(g, k, p[a:b]) for g, (lo, hi) in enumerate(guard.groups(p))
            for k, (a, b) in enumerate(guard.alts(p, lo, hi))}


def test_every_pattern_of_the_module_is_guarded_or_named_exempt():
    live = guard.patterns()
    kinded = {n for n in live if guard.kind_of(n)}
    assert set(live) - kinded - set(guard.UNGUARDED) == set()
    assert set(guard.UNGUARDED) <= set(live)                          # no stale exemption
    assert not (set(guard.UNGUARDED) & kinded)
    for name in guard.UNGUARDED:                                      # exempt = nothing to pin
        assert guard.groups(live[name].pattern) == [], name
    assert set(_FIXTURE) == {n for n in kinded if guard.groups(live[n].pattern)}


@pytest.mark.parametrize("name", sorted(_FIXTURE))
def test_the_fixture_holds_every_alternative_of_the_live_pattern(name):
    """A pattern edited without regenerating the fixture fails here — a deleted alternative
    first of all (run `tests/_digest_writing_guard.py --write`, then review the diff)."""
    pinned = {(g, k, text) for g, k, text, _ in _FIXTURE[name]}
    assert pinned == _live_alternatives(guard.patterns()[name])


@pytest.mark.parametrize("name", sorted(_FIXTURE))
def test_removing_any_one_alternative_changes_a_verdict(name):
    rx, kind = guard.patterns()[name], guard.kind_of(name)
    spans = guard.groups(rx.pattern)
    dead = []
    for g, k, text, case in _FIXTURE[name]:
        lo, hi = spans[g]
        mut = guard.mutant(rx, lo, hi, k)
        if guard.verdict(kind, name, case) == guard.mutant_verdict(kind, name, mut, case):
            dead.append((text, case))
    assert dead == []
    # The patch is undone: the module holds its own pattern again.
    assert guard.patterns()[name] is rx



_OPENING_SIGN = {"rose": 1, "fell": -1, "gained": 1, "slipped": -1, "climbed": 1, "dropped": -1,
                 "declined": -1, "rallied": 1, "rebounded": 1, "edged": 0, "eased": -1,
                 "advanced": 1, "retreated": -1, "slid": -1, "moved": 0, "lower": -1,
                 "higher": 1, "up": 0, "down": 0}


def test_every_neutral_move_verb_has_its_direction():
    """2026-12-13 review: "Eased" and "Advanced" were listed as move verbs but read as no move,
    so "Eased …" passed for a rise."""
    assert set(_OPENING_SIGN) == set(w.MOVE_VERBS)
    for verb, sign in _OPENING_SIGN.items():
        assert w._first_move(verb.capitalize() + " as orders changed.") == sign, verb
    for text, sign in [("Edged higher on orders.", 1), ("Edged lower on orders.", -1),
                       ("Moved up on orders.", 1), ("Moved down on orders.", -1)]:
        assert w._first_move(text) == sign, text


@pytest.mark.parametrize("verb", [v for v, s in _OPENING_SIGN.items() if s])
def test_an_opening_verb_against_the_move_is_refused_with_it_passes(verb):
    sign = _OPENING_SIGN[verb]
    text = verb.capitalize() + " as orders changed."
    src = "Shares moved as orders changed."
    assert w.DIRECTION in _plain(text, src=src, sign=-sign)
    assert w.DIRECTION not in _plain(text, src=src, sign=sign)


def test_the_summary_gets_every_reason_check_too():
    """2026-12-13 review: the long-record check ran on reasons only."""
    assert w.HISTORY in _summary("Chip stocks fell this week on decades of losses.")
    assert w.EVENT in _summary("Chip stocks fell after a chief executive resigned.")
    assert w.RELATIVE in _summary("Chip stocks fell, lagging the market.")
    assert w.FORECAST in _summary("Chip stocks fell, and more declines are likely.")
    assert w.HISTORY not in _summary("Chip stocks fell this week as investors took profits.")


def test_leaving_a_price_level_is_no_leadership_exit_in_the_sources():
    text = "Fell after its chief executive resigned."
    assert w.EVENT in _plain(text, src="Chip stocks slid, leaving it down for the week.")
    assert w.EVENT in _plain(text, src="Shares fell as investors exited the stock.")
    for src in ("Shares fell as its chief executive is leaving the company.",
                "Shares fell after its chief executive left the board.",
                "Shares fell as the company named a successor."):
        assert w.EVENT not in _plain(text, src=src), src


# ── Round 2 of the 2026-12-13 review: honest lines the first fix pass refused, and the holes
#    it left (each reviewer example, verbatim where it was given) ──────────────────────────

_FLAT_MARKET = {**_DIRS, w.GROUP_MARKET: 0}
_FLAT_CONTEXT = ["Technology stocks fell this week.",
                 "The broad US stock market moved little this week."]


def _flat_summary(text):
    return w.check_summary(text, sources=[_CRWV, _ORCL, _INTC, _CRM, *_FLAT_CONTEXT], held=_HELD,
                           names=["Technology stocks", "The broad US stock market"],
                           directions=_FLAT_MARKET)


def _grounded(text, sign, **kw):
    """`text` checked against a source saying the same, after "Shares" (an honest line)."""
    kw.setdefault("held", _HELD)
    kw.setdefault("names", ["CRWV"])
    kw.setdefault("directions", {})
    src = kw.pop("src", None) or "Shares " + text[0].lower() + text[1:]
    return w.check_reason(text, sign=sign, sources=[src], **kw)


@pytest.mark.parametrize("text", [
    "The broad US stock market moved little this week as technology stocks fell on worries about "
    "AI spending.",
    "The broad US stock market moved little this week, and technology stocks fell on worries "
    "about AI spending.",
    "Technology stocks fell on worries about AI spending, and the broad US stock market moved "
    "little.",
    "With the broad market little changed, technology stocks fell on worries about AI spending.",
    "CRM rose after its results topped forecasts, while the broad market was flat and technology "
    "stocks fell.",
])
def test_a_flat_market_beside_a_moving_group_passes(text):
    """W1: the flat market took the other group's "fell" and was refused as DIRECTION."""
    assert _flat_summary(text) == []


@pytest.mark.parametrize("text", [
    "The broad US stock market fell this week as technology stocks fell.",
    "Technology stocks moved little this week.",
    "Technology stocks were flat, pulling down CRWV.",
])
def test_a_move_said_of_a_flat_group_or_flat_said_of_a_move_is_refused(text):
    assert w.DIRECTION in _flat_summary(text)


@pytest.mark.parametrize("text", [
    "Fell after xAI signed a deal with a British data-center company, and the chief executive "
    "left.",
    "Fell after xAI signed a deal with a British data-center company, and its chief executive "
    "stepped aside.",
    "Fell after xAI signed a deal with a British data-center company that regulators are looking "
    "into.",
    "Fell after xAI signed a deal with a British data-center company, and the company issued a "
    "profit warning.",
    "Fell after xAI signed a deal with a British data-center company, and a key customer left.",
    "Fell as xAI walked away from the company for a British data-center rival.",
    "Fell as xAI dropped the company as a supplier for a British data-center company.",
])
def test_an_invented_event_in_other_words_is_refused(text):
    """W2 / R2-2: near synonyms of the event families."""
    assert w.EVENT in _reason(text)


@pytest.mark.parametrize("text, code", [
    ("The portfolio finished in the red as technology stocks dropped on worries about "
     "competition.", w.PORTFOLIO_TOTAL),
    ("Technology stocks dropped on worries about competition, leaving the portfolio in the red.",
     w.PORTFOLIO_TOTAL),
    ("It was a down week overall as technology stocks dropped on worries about competition.",
     w.PORTFOLIO_TOTAL),
    ("The portfolio sank as technology stocks fell on worries about competition.",
     w.PORTFOLIO_TOTAL),
    ("CRM slumped after its results topped forecasts.", w.DIRECTION),
    ("The broad US stock market slumped this week, and technology stocks did too.", w.DIRECTION),
])
def test_the_books_state_and_a_wrong_way_move_word_are_refused(text, code):
    """W3: "in the red", "down week overall", and "slumped" (not a move word then)."""
    assert code in _summary(text)


def test_a_group_with_no_figure_is_refused_in_the_summary_whatever_the_sources_say():
    """W3: an "energy" mention in a source let "energy stocks rose" through with no figure."""
    src = [_CRWV, _ORCL, _INTC, _CRM, *_CONTEXT,
           "Nvidia fell as worries grew that energy and power shortages could slow data-center "
           "builds."]
    codes = w.check_summary("Technology stocks fell while energy stocks rose.", sources=src,
                            held=_HELD, names=["Technology stocks"], directions=_DIRS)
    assert w.UNGROUNDED in codes


@pytest.mark.parametrize("text", [
    "Fell as weaker demand in China hurt sales.",
    "Fell as a slowdown in Europe hurt sales.",
    "Fell as a strong dollar and weak demand in Europe hurt results.",
    "Fell as weaker spending at Walmart hurt orders.",
    "Fell after Hurricane Milton damaged homes across Florida.",
    "Fell as storms in Texas damaged homes and raised claims.",
    "Fell after Elon Musk's xAI signed a deal.",
    "Fell as Oracle sparked fears over AI spending.",
    "Tariffs hurt chip stocks as orders slowed.",
])
def test_a_place_storm_or_company_before_a_harm_verb_is_no_blame(text):
    """W4: the blame rule refused any capitalised word before "hurt" / "damaged"."""
    assert w.TONE not in _grounded(text, -1)


@pytest.mark.parametrize("text, src", [
    ("Fell as Musk triggered worries about competition for AI computing capacity.", _CRWV),
    ("Fell as CEO Musk hurt AI cloud stocks.", _CRWV),
    ("Fell with Musk behind the drop in AI cloud stocks.", _CRWV),
    ("Fell because of Musk after xAI signed a deal with a British data-center company.", _CRWV),
    ("Rose thanks to Musk.", _CRWV),
])
def test_a_person_blamed_in_other_words_is_refused(text, src):
    """W8 / R2-1 / R2-4: a cause verb with a person, a title, "behind the drop", a name
    followed by more words."""
    assert w.TONE in _reason(text, src=src, sign=1 if text.startswith("Rose") else -1)


def test_a_summary_opening_on_a_name_that_harms_the_stock_is_refused():
    assert w.TONE in _summary("Musk hurt AI cloud stocks after xAI signed a deal with a British "
                              "data-center company.")


@pytest.mark.parametrize("text, sign, kw", [
    ("Rose as big tech companies boosted spending on AI chips.", 1,
     {"directions": {"NVDA": 1, w.GROUP_PREFIX + "Technology": -1}, "held": ["NVDA"]}),
    ("Rose as technology companies lifted spending on AI data centers.", 1,
     {"directions": {"NVDA": 1, w.GROUP_PREFIX + "Technology": -1}, "held": ["NVDA"]}),
    ("Fell as the market for memory chips weakened.", -1,
     {"directions": {"MU": -1, w.GROUP_MARKET: 1}, "held": ["MU"]}),
    ("Rose as utilities boosted orders for its gas turbines.", 1,
     {"directions": {"GEV": 1, w.GROUP_PREFIX + "Utilities": 0}, "held": ["GEV"]}),
])
def test_a_business_verb_or_a_product_market_is_no_group_move(text, sign, kw):
    """W5: "companies", "the market for …" and business verbs read as a group's move."""
    assert _grounded(text, sign, **kw) == []


# Round 3 (TV11): a move word follows "the market <verb>" in the same clause, so the line is
# refused if the verb ever leaves the investor-verb list. ("expected" is reported speech too:
# the deep guard's own case pins it.)
@pytest.mark.parametrize("verb", ["worried", "feared", "fretted", "cheered", "welcomed", "braced",
                                  "priced", "reacted", "shrugged", "digested", "weighed",
                                  "focused", "want", "wants", "wanted", "bet", "bets"])
def test_the_market_as_investors_is_no_group_move(verb):
    text = f"Technology stocks fell as the market {verb} over AI spending and chip stocks dropped."
    assert w._direction_problems(text, {**_DIRS, "group:market": 1}, "", strict_groups=True) == []
    assert _summary("The market worried about AI spending, pulling down ORCL and CRWV, while CRM "
                    "rose after its results.") == []


_WITH_AI = {**_DIRS, "AI": 1}


@pytest.mark.parametrize("check, text, refused", [
    ("reason", "Fell as AI cloud stocks dropped on worries about new competition for computing "
               "capacity.", False),
    ("summary", "AI cloud and chip stocks fell on worries about competition and spending. CRM "
                "rose after its results topped forecasts.", False),
    ("summary", "AI fell this week as chip stocks extended their selloff.", True),
    ("summary", "AI shares fell as chip stocks extended their selloff.", True),
])
def test_a_held_ticker_that_is_a_common_word_counts_only_as_a_subject(check, text, refused):
    """W5 / S4: a C3.ai holding (ticker AI) made every "AI chip demand" line a DIRECTION."""
    if check == "reason":
        codes = _reason(text, directions=_WITH_AI, held=_HELD + ["AI"])
    else:
        codes = _summary(text, directions=_WITH_AI, held=_HELD + ["AI"])
    assert (w.DIRECTION in codes) is refused, codes


@pytest.mark.parametrize("text, sign", [
    ("Rose after regulators gave the go-ahead for its merger.", 1),
    ("Rose as the company pressed ahead with a new data-center build.", 1),
    ("Fell after the company cited tariff headwinds.", -1),
    ("Rose as investments in AI began to pay off.", 1),
    ("Rose as orders for its servers began to come in faster.", 1),
    ("Rose after the company reiterated its full-year outlook.", 1),
    ("Rose after management said it would buy back more stock.", 1),
    ("Fell as revenue trailed forecasts.", -1),
    ("Fell as subscriber growth lagged forecasts.", -1),
    ("Fell after a rival unveiled a new low-cost AI model.", -1),
    ("Rose after the launch of a new high-end phone.", 1),
    ("Rose as gold prices hit a record high.", 1),
    ("Rose as oil prices climbed to their highest level in months.", 1),
    ("Rose after the company said its plant is now up and running again.", 1),
    ("Rose after the company said memory demand had bottomed out.", 1),
    ("Rose after the company pared its quarterly losses.", 1),
    ("Rose after the US imposed anti-dumping duties on imported solar panels.", 1),
    ("Rose after its drug met the main endpoints of a late-stage trial.", 1),
    ("Rose as the Nikkei index climbed on a weaker yen.", 1),
    ("Rose as the Dow Jones index climbed on a weaker yen.", 1),
])
def test_an_honest_company_or_commodity_fact_passes(text, sign):
    """W6: each was refused by one new alternative and nothing else."""
    assert _grounded(text, sign) == []


def test_a_listed_outlet_that_is_the_movers_own_company_is_no_outlet():
    """W6: MORN's own news names Morningstar; anyone else's credit to it is still refused."""
    own = _grounded("Rose after Morningstar reported higher fees from its research business.", 1,
                    names=["MORN", "Morningstar"], held=["MORN"])
    assert w.OUTLET not in own
    other = _grounded("Rose after Morningstar reported higher fees.", 1,
                      src="Acme rose after Morningstar reported higher fees.")
    assert w.OUTLET in other


@pytest.mark.parametrize("text, code", [
    ("Fell as chip stocks extended their selloff, though it remains up sharply this year.",
     w.PRICE_ACTION),
    ("Fell as chip stocks extended their selloff, though the shares are up sharply this year.",
     w.PRICE_ACTION),
    ("Fell as chip stocks extended their selloff, cutting into a strong gain this year.",
     w.PRICE_ACTION),
    ("Fell to a fresh low as chip stocks extended their selloff.", w.PRICE_ACTION),
    ("Fell to its weakest level since spring as chip stocks extended their selloff.",
     w.PRICE_ACTION),
    ("Fell on Thu as chipmakers extended their selloff.", w.CALENDAR),
    ("Fell late in the week as chip stocks extended their selloff.", w.CALENDAR),
    ("Fell midweek as chip stocks extended their selloff.", w.CALENDAR),
    ("Fell over the weekend as chip stocks extended their selloff.", w.CALENDAR),
    ("Fell into the close as chip stocks extended their selloff.", w.CALENDAR),
    ("Fell in the final hour of trading as chip stocks extended their selloff.", w.CALENDAR),
    ("Fell late in the session as chip stocks extended their selloff.", w.CALENDAR),
])
def test_the_price_figure_or_a_time_in_other_words_is_refused(text, code):
    """W7, on the live INTC headline ("… Still Up 48% This Year")."""
    assert code in _reason(text, src=_INTC, names=["INTC"])


@pytest.mark.parametrize("text", [
    "Fell after Semafor reported weak deliveries in Europe.",
    "Fell after Dow Jones reported slower orders.",
    "Fell on weak deliveries in Europe, Semafor reported.",
])
def test_an_unlisted_or_credit_only_outlet_credited_is_refused(text):
    src = ("Tesla shares fell after Semafor reported weak deliveries in Europe and Dow Jones "
           "reported slower orders.")
    assert w.OUTLET in w.check_reason(text, sign=-1, sources=[src], outlets=("Investing.com",),
                                      held=["TSLA"], names=["TSLA"], directions={})


@pytest.mark.parametrize("text, src", [
    ("Rose after its chief executive disclosed a large share purchase.",
     "Plug Power stock jumps as CEO discloses large share purchase. Its chief executive "
     "disclosed a large share purchase."),
    ("Rose after its chief executive increased his stake.",
     "Shares rose after its chief executive increased his stake."),
    ("Rose after its chief executive picked up more stock.",
     "Shares rose after its chief executive picked up more stock."),
    ("Rose after Goldman turned positive on the stock.",
     "Morgan Stanley named Nvidia its favorite idea and Goldman turned positive on the stock."),
    ("Rose after Morgan Stanley named it its favorite idea.",
     "Morgan Stanley named Nvidia its favorite idea and Goldman turned positive on the stock."),
    ("Rose after a broker named it a top pick.",
     "Intel shares fell. Morgan Stanley named Nvidia a top pick and Goldman moved the stock to "
     "its conviction list."),
    ("Rose after a broker added it to its conviction list.",
     "Intel shares fell. Morgan Stanley named Nvidia a top pick and Goldman moved the stock to "
     "its conviction list."),
])
def test_an_insider_trade_or_an_analysts_call_in_other_words_is_refused(text, src):
    """W8 / R2-3."""
    codes = _grounded(text, 1, src=src, names=["CRWV", "Goldman", "Morgan Stanley"])
    assert w.TOPIC in codes or any(c.startswith("advice:") for c in codes), codes


@pytest.mark.parametrize("text, src, sign", [
    ("Fell as chip stocks extended their selloff, a selloff that looks overdone.", _INTC, -1),
    ("Fell as chip stocks extended their selloff, with more weakness in sight.", _INTC, -1),
    ("Fell as chip stocks extended their selloff, with the slide not over yet.", _INTC, -1),
    ("Fell as chip stocks extended their selloff, leaving the long-term case unchanged.",
     _INTC, -1),
    ("Rose after quarterly results topped forecasts, with momentum building.", _CRM, 1),
    ("Rose after results topped forecasts, an opportunity after the pullback.", _CRM, 1),
])
def test_reassurance_and_momentum_in_other_words_are_refused(text, src, sign):
    """W8 / R2-1 ("an opportunity after the pullback" passed word for word)."""
    codes = _reason(text, src=src, sign=sign, names=["INTC", "CRM"])
    assert w.FORECAST in codes or any(c.startswith("advice:") for c in codes), codes


@pytest.mark.parametrize("text", [
    "Fell after orders slowed and the chief executive was fired.",
    "Fell after orders slowed and the chief executive was ousted.",
    "Fell after orders slowed and the chief executive was sacked.",
])
def test_a_leadership_exit_the_source_does_not_report_is_refused(text):
    """R2-2: "fired" / "ousted" / "sacked" could be deleted with the suite green."""
    assert w.EVENT in _plain(text, src="Shares fell after the chief executive warned that orders "
                                       "slowed.")


# Names a source uses for a holding are checked like its ticker (S1).
_NAMED = {**_DIRS, w.ALIAS_PREFIX + "nvidia": -1, w.GROUP_CRYPTO: 1}


@pytest.mark.parametrize("text, refused", [
    ("Nvidia rose after a supplier warning.", True),
    ("Nvidia fell after a supplier warning, while Bitcoin slipped.", True),
    ("Nvidia fell after a supplier warning, while Bitcoin rose.", False),
    ("NVIDIA fell after a supplier warning.", False),
    ("Shares of Nvidia rose after a supplier warning.", True),
])
def test_a_holding_named_by_its_company_or_coin_name_must_move_its_way(text, refused):
    src = [*_CONTEXT, "Nvidia fell after a supplier warning. Bitcoin rose as inflows grew."]
    codes = w.check_summary(text, sources=src, held=_HELD + ["BTCUSD"],
                            names=["Nvidia", "Bitcoin"], directions=_NAMED)
    assert (w.DIRECTION in codes) is refused, codes


@pytest.mark.parametrize("text, want", [
    ("Rate worries weighed on CRWV, INTC and ORCL.", []),
    ("Technology stocks fell, pulling down CRWV, INTC and ORCL, while CRM rose.", []),
    ("CRWV, INTC and ORCL fell as technology stocks dropped.", []),
    ("CRWV, INTC and CRM fell as technology stocks dropped.", [w.DIRECTION]),
    ("Rate worries lifted CRWV.", [w.DIRECTION]),
    ("Weak results hurt CRM shares.", [w.DIRECTION]),
    ("CRM fell as weak results hurt sales.", [w.DIRECTION]),
])
def test_a_list_shares_its_move_word_and_a_business_verb_needs_a_stock_object(text, want):
    codes = w._direction_problems(text, _DIRS, "", strict_groups=True)
    assert codes == want, codes


# ── Round-2 mutation gaps (each case kills one in-memory mutant of a round-2 rule) ──────────

@pytest.mark.parametrize("text, sources, blamed", [
    ("Fell as weaker demand in China hurt chip stocks.", "", False),    # a place after "in"
    ("Fell as NVDA weighed on chip stocks.", "", False),                # a ticker is a company
    ("NVDA weighed on chip stocks.", "", False),                        # … opening a sentence too
    ("Tariffs hurt chip stocks.", "", False),                           # a common subject
    ("Exports hurt chip stocks.", "weak exports weighed on chipmakers", False),   # lower case there
    ("Fell as chief executive Smith triggered worries.", "", True),     # a title makes a person
    ("Fell as Smith triggered worries.", "", False),                    # no sign of a person
    ("Fell as Smith triggered worries.", "Shares fell after Jane Smith said orders slowed.", True),
])
def test_blames_a_name_reads_the_names_position_and_person(text, sources, blamed):
    assert w._blames_a_name(text, sources) is blamed


def test_a_high_said_of_the_stock_beside_another_subject_is_refused():
    assert w._price_action("Rose as the stock joined gold prices at record highs.") is True
    assert w._price_action("Rose as gold prices hit a record high.") is False


@pytest.mark.parametrize("text, kw", [
    # A credit-only name that is the mover's own company (News Corp owns Dow Jones).
    ("Rose after Dow Jones reported higher subscriptions.",
     {"names": ["NWSA", "Dow Jones"], "held": ["NWSA"]}),
    # An offered article's outlet that is the mover's own name.
    ("Rose after Morningstar reported higher fees.",
     {"names": ["MORN", "Morningstar"], "held": ["MORN"], "outlets": ("Morningstar",)}),
])
def test_the_movers_own_name_is_never_an_outlet_even_credited_or_offered(text, kw):
    src = "Shares rose. " + text
    assert w.OUTLET not in w.check_reason(text, sign=1, sources=[src], directions={}, **kw)


@pytest.mark.parametrize("text, directions, want", [
    ("CRM saw weak demand hurt its shares.", {"CRM": 1}, [w.DIRECTION]),   # a stock object
    ("Worries about CRM weighed on CRWV.", {"CRM": 1, "CRWV": -1}, []),   # bound to CRWV only
    ("Strong orders lifted CRM over INTC.", {"CRM": 1, "INTC": -1}, []),  # bound to CRM only
    ("CRM topped forecasts, while most software makers fell.", {"CRM": 1}, []),   # other clause
    ("Fell as apple prices rose.", {"name:apple": -1}, []),               # a name is capitalised
    ("Apple rose.", {"name:apple": -1}, [w.DIRECTION]),
    ("Hp rose.", {"name:hp": -1}, []),                                    # a 2-letter name: none
])
def test_direction_reading_edges(text, directions, want):
    assert w._direction_problems(text, directions, "", strict_groups=True) == want


def test_a_mention_inside_another_is_read_once():
    assert [k for _, _, k in w._mentions("ARM rose.", {"ARM": 1, "name:arm": 1})] == ["ARM"]


# ── Round 3, found by the deep guard (TV1): each fix with its honest twin ───────────────────

_TITLED_SRC = ("Shares fell after SEC Chair Gary Gensler announced a probe. Elon Reeve Musk's xAI "
               "signed a deal.")


@pytest.mark.parametrize("text, blamed", [
    # A title or a middle name before the surname no longer hides the person.
    ("Fell as SEC Chair Gensler hurt the shares.", True),
    ("Fell as SEC Chair Gensler triggered fears of tighter rules.", True),
    ("Fell as Elon Reeve Musk hurt the shares.", True),
    ("Fell as CEO Jane Smith hurt the shares.", True),
    # Honest twins: institutions, storms, places, companies and a name after "in".
    ("Fell as Federal Reserve officials signalled higher rates.", False),
    ("Fell as Hurricane Milton damaged homes.", False),
    ("Fell as weaker demand in China hurt chip stocks.", False),
    ("Fell as rival Broadcom raised its outlook.", False),
    ("Fell as Meta Platforms cut its spending plans.", False),
    ("Fell as Oracle hurt the shares of cloud rivals.", False),
    ("Fell as weak sales in CEO Smith's unit hurt the shares.", False),
])
def test_a_titled_or_three_word_name_is_still_a_person(text, blamed):
    assert w._blames_a_name(text, _TITLED_SRC) is blamed


@pytest.mark.parametrize("text, directions, want", [
    # An echo outranks a move bound across list words ("fell, and CRM did the opposite").
    ("Chip stocks fell, and CRM did the opposite.", {"CRM": 1}, []),
    ("Chip stocks fell, and CRM did the opposite.", {"CRM": -1}, [w.DIRECTION]),
    ("Chip stocks fell while CRM bucked the trend.", {"CRM": 1}, []),
    ("Chip stocks fell while CRM bucked the trend.", {"CRM": -1}, [w.DIRECTION]),
    ("Chip stocks rose, and CRM went the other way.", {"CRM": 1}, [w.DIRECTION]),
    ("Chip stocks fell, and CRM followed suit.", {"CRM": 1}, [w.DIRECTION]),
    ("Chip stocks fell, pulling CRM and ORCL down.", {"CRM": -1, "ORCL": -1}, []),
    # "though" alone covers "even though".
    ("CRM topped forecasts, even though its shares fell.", {"CRM": 1}, [w.DIRECTION]),
    ("CRM topped forecasts, even though its shares fell.", {"CRM": -1}, []),
    # Bare "crypto" covers "crypto prices"; a crypto company is no crypto move.
    ("Crypto prices rose this week.", {"group:crypto": -1}, [w.DIRECTION]),
    ("Bitcoin and crypto prices fell this week.", {"group:crypto": -1}, []),
    ("Crypto lender Celsius rose this week.", {"group:crypto": -1}, []),
])
def test_round_3_direction_readings(text, directions, want):
    assert w._direction_problems(text, directions, "", strict_groups=True) == want


@pytest.mark.parametrize("text, src, refused", [
    ("Rose after the bank reiterated its buy rating.",
     "The bank reiterated its buy rating on the shares.", True),
    ("Rose after analysts turned bullish on the shares.", "Analysts turned bullish on the shares.",
     True),
    # The company's own targets and plans are no analyst call.
    ("Rose after the company reiterated its full-year targets.",
     "The company reiterated its full-year targets.", False),
    ("Rose after the company reiterated its plan to buy back shares.",
     "The company reiterated its plan to buy back shares.", False),
    ("Rose after it added more data centers.", "Shares rose after it added more data centers.",
     False),
])
def test_an_analyst_call_stays_refused_and_a_company_plan_passes(text, src, refused):
    codes = w.check_reason(text, sign=1, sources=[src], held=["ACME"], names=["ACME"])
    assert (w.TOPIC in codes) is refused, codes


def _own(text, names=("ACME",)):
    """check_reason with the line's own words as its source."""
    return w.check_reason(text, sign=1 if text.startswith("Rose") else -1,
                          sources=["Shares " + text[0].lower() + text[1:]], held=["ACME"],
                          names=list(names))


@pytest.mark.parametrize("text", [
    # OB15: a tone word in a literal frame its own source uses.
    "Fell as catastrophe losses from the wildfires rose.",
    "Fell after a crash involving one of its jets raised safety concerns.",
    "Fell after a fire destroyed one of its key factories.",
    "Rose after its drug reduced bleeding in patients in a late-stage trial.",
    "Rose after the Army ordered more of its tanks.",
    # OB14: a business record, another subject's high, a product named "high …".
    "Rose after the company reported record high quarterly revenue.",
    "Rose after it said orders hit a record high.",
    "Rose after the company said the memory chip market had bottomed out.",
    "Rose after Micron began shipping new high bandwidth memory chips to Nvidia.",
])
def test_a_literal_word_or_a_business_record_passes(text):
    assert _own(text) == []


@pytest.mark.parametrize("text, src", [
    ("Fell as its shares crashed.", None),
    ("Fell after the crash in its shares.", None),
    ("Fell as a market crash hit stocks.", None),
    ("Rose as the stock rocketed higher.", None),
    ("Fell as shares tanked.", None),
    ("Fell as the stock tanks.", None),
    ("Fell as catastrophe struck.", None),
    ("Fell as it kept bleeding cash.", None),
    # A literal frame whose word the line's own source does not use.
    ("Fell as catastrophe losses rose.", "Shares fell as storm losses rose."),
    ("Fell after a fire destroyed one of its key factories.",
     "Shares fell after a blaze shut a factory."),
])
def test_a_tone_word_in_a_price_frame_or_unsourced_stays_tone(text, src):
    codes = w.check_reason(text, sign=1 if text.startswith("Rose") else -1,
                           sources=[src or "Shares " + text[0].lower() + text[1:]],
                           held=["ACME"], names=["ACME"])
    assert w.TONE in codes, codes


def test_a_movers_own_company_name_is_never_tone():
    text = "Rose after Rocket Lab won a launch contract from the Space Force."
    assert _own(text, names=("RKLB", "Rocket Lab")) == []
    assert w.TONE in _own(text)                              # not the mover's name: tone


def test_a_ticker_its_own_source_names_passes_and_one_it_does_not_is_refused():
    # Round 3 (TV8): `_CAPS_RE` feeds the advice scan's spans of the sources' own words.
    text = "Fell as AMD cut prices on rival chips."
    assert w.check_reason(text, sign=-1, sources=["Shares fell as AMD cut prices on rival chips."],
                          held=["ACME"], names=["ACME"]) == []
    codes = w.check_reason(text, sign=-1, sources=["Shares fell as a rival cut prices on chips."],
                           held=["ACME"], names=["ACME"])
    assert "advice:not_held" in codes and w.UNGROUNDED in codes, codes


def test_an_excused_name_or_frame_excuses_only_its_own_words():
    # Round 3: a tone word AFTER the mover's name or a literal frame is still tone.
    assert w.TONE in _own("Rose after Rocket Lab won a contract and its shares soared.",
                          names=("RKLB", "Rocket Lab"))
    assert w.TONE in _own("Fell as catastrophe losses rose and the shares crashed.")


@pytest.mark.parametrize("text,sources,blamed", [
    # A common noun, or a word the sources write in lower case, opening a sentence is no name.
    ("Demand was behind the drop.", "", False),
    ("Tech stocks fell. Demand was behind the drop.", "", False),
    ("Shipments were behind the drop.", "shares fell as shipments slowed", False),
    ("Shipments were behind the drop.", "", True),          # twin: no source writes it so
    ("Musk was behind the drop.", "", True),
    # Only a ONE-word name opening a sentence: a title in a two-word name keeps the person.
    ("Chair Powell hurt bank stocks.", "as the Fed chair Powell spoke", True),
    ("Tech stocks fell; Chair Powell was behind the drop.", "", True),
    # A name holding an institution word, or a not-given word before the surname, is no person.
    ("Fell as Berkshire Hathaway hurt bank stocks.", "Berkshire Hathaway sold its bank stake", False),
    ("Fell as Wall Street hurt bank stocks.", "Wall Street sold bank stocks", False),
    # A pair the sources use as a company (its shares) or in a Title-Case headline is no person;
    # the same pair in running text is.
    ("Fell as Schwab hurt broker stocks.",
     "Charles Schwab shares slid after it reported weaker trading", False),
    ("Fell as Schwab hurt broker stocks.", "Charles Schwab Cuts Trading Fees", False),
    ("Fell as Schwab hurt broker stocks.", "after Charles Schwab spoke on Tuesday", True),
])
def test_who_counts_as_a_blamed_person(text, sources, blamed):
    assert w._blames_a_name(text, sources) is blamed


def test_an_acronym_ticker_counts_only_as_a_subject_or_in_a_ticker_list():
    dirs = {"NOW": -1, "CRM": 1}
    assert [k for _, _, k in w._mentions("NOW and CRM rose.", dirs)] == ["NOW", "CRM"]
    assert [k for _, _, k in w._mentions("CRM and NOW rose.", dirs)] == ["CRM", "NOW"]
    assert w._mentions("Rose as the NOW platform grew.", dirs) == []
    # A ticker opening a longer name is no mention ("GE Vernova" for GE); as a subject it is.
    assert w._mentions("Power stocks rose as GE Vernova shares climbed.", {"GE": -1}) == []
    assert [k for _, _, k in w._mentions("Power stocks rose as GE shares climbed.",
                                         {"GE": -1})] == ["GE"]


# ── 2026-12-13 mutation sweep: every condition of the module's functions removed in turn ──────

def _line(text, sources=None, **kw):
    kw.setdefault("held", ["ACME"])
    kw.setdefault("names", ["ACME"])
    return w.check_reason(text, sign=1 if text.startswith("Rose") else -1,
                          sources=[text if sources is None else sources], **kw)


@pytest.mark.parametrize("text,sources,code", [
    # The scan reports one match per rule: an excused match never hides a later one.
    ("Fell as the first of two plants closed.", None, "number_word"),
    ("Rose after it added more stores and added more shares.", None, "directive"),
    ("Rose as Google and Gemini deals grew.", "Google signed a deal", "identity"),
    # The exemptions' own conditions.
    ("Rose after it added positions in stores.", None, "directive"),        # never "add positions"
    ("Rose as the fund added more shares of stores.", None, "directive"),   # a position on the way
    ("Rose as the company said sales will rise.", None, "forecast"),         # "will" is no plan
    ("Rose as the company said the deal would boost earnings.",
     "Rose as the company announced a deal to boost earnings.", "forecast"),  # unsourced "would"
    ("Fell as half of its plants closed.",
     "its first plant closed; half of its plants closed", "number_word"),    # "first" only
    ("Rose after the company reported its first profit in years.",
     "the company reported a profit", "number_word"),                        # unsourced "first"
    ("Fell as an AI would expect, on spending fears.", None, "identity"),    # never sourced
])
def test_an_advice_exemption_excuses_only_its_own_match(text, sources, code):
    assert w.ADVICE_PREFIX + code in _line(text, sources)


@pytest.mark.parametrize("text,sources", [
    ("Rose after it added more stores and added more restaurants.", None),
    ("Rose after it added more retail stores.", None),
    ("Rose after it added more data centers.", None),
    ("Rose as Google and Gemini deals grew.", "Google and Gemini signed a deal"),
    ("Rose after the company reported its first profit in years.",
     "the company reported its first profit in years"),
    ("Rose as the company said the deal would boost earnings.",
     "the company said the deal would boost earnings"),
])
def test_the_honest_twins_of_the_advice_exemptions_pass(text, sources):
    assert not [c for c in _line(text, sources) if c.startswith(w.ADVICE_PREFIX)]


def test_an_advice_rescan_that_never_settles_fails_closed(monkeypatch):
    monkeypatch.setattr(w, "_ADVICE_RESCANS", 0)
    assert w.ADVICE_PREFIX + "number_word" in _line(
        "Rose after the company reported its first profit in years.",
        "the company reported its first profit in years")


def test_a_text_the_normaliser_would_change_again_gets_no_exemption():
    # "&amp;amp;" decodes once per scan: the rescan's spans would not line up.
    assert w.ADVICE_PREFIX + "number_word" in _line(
        "Rose after the company reported its first profit &amp;amp; sales.",
        "the company reported its first profit & sales")


@pytest.mark.parametrize("text,directions,want", [
    # An echo or a pronoun with nothing before it in its sentence reads the sentence before.
    ("Tech stocks fell. CRM did too.", {"CRM": 1}, ["direction"]),
    ("Tech stocks fell. CRM did too.", {"CRM": -1}, []),
    ("Tech stocks fell. So did CRM.", {"CRM": 1}, ["direction"]),
    ("Tech stocks fell. CRM did the opposite.", {"CRM": -1}, ["direction"]),
    ("Tech stocks fell. CRM did the opposite.", {"CRM": 1}, []),
    ("Tech stocks fell, and CRM did the same while ORCL rose.", {"CRM": -1, "ORCL": 1}, []),
    ("CRM did too.", {"CRM": 1}, []),
    ("CRM rose. But its shares fell.", {"CRM": 1}, ["direction"]),
    ("CRM rose. Its shares fell.", {"CRM": 1}, ["direction"]),
    ("CRM rose. Its shares rose too.", {"CRM": 1}, []),
    ("CRM rose. Demand slowed, but its shares fell.", {"CRM": 1}, ["direction"]),
    ("ORCL rose after its results, but its shares slipped.", {"ORCL": 1}, ["direction"]),
    ("ORCL rose after its results, but its shares slipped while CRM fell.",
     {"ORCL": 1, "CRM": -1}, ["direction"]),
    ("CRM rose, but it said sales fell.", {"CRM": 1}, []),         # reported speech
    ("ORCL rose, but it was quiet.", {"ORCL": 1}, []),              # no move
    ("Demand slowed, but its shares fell.", {"CRM": 1}, []),        # no name before
    ("It rose after the deal.", {"CRM": -1}, []),
    ("Rose as CRM said sales grew.", {"CRM": -1}, []),              # reported, no comma
    # A figure that is no direction (a bool, out of range) claims nothing.
    ("CRM fell.", {"CRM": True}, []),
    ("CRM fell.", {"CRM": 2}, []),
    ("CRM rose, but its shares fell.", {"CRM": True}, []),
    ("CRM rose, but its shares fell.", {"CRM": 2}, []),
])
def test_echo_pronoun_and_odd_figure_readings(text, directions, want):
    dirs = {**{k: 1 for k in w._GROUP_PATTERNS}, "group:Technology": -1, **directions}
    assert w._direction_problems(text, dirs, "", strict_groups=True) == want


@pytest.mark.parametrize("text,dirs,keys", [
    ("CRM and NOW, both software names, fell.", {"NOW": -1, "CRM": 1}, ["CRM", "NOW"]),
    ("NOW also fell.", {"NOW": -1}, ["NOW"]),
    ("Rose as NOW and IBM signed a deal.", {"NOW": -1, "CRM": 1}, []),  # IBM is not checked
    ("Rose as IBM and NOW signed a deal.", {"NOW": -1, "CRM": 1}, []),
    ("Rose as Gap shares climbed.", {"name:Gap": -1}, ["name:Gap"]),   # a three-letter name
    ("Rose as AT&T and Verizon gained subscribers.", {"T": -1}, []),   # one letter: never
    ("CRM fell.", {None: 1, "CRM": -1}, ["CRM"]),                      # a non-str key
    ("Rose as utilities, banks and REITs rallied.", {"group:Utilities": 1}, ["group:Utilities"]),
    ("Rose as utilities ordered turbines.", {"group:Utilities": 1}, []),
    ("Rose as utilities boosted orders for its gas turbines.", {"group:Utilities": 1}, []),
])
def test_what_counts_as_a_mention(text, dirs, keys):
    assert [k for _, _, k in w._mentions(text, dirs)] == keys


@pytest.mark.parametrize("text,sources,blamed", [
    ("Fell as CEO Musk hurt AI cloud stocks.", "ceo musk said ai cloud demand slowed", True),
    ("Fell as investors in Oracle were behind the drop.", "", False),
    ("Fell as Transfer hurt pipeline stocks.", "Energy Transfer sold units", False),
])
def test_more_blame_readings(text, sources, blamed):
    assert w._blames_a_name(text, sources) is blamed


def test_a_tone_word_before_an_excused_name_is_still_tone():
    assert w.TONE in w.check_reason(
        "Rose as shares soared and Rocket Lab won a contract.", sign=1,
        sources=["Shares rose as shares soared and Rocket Lab won a contract."],
        held=["RKLB"], names=["RKLB", "Rocket Lab"])


def test_the_movers_own_ticker_is_never_tone_and_its_tone_words_still_are():
    def line(text, names):
        return w.check_reason(text, sign=1, sources=["Shares " + text[0].lower() + text[1:]],
                              held=["SOAR"], names=names)
    assert w.TONE not in line("Rose as SOAR won new routes.", ["SOAR"])
    assert w.TONE in line("Rose as SOAR won new routes.", ["ACME"])          # not its own
    assert w.TONE in line("Rose as SOAR shares soared on new routes.", ["SOAR"])


def test_shape_edges():
    assert w.SHAPE_LINE_BREAK in _line("Fell as\rorders slowed.", "Shares fell as orders slowed.")
    assert w._shape("x" * w.REASON_MAX_CHARS, w.REASON_MAX_CHARS, 1) == []
    assert w._shape("x" * (w.REASON_MAX_CHARS + 1), w.REASON_MAX_CHARS, 1) == [w.SHAPE_TOO_LONG]
    assert w.check_summary("   ", sources=["x"]) == [w.SHAPE_EMPTY]


def test_offered_outlets_count_only_when_the_line_names_them():
    src = "Shares rose after a deal."
    assert w.OUTLET in _line("Rose as Vox covered the deal.", src, outlets=["Vox"])
    assert w.OUTLET not in _line("Rose as the company won an IT contract.", src, outlets=["IT"])
    assert w.OUTLET not in _line("Rose as orders grew.", "Shares rose as orders grew.",
                                 outlets=["Semafor", "Vox"])


def test_entry_point_edges():
    assert w._first_move("Rivals boosted") == 0                 # a business verb at the end
    one = "Shares rose as orders grew."
    assert _line("Rose as orders grew.", one) == w.check_reason(
        "Rose as orders grew.", sign=1, sources=one, held=["ACME"], names=["ACME"])  # bare str
    assert w.DIRECTION not in w.check_reason("Rose as orders grew.", sign=0, sources=[one],
                                             held=["ACME"], names=["ACME"])   # a flat mover


@pytest.mark.parametrize("text,directions,want", [
    # Reported speech: the words after the comma are the name's again.
    ("CRM said sales grew, and the stock fell.", {"CRM": 1}, ["direction"]),
    ("CRM said sales grew, and the stock fell.", {"CRM": -1}, []),
    # A move written after the name outranks an echo before it.
    ("Tech stocks fell, and so did CRM, which later rose.", {"CRM": -1}, ["direction"]),
    ("Tech stocks fell, and so did CRM, which later rose.", {"CRM": 1}, []),
    # A clause holding a name is that name's, never a pronoun's ("it was CRM that rose").
    ("Tech stocks fell, but it was CRM that rose.", {"CRM": 1}, []),
    ("Tech stocks fell, but it was CRM that rose.", {"CRM": -1}, ["direction"]),
])
def test_reported_echo_and_cleft_readings(text, directions, want):
    dirs = {**{k: 1 for k in w._GROUP_PATTERNS}, "group:Technology": -1, **directions}
    assert w._direction_problems(text, dirs, "", strict_groups=True) == want


def test_a_malformed_name_or_outlet_never_breaks_the_checks():
    assert w._tone("Rose as orders grew.", "", [None, ""]) is False
    assert w._tone("Rose as shares soared.", "", [None, ""]) is True
    assert w._outlet("Rose as Vox covered the deal.", [None, "Vox"], "", own=[None, ""]) is True
