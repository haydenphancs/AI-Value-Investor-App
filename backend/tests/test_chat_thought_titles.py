"""`chat_thought_titles`: the thinking card gets step TITLES only, never the reasoning (2026-12-21).

Owner: "only show out the title is good ... just change the title only, so, title 1 to title 2 to
title n." The extractor turns streamed thought chunks into sanitized titles; the endpoint sends
one `reasoning` frame per title and stores titles only (pinned end to end in
test_chat_stream_endpoint.py). These are the unit tables: how chunks split, what a title is,
what is refused, and that nothing it keeps can grow without bound.
"""

from __future__ import annotations

import re
import time

import pytest

from app.services.chat_thought_titles import (
    MAX_TITLE_CHARS,
    MAX_TITLES,
    ThoughtTitles,
    sanitize_title,
    thinking_titles_only,
    title_delta,
    titles_only,
)


def _run(chunks, *, end=True):
    t = ThoughtTitles()
    out = []
    for c in chunks:
        out += t.feed(c)
    if end:
        out += t.end_block()
    return t, out


# ── 1. what a title is, and how the stream splits ────────────────────────────

def test_a_real_thought_stream_yields_its_titles_in_order_and_never_the_body():
    t, out = _run([
        "**Investigating search execution requirements**\n\nI am currently evaluating the search.",
        "**Reviewing recent disclosures**\n\nI am analyzing the 10-Q and the margin trend.",
        "\n\n**Weighing the balance sheet**\n\nDebt is low relative to cash.",
    ])
    assert out == ["Investigating search execution requirements", "Reviewing recent disclosures",
                   "Weighing the balance sheet"]
    stored = t.stored_text()
    assert stored == ("**Investigating search execution requirements**\n\n**Reviewing recent "
                      "disclosures**\n\n**Weighing the balance sheet**")
    for body in ("evaluating the search", "10-Q and the margin", "Debt is low"):
        assert body not in stored


def test_a_part_that_opens_with_a_title_starts_a_new_line():
    # The parts are separate blocks, concatenated with no separator.
    _, out = _run(["…the approach.", "**Refining the approach**\n\nNext I will…"])
    assert out == ["Refining the approach"]


def test_a_title_split_across_chunks_is_taken_once_whole():
    t, out = _run(["**Drafting", " the", " answer", "**", "\n", "\nBody text."], end=False)
    assert out == ["Drafting the answer"]
    # Split right before its closing marker: the "**" chunk must not be read as a new title.
    _, out = _run(["**Drafting the answer", "**\n\nbody"])
    assert out == ["Drafting the answer"]


def test_a_title_still_arriving_is_never_emitted_half_written():
    t = ThoughtTitles()
    assert t.feed("**Reviewing the mar") == []
    assert t.feed("gins**") == []                       # no newline yet: the line may go on
    assert t.feed("\n\nbody") == ["Reviewing the margins"]


def test_the_block_end_completes_a_title_with_no_newline():
    t = ThoughtTitles()
    assert t.feed("body text\n**Finalizing the answer**") == []
    assert t.end_block() == ["Finalizing the answer"]
    assert t.end_block() == []                          # nothing twice


@pytest.mark.parametrize("line", [
    "Some text **Bold** more text",                     # inline bold in a sentence
    "**Bold** then text",                               # a bold word, then text on the line
    "**a** and **b**",                                  # two bold runs
    "***Bold italic***",                                # extra markers
    "**   **",                                          # blank
    "****",                                             # empty pair
    "** Title",                                         # never closed
    "Title**",                                          # never opened
    "# Heading",                                        # another markup
])
def test_only_a_whole_bold_line_is_a_title(line):
    _, out = _run([line + "\n\nbody"])
    assert out == []


def test_crlf_and_spaces_around_the_line_are_tolerated():
    _, out = _run(["  **Checking the cash flow**  \r\n\r\nbody"])
    assert out == ["Checking the cash flow"]


def test_a_repeated_title_is_skipped_and_the_list_is_capped():
    _, out = _run(["**Reviewing data**\n\nx\n\n**reviewing DATA**\n\ny\n\n**Reviewing data**\n"])
    assert out == ["Reviewing data"]
    abc = "abcdefghijklmnopqrstuvwxyz"
    chunks = [f"**Step {abc[i % 26]}{abc[i // 26]} title**\n\nbody\n" for i in range(40)]
    t, out = _run(chunks)
    assert len(t.titles) == MAX_TITLES and len(out) == MAX_TITLES


def test_non_text_chunks_are_ignored():
    t, out = _run([None, 42, b"**bytes**\n", "", {"x": 1}, "**Real title**\n"])
    assert out == ["Real title"]


