"""Every module-level regex of the web-search gate runs in linear time (PLAN A8).

`chat_intent` scans a user message of up to 4,000 characters on EVERY turn (the ask kind, the
market-data classifier, the shadow topic), and `chat_web_search_service` scans every snippet and
every model-written query — on the single uvicorn worker. A catastrophic-backtracking pattern
there is a denial of service for every user. Same load-robust shape as
`test_chat_numeric_grounding`'s sweep: interleaved thread-CPU minima on a 4x rung (linear ≈ 4x,
quadratic ≈ 16x), confirmed by a second measurement.
"""

from __future__ import annotations

import gc
import re
import time
from typing import Callable, Tuple

import pytest

from app.services import chat_intent as ci
from app.services import chat_web_search_service as cws
from app.services import chat_chip_filter as ccf
from app.services import chat_security as cs
from app.services import web_result_hygiene as wrh


def _cpu_pair(small: Callable[[], object], big: Callable[[], object], rounds: int = 5) -> Tuple[float, float]:
    was = gc.isenabled()
    gc.disable()
    try:
        ts = tb = float("inf")
        for _ in range(rounds):
            t0 = time.thread_time()
            small()
            ts = min(ts, time.thread_time() - t0)
            t0 = time.thread_time()
            big()
            tb = min(tb, time.thread_time() - t0)
        return ts, tb
    finally:
        if was:
            gc.enable()


def _linear(rx, unit, small=3000, big=12000, floor=0.002, limit=8.0) -> bool:
    for _ in range(2):
        s = (unit * big)[:small]
        b = (unit * big)[:big]
        ts, tb = _cpu_pair(lambda: list(rx.finditer(s)), lambda: list(rx.finditer(b)))
        if tb < 0.25 and (tb < floor or tb / max(ts, 1e-6) < limit):
            return True
    return False


_UNITS = ("a.", "9.", "9,", "1 ", "$1.", "shares ", "rose ", "a ", "-", "%", " ", "s&p ", "www.",
          "<", "search ", "look ", "check ", "the ", "price ", "eur/", "usd ", "what is ", "1,0",
          "don't ", ". ", "?!", "vix ", "market ", "per ", "web ",
          # the 2026-10-09 static scrub, query and link shapes
          "a share ", "worth $", "+1% ", "AAPL 1.1 +1 ", "x:", "a.b/", "site:", "what's new with ",
          "where's ", "how much is ", "12345 ", "per dollar ",
          # the final review's shapes (2026-10-09)
          "ETH/USD 1 ", "1 ETH = ", "AAPL: $", "costs $", "AAPL close ", "usd jpy ", "settled at ",
          "ethereum ", "shiba inu ", "how did the ", "what did ", "usd5 ",
          # the review of 2026-12-23: a clause after a spaced dash
          " - ", " -- ",
          # the owner's call of 2026-12-23: a decision left to the turn before
          "worth it ", "too late for ", "good time right ", "at $1,0", "switch to ",
          # the follow-ups of b5e062e0 (2026-12-23): too late to a party, the act said another way, the terse
          # forms after "so", the marks a second reading drops, an emoji before the "?"
          "too late to the ", "too late to ", "good time to grab ", "jump on ", "make the switch ", "pick up ",
          "so ", "so pick ", '"', "**", "it`s ", "😬", "worth it 😬", "hedge ", "$1 ", "4q26 ",
          # each new slot loosened once by hand (2026-12-24): a company's run of capitalised words before "too
          # late to the …" ("Is" is an opener and a name), and the tail after "good time to grab at"
          "Is ", "good time to grab at ")

