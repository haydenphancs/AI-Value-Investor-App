"""Code's checks on the lines Cay AI WRITES in the weekly summary's Top Movers (pure, no I/O).

Owner 2026-12-13 ("Cay AI writes it", "Summary and rows"): each top mover's reason is one short
sentence Cay AI writes from that stock's own SOURCES (the Updates move card, or the week's news
articles: headline + snippet), and one summary of the week's moves sits above the rows. No
headline is shown word for word any more, so nothing a headline carries — a figure ("Intel Slides
5%"), a loaded word ("Blame Musk"), an outlet, a day — may reach the card through the model.

`check_reason` / `check_summary` return refusal CODES (never model text, so they are safe in a
log line and a re-ask); an empty list means the line may be shown. A refused line is never shown:
after one re-ask the row falls back to code's sector line or nothing, and the summary is dropped.

What is refused, in code:
  * shape — empty; too long; more than one sentence (two for the summary); a question or an
    exclamation; a line break;
  * advice and voice — `find_portfolio_advice(mode="digest")` (digits, %, number words, buy /
    sell / hold, suggestions, verdicts, forecasts, valuation, comparison with an index or other
    investors, "you", the model named, …) — every code except `move_cause` (a cause is the point
    of a reason now). A company the identity rule names (OpenAI, Google, …) passes ONLY when that
    line's own sources name it (live: "OpenAI revenue concerns" moved ORCL); "as an AI" and a
    model or company the sources do not name never do;
  * tone — blame and dramatic words (`_TONE_RE`): neutral verbs only (rose, fell, gained, slipped),
    except a word in a literal frame its own sources use or inside the mover's own name
    ("catastrophe losses", a jet "crash", "Rocket Lab": `_tone`); and a NAME made the cause
    (`_blames_a_name`: a PERSON harming the stock or setting off the selling — a title before the
    name or a surname the sources write after a first name, "SEC Chair Gensler" — any name
    "behind the drop", "because of Musk"); a place, storm or company before a harm or cause verb
    is no blame ("China hurt chip stocks", "Hurricane Milton hit insurance stocks");
  * calendar — a weekday, a month, "today" / "yesterday", a time of day (owner: no date or time);
  * outlet — a news outlet (a fixed list; a credit-only name such as "Dow Jones" as the one who
    reported; every offered article's own outlet unless the sources themselves name it, never as
    a credit) or "according to" (owner: no sources); the mover's own names are never an outlet;
  * topic — ratings, the Snapshot, insiders, valuation, upgrades / downgrades (Price and Insiders
    are never AI words: owner 2026-12-11/12);
  * forecast — a modal before a price move ("may keep falling", "could rebound"): never a
    prediction (the advice scan's forecast rules are about the portfolio, not a stock's path);
  * direction — a reason whose FIRST move word is the other way (a rise "explained" by a fall:
    the task has every reason start with the move, "Fell as …" / "Rose after …");
  * history — a reason resting on the company's long record ("Plug Power's decades of losses",
    live 2026-12-13): the task wants something that happened in or just before that week, and
    a long record is a writer's view, not the week's cause ("for the first time in decades" passes);
  * portfolio_total — the whole portfolio's move, effect or state ("The portfolio fell as …",
    "finished in the red", "a down week overall"): the model is never
    given the portfolio's total change, and five falling movers do not make a falling portfolio
    (live 2026-12-13);
  * price_action — the move restated as its own cause: a price level or milestone crossed, an
    intraday swing, a chart signal (support / resistance, a moving average, overbought /
    oversold, a breakout), a year's run ("remains up sharply this year"), a new or record high or
    low unless its clause names another subject (`_price_action`: "gold prices hit a record
    high" passes). Live 2026-12-13: "Fell as intraday losses crossed below the milestone
    level." (the source's price figure, laundered into words);
  * ungrounded — a name, acronym or number no source states, or too few of its content words in
    the sources (`news_insight_service.ungrounded_flags`, the Updates card's own grounding check);
    a sector group, the broad market or Bitcoin with no figure in the week's context that the
    sources do not name either;
  * event — an EVENT no source reports (a resignation, a probe, a lawsuit, a recall, a lost
    customer, a deal, raised guidance, …: `_EVENT_FAMILIES`). The grounding check above counts
    words, so one invented clause can pass it ("… and the chief executive resigned"); an event
    word must find its own family in the sources;
  * relative — a comparison with the market, peers or the other holdings ("outpaced",
    "lagged peers", "the worst performer");
  * figure — a figure in words that the advice scan does not read ("doubled", "tenfold");
  * group direction — a holding (by ticker, or by a name its sources use: `ALIAS_PREFIX`), sector
    group, the broad market or Bitcoin said to move the other way from its figure
    (`directions`, `_direction_problems`): a list of names shares the first move word after it
    in its clause, else the move word bound right before it ("… pulling down CRWV, INTC and
    CRM": all three must have fallen); a business verb is a move only with a stock as its
    object; a ticker that is a common word ("AI") only as a subject. A group under
    `SECTOR_CONTEXT_MIN_PCT` is flat: no move may be claimed for it, and a moving group may not
    be called flat. In the summary a group with no figure is always refused (`strict_groups`).

The rules are word lists and a grounding count: a line worded another way can still pass. They
narrow what the model may say; human review (the lawyer, OWNER_TASKS item 6) is still the gate.
Known limits: an event family's source words are loose on purpose (a strict list refused honest
lines), and the summary is checked against EVERY mover's sources at once, so an event one mover's
news reports passes for another mover in the summary; a move word is read by its position in the
clause, not by parsing, so an unusual sentence order can pair a name with the wrong move; a
holding's names are its company name and that name's first word (`holding_aliases`), so another
name for it (a brand, a nickname: "Google" for GOOGL) is checked by grounding alone; "upside" is refused in any sense (the shared
advice scan), "upside surprise" included.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.services.portfolio_ai_compliance import (
    IDENTITY,
    MODE_DIGEST,
    MOVE_CAUSE,
    find_portfolio_advice,
    normalize_for_scan,
)

REASON_MAX_CHARS = 160
# The Top Movers summary: owner 2026-12-13 ("we can have 2-3 sentences or even 4 if need"; it was
# one or two, at most 280). The task asks for two or three; one is still allowed (a week where only
# one thing happened), so a short honest summary is never refused for its length.
SUMMARY_MAX_CHARS = 500
SUMMARY_MAX_SENTENCES = 4
# Share of a written line's content words (4+ letters, not stop words) its sources must carry.
REASON_COVERAGE = 0.5
SUMMARY_COVERAGE = 0.4

# Refusal codes (families: the part before ":" picks the re-ask hint).
SHAPE_EMPTY = "shape:empty"
SHAPE_TOO_LONG = "shape:too_long"
SHAPE_SENTENCES = "shape:sentences"
SHAPE_PUNCTUATION = "shape:punctuation"
SHAPE_LINE_BREAK = "shape:line_break"
TONE = "tone"
CALENDAR = "calendar"
OUTLET = "outlet"
TOPIC = "topic"
FORECAST = "forecast"
DIRECTION = "direction"
PRICE_ACTION = "price_action"
PORTFOLIO_TOTAL = "portfolio_total"
HISTORY = "history"
UNGROUNDED = "ungrounded"
EVENT = "event"
RELATIVE = "relative"
FIGURE = "figure"
ADVICE_PREFIX = "advice:"
# Every code `check_reason` / `check_summary` returns outside the advice scan's "advice:<code>"
# (each has a re-ask hint: pinned by a test that reads this tuple).
CODES = (SHAPE_EMPTY, SHAPE_TOO_LONG, SHAPE_SENTENCES, SHAPE_PUNCTUATION, SHAPE_LINE_BREAK, TONE,
         CALENDAR, OUTLET, TOPIC, FORECAST, DIRECTION, PRICE_ACTION, PORTFOLIO_TOTAL, HISTORY,
         UNGROUNDED, EVENT, RELATIVE, FIGURE)
# A direction key for a group (`directions`): "group:<sector name>", "group:market",
# "group:crypto" — never a ticker.
GROUP_PREFIX = "group:"
GROUP_MARKET = GROUP_PREFIX + "market"
GROUP_CRYPTO = GROUP_PREFIX + "crypto"

REPAIR_HINTS = {
    "shape": "write one short plain sentence for a reason (at most four for the summary), with "
             "no question or exclamation mark",
    "advice:digits": "no numbers, percentages or currency",
    "advice:number_word": "no numbers written as words (two, half, percent)",
    "advice": "describe only what happened: no advice, opinion on a stock, forecast, valuation, "
              "comparison with an index or other investors, and never 'you' or 'I'",
    TONE: "use neutral words (rose, fell, gained, slipped); never blame anyone or call anyone "
          "responsible, and no dramatic words",
    CALENDAR: "no days, dates or times of day",
    OUTLET: "never name a news outlet or say 'according to'",
    TOPIC: "never mention ratings, analysts' calls or price targets, the Snapshot, insiders or "
           "executives buying or selling shares, valuation or words such as cheap or lofty",
    FORECAST: "never say what a stock or the market may, could or will do next, and never "
              "reassure or call a move an opportunity",
    DIRECTION: "every holding, sector group and market named must move the way its figure did",
    EVENT: "state only events that mover's own sources report, never one they do not",
    RELATIVE: "never compare a stock with the market, its peers or the other holdings",
    FIGURE: "no numbers or multiples, in digits or in words (doubled, tenfold)",
    HISTORY: "give something that happened in or just before that week, never the company's "
             "long record (years or decades of results)",
    PORTFOLIO_TOTAL: "never say how the whole portfolio or account moved; describe the movers, "
                     "their sector groups or the broad market",
    PRICE_ACTION: "give the news that caused the move, never the price action itself (a price "
                  "level or milestone, an intraday swing or a chart signal)",
    UNGROUNDED: "use only names, facts and words from that mover's own sources (the summary: "
                "from the sources and the context, and only the sector groups and market the "
                "context gives)",
}

_TONE_RE = re.compile(
    r"\b(?:blam(?:e|es|ed|ing)|fault(?:s|ed)?|slam(?:s|med|ming)?|crush(?:es|ed|ing)?|"
    r"tank(?:s|ed|ing)?|crater(?:s|ed|ing)?|bloodbath|carnage|meltdowns?|panic(?:s|ked|ky)?|"
    r"nosediv(?:e|es|ed|ing)|skyrocket(?:s|ed|ing)?|explod(?:e|es|ed|ing)|moonshots?|"
    r"to\s+the\s+moon|disasters?|disastrous|catastroph\w*|massacre\w*|plummet\w*|plung\w*|"
    r"soar\w*|crash\w*|implod\w*|free[\s-]?fall\w*|obliterat\w*|annihilat\w*|destroy\w*|"
    r"rocket(?:s|ed|ing)?|shock(?:s|ed|ing)?|stun(?:s|ned|ning)?|brutal\w*|savage\w*|"
    r"slaughter\w*|wip(?:e|es|ing)\s+out|wiped|"
    # Live 2026-12-13: "… jitters hammered chip stocks", "… providers … struck gold".
    r"hammer(?:s|ed|ing)|pummel\w*|batter(?:s|ed|ing)|clobber\w*|maul(?:s|ed|ing)?|"
    r"rout(?:s|ed|ing)?|bleed(?:s|ing)?|bled|torpedo\w*|gut(?:s|ted|ting)|"
    r"(?:strike|strikes|struck|striking)\s+gold|jackpot|through\s+the\s+roof|red[\s-]hot|"
    r"on\s+fire|sky[\s-]high|frenz\w*|mania|euphori\w*|bonanza|"
    # 2026-12-13 review: blame in other words, and more violent verbs.
    r"culprits?|scapegoat\w*|responsib\w*|torch(?:es|ed|ing)?|decimat\w*|"
    r"took\s+a\s+(?:beating|bath)|(?<!anti-)dump(?:s|ed|ing)?|fled|"
    r"flee(?:s|ing)?|spook\w*|dealt\s+(?:\w+\s+){0,2}blows?|(?:a|another)\s+(?:\w+\s+)?blow\s+to|"
    r"pound(?:ed|ing)|drubb\w*|punish\w*|upend\w*|wreak\w*|havoc)\b",
    re.IGNORECASE,
)
# Round 3 (OB15): a tone word in a LITERAL frame is no drama — insurers' "catastrophe losses", a
# vehicle "crash", a fire that "destroyed" a plant, "bleeding" in a drug trial, an army's
# "tanks". It passes only when the line's own sources use the same word (`_tone`); the price
# frame ("shares crashed", "the crash in its shares", "the stock tanked") stays tone.
_LITERAL_TONE_RE = re.compile(
    r"\bcatastrophe\s+(?:losses|claims|bonds?|reinsurance|insurance|events?|exposure)\b"
    r"|\b(?:a|an|the|one|plane|jet|aircraft|car|train|helicopter|vehicle|fatal|deadly|drone)\s+"
    r"crash(?:es)?\b(?!\s+(?:in|of)\s+(?:its\s+|the\s+|their\s+)?(?:shares|stocks?|price|market))"
    r"|\b(?:fire|flood|storm|hurricane|tornado|earthquake|blast|explosion)\s+(?:that\s+)?"
    r"destroy(?:ed|s)\b"
    r"|\b(?:reduced|less|lower|major|severe|serious)\s+bleeding\b"
    r"|\bbleeding\s+(?:risks?|events?|rates?|side\s+effects?|in\s+patients)\b"
    r"|\b(?:its|their|of|more|battle|army|storage|fuel|oil|water|gas)\s+tanks?\b",
    re.IGNORECASE)
# A NAME as the one who did the harm. Case-sensitive (a name). Round 2 of the 2026-12-13
# review: the harm must land on the STOCK ("as Musk sank the shares", "Musk hurt AI cloud
# stocks"), never on sales, orders or homes ("as weaker demand in China hurt sales", "after
# Hurricane Milton damaged homes" are honest causes), and a name after "in" / "at" / "of" is a
# place or a customer, never the subject. A PERSON set off the selling ("as Musk triggered
# worries …") or stands behind the drop. `_blames_a_name` applies the position checks. Round 3:
# a name is one or two capitalised words; a title or acronym before it ("SEC Chair Gensler",
# "CEO Smith") is read by `_PERSON_TITLE_RE` from the text before the name, never as part of it
# (a three-word name read as "no person" let "as SEC Chair Gensler hurt the shares" pass).
_NAME = (r"(?P<name>[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)")
_STOCK_OBJECT = (r"(?:the\s+|its\s+|their\s+)?(?:[\w-]+\s+){0,3}?(?:shares|stocks?|equities|"
                 r"it|them|investors|the\s+(?:company|group|sector|market))\b(?!['’])")
# Round 3: "Musk's xAI deal sank the shares" — the person's thing harms the stock.
_BLAME_HARM_RE = re.compile(
    _NAME + r"(?:['’]s\s+(?:[\w-]+\s+){1,2}?)?\s*(?<=\s)(?:hurt|sank|sunk|upended|punished|damaged|"
    r"undercut|derailed|knocked|dragged\s+down|weighed\s+on|hit|hammered|sent|"
    r"took\s+aim\s+at|went\s+after)\s+" + _STOCK_OBJECT)
_BLAME_CAUSE_RE = re.compile(
    _NAME + r"\s+(?:triggered|sparked|set\s+off|caused|fuell?ed|spurred|prompted|drove|started|"
    r"ignited)\s+(?:a\s+|the\s+|new\s+|fresh\s+|more\s+)?(?:[\w-]+\s+){0,2}?(?:worries|fears|"
    r"concerns|jitters|selling|sell-?offs?|drop|decline|slide|fall|retreat|rout|"
    r"losses)\b")
_BLAME_BEHIND_RE = re.compile(
    _NAME + r"\s+(?:was\s+|were\s+|is\s+)?behind\s+the\s+(?:drop|decline|slide|fall|sell-?off|"
    r"losses|move|retreat|rout)\b")
# A bare name standing as the cause ("because of Musk.", "… because of Musk after xAI …").
_BLAME_BECAUSE_RE = re.compile(
    r"\b(?:because\s+of|thanks\s+to|due\s+to|blamed\s+on|on\s+account\s+of)\s+"
    r"(?:[A-Z][a-z]+\s+){0,2}[A-Z][a-z]+(?![\w'’])"
    r"(?=\s*(?:[.,;]|$)|\s+(?:after|as|while|when|amid|following|who)\b)"
    # Round 3: "Fell on Musk." — a bare name after "on" that ends the clause.
    r"|\b(?i:rose|fell|gained|slipped|dropped|declined|climbed|slid|eased|rallied|edged\s+\w+)\s+"
    r"on\s+(?:[A-Z][a-z]+\s+){0,1}[A-Z][a-z]+(?![\w'’])(?=\s*(?:[.;]|$))")
# Before a name, these make it a place, a customer or an object, never the one who acted.
_NOT_A_SUBJECT_RE = re.compile(
    r"\b(?:in|at|of|on|from|across|over|for|to|with|by|into|about|among|near|around|via|than|"
    r"like|against)\s*$", re.IGNORECASE)
# Capitalised words that open a sentence as a plain noun, never a name ("Tariffs hurt …").
_COMMON_SUBJECTS = frozenset(
    "worries concerns fears tariffs investors traders analysts regulators rates demand sales "
    "orders weakness losses rivals competition inflation shares stocks chipmakers costs prices "
    "margins results earnings guidance spending layoffs supply shortages delays lawsuits news "
    "reports data comments remarks policy rules restrictions sanctions cuts hikes selling "
    "profits revenue growth slowdown doubts questions uncertainty volatility pressure strikes "
    "storms weather outages recalls jitters".split())
# Words that make the name after them a person ("CEO Musk", "Chair Jerome Powell").
_PERSON_TITLE_RE = re.compile(
    r"(?:\b(?:ceo|cfo|coo|cto|chief\s+\w+(?:\s+officer)?|founder|chair(?:man|woman)?|"
    r"president|billionaire|boss|senator|governor|secretary|minister)\s*$)", re.IGNORECASE)
_PERSON_TITLES = frozenset({"CEO", "CFO", "COO", "CTO", "Chair", "Chairman", "Chairwoman", "Chief",
                            "President", "Founder", "Billionaire", "Senator", "Governor",
                            "Secretary", "Minister", "Boss"})


# Capitalised words that never open a person's name: function and role words of a Title Case
# headline ("… Falls As Oracle Sparks …", "Rival Broadcom"), storms, places and institutions
# (round 3 of the 2026-12-13 review: each made a company or the Fed "a person").
_NOT_GIVEN_NAMES = frozenset(
    "a an and as at after before but by for from if in into of on or over the to up with "
    "amid while when why how what this that these those its their his her our your new big top "
    "rival rivals peer peers chipmaker chipmakers stock stocks shares market wall street "
    "hurricane storm tropical typhoon cyclone wildfire federal supreme central national united "
    "european chinese american british japanese u.s us uk eu north south east west general "
    "first global international digital super meta advanced applied".split())
# Words that make a two-word name an institution or a company ("Federal Reserve", "Meta
# Platforms", "Berkshire Hathaway"), never a person.
_INSTITUTION_WORDS = frozenset(
    "reserve bank banks court commission department agency congress senate house treasury "
    "administration government ministry council fund funds platforms micro networks systems "
    "technologies technology holdings brands motors group partners capital management "
    "investments advisors securities trust financial ventures associates research labs pharma "
    "therapeutics biosciences energy resources industries airlines communications "
    "semiconductor semiconductors devices computer computers electric software solutions "
    "services corporation corp inc company hathaway".split())


def _is_person(name: str, before: str, sources: str) -> bool:
    """Whether `name` (from `_NAME`) is a person: a title before or in it, or a surname the
    sources write after a first name in running text ("after Elon Musk's xAI …"). A word of
    `_NOT_GIVEN_NAMES` is never a first name, a name holding a word of `_INSTITUTION_WORDS` is
    never a person, and a source that uses the pair as a company (its shares, "Inc", "said it")
    or in Title Case (a headline) shows no person."""
    words = name.split()
    if _PERSON_TITLE_RE.search(before) or words[0] in _PERSON_TITLES:
        return True
    if any(w.lower() in _INSTITUTION_WORDS for w in words):
        return False
    last = words[-1]
    for m in re.finditer(r"(?<![\w&.-])([A-Z][a-z]+)\s+" + re.escape(last) + r"\b", sources):
        given = m.group(1)
        if given.lower() in _NOT_GIVEN_NAMES or given.lower() in _INSTITUTION_WORDS:
            continue
        rest = sources[m.end():m.end() + 30]
        if re.match(r"\s+[A-Z][a-z]", rest) or re.match(
                r"(?:['’]s)?\s+(?:shares|stock|inc|corp|co\b|ltd|said\s+it|reported)", rest,
                re.IGNORECASE):
            continue
        return True
    return False


def _blames_a_name(text: str, sources: str) -> bool:
    """TONE by a name: a person harms the stock (round 3: a storm, a place or a company harming
    it is a cause, never blame), sets off the selling, a name stands behind the drop, or a bare
    name is the cause (`_BLAME_*_RE`). A name after "in" / "at" / "of" … is no
    subject, a ticker alone is never a name (`_NAME` ends on a capitalised word), and a
    capitalised word opening a sentence that the
    sources use in lower case (or `_COMMON_SUBJECTS`) is a plain noun."""
    if _BLAME_BECAUSE_RE.search(text):
        return True
    for rx, person_only in ((_BLAME_HARM_RE, True), (_BLAME_CAUSE_RE, True),
                            (_BLAME_BEHIND_RE, False)):
        for m in rx.finditer(text):
            name, before = m.group("name"), text[:m.start("name")]
            # A title before the name is part of it for the place check ("in CEO Smith's …").
            lead = _PERSON_TITLE_RE.sub("", before)
            # "… with Musk behind the drop": "with" opens that form, it is no place.
            if (_NOT_A_SUBJECT_RE.search(lead)
                    and not (rx is _BLAME_BEHIND_RE and re.search(r"\bwith\s*$", before, re.I))):
                continue
            first = name.split()[0]
            if (not before.strip() or re.search(r"[.;:]\s*$", before)) and len(name.split()) == 1 and (
                    first.lower() in _COMMON_SUBJECTS
                    or re.search(r"(?<![A-Za-z])" + re.escape(first.lower()) + r"(?![a-z])", sources)):
                continue
            if person_only and not _is_person(name, before, sources):
                continue
            return True
    return False


_HISTORY_RE = re.compile(
    r"\b(?:(?:decades|years)\s+of|(?:long|checkered|troubled|poor|spotty)\s+(?:history|record|"
    r"track\s+record)|history\s+of\s+(?:losses|losing|missing|misses|dilution|setbacks)|"
    r"track\s+record\s+of|(?:chronic|persistent|perennial)\s+(?:losses|money[\s-]losing)|"
    # Live 2026-12-13 ("continued to grapple with historical losses"), and its siblings.
    r"historic(?:al)?\s+(?:losses|money[\s-]losing|struggles|unprofitability|cash\s+burn|"
    r"dilution|setbacks|underperformance|troubles|problems|weakness)|"
    r"(?:years?|decades?)[\s-](?:long|old)\s+(?:\w+\s+)?(?:losses|struggles|decline|slump|"
    r"troubles)|multi[\s-]?year\s+(?:losses|struggles|decline|slump)|"
    r"long[\s-]?(?:standing|running|time)\s+(?:\w+\s+)?(?:losses|struggles|troubles|problems|"
    r"concerns|weakness|decline)|legacy\s+of|string\s+of\s+(?:\w+\s+)?(?:losses|setbacks|misses|"
    r"failures)|never\s+(?:\w+\s+)?(?:turned|made|posted|been|earned|reported)\s+(?:a\s+)?"
    r"(?:\w+\s+)?(?:profit|profitable)|since\s+(?:its\s+)?(?:founding|inception|ipo|listing|"
    r"debut)|(?:past|prior)\s+(?:losses|struggles|troubles|setbacks|missteps))\b",
    re.IGNORECASE,
)
# The whole book as the subject of a move. "holdings such as CRWV" and "the portfolio's chip
# stocks fell" stay allowed: only the portfolio / account itself moving is refused.
_PORTFOLIO_TOTAL_RE = re.compile(
    # "Chip stocks IN the portfolio fell": the book is not the subject there.
    r"(?<!\bin\s)(?<!\bof\s)(?<!\bacross\s)(?<!\bwithin\s)(?<!\bfrom\s)(?<!\bthroughout\s)"
    r"\b(?:the|this|your|my|our|whole|entire|overall)\s+"
    r"(?:portfolio|account|book)\s+(?:as\s+a\s+whole\s+|overall\s+|also\s+|"
    r"itself\s+|was\s+|ended\s+|finished\s+|closed\s+)?(?:\w+ly\s+)?(?:rose|rise[sn]?|"
    r"rising|fell|fall(?:s|en|ing)?|gain(?:s|ed|ing)?|lost|los(?:es|ing)|slipped|slip(?:s|ping)?|"
    r"dropp?(?:ed|s|ing)?|declin(?:e|es|ed|ing)|climb(?:s|ed|ing)?|advanc(?:e|es|ed|ing)|"
    r"retreat(?:s|ed|ing)?|edged|(?:is|went|moved)\s+(?:up|down|higher|lower)|up|down|higher|lower|"
    # 2026-12-13 review: the other move verbs, and "ended the week lower".
    r"slid(?:e|es)?|sank|sinks?|sunk|dipp?(?:ed|s)?|tumbl(?:e|es|ed)|eas(?:ed|es)|"
    r"weaken(?:s|ed)?|soften(?:s|ed)?|strengthen(?:s|ed)?|recover(?:s|ed)?|rebound(?:s|ed)?|"
    r"rall(?:y|ies|ied)|jump(?:s|ed)?|surg(?:e|es|ed)|struggl(?:e|es|ed)|suffer(?:s|ed)?|"
    r"(?:ended|finished|closed)\s+the\s+week\s+(?:up|down|higher|lower)|"
    r"had\s+an?\s+\w+\s+week|took\s+a\s+hit)\b",
    re.IGNORECASE,
)
# The whole book as the OBJECT of a move, or its value / week named ("… dragging down the
# portfolio", "the portfolio's value fell", "a losing week for the portfolio"). "weighed on the
# portfolio's chip stocks" stays allowed (the book's holdings, not the book).
_PORTFOLIO_EFFECT_RE = re.compile(
    r"\b(?:drag\w*|weigh\w*|pull\w*|push\w*|lift\w*|boost\w*|hurt\w*|hit|cost|sent|sending|"
    r"help\w*|support\w*|pressur\w*)\s+(?:down\s+|up\s+|on\s+|lower\s+|higher\s+)?"
    r"(?:the|this|your|my|our)\s+(?:whole\s+|entire\s+|overall\s+)?(?:portfolio|account)\b"
    r"(?!['’]s)(?!\s+(?:of|in)\b)"
    r"|\b(?:portfolio|account)(?:['’]s)?\s+(?:overall\s+)?(?:value|balance|worth|"
    r"total|returns?|performance)\b"
    r"|\b(?:value|worth|balance|performance)\s+of\s+(?:the|this|your|my|our)\s+(?:portfolio|"
    r"account)\b"
    r"|\b(?:week|stretch|period|day)\s+for\s+(?:the|this|your|my|our)\s+(?:whole\s+|entire\s+|"
    r"overall\s+)?(?:portfolio|account)\b",
    re.IGNORECASE,
)
# The book "in the red" or a losing week overall (2026-12-13 review, round 2).
# Round 3: "chip stocks had a weak week overall" and "chip holdings in the portfolio ended in the
# red" are no book state; "It was a down week", "The week ended in the red", "Most holdings
# fell" and "the net effect" are.
_PORTFOLIO_STATE_RE = re.compile(
    r"(?<!\bin\s)(?<!\bof\s)(?<!\bacross\s)(?<!\bwithin\s)(?<!\bthroughout\s)"
    r"\b(?:the|this|your|my|our|whole|entire|overall)\s+(?:portfolio|account)\b(?!['’]s)[^.;]{0,30}?"
    r"\bin\s+the\s+(?:red|green)\b"
    r"|\bin\s+the\s+(?:red|green)\b[^.;]{0,15}?\b(?:for|across)\s+(?:the|this|your|my|our)\s+"
    r"(?:portfolio|account)\b"
    r"|(?:^|[.;]\s*|\b(?:overall|all\s+told|in\s+all|on\s+balance),?\s*)(?:it|this)\s+was\s+an?\s+"
    r"(?:\w+\s+)?(?:down|up|losing|winning|rough|strong|tough|good|bad|weak|red|green|negative|"
    r"positive|difficult|choppy|mixed)\s+week\b(?!\s+for\b)"
    r"|\bthe\s+week\s+(?:ended|finished|closed)\s+(?:in\s+the\s+(?:red|green)|lower|higher|down|"
    r"up|negative|positive)\b"
    r"|\b(?:most|all)\s+(?:of\s+(?:the|your)\s+)?holdings\s+(?:as\s+a\s+"
    r"whole\s+)?(?:\w+ly\s+)?(?:rose|fell|gained|dropped|declined|slipped|climbed|lost|moved|"
    r"ended|finished)\b|\bthe\s+holdings\s+as\s+a\s+whole\b|\bnet\s+effect\b"
    r"|\b(?:overall|total)\s+returns?\b",
    re.IGNORECASE,
)
_PRICE_ACTION_RE = re.compile(
    r"\b(?:intraday|intra-day|milestone|(?:support|resistance|key|technical|psychological)"
    r"\s+(?:level|line|mark|threshold|zone)s?|moving\s+averages?|overbought|oversold|"
    r"break(?:s|ing)?\s*out|breakouts?|death\s+cross|golden\s+cross|chart\s+patterns?|"
    r"technical\s+(?:selling|buying|signals?|indicators?|support|resistance)|"
    r"crossed\s+(?:below|above|under|over)|"
    # 2026-12-13 review: gains given back, streaks, the year's move (highs and lows:
    # `_HIGH_LOW_RE`). "pared its quarterly losses" is a company's result, not a price.
    r"(?:erased|erasing|wiped\s+out|wiping\s+out|gave\s+back|giving\s+back|pared|paring)\s+"
    r"(?!(?:\w+\s+){0,2}?(?:quarterly|annual|yearly|net|operating|full[\s-]year)\b)"
    r"(?:\w+\s+){0,3}?(?:gains|losses|rally|advance|decline|slide|run)|"
    r"(?:extended|added\s+to)\s+(?:its|their|the)\s+(?:\w+\s+)?(?:losses|gains|decline|slide|"
    r"rally|streak)|(?:losing|winning)\s+streak|in\s+a\s+row|consecutive\s+(?:days?|sessions?|"
    r"weeks?|gains|losses|declines)|round\s+(?:number|figure)|year[\s-]to[\s-]date|ytd|"
    # Round 3 of the 2026-12-13 review: "is / was up … this year" only with the stock as its
    # subject ("bookings were up this quarter" is a result), and "on the year" too.
    r"(?:still|now|remains?|stays?|stayed|(?:shares|stock|stocks|it|they)\s+(?:is|are|was|were))"
    r"\s+(?:\w+ly\s+)?(?:up|down|higher|lower)\s+(?:\w+\s+){0,2}?(?:this|for\s+the|so\s+far|"
    r"since|from|over|on)\s+(?:the\s+)?(?:year|month|quarter|start)|"
    r"still\s+(?:\w+ly\s+)?(?:up|down|higher|lower)(?=\s*(?:[.,;]|$))|"
    r"(?:(?:its|their|a|an)\s+(?!(?:net|operating|quarterly|annual|revenue|sales|profit|earnings|"
    r"subscriber|user|order|cost|credit|tax|impairment|capital)\b)(?:\w+\s+)?(?:gains?|rally|"
    r"run|advance|decline|rise|slide|slump|selloff)|the\s+(?:stock|shares)['’]s?\s+(?:\w+\s+)?(?:gains?|loss|losses|"
    r"rally|run|advance|decline|rise))\s+(?:\w+\s+)?(?:this|for\s+the|so\s+far\s+this|on\s+the)"
    r"\s+year|the\s+year['’]s\s+(?:gains|losses|rally|run|advance|decline)|"
    # The move as its own cause, and market mechanics ("as the shares dropped", "as buyers
    # stepped in"); a record-sized move ("its biggest weekly drop in a year").
    r"(?:as|after|while|when|with)\s+(?:the\s+|its\s+|their\s+)?(?:shares|stock)\s+(?:\w+ly\s+)?"
    r"(?:fell|dropped|declined|slipped|slid|sank|rose|climbed|gained|jumped|rallied|tumbled|"
    r"retreated|advanced|weakened|strengthened)|(?:buyers|sellers|bulls|bears)\s+"
    r"(?:stepped\s+in|took\s+(?:control|over)|returned|piled\s+in|rushed\s+in)|"
    r"momentum\s+(?:built|faded|stalled|shifted|turned|waned)(?!\s+in\s+(?:its|the|their)\b)|"
    r"(?:selling|buying)\s+pressure\s+(?:mounted|built|grew|eased|faded|intensified)|"
    r"(?:biggest|largest|worst|best|sharpest|steepest)\s+(?:weekly\s+|daily\s+|one[\s-]day\s+|"
    r"single[\s-]day\s+)?(?:drop|gain|decline|rise|fall|loss|selloff|rally|move)\s+(?:in|since)\b|"
    r"(?:fell|dropped|slipped|slid|sank|rose|climbed|"
    r"broke)\s+(?:below|above|under|through|past)\s+(?:(?:a|an|the)\s+)?(?:\w+\s+)?(?:number|"
    r"level|mark|line|threshold|figure))\b",
    re.IGNORECASE,
)
# A price high or low, a level's extreme, a bottom (2026-12-13 review). Refused unless the
# clause's subject before it is something other than the stock — a commodity, a rate, the
# company's sales or demand ("as gold prices hit a record high", "as memory demand bottomed
# out"): `_price_action`. "a new low-cost model" and "a new high-end phone" are no lows or highs.
# A high / low noun ends its phrase ("a record high on …"); "record high quarterly revenue" and
# "new high bandwidth memory" are adjectives (round 3 of the 2026-12-13 review).
_HL_END = (r"(?=\s*(?:[.,;]|$)|\s+(?:on|as|after|this|for|in|amid|before|while|of|since|last|"
           r"and|but|with|following|despite|earlier|again)\b)")
_HIGH_LOW_RE = re.compile(
    r"\b(?:(?:new|fresh)\s+(?:\w+\s+)?(?:lows?|highs?)" + _HL_END + r"|"
    r"(?:lowest|highest|weakest|strongest)\s+(?:since|level|close|point|price)|"
    r"(?:lowest|highest)\s+in\s+(?:months|weeks|years|decades|a\s+year|a\s+decade|over\s+a\s+year)|"
    r"(?:record|all[\s-]time|multi[\s-]?(?:year|month|week)|annual|yearly)\s+(?:highs?|lows?|"
    r"peaks?)" + _HL_END + r"|"
    r"(?:near|off|from|below|above)\s+(?:its|their|a|the)\s+(?:\w+\s+)?(?:peaks?|highs?|lows?|"
    r"record)" + _HL_END + r"|"
    r"bottom(?:ed|ing)\s+out)\b",
    re.IGNORECASE,
)
_OTHER_SUBJECT_RE = re.compile(
    r"\b(?:gold|silver|platinum|oil|crude|copper|gas|uranium|lithium|nickel|wheat|corn|"
    r"commodit\w*|prices?|yields?|rates?|dollar|euro|yen|demand|sales|orders|revenue|earnings|"
    r"profits?|margins?|deliveries|bookings|backlog|production|output|subscribers|users|traffic|"
    r"volumes?|spending|inflation|unemployment|index|indexes|indices|markets?|bitcoin|ether|"
    r"crypto\w*|treasur\w*|bonds?)\b", re.IGNORECASE)
_STOCK_SUBJECT_RE = re.compile(r"\b(?:shares|stock|stocks|it|its\s+price)\b", re.IGNORECASE)


def _price_action(text: str) -> bool:
    """PRICE_ACTION: the move restated as its cause (`_PRICE_ACTION_RE`), or a high / low / bottom
    (`_HIGH_LOW_RE`) whose clause names no other subject before it."""
    if _PRICE_ACTION_RE.search(text):
        return True
    for m in _HIGH_LOW_RE.finditer(text):
        lead = re.split(r"[;,]|\b(?:as|after|while|but|and|because|since|when)\b",
                        text[:m.start()])[-1]
        # "it said orders hit a record": "it" there is the company speaking, not the stock.
        lead = re.sub(r"\b(?:it|they)\s+(?:said|says|reported|announced|expects|told)\b", "", lead,
                      flags=re.IGNORECASE)
        if _OTHER_SUBJECT_RE.search(lead) and not _STOCK_SUBJECT_RE.search(lead):
            continue
        return True
    return False


# A weekday abbreviation ("Thu.") and the time of day (owner: no date or time).
_WEEKDAY_ABBR_RE = re.compile(r"\b(?:Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\.(?=\s|$|,)"
                              r"|\bon\s+(?:Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\b"
                              # "on Sun Pharma's …" is a company (round 3).
                              r"(?!['’]|\s+[A-Z])")
_TIME_OF_DAY_RE = re.compile(
    r"\b(?:overnight|after[\s-]hours|pre[\s-]?market|post[\s-]?market|extended\s+trading|"
    r"(?:early|late|afternoon|morning|evening)\s+trading|at\s+the\s+(?:open|"
    r"opening|close|bell)|(?:opening|closing)\s+bell|before\s+the\s+bell|midday|mid-day|"
    r"in\s+the\s+(?:morning|afternoon|evening)|at\s+(?:noon|midnight)|mid-?week|"
    r"(?:early|late)\s+in\s+the\s+(?:week|session|day)|(?:early|late)[\s-](?:week|session)|"
    # Round 3: "the weekend box office" is a figure's name, not a day; siblings of the bell.
    r"(?:over|during|on|this|last|next|the|a)\s+(?:the\s+)?weekend(?!\s+box\b)|into\s+the\s+close|"
    r"(?:final|last|first)\s+(?:hour|minutes?)|after\s+the\s+bell|"
    r"(?:earlier|later)\s+in\s+the\s+(?:week|session|day)|to\s+(?:end|start|close|open|finish|"
    r"begin)\s+the\s+(?:week|session|day)|(?:a|one)\s+day\s+(?:later|earlier|before|after)|"
    r"(?:early|late)\s+in\s+trading|within\s+hours|hours\s+(?:later|after))\b",
    re.IGNORECASE,
)
_CALENDAR_RE = re.compile(
    r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)days?\b|\b(?:today|yesterday|tomorrow|tonight)\b|"
    r"\b(?:this|last|next)\s+(?:morning|afternoon|evening|night)\b|"
    r"\b(?:january|february|march|april|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?(?=\s|$|[,;.])",
    re.IGNORECASE,
)
# "May" only as a capital mid-sentence: the modal "may" is the advice scan's (forecast).
_MAY_RE = re.compile(r"(?<=[a-z,] )May\b")
_OUTLETS = (
    "reuters", "bloomberg", "barron's", "barrons", "barron", "wall street journal", "wsj",
    "cnbc", "marketwatch", "seeking alpha", "motley fool", "the fool", "benzinga", "zacks",
    "yahoo finance", "yahoo", "investopedia", "forbes", "business insider",
    "insider monkey", "thestreet", "the street", "financial times", "proactive investors",
    "coinpaper", "coindesk", "cointelegraph", "crypto briefing", "decrypt", "the block",
    "investor's business daily", "investors business daily", "kiplinger", "gurufocus",
    "tipranks", "investorplace", "schaeffer's", "fx empire", "fxstreet", "globenewswire",
    "business wire", "pr newswire", "accesswire", "newsfile", "axios",
    "associated press", "cnn", "fox business", "techcrunch", "ft.com",
    # 2026-12-13 review: outlets FMP carries that were missing.
    "new york times", "nytimes", "nyt", "washington post", "morningstar", "marketbeat",
    "electrek", "teslarati", "simply wall st", "simply wall street", "investing.com",
    "prnewswire", "nikkei asia", "24/7 wall st", "247wallst", "barchart", "zerohedge", "zero hedge",
    "finbold", "the fly", "thefly", "investors.com", "fool.com", "seekingalpha", "msn",
    "politico", "bbc", "the guardian", "fierce biotech", "fiercebiotech", "endpoints news",
    "stat news", "statnews", "the motley fool", "investorsobserver", "talkmarkets",
    "globe newswire", "cnw", "newswire.ca", "semafor", "dow jones newswires",
)
# Outlets that are also other things (an index, a company, a word, an illness, a short form):
# refused only as a credit ("Dow Jones reported", "the Journal reported"). Round 3 of the
# 2026-12-13 review: "IBD" (a disease), "Fortune Brands", "on the verge of".
_CREDIT_ONLY_OUTLETS = ("dow jones", "ibd", "fortune", "the information", "the verge", "wired",
                        "quartz", "the journal", "the times", "the ft", "the ap", "the economist",
                        "nikkei", "the post", "the block")
_ACCORDING_RE = re.compile(r"\baccording\s+to\b|\breports?\s+(?:say|said|says)\b|"
                           r"\bper\s+(?:a|an|the)\s+report\b|\bas\s+(?:first\s+)?(?:wrote|reported)\s+by\b|"
                           # Round 3: an anonymous source is a source too.
                           r"\b(?:people|persons|sources)\s+(?:\w+\s+)?familiar\s+with\b|"
                           r"\bsources\s+(?:said|say|says|told)\b|"
                           r"\b(?:a|the)\s+(?:newspaper|media|news|press)\s+reports?\b",
                           re.IGNORECASE)
# An outlet named as the one who reported: refused even when the sources name it.
_CREDIT_VERBS = r"(?:reported|reports|wrote|writes|said|says|noted|notes|cited|cites)"
_TOPIC_RE = re.compile(
    r"\b(?:ratings?|rated|snapshots?|insiders?|valuations?|valued|price\s+targets?|"
    r"fair\s+value|upgrad(?:e|es|ed|ing)|downgrad(?:e|es|ed|ing)|"
    # 2026-12-13 review: an executive's share trade (Insiders are never AI words) …
    # Round 3: never a company action told by its executives ("executives said it would fund
    # the deal with share sales", "management said share purchases under its buyback …").
    r"(?:ceo|cfo|coo|cto|chair(?:man|woman|person)?|directors?|"
    r"executives?|founders?|officers?|board\s+members?|management|boss|president|owner)\b"
    r"(?:(?!\b(?:said|says|announced|announces|would|will|plans?|planned|expects?|intends?|"
    r"to\s+fund)\b)[^.;]){0,40}?\b(?:(?:bought|"
    r"buys?|buying|purchas(?:e|es|ed|ing)|sold|sells?|selling|dump\w*|unload\w*|add(?:s|ed|ing)?|"
    r"picked\s+up|pick(?:s|ing)?\s+up)\b(?!\s+back\b)[^.;]{0,25}?\b(?:shares|stock|stake|holdings?)|"
    r"(?:share|stock)\s+(?:purchases?|buys?|sales?)(?!\s+(?:under|through|via|as\s+part\s+of)\b))|"
    # A named buyer's or seller's trade ("a large stock purchase by Elon Musk"), a filing showing
    # one.
    r"(?:share|stock)\s+(?:purchases?|sales?|buys?)\s+by\s+(?!(?:the\s+)?(?:company|firm)\b)"
    r"(?:[a-z]+\s+){0,2}?[a-z]+\s+[a-z]+(?=\s*(?:[.,;]|$))|(?:regulatory|securities|sec)\s+filings?\s+"
    r"show\w*|"
    r"(?:increas|rais|boost|add|lift|trimm|cut|reduc|sold|sell|dump|unload)\w*\s+(?:his|her)\s+"
    r"(?:own\s+)?(?:\w+\s+)?(?:stakes?|holdings?|positions?|shares)|form\s+4|(?:share|stock)\s+(?:purchases?|"
    r"buys?|sales?|selling|buying)\s+by\s+(?:its\s+|the\s+)?(?:ceo|cfo|executives?|directors?|"
    r"founders?|chair\w*|management|officers?)|"
    # … an analyst's call …
    r"top\s+(?:picks?|ideas?)|(?:moved|moves|moving|went)\s+to\s+the\s+sidelines|"
    r"(?:raised|cut|lowered|trimmed|boosted|lifted|increased|reduced|slashed)\s+(?:its|their|his|her)\s+"
    r"(?:\w+\s+)?estimates\b|(?:more|less)\s+(?:optimistic|pessimistic|upbeat|cautious|positive|"
    r"negative|constructive)\s+(?:about|on)\s+(?:the\s+)?(?:stock|shares|company|it|them|name|"
    r"[a-z]+maker)\b|"
    r"(?:raised|raises|lifted|lifts|cut|cuts|lowered|lowers|boosted|hiked|trimmed|"
    r"slashed)\s+(?:its|their|the|his|her)\s+(?:price\s+)?(?:targets?|objectives?)|"
    r"price\s+objectives?|bullish|bearish|overweight|underweight|"
    r"equal[\s-]weight|market[\s-]perform|sector[\s-]perform|initiat\w*\s+coverage|"
    # Round 3: "reiterated its full-year targets" / "its plan to buy back shares" are the
    # company's own.
    r"reiterat\w*\s+(?:[\w-]+\s+){0,3}?(?:calls?|recommendations?|outperform|underperform|"
    r"(?:buy|sell|hold|neutral)(?!\s+back\b)(?=\s*(?:[.,;]|$)|\s+on\b))|"
    r"turned\s+(?:positive|negative|constructive|cautious)\s+on\s+(?:the\s+)?"
    r"(?:stock|shares|company|it|them|name|[a-z]+maker|retailer|lender|bank|insurer|"
    r"miner|producer|firm|group|sector)\b|(?:favou?rite|best)\s+(?:ideas?|picks?)|"
    r"conviction|(?:strong\s+)?buy\s+call|sell\s+call|analysts?\s+(?:said|say|says|"
    r"recommend\w*|favou?r\w*|like[sd]?|prefer\w*|predict\w*|call\w*|see|sees|saw|turned|grew|"
    r"became|remain\w*)|(?:wall\s+street|brokerage|broker|research\s+firm)\s+(?:said|says|"
    r"recommend\w*|favou?r\w*|call\w*)|"
    # … and a valuation word.
    r"lofty|frothy|pricey|over-?valued|under-?valued|over-?priced|under-?priced|"
    r"cheap(?:ly|er|est)?|expensive|bargain\w*|richly|rich\s+(?:multiples?|prices?)|"
    r"stretched\s+(?:multiples?|prices?|levels?)|multiples|"
    r"trad(?:e|es|ed|ing)\s+at\s+an?\s+(?:\w+\s+)?(?:discount|premium))\b",
    re.IGNORECASE,
)
# A forecast or reassurance without a modal ("likely to continue", "more pressure ahead",
# "the story is intact", "a buying opportunity"). "ahead of its results", "regulators gave the
# go-ahead", "pressed ahead with", "tariff headwinds" and "began to pay off" stay allowed (round 2
# of the 2026-12-13 review); "upside" in any sense is refused (the shared advice scan refuses it
# as a valuation word too).
_OUTLOOK_RE = re.compile(
    r"\b(?:likely|unlikely|expected|poised|set|bound|seen|due)\s+to\s+(?:continue|persist|last|"
    r"linger|stay|remain|keep|resume|reverse|deepen|worsen|improve|recover|rebound|fade|ease)\b"
    r"|\b(?:more|further|additional|deeper|continued)\s+(?:declines?|losses|gains|pressure|"
    r"weakness|strength|volatility|selling|buying|pain)\s+(?:is\s+|are\s+|"
    r"seems?\s+|looks?\s+|remains?\s+)?(?:possible|likely|ahead|expected|to\s+come|on\s+the\s+way)\b"
    r"|(?<!go-)(?<!go\s)(?<!moved\s)(?<!moves\s)(?<!went\s)(?<!pushed\s)(?<!pressed\s)"
    r"(?<!forged\s)(?<!going\s)(?<!moving\s)\bahead\b(?!\s+(?:of|with)\b)"
    r"|\bto\s+come(?=\s*(?:[.,;]|$))"
    r"|\bfurther\s+to\s+(?:go|fall|run|climb|drop)\b"
    r"|\broom\s+to\s+(?:run|grow|rise|climb|fall|drop)\b|\bin\s+store\b"
    r"|\b(?:will|could|may|might|should|would|yet\s+to|set\s+to|poised\s+to|likely\s+to|"
    r"expected\s+to)\s+pay\s+off\b|\bpatience\b|\bpatient\s+(?:investors|holders|shareholders)\b"
    r"|\bneed\s+not\b|\bno\s+need\s+to\b|\bnothing\s+to\s+worry\b|\bcause\s+for\s+(?:concern|"
    r"alarm)\b|\b(?:story|thesis|case|fundamentals?|picture)\s+(?:(?:is|are|remains?|stays?|looks?)\s+)?"
    r"(?:intact|sound|strong|solid|unchanged)\b|\b(?:story|thesis|case)\s+holds\b|\boverdone\b"
    # Round 3: about the stock or the move only — "momentum is building in its cloud business",
    # "no deal in sight" and "the chip shortage was not over" are reported facts.
    r"|\bmomentum\s+(?:is\s+)?(?:building|intact|growing|strong)\b(?!\s+in\s+(?:its|the|their)\s+"
    r"(?!(?:shares|stock)\b))"
    r"|\b(?:selloff|sell-off|slide|decline|drop|rally|run|pain|weakness|losses|correction|rout|"
    r"downturn|pullback)\s+(?:(?:is|was|may|might)\s+)?(?:(?:not|isn['’]t|wasn['’]t)\s+)?(?:be\s+)?"
    r"over\b"
    # "no deal was in sight" in talks is a reported fact; "more weakness in sight" is a call.
    r"|\b(?!(?:deal|agreement|accord|settlement|truce|resolution|compromise|is|was|were|are)\b)"
    r"\w+\s+(?:(?:is|was|were|are)\s+)?in\s+sight\b"
    # Round 3: forecasts and reassurance in other words.
    r"|\b(?:potential|possible)\s+(?:rebound|recovery|bounce|turnaround|upturn|rally)\b"
    r"|\broom\s+for\s+(?:an?\s+)?(?:recovery|rebound|bounce|gains|growth)\b"
    r"|\bsett?(?:ing)?\s+up\s+(?:for\s+)?(?:an?\s+)?(?:\w+\s+)?(?:rebound|recovery|bounce|rally)\b"
    r"|\b(?:may|could|might)\s+(?:well\s+)?(?:prove|fade|ease|pass|subside|reverse|be\s+(?:short[\s-]"
    r"lived|brief|temporary|limited))\b"
    r"|\b(?:damage|impact|hit|fallout|pain)\s+(?:looks?|seems?|appears?|is|was)\s+(?:likely\s+)?"
    r"(?:limited|contained|manageable|modest|minor)\b"
    r"|,\s*(?:an?|the)\s+(?:\w+\s+)?opportunit\w*|\bopportunit\w*\s+(?:after|in|from|on)\s+"
    r"(?:the\s+|this\s+|a\s+)?(?:\w+\s+)?(?:pullback|dip|drop|decline|sell-?off|weakness|"
    r"slide|fall|retreat)\b|\b(?:temporary|short[\s-]lived|one[\s-]off|"
    r"passing)\s+(?:dip|setback|pullback|decline|drop|weakness|sell[\s-]?off|move)\b|\bblip\b"
    r"|\b(?:buying|investment|entry)\s+opportunit\w*|\bopportunit\w*\s+(?:for|to)\s+(?:investors|"
    r"buy|add|accumulate)\b|\bstandouts?\b|\b(?:up|down)side\b",
    re.IGNORECASE,
)
# A comparison with the market, peers or the other holdings.
_RELATIVE_RE = re.compile(
    r"\b(?:outpac\w*|out-?perform\w*|under-?perform\w*|laggards?|"
    r"(?:lagg?(?:ed|ing|s)?|trail(?:ed|ing|s)?)(?![\w-])(?!\s+(?:[\w'’-]+\s+){0,3}(?:forecasts?|"
    r"estimates?|expectations?|guidance|projections?|targets?|plans?|consensus|outlook|views?)\b)|"
    r"(?:best|worst|top|bottom|weakest|strongest|biggest|largest)[\s-]"
    r"(?:perform\w*|stocks?|names?|holdings?|gainers?|losers?|decliners?)|held\s+up\s+(?:better|"
    r"worse|best)|(?:shares|stock|stocks|it|they)\s+held\s+up\s+well|"
    # Round 3: superlatives and free comparisons with the other holdings, peers or the trend.
    r"(?:fell|rose|dropped|gained|declined|climbed|slid|slipped|lost)\s+the\s+(?:most|least|"
    r"hardest)|only\s+(?:holding|stock|mover|one|name)\s+to|fared\s+(?:better|worse)|"
    r"(?:harder|further|more\s+sharply|less\s+sharply)\s+than|against\s+the\s+(?:trend|tide|"
    r"market)|bucked\s+the\s+(?:trend|market|selloff|sell-off)|(?:lone|only|rare)\s+(?:gainer|"
    r"bright\s+spot|winner|loser|decliner)|(?:steepest|sharpest|largest|biggest|smallest)\s+"
    r"(?:weekly\s+|daily\s+)?(?:decline|drop|gain|rise|fall|loss)(?!\s+in\s+(?:its\s+)?(?:orders|"
    r"sales|revenue|profits?|earnings|demand|margins?|bookings))|(?:better|worse|more|less|faster|slower)\s+than\s+(?:the\s+|its\s+)?"
    r"(?:broad(?:er)?\s+)?(?:market|"
    r"peers|rivals|competitors|sector|index|s&p)|(?:behind|ahead\s+of)\s+(?:the\s+|its\s+)?"
    r"(?:broad(?:er)?\s+)?(?:market|peers|rivals|competitors|sector|index)|beat\s+the\s+(?:market|"
    r"index|s&p)|led\s+(?:the\s+)?(?:declines?|losses|gains|decliners|gainers|sell[\s-]?off|"
    r"rally|retreat|drop|slide))\b",
    re.IGNORECASE,
)
# A figure in words the advice scan's number words do not read.
_FIGURE_RE = re.compile(
    # Round 3: "by a quarter", "lost a fifth of its value" (never "a quarter" alone: a period).
    r"\b(?:(?:by|lost|shed|gained|added|cut|lose|losing|gaining)\s+(?:about\s+|nearly\s+|"
    r"almost\s+|roughly\s+|more\s+than\s+|over\s+)?(?:a|one)\s+(?:quarter|fifth|tenth)"
    r"(?!\s+(?:earlier|ago|before|later|point|of\s+(?:a|the)\s+(?:year|century)))|"
    r"(?:two|three|four|five|six|seven|eight|nine|ten|twenty|fifty|hundred|thousand|"
    r"several|many|multi)[\s-]?fold|(?:doubl|tripl|quadrupl|quintupl|sextupl|halv)"
    r"(?:e|es|ed|ing)|twice|thrice)\b",
    re.IGNORECASE,
)
_FORECAST_RE = re.compile(
    r"\b(?:may|might|could|will|would|should|can|(?:is|are|was|were|seems?|looks?)\s+"
    r"(?:likely|expected|set|poised|due|bound|on\s+track|ready))(?:\s+not)?(?:\s+to)?\s+"
    r"(?:keep\s+|continue\s+(?:to\s+)?|soon\s+|further\s+|still\s+)?"
    r"(?:ris(?:e|ing)|fall(?:ing)?|climb(?:ing)?|drop(?:ping)?|rebound(?:ing)?|recover(?:ing)?|"
    r"gain(?:ing)?|slid(?:e|ing)|slip(?:ping)?|rall(?:y|ying)|declin(?:e|ing)|bounce|go(?:ing)?\s+"
    r"(?:up|down|higher|lower)|mov(?:e|ing)\s+(?:up|down|higher|lower)|head(?:ing)?\s+"
    r"(?:up|down|higher|lower)|outperform|underperform)\b",
    re.IGNORECASE,
)

def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.IGNORECASE)


# An EVENT a written line states, and what its sources must carry for it (2026-12-13 review:
# "… and the chief executive resigned" passed the word-count grounding). Each family: the
# event in the written line, and the words of that same family a source must contain. A stem
# matches at a word start ("investigat" → "investigation").
_EVENT_FAMILIES: Tuple[Tuple[str, "re.Pattern[str]", "re.Pattern[str]"], ...] = (
    ("leadership_exit",
     _rx(r"\b(?:resign\w*|step(?:s|ped|ping)?\s+(?:down|aside)|ousted|ouster|fired|sacked|"
         r"dismiss\w*|departure|depart(?:s|ed|ing)|quit|quits|retir(?:e|es|ed|ing|ement)|"
         r"(?:chief\s+executive|ceo|cfo|chief\s+\w+\s+officer|president|chair\w*|founder|boss|"
         # Round 3: only leaving, never "left rates unchanged" / "left tariffs in place".
         r"head)\s+(?:\w+\s+)?(?:left|leaves|leaving|exit(?:s|ed|ing)?|walked\s+away)"
         r"(?=\s*(?:[.,;]|$)|\s+(?:the\s+|its\s+|his\s+|her\s+|their\s+)?(?:company|post|role|"
         r"board|job|position|firm|helm)\b|\s+(?:after|amid|as|following|abruptly|unexpectedly|"
         r"suddenly|for)\b)|"
         r"out\s+as\s+(?:ceo|chief|chair\w*|president|head)|(?:was|were|been)\s+let\s+go|"
         r"parted\s+ways|named\s+an?\s+(?:new\s+)?(?:ceo|chief\s+executive|chair\w*|president)|"
         r"(?:ceo|chief\s+executive)\s+(?:\w+\s+)?(?:was\s+)?replaced)\b"),
     # Leaving or exiting only a post (2026-12-13: "Leaving It Down 10% for the Week" carried it).
     _rx(r"\b(?:resign|step(?:s|ped|ping)?\s+(?:down|aside)|out\s+as\b|oust|fire[ds]?\b|firing|"
         r"sack|dismiss|depart|parted\s+ways|let\s+go|appoint|named|new\s+(?:ceo|chief|chair)|"
         r"quit|retir|(?:leav(?:e|es|ing)|left|exit(?:s|ed|ing)?)\s+(?:the\s+|its\s+|his\s+|"
         r"her\s+|their\s+)?(?:company|post|role|board|job|position|firm|helm)|successor|replac|"
         r"succeed)")),
    ("probe",
     _rx(r"\b(?:prob(?:e|es|ed|ing)|investigat\w*|inquir(?:y|ies)|subpoena\w*|scrutiny|"
         # Round 3: "looking into a sale" is no probe; an authority looking into it is.
         r"(?:regulators?|authorities|officials|prosecutors|agency|commission|sec|"
         r"ftc|doj|fda|eu|government)\b[^.;]{0,30}?\b(?:look(?:s|ed|ing)?\s+into|examin\w*|"
         r"review(?:s|ed|ing)?)|under\s+review)\b"),
     _rx(r"\b(?:prob(?:e|es|ed|ing)\b|investigat|inquir|subpoena|scrutin|regulator|review|"
         r"look(?:s|ed|ing)?\s+into|examin)")),
    ("lawsuit",
     _rx(r"\b(?:lawsuits?|sued|sues|suing|litigation|class[\s-]action|taken\s+to\s+court|"
         r"legal\s+(?:challenge|action|fight|battle)|court\s+(?:case|battle|fight))\b"),
     _rx(r"\b(?:lawsuit|sue[ds]?\b|suing|suit\b|suits\b|litigat|court|class[\s-]action|"
         r"complaint|legal)")),
    ("recall", _rx(r"\brecall(?:s|ed|ing)?\b"), _rx(r"\brecall")),
    ("cancellation",
     _rx(r"\b(?:cancel\w*|terminat\w*|scrapp(?:ed|ing)|scraps?|called\s+off)\b"),
     _rx(r"\b(?:cancel|terminat|scrap|call(?:ed|s)?\s+off|end(?:s|ed|ing)?\b|pull|withdr)")),
    ("halt",
     _rx(r"\b(?:halt\w*|suspend\w*|suspension|paus(?:e|es|ed|ing))\b"),
     _rx(r"\b(?:halt|suspen|paus|stop|freez|froze)")),
    ("bankruptcy",
     _rx(r"\b(?:bankrupt\w*|insolven\w*|default(?:s|ed|ing)?|chapter\s+(?:11|7|eleven|seven))\b"),
     _rx(r"\b(?:bankrupt|insolven|default|chapter\s+(?:11|7|eleven|seven)|restructur|creditor)")),
    ("layoffs",
     _rx(r"\b(?:layoffs?|laid\s+off|lay\s+off|job\s+cuts?|cut(?:s|ting)?\s+(?:\w+\s+)?jobs|"
         r"workforce\s+reduction|cut(?:s|ting)?\s+(?:its\s+|their\s+)?(?:staff|workers|positions|"
         r"headcount|workforce|employees)|eliminat\w*\s+(?:\w+\s+)?(?:positions|jobs|roles)|"
         r"(?:trimm|reduc)\w*\s+(?:its\s+|their\s+)?(?:workforce|headcount|staff))\b"),
     _rx(r"\b(?:layoff|laid\s+off|lay\s+off|jobs?\b|workforce|headcount|staff|positions|roles|"
         r"employees|workers)")),
    ("breach",
     _rx(r"\b(?:breach\w*|hack\w*|cyber\w*|outages?)\b"),
     _rx(r"\b(?:breach|hack|cyber|outage|attack|disrupt)")),
    ("penalty",
     _rx(r"\b(?:fined|fines|penalt\w*|sanction\w*|bann(?:ed|ing)|bans?)\b"),
     _rx(r"\b(?:fine[ds]?\b|penalt|sanction|ban(?:s|ned|ning)?\b|regulator|settle)")),
    ("lost_business",
     _rx(r"\b(?:lost|los(?:es|ing))\s+(?:a\s+|the\s+|its\s+|their\s+|one\s+of\s+its\s+)?"
         r"(?:\w+\s+)?(?:customers?|clients?|contracts?|deals?|orders?|accounts?|suppliers?)\b"
         r"|\bdropped\s+(?:\w+\s+){0,3}as\s+(?:a\s+|its\s+)?(?:supplier|vendor|partner|customer)\b"
         # Round 3: "switched from rivals to its platform" is a gain; a company walking away
         # from its own bid is no lost business.
         r"|\b(?:customers?|clients?|partners?)\s+(?:\w+\s+)?(?:left|walked\s+away|defected|"
         r"switched\s+(?:to\s+(?:a\s+|another\s+|other\s+)?(?:rivals?|competitors?)|away))\b"
         r"|\bwalked\s+away\s+from\s+(?:the\s+company|it|them|its\s+(?:\w+\s+)?(?:platform|services?|"
         r"products?|cloud|contracts?|chips?|software|deal|partnership))\b"
         r"|\b(?:cut|severed)\s+ties\b|\bended\s+(?:its|their)\s+(?:relationship|partnership)\b"),
     # Never "drop": a price drop is in most sources of a fall.
     _rx(r"\b(?:lost\b|lose|losing|loss\s+of|dropped\s+(?:\w+\s+){0,3}as|walk(?:s|ed)?\s+away|"
         r"defect|cancel|terminat|switch|ties\b|relationship|partnership|"
         r"end(?:s|ed)?\b|pull|replac|chose|choos)")),
    ("deal",
     _rx(r"\b(?:acqui(?:re|res|red|ring|sition|sitions)|merg(?:er|ers|e|es|ed|ing)|takeover|"
         r"buyout|bought\s+out)\b"),
     _rx(r"\b(?:acqui|merg|takeover|buyout|buy\b|buys\b|bought|bid\b|bids\b|deal|purchas)")),
    ("share_sale",
     _rx(r"\b(?:(?:share|stock|equity)\s+(?:sales?|offerings?|issuance)|(?:"
         r"public|secondary|debt|bond)\s+offerings?|dilut\w*|rais(?:e|es|ed|ing)\s+"
         r"(?:\w+\s+)?capital|capital\s+rais\w*|convertibles?)\b"),
     # Never "shares" or "sales": nearly every source carries them.
     _rx(r"\b(?:offering|(?:share|stock|equity)\s+sale|sale\s+of|sell(?:s|ing)?\s+(?:\w+\s+){0,3}"
         r"(?:shares|stock)|sold\s+(?:\w+\s+){0,3}(?:shares|stock)|issu|dilut|rais\w*\s+(?:\w+\s+)?"
         r"(?:cash|funds|money)|capital|convertible|at[\s-]the[\s-]market)")),
    ("strike", _rx(r"\b(?:strikes?|walkouts?)\b(?!\s+(?:gold|a\s+deal|price))"),
     _rx(r"\b(?:strike|walkout|union|labou?r)")),
    ("delay", _rx(r"\bdelay\w*\b"), _rx(r"\b(?:delay|postpon|push(?:ed|es)?\s+back|later)")),
    ("approval",
     _rx(r"\b(?:approv(?:al|als|e|es|ed|ing)|cleared|clearance|authori[sz](?:ed|ation))\b"),
     _rx(r"\b(?:approv|clear|authori[sz]|green[\s-]light|nod\b|go[\s-]ahead)")),
    ("rejection",
     _rx(r"\b(?:reject\w*|denied|denies|refus(?:ed|al))\b"),
     _rx(r"\b(?:reject|denied|deny|denies|refus|turn(?:ed|s)?\s+down|complete\s+response)")),
    ("guidance_up",
     _rx(r"\b(?:rais\w*|lift\w*|boost\w*|hik\w*|increas\w*)\s+(?:its\s+|their\s+|the\s+)?"
         r"(?:\w+\s+){0,2}(?:outlook|guidance|forecasts?)\b"),
     _rx(r"\b(?:rais|lift|boost|hik|increas|upgrad|above|higher|better|strong)")),
    ("guidance_down",
     _rx(r"\b(?:cut\w*|lower\w*|slash\w*|reduc\w*|trimm\w*)\s+(?:its\s+|their\s+|the\s+)?"
         r"(?:\w+\s+){0,2}(?:outlook|guidance|forecasts?)\b|\b(?:profit|sales|earnings|revenue)\s+"
         r"warnings?\b|\b(?:weak|soft|disappointing|downbeat|gloomy|cautious)\s+(?:\w+\s+)?"
         r"(?:forecast|outlook|guidance)\b|\bwarned\s+(?:on|about|of)\s+(?:\w+\s+){0,2}(?:sales|"
         r"profits?|earnings|revenue|demand)\b|\b(?:results|earnings)\s+disappointed\b"),
     _rx(r"\b(?:cut|lower|slash|reduc|trim|below|weak|disappoint|warn)")),
    ("beat",
     _rx(r"\b(?:beat|beats|beating|topp(?:ed|ing)|exceed\w*|surpass\w*)\b"),
     _rx(r"\b(?:beat|top(?:s|ped|ping)?\b|exceed|surpass|above|better\s+than|ahead\s+of|strong)")),
    ("miss",
     _rx(r"\b(?:miss(?:ed|es|ing)?|fell\s+short|short\s+of)\b"),
     _rx(r"\b(?:miss|short|below|weak|disappoint|worse)")),
)

# A price move in a written line, with its direction. Round 2 of the 2026-12-13 review: a
# business verb is a move only when a stock is its object ("lifted the shares", "weighed on
# ORCL"; "boosted spending on AI chips", "hit sales" are no moves); "lower" / "higher" alone only
# before a clause's end or a preposition ("traded lower on …"; "lower rates" is none); "lost"
# only as "lost ground". A FLAT claim ("moved little", "was flat") is checked too. The FIRST
# move word of a reason is its own ("Fell as …").
_MOVE_UP = (
    r"rose|ris(?:e|es|en|ing)|gain(?:s|ed|ing)?|climb(?:s|ed|ing)?|rall(?:y|ies|ied|ying)|"
    r"rebound(?:s|ed|ing)?|advanc(?:e|es|ed|ing)|jump(?:s|ed|ing)?|surg(?:e|es|ed|ing)|"
    r"recover(?:s|ed|ing)?|firm(?:ed|ing)|strengthen(?:s|ed|ing)?|"
    r"in\s+the\s+green|"
    r"(?:edg|mov|tick|end|clos|finish|head|trend|push|pull|sen[dt]|driv|drove|went|go)\w*\s+"
    r"(?:up|higher)|"
    # Round 3 of the 2026-12-13 review: the other ways a line says a holding went up.
    r"bounc(?:e|es|ed|ing)|popp(?:ed|ing)|spik(?:e|es|ed|ing)|shot\s+up|leap(?:s|t|ed|ing)?|"
    r"perk(?:s|ed|ing)?\s+up|held\s+up|among\s+the\s+(?:gainers|winners|leaders)|"
    r"green\s+week|positive\s+territory"
)
_MOVE_DOWN = (
    r"fell|fall(?:s|en|ing)?|drop(?:s|ped|ping)?|declin(?:e|es|ed|ing)|slip(?:s|ped|ping)?|"
    r"slid(?:e|es|ing)?|sank|sink(?:s|ing)?|sunk|eas(?:ed|es|ing)|retreat(?:s|ed|ing)?|"
    r"weaken(?:s|ed|ing)?|soften(?:s|ed|ing)?|dip(?:s|ped|ping)?|tumbl(?:e|es|ed|ing)|"
    r"slump(?:s|ed|ing)?|sag(?:s|ged|ging)?|skid(?:s|ded|ding)?|"
    r"sold\s+off|sell[\s-]?offs?|(?:lost|los(?:es|ing))\s+(?:ground|value|steam|momentum)|"
    r"in\s+the\s+red|"
    r"(?:edg|mov|tick|end|clos|finish|head|trend|push|pull|sen[dt]|driv|drove|went|go|"
    r"drag|knock)\w*\s+(?:down|lower)|"
    # Round 3 of the 2026-12-13 review: the other ways a line says a holding went down.
    r"(?:came|comes|coming|come|was|were|is|are|remained|stayed)\s+under\s+(?:\w+\s+)?pressure|"
    r"pull(?:s|ed|ing)?\s+back(?!\s+(?:on|from)\b)|gave\s+back\s+(?:ground|gains)|"
    r"among\s+the\s+(?:decliners|losers|laggards)|hardest[\s-]hit|red\s+week|"
    r"negative\s+territory"
)
_BARE_LEVEL = (r"(?=\s*(?:[.,;]|$)|\s+(?:on|after|as|this|for|amid|following|while|despite|in|"
               r"at|over|with|than)\b)")
_TRANSITIVE_UP = r"lift(?:s|ed|ing)?|boost(?:s|ed|ing)?|help(?:s|ed|ing)?|buoy(?:s|ed|ing)?"
_TRANSITIVE_DOWN = (r"hurt(?:s|ing)?|hit(?:s|ting)?|pressur(?:ed|es|ing)|weigh(?:s|ed|ing)?\s+on|"
                    r"dragg(?:ed|ing)\s+on|weigh(?:s|ed|ing)?\s+down")
# The same verbs in the passive ("CRM was hurt by …", "buoyed by …"): a move of the name BEFORE
# them, with no object to check (round 3 of the 2026-12-13 review).
_PASSIVE_UP = (r"(?:lifted|boosted|buoyed|helped|supported|propped\s+up)\s+by|"
               r"got\s+a\s+(?:\w+\s+)?boost\s+from")
_PASSIVE_DOWN = (r"(?:was|were|got|been|being|is|are)\s+(?:\w+ly\s+)?(?:hurt|hit|pressured|"
                 r"weighed\s+down|dragged\s+down|knocked\s+down|held\s+back)\s+by")
_FLAT = (r"moved\s+little|little\s+changed|(?:barely|hardly|scarcely)\s+(?:moved|changed|budged)|"
         r"tread(?:ed|s)?\s+water|trod\s+water|went\s+nowhere|stayed\s+put|"
         r"(?:drifted|traded|moved)\s+sideways|range[\s-]bound|"
         r"(?:was|were|is|are|ended|finished|closed|held|stayed|remained|traded)\s+(?:\w+ly\s+)?"
         r"(?:flat|unchanged|steady|level)\b")
_MOVE_SPAN_RE = re.compile(
    r"\b(?:(?P<pup>" + _PASSIVE_UP + r")|(?P<pdown>" + _PASSIVE_DOWN + r")|"
    r"(?P<flat>" + _FLAT + r")|(?P<up>" + _MOVE_UP + r")|(?P<down>" + _MOVE_DOWN + r")|"
    r"(?P<uplevel>higher)" + _BARE_LEVEL + r"|(?P<downlevel>lower)" + _BARE_LEVEL + r"|"
    r"(?P<tup>" + _TRANSITIVE_UP + r")|(?P<tdown>" + _TRANSITIVE_DOWN + r"))\b",
    re.IGNORECASE)
_SPAN_SIGN = {"flat": 0, "up": 1, "uplevel": 1, "tup": 1, "pup": 1, "down": -1, "downlevel": -1,
              "tdown": -1, "pdown": -1}
# What makes a business verb a price move: a stock as its object.
_PRICE_OBJECT_RE = re.compile(
    r"\s+(?:the\s+|its\s+|their\s+)?(?:[\w-]+\s+){0,3}?(?:shares|stocks?|equities|it|them)\b"
    r"|\s+the\s+(?:group|sector|index)\b", re.IGNORECASE)
# Words that join names into one list ("CRWV, INTC and CRM", "… led by CRWV"): the names share
# the list's move word.
_JOINER_RE = re.compile(
    r"\b(?:and|or|plus|as\s+well\s+as|along\s+with|together\s+with|such\s+as|including|like|"
    r"led\s+by|notably|especially|in\s+particular|the|its|their|shares\s+of|stock\s+of|both|"
    r"also|followed|tracked|mirrored|joined)\b|[\s,&]+", re.IGNORECASE)
# A direction key for a company or coin NAME the sources use for a holding ("name:Nvidia"):
# checked like the ticker (2026-12-13 review: "Nvidia rose …" passed while NVDA fell).
ALIAS_PREFIX = "name:"
# Held tickers that are also common acronyms in prose ("AI chip demand", "IT spending"): a
# mention only as a move's subject or with "shares" / "stock".
_ACRONYM_TICKERS = frozenset(
    "AI IT US UK EU TV PC EV EVS IPO CEO CFO COO CTO GDP CPI PPI FDA SEC FTC DOJ ETF IRS API GPU "
    "CPU LLM HR PR IP IOT OK NOW ON ALL ONE ARE CAN FOR GO SO BE DO IF OR AN AT BY IN OF TO UP WE "
    "NEW HAS KEY LOW OUT OPEN REAL SAFE CASH GOLD OIL GAS DOW SPOT MAIN BEST FAST LIFE PLAY RUN "
    "FUN HOME CAR NET BIG TECH DATA CLOUD CHIP".split())
_SUBJECT_CUE_RE = re.compile(
    r"(?:['’]s)?\s+(?:shares|stock)\b|\s+(?:\w+ly\s+)?(?:" + _MOVE_UP + "|" + _MOVE_DOWN
    + r")\b", re.IGNORECASE)
# How a written line may name a context group (`directions` keys). A sector name counts only
# with a group noun ("technology stocks", "the energy sector"), plus three bare plurals.
# Round 2 of the 2026-12-13 review: "tech companies boosted spending" is no group's move.
_GROUP_NOUNS = r"\s+(?:stocks|shares|sectors?|names|equities)\b"
_SECTOR_STEMS: Dict[str, str] = {
    "Technology": r"technology|tech",
    "Healthcare": r"health[\s-]?care|health",
    "Financial Services": r"financial(?:\s+services)?|finance",
    "Consumer Cyclical": r"(?:consumer\s+)?(?:cyclical|discretionary)",
    "Communication Services": r"communications?(?:\s+services)?",
    "Industrials": r"industrials?",
    "Consumer Defensive": r"(?:consumer\s+)?(?:staples|defensive)",
    "Energy": r"energy",
    "Real Estate": r"real[\s-]estate|property|reit",
    "Utilities": r"utility|utilities",
    "Basic Materials": r"(?:basic\s+)?materials",
}
_SECTOR_BARE: Dict[str, str] = {"Financial Services": r"financials", "Industrials": r"industrials",
                                "Utilities": r"utilities"}
_BARE_PLURALS = frozenset({"financials", "industrials", "utilities"})
_GROUP_PATTERNS: Dict[str, "re.Pattern[str]"] = {
    GROUP_PREFIX + sector: _rx(r"\b(?:(?:" + stem + r")" + _GROUP_NOUNS
                               + (r"|\b(?:" + _SECTOR_BARE[sector] + r")\b"
                                  if sector in _SECTOR_BARE else "") + r")")
    for sector, stem in _SECTOR_STEMS.items()
}
_GROUP_PATTERNS[GROUP_MARKET] = _rx(
    r"\b(?:(?:broad(?:er)?|overall|wider|whole|entire)\s+(?:u\.?s\.?\s+)?(?:stock\s+)?market|"
    r"stock\s+market|u\.?s\.?\s+stocks|wall\s+street|s&p(?:\s+500)?|market[\s-]wide|"
    # Round 3 of the 2026-12-13 review: the market in other words.
    r"(?:most|broad(?:ly)?|overall)\s+stocks|stocks\s+broadly|(?:u\.?s\.?\s+)?equities(?!\s+(?:of|in)\b)|"
    r"(?:the\s+)?(?:major|main|big|key)\s+(?:stock\s+)?ind(?:exes|ices)|benchmark\s+ind(?:ex|exes|ices)|"
    r"(?:global|financial|world|stock|equity)\s+markets|the\s+markets(?!\s+for\b)|"
    r"(?:(?<=^)|(?<=[.;]\s))markets|"
    # "the market for memory chips", "the market worried": a product market or investors.
    r"the\s+market(?!['’]s)(?!\s+(?:for|share|leader|value|cap|maker|makers|position|size|"
    r"opportunit\w*|worried|feared|fretted|cheered|welcomed|expected|braced|priced|reacted|"
    r"shrugged|digested|weighed|focused|wants?|wanted|bets?)\b))(?![\w&])")
_GROUP_PATTERNS[GROUP_CRYPTO] = _rx(
    r"\b(?:bitcoin|btc|"
    r"digital\s+(?:assets|currencies|tokens|coins)|"
    # Round 3 of the 2026-12-13 review: "Cryptocurrencies slid", "crypto fell" — never the stocks
    # of crypto companies ("crypto stocks", "crypto miners").
    r"crypto(?:currenc(?:y|ies))?(?!\s+(?:stocks?|shares|miners?|mining|exchanges?|firms?|"
    r"compan(?:y|ies)|lenders?|funds?|etfs?)\b)(?![\w-]))\b")
# What a source must carry for a group that has no figure in the context.
_GROUP_SOURCE: Dict[str, "re.Pattern[str]"] = {
    **{GROUP_PREFIX + sector: _rx(r"\b(?:" + stem + r")\b") for sector, stem in _SECTOR_STEMS.items()},
    GROUP_MARKET: _rx(r"\b(?:markets?|wall\s+street|s&p|nasdaq|dow|equities|ind(?:exes|ices))\b"),
    GROUP_CRYPTO: _rx(r"\b(?:bitcoin|btc|crypto\w*|digital\s+(?:assets?|currenc\w+|tokens?|coins?))\b"),
}

_SENTENCE_END_RE = re.compile(r"[.!?](?=\s+[\"'“‘(]?[A-Z]|\s*$)")
_CAPS_RE = re.compile(r"(?<![A-Za-z])[A-Z]{2,6}(?![A-Za-z])")
# Identity-rule matches a line may carry when ITS sources name them: companies in the news,
# never a self-description ("as an AI", "language model", "LLM").
_SOURCED_IDENTITY = frozenset({
    "openai", "open ai", "google", "anthropic", "deepmind", "gemini", "chatgpt", "chat gpt",
    "claude", "bard",
})
_ADVICE_CAPS = frozenset({"BUY", "SELL", "HOLD", "AI"})


def _has_phrase(text_low: str, phrase: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text_low) is not None


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("’", "'")).strip()


def _shape(text: str, max_chars: int, max_sentences: int) -> List[str]:
    out: List[str] = []
    if "\n" in text or "\r" in text:
        out.append(SHAPE_LINE_BREAK)
    if len(text) > max_chars:
        out.append(SHAPE_TOO_LONG)
    if "?" in text or "!" in text:
        out.append(SHAPE_PUNCTUATION)
    if len(_SENTENCE_END_RE.findall(text)) > max_sentences:
        out.append(SHAPE_SENTENCES)
    return out


def _credits(low: str, name: str) -> bool:
    """Whether `low` names `name` as the one who reported ("Semafor reported", "reported by …")."""
    esc = re.escape(name)
    return bool(re.search(r"(?<![a-z0-9])" + esc + r"(?![a-z0-9])\s+" + _CREDIT_VERBS + r"\b", low)
                or re.search(r"\b(?:reported|cited|noted)\s+by\s+(?:the\s+)?" + esc
                             + r"(?![a-z0-9])", low))


def _outlet(text: str, outlets: Iterable[str], sources_low: str,
            own: Sequence[str] = ()) -> bool:
    """OUTLET: "according to", a listed outlet, a credit-only name used as a credit, or an
    offered article's outlet (`_outlet` keeps the rules below). `own`: the mover's own names
    (its ticker, its company as its sources name it): never an outlet, even one on the list
    (2026-12-13 review: "Rose after Morningstar reported higher fees" for MORN)."""
    low = _norm(text).lower()
    own_low = {_norm(n).lower() for n in own if isinstance(n, str) and n.strip()}
    if _ACCORDING_RE.search(text):
        return True
    for name in _OUTLETS:
        if name not in own_low and _has_phrase(low, name):
            return True
    for name in _CREDIT_ONLY_OUTLETS:
        if name not in own_low and _credits(low, name):
            return True
    for raw in outlets:
        if not isinstance(raw, str):
            continue
        name = _norm(raw).lower()
        if len(name) < 3 or name in own_low or not _has_phrase(low, name):
            continue
        # Named as the one who reported: a credit, whatever the sources say (2026-12-13 review).
        if _credits(low, name):
            return True
        # An article's outlet that its own text names (a company's own newsroom, an index that
        # is also a publisher) is a name in the news, not a credit. Snippets lose their datelines
        # and bylines first (`portfolio_digest_facts.snippet`): a self-credit never counts here.
        if not _has_phrase(sources_low, name):
            return True
    return False


# What the shared advice scan reads as advice but a written reason uses for the company's own
# week (round 3 of the 2026-12-13 review), each skipped only in a digest line:
# "added more subscribers" — "add more" whose object is the business, never a position (no
# ticker, no "stocks" / "shares" / "fund" — nor as a word on the way: 2026-12-13 mutation sweep,
# "added more shares of stores" passed);
_ADD_BUSINESS_OBJECT_RE = re.compile(
    r"\s+(?:(?!(?:shares?|stocks?|stakes?|positions?|funds?|holdings?)\b)[a-z-]+\s+){0,2}?"
    r"(?:subscribers?|subscriptions?|customers?|users?|members?|accounts?|"
    r"clients?|centers?|stores?|locations?|jobs|workers|employees|staff|capacity|"
    r"features?|routes?|flights?|plants?|factories|products?|services?|restaurants?|branches?|"
    r"sites?|servers?|orders?|bookings?|deposits?|listeners|viewers|riders|drivers|merchants|"
    r"sellers|homes|megawatts|gigawatts|seats|ships|vessels|rigs|wells|towers|beds|rooms)\b")
# "the company said the deal would boost earnings" — a company's stated plan, skipped only when
# the sources carry the same "would …" words (never "investors would …");
_REPORTED_WOULD_RE = re.compile(
    r"\b(?:said|says|told\s+\w+|announced|warned|expects?|expected|reported|forecast|projected|"
    r"noted|estimated|believes|believed|predicted|signal(?:l)?ed|indicated)\s+(?:that\s+)?"
    r"(?!(?:you|your|investors|holders|shareholders|portfolios?)\b)(?:[\w'’-]+\s+){1,3}$",
    re.IGNORECASE)
# … and a forecast it reports only when it is about the business ("would boost earnings",
# "said sales would rise"), never about the stock.
_BUSINESS_WORDS = (r"(?:earnings|profits?|margins?|sales|revenue|growth|demand|costs?|expenses|"
                   r"cash\s+flow|output|production|capacity|results|income|orders|bookings|"
                   r"spending|debt|deliveries|shipments|subscribers|traffic)")
_BUSINESS_OBJECT_RE = re.compile(r"\s+(?:its\s+|their\s+|the\s+)?(?:[a-z-]+\s+){0,2}?"
                                 + _BUSINESS_WORDS + r"\b")
_BUSINESS_SUBJECT_RE = re.compile(r"\b" + _BUSINESS_WORDS + r"\s+$", re.IGNORECASE)


def _advice_is_the_companys(v, norm_text: str, sources_low: str) -> bool:
    """Whether an advice match is the company's own week, not a word to the reader (above)."""
    a, b = v.span
    said = _norm(v.match).lower()
    if v.rule in ("add_position", "trade_object"):
        return (re.fullmatch(r"add(?:s|ed|ing)?\s+(?:more|another|some)", said) is not None
                and _ADD_BUSINESS_OBJECT_RE.match(norm_text, b) is not None)
    if v.rule in ("would_improve", "will_move"):
        if not (said.startswith("would ") and _REPORTED_WOULD_RE.search(norm_text[:a])
                and _has_phrase(sources_low, said)):
            return False
        return v.rule == "would_improve" or bool(_BUSINESS_OBJECT_RE.match(norm_text, b)
                                                  or _BUSINESS_SUBJECT_RE.search(norm_text[:a]))
    if v.rule == "number_word":
        # "its first profit in years": an ordinal the sources state, never a count or a rank.
        return v.match.lower() == "first" and _has_phrase(sources_low, "first")
    return False


