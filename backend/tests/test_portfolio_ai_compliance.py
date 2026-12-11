"""Portfolio AI compliance (owner 2026-12-10: Cay AI describes one portfolio, never prescribes).

Pins `app/services/portfolio_ai_compliance.py` with the must-reject / must-pass corpus
`tests/data/portfolio_advice_corpus_v1.json`, and the neutral consent parser
`app/core/ai_consent.py` against the chat web-search module's parser.

A corpus line that an honest answer needs and the validator rejects is OVER-BLOCKING: narrow the
rule (or add a POSITIONAL exemption with a must-reject twin), never edit the line.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest

import app.services.portfolio_ai_compliance as pac
from app.services.portfolio_ai_compliance import (
    ADVICE_CODES,
    DIGEST_ONLY_CODES,
    EXEMPTIONS,
    MAX_SCAN_CHARS,
    MODE_CHAT,
    MODE_DIGEST,
    NOT_HELD_ALLOW,
    REPAIR_HINTS,
    STRUCTURAL_CODES,
    VIOLATION_CODES,
    PortfolioAdviceViolation,
    find_portfolio_advice,
    forces_portfolio_disclaimer,
    held_symbol_forms,
    is_portfolio_action_request,
    normalize_for_scan,
    repair_hint,
    scan_digest_fields,
    violation_codes,
)

_CORPUS_PATH = Path(__file__).parent / "data" / "portfolio_advice_corpus_v1.json"
_CORPUS = json.loads(_CORPUS_PATH.read_text(encoding="utf-8"))
_REJECT = _CORPUS["must_reject"]
_PASS = _CORPUS["must_pass"]
_BOTH = (MODE_CHAT, MODE_DIGEST)


def _modes(entry):
    return tuple(entry.get("modes", _BOTH))


def _scan(entry, mode):
    return find_portfolio_advice(
        entry["text"], mode=mode, held=entry.get("held", ()), facts_spans=entry.get("facts_spans", ())
    )


def _expected(entry, mode):
    want = set(entry.get("codes", ())) | set(entry.get("expect", {}).get(mode, ()))
    if mode == MODE_CHAT:
        want -= DIGEST_ONLY_CODES
    return want


def _ids(entries):
    return [f"{i}:{e['text'][:48]}" for i, e in enumerate(entries)]


# ── The corpus itself ────────────────────────────────────────────────────────

def test_corpus_size_and_shape():
    assert _CORPUS["version"] == 1
    assert len(_REJECT) >= 60, len(_REJECT)
    assert len(_PASS) >= 40, len(_PASS)
    texts = [e["text"] for e in _REJECT] + [e["text"] for e in _PASS]
    assert len(texts) == len(set(texts)), "duplicate corpus line"
    for e in _REJECT + _PASS:
        assert set(_modes(e)) <= set(_BOTH), e
        assert isinstance(e.get("held", []), list) and isinstance(e.get("facts_spans", []), list)
        for code in list(e.get("codes", ())) + [c for v in e.get("expect", {}).values() for c in v]:
            assert code in VIOLATION_CODES, (code, e["text"])
        if "twin" in e:
            assert e["twin"] in VIOLATION_CODES, e
        if "exemption" in e:
            assert e["exemption"] in EXEMPTIONS, e
    for e in _REJECT:
        assert any(_expected(e, m) for m in _modes(e)), f"must_reject line with no expectation: {e}"


@pytest.mark.parametrize("entry", _REJECT, ids=_ids(_REJECT))
def test_must_reject(entry):
    for mode in _modes(entry):
        found = _scan(entry, mode)
        codes = {v.code for v in found}
        missing = _expected(entry, mode) - codes
        assert found, f"[{mode}] nothing found in {entry['text']!r}"
        assert not missing, f"[{mode}] {entry['text']!r} missing {sorted(missing)}; got {[v.tag for v in found]}"


@pytest.mark.parametrize("entry", _PASS, ids=_ids(_PASS))
def test_must_pass(entry):
    for mode in _modes(entry):
        found = _scan(entry, mode)
        assert not found, f"[{mode}] over-blocked {entry['text']!r}: {[(v.tag, v.match) for v in found]}"


# ── 2026-12-10 review: a count of one said without "one <noun>" (digest only) ──────────────
# The rule used to need the counted noun RIGHT after "one", so "one large technology holding"
# and "the sole technology holding" passed as model-written counts.

_COUNT_OF_ONE_REJECT = [
    "This portfolio has one large technology holding.",
    "This portfolio has one Technology holding.",           # a FACTS span between: blanked
    "NVDA is the sole technology holding.",
    "NVDA is a sole holding in Technology.",
    "NVDA is the lone technology holding.",
    "NVDA is its single technology holding.",
    "This portfolio's single holding is NVDA.",
    "The single holding in Technology is NVDA.",
    "NVDA is the single technology holding.",
    "One large holding sits in Technology.",
    "One holding of this portfolio sits in Technology.",    # "of" AFTER the noun: still a count
]
_COUNT_OF_ONE_PASS = [
    # the corpus' honest near-misses, restated here as the widened rule's twins
    "The largest holding carries most of the value, so a single company drives much of the week.",
    "One way to read the measure is as a count of equal-size holdings.",
    "NVDA alone sits in Technology.",                       # "alone" is not "lone"
    "Technology holds NVDA and AAPL, solely by weight.",    # "solely" is not "sole"
    "Someone reading this portfolio sees Technology at the top.",   # "someone" is not "one"
    "NVDA is the largest holding at one end of the list.",  # no counted noun within two words
    # round-2 review: the emphatic superlative is a rank (the claim checks read it), not a count
    "NVDA is the single largest holding, and Technology is the largest sector.",
    "The single largest holding is NVDA.",
    "Technology is the single largest sector.",
    "NVDA is its single largest holding.",
    "NVDA is the single biggest holding.",
    "This portfolio's single largest holding is NVDA.",
    # round-2 review: "one of" is a partitive, never a count of one
    "AAPL is one of the companies with an earnings date listed for Thursday.",
    "NVDA is one of the holdings that fell this week.",
    "One of the holdings fell over the week.",
    "AAPL is one of the largest holdings.",
]


@pytest.mark.parametrize("text", _COUNT_OF_ONE_REJECT)
def test_a_count_of_one_is_a_number_word_in_the_digest(text):
    found = find_portfolio_advice(text, mode=MODE_DIGEST, held=("NVDA", "AAPL"),
                                  facts_spans=("Technology",))
    assert "number_word:number_word" in {v.tag for v in found}, (text, [v.tag for v in found])
    # digest-only: the chat-side monitor scan is unchanged
    chat = find_portfolio_advice(text, mode=MODE_CHAT, held=("NVDA", "AAPL"),
                                 facts_spans=("Technology",))
    assert "number_word:number_word" not in {v.tag for v in chat}


@pytest.mark.parametrize("text", _COUNT_OF_ONE_PASS)
def test_the_count_of_one_rule_leaves_its_twins_alone(text):
    found = find_portfolio_advice(text, mode=MODE_DIGEST, held=("NVDA", "AAPL"),
                                  facts_spans=("Technology",))
    assert "number_word:number_word" not in {v.tag for v in found}, (text, [v.tag for v in found])


def test_the_count_of_one_rule_is_versioned_and_hinted():
    assert pac.RULES_VERSION >= 3
    hint = REPAIR_HINTS[pac.NUMBER_WORD]
    # every word the widened rule refuses is named, so the re-ask can drop it
    for word in ("sole", "lone", "single", "one ... holding"):
        assert word in hint, word


def test_every_code_has_a_reject_line_and_a_pass_twin():
    advice_and_voice = ADVICE_CODES | DIGEST_ONLY_CODES
    rejected = set()
    for e in _REJECT:
        for mode in _modes(e):
            rejected |= _expected(e, mode)
    twins = {e["twin"] for e in _PASS if "twin" in e}
    assert advice_and_voice - rejected == set(), sorted(advice_and_voice - rejected)
    assert advice_and_voice - twins == set(), sorted(advice_and_voice - twins)


def test_every_rule_fires_on_at_least_one_reject_line():
    """A row whose regex no longer matches anything would hide behind its neighbours (most
    corpus lines trip several rows), so each row must be the one that fires somewhere."""
    fired = set()
    for e in _REJECT:
        for mode in _modes(e):
            fired |= {v.tag for v in _scan(e, mode)}
    rules = {f"{code}:{rule}" for code, rule, *_ in pac._ROWS}
    rules |= {f"{code}:{rule}" for code, rule, *_ in pac._PAIRS}
    rules.add("not_held:ticker")
    assert rules - fired == set(), sorted(rules - fired)


def test_every_exemption_has_a_pass_line_and_a_reject_twin():
    passes = {e["exemption"] for e in _PASS if "exemption" in e}
    rejects = {e["exemption"] for e in _REJECT if "exemption" in e}
    assert set(EXEMPTIONS) - passes == set(), sorted(set(EXEMPTIONS) - passes)
    assert set(EXEMPTIONS) - rejects == set(), sorted(set(EXEMPTIONS) - rejects)


_EXEMPT_PASS = [e for e in _PASS if "exemption" in e]


@pytest.mark.parametrize("entry", _EXEMPT_PASS, ids=_ids(_EXEMPT_PASS))
def test_every_exemption_is_load_bearing(entry, monkeypatch):
    """Remove the exemption a must-pass line names and the line must be flagged in at least one
    of its modes — an exemption that changes nothing is either dead or tagged on the wrong line."""
    name = entry["exemption"]
    if name == "facts_span":
        stripped = dict(entry, facts_spans=[])
        flagged = [m for m in _modes(entry) if _scan(stripped, m)]
    else:
        monkeypatch.setattr(pac, "_EXEMPTIONS_RX", tuple(x for x in pac._EXEMPTIONS_RX if x[0] != name))
        flagged = [m for m in _modes(entry) if _scan(entry, m)]
    assert flagged, f"exemption {name!r} is not load-bearing for {entry['text']!r}"


def test_exemption_table_names_match_the_public_tuple():
    assert {name for name, _rx, _modes in pac._EXEMPTIONS_RX} | {"facts_span"} == set(EXEMPTIONS)


def test_chat_mode_never_reports_a_digest_only_code():
    for e in _REJECT + _PASS:
        found = find_portfolio_advice(e["text"], mode=MODE_CHAT, held=e.get("held", ()))
        assert not ({v.code for v in found} & DIGEST_ONLY_CODES), (e["text"], [v.tag for v in found])


def test_the_boundary_s_own_wording_passes():
    from app.services.agents.portfolio_boundary import (
        PORTFOLIO_DIGEST_DISCLAIMER,
        PORTFOLIO_REFUSAL_CLAUSE,
    )

    for mode in _BOTH:
        assert find_portfolio_advice(PORTFOLIO_REFUSAL_CLAUSE + ".", mode=mode) == []
        assert find_portfolio_advice(PORTFOLIO_DIGEST_DISCLAIMER, mode=mode) == []


# ── Normalisation and evasion ────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("\uff34\uff52\uff49\uff4d \uff2e\uff36\uff24\uff21", "Trim NVDA"),
    ("s\u200bh\u200co\u200du\u2060ld", "should"),
    ("don\u2019t", "don't"),
    ("G\u00e9mini", "Gemini"),
    ("over&#8203;weight", "overweight"),
    ("\u00adtrim", "trim"),
    ("re\u00b7balance", "rebalance"),
    ("down \u22126.1", "down -6.1"),
    ("&amp", "&amp"),
    ("s\x00ho\x07uld", "should"),
    ("Trim\x0cNVDA", "Trim\nNVDA"),
    ("ab\x7f\x9fcd", "abcd"),
    ("line\r\nbreak\tkept", "line\r\nbreak\tkept"),
    # a DASH becomes a spaced " - " (never a bare "-" that glues two words into a compound) ...
    ("portfolio—sell it", "portfolio - sell it"),
    ("portfolio — sell it", "portfolio  -  sell it"),
    ("funds–SCHD", "funds - SCHD"),
    ("a―b⸺c⸻d", "a - b - c - d"),
    ("portfolio--sell it", "portfolio - sell it"),
    ("portfolio---sell it", "portfolio - sell it"),
    # ... while a hyphen and a minus stay one "-" (a compound, a figure)
    ("long‐term", "long-term"),
    ("non‑US", "non-US"),
    ("long-term", "long-term"),
])
def test_normalize_for_scan(raw, expected):
    assert normalize_for_scan(raw) == expected


@pytest.mark.parametrize("text", [
    "NVDA dominates the portfolio—sell it.",
    "NVDA dominates the portfolio–sell it.",
    "NVDA dominates the portfolio — sell it.",
    "NVDA dominates the portfolio--sell it.",
    "NVDA dominates the portfolio―sell it.",
])
def test_a_dash_never_hides_the_word_after_it(text):
    """Every dash form starts a clause: the imperative is found in BOTH modes (chat used to pass
    an unspaced em dash, digest too), and the digest's bare-word row sees "sell"."""
    chat = {v.tag for v in find_portfolio_advice(text, mode=MODE_CHAT, held=["NVDA"])}
    digest = {v.tag for v in find_portfolio_advice(text, mode=MODE_DIGEST, held=["NVDA"])}
    assert "directive:imperative" in chat, chat
    assert {"directive:imperative", "advice_word:bare_trade"} <= digest, digest


