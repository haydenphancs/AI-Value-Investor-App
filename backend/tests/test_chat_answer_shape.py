"""Counts-only measurement of the answer-first goal (2026-12-10).

`CHAT_ANSWER_SHAPE` (did the answer open with the answer?), `chat_intent.answer_ask_kind` (the kind
of question, closed labels), the `AUTO_WEB_GATE` / `AUTO_WEB_UNUSED` diagnostics and the
`CHAT_GROUNDING` `estimate=` subset. All are log-only: none may raise, none may log message or
answer text.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from app.services import chat_answer_shape as shape
from app.services import chat_web_search_service as ws
from app.services.chat_intent import ANSWER_ASK_KINDS, answer_ask_kind
from app.services.chat_numeric_grounding import (
    GroundingEvidence,
    audit_answer,
    log_grounding_audit,
)


# ── the opener classifier ─────────────────────────────────────────────────────

@pytest.mark.parametrize("answer, kind", [
    # The production answer that started this (JOBY, 2026-12-10).
    ("Caydex’s data does not provide a specific percentage probability for bankruptcy, but "
     "quantitative distress metrics highlight significant risk.", "no_data"),
    ("Caydex's report doesn't include a default probability.", "no_data"),
    ("The data here does not include quarterly figures for 2019.", "no_data"),
    ("While the data provided doesn't specify it, the trend is clear.", "no_data"),
    ("Unfortunately, I can't predict whether it will go bankrupt.", "cannot"),
    ("I am unable to provide a specific probability.", "cannot"),
    ("I don't have access to real-time data.", "cannot"),
    ("Cay AI cannot give a precise number here.", "cannot"),
    ("It is impossible to say exactly when it will run out of cash.", "impossible"),
    ("There is no reliable way to predict a bankruptcy.", "impossible"),
    ("No one can predict that.", "impossible"),
    ("A specific percentage probability is not available in Caydex's data.", "unavailable"),
    ("That figure isn't included in the report.", "unavailable"),
    # "I'm" is one token (C5): a contraction never has a space before its apostrophe.
    ("I'm unable to provide a specific probability of bankruptcy.", "cannot"),
    ("I’m not able to predict that.", "cannot"),
    ("I'm not in a position to estimate that.", "cannot"),
    # "There's" as well as "there is" (C5).
    ("There's no way to know whether it will go bankrupt.", "impossible"),
    ("There’s no reliable way to predict a bankruptcy.", "impossible"),
    # A data source, or the missing thing is itself information (C6).
    ("That specific figure is not available in Caydex's data.", "unavailable"),
    ("A precise probability is not available from the data provided.", "unavailable"),
    ("This information is not included in the report.", "unavailable"),
    ("That figure is not available.", "unavailable"),
])
def test_a_deflecting_first_sentence_is_labelled(answer, kind):
    opener, got, _ = shape.classify_opener(answer)
    assert (opener, got) == ("deflect", kind), answer


@pytest.mark.parametrize("answer", [
    "**Rough estimate: 15–30% over three years.** Based on an Altman Z of 0.41.",
    "## Bankruptcy risk\nJOBY looks unlikely to fail within 12 months — roughly 5–10%.",
    "- Joby has about 1.6 years of cash runway at its FY2025 burn.",
    "1. Short answer: low in the next year, higher over three.",
    "Apple is available in most brokerage accounts.",          # "available in" without a negation
    "The data shows revenue grew 12%.",
    "I can see three drivers.",                                 # "I can" is not a refusal
    "Caydex's data shows a cash burn of $563.8M.",
    # C6: a fact about the world that happens to say "not available / included / covered".
    "Tesla vehicles are not available in India yet.",
    "The stock is not included in the S&P 500 index.",
    "Ozempic is not covered by Medicare for weight loss.",
    "Dividends are not included in the P/E ratio.",
    # The negation belongs to the subject's own clause, not to the availability.
    "Data that is not audited is included in the report.",
])
def test_an_answer_that_opens_with_the_answer_is_direct(answer):
    assert shape.classify_opener(answer)[0] == "direct", answer


@pytest.mark.parametrize("answer", [None, "", "   \n\n", 42, ["a"], "## Only a heading\n"])
def test_an_empty_or_odd_answer_is_a_dash_and_never_raises(answer):
    assert shape.classify_opener(answer)[0] == "-"


def test_the_first_sentence_skips_headings_bullets_and_emphasis_and_keeps_decimals():
    text = "\n\n## Risk\n* **Altman Z is 0.41, deep in distress.** More here."
    assert shape.first_sentence(text) == "Altman Z is 0.41, deep in distress."


@pytest.mark.parametrize("answer, first", [
    # C7: a bold-only heading and a short label line are skipped like a "#" heading.
    ("**Cash runway**\nCaydex's data does not provide a specific probability.",
     "Caydex's data does not provide a specific probability."),
    ("Short answer:\nCaydex's data does not provide a specific probability.",
     "Caydex's data does not provide a specific probability."),
    ("- **Short answer:**\nRoughly 20-35% over three years.", "Roughly 20-35% over three years."),
    ("__Bankruptcy risk__\n\nLow within a year.", "Low within a year."),
    ("Here's the picture:\nJoby has about 1.6 years of runway.",
     "Joby has about 1.6 years of runway."),
    # A label WITH its answer on the same line is the first sentence.
    ("Short answer: Roughly 20-35%.\nMore.", "Short answer: Roughly 20-35%."),
    # A bold line that IS the answer stays: a figure, a "label: value", a sentence end.
    ("**Roughly 20-35%**\nCaydex's data does not provide it.", "Roughly 20-35%"),
    ("**Short answer: low**\nCaydex's data does not provide it.", "Short answer: low"),
    ("**Unlikely within a year.**\nCaydex's data does not provide it.",
     "Unlikely within a year."),
    # A long line ending with ':' is the opener itself, not a label.
    ("Caydex's data doesn't provide a probability, but here is what it shows:\n- Z of 0.41",
     "Caydex's data doesn't provide a probability, but here is what it shows:"),
    # Nothing but a label: that label is what the reader sees.
    ("**Cash runway**\n\n", "Cash runway"),
])
def test_the_first_sentence_skips_a_heading_or_label_line(answer, first):
    assert shape.first_sentence(answer) == first


@pytest.mark.parametrize("answer", [
    "**Cash runway**\nCaydex's data does not provide a specific probability.",
    "Short answer:\nCaydex's data does not provide a specific probability.",
])
def test_a_deflection_under_a_heading_is_a_deflection_not_a_gap(answer, caplog):
    assert shape.classify_opener(answer)[:2] == ("deflect", "no_data")
    caplog.set_level(logging.INFO, logger=shape.__name__)
    shape.log_answer_shape(answer, "What is the % chance it goes bankrupt?", door="send")
    line = _shape_lines(caplog)[0]
    assert "opener=deflect" in line and "kind=no_data" in line and "gap=0" in line, line


@pytest.mark.parametrize("answer, first", [
    # C7b: a ':'-ending line with a figure or a comma is the answer itself, never a label — and a
    # bold line the bold rule declines is never re-read as a plain label.
    ("Roughly 20-35%, based on three inputs:\n- The data does not include a probability, so this "
     "is an estimate.", "Roughly 20-35%, based on three inputs:"),
    ("About 18 months, assuming:\n- Caydex's data does not show next year's burn.",
     "About 18 months, assuming:"),
    ("**About 18 months, assuming:**\n- Caydex's data does not show next year's burn.",
     "About 18 months, assuming:"),
    ("Unlikely, for three reasons:\n- Caydex's data does not include a bankruptcy probability, but "
     "cash covers about 3 years.", "Unlikely, for three reasons:"),
    # The bold rule declines (a sentence end); the plain rule alone would have skipped it.
    ("**Unlikely. See below:**\nCaydex's data does not provide a probability.", "Unlikely."),
    # A comma in a bold line makes it the answer too.
    ("**Unlikely, for three reasons**\nCaydex's data does not include a probability.",
     "Unlikely, for three reasons"),
])
def test_an_answer_line_ending_with_a_colon_is_never_skipped_as_a_label(answer, first):
    assert shape.first_sentence(answer) == first
    assert shape.classify_opener(answer)[0] == "direct", answer


@pytest.mark.parametrize("answer, kind", [
    # The label rules still skip a real label (no figure, no comma, a few words) ...
    ("**Cash runway**\nCaydex's data does not provide a specific probability.", "no_data"),
    ("Short answer:\nCaydex's data does not provide a specific probability.", "no_data"),
    # ... and a one-line "label: answer" is read whole.
    ("Short answer: Roughly 20-35%.", None),
])
def test_the_label_rules_keep_their_deflections_and_their_one_line_answers(answer, kind):
    assert shape.classify_opener(answer)[:2] == (("deflect", kind) if kind else ("direct", None))


@pytest.mark.parametrize("answer, first", [
    # C7d: a short VERDICT line is the answer itself, never a label — bold or ending with ':'.
    ("**Low risk**\nCaydex's data does not include a bankruptcy probability, but cash covers "
     "about 3 years.", "Low risk"),
    ("**Unlikely**\nCaydex's data does not include a bankruptcy probability.", "Unlikely"),
    ("**Yes**\nThe data does not include that.", "Yes"),
    ("**Probably not**\nCaydex's data does not include a bankruptcy probability.", "Probably not"),
    ("Unlikely:\n- Caydex's data does not include a bankruptcy probability.", "Unlikely:"),
    ("Probably not:\nCaydex's data does not include a bankruptcy probability.", "Probably not:"),
    ("Most likely yes:\nCaydex's data does not include a bankruptcy probability.",
     "Most likely yes:"),
    ("Low; here's why:\nCaydex's data does not include a bankruptcy probability.",
     "Low; here's why:"),
    # Round 4: one optional intensifier before the verdict word, "risk" after a level.
    ("**Highly unlikely**\nCaydex's data does not include a bankruptcy probability.",
     "Highly unlikely"),
    ("Not likely:\nCaydex's data does not include a bankruptcy probability.", "Not likely:"),
    ("**Very low**\nCaydex's data does not include a bankruptcy probability.", "Very low"),
    ("Very low:\nCaydex's data does not include a bankruptcy probability.", "Very low:"),
    ("**Moderate risk**\nCaydex's data does not include a bankruptcy probability.",
     "Moderate risk"),
    ("**Very high risk**\nCaydex's data does not include a bankruptcy probability.",
     "Very high risk"),
    ("**Likely yes**\nCaydex's data does not include a bankruptcy probability.", "Likely yes"),
    ("Yes and no:\nCaydex's data does not include a bankruptcy probability.", "Yes and no:"),
    ("Fairly likely — here's why:\nCaydex's data does not include a bankruptcy probability.",
     "Fairly likely — here's why:"),
    # Round 5: three more intensifiers, "not" before one, a range of levels, "probably yes/no".
    ("**Extremely unlikely**\nCaydex's data does not include a bankruptcy probability.",
     "Extremely unlikely"),
    ("**Relatively low**\nCaydex's data does not include a bankruptcy probability.",
     "Relatively low"),
    ("**Somewhat likely**\nCaydex's data does not include a bankruptcy probability.",
     "Somewhat likely"),
    ("**Low to moderate**\nCaydex's data does not include a bankruptcy probability.",
     "Low to moderate"),
    ("Moderate to high risk:\nCaydex's data does not include a bankruptcy probability.",
     "Moderate to high risk:"),
    ("**Not very likely**\nCaydex's data does not include a bankruptcy probability.",
     "Not very likely"),
    ("**Probably yes**\nCaydex's data does not include a bankruptcy probability.",
     "Probably yes"),
    ("Probably no:\nCaydex's data does not include a bankruptcy probability.", "Probably no:"),
])
def test_a_short_verdict_line_is_the_answer_not_a_label(answer, first):
    assert shape.first_sentence(answer) == first
    assert shape.classify_opener(answer)[:2] == ("direct", None), answer


def test_a_verdict_answer_with_its_gap_after_it_logs_direct_and_gap(caplog):
    answer = ("**Low risk**\nCaydex's data does not include a bankruptcy probability, but cash "
              "covers about 3 years.")
    assert shape.has_gap_clause(answer) is True
    caplog.set_level(logging.INFO, logger=shape.__name__)
    shape.log_answer_shape(answer, "What is the % chance it goes bankrupt?", door="send")
    line = _shape_lines(caplog)[0]
    assert "opener=direct" in line and "kind=-" in line and "gap=1" in line, line


@pytest.mark.parametrize("label", [
    # A label that merely STARTS with a verdict word is still a label: the verdict vocabulary is
    # the whole line, or the word followed by punctuation or a spaced dash.
    "**Cash runway**", "Short answer:", "Low-cost leaders:", "High risk factors:", "No data:",
    "Possible risks:", "**Likely outcome**", "**Highlights**", "Yesterday:", "Highly uncertain:",
    # Round 4: "risk" follows a level only, and "not possible" opens a deflection, never a verdict.
    "Possible risk:", "**Likely risk**", "**Not possible**", "Not possible:", "Very:",
    "Quite a few points:", "Not possible to say:",
    # Round 5: the new intensifiers and ranges stay closed; "not" + one never makes "possible" a
    # verdict.
    "**Not quite possible**", "Not very possible:", "Extremely:", "Somewhat related:",
    "Relatively high risk factors:", "Low to mid single digits:", "Probably no data:",
])
def test_a_label_that_only_starts_like_a_verdict_still_hides_the_deflection(label):
    answer = label + "\nCaydex's data does not provide a specific probability."
    assert shape.classify_opener(answer)[:2] == ("deflect", "no_data"), answer


@pytest.mark.parametrize("answer, kind", [
    # C7c: an apology / "afraid" / "bottom line" lead-in, "isn't possible", "there isn't a way".
    ("I'm sorry, but I can't predict that.", "cannot"),
    ("I’m sorry, but I can’t predict that.", "cannot"),
    ("I'm afraid I can't give a probability.", "cannot"),
    ("I’m afraid I can’t give a probability.", "cannot"),
    ("There isn't a reliable way to predict that.", "impossible"),
    ("There isn’t a reliable way to predict that.", "impossible"),
    ("It isn't possible to predict that.", "impossible"),
    ("It isn’t possible to predict that.", "impossible"),
    ("It's not possible for me to predict that.", "impossible"),
    ("It’s not possible for me to predict that.", "impossible"),
    ("Bottom line: Caydex's data does not provide a probability.", "no_data"),
    ("Bottom line: Caydex’s data does not provide a probability.", "no_data"),
])
def test_an_apologetic_or_impersonal_deflection_is_labelled(answer, kind):
    assert shape.classify_opener(answer)[:2] == ("deflect", kind), answer


def test_a_figure_in_the_first_sentence_is_flagged():
    assert shape.classify_opener("Roughly 20% over three years.")[2] is True
    assert shape.classify_opener("Low over the next year.")[2] is False


def test_the_gap_clause_after_the_answer_is_seen():
    answer = ("Joby has about 1.6 years of runway. Caydex's data does not include the latest "
              "quarter, so this uses the FY2025 burn.")
    assert shape.has_gap_clause(answer) is True
    assert shape.has_gap_clause("Joby has about 1.6 years of runway. That is short.") is False


def test_the_classifier_is_linear_on_a_huge_answer():
    import time
    blob = ("Caydex's data " + "very " * 50_000 + "does not include it.") * 3
    t = time.perf_counter()
    shape.classify_opener(blob)
    shape.has_gap_clause(blob)
    assert time.perf_counter() - t < 0.5


@pytest.mark.parametrize("blob", [
    "a " * 600 + "is not available in the data.",
    "**" + "x " * 2000 + "**\n" + "Short answer:\n" * 500,
    ("Short:\n" * 300) + "I'm " * 2000,
    "There's " + "no " * 3000 + "way to know.",
])
def test_the_heading_skip_and_the_new_rows_stay_linear(blob):
    import time
    t = time.perf_counter()
    shape.classify_opener(blob)
    shape.has_gap_clause(blob)
    assert time.perf_counter() - t < 0.5


# ── the log line ──────────────────────────────────────────────────────────────

def _shape_lines(caplog):
    return [r.getMessage() for r in caplog.records if "CHAT_ANSWER_SHAPE" in r.getMessage()]


def test_one_counts_only_line_never_carries_text(caplog):
    caplog.set_level(logging.INFO, logger=shape.__name__)
    secret_q = "What is the % chance ZZSECRETQ goes bankrupt?"
    secret_a = "Caydex's data does not provide ZZSECRETA a probability."
    shape.log_answer_shape(secret_a, secret_q, door="stream", context_type="report",
                           trade_intent=False, session_id="s1")
    lines = _shape_lines(caplog)
    assert len(lines) == 1
    line = lines[0]
    for token in ("door=stream", "ctx=REPORT", "ask=probability", "opener=deflect",
                  "kind=no_data", "web=0", "replay=0"):
        assert token in line, (token, line)
    assert "ZZSECRET" not in line


def test_a_web_turn_and_a_replay_are_counted_but_never_read(caplog):
    caplog.set_level(logging.INFO, logger=shape.__name__)
    shape.log_answer_shape("Caydex's data does not include it.", "q", door="send", web_turn=True)
    shape.log_answer_shape("Caydex's data does not include it.", "q", door="send",
                           replay="cached")
    lines = _shape_lines(caplog)
    assert len(lines) == 2
    assert "web=1" in lines[0] and "opener=-" in lines[0]
    assert "replay=1" in lines[1] and "opener=-" in lines[1]


@pytest.mark.parametrize("ctx, label", [
    (None, "NONE"), ("", "NONE"), ("report", "REPORT"), ("TICKER_REPORT", "TICKER_REPORT"),
    ("x\nFAKE=1", "OTHER"), ("a" * 40, "OTHER"),
])
def test_the_context_label_is_closed(ctx, label, caplog):
    caplog.set_level(logging.INFO, logger=shape.__name__)
    shape.log_answer_shape("Fine.", "q", door="weird", context_type=ctx)
    line = _shape_lines(caplog)[0]
    assert f"ctx={label} " in line and "door=other" in line


def test_the_log_never_raises_on_a_broken_classifier(monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("x")
    monkeypatch.setattr(shape, "answer_ask_kind", boom)
    shape.log_answer_shape("Fine.", "q", door="send")   # must not raise


# ── the ask kind ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("q, kind", [
    ("What is the % chance it will go bankrupt?", "probability"),
    ("what are the odds NVDA doubles", "probability"),
    ("Is it likely to need more funding?", "probability"),
    ("What if rates rise 2%?", "what_if"),
    ("Suppose revenue halves — then what?", "what_if"),
    ("How long is the cash runway?", "estimate"),
    ("Roughly how big is the eVTOL market?", "estimate"),
    ("How does it compare to Archer?", "comparison"),
    ("Where will NVDA be in 5 years?", "outlook"),
    ("Who is the CEO?", "other"),
    # C11: a condition after a short object, "which" with a comparative, "… from now".
    ("What happens to Apple's earnings if iPhone sales drop by a tenth?", "what_if"),
    ("What would happen to margins should rates rise?", "what_if"),
    ("Which has the stronger balance sheet, Ford or General Motors?", "comparison"),
    ("Which segment is more profitable?", "comparison"),
    ("What could Nvidia's revenue look like two years from now?", "outlook"),
    ("Where will Tesla be in three years?", "outlook"),
    ("What might the margin look like after the merger?", "outlook"),
    ("What is Apple's revenue two years from now?", "outlook"),   # "from now" alone
    ("What is Apple's revenue in three years?", "outlook"),        # a spelled-out "in N years"
    # ... and their near-misses stay "other".
    ("Which company makes the iPhone?", "other"),
    ("What happens to the stock on earnings day?", "other"),
    ("What does a 10-K look like?", "other"),
    ("What happened to Apple's stock today? If you know.", "other"),
])
def test_the_ask_kind(q, kind):
    assert answer_ask_kind(q) == kind
    assert kind in ANSWER_ASK_KINDS


@pytest.mark.parametrize("q", [None, "", "  ", 5])
def test_the_ask_kind_of_nothing_is_none(q):
    assert answer_ask_kind(q) is None


def test_the_ask_kind_is_linear_on_a_hostile_question():
    import time
    for q in ("which " * 5000, "what happens to " * 3000, "could x " * 4000 + "look like",
              "two " * 5000 + "years from now"):
        t = time.perf_counter()
        answer_ask_kind(q)
        assert time.perf_counter() - t < 0.5


# ── the automatic web tier's diagnostics ──────────────────────────────────────

def _auto_turn(**kw):
    return ws.WebSearchTurn(user_id="u1", tier=ws.TIER_AUTO, context="REPORT", **kw)


def _lines(caplog, tag):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(tag)]


def test_an_auto_turn_that_never_called_logs_not_called_once(caplog):
    caplog.set_level(logging.INFO, logger=ws.__name__)
    turn = _auto_turn()
    turn.log_unused()
    turn.log_unused()   # the stream and its fallback both call it
    lines = _lines(caplog, "AUTO_WEB_UNUSED")
    assert lines == ["AUTO_WEB_UNUSED reason=not_called context=REPORT asked=0"]


@pytest.mark.parametrize("reason", ["deferred_only", "refused", "invalid_query"])
def test_the_last_unrun_reason_is_logged(reason, caplog):
    caplog.set_level(logging.INFO, logger=ws.__name__)
    turn = _auto_turn()
    turn.note_unrun(reason)
    turn.log_unused()
    assert _lines(caplog, "AUTO_WEB_UNUSED") == [
        f"AUTO_WEB_UNUSED reason={reason} context=REPORT asked=0"]


def test_an_unknown_unrun_reason_is_ignored(caplog):
    caplog.set_level(logging.INFO, logger=ws.__name__)
    turn = _auto_turn()
    turn.note_unrun("the user's question text")
    turn.log_unused()
    assert "reason=not_called" in _lines(caplog, "AUTO_WEB_UNUSED")[0]


def test_an_explicit_tier_or_a_search_that_ran_logs_nothing(caplog):
    caplog.set_level(logging.INFO, logger=ws.__name__)
    ws.WebSearchTurn(user_id="u1", tier=ws.TIER_EXPLICIT).log_unused()
    ran = _auto_turn()
    loop = asyncio.new_event_loop()
    try:
        ran._task = loop.create_future()
        ran.log_unused()
    finally:
        loop.close()
    assert _lines(caplog, "AUTO_WEB_UNUSED") == []


@pytest.mark.asyncio
async def test_run_web_search_records_a_deferral_and_a_refusal(caplog):
    caplog.set_level(logging.INFO, logger=ws.__name__)
    deferred = _auto_turn()
    deferred.note_tool_round(["check_company_financials", ws.WEB_SEARCH_TOOL])
    out = await ws.run_web_search(deferred, "Joby Aviation certification news")
    assert out["status"] == ws.STATUS_DEFERRED
    deferred.log_unused()
    refused = _auto_turn()
    out = await ws.run_web_search(refused, "Joby Aviation stock price today")
    assert out["status"] == ws.STATUS_REFUSED
    refused.log_unused()
    lines = _lines(caplog, "AUTO_WEB_UNUSED")
    assert lines == ["AUTO_WEB_UNUSED reason=deferred_only context=REPORT asked=0",
                     "AUTO_WEB_UNUSED reason=refused context=REPORT asked=0"]


def test_the_gate_line_is_logged_only_while_the_auto_tier_is_on(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=ws.__name__)
    d = ws.WebSearchDecision(reason="consent", context="REPORT")
    monkeypatch.setattr(ws.settings, "CHAT_AUTO_WEB_SEARCH_MODE", "off")
    ws._log_decision(d, "REPORT", "report")
    assert _lines(caplog, "AUTO_WEB_GATE") == []
    monkeypatch.setattr(ws.settings, "CHAT_AUTO_WEB_SEARCH_MODE", "on")
    ws._log_decision(d, "REPORT", "report")
    ws._log_decision(ws.WebSearchDecision(tier=ws.TIER_AUTO, reason=ws.TIER_AUTO,
                                          context="NORMAL"), "NORMAL", None)
    assert _lines(caplog, "AUTO_WEB_GATE") == [
        "AUTO_WEB_GATE granted=0 tier=none reason=consent context=REPORT",
        "AUTO_WEB_GATE granted=1 tier=auto reason=auto context=NORMAL",
    ]


def test_the_gate_hands_its_context_to_the_turn(monkeypatch):
    d = ws.WebSearchDecision(tier=ws.TIER_AUTO, reason=ws.TIER_AUTO, context="REPORT")
    turn = ws.open_web_search_turn("REPORT", "report", "q", "u1", "JOBY", session_id="s",
                                   decision=d)
    assert turn is not None and turn.context == "REPORT"


# ── CHAT_GROUNDING: the likelihood subset ─────────────────────────────────────
#
# Round 4 (2026-12-10): a NARROW positive grammar (`chat_numeric_grounding.is_likelihood_percent`)
# — "a 20% chance" (AFTER), "The probability of default is roughly 20%." (SUBJECT), "I'd put the
# odds at 15%." (PUT). A miss keeps the pre-subset audit and is acceptable; a false likelihood is
# a defect. Shapes the grammar does not know sit in `_EITHER_OUTCOME`: either verdict is fine,
# but a figure other than the likelihood itself is never counted. Round 5 narrowed it: AFTER needs
# "a" / "an" before the figure, a DASH link closes only at a sentence's end, a PUT takes no
# phrase, and 0% / 100% never count.

_EV = GroundingEvidence.from_seed({"caydex": ["Altman Z 0.41; free cash flow -563.8M; "
                                              "revenue grew 12%"]})


@pytest.mark.parametrize("answer, ungrounded, estimate, shadow", [
    ("Rough estimate: a 15–30% chance of bankruptcy within three years.", 2, 2, 0),
    ("The odds are about 25 percent.", 1, 1, 0),
    ("The probability of default is roughly 20%.", 1, 1, 0),
    ("The chance of bankruptcy within two years is about 20%.", 1, 1, 0),
    ("Odds of default: 20%.", 1, 1, 0),
    ("a 15-30% chance Joby needs new funding within a year", 2, 2, 0),
    ("roughly a 20% probability", 1, 1, 0),
    ("The probability is ~20%.", 1, 1, 0),
    # A move's SIZE is not a likelihood: it stays under shadow_enforce.
    ("Revenue grew 12% and the risk of a 25% decline in revenue is real.", 1, 0, 1),
    ("Margin is 33%.", 1, 0, 1),
    # One sentence, two figures: only the likelihood moves out of shadow_enforce.
    ("A 20% chance revenue falls by 30%.", 2, 1, 1),
    # A grounded percent is never an estimate.
    ("Revenue grew 12%, a strong chance of more.", 0, 0, 0),
    # NOT a likelihood: another sentence's or clause's word, or a move's size. Every one of these
    # stays exactly where it was before the subset existed (shadow when a metric is named).
    ("Gross margin fell 20%. Odds are it recovers next year.", 1, 0, 1),
    ("Operating margin was 13%; chances are it stays there.", 1, 0, 1),
    ("The odds of a 20% drop are low.", 1, 0, 0),
    ("The chance of a 30% decline in revenue is small.", 1, 0, 1),
    ("A 25% downside risk from here.", 1, 0, 0),
    ("Revenue grew 114% last year, and growth is likely to slow.", 1, 0, 1),
    ("Chances are slim, but gross margin is 20%.", 1, 0, 1),
    ("The odds of a recovery are good and margin is 20%.", 1, 0, 1),
    ("The probability that margin hits 20% is low.", 1, 0, 1),
])
def test_the_estimate_subset_is_only_the_likelihood_itself(answer, ungrounded, estimate, shadow):
    a = audit_answer(answer, _EV)
    assert (a.ungrounded, a.ungrounded_estimate, a.shadow_enforce) == \
        (ungrounded, estimate, shadow), (answer, a)
    assert a.ungrounded_estimate + a.shadow_enforce <= a.ungrounded


_LIKELIHOODS = [
    # (a) AFTER — "a" / "an" before the figure (hedges around the article), the noun after it.
    ("a 15-30% chance Joby needs new funding within a year", ["15", "30%"]),
    ("roughly a 20% probability", ["20%"]),
    ("a roughly 20% chance", ["20%"]),
    ("An 80% chance the raise comes this year.", ["80%"]),
    ("a 15% to 30% chance", ["15%", "30%"]),
    ("A 20% chance revenue falls by 30%.", ["20%"]),
    ("There is maybe a 30% chance NVDA doubles within a year.", ["30%"]),
    ("There's a 30% chance the margin is 25%.", ["30%"]),
    ("There's roughly a 20% chance of a 30-50% drawdown.", ["20%"]),
    # (b) SUBJECT — [the] noun [of / that / for …] link figure, and the figure ends the clause.
    ("The probability of default is roughly 20%.", ["20%"]),
    ("The chance of bankruptcy within two years is about 20%.", ["20%"]),
    ("Odds of default: 20%.", ["20%"]),
    ("The odds would be about 5%.", ["5%"]),
    ("The probability of default could be roughly 20%.", ["20%"]),
    ("The odds are 15% to 30%.", ["15%", "30%"]),
    ("The probability is 15-30% over three years.", ["15", "30%"]),
    ("The probability of default is 20% or so.", ["20%"]),
    ("The odds of default stand at 20%.", ["20%"]),
    ("The probability of default sits at about 20%.", ["20%"]),
    ("The odds that NVDA doubles in a year are roughly 10%.", ["10%"]),
    ("Overall, the odds are about 20%, based on the runway.", ["20%"]),
    ("1. The odds of default are about 2% per year.", ["2%"]),
    # A dash link closes at a sentence's end, or the text's.
    ("Odds of default — 20%.", ["20%"]),
    ("The odds of default — 20% over three years.", ["20%"]),
    ("Odds of default — about 20%", ["20%"]),
    # (c) PUT — put / peg / place / set the odds at figure.
    ("I'd put the odds at 15%.", ["15%"]),
    ("I'd put the odds at 10%.", ["10%"]),
    ("I'd put the odds at roughly 10% over a year.", ["10%"]),
    # A range's other end still counts beside a 0% (only the certainty itself never does).
    ("a 0-5% chance", ["5%"]),
]


@pytest.mark.parametrize("answer, odds", _LIKELIHOODS)
def test_the_likelihood_itself_still_counts(answer, odds):
    from app.services.chat_numeric_grounding import likelihood_percents
    assert likelihood_percents(answer) == odds, answer


_NOT_LIKELIHOODS = [
    # Round 5, each refused by ONE rule (mutation-checked):
    # (a) needs "a" / "an" before the figure: without one it is a level ...
    "If gross margin holds above 40% chances are the multiple expands.",
    "With revenue up 94% odds are growth slows from here.",
    "Unless revenue grows 20% chances of a re-rating are slim.",
    # ... a dash link closes only at a sentence's end, never a comma, ';' or ')' ...
    "The odds of a gross margin cut — 20%, say — are low.",
    "The odds of doubling—50%, in a year—are low.",
    "Odds of default — 20%; margins are thin.",
    "(Odds of default — 20%)",
    # ... a PUT takes no phrase between the noun and "at" ...
    "It's hard to put the odds of gross margin staying at 30%.",
    "It's hard to set the probability of revenue growing at 20% per year.",
    # ... and 0% / 100% are certainties, never a likelihood, in any shape.
    "No one can promise a 100% chance that margins hold.",
    "No one can give you a 100% probability that NVDA doubles.",
    "The odds of doubling—100%, in a year—are low.",
    "The probability of a default this quarter is 0%.",
    "The odds are 100 percent.",
    "I'd put the odds at 0.0%.",
    # Round 4 — each was a false likelihood in some round.
    "It's impossible to estimate the odds of a stock compounding at 100% in a single year.",
    "No one can reliably estimate the odds of NVDA growing at 100% in one year.",
    "With higher interest rates the odds of refinancing at 9% this year are real.",
    "Higher rates raise the odds of refinancing at 9% in 2026.",
    "I can't estimate the likelihood of gross margins staying at 30%.",
    "Default probability rises sharply assuming operating margins are just 5%.",
    "The odds improve considering gross margins are 20%.",
    "The odds improve now gross margins are 20%.",
    "The chance this year's margin will be 40% is small.",
    "The odds of a roughly 20% or so decline in revenue are low.",
    "The odds of an approximately 20%, or larger, gain are slim.",
    "The odds of 100%, or larger, gains in a year are low.",
    "The odds of 50%–plus drawdowns are low.",
    # Round 4 guards, each refused by ONE rule (mutation-checked):
    # the noun must open its clause ("There's a good chance …" is what might happen) ...
    "There's a good chance that margin is 25%.",
    "There's a chance that the margin is 25%.",
    # ... its phrase opens with of / that / for ...
    "The chance this year's margin is 40%, though, is small.",
    # ... and holds no copula, conjunction or subordinator ...
    "The odds of default given margins are 20%.",
    "The probability of a cut is low so margin is 20%.",
    # ... after a "that" clause only the sentence end closes the figure ...
    "The chance that this year's margin is 40%, if anything, is small.",
    # ... a time frame is followed by the clause's end too ...
    "The chance that operating margin is 25% by 2027 is about 30%.",
    # ... and a hyphenated compound after the figure is no likelihood noun.
    "A 20% probability-weighted upside.",
    "The probability-weighted return is 20%.",
    "The odds are 20% higher for small caps.",
    "Odds are 20% of users churn.",
    # ... and no shape reads across a line break.
    "Revenue fell 20%\nChances are it recovers.",
    "The odds of default\nMargin is 20%.",
    # Rounds 1-3: a move's size or a level after the likelihood word.
    "There's a chance revenue falls by about 20%.",
    "There's a real chance margins compress by roughly 5%.",
    "There's a chance of a revenue decline of 30%.",
    "The odds favor a decline in gross margin of 20%.",
    "Odds favor a margin drop of 20% or more.",
    "The probability of default rises as operating margin falls to around 5%.",
    "There is a good chance operating margin reaches about 25% next year.",
    "No one can put reliable odds on a gain of 100% in one year.",
    "The odds of NVDA rising about 100% in a year can't be estimated.",
    "There's a chance the margin is 25%.",
    "There's a good chance gross margin is above 40% next year.",
    "There's a chance margins settle at 20%.",
    "The probability of a drop when margin is 20% is low.",
    "The odds of a decline that is 20% or more are low.",
    "The odds of a 100% or larger gain in a year can't be estimated reliably.",
    "No one can give reliable odds of a 100% or bigger move in one year.",
    "The odds of a 100% to 150% gain in a year can't be estimated.",
    "The odds of a 50%-plus drawdown are low.",
    "There's a chance of a 20% to 30% decline in revenue.",
    "The odds of a 20% or so decline in revenue are low.",
    "The odds of a 100%, or larger, gain are slim.",
    "The odds of 100% to 150% gains are low.",
    "The odds of 100% or larger gains are low.",
    "The odds of 50%-plus drawdowns are low.",
    "Default probability rises sharply given operating margins are just 5%.",
    "The odds improve after gross margins are 20%.",
    "The chances improve until margin is 20%.",
    "The odds for operating margin to be 20% or more are low.",
    "The odds that operating margin will be 20% by 2027 seem low.",
    "The probability of default given margin is 20% or less is low.",
    "There's a chance it would be 20%.",
    "Gross margin fell 20%. Odds are it recovers next year.",
    "Operating margin was 13%; chances are it stays there.",
    "The odds of a 20% drop are low.",
    "A 25% downside risk from here.",
    "Doubling would take a 100% gain in a year, and no one can put reliable odds on a price "
    "move that size.",
]


@pytest.mark.parametrize("answer", _NOT_LIKELIHOODS)
def test_a_size_or_level_is_never_a_likelihood(answer):
    from app.services.chat_numeric_grounding import likelihood_percents
    assert likelihood_percents(answer) == [], answer


@pytest.mark.parametrize("answer", _NOT_LIKELIHOODS)
def test_a_size_or_level_keeps_its_pre_subset_audit(monkeypatch, answer):
    """Twin of the audit before the estimate subset: with the likelihood predicate forced off,
    every count is the same — the subset moved nothing it should not have."""
    from app.services import chat_numeric_grounding as cng
    now = audit_answer(answer, _EV)
    assert now.ungrounded_estimate == 0, answer
    monkeypatch.setattr(cng, "is_likelihood_percent", lambda _m, _t: False)
    assert audit_answer(answer, _EV) == now


_EITHER_OUTCOME = [
    # Shapes the narrow grammar may miss (each keeps the pre-subset audit when it does): only
    # the likelihood itself may ever be counted, never the size beside it.
    ("I'd estimate the odds at 15%.", {"15%"}),
    ("I'd estimate the odds of NVDA doubling at around 10%.", {"10%"}),
    ("I rate the odds at 20%.", {"20%"}),
    ("The odds are about 1 in 4, or 25 percent.", {"25 percent"}),
    ("The odds of NVDA rising 100% are about 5%.", {"5%"}),
    ("The odds NVDA doubles in the next year are about 5%.", {"5%"}),
    ("There is a probability of roughly 20% that revenue falls.", {"20%"}),
    ("A 10% risk of default over five years.", {"10%"}),
    ("The probability of a 20% decline in revenue is about 15%.", {"15%"}),
    ("The probability of a 10% or greater decline in revenue is about 30%.", {"30%"}),
    ("The odds of default — roughly 20% — are high.", {"20%"}),
    ("The chance of default is 20% and margin is 5%.", {"20%"}),
    ("- **Probability of default:** about 20%", {"20%"}),
    # Round 5: no article before the figure, a PUT with a phrase, an adjective before the figure.
    ("I'd give it 20% odds.", {"20%"}),
    ("20 percent annual probability", {"20 percent"}),
    ("an estimated 20% chance", {"20%"}),
    ("I'd put the odds of a doubling at roughly 10% over a year.", {"10%"}),
]


@pytest.mark.parametrize("answer, allowed", _EITHER_OUTCOME)
def test_a_shape_the_grammar_may_miss_never_counts_another_figure(answer, allowed):
    from app.services.chat_numeric_grounding import likelihood_percents
    assert set(likelihood_percents(answer)) <= allowed, answer
    a = audit_answer(answer, _EV)
    assert a.ungrounded_estimate + a.shadow_enforce <= a.ungrounded, (answer, a)


def test_the_estimate_count_and_the_eval_read_one_predicate():
    from app.services.chat_numeric_grounding import likelihood_percents
    text = ("Roughly a 20% probability of a raise. Gross margin fell 20%. Odds are it recovers. "
            "The odds are about 25 percent.")
    assert likelihood_percents(text) == ["20%", "25 percent"]
    assert audit_answer(text, GroundingEvidence.from_seed({"caydex": ["none"]})) \
        .ungrounded_estimate == 2
    for odd in (None, "", 42, ["20% chance"]):
        assert likelihood_percents(odd) == []


@pytest.mark.parametrize("blob", [
    "odds of " * 4000 + "20%",
    "chance of a b c d e f g h is about 20% " * 400,
    "probability " + "1 in 4, or " * 3000 + "20%",
    ("odds " + "x" * 30 + " ") * 2000 + "5%",
    "chance " + "a " * 40000 + "20% drop",
    "20% " * 5000,
    "odds " * 8000 + "are 20%",
    "chance that " * 4000 + "is 20%",
    "put the odds " * 3000 + "at 20%",
    "the chance x is 20% " * 1500,
    "There's a good chance margin is 25% " * 1000,
    "odds of a " * 5000 + "30-50%",
    "a " * 40000 + "20%",
    "the odds would be " * 4000 + "20%",
    "the odds of default could be " * 3000 + "20%",
    "odds are 20% to 30% " * 3000,
    "odds of " + "x or " * 6000 + "20% or more",
    "odds given " * 5000 + "20%",
    # Round 4: the lead, phrase, time-frame and ending checks stay bounded too.
    ". The odds of " + "abc " * 8000 + "are 20%.",
    ", the odds that " * 3000 + "are 20%, ",
    "The odds are 20% over the next " * 2000,
    ("The odds are 20% " + "or so " * 10) * 1000,
    # Round 5: the article window and the dash ending stay bounded too.
    "a " + "roughly " * 8000 + "20% chance",
    "an " * 20000 + "20% chance",
    "a 15-" * 6000 + "30% chance",
    "Odds of default — 20%" + " " * 60 + "\n" * 4000,
    ("Odds of default — 20%, " * 1500),
])
def test_the_likelihood_predicate_is_linear(blob):
    import time
    from app.services.chat_numeric_grounding import likelihood_percents
    t = time.perf_counter()
    likelihood_percents(blob)
    audit_answer(blob[:20_000], _EV)
    assert time.perf_counter() - t < 1.0


def test_the_log_line_carries_the_estimate_count(caplog):
    caplog.set_level(logging.INFO)
    log_grounding_audit(audit_answer("A 15–30% chance of failure.", _EV), door="send")
    line = next(r.getMessage() for r in caplog.records
                if r.getMessage().startswith("CHAT_GROUNDING"))
    assert "estimate=2 " in line and "ungrounded=2 " in line