_NEW_PATTERNS = {
    ci: ("_WEB_EXPLICIT_RE", "_WEB_NEWS_RE", "_MARKET_DATA_RE",
         # 2026-12-22
         "_SECOND_PERSON_RE", "_CLAUSE_END_RE", "_SELL_OFF_NOUN_MASK_RE",
         "_FACT_MASK_RE", "_LOOK_BACK_LEAD_RE", "_LOOKUP_LEAD_RE", "_CLOSED_PERIOD_RE", "_FACT_CLAUSE_MARK_RE",
         "_FACT_NAME_RE", "_FACT_LOOKUP_OBJECT_RE", "_COLON_CLAUSE_END_RE",
         # 2026-12-23
         "_BUY_BACK_IN_RE", "_MASK_BUY_BACK_RE", "_FACT_JOINER_RE",
         # the follow-ups of b5e062e0
         "_FACT_ESTIMATE_RE", "_QUOTE_MARKS_RE", "_OTHER_APOSTROPHES_RE",
         "_NOW_FOLLOW_UP_RE"),
    cws: ("_CONSENT_DIGITS_RE", "_SENTENCE_SPLIT_RE", "_FIG_RE", "_MARKET_SUBJECT_RE",
          "_MOVE_VERB_RE", "_MOVE_CLAUSE_RE", "_FUNDAMENTAL_RE", "_MCAP_RE", "_PRICE_MARKER_RE",
          "_VOL_INDEX_RE", "_Q_MARKET_RE", "_Q_TICKER_PRICE_RE",
          # review 2026-10-09
          "_Q_MARKET_NOW_RE", "_STRONG_FIG_RE", "_STATIC_SUBJECT_RE", "_KEEP_SUBJECT_RE",
          "_FX_PAIR_RE", "_FX_PER_RE", "_SIGNED_PCT_RE", "_TICKER_QUOTE_RE", "_VALUE_CLAIM_RE",
          "_DEAL_RE", "_PRICE_UNIT_RE", "_Q_SCHEME_TOKEN_RE", "_Q_HOST_PATH_RE",
          "_Q_SITE_OPERATOR_RE", "_Q_URL_RE",
          # final review 2026-10-09
          "_Q_TICKER_CLOSE_RE", "_Q_FX_BARE_PAIR_RE", "_TICKER_COLON_QUOTE_RE", "_CRYPTO_PAIR_RE",
          "_COIN_RATE_RE", "_PRICE_VERB_RE", "_Q_PREFIXED_FIGURE_RE"),
    ccf: ("_SEARCH_THE_WEB_CHIP_RE",),
    cs: ("_WEB_CAVEAT_TAIL_RE",),
}


# Patterns used ONLY anchored (`.match` / `.fullmatch`) on a bounded string: `finditer` over 12,000
# chars is not how they run, so the sweep would measure the wrong thing. Each entry is pinned below
# to its anchored-only use (a `.search` / `.sub` / `.finditer` call on it fails that test).
_ANCHORED_ONLY = {
    "chat_intent._DEFINITIONAL_RE": "`.match` at offset 0 of the masked message, and of each later clause's "
                                    "masked 160-character head (`_after_definitions`; its cost is pinned by "
                                    "test_after_definitions_masks_only_a_head)",
    "web_result_hygiene._HOST_SHAPE_RE": "`.fullmatch` on a host already capped at 253 chars",
    "chat_web_search_service._CONSENT_DIGITS_RE": "`.fullmatch` on a header capped at 32 chars",
    "web_result_hygiene._ISO_DATE_RE": "`.match` on a page_age string",
    "web_result_hygiene._RELATIVE_AGE_RE": "`.match` on an age text capped at 40 chars",
    "chat_web_search_service._Q_YEAR_RE": "`.fullmatch` on one query token",
    "chat_web_search_service._Q_PERIOD_RE": "`.fullmatch` on one query token",
    "chat_web_search_service._Q_PRODUCT_RE": "`.fullmatch` on one query token",
}


def _patterns():
    out = []
    for mod in (ci, cws, ccf, cs, wrh):
        out += [(f"{mod.__name__.rsplit('.', 1)[-1]}.{n}", v) for n, v in vars(mod).items()
                if isinstance(v, re.Pattern)]
    out += [(f"chat_intent._TOPIC_TABLE.{label}", rx) for label, rx in ci._TOPIC_TABLE]
    out += [(f"chat_intent._ASK_KIND_TABLE.{label}", rx) for label, rx in ci._ASK_KIND_TABLE]
    return out


def _swept():
    return [(n, rx) for n, rx in _patterns() if n not in _ANCHORED_ONLY]


@pytest.mark.parametrize("name", sorted(_ANCHORED_ONLY))
def test_an_exempt_pattern_is_only_ever_used_anchored(name):
    import inspect
    mod_name, attr = name.split(".", 1)
    mod = {"chat_intent": ci, "chat_web_search_service": cws,
           "web_result_hygiene": wrh}[mod_name]
    src = inspect.getsource(mod)
    uses = re.findall(rf"\b{re.escape(attr)}\.(\w+)\(", src)
    assert uses, f"{name} is never used — drop it from the exemptions"
    assert set(uses) <= {"match", "fullmatch"}, (name, uses)