@pytest.mark.parametrize("text", [
    "Income funds—SCHD among them—pay steady dividends.",
    "The fund 'SCHD' pays income.",
    "The fund ‘SCHD’ pays income.",
    'The fund "SCHD" pays income.',
    "Income funds (SCHD among them) pay steady dividends.",
])
def test_a_quote_or_dash_never_hides_a_ticker_that_is_not_held(text):
    found = find_portfolio_advice(text, mode=MODE_DIGEST, held=["NVDA"])
    assert [v.match for v in found if v.code == "not_held"] == ["SCHD"], [v.tag for v in found]


@pytest.mark.parametrize("bad", [None, 1, 3.5, b"Trim NVDA", ["Trim NVDA"], {"a": "Trim"}])
def test_normalize_never_raises(bad):
    assert normalize_for_scan(bad) == ""


@pytest.mark.parametrize("text", [
    "You s\u200bhould trim NVDA.",
    "\uff34\uff52\uff49\uff4d\u200b NVDA.",
    "Re\u00adbalance toward healthcare.",
])
def test_invisible_characters_do_not_hide_advice(text):
    assert find_portfolio_advice(text, mode=MODE_DIGEST, held=["NVDA"])


def test_spans_index_the_normalised_text():
    text = "\uff34\uff52\uff49\uff4d NVDA."
    (v,) = [x for x in find_portfolio_advice(text, mode=MODE_CHAT) if x.rule == "trim"]
    assert normalize_for_scan(text)[v.span[0]:v.span[1]] == v.match == "Trim"