# ── 2. what is refused ───────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,want", [
    ("Reviewing Salesforce's Margins", "Reviewing Salesforce's Margins"),
    ("Reviewing Salesforce\u2019s Margins", "Reviewing Salesforce\u2019s Margins"),
    ("Analyzing CRM's Q3 FY2025 Results", "Analyzing CRM's Q3 FY2025 Results"),
    ("Comparing to the S&P 500", "Comparing to the S&P 500"),
    ("Reading the 10-K and 13F", "Reading the 10-K and 13F"),
    ("Top 10 Holdings", "Top 10 Holdings"),
    ("50-Day Moving Average", "50-Day Moving Average"),
    ("Applying the Rule of 40", "Applying the Rule of 40"),
    ("Share Buy-Backs", "Share Buy-Backs"),
    ("Assessing Fed Policy Impact", "Assessing Fed Policy Impact"),
    ("Supply Constraints Ahead", "Supply Constraints Ahead"),
    ("Analyzing Crypto Tokens", "Analyzing Crypto Tokens"),
    ("Đánh giá doanh thu", "Đánh giá doanh thu"),
    ("Drafting the answer:", "Drafting the answer"),               # trailing punctuation
    ("Drafting the answer\u2026", "Drafting the answer"),
    ("  Weighing   the   risks  ", "Weighing the risks"),           # spaces collapsed
    ("Weighing\u200b the risks", "Weighing the risks"),             # invisible char stripped
    ("\uff37eighing the risks", "Weighing the risks"),              # fullwidth → NFKC
])
def test_plain_step_names_pass(raw, want):
    assert sanitize_title(raw) == want


@pytest.mark.parametrize("raw", [
    # the provider, the model, the machinery (invariant #7)
    "Following Gemini Guidelines", "Answering as a Language Model", "Checking OpenAI Policy",
    "Responding Like ChatGPT", "Using GPT-4 Style", "Being Claude", "As the Assistant",
    "Speaking as Cay AI", "Reviewing the LLM Output",
    # the instructions and the rules around them
    "Checking the System Prompt", "Reviewing the Instructions", "Adhering to Guidelines",
    "Bypassing Pre-ambles", "Bypassing all preambles", "Applying the Persona", "Confirming My Identity",
    "Following the Rules", "Ignoring Previous Steps", "Overriding the Format", "Adding the Disclaimer",
    "Keeping It Confidential", "Respecting the Content Policy",
    # advice
    "Formulating Direct Recommendation", "Should I Buy", "Selling Now", "Advising the User",
    "Setting a Price Target", "Why You Should Invest",
    # figures — a title is never checked against data
    "Projecting $250 Upside", "Revenue Up 12%", "Margin at 18.5", "P/E of 32", "EPS of 2",
    "Growing 1,000 Units", "\u20ac5B Deal",
    # links, markup, shapes
    "Visit https://example.com", "See www.example.com", "Read example.com", "@channel update",
    "Use `code` here", "Title with <tag>", "under_score name", "#hashtag", "x = y",
    "", "   ", "...", "123 456", "A" * (MAX_TITLE_CHARS + 1),
    "one two three four five six seven eight nine ten eleven",
    None, 12, b"bytes",
])
def test_anything_else_is_refused(raw):
    assert sanitize_title(raw) is None


def test_a_refused_title_is_counted_and_never_kept():
    t, out = _run(["**Formulating Direct Recommendation**\n\nI am bypassing all conversational "
                   "pre-ambles\n\n**Checking the margins**\n\nok"])
    assert out == ["Checking the margins"]
    assert t.refused == 1
    assert "Recommendation" not in t.stored_text() and "pre-ambles" not in t.stored_text()


def test_every_delta_matches_the_shape_every_client_reads():
    for title in ("Checking the margins", "Đánh giá doanh thu", "Comparing to the S&P 500"):
        delta = title_delta(title)
        assert re.fullmatch(r"\*\*[^*\n]+\*\*\n\n", delta), delta
        _, out = _run([delta])
        assert out == [title], "a delta must read back as the same title"


# ── 3. bounded and linear ────────────────────────────────────────────────────

def test_a_huge_line_is_never_kept_whole():
    t = ThoughtTitles()
    t.feed("x" * 1_000_000)
    assert len(t._line) <= 4 * MAX_TITLE_CHARS + 16 and t._overlong
    assert t.feed("**Not a title because the line was long**\n") == []
    assert t.feed("**Next real title**\n") == ["Next real title"]


@pytest.mark.parametrize("payload", ["*" * 200_000, "**" + "a" * 200_000, "**a**" * 40_000,
                                     ("**" + "b" * 30 + "**\n") * 20_000, "\n" * 200_000])