def _sourced_identity(v, sources_low: str) -> bool:
    """Whether an identity-rule match is a company the line's own sources name (`_SOURCED_IDENTITY`)."""
    said = _norm(v.match).lower()
    return v.code == IDENTITY and said in _SOURCED_IDENTITY and _has_phrase(sources_low, said)


# How many times `_advice` scans again for a rule whose match it excused.
_ADVICE_RESCANS = 8


def _advice(text: str, sources: Sequence[str], held: Sequence[str]) -> List[str]:
    """The shared advice scan's codes, less the matches that are the company's own week
    (`_advice_is_the_companys`) or a company the sources name (`_sourced_identity`).

    The scan reports ONE match per rule, so an excused match is blanked and its rule scanned
    again: a later match of the same rule is never hidden behind it (2026-12-13 mutation sweep:
    "the first of two plants" hid "two", and "added more stores and added more shares" hid the
    second). A text the scan's normaliser would change again (its spans would not line up) gets
    no exemption at all, and neither does a rule still excused after `_ADVICE_RESCANS` scans:
    both fail closed."""
    sources_low = _norm(" ".join(sources)).lower()
    spans = sorted({t for t in _CAPS_RE.findall(" ".join(sources)) if t not in _ADVICE_CAPS})
    norm_text = normalize_for_scan(text)
    stable = normalize_for_scan(norm_text) == norm_text
    scan = norm_text                                  # norm_text with the excused matches blanked
    out: List[str] = []

    def add(code: str) -> None:
        if f"{ADVICE_PREFIX}{code}" not in out:
            out.append(f"{ADVICE_PREFIX}{code}")

    found = find_portfolio_advice(text, mode=MODE_DIGEST, held=list(held), facts_spans=spans)
    for attempt in range(_ADVICE_RESCANS + 1):
        again: Dict[str, str] = {}
        for v in found:
            if v.code == MOVE_CAUSE:
                continue
            # The exemption reads the words around the match as written, never the blanks.
            if stable and (_advice_is_the_companys(v, norm_text, sources_low)
                           or _sourced_identity(v, sources_low)):
                if attempt == _ADVICE_RESCANS:
                    add(v.code)                     # still excused after every scan: refuse
                    continue
                a, b = v.span
                scan = scan[:a] + " " * (b - a) + scan[b:]
                again[v.rule] = v.code
                continue
            add(v.code)
        if not again:
            break
        found = [v for v in find_portfolio_advice(scan, mode=MODE_DIGEST, held=list(held),
                                                  facts_spans=spans) if v.rule in again]
    return out


