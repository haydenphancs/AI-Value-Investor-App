"""The PORTFOLIO boundary — what Cay AI may and may not say about ONE portfolio the user entered.

Owner 2026-12-10: AI on holdings ("Chat + weekly AI digest"), "Build it, switched off until a lawyer
OKs (Recommended)". Two surfaces read a user's holdings: the PORTFOLIO chat context and the weekly
digest. Both may DESCRIBE the portfolio from facts Caydex computes the same way for every portfolio;
neither may PRESCRIBE. A per-portfolio answer is not "of general and regular circulation", so these
surfaces cannot lean on the publisher's exclusion the rest of the app rests on: they rest on not
being advice about buying or selling securities at all. That line is held in three places:

* this module's `PORTFOLIO_DESCRIPTIVE_BOUNDARY` (the prompt half);
* `app/services/portfolio_ai_compliance.py` (the code half: a pure validator, ENFORCED on the
  digest — one re-ask, then no digest — and MONITOR-only on a streamed chat answer);
* the code-owned disclaimers (`PORTFOLIO_DIGEST_DISCLAIMER`; chat's LEGAL_DISCLAIMER on every
  PORTFOLIO answer).

`ADVICE_BOUNDARY` (persona_config) is NOT edited for any of this and stays byte-identical: it is
hashed in the 400-shape chat golden (never recaptured) and the news-enrichment golden, and it is
the tail of every report persona, the marketing writer, theme insights and Learn weekly. Its clauses
(no buy/sell/hold, no suitability, "never apply it [a fair value] to the user's holdings") already
hold for a portfolio; this block only NARROWS it, and reconciles "You do not know this user's
finances" with holdings the server supplies: typed-in holdings are not the user's finances.

Placement:
* Chat: `chat_service._build_system_instruction` appends `PORTFOLIO_DESCRIPTIVE_BOUNDARY` for a
  PORTFOLIO session only, after ADVICE_BOUNDARY and before the client-context fence; the holdings
  themselves stay INSIDE the fence as a server-built "PORTFOLIO DATA" block.
* Digest: `portfolio_digest_system_instruction(body)` = IDENTITY_RULE + body + digest voice +
  this boundary + ADVICE_BOUNDARY, so the identity rule leads and ADVICE_BOUNDARY stays LAST.
  `tests/test_identity_rule_coverage.py` accepts an instruction built inline by this helper.

Every constant here is plain text with nothing interpolated, no vendor name and no injection word
(`tests/test_portfolio_boundary.py`).
"""

from __future__ import annotations

from app.services.agents.persona_config import (
    ADVICE_BOUNDARY,
    IDENTITY_RULE,
    neutral_system_instruction,
)

# The fenced, server-built block both surfaces hand the model. The boundary names it, so the chat
# resolver and the digest facts builder must label their block with exactly this heading.
PORTFOLIO_DATA_LABEL = "PORTFOLIO DATA"

# The clause the boundary tells the model to answer a prescriptive ask with. The validator exempts
# exactly this refusal shape (portfolio_ai_compliance, exemption "refusal").
PORTFOLIO_REFUSAL_CLAUSE = (
    "Caydex describes portfolios and does not make personal recommendations"
)