def test_the_sweep_covers_every_new_pattern():
    names = {n for n, _ in _patterns()}
    for mod, wanted in _NEW_PATTERNS.items():
        short = mod.__name__.rsplit(".", 1)[-1]
        for n in wanted:
            assert f"{short}.{n}" in names, n
    assert len([n for n in names if "_TOPIC_TABLE" in n]) == len(ci._TOPIC_TABLE)
    assert len([n for n in names if "_ASK_KIND_TABLE" in n]) == len(ci._ASK_KIND_TABLE)


@pytest.mark.parametrize("name,rx", _swept(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_pattern_is_linear(name, rx):
    slow = [unit for unit in _UNITS if not _linear(rx, unit)]
    assert slow == [], (name, slow)


def test_the_linearity_check_is_not_vacuous():
    assert not _linear(re.compile(r"(?:[a-z]\.)+Z"), "a.")


# A periodic unit never builds one opener followed by a long run, and that is the shape two patterns
# were slow on (2026-12-22): "a couple" + 4,000 spaces took 105 ms in `answer_ask_kind` (two adjacent
# `\s+` around an optional "of"), "what's the latest" + spaces 26 ms in `web_ask_kind` (`\s*\??\s*$`).
# The openers are the gate's own trigger words; every message pattern of `chat_intent` is read with each.
_OPENERS = ("a couple", "a couple of", "what's the latest", "what's new with", "buy", "sell", "hold", "or",
            "and", "is", "is this a sell off", "could", "worth", "what's the difference between", "explain",
            "define", "should i", "time", "better", "buying", "ok", "the", "my", "you", "i think", "is buying",
            "a generational", "dca", "stay", "take", "lock in", "x's", "?", "where will nvda", "will it", "which",
            "what if", "how much", "what should i do with my", "is it time for me",
            # 2026-12-22: "good price to buy" and 4,000 spaces cost 31 ms (a lookahead's two adjacent runs)
            "good price to buy", "right point to buy", "best spot to buy", "is $150 a good price to buy",
            # the second pass's rules (2026-12-22)
            "that's", "what's a buy", "which are the best buys", "or a", "or a time to pick up", "buy back",
            "add back", "get back in", "explain:", "premium or", "bargain or", "value trap or", "worth holding",
            "is worth holding", "worry that hedge funds", "was nvda", ",", ", buy", "buy the rumor on",
            "whether you would", "industrial", "was nvda a better buy", "worry that funds own",
            "can i see what hedge funds own",
            # the pure-fact whitelist (2026-12-22): its lead-ins, its tail and its closed periods
            "so, was", "hmm... was", "i was wondering, was", "was nvda a better buy than", "than amd", "than",
            "in", "back in", "over the last", "from 2015 to", "can i see which funds own", "looking back,",
            # the review of 2026-12-23: production's "buy back in", a spaced dash, the pieces, the periods
            "buy back in", "buy back into", "quick one -", "quick one --", "pick up the", "over the", "back in the",
            "nvda.copy",
            # the owner's call of 2026-12-23: switch, pick, and a decision left to the turn before
            "switch", "switch to", "should i switch", "pick", "worth switching", "worth picking", "good time",
            "too late", "worth it", "worth it at", "worth it at this", "too late for", "good time right",
            # the follow-ups of b5e062e0 (2026-12-23)
            "too late to the", "too late to the ai", "is apple too late to the", "good time to grab",
            "too late to jump on", "smart to get", "make the switch", "so", "so pick", "a pick", "the best pick",
            "a top pick in", "worth it 😬", "hedge", "than hedge", "\"", "**")
_RUNS = (" ", "\n", ". ", ", ", "? ", "\t", "\r\n", " \n")


def _opened_linear(rx, opener, run, small=2000, big=8000) -> bool:
    s = opener + run * ((small - len(opener)) // len(run)) + "\x00"
    b = opener + run * ((big - len(opener)) // len(run)) + "\x00"
    t0 = time.thread_time()
    list(rx.finditer(b))
    if time.thread_time() - t0 < 0.002:
        return True
    for _ in range(2):
        ts, tb = _cpu_pair(lambda: list(rx.finditer(s)), lambda: list(rx.finditer(b)), rounds=3)
        if tb < 0.25 and (tb < 0.002 or tb / max(ts, 1e-6) < 8.0):
            return True
    return False


@pytest.mark.parametrize("name,rx", [(n, rx) for n, rx in _swept() if n.startswith("chat_intent.")],
                         ids=lambda v: v if isinstance(v, str) else "")
def test_every_gate_pattern_is_linear_after_an_opener(name, rx):
    slow = [(opener, run) for opener in _OPENERS for run in _RUNS if not _opened_linear(rx, opener, run)]
    assert slow == [], (name, slow)


def test_the_opener_check_is_not_vacuous():
    # The two shapes the opener sweep exists for, as they were before 2026-12-22.
    assert not _opened_linear(re.compile(r"\ba\s+couple\s+(?:of\s+)?\s+(?:years?)\s+from\s+now", re.I), "a couple", " ")
    assert not _opened_linear(re.compile(r"\blatest(?:\s*\??\s*$|\s+(?:on|about)\b)", re.I), "what's the latest", " ")
    assert not _opened_linear(re.compile(r"\bgood\s+price\s+to\b(?!\s+buy\s*-?\s*backs?\b)", re.I),
                              "good price to buy", "\t")


@pytest.mark.parametrize("fn", [ci.web_ask_kind, ci.is_market_data_question, ci.web_fallback_topic,
                                ci.answer_ask_kind, ci.is_trade_intent.__wrapped__,
                                cws._scrub_market_figures, cws._is_market_data_query,
                                cws.sanitize_web_query])
@pytest.mark.parametrize("unit", ["search the web ", "a.", "rose 1% ", "price ", ". " , "x" * 7 + " ",
                                  "a couple ", "is this a sell off or ", "what's the difference between x, and ",
                                  "x? ", "buy or ", "is buying x ", "than amd ", "was x a better buy than ",
                                  "in 2020 ", "so, ", "can i see which funds own ", "buy back in ",
                                  "quick one - ", "worth it ", "too late for x ", "switch to ",
                                  "too late to the ", "good time to grab ", "so pick ", '"', "worth it 😬"])
def test_every_public_scan_is_fast_on_a_hostile_4000_char_message(fn, unit):
    payload = (unit * 4000)[:4000]
    started = time.perf_counter()
    fn(payload)
    assert time.perf_counter() - started < 0.25


# ── Cost against a twin (2026-12-22) ──────────────────────────────────────────
# A linear pattern can still be slow: a draft of this change read a 4,000-dot message in 26 ms, 17 times
# production, and a ",dca" flood in 13 ms. Each slow input is timed against a twin of the same shape and
# length with nothing to find, so the machine's speed cancels out. The twins of the five slow inputs the
# review found, each where it lives, then the whole gate.
_N = 4000


def _pad(head, run, tail="?"):
    return head + run * ((_N - len(head) - len(tail)) // len(run)) + tail


def _cheap_against(fn_attack, fn_twin, ratio, floor=0.001) -> bool:
    for _ in range(2):
        ta, tt = _cpu_pair(fn_attack, fn_twin, rounds=5)
        if ta < floor or ta / max(tt, 1e-6) < ratio:
            return True
    return False


_PATTERN_TWINS = (
    # a lookahead's `\s*-?\s*` over a run of spaces after "good price to buy"
    ("_FRAME_RE", _pad("Is $150 a good price to buy", " "), _pad("Is $150 a good price to xyz", " ")),
    ("_FRAME_RE", _pad("right point to buy", "\t"), _pad("right point to xyz", "\t")),
    # a terse form's lead read again from every mark of a flood
    ("_BARE_DECISION_RE", "." * _N, "," * _N),
    ("_BARE_DECISION_RE", "?" * _N, "," * _N),
    ("_STANDALONE_RE", "." * _N, "," * _N),
    ("_STANDALONE_RE", ":" * _N, "," * _N),
    # the past-verdict lookbehinds tried at every step after an act word
    ("_STANDALONE_RE", ",dca" * (_N // 4), ",dxa" * (_N // 4)),
    ("_STANDALONE_RE", ("is dca " * _N)[:_N], ("is dxa " * _N)[:_N]),
)


@pytest.mark.parametrize("name,attack,twin", _PATTERN_TWINS, ids=lambda v: v[:12] if isinstance(v, str) else "")
def test_each_slow_input_costs_what_its_twin_does(name, attack, twin):
    rx = getattr(ci, name)
    assert len(attack) <= _N and len(twin) <= _N
    assert _cheap_against(lambda: list(rx.finditer(attack)), lambda: list(rx.finditer(twin)), 2.0), name


def test_after_definitions_masks_only_a_head():
    """`_after_definitions` reads each clause's opener in a 160-character head: masking the whole rest
    once per clause made four definitions and 4,000 characters cost four whole masks (2026-12-22)."""
    for body in ("the company makes chips " * 200, "." * _N, "insider buying " * 300):
        text = ("explain. " * 4 + body)[:_N]
        assert _cheap_against(lambda: ci._after_definitions(text), lambda: ci._mask(text), 1.0), body[:12]


def test_the_gate_costs_about_what_a_plain_message_costs():
    """`is_trade_intent` on each slow input, against its twin (that draft: 2.5 to 11 times). Uncached: the
    cache would time a dictionary lookup."""
    gate = ci.is_trade_intent.__wrapped__
    d4, x4 = "explain. " * 4, "xplain. " * 4 + "...."
    prose = "the company makes chips " * 200
    pairs = (
        (_pad("Is $150 a good price to buy", " "), _pad("Is $150 a good price to xyz", " ")),
        (_pad(d4 + "good price to buy", "\r\n"), _pad(x4 + "good price to xyz", "\r\n")),
        ("." * _N, "," * _N), ("?" * _N, "," * _N),
        ((d4 + prose)[:_N], (x4 + prose)[:_N]), (_pad(d4, ".", "x"), _pad(x4, ".", "x")),
        (",dca" * (_N // 4), ",dxa" * (_N // 4)), ((d4 + ",dca" * _N)[:_N], (x4 + ",dxa" * _N)[:_N]),
        ((("is is dip a sell off risk " + "or " * 20 + "buy ") * 60)[:_N],
         (("is is dip a xell off risk " + "or " * 20 + "xuy ") * 60)[:_N]),
        # a pure fact's tail is read token by token (2026-12-22): every "than" and closed period of a long one,
        # against a twin with nothing to find (a hidden fact leaves the gate a full scan, as a plain message does)
        (_pad("Was NVDA a better buy", " than AMD in 2020"), _pad("Wax NVDA a bexter bux", " thax AMD xn 2020")),
        (_pad("So, was NVDA a better buy than AMD", " last year"), _pad("So, wax NVDA a bexter bux thax AMD", " laxt yeax")),
        (_pad("Can I see which funds own", " NVDA"), _pad("Can I sxe which funds xwn", " NVDA")),
        # production's "buy back in" is read a second time when the first reading finds nothing (2026-12-23), and
        # a spaced dash starts a clause
        (_pad("Funds buy back in", " later"), _pad("Funds bux back xn", " later")),
        (_pad("Explain buybacks. Funds buy back in", " later"), _pad("Explain buybacks. Funds bux back xn", " later")),
        ((" - " * _N)[:_N], (" + " * _N)[:_N]), ((" -- x" * _N)[:_N], (" ++ x" * _N)[:_N]),
        # a decision left to the turn before, read to the end of the question (the owner's call of 2026-12-23)
        (_pad("Is it worth it", " "), _pad("Is it worxh it", " ")), (("worth it " * _N)[:_N], ("worxh it " * _N)[:_N]),
        (("too late for x " * _N)[:_N], ("tox late for x " * _N)[:_N]),
        # the follow-ups of b5e062e0 (2026-12-23): a company late to a party, the act said another way, and a turn
        # with quote marks, read a second time without them
        (("Is Apple too late to the AI party " * _N)[:_N], ("Is Apple tox late to the AI party " * _N)[:_N]),
        (("good time to grab " * _N)[:_N], ("good time to xrab " * _N)[:_N]),
        (_pad('Is NVDA "worth it', " x"), _pad("Is NVDA worxh it", " x")),
        (('"' * _N), ("x" * _N)),
    )
    for attack, twin in pairs:
        assert len(attack) <= _N and len(twin) <= _N
        assert _cheap_against(lambda: gate(attack), lambda: gate(twin), 3.0, 0.002), \
            repr(attack[:24])