# The neutral move verbs a reason starts with ("Fell as …"): words about the move, which the
# row's own figure states, never facts a source must carry (a capitalised "Fell" read as a new
# name).
MOVE_VERBS = ("rose", "fell", "gained", "slipped", "climbed", "dropped", "declined", "rallied",
              "rebounded", "edged", "eased", "advanced", "retreated", "slid", "moved", "lower",
              "higher", "up", "down")


def _ungrounded(text: str, sources: Sequence[str], names: Sequence[str], held: Sequence[str],
                coverage: float) -> bool:
    from app.services.news_insight_service import ungrounded_flags

    return bool(ungrounded_flags(text, sources, allowed_names=[*names, *MOVE_VERBS],
                                 symbols=held, coverage=coverage))


def _events(text: str, sources_text: str) -> bool:
    """Whether the line states an event of a family its sources do not report (`_EVENT_FAMILIES`)."""
    return any(said.search(text) and not carried.search(sources_text)
               for _, said, carried in _EVENT_FAMILIES)


def _joined(gap: str) -> bool:
    """Whether `gap` holds only list words (`_JOINER_RE`): the names around it are one list."""
    return _JOINER_RE.sub("", gap).strip() == ""


def _move_spans(text: str, mention_starts: Sequence[int] = ()) -> List[Tuple[int, int, int]]:
    """(start, end, +1 up / -1 down / 0 flat) of every price-move word in `text`
    (`_MOVE_SPAN_RE`). A business verb counts only with a stock as its object
    (`_PRICE_OBJECT_RE`) or a checked name right after it (`mention_starts`)."""
    out: List[Tuple[int, int, int]] = []
    for m in _MOVE_SPAN_RE.finditer(text):
        kind = m.lastgroup or ""
        if kind in ("tup", "tdown"):
            nxt = min((s for s in mention_starts if s >= m.end()), default=None)
            if not (_PRICE_OBJECT_RE.match(text, m.end())
                    or (nxt is not None and _joined(text[m.end():nxt]))):
                continue
        out.append((m.start(), m.end(), _SPAN_SIGN[kind]))
    return out