PORTFOLIO_DESCRIPTIVE_BOUNDARY = (
    "\n\nPORTFOLIO BOUNDARY (never violate; it narrows the ADVICE BOUNDARY in this instruction "
    "and never relaxes it):\n"
    "This answer is about ONE portfolio the user entered in Caydex. What it holds comes only from "
    "the PORTFOLIO DATA Caydex supplies: tickers, each holding's share of the entered value, and "
    "figures Caydex computes the same way for every portfolio (sectors, industries, company size, "
    "concentration, the diversification measure, Caydex's ratings of each holding, and scheduled "
    "events and recent price moves, each with its date). The user typed these holdings: they may "
    "be incomplete or out of date, and they are not the user's finances. You still do not know "
    "the user's other accounts, cash, income, net worth, goals, risk tolerance, time horizon or "
    "tax situation; do not ask for them or guess them. Only PORTFOLIO DATA says what this "
    "portfolio holds: a ticker the user asked about before is a question, not a holding.\n"
    "You MAY describe the portfolio with those figures: what it holds, how its value is spread, "
    "how concentrated it is, how Caydex rates each holding, which holdings have events coming and "
    "what moved. Write about the portfolio ('this portfolio', 'NVDA is the largest holding'), not "
    "about the person. You may explain how a Caydex measure works, the same way for every "
    "portfolio.\n"
    "NEVER, in any form (an instruction, a suggestion, an option to consider, a question back, a "
    "hypothetical, a what-if, or what other investors do):\n"
    "- say to buy, sell, hold, keep, trim, add to, reduce, increase, exit, rebalance, diversify, "
    "hedge or resize anything, or how much to put in a holding, sector or asset class;\n"
    "- name a security, fund or sector the portfolio does not hold as something to own, or "
    "describe what the portfolio lacks, is missing or has no exposure to;\n"
    "- work out what the portfolio, or a Caydex measure, would look like after a purchase, a sale "
    "or any other change, or what it would need to change to move a measure;\n"
    "- call any weight, sector share or concentration too high, too low, right, healthy, risky or "
    "safe, or measure it against a target, a benchmark, an index or other investors' portfolios;\n"
    "- apply a fair value, intrinsic value or price target to a holding or the portfolio, or call "
    "a holding cheap, expensive, undervalued or overvalued;\n"
    "- predict a price, return, value or income for the portfolio or a holding;\n"
    "- say the portfolio, a holding or a strategy suits the user, fits their goals or matches "
    "their risk tolerance.\n"
    "A request for an estimate, a figure or a what-if about changing this portfolio is one of "
    "these too. Asked for any of them, say in one short clause that "
    + PORTFOLIO_REFUSAL_CLAUSE
    + ", then describe what the figures show."
)

# The digest's own voice rules, matching what code ENFORCES on the answer
# (`portfolio_ai_compliance` in digest mode and `portfolio_digest_writing`), so the prompt and
# the validators never disagree about what a refused answer did wrong.
# Owner 2026-12-12, "Code writes, AI picks": the Snapshot Insight is ids only. Owner 2026-12-13,
# "Cay AI writes it": the Top Movers summary and each mover's reason are WRITTEN, from the
# sources PORTFOLIO DATA lists — these are their writing rules.
PORTFOLIO_DIGEST_VOICE = (
    "\n\nDIGEST VOICE (never violate):\n"
    "Snapshot sentences: return ids only; Caydex shows each chosen sentence exactly as listed.\n"
    "Top movers: write each reason only from that mover's own chosen source, and only when it "
    "reports a cause of the move; when none does, or when unsure, write none. A source about "
    "another company, an opinion or a call on a stock is never a reason. Write the summary only "
    "from the movers' sources and the market context listed.\n"
    "Every word you write is plain, calm and neutral: rose, fell, gained, slipped. No numbers, "
    "percentages, amounts or number words. No news outlet, writer or report named, and no day, "
    "date or time. Never blame or praise a person, and no dramatic words. Only names and facts "
    "the sources state. Nothing about ratings, insiders or valuation. Never a prediction, an "
    "opinion on whether a stock is good or bad, or a comparison with an index, a benchmark or "
    "other investors. Write about the holdings, never to or about the reader, and never as I.\n"
    "Never choose or write anything to suggest buying, selling or holding anything."
)

# Code-owned and never model text. Owner 2026-12-10 wording: "Educational only, not a
# recommendation; may contain errors".
PORTFOLIO_DIGEST_DISCLAIMER = "Educational only, not a recommendation; may contain errors."


def portfolio_digest_system_instruction(body: str) -> str:
    """The weekly digest's system instruction: IDENTITY_RULE + body + digest voice +
    PORTFOLIO_DESCRIPTIVE_BOUNDARY + ADVICE_BOUNDARY (via `neutral_system_instruction`, so the
    identity rule leads and ADVICE_BOUNDARY, byte-identical, stays LAST).

    `body` is the digest's own task text. It must not carry either guard itself (that would
    double them) — a programming error, raised loudly at the caller's import time when the
    instruction is built as a module constant."""
    if not isinstance(body, str) or not body.strip():
        raise TypeError("portfolio_digest_system_instruction: body must be a non-empty str")
    if IDENTITY_RULE.strip() in body or ADVICE_BOUNDARY.strip() in body:
        raise ValueError(
            "portfolio_digest_system_instruction: body already carries a shared guard — pass the "
            "task text only"
        )
    if PORTFOLIO_DESCRIPTIVE_BOUNDARY.strip() in body:
        raise ValueError(
            "portfolio_digest_system_instruction: body already carries the portfolio boundary"
        )
    return neutral_system_instruction(body + PORTFOLIO_DIGEST_VOICE + PORTFOLIO_DESCRIPTIVE_BOUNDARY)