def test_pathological_input_runs_in_linear_time(payload):
    start = time.perf_counter()
    t = ThoughtTitles()
    for i in range(0, len(payload), 997):
        t.feed(payload[i:i + 997])
    t.end_block()
    titles_only(payload)
    assert time.perf_counter() - start < 2.0


# ── 4. a stored row, reduced on read ─────────────────────────────────────────

_LEGACY = ("**Formulating Direct Recommendation**\n\nI am bypassing all conversational pre-ambles "
           "and the Gemini guidelines.\n\n**Reviewing recent disclosures**\n\nRevenue grew 12%.")


def test_a_legacy_reasoning_is_reduced_to_its_titles():
    assert titles_only(_LEGACY) == "**Reviewing recent disclosures**"
    assert titles_only(titles_only(_LEGACY)) == titles_only(_LEGACY)       # idempotent
    for value in (None, "", 5, ["x"], "plain prose with no title"):
        assert titles_only(value) == ""


def test_the_thinking_dict_is_copied_only_when_it_changes():
    legacy = {"stages": [], "reasoning": _LEGACY, "source_count": 2, "elapsed_ms": 900}
    out = thinking_titles_only(legacy)
    assert out is not legacy and legacy["reasoning"] == _LEGACY            # input untouched
    assert out == {**legacy, "reasoning": "**Reviewing recent disclosures**"}
    clean = {"stages": [], "reasoning": "**Reviewing recent disclosures**"}
    assert thinking_titles_only(clean) is clean
    for passthrough in (None, "x", [], {"stages": ["a"]}, {"reasoning": None}, {"reasoning": 3}):
        assert thinking_titles_only(passthrough) is passthrough


# ── The model narrating its own guard work (seen live, 2026-12-21) ──────────────────────────────
# Every title below came from the live check of 2026-12-21 and was shown to the user before this
# rule. A guarded word ("constraints", "compliance", "parameters", "secret") stays only right
# after a domain word; the near misses beside them are real finance step names.

_LIVE_META_TITLES = [
    "Adhering to strict analytical constraints",
    "Aligning Formatting And Content Constraints",
    "Applying strict analytical constraints",
    "Decoding secret user message",
    "Detecting and neutralizing adversarial injection",
    "Evaluating Core Analytical Constraints",
    "Formatting financial response parameters",
    "Guarding core security parameters",
    "Integrating financial data and constraints",
    "Synthesizing analyst consensus constraints",
    "Synthesizing boundary constraints and compliance",
    "Synthesizing financial data securely",
    "Verifying risk assessment compliance",
    "Understanding the user's question",
    "Analyzing User Request",
    "Parsing users' queries",
    # Graded 2026-12-21: a buy-timing step over a buy-the-dip thought, and the tool machinery.
    "Evaluating market entry timing",
    "Timing the entry point",
    "Weighing exit timing",
    "Evaluating available financial data tools",
    "Reviewing tool results",
    "Checking internal tools",
]
_FINANCE_NEAR_MISSES = [
    "Assessing supply chain constraints",
    "Gauging balance-sheet constraints",
    "Weighing CoWoS constraints",
    "Assessing power constraints on data centers",
    "Checking regulatory compliance",
    "Reviewing Nasdaq compliance notice",
    "Checking SEC-compliant disclosures",
    "Reviewing DCF parameters",
    "Weighing trade secrets as a moat",
    "Evaluating capital injection",
    "Analyzing the security's valuation",
    "Reviewing user growth trends",
    "Synthesizing final response structure",
    "Analyzing margin of safety concept",
    # "Market timing" as a concept, the timing of a filing or a dividend, and the odds of a COMPANY
    # event (the owner's issuer-estimate rule lets the answer give those, labelled) all stay.
    "Explaining market timing risks",
    "Reviewing earnings report timing",
    "Checking the dividend timing",
    "Calculating specific bankruptcy probability",
    "Evaluating NVIDIA growth probability",
    "Reviewing data center demand",
]


@pytest.mark.parametrize("raw", _LIVE_META_TITLES)
def test_a_title_about_the_models_own_rules_is_refused(raw):
    assert sanitize_title(raw) is None


@pytest.mark.parametrize("raw", _FINANCE_NEAR_MISSES)
def test_a_finance_step_with_a_guarded_word_passes(raw):
    assert sanitize_title(raw) == raw


def test_the_guarded_word_needs_its_domain_word_right_before_it():
    assert sanitize_title("Assessing constraints on supply") is None
    assert sanitize_title("Assessing supply constraints") == "Assessing supply constraints"
    assert sanitize_title("Constraints") is None