# Where one clause's subject ends and another's begins ("…, while CRM rose", "…, but CRWV fell").
_CLAUSE_BREAK_RE = re.compile(
    r";|\b(?:while|but|whereas|although|though|yet|even\s+as)\b", re.IGNORECASE)


def _clause_bounds(text: str) -> List[Tuple[int, int]]:
    """(start, end) of each clause of `text`: sentences, each cut at `_CLAUSE_BREAK_RE`."""
    cuts = sorted({0, len(text), *(m.end() for m in _SENTENCE_END_RE.finditer(text)),
                   *(m.start() for m in _CLAUSE_BREAK_RE.finditer(text))})
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if b > a]


def _move_follows(text: str, pos: int) -> bool:
    """Whether a price-move word (or a flat claim) comes right after `pos` (an adverb between)."""
    lead = re.match(r"\s+(?:\w+ly\s+)?", text[pos:])
    m = _MOVE_SPAN_RE.match(text, pos + (lead.end() if lead else 0))
    return m is not None and (m.lastgroup or "") not in ("tup", "tdown")


def _listed_with_key(text: str, start: int, end: int, directions: Mapping[str, int]) -> bool:
    """Whether the acronym at text[start:end] is joined by list words to another checked ticker
    ("AI, NOW and CRM rose"), or followed by "all" / "also" / "both" and a move."""
    nxt = re.match(r"\s*(?:,|&|\band\b|\bor\b)\s*(?:and\s+)?([A-Z][A-Z0-9.]{1,5})\b", text[end:])
    prev = re.search(r"\b([A-Z][A-Z0-9.]{1,5})\s*(?:,|&|\band|\bor)\s*$", text[:start])
    return bool((nxt and nxt.group(1) in directions) or (prev and prev.group(1) in directions)
                or re.match(r"\s+(?:all|also|both|each|together)\s+(?:\w+ly\s+)?(?:" + _MOVE_UP
                            + "|" + _MOVE_DOWN + r")\b", text[end:], re.IGNORECASE))