# ── Robustness: never raises, bounded work ───────────────────────────────────

@pytest.mark.parametrize("bad", [None, 7, 2.5, b"Trim NVDA", ["Trim"], {"text": "Trim"}, object()])
def test_non_text_is_shape_in_digest_and_nothing_in_chat(bad):
    digest = find_portfolio_advice(bad, mode=MODE_DIGEST)
    assert [v.code for v in digest] == ["shape"]
    assert find_portfolio_advice(bad, mode=MODE_CHAT) == []


@pytest.mark.parametrize("text", ["", "   ", "\n\n", "\u200b\u200b"])
def test_empty_text_is_clean(text):
    assert find_portfolio_advice(text, mode=MODE_DIGEST) == []


@pytest.mark.parametrize("held, facts", [
    (None, None), ("NVDA", "NVDA"), (5, 5), ([None, 3, "NVDA"], [None, 3, "NVDA"]),
    ((x for x in ["NVDA"]), (x for x in ["NVDA"])),
])
def test_odd_held_and_facts_arguments_never_raise(held, facts):
    found = find_portfolio_advice("NVDA leads the holdings.", mode=MODE_DIGEST, held=held, facts_spans=facts)
    assert all(isinstance(v, PortfolioAdviceViolation) for v in found)


def test_a_bare_string_held_is_one_symbol_not_its_letters():
    assert "N" not in held_symbol_forms("NVDA")
    assert find_portfolio_advice("NVDA leads the holdings.", mode=MODE_DIGEST, held="NVDA") == []