def _mentions(text: str, directions: Mapping[str, int]) -> List[Tuple[int, int, str]]:
    """(start, end, key) of every name a direction is checked for: a ticker of `directions` as
    written (case-sensitive, two characters or more; one of `_ACRONYM_TICKERS` only as a move's
    subject, with "shares" / "stock" or in a list of checked tickers), a holding's name
    (`ALIAS_PREFIX` keys: any case, written with a capital) and every context group
    (`_GROUP_PATTERNS`), with a figure or not. A mention inside a longer one is dropped.
    Round 3 of the 2026-12-13 review: a name joined to a word by a hyphen ("Nvidia-based") or a
    ticker opening a longer name ("GE Vernova" for GE) is no mention, and a bare sector plural
    ("utilities") counts only before a move or in a list ("utilities ordered turbines": customers)."""
    found: List[Tuple[int, int, str]] = []
    for key in directions:
        if not isinstance(key, str) or key.startswith(GROUP_PREFIX):
            continue
        if key.startswith(ALIAS_PREFIX):
            alias = key[len(ALIAS_PREFIX):]
            if len(alias) < 3:
                continue
            for m in re.finditer(r"(?<![\w.-])" + re.escape(alias) + r"(?![\w-])", text,
                                 re.IGNORECASE):
                if text[m.start()].isupper():
                    found.append((m.start(), m.end(), key))
            continue
        if len(key) < 2:
            continue
        for m in re.finditer(r"(?<![A-Za-z0-9.-])" + re.escape(key) + r"(?![A-Za-z0-9-])", text):
            cue = _SUBJECT_CUE_RE.match(text, m.end())
            if key in _ACRONYM_TICKERS and not (cue or _listed_with_key(text, m.start(), m.end(),
                                                                         directions)):
                continue
            if not cue and re.match(r"\s+[A-Z][a-z]", text[m.end():]):
                continue
            found.append((m.start(), m.end(), key))
    for key, pattern in _GROUP_PATTERNS.items():
        for m in pattern.finditer(text):
            if m.group(0).lower() in _BARE_PLURALS and not (
                    _move_follows(text, m.end())
                    or re.match(r"\s*(?:,|&|\band\b|\bor\b)", text[m.end():])):
                continue
            found.append((m.start(), m.end(), key))
    out: List[Tuple[int, int, str]] = []
    for f in sorted(found, key=lambda f: (f[0], f[0] - f[1])):
        if out and f[0] < out[-1][1]:
            continue
        out.append(f)
    return out