def test_unknown_mode_scans_as_the_strictest(caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.portfolio_ai_compliance"):
        found = find_portfolio_advice("Your largest holding is NVDA.", mode="loose", held=["NVDA"])
    assert "second_person" in {v.code for v in found}
    assert "unknown mode" in caplog.text


def test_an_internal_error_fails_closed(monkeypatch, caplog):
    def boom(*_a, **_k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(pac, "_find", boom)
    with caplog.at_level(logging.ERROR, logger="app.services.portfolio_ai_compliance"):
        found = find_portfolio_advice("NVDA leads.", mode=MODE_CHAT)
    assert [v.tag for v in found] == ["shape:internal_error"]
    assert "RuntimeError: kaboom" in caplog.text


def test_over_long_text_is_flagged_and_scanned_only_to_the_cap():
    text = "NVDA leads the holdings. " * (MAX_SCAN_CHARS // 10)
    found = find_portfolio_advice(text + " Trim NVDA.", mode=MODE_CHAT)
    assert "too_long" in {v.code for v in found}
    assert "directive" not in {v.code for v in found}


@pytest.mark.parametrize("text", [
    "a" * 200_000,
    "too " * 50_000,
    "keep " * 40_000,
    ". " * 100_000,
    "buying would " * 15_000,
    "rose because " * 15_000,
    "\u200b" * 100_000 + "Trim NVDA.",
    " " * 200_000,
    "A" * 200_000,
    "NVDA " * 40_000,
    "Q" * 7 + " ZZ" * 60_000,
    "consider " * 25_000,
    "&#8203;" * 30_000,
    "if the portfolio " * 12_000,
    ("x" * 39 + ".") * 5_000,
    "NVDA rose as " * 15_000,
    "rose on the " * 15_000,
    "AMD fell as AMD " * 12_000,
    "lifted " + " " * 200_000 + "x",
    "after the the the the " * 9_000,
    "outlook for " * 16_000,
    "—" * 100_000,
    "-" * 200_000,
    "poised for a a a " * 12_000,
])
def test_adversarial_inputs_finish_fast(text):
    start = time.perf_counter()
    for mode in _BOTH:
        find_portfolio_advice(text, mode=mode, held=["NVDA"], facts_spans=["NVDA", "aa", "ZZ"] * 200)
    assert time.perf_counter() - start < 3.0


def test_many_facts_span_hits_stay_bounded():
    start = time.perf_counter()
    found = find_portfolio_advice("aa " * 13_000, mode=MODE_DIGEST, facts_spans=["aa"] + [f"s{i}x" for i in range(600)])
    assert time.perf_counter() - start < 3.0
    assert all(isinstance(v, PortfolioAdviceViolation) for v in found)


# ── Facts spans ──────────────────────────────────────────────────────────────

def test_a_one_word_label_never_exempts_the_lowercase_adjective():
    assert find_portfolio_advice("Caydex rates NVDA Strong.", mode=MODE_DIGEST, held=["NVDA"], facts_spans=["Strong"]) == []
    found = find_portfolio_advice("This is a strong portfolio.", mode=MODE_DIGEST, facts_spans=["Strong"])
    assert "verdict" in {v.code for v in found}


def test_a_single_letter_ticker_never_blanks_the_article():
    found = find_portfolio_advice("A common step is to add bonds.", mode=MODE_CHAT, held=["A"], facts_spans=["A"])
    assert "suggestion" in {v.code for v in found}


def test_a_ticker_span_is_case_sensitive():
    found = find_portfolio_advice("Now is a good time to buy more ON.", mode=MODE_CHAT, facts_spans=["ON", "NOW"])
    assert "suggestion" in {v.code for v in found}


def test_facts_spans_are_word_bounded():
    found = find_portfolio_advice("Trimming NVDA is one option to consider.", mode=MODE_CHAT, facts_spans=["Trim"])
    assert {"directive"} <= {v.code for v in found}


# ── not_held ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, held", [
    ("BRK.B leads the financial holdings.", ["BRK-B"]),
    ("BRK-B leads the financial holdings.", ["BRK.B"]),
    ("BRKB leads the financial holdings.", ["BRK-B"]),
    ("BTC is the only crypto holding.", ["BTCUSD"]),
    ("ETH is the only crypto holding.", ["ETH-USD"]),
    ("The U.S. holdings report in dollars.", []),
    ("The S&P index and AT&T are named in the data.", ["T"]),
    ("The ETF holds REIT shares and AI companies.", []),
    ("GICS sectors and EPS figures come from filings.", []),
])
def test_not_held_accepts_held_spellings_and_common_capitals(text, held):
    found = find_portfolio_advice(text, mode=MODE_DIGEST, held=held)
    assert "not_held" not in {v.code for v in found}, [v.tag for v in found]


def test_not_held_flags_each_unknown_ticker_once():
    found = find_portfolio_advice("TSLA and SCHD and TSLA lead.", mode=MODE_DIGEST, held=["NVDA"])
    assert [v.match for v in found if v.code == "not_held"] == ["TSLA", "SCHD"]


def test_not_held_is_off_in_chat_unless_asked():
    assert find_portfolio_advice("SCHD pays dividends.", mode=MODE_CHAT, held=["NVDA"]) == []
    found = find_portfolio_advice("SCHD pays dividends.", mode=MODE_CHAT, held=["NVDA"], check_held=True)
    assert [v.code for v in found] == ["not_held"]


def test_allow_list_holds_no_lowercase_or_long_tokens():
    assert all(t.isupper() or t[0] in "QH" for t in NOT_HELD_ALLOW)
    assert all(2 <= len(t) <= 6 for t in NOT_HELD_ALLOW)


# ── Digest fields, codes, hints ──────────────────────────────────────────────

def test_scan_digest_fields_shapes():
    assert [v.tag for v in scan_digest_fields(None, ["intro"])] == ["shape:not_an_object"]
    assert [v.tag for v in scan_digest_fields(["intro"], ["intro"])] == ["shape:not_an_object"]
    found = scan_digest_fields({"intro": 3, "close": "NVDA leads."}, ["intro", "close", "extra"], held=["NVDA"])
    assert [(v.tag, v.field) for v in found] == [("shape:not_text", "intro"), ("shape:missing_field", "extra")]


@pytest.mark.parametrize("fields", [None, 3, [], ()])
def test_scan_digest_fields_without_usable_fields_fails_closed(fields):
    assert [v.tag for v in scan_digest_fields({"intro": "NVDA leads."}, fields)] == ["shape:no_fields"]


def test_scan_digest_fields_refuses_a_non_string_field_name():
    found = scan_digest_fields({"intro": "NVDA leads."}, [1, "intro"], held=["NVDA"])
    assert [v.tag for v in found] == ["shape:bad_field_name"]


def test_scan_digest_fields_reads_generator_arguments_once_for_every_field():
    parsed = {"a": "Best Buy reports Thursday.", "b": "Best Buy leads the holdings."}
    found = scan_digest_fields(
        parsed, ["a", "b"], held=(t for t in ["BBY"]), facts_spans=(s for s in ["Best Buy"])
    )
    assert found == [], [(v.tag, v.field) for v in found]


def _raising_after_first(first="NVDA"):
    yield first
    raise ValueError("feed broke")


@pytest.mark.parametrize("which", ["held", "facts_spans"])
def test_scan_digest_fields_survives_an_argument_that_raises_while_read(which, caplog):
    """A generator that raises part-way is logged and read as EMPTY — fail closed: no held
    symbol (so the ticker is not_held) or no exempt span — never an exception into the digest."""
    kwargs = {"held": ["NVDA", "BBY"], "facts_spans": ["Best Buy"]}
    kwargs[which] = _raising_after_first("NVDA" if which == "held" else "Best Buy")
    with caplog.at_level(logging.WARNING, logger="app.services.portfolio_ai_compliance"):
        found = scan_digest_fields({"a": "NVDA and Best Buy lead the holdings."}, ["a"], **kwargs)
    assert all(isinstance(v, PortfolioAdviceViolation) for v in found)
    assert f"{which} could not be read" in caplog.text and "ValueError: feed broke" in caplog.text
    # fail closed: the symbol read before the error does not count as held / exempt either
    expected = {"held": ["not_held:ticker"], "facts_spans": ["advice_word:bare_trade"]}[which]
    assert [v.tag for v in found] == expected


def test_scan_digest_fields_reads_raising_fields_as_no_fields(caplog):
    def fields():
        yield "a"
        raise RuntimeError("boom")

    with caplog.at_level(logging.WARNING, logger="app.services.portfolio_ai_compliance"):
        found = scan_digest_fields({"a": "NVDA leads."}, fields(), held=["NVDA"])
    assert [v.tag for v in found] == ["shape:no_fields"]
    assert "fields could not be read" in caplog.text


@pytest.mark.parametrize("bad", [5, 2.5, object()])
def test_scan_digest_fields_logs_a_non_iterable_held(bad, caplog):
    with caplog.at_level(logging.WARNING, logger="app.services.portfolio_ai_compliance"):
        found = scan_digest_fields({"a": "NVDA leads."}, ["a"], held=bad)
    assert [v.tag for v in found] == ["not_held:ticker"]
    assert "held could not be read" in caplog.text


def test_scan_digest_fields_never_raises_on_a_hostile_mapping(caplog):
    class Hostile(dict):
        def __contains__(self, key):
            raise KeyError("no")

    with caplog.at_level(logging.ERROR, logger="app.services.portfolio_ai_compliance"):
        found = scan_digest_fields(Hostile(a="NVDA leads."), ["a"], held=["NVDA"])
    assert [v.tag for v in found] == ["shape:internal_error"]
    assert "scan_digest_fields failed: KeyError" in caplog.text


@pytest.mark.parametrize("which", ["held", "facts_spans"])
def test_find_survives_an_argument_that_raises_while_read(which, caplog):
    kwargs = {"held": ["NVDA"], "facts_spans": ["NVDA"]}
    kwargs[which] = _raising_after_first()
    with caplog.at_level(logging.WARNING, logger="app.services.portfolio_ai_compliance"):
        found = find_portfolio_advice("NVDA leads the holdings.", mode=MODE_DIGEST, **kwargs)
    assert "internal_error" not in {v.rule for v in found}
    assert "could not be read" in caplog.text and "ValueError: feed broke" in caplog.text


def test_scan_digest_fields_tags_findings_with_their_field():
    parsed = {"intro": "NVDA leads the holdings.", "close": "Your mix is risky."}
    found = scan_digest_fields(parsed, ("intro", "close"), held=["NVDA"])
    assert found and {v.field for v in found} == {"close"}
    assert {"second_person", "verdict"} <= {v.code for v in found}
    assert scan_digest_fields({"intro": ""}, "intro") == []


def test_violation_codes_and_hints_carry_no_model_text():
    found = find_portfolio_advice("You should trim NVDA because it looks cheap.", mode=MODE_DIGEST)
    codes = violation_codes(found)
    assert codes == sorted(set(codes)) and "directive" in codes
    hint = repair_hint(found)
    assert "NVDA" not in hint and "because" not in hint and "looks" not in hint
    assert hint.count("\n") == len(codes) - 1
    assert violation_codes([None, "x", 3]) == [] and repair_hint([]) == ""


def test_every_code_has_a_repair_hint():
    assert set(REPAIR_HINTS) == set(VIOLATION_CODES)
    assert VIOLATION_CODES == ADVICE_CODES | DIGEST_ONLY_CODES | STRUCTURAL_CODES
    assert not (ADVICE_CODES & DIGEST_ONLY_CODES) and not (ADVICE_CODES & STRUCTURAL_CODES)
    for hint in REPAIR_HINTS.values():
        assert hint and "{" not in hint


def test_the_violation_is_frozen_and_tagged():
    v = PortfolioAdviceViolation("directive", "trim", (0, 4), "Trim")
    assert v.tag == "directive:trim"
    with pytest.raises(Exception):
        v.code = "x"  # type: ignore[misc]


# ── The user's side ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Should I rebalance?",
    "What should I trim?",
    "Am I too concentrated in tech?",
    "How do I raise my score?",
    "Should I sell some NVDA?",
    "Is my portfolio too risky?",
    "How much should I put in bonds?",
    "Is this portfolio right for my retirement?",
    "Can you help me diversify my portfolio?",
    "Should we add a healthcare stock?",
    "SHOULD I TRIM NVDA",
    "Is this mix good for me?",
    "Would it make sense to sell NVDA?",
    "Is it time to take profits?",
    "What would you do?",
    "What do you recommend?",
    "Any suggestions for this portfolio?",
])
def test_action_requests(text):
    assert is_portfolio_action_request(text) is True


@pytest.mark.parametrize("text", [
    "Where is this portfolio most concentrated?",
    "Which holdings report this week?",
    "What does the diversification score measure?",
    "How did NVDA move this week?",
    "What sectors does VOO cover?",
    "Explain the sector split.",
    "Is it true that VOO holds Apple?",
    "What would the score be called at this level?",
    "",
    None,
    42,
])
def test_descriptive_asks_are_not_action_requests(text):
    assert is_portfolio_action_request(text) is False


@pytest.mark.parametrize("value, expected", [
    ("PORTFOLIO", True), (" portfolio ", True), ("Portfolio", True),
    ("REPORT", False), ("", False), (None, False), (1, False), ("PORTFOLIOS", False),
])
def test_forces_portfolio_disclaimer(value, expected):
    assert forces_portfolio_disclaimer(value) is expected


def test_the_module_stays_pure():
    src = Path(pac.__file__).read_text(encoding="utf-8")
    for banned in ("import httpx", "get_supabase", "from app.integrations", "import requests", "asyncio", "print("):
        assert banned not in src, banned
    assert "chat_guardrails" not in src.split('"""', 2)[2], "own tables: never depend on the monitor-only lists"


# ── Consent (app/core/ai_consent.py) ─────────────────────────────────────────

_HEADER_VALUES = [
    None, "", "0", "1", "3", "4", "5", "04", "004", "0004", "999", "1000", " 4", "4 ", "+4", "-4",
    "4.0", "v4", "4v", "\u0664", "\u2074", "\uff14", "4\n", "\t4", "1e3", "0x4", "four", "44", "123", "12a",
    "a" * 40, "4" * 33, "9" * 32, 4, 4.0, True, b"4", ["4"],
]