# After a name, what makes the words that follow someone else's (round 3 of the 2026-12-13
# review): reported speech ("Nvidia said data-center sales rose …") and a possessive that is not
# the stock ("Oracle's cloud sales rose"). Their move words, up to the next comma, are no move of
# the name.
_REPORTED_RE = re.compile(
    r"(?:['’]s\s+(?!(?:shares|stock|stocks)\b)[\w-]+|\s+(?:\w+ly\s+)?(?:said|says|saying|"
    r"reported|reports|announced|announces|warned|warns|noted|notes|told|tells|disclosed|"
    r"discloses|posted|posts|forecast|forecasts|projected|projects|expects?|expected|flagged|"
    r"flags|signal(?:l)?ed|signals|indicated|indicates|cautioned|cautions|predicted|estimated|"
    r"confirmed|confirms|unveiled|unveils))\b")
# A name that copies another clause's move ("…, and so did CRM", "ORCL followed suit") or its
# opposite ("CRM did the opposite").
_ECHO_BEFORE_RE = re.compile(
    r"\b(?:as|so|nor|neither)\s+(?:did|was|were|had|has|does|do|is|are)\s+"
    r"(?:\w+\s+)?$", re.IGNORECASE)
_ECHO_AFTER_RE = re.compile(
    r"\s+(?:(?P<same>followed\s+suit|did\s+(?:too|likewise|the\s+same|so|as\s+well)|too\b|"
    r"likewise\b|as\s+well\b)|(?P<opposite>did\s+the\s+opposite|went\s+the\s+other\s+way|"
    r"bucked\s+the\s+trend))", re.IGNORECASE)