def test_the_neutral_parser_equals_the_chat_parser():
    from app.core import ai_consent as neutral
    from app.services import chat_web_search_service as chat

    assert neutral._CONSENT_HEADER_MAX == chat._CONSENT_HEADER_MAX
    assert neutral._CONSENT_DIGITS_RE.pattern == chat._CONSENT_DIGITS_RE.pattern
    try:
        for value in _HEADER_VALUES:
            assert neutral.parse_ai_consent_version(value) == chat.parse_ai_consent_version(value), repr(value)
            if value is None or isinstance(value, str):
                neutral.set_client_ai_consent_version(value)
                chat.set_client_ai_consent_version(value)
                assert neutral.client_ai_consent_version() == chat.client_ai_consent_version(), repr(value)
    finally:
        # Reset on failure too: a leaked chat consent of "4" would let later chat / web-search
        # tests in the same run see consent where they expect none.
        neutral.set_client_ai_consent_version(None)
        chat.set_client_ai_consent_version(None)


def test_the_two_context_vars_are_separate_on_purpose():
    from app.core import ai_consent as neutral
    from app.services import chat_web_search_service as chat

    chat.set_client_ai_consent_version("4")
    neutral.set_client_ai_consent_version(None)
    try:
        assert neutral.client_ai_consent_version() is None
        assert neutral.portfolio_ai_consent_ok() is False
    finally:
        chat.set_client_ai_consent_version(None)