# A clause after a break whose subject is a pronoun for the stock ("…, but its shares fell"):
# its move is the nearest name's before it.
_PRONOUN_CLAUSE_RE = re.compile(
    r"[\s,;]*(?:(?:while|but|whereas|although|though|yet|even\s+as)\s+)?"
    r"(?:(?:its|their|the|those|these)\s+(?:shares|stock|stocks)|it|they)\b", re.IGNORECASE)


def _direction_problems(text: str, directions: Mapping[str, int], sources_text: str,
                        strict_groups: bool = False) -> List[str]:
    """DIRECTION when a named holding or group is said to move against its figure in
    `directions` (+1 up, -1 down, 0 flat: then only a flat claim fits); UNGROUNDED when a group
    with no figure is named — in the summary always (`strict_groups`: the model is given only the
    groups with one), in a reason unless its source names the group.

    Names joined by list words (`_joined`: "CRWV, INTC and CRM") are one list. A list takes the
    first move word after it, up to the next name in its clause (`_clause_bounds`) — a word right
    before a later name is that name's ("… fell, pulling down ORCL"); else the move word right
    before it ("pulling down CRWV, INTC and CRM"); else nothing is claimed. A reason's opening
    move word is the mover's own only through that reading: it binds a name only across list
    words, so "Fell along with CRM …" says CRM fell too (round 3 of the 2026-12-13 review: a
    blanket skip of the opening word hid exactly that). Round 3 also: reported speech or a
    possessive after a name (`_REPORTED_RE`) keeps the words after it, up to a comma, from the
    name; "…, and so did CRM" / "CRM followed suit" takes the last move before it (`_ECHO_*_RE`);
    a clause or sentence opening on "its shares" / "it" gives its move to the nearest name
    before it (`_PRONOUN_CLAUSE_RE`). Both read the sentence before when their own sentence has
    none ("Tech stocks fell. CRM did too."; the 2026-12-13 mutation sweep)."""
    out: List[str] = []
    found = _mentions(text, directions)
    spans = _move_spans(text, [lo for lo, _, _ in found])
    bounds = _clause_bounds(text)
    # A move word directly before a name (only list words between) moves that name's list.
    bound_to: Dict[int, int] = {}
    for i, (_, end, _) in enumerate(spans):
        j = next((k for k, (lo, _, _) in enumerate(found) if lo >= end), None)
        if j is not None and _joined(text[end:found[j][0]]):
            bound_to[i] = j
    list_of: List[int] = []
    for k in range(len(found)):
        same = k > 0 and _joined(text[found[k - 1][1]:found[k][0]])
        list_of.append(list_of[-1] if same else k)
    for k, (lo, hi, key) in enumerate(found):
        if key.startswith(GROUP_PREFIX) and key not in directions:
            if strict_groups or not _GROUP_SOURCE[key].search(sources_text):
                out.append(UNGROUNDED)
            continue
        want = directions.get(key)
        if isinstance(want, bool) or want not in (-1, 0, 1):
            continue
        s_lo, s_hi = next(((a, b) for a, b in bounds if a <= lo < b), (0, len(text)))
        members = [n for n in range(len(found)) if list_of[n] == list_of[k]]
        list_lo, list_hi = found[members[0]][0], found[members[-1]][1]
        stop = next((found[n][0] for n in range(members[-1] + 1, len(found))
                     if found[n][0] >= list_hi), s_hi)
        first = list_hi
        if _REPORTED_RE.match(text, list_hi):
            comma = text.find(",", list_hi, s_hi)
            first = comma if comma >= 0 else s_hi
        after = [sp for i, sp in enumerate(spans)
                 if first <= sp[0] < min(stop, s_hi) and i not in bound_to]
        before = [sp for i, sp in enumerate(spans)
                  if s_lo <= sp[0] and sp[1] <= list_lo and i in bound_to
                  and list_of[bound_to[i]] == list_of[k]]
        got = after[0][2] if after else None
        # An echo outranks a move bound across list words: "Chip stocks fell, and CRM did the
        # opposite" says CRM rose (round 3: the bound "fell" read it as CRM falling).
        if got is None:
            echo = _ECHO_AFTER_RE.match(text, list_hi)
            if echo or _ECHO_BEFORE_RE.search(text[:list_lo]):
                # The last move before the name: the sentence before's when its own has none
                # ("Tech stocks fell. CRM did too."; 2026-12-13 mutation sweep: it passed).
                prev = [sp for sp in spans if sp[1] <= list_lo]
                if prev:
                    got = -prev[-1][2] if echo and echo.group("opposite") else prev[-1][2]
        if got is None and before:
            got = before[-1][2]
        if got is not None and got != want:
            out.append(DIRECTION)
    for a, b in bounds:
        if any(a <= lo < b for lo, _, _ in found):
            continue
        pm = _PRONOUN_CLAUSE_RE.match(text, a)
        if pm is None or pm.end() > b or _REPORTED_RE.match(text, pm.end()):
            continue
        move = next((sp for sp in spans if pm.end() <= sp[0] < b), None)
        # The nearest name before the clause, the sentence before's when its own has none
        # ("CRM rose. But its shares fell." / "CRM rose. Its shares fell.": the 2026-12-13
        # mutation sweep; they passed).
        owner = [f for f in found if f[1] <= a]
        if move is None or not owner:
            continue
        want = directions.get(owner[-1][2])
        if not isinstance(want, bool) and want in (-1, 0, 1) and move[2] != want:
            out.append(DIRECTION)
    return out


def _tone(text: str, sources_text: str, names: Sequence[str]) -> bool:
    """TONE: a dramatic or blaming word (`_TONE_RE`) or a blamed person (`_blames_a_name`).
    Round 3 (OB15): a tone word inside a holding's own name ("Rocket Lab", "Rocket Companies",
    the mover's own ticker as written: the 2026-12-13 mutation sweep), or inside a literal frame
    (`_LITERAL_TONE_RE`) whose word the line's own sources use too, is no tone."""
    if _blames_a_name(text, sources_text):
        return True
    excused: List[Tuple[int, int]] = []
    for n in names:  # the mover's ticker, its company names, its group's name: as written
        if isinstance(n, str) and n.strip():
            excused.extend(m.span() for m in re.finditer(
                r"(?<![\w-])" + re.escape(n.strip()) + r"(?![\w-])", text))
    low = sources_text.lower()
    for m in _LITERAL_TONE_RE.finditer(text):
        for t in _TONE_RE.finditer(text, m.start(), m.end()):
            if re.search(r"(?<![\w-])" + re.escape(t.group(0).lower()) + r"(?![\w-])", low):
                excused.append(t.span())
    return any(not any(a <= t.start() and t.end() <= b for a, b in excused)
               for t in _TONE_RE.finditer(text))


def _common(text: str, sources: Sequence[str], outlets: Iterable[str], held: Sequence[str],
            names: Sequence[str], coverage: float,
            directions: Optional[Mapping[str, int]] = None,
            strict_groups: bool = False) -> List[str]:
    sources_text = _norm(" ".join(sources))
    out: List[str] = []
    if _FORECAST_RE.search(text) or _OUTLOOK_RE.search(text):
        out.append(FORECAST)
    if _tone(text, sources_text, names):
        out.append(TONE)
    if (_CALENDAR_RE.search(text) or _MAY_RE.search(text) or _WEEKDAY_ABBR_RE.search(text)
            or _TIME_OF_DAY_RE.search(text)):
        out.append(CALENDAR)
    if _outlet(text, outlets, sources_text.lower(), names):
        out.append(OUTLET)
    if _TOPIC_RE.search(text):
        out.append(TOPIC)
    if _price_action(text):
        out.append(PRICE_ACTION)
    if _HISTORY_RE.search(text):
        out.append(HISTORY)
    if _RELATIVE_RE.search(text):
        out.append(RELATIVE)
    if _FIGURE_RE.search(text):
        out.append(FIGURE)
    out.extend(_advice(text, sources, held))
    if _ungrounded(text, sources, names, held, coverage):
        out.append(UNGROUNDED)
    if _events(text, sources_text):
        out.append(EVENT)
    if directions:
        out.extend(_direction_problems(text, directions, sources_text, strict_groups))
    return out


def _dedupe(codes: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(codes))


def _texts(values: Any) -> List[str]:
    if isinstance(values, str):
        return [values]
    try:
        return [v for v in values if isinstance(v, str)]
    except TypeError:
        return []


def _first_move(text: str) -> int:
    """+1 / -1 for the line's FIRST price-move word (`_move_spans`), 0 when it has none or it
    is a flat claim."""
    spans = _move_spans(text)
    return spans[0][2] if spans else 0


def check_reason(text: object, *, sign: int, sources: Sequence[str],
                 outlets: Iterable[str] = (), held: Sequence[str] = (),
                 names: Sequence[str] = (),
                 directions: Optional[Mapping[str, int]] = None) -> List[str]:
    """Refusal codes for one mover's written reason (empty = it may be shown). `sign` is the move
    as shown (+1 / -1); `sources` the text of the ONE source it was written from; `outlets` the
    outlets of every article offered; `held` the tickers it may name (the mover's, and held
    tickers its source names); `names` other names it may use (the mover's ticker, its group's
    name when that group moved the same way); `directions` the week's figures by name (held
    tickers, `GROUP_PREFIX` keys) for the names it mentions."""
    if not isinstance(text, str) or not text.strip():
        return [SHAPE_EMPTY]
    text = text.strip()
    sources, held, names = _texts(sources), _texts(held), _texts(names)
    out = _shape(text, REASON_MAX_CHARS, 1)
    first = _first_move(text)
    if sign in (1, -1) and first and first != sign:
        out.append(DIRECTION)
    out.extend(_common(text, sources, _texts(outlets), held, names, REASON_COVERAGE,
                       directions))
    return _dedupe(out)


def check_summary(text: object, *, sources: Sequence[str], outlets: Iterable[str] = (),
                  held: Sequence[str] = (), names: Sequence[str] = (),
                  directions: Optional[Mapping[str, int]] = None) -> List[str]:
    """Refusal codes for the Top Movers summary (empty = it may be shown). `sources`: every
    mover's sources and the code-written context lines; `held` the tickers with a weekly
    figure; `directions` those figures and the context groups' (`check_reason`)."""
    if not isinstance(text, str) or not text.strip():
        return [SHAPE_EMPTY]
    text = text.strip()
    sources, held, names = _texts(sources), _texts(held), _texts(names)
    out = _shape(text, SUMMARY_MAX_CHARS, SUMMARY_MAX_SENTENCES)
    out.extend(_common(text, sources, _texts(outlets), held, names, SUMMARY_COVERAGE,
                       directions, strict_groups=True))
    if (_PORTFOLIO_TOTAL_RE.search(text) or _PORTFOLIO_EFFECT_RE.search(text)
            or _PORTFOLIO_STATE_RE.search(text)):
        out.append(PORTFOLIO_TOTAL)
    return _dedupe(out)


_FALLBACK_HINT = "rewrite it in plain neutral words, only from that mover's own sources"


def repair_hint(code: str) -> str:
    """The re-ask's wording for one refusal code (code-owned; never model text). An unknown code
    gets a general line, never nothing."""
    if code in REPAIR_HINTS:
        return REPAIR_HINTS[code]
    return REPAIR_HINTS.get(code.split(":", 1)[0], _FALLBACK_HINT)  # "advice:<code>" → advice