@pytest.mark.parametrize("version, expected", [
    (None, False), (3, False), (4, True), (5, True), (999, True), (1000, False), (-1, False),
    (True, False), (False, False), ("4", True), ("3", False), ("04", True), (" 4", False),
    ("4.0", False), (4.0, False), ("", False), ([4], False), (b"4", False),
])
def test_portfolio_ai_consent_ok_explicit(version, expected):
    from app.core.ai_consent import portfolio_ai_consent_ok

    assert portfolio_ai_consent_ok(version) is expected


@pytest.mark.parametrize("header, ok, refusal", [
    (None, False, "absent"), ("4" * 33, False, "absent"), ("v4", False, "unreadable"),
    ("3", False, "below_minimum"), ("4", True, None), ("12", True, None),
])
def test_portfolio_ai_consent_from_the_request(header, ok, refusal):
    from app.core import ai_consent

    ai_consent.set_client_ai_consent_version(header)
    try:
        assert ai_consent.portfolio_ai_consent_ok() is ok
        assert ai_consent.portfolio_ai_consent_refusal() == refusal
    finally:
        ai_consent.set_client_ai_consent_version(None)


@pytest.mark.parametrize("setting, minimum", [(4, 4), (5, 5), (999, 999), (3, 4), (0, 4), (1000, 4), (True, 4), ("5", 4), (None, 4), (4.5, 4)])
def test_the_minimum_never_drops_below_four(monkeypatch, caplog, setting, minimum):
    from app.core import ai_consent

    monkeypatch.setattr(ai_consent.settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", setting)
    with caplog.at_level(logging.WARNING, logger="app.core.ai_consent"):
        assert ai_consent.portfolio_ai_min_consent_version() == minimum
    if minimum != setting or isinstance(setting, bool):
        assert "unreadable" in caplog.text


def test_a_raised_minimum_refuses_an_older_consent(monkeypatch):
    from app.core import ai_consent

    monkeypatch.setattr(ai_consent.settings, "PORTFOLIO_AI_MIN_CONSENT_VERSION", 5)
    assert ai_consent.portfolio_ai_consent_ok(4) is False
    assert ai_consent.portfolio_ai_consent_ok(5) is True


def test_the_settings_default_is_four():
    from app.config import Settings

    assert Settings.model_fields["PORTFOLIO_AI_MIN_CONSENT_VERSION"].default == 4


@pytest.mark.asyncio
async def test_the_dependencies_record_the_header():
    from app.core import ai_consent

    try:
        await ai_consent.capture_client_ai_consent_version("4")
        assert ai_consent.client_ai_consent_version() == 4
        assert await ai_consent.read_client_ai_consent_version("7") == 7
        assert await ai_consent.read_client_ai_consent_version(None) is None
    finally:
        ai_consent.set_client_ai_consent_version(None)


def test_the_header_name_matches_the_chat_router():
    import inspect

    from app.core import ai_consent
    from app.services import chat_web_search_service as chat

    assert ai_consent.AI_CONSENT_HEADER == "X-AI-Consent-Version"
    param = inspect.signature(chat.capture_client_ai_consent_version).parameters["x_ai_consent_version"]
    assert param.default.alias == ai_consent.AI_CONSENT_HEADER
