"""Deterministic trade-action intent classifier for a chat turn.

Answers ONE question: *is the user asking whether to buy / sell / hold / trade
something, or whether something suits them personally?* That is the gate for the
per-answer "educational, not financial advice" note
(``chat_security.finalize_disclaimer``).

WHY THIS EXISTS: the note used to ride on EVERY answer, including "Hi". A disclaimer
on a greeting is how you train people to stop reading disclaimers. It earns its place
on the turn where someone might act on the answer.

NO LLM CALL. Two reasons, both load-bearing:

* Cost + latency — this runs on every turn, on both the streaming and the
  non-streaming path, before the answer can be finalized.
* ``agents/chat_router.route_question`` is the LLM classifier that already exists,
  and it is exactly what must NOT be reused here: it runs on the STREAM path only,
  and it fails OPEN to ``{"specialists": ["general"], "degraded": True}``. Wiring a
  legally-material gate to it would mean a Gemini blip silently drops the disclaimer
  from every trade question.

TUNED ASYMMETRICALLY. A false negative (no disclaimer on a real "should I buy?") is a
compliance miss; a false positive (a disclaimer on a definitional answer) is a mild
cosmetic oddity. When the two conflict, recall on trade intent wins.

ENGLISH ONLY, stated honestly. A Vietnamese "có nên mua không?" will not fire this
gate. Three things bound the damage: the prompt instruction is language-agnostic so
the model still writes its own note, the strip is also English-marker-based so it can
never REMOVE a non-English note, and ``InlineDisclaimerNotice`` is on screen for the
whole conversation. Non-English trade turns degrade to the old fallback, never to
nothing. Adding a language is an additive table, not a redesign.

A SECOND, independent gate lives here too: ``web_ask_kind`` / ``is_web_search_intent`` — did
the user explicitly ask to search the web, look something up or verify / double-check something
("explicit"), or ask for the latest news ("news")? It decides whether chat offers its paid
``web_search`` tool on an ASKED turn and how round 1 is forced (see the section at the bottom of
this file). ``is_market_data_question`` (never answered from the web) and ``web_fallback_topic``
(a closed category label for the automatic tier's shadow log) sit beside it.

Pure, no I/O, never raises.
"""

from __future__ import annotations

import functools
import logging
import re
import time
from typing import Optional

logger = logging.getLogger(__name__)

# ── 1. NEGATIVE MASK — run FIRST, replaces each span with a space ────────────
#
# These are the traps. Finance prose uses buy/sell/hold/short/long/position as
# ORDINARY words far more often than as trade instructions. Masking (rather than a
# negative lookahead per verb) means the span is GONE before stages 2-4 ever see it,
# so "what is short interest in GME?" cannot reach the `\bshort\b` verb at all.
#
# Every entry here is a real false-positive class, most of them features this app
# actually ships (congressional trades, 13F holdings, the Buy/Sell meter). Do not
# prune without re-running the table in tests/test_chat_intent.py.
# `buy` as a corporate / product noun — never "buy back in / into", a person going back in: "Should I buy back
# in?" (2026-12-22). Production's `buy\s?backs?` hid those words too, and `_decides` reads a turn that holds them
# a second time with it (`_MASK_BUY_BACK_RE`).
_BUY_BACK_NOUN = r"buy(?:backs?|\sbacks|\sback(?!\s+in(?:to)?\b))"
# Too late to what everyone else is in on: "the party", "the NVDA rally", "this train", and since 2026-12-23 "the
# wave", "the boom", "the hype", "the ship", "the rocket" (item 3 of the follow-ups). Read as a decision
# (`_STANDALONE_RE`), except for a company's own move, hidden by the mask below.
_TOO_LATE_TO = (
    r"\btoo\s+late\s+(?:to|for)\s+(?:\S{1,20}\s+){0,3}?(?:the|this|that|an?|[\w.$&-]{1,20}['’]s)\s+"
    r"(?:\S{1,20}\s+){0,2}?(?:party|game|trade|rally|run|boat|train|bandwagon|wave|boom|hype|ship|rocket)\b"
)
_MASK_PATTERNS = (
    _BUY_BACK_NOUN, r"share\s+repurchases?",
    r"buy\s+now,?\s+pay\s+later", r"\bbnpl\b",           # Affirm / Klarna business model
    # `short` as a metric, not an action
    r"short\s+interest", r"short[\s-]term", r"short\s+ratio", r"short\s+float",
    r"short\s+squeeze", r"short\s+sell(?:er|ers|ing)", r"days\s+to\s+cover", r"\bshorts\b",
    # `sell` as a research / market noun. A sell-off is the noun when it is joined ("selloff",
    # "sell-off") or plural; a spaced "sell off" is read by `_SELL_OFF_NOUN_MASK_RE` below.
    r"sell[\s-]side", r"sell[\s-]through", r"sell-?offs?\b", r"\bsell\s+offs\b",
    r"oversold", r"overbought",
    r"selling\s+pressure",
    # OTHER PEOPLE'S trades (insider / 13F / congress) — past tense + agent nouns
    r"insider\s+(?:buy|sell)(?:s|ing)?", r"institutional\s+(?:buy|sell)(?:s|ing)?",
    r"\b13f\b", r"\bsold\b", r"\bbought\b", r"\bbuyers?\b", r"\bsellers?\b",
    # `hold` as a noun. NOTE `\bhold\b` does NOT match "holding", so mask only the NOUN
    # forms — never bare "holding", or "should I keep holding AMD?" dies with them.
    r"\bholdings\b", r"(?:top|biggest|largest|major|core|main|portfolio)\s+holdings?",
    r"holding\s+compan(?:y|ies)", r"(?:share|stake)holders?",
    # allocate / long / position as fundamentals vocabulary
    r"capital\s+allocation", r"allocat(?:e|es|ed|ing)\s+capital",
    r"long[\s-]term", r"long[\s-]dated", r"\blongs\b",
    r"(?:market|competitive|cash|net\s+cash|financial|strategic)\s+positions?",
    r"position(?:ing|ed)",
    # the app's OWN deterministic meter + analyst consensus (informational surfaces)
    r"strong\s+buy", r"buy\s+ratings?", r"sell\s+ratings?", r"buy\s*/\s*sell\s+meter",
    r"buy\s+signals?", r"consensus\s+(?:buy|sell|hold)", r"analysts?'?\s+(?:buy|sell|hold)",
    # corporate exit / trim
    r"exit\s+strateg(?:y|ies)", r"\bexited\b",
    r"trim(?:med|ming|s)?\s+(?:costs?|guidance|jobs|staff|workforce|its)",
    # in-app action, not a trade
    r"add(?:s|ed|ing)?\s+to\s+(?:the\s+|my\s+|your\s+)?watchlist",
    # ACCESS / VENUE questions — "where can I buy DOGE?", "how do I invest in SPY?",
    # "which exchanges list SOL?" ask HOW an asset is reached, not WHETHER to buy it.
    # The FRAME ("can I") + VERB ("buy") read as trade intent, so the TestFlight
    # "where can I buy DOGE?" turn got the advice refusal AND the trade disclaimer
    # (2026-09-16, E4). The mask removes the FRAME and, via the lookahead, KEEPS the
    # verb: "where can I buy DOGE, should I?" still trips on its own frame, and
    # "where can I buy DOGE, is it a good buy?" on the standalone. "How much should I
    # invest" is untouched — "much" sits between "how" and the auxiliary.
    # No `you`: `would you buy…` is the advisory frame `_FRAME_RE` exists to catch. And a
    # DECISION TAIL in the same clause keeps the frame — "how do I sell before it drops?",
    # "how do I buy the dip?", "where do I buy in, now or after earnings?" are timing
    # questions wearing access words, and they keep their disclaimer.
    r"\b(?:where|how)\s+(?:can|could|do|does|would)\s+(?:i|we|one|someone)\s+"
    r"(?=(?:buy|purchase|get|trade|invest|acquire|access|sell|own|hold)\b)"
    r"(?![^?.!\n]{0,80}\b(?:before|after|now|today|tonight|tomorrow|dip|dips|drops?|falls?|"
    r"crash(?:es)?|profits?|gains?|losses|tranches?|earnings|calls?|puts?|position|split|"
    r"vs\.?|versus|or\s+wait|timing|when|at\s+what\s+price|at\s+this\s+price)\b)",
    r"\b(?:where|how)\s+to\s+(?=(?:buy|purchase|invest|get|trade|access|sell)\b)"
    r"(?![^?.!\n]{0,80}\b(?:before|after|now|today|tonight|tomorrow|dip|dips|drops?|falls?|"
    r"crash(?:es)?|profits?|gains?|losses|tranches?|earnings|calls?|puts?|position|split|"
    r"vs\.?|versus|or\s+wait|timing|when|at\s+what\s+price|at\s+this\s+price)\b)",
    r"\bwhich\s+(?:exchanges?|platforms?|brokers?|brokerages?|apps?|venues?)\b",
    r"\b(?:on\s+)?what\s+(?:exchanges?|platforms?|brokers?|apps?)\b",
    r"\bwhere\s+(?:is|are|can|could)\s+\S+\s+(?:be\s+)?(?:listed|traded|available|bought|purchased)\b",
    # A COMPANY's own move: "Was Microsoft smart to buy Activision?", "Is Apple too late to invest
    # in AI?" — never "was it / was I", and "Is NVDA safe to buy?" stays the user's question.
    r"\b(?:was|were)\s+(?!(?:it|i|we|this|that|now)\b)(?:\S{1,30}\s+){1,3}(?:smart|wise|right|crazy|dumb|"
    r"stupid|prudent)\s+to\s+(?:buy|sell|hold|own|invest|add)\b",
    r"\b(?:is|are|was|were)\s+(?!(?:it|i|we|this|that|now)\b)\S{1,30}\s+too\s+(?:late|early)\s+to\s+"
    r"(?:invest|add|get\s+into)\b",
    # A company late to a market (2026-12-23, item 8 of the follow-ups): "Was Apple too late to the AI party?", "Is
    # Intel too late to the foundry game?", "Is Bank of America too late to the crypto party?". Only a capitalised
    # name of up to three words: "Am I too late to the Apple party?", "Is it too late to the party?", a ticker ("Is
    # NVDA too late to the party?") and a stock ("Is Apple stock too late to the party?") keep the note.
    r"\b(?:is|are|was|were)\s+(?!(?:it|i|we|this|that|now|they|you)\b)(?-i:[A-Z][a-z][\w&.'’-]{0,29})"
    r"(?:\s+(?:of|&|(?-i:[A-Z][\w&.'’-]{0,29}))){0,2}\s+" + _TOO_LATE_TO,
)
_MASK_RE = re.compile("|".join(_MASK_PATTERNS), re.IGNORECASE)
# The second reading of a turn that buys back in (the review of 2026-12-23). The words left in push a decision
# past the windows production measured it in, "Is selling NVDA now to buy back in at a lower price smart?"
# among them, so such a turn is also read with production's mask; a second reading only adds notes.
_BUY_BACK_IN_RE = re.compile(r"buy\sback(?=\s+in(?:to)?\b)", re.IGNORECASE)
_MASK_BUY_BACK_RE = re.compile(
    "|".join(r"buy\s?backs?" if p == _BUY_BACK_NOUN else p for p in _MASK_PATTERNS), re.IGNORECASE)
# A spaced "sell off" is the noun within two words of an article, a demonstrative or a possessive ("the
# sell off", "a sharp tech sell off"), never right after "to" ("Is now the time to sell off?"). Anywhere
# else it is the verb: "Should I sell off my shares?" asks for a decision, and masking it there hid its
# only verb (2026-12-22). Only the two words are replaced, after every other mask, so the text the
# 60-character windows measure stays the same: "What does the ongoing chip sell off after the CPI print
# this week mean? Time to sell?" keeps its note.
_SELL_OFF_NOUN_MASK_RE = re.compile(
    r"(\b(?:an?|the|this|that|these|those|any|another|its|their|his|her|our|your|no)\s+"
    r"(?:[\w'’&.-]{1,40}\s+){0,2}?)(?<!\bto\s)sell\s+off\b",
    re.IGNORECASE,
)


# ── 1b. PURE FACTS — hidden only when the WHOLE turn is one (2026-12-22) ─────
# A look back at a pick ("Was NVDA a better buy than AMD last year?") and a lookup of what OTHERS own ("Can I
# see what hedge funds own?") ask for a fact, yet hold the verb ("buy", "own") production read a decision
# through. They are hidden only when the turn is that one fact and nothing else, read as a WHITELIST: a lead-in
# from a closed list, the phrase, then for a look back only "than <names>" and closed past periods, for a
# lookup only the names it is about. Anything else keeps production's note, so a word the list never thought
# of costs a line of text, never the note: "Should I switch? Was NVDA a better buy…", "…last year, too late?",
# "…last year 现在呢?", "…than AMD for me last year?", "Was NVDA a better buy than AMD?" (no closed period),
# "Can I see what hedge funds own and copy them?" (the second pass's review, which replaced a reading of what
# asks more after a fact: every round of it missed a word).
# Who a lookup is about, and how they own it: "which hedge funds still own".
_FACT_HOLDERS = (
    "funds", "institutions", "insiders", "investors", "managers", "whales", "billionaires", "politicians", "they",
    "others", "people", "banks", "analysts", "members", "executives", "founders", "shareholders", "holders", "etfs",
    "pensions", "endowments", "firms", "companies", "families")
_FACT_HOLDER_ADVERBS = ("still", "already", "actually", "really", "collectively", "all", "even", "together", "jointly")
_FACT_MASK_RE = re.compile("|".join((
    # A look back at a pick of one to five names (`_plain_names`): never "Was just thinking NVDA a better buy?",
    # where the pick is the user's own. "wondering" is skipped, so "I was wondering, was NVDA a better buy…" reads
    # its second "was".
    r"\b(?:was|were|wasn['’]t|weren['’]t)\s+"
    r"(?P<pick>(?:(?!wondering\b)\S{1,30}\s+){1,5}?)"
    r"(?:a|the)\s+better\s+(?:buy|investment|bet)\b",
    # What OTHERS own, looked up, never "Should I copy what insiders own?" or "Should I worry that hedge funds
    # own so much NVDA?": the lead-in decides that (`_LOOKUP_LEAD_RE`), and the words before the holders come
    # from a closed list (`_lookup_slot_ok`).
    r"\b(?:know|see|check)\s+(?P<lookup>(?:(?:if|whether|what|which|how\s+much)\s+)?"
    r"(?:\S{1,30}\s+){0,3}?(?:" + "|".join(_FACT_HOLDERS) + r")"
    r"(?:\s+(?:" + "|".join(_FACT_HOLDER_ADVERBS) + r"))?)\s+own\b",
)), re.IGNORECASE)
# The lead-ins: a few fillers ("So,", "Hmm…", "Honestly,", "Looking back,"), "I was wondering", and for a look
# back "can you tell me"; for a lookup also "can / could I / we", "do / did we", "would you", "I want /
# need to" and "where / how can / do / could I", the frames production read a decision through. After any other
# ("may I", "can you", "let me", "please") production showed no note, so there is none to take out. Never
# "should I", never a sentence before the fact.
_FACT_FILLER = (r"(?:so|ok(?:ay)?|and|also|well|hmm+|hey|hi|btw|just\s+curious|out\s+of\s+curiosity|honestly|"
                r"looking\s+back|in\s+hindsight|in\s+retrospect|historically|quick\s+question|question|curious)")
_FACT_SEP = r"[\s,:;.!—–-]*"
_FACT_LEAD = (r"\s*(?:" + _FACT_FILLER + r"\b" + _FACT_SEP + r"){0,3}"
              r"(?:(?:(?:i\s+)?(?:was\s+)?wonder(?:ing)?|i['’]?m\s+(?:just\s+)?curious|just\s+wondering)"
              + _FACT_SEP + r")?")
_LOOK_BACK_LEAD_RE = re.compile(
    _FACT_LEAD + r"(?:(?:can|could)\s+you\s+tell\s+me" + _FACT_SEP + r")?", re.IGNORECASE)
_LOOKUP_LEAD_RE = re.compile(
    _FACT_LEAD + r"(?:(?:can|could)\s+(?:i|we)\s+|(?:do|did)\s+we\s+|would\s+you\s+|i\s+(?:want|need)\s+to\s+|"
    r"(?:where|how)\s+(?:can|do|could)\s+i\s+)?", re.IGNORECASE)


def _years_through(last: int) -> str:
    """A pattern for each year from 1900 through `last` (2000-2099), and for each decade that has ended."""
    tens, units = divmod(last - 2000, 10)
    years = [r"19\d\d"] + ([r"20[0-%d]\d" % (tens - 1)] if tens else []) + [r"20%d[0-%d]" % (tens, units)]
    decades = (last + 1) // 10 - 1 - 200                      # the last decade that has ended, as 0 = the 2000s
    years.append(r"19\d0s" + (r"|20[0-%d]0s" % decades if decades >= 0 else ""))
    return "(?:" + "|".join(years) + ")"


# A CLOSED past period: one that has ended ("last year", "in 2020", "in 2020–2022", "over the last 5 years",
# "two years ago", "back then", "in hindsight", "during COVID", "in the 2010s"). Never one still running or to
# come: "this year", "so far", "YTD", "since 2020", "in <this year>", "in the 2020s", "next year" (2026-12-22).
# The years are read at import: a process started in January reads the year just ended as closed. History replay
# (`endpoints/chat.py`) keeps the decision an answer was shown with (`rich_content.advice_note`); only a legacy row
# with none is re-read with the years of the day it runs. Never "after" an
# event, a span that runs to now, nor "over the year / month" or "0 weeks ago" (the review of 2026-12-23).
_CLOSED_YEAR = _years_through(time.gmtime().tm_year - 1)
_FACT_N = r"(?:[1-9]\d{0,2}|a|one|two|three|four|five|six|seven|eight|nine|ten|twenty|few|couple(?:\s+of)?|several)"
_FACT_UNIT = r"(?:years?|quarters?|months?|weeks?|decades?|cycles?|yrs?)"
_CLOSED_PERIOD_RE = re.compile(r"(?:" + "|".join((
    # an event first: "during the 2008 financial crisis" is one period, never "during the 2008" and more
    r"(?:during|(?:back\s+)?in|through|before)\s+(?:covid|the\s+pandemic|the\s+(?:2008\s+)?financial\s+crisis|"
    r"the\s+dot-?com\s+(?:bubble|crash|era)|the\s+great\s+recession)",
    r"(?:(?:in|over|during|for|across|throughout|through)\s+)?(?:the\s+)?(?:last|past|previous|prior)\s+(?:"
    + _FACT_N + r"\s+)?" + _FACT_UNIT,
    r"that\s+" + _FACT_UNIT,
    r"(?:(?:back\s+)?in|during|for|throughout|over|across|by|through|as\s+of)\s+(?:the\s+)?(?:year\s+)?(?:"
    + _CLOSED_YEAR + r"(?:[-–—]" + _CLOSED_YEAR + r"|\s+(?:to|and)\s+" + _CLOSED_YEAR + r")?"
    r"|Q[1-4]\s+" + _CLOSED_YEAR + r")",
    r"over\s+(?:" + _FACT_N + r"\s+" + _FACT_UNIT + r"|the\s+(?:decade|cycle)s?)",
    _FACT_N + r"\s+" + _FACT_UNIT + r"\s+ago",
    r"(?:from|between)\s+" + _CLOSED_YEAR + r"\s+(?:to|until|through|and)\s+" + _CLOSED_YEAR,
    r"back\s+then|at\s+the\s+time|in\s+hindsight|in\s+retrospect|historically|looking\s+back",
)) + r")\b", re.IGNORECASE)
# Never inside a pure fact: any character but a letter, a digit, a space and the few a name or a year range holds
# (& . ' ’ % $ - – —), a line break, any character of a script beyond Latin (\u2028 and \u2029 among them: the
# gate cannot read another language, "…last year 现在呢?"), a run of dots, a "." that ends a sentence or opens
# the next with no space ("…own NVDA.Copy them?"), or a spaced dash. A list of the marks that end a clause missed
# one each round (2026-12-22): this one cannot.
_FACT_CLAUSE_MARK_RE = re.compile(
    r"[^\w\s&.'’%$–—-]|[\n\r\v\f\x85]|[^\x00-\u024f’–—]|\.{2,}|\.(?=\s|$)|(?<=[A-Za-z]{2})\.(?=[A-Z][a-z])"
    r"|\s[-–—]|[-–—]\s")
# The marks that may close a turn without asking more, ASCII, full-width and other Unicode, with the spaces
# around them: "…last year?", "…last year？", "…last year。".
_CLOSING_MARKS = " \t\r\n\v\f\u2028\u2029\u3000\u00a0?.!？！。…‽⁇⁈⁉‼⸮﹖﹗．｡؟"
_FACT_SPACES_RE = re.compile(r"\s*")
_FACT_THAN_RE = re.compile(r"than\s+", re.IGNORECASE)
_FACT_NAME_RE = re.compile(r"\$?[A-Za-z0-9][\w&.'’%-]{0,29}(?=\s|$)")
_FACT_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")
_FACT_LOOKUP_OBJECT_RE = re.compile(
    r"(?:(?:the\s+)?most\s+)?(?:(?:shares|stakes|positions)\s+(?:of|in)\s+)?", re.IGNORECASE)
# The words that make a fact a decision, an opinion asked, a time that is now or later, or the user's own
# situation: never a name in a pure fact, in any case and as any part of a word ("NOW", "TODAY'S", "NVDA.copy"):
# a trade verb, a modal, a pronoun, a question word, an opinion, a preposition, the user's own situation, a word
# that tells of a thought, and "now" or "today" in a few more languages (the review of 2026-12-23). A word
# that only adds a mark to a listed word of three letters or more needs no line: "what's" and "you'd" are read
# by "what" and "you" (`_fact_not_a_name`).
_FACT_NOT_A_NAME = frozenset("""
buy buying bought sell selling sold hold holding held short shorting trim trimming dump dumping exit exiting add
adding switch switching swap swapping rotate rotating copy copying follow following mirror mirroring keep keeping
get getting invest investing load loading accumulate accumulating average averaging dca hodl pick picking choose
choosing own owning enter entering move moving hedging trade trading
should would could can will do does did may might must now today rn currently or but then so also plus i i'm i've
i'd im ive id me my mine we we're we've us our you your ur u ya worth time instead
is are isn't aren't was were shall gonna wanna need needs what which how why when where who whom here still yet
and if whether vs versus these this current going forward future next coming upcoming ahead soon later tomorrow
lately recently anymore nowadays ytd rather better best it'd that's think thinking thoughts opinion
opinions view views verdict agree imo imho right correct true wrong please pls plz advise help tell long
for to in into as with without on at by from per via after before since until till over under during about like
across through throughout between given assuming against toward towards within while because unless once despite
amid compared relative due thanks
retire retired retiree retirees retirement ira roth 401k beginner beginners account accounts kid kids income
wondering curious hoping asking
atm todays rightnow mtd qtd moment considering eyeing leaning planning debating mulling weighing contemplating
told saying said
late early tmrw tmr eoy eom eow ntm present tonight wait tail piggyback ath ttm tmw btd wtd
good bad smart wise safe risky yolo idea ok okay fomo cheap pricey dear solid legit sound fair bet play move
call calls puts entry dip ape jump bail cut grab scoop snap nab score pause sit skip pass join ride go stay stick
flip tank moon pump crash rally rip run fade avoid ignore watch snag snagging grabbing scooping yeet too
i'll we'll they'll it'll we'd they'd
compro compra comprar vendo vende vender kaufen verkaufen acheter vendre comprare vendere kopen verkopen
beli jual mua ban
ahora ahorita hoy maintenant aujourd'hui jetzt heute agora hoje adesso ora oggi teraz sekarang ngayon abhi aaj
idag vandaag nå dzisiaj dziś teď dnes bugün nun tänään
dips drop drops selloff selloffs rallies crashes bubble bubbles boom booms correction corrections pullback pullbacks
rebound rebounds recovery mania panic split splits runup recent latest newest ongoing post pre mid presently tonite
january february march april june july august september october november december
monday tuesday wednesday thursday friday saturday sunday weekend christmas xmas halloween thanksgiving easter
holiday holidays santa asap eventually
undervalued overvalued bargain bargains steal bullish bearish upside downside opportunity opportunities advice
recommend recommendation recommendations suggestion suggestions ideas rec btfd ditch purchase acquire
unload offload liquidate hedge replicate clone mimic emulate copycat shadow frontrun
tday 2day 2nite 2morrow nowish hemen acum
benta selge vends kauf kaufe kupić sprzedać bán köpa sälja kjøpe købe sælge achète
""".split())
# A word in lower case stands as a name in a look back only from this closed list (the review of 2026-12-23):
# "Were bonds a better investment than stocks last year?", "…than the S&P 500…", "…than a basket of chips…".
# Any other ("than todays?", "than atm?", "than ahora?", "than post-split?", a typo of a word for now) keeps
# production's note, and so does a ticker typed in lower case: "was nvda a better buy than amd last year?".
_FACT_LOWER_NAMES = frozenset("""
the a an of
stock stocks share shares equity equities bond bonds treasury treasuries gold silver oil cash bitcoin btc ether
ethereum eth crypto real estate reit reits housing commodity commodities index indexes indices fund funds etf etfs
portfolio portfolios basket chips class market markets sector sectors savings broad broader overall whole
""".split())
# The words a lookup may hold before its holders (the review of 2026-12-23): what it asks, an article or a closed
# modifier, "of" and "and", the holders and how they own, or a capitalised name ("Can I see which of the big
# funds own NVDA?", "…what hedge funds and insiders own?", "…what Cathie Wood's funds own?").
# Any other keeps production's note: "Can I see good investments that funds own?", "Can I see and replicate what
# billionaires own?", "I want to know whether to unload since insiders own TSLA".
_FACT_LOOKUP_SLOT = frozenset("""
about that if whether what which how much the a an any some other all most many big top largest major famous
notable hedge fund mutual index pension sovereign wealth institutional retail activist of and
""".split() + list(_FACT_HOLDERS) + list(_FACT_HOLDER_ADVERBS))
_FACT_JOINER_RE = re.compile(r"[.&'’%-]+")
# The letters re.IGNORECASE reads as ASCII ones ("thıs" as "this"), which the word lists cannot: a turn that
# holds one is read whole, as production read it (the review of 2026-12-23).
_FACT_FOLDED_LETTERS = frozenset("İıſ\u212a")


# A year with its period's shorthand in front: "FY26", "Q4'26", "1H26", and since 2026-12-23 (item 1 of the
# follow-ups) "4Q26", "CY27", "YE26", "EOY26".
_FACT_OPEN_YEAR_RE = re.compile(r"(?<!\d)(20\d\d)(?!\d)|(?i:fy|cy|q[1-4]|[1-4]q|[12]h|h[12]|ye|eoy)['’]?(\d\d)(?!\d)")
_FACT_BARE_PERIOD_RE = re.compile(r"(?:q[1-4]|[1-4]q|h[12]|[12]h|fy)", re.IGNORECASE)
# An estimate is never a closed period: "26E", "2026E", "FY27E" (item 1 of the follow-ups).
_FACT_ESTIMATE_RE = re.compile(r"(?:fy|cy|q[1-4]|[1-4]q|[12]h|h[12])?(?:20)?\d\de", re.IGNORECASE)
_FACT_LAST_CLOSED_YEAR = time.gmtime().tm_year - 1
# A word glued to a ticker, read as the word it is: "NVDAsell", "TSLArn", "BRK.BNow" (the review of 2026-12-23).
_FACT_GLUED_RE = re.compile(r"[A-Z0-9]{2,}[a-z]{2,}")


def _fact_open_period(token: str) -> bool:
    """Whether `token` names a year that has not closed ("2026", "FY2026", "FY27", "4Q26"), a quarter, half or fiscal
    year with no year ("Q4") or an estimate ("26E"): never a name in a look back (the review of 2026-12-23)."""
    if _FACT_BARE_PERIOD_RE.fullmatch(token) or _FACT_ESTIMATE_RE.fullmatch(token):
        return True
    return any(int(m.group(1) or "20" + m.group(2)) > _FACT_LAST_CLOSED_YEAR
               for m in _FACT_OPEN_YEAR_RE.finditer(token))


def _fact_glued(part: str) -> bool:
    """Whether `part` holds a listed word glued to capitals or a figure: "NVDAsell" ("sell"), "BNow" ("Now"),
    "NVDA2sell" ("sell")."""
    return any(m.group(0).lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789").lower() in _FACT_NOT_A_NAME
               or m.group(0)[len(m.group(0).rstrip("abcdefghijklmnopqrstuvwxyz")) - 1:].lower() in _FACT_NOT_A_NAME
               for m in _FACT_GLUED_RE.finditer(part))


def _fact_not_a_name(token: str) -> bool:
    """Whether `token`, or a part of it joined to another ("NVDA.copy", "today's"), is a word a pure fact never
    holds as a name. A name never holds "_" ("NVDA_SO"). A part of one or two capitals is an initial, a class or an
    exchange ("AT&T", "U.S.", "BRK.B", "RY.TO") only when nothing but "." or "&" stands right before it: after any
    other mark it is a listed word ("AMD-RN", "NVDA%ME", "NVDA'OR"). A year still running or to come is never a name,
    nor a word glued to a ticker or a figure ("NVDAsell", "NVDA2sell"), nor a price ("$100K", "$180": item 1 of the
    follow-ups)."""
    parts = _FACT_JOINER_RE.split(token)
    joiners = [""] + _FACT_JOINER_RE.findall(token)  # joiners[i] stands right before parts[i]
    if "_" in token or (token[:1] == "$" and token[1:2].isdigit()):
        return True
    return token.lower().replace("’", "'") in _FACT_NOT_A_NAME or any(
        _fact_open_period(part) or _fact_glued(part) or (
            part.lower() in _FACT_NOT_A_NAME
            and not (part.isupper() and len(part) <= 2 and not set(joiner) - set(".&")))
        for part, joiner in zip(parts, joiners))


def _lower_case(token: str) -> bool:
    """Whether `token` holds a letter and no capital: "nvda", "2day", "$amd"."""
    return any(c.isalpha() for c in token) and not any(c.isupper() for c in token)


def _fact_name(token: str) -> bool:
    """Whether `token` stands as a name in a look back: a ticker, a capitalised word or a figure, or a word in
    lower case from `_FACT_LOWER_NAMES`, never a word `_fact_not_a_name` refuses."""
    return not _fact_not_a_name(token) and (not _lower_case(token) or token.lower() in _FACT_LOWER_NAMES)


def _plain_names(text: str, after_than: bool) -> Optional[bool]:
    """Whether `text` holds a closed past period, or None when it holds anything but names and such periods. In
    a look back's tail each run of names follows "than" ("than AMD last year"), at most four names to a run."""
    pos, n, period = _FACT_SPACES_RE.match(text).end(), len(text), False
    while pos < n:
        closed = _CLOSED_PERIOD_RE.match(text, pos)
        if closed:
            pos, period = _FACT_SPACES_RE.match(text, closed.end()).end(), True
            continue
        if after_than:
            than = _FACT_THAN_RE.match(text, pos)
            if than is None:
                return None
            pos = than.end()
        names = 0
        while names < 4 and pos < n and not _CLOSED_PERIOD_RE.match(text, pos):
            name = _FACT_NAME_RE.match(text, pos)
            if name is None or not _fact_name(name.group(0)):
                break
            pos, names = _FACT_SPACES_RE.match(text, name.end()).end(), names + 1
        if names == 0:
            return None
    return period


def _lookup_slot_ok(lookup: str) -> bool:
    """Whether every word of a lookup up to "own" is one `_FACT_LOOKUP_SLOT` lists or a capitalised name, and
    "hedge" only names the funds: never "Can I check and hedge what funds own?" (the review of 2026-12-23), but
    "…what hedge fund managers own?" (item 1 of the follow-ups)."""
    words = lookup.split()
    return all((word.lower() in _FACT_LOOKUP_SLOT and (word.lower() != "hedge" or after.lower() in ("fund", "funds")))
               or (any(c.isupper() for c in word) and not _fact_not_a_name(word))
               for word, after in zip(words, words[1:] + [""]))


# A ticker as typed: "NVDA", "$amd", "BRK.B", "BF-B". A lookup about a ticker names only tickers (the review of
# 2026-12-23): "own NVDA AMD AAPL MSFT?", never "own AMD Snag?" or "own NVDA Too late?".
_FACT_TICKER_RE = re.compile(r"\$[A-Za-z]{1,5}|[A-Z]{1,5}(?:[.-][A-Z]{1,2})?")


def _lookup_object_ok(tail: str, lookup: str) -> bool:
    """A lookup's tail is empty, or, when the lookup did not ask "what", the names it is about: "NVDA", "the
    most NVDA", "shares of Apple". A name is a ticker or a capitalised word, a figure, or a short lower-case
    word ("nvda"). At most one name is in lower case, and it stands alone ("own nvda?") unless it is "of" or
    "the" joining names ("Bank of America"): never "own back up the truck" or "own NVDA smart?". An object
    that opens with a ticker names only tickers: never "own AMD Snag?" (the reviews of 2026-12-23). Each rule
    only refuses more than the one before it, so a lookup it refuses keeps production's note."""
    tail = tail.strip()
    if not tail:
        return True
    if any(w.group(0).lower() == "what" for w in _FACT_WORD_RE.finditer(lookup)):
        return False
    names = tail[_FACT_LOOKUP_OBJECT_RE.match(tail).end():].split()
    lower = [t for t in names if _lower_case(t) and t.lower() not in ("of", "the")]
    tickers = [_FACT_TICKER_RE.fullmatch(t) is not None for t in names]
    return (0 < len(names) <= 4 and sum(map(_lower_case, names)) <= 1 and (len(names) == 1 or not lower)
            and (not tickers[0] or all(tickers))) and all(
        _FACT_NAME_RE.fullmatch(t) and not _fact_not_a_name(t)
        and (t.startswith("$") or any(c.isupper() for c in t) or t[0].isdigit() or (t.isalpha() and len(t) <= 5))
        for t in names)


def _pure_fact(text: str) -> Optional[re.Match]:
    """The fact phrase of `text` when the WHOLE turn is that one pure fact, else None (2026-12-22). Only the first
    fact phrase is read: a second can stand only in the first one's tail, which holds nothing but names and closed
    periods. Its group "pick" is set for a look back, "lookup" for a lookup."""
    # A turn with no word that opens in lower case (all capitals, Title Case) is read whole: no capital tells a
    # name in it ("CAN I SEE WHICH FUNDS OWN NVDA GOOD IDEA", the review of 2026-12-23).
    if not _FACT_FOLDED_LETTERS.isdisjoint(text) or not any(
            w.group(0)[0].islower() for w in _FACT_WORD_RE.finditer(text)):
        return None
    fact = _FACT_MASK_RE.search(text)
    if fact is None:
        return None
    prefix, tail = text[:fact.start()], text.rstrip(_CLOSING_MARKS)[fact.end():]
    if _FACT_CLAUSE_MARK_RE.search(fact.group(0)) or _FACT_CLAUSE_MARK_RE.search(tail):
        return None
    if fact.group("pick") is not None:
        in_pick, in_tail = _plain_names(fact.group("pick"), False), _plain_names(tail, True)
        pure = (_LOOK_BACK_LEAD_RE.fullmatch(prefix) is not None and in_pick is not None and in_tail is not None
                and (in_pick or in_tail or _CLOSED_PERIOD_RE.search(prefix) is not None))
    else:
        lookup = fact.group("lookup")
        pure = (_LOOKUP_LEAD_RE.fullmatch(prefix) is not None and _lookup_slot_ok(lookup)
                and _lookup_object_ok(tail, lookup))
    return fact if pure else None


def _mask_facts(text: str) -> str:
    """`text` with its fact phrase hidden when the WHOLE turn is that one pure fact (`_pure_fact`), else `text`."""
    fact = _pure_fact(text)
    return text if fact is None else text[:fact.start()] + " " + text[fact.end():]


def _mask(text: str, facts: bool = True, buy_back_in: bool = False) -> str:
    """`text` with every trap hidden. `facts=False` leaves a pure fact in place, for a part of a turn: only a
    WHOLE turn is one (the review of 2026-12-23). `buy_back_in` hides "buy back" as production did."""
    traps = _MASK_BUY_BACK_RE if buy_back_in else _MASK_RE
    return _SELL_OFF_NOUN_MASK_RE.sub(
        lambda m: m.group(1) + " ", traps.sub(" ", _mask_facts(text) if facts else text))

# ── 2. DEFINITIONAL SUPPRESSOR ───────────────────────────────────────────────
# "What does 'take profit' mean?" is a vocabulary lesson, not a decision. Only
# suppresses when there is NO first-person pronoun, so "explain whether I should buy
# AAPL" still classifies as trade intent, and no "you" outside "what do you mean": "Define a covered
# call, would you sell one?" asks for a decision. Only the definition's own clause is dropped; the rest
# of the turn is read like any turn (`_after_definitions`): "Explain the P/E ratio. Is AAPL a buy?" and
# "What does the CPI print mean? Is NVDA a buy?" keep their note (2026-12-22).
# The openers are production's, and stay so: a turn opened by "What's the difference between …" or by
# "And / So / But" and a definition is read whole. Reading those as definitions hid the decision in
# "What's the difference between VOO and VTI—is VOO a buy?" and "So what does that mean, sell or hold?"
# (2026-12-22): a missed note is a compliance miss, an extra one only a line of text. A turn opened by
# "Explain whether / if …" is read whole too (`_VERDICT_OPENER_RE`).
_DEFINITIONAL_RE = re.compile(
    r"^\W*(?:explain\b|define\b|meaning\s+of\b|difference\s+between\b"
    r"|what\s+does\b(?=.{0,60}\bmean)|what\s+do\b(?=.{0,60}\bmean))",
    re.IGNORECASE,
)
_FIRST_PERSON_RE = re.compile(
    r"(?:^|\W)(?:i|i'm|i've|im|ive|my|mine|we|our|us|me)(?:\W|$)", re.IGNORECASE
)
_SECOND_PERSON_RE = re.compile(r"(?:^|\W)(?:you|u(?!\.\w)|ya)(?:['’](?:d|re|ll|ve))?\b(?!\s{0,3}mean\b)", re.IGNORECASE)
# Where a clause ends (production's): a sentence mark or a run of them ("??", "?\n"; never a colon: "Define:
# take profit"), a spaced dash, a comma before a new question ("…, and is VOO a buy?", "…, buy or sell?") or
# "and" before one ("… and which is the better buy?"). Never "and" before a trade word: "the difference
# between buy and hold" is one clause. Since 2026-12-23 (item 4 of the follow-ups) a comma ends one before the
# other decisions too, as it did before "buy": "Explain RSI, pick NVDA?", "Define P/E, too late?", "Explain RSI,
# still worth it?", "Explain switching costs, make the switch?".
_CLAUSE_END_PATTERN = (
    r"[?!.;\n]+|\s[-–—]{1,2}\s"
    r"|,\s{0,3}(?=(?:and|but|so|or|is|are|should|would|could|can|do|does|which|what|how|when|worth|time|buy|"
    r"sell|hold|short|trim|pick|switch|make|too|good|still)\b)"
    r"|\s(?:and|but|so)\s+(?=(?:is|are|should|would|could|can|which|worth)\b)"
)
_CLAUSE_END_RE = re.compile(_CLAUSE_END_PATTERN, re.IGNORECASE)
# … and a second reading, read beside it (2026-12-22): a colon ends a clause too, before a question's own first
# word ("Explain RSI: is it time to sell?", which production read as one definition). Each reading may find the
# decision the other misses: production's finds "Explain RSI: when is it overbought - sell?" and the fifth
# clause of "Define: what does EPS mean? Explain P/E. Explain PEG. Define beta. Is NVDA a buy?" (the second
# pass's review), so the gate asks both and keeps the note when either finds one.
_COLON_CLAUSE_END_RE = re.compile(
    _CLAUSE_END_PATTERN
    + r"|:\s{0,3}(?=(?:is|are|should|would|could|can|do|does|did|will|which|what|how|when|worth|time)\b)",
    re.IGNORECASE,
)
_DEFINITION_CLAUSES_MAX = 4
# A clause's opener is read in its first 160 characters, masked on their own: masking the whole rest
# once per clause cost a 4,000-character turn six masks (2026-12-22).
_DEFINITION_HEAD_CHARS = 160


def _after_definitions(text: str, clause_end: re.Pattern = _CLAUSE_END_RE, buy_back_in: bool = False) -> Optional[str]:
    """What follows a turn's leading definitional clauses (at most four), or None when nothing does."""
    rest = text
    for _ in range(_DEFINITION_CLAUSES_MAX):
        end = clause_end.search(rest)
        if end is None:
            return None
        rest = rest[end.end():]
        head = rest.lstrip(" \t\r\n?!.;:,")
        if not head:
            return None
        if not _DEFINITIONAL_RE.match(_mask(head[:_DEFINITION_HEAD_CHARS], facts=False, buy_back_in=buy_back_in)):
            return rest
    return None


def _not_after(phrases, gap: str = r"\s") -> str:
    """Negative lookbehinds for whole phrases ending one space before the match (right at it with
    `gap=""`): Python's lookbehind is fixed-width, so the phrases are grouped by length."""
    by_len = {}
    for p in phrases:
        by_len.setdefault(len(p), []).append(re.escape(p))
    return "".join(r"(?<!\b(?:" + "|".join(sorted(ps)) + r")" + gap + ")" for _, ps in sorted(by_len.items()))


# "buy", never "buy back" (a company's buyback), but "buy back in / into" is a person going back in
# (2026-12-22). On masked text the mask has already hidden a one-space "buy back"; this guards wider
# spacing there, and every spacing on the unmasked text the bare decisions read.
_BUY_NOT_BACK = r"buy\b(?!\s+back\b(?!\s+in(?:to)?\b))"

# ── 3. ADVISORY FRAME — "is this about MY decision?" ─────────────────────────
_FRAME_RE = re.compile("|".join((
    r"\b(?:should|shall|must|ought|can|could|would|do|did|will)\s+(?:i|we)\b",
    r"\bwould\s+you\b", r"\bwhat\s+would\s+you\s+do\b",
    r"\bi(?:'m|\s+am)\s+(?:thinking|planning|considering|looking|tempted|about)\b",
    r"\bi\s+(?:want|plan|intend|need)\s+to\b",
    r"\bthinking\s+(?:of|about)\b",
    r"\bis\s+(?:it|this|that|now|\w+)\s+(?:a\s+)?good\s+(?:time|buy|entry|moment)\b",
    r"\bgood\s+time\s+to\b", r"\btime\s+to\b",
    # 2026-12-22: "Is it time for me to sell?", "Is today the day to sell?", "Is this the moment to sell?",
    # "Is $150 a good price to buy?", "Is this a sell-off I should buy?" — never a company's buyback. "A good
    # opportunity to" is read with the "is X a …" forms, so "Was this a good opportunity to buy?" stays a look back.
    r"\btime\s+for\s+(?:me|us)\s+to\b", r"\b(?:moment|day|week|month)\s+to\b",
    # "buy back" / "buy-back" with one space run on each side of the dash, never two in a row: a turn
    # of "good price to buy" and 4,000 spaces cost 31 ms (2026-12-22).
    r"\b(?:good|great|right|better|best|ideal|fair|attractive)\s+(?:price|level|point|spot|place)\s+to\b"
    r"(?!\s+buy(?:\s*-\s*|\s*)backs?\b(?!\s+in(?:to)?\b))",
    r"\b(?:i|we)\s+(?:should|ought\s+to|must)\b",
    # Your view asked inside a request (2026-12-22): "Explain whether you would buy AAPL here", "Tell me if
    # you'd sell TSLA now".
    r"\b(?:whether|if)\s+(?:you|u)(?:\s+(?:would|should|will|could|might)|['’]d)\b",
    r"\bworth\s+(?:buying|selling|holding|shorting|adding|owning|investing|a\s+buy)\b",
    r"\bwhen\s+(?:to|should\s+i|do\s+i)\b",
    r"\bhow\s+(?:much|many)\s+(?:should|shares\s+should|do\s+i)\b",
    r"\bmy\s+(?:position|stake|shares|lot|cost\s+basis|entry)\b",
    r"\bhelp\s+me\s+decide\b",
)), re.IGNORECASE)

# ── 4. TRADE VERB — "about buying/selling what?" ─────────────────────────────
# "average down", never the Dow's own name: "What would drag the Dow Jones Industrial Average down?"
# is a forecast, while "Should I average down on the Dow Jones Industrial Average?" keeps its verb. The
# lookbehinds are production's, and so is the note on the name's "Average down" at three spaces or more: hiding
# that word also hid it from "Should I let the industrial holdings average down?" once "holdings" was masked
# (the review of 2026-12-23).
_AVERAGE_DOWN = r"(?<!industrial\s)(?<!industrial\s\s)\baverage\s+down\b"
_VERB_PATTERNS = (
    r"\bbuy(?:ing)?\b", r"\bsell(?:ing)?\b", r"\bhold\b", r"\bshort(?:ing)?\b",
    r"\btrim(?:ming)?\b", r"\bdump(?:ing)?\b", r"\bexit(?:ing)?\b", r"\binvest(?:ing)?\b",
    r"\ballocate\b", r"\bposition\b", r"\bstake\b", r"\bentry\b", r"\bown\b",
    r"\bpurchase\b", r"\bacquire\b",
    # "keep" alone is far too weak ("should I keep reading?") — bind it to an object.
    r"\bkeep\s+(?:holding|owning|it|them|my|the\s+\w+)\b",
    r"\bget\s+(?:in|out)\b", _AVERAGE_DOWN, r"\bdouble\s+down\b", r"\bload\s+up\b",
    r"\btake\s+profits?\b", r"\bcut\s+(?:my\s+)?losses\b", r"\bgo\s+long\b",
    r"\badd\s+(?:to|more)\b", r"\bstop\s+loss\b",
    # Decisions said another way (2026-12-22): "Should I cash out?", "Should I bail on TSLA?", "Should I stay
    # put?", "Should I take my money out?", "Should I add?", "Should I hedge?", "Should I DCA into VOO?",
    # "Should I accumulate?", "Should I enter now?". Production missed each; after a market sell-off it
    # read some of them only through "sell off" itself. Never "bail out the banks", never "hedge funds".
    r"\bcash\s+out\b", r"\bbail\b(?!\s+out\s+(?!of\b)\w)", r"\bstay\s+(?:put|invested|the\s+course|long)\b",
    r"\bstay\s+in\s{0,3}(?:[?.!,]|$)",
    r"\btake\s+(?:my\s+|our\s+|some\s+)?(?:money|cash|chips|gains?)\s+(?:out|off)\b",
    r"\btake\s+(?:some\s+|it\s+|money\s+|chips\s+)?off\s+the\s+table\b",
    r"\bsit\s+tight\b", r"\bride\s+(?:it|this)\s+out\b", r"\bgo\s+(?:to|into)\s+cash\b",
    r"\badd\s{0,3}(?:[?.!,]|$)",
    r"\badd\s+(?:here|now|today|some|again|on\s+(?:the\s+)?(?:dips?|weakness|pullbacks?|drops?|this))\b",
    r"\bhedge\b(?!\s+funds?\b)", r"\bdca\b", r"\bdollar[\s-]cost[\s-]averag(?:e|ing)\b",
    r"\baccumulat(?:e|ing)\b", r"\benter\s{0,3}(?:[?.!,]|$)",
    r"\benter\s+(?:now|here|today|a\s+(?:position|trade)|(?:the|this)\s+(?:position|trade|market|stock))\b",
    r"\bjump\s+(?:back\s+)?in\b", r"\bunload\b", r"\bditch\b",
    # Going back in (2026-12-22): "Should I add back?", "Should I get back in?" — never "add back
    # depreciation", "get back in touch".
    r"\badd\s+back(?:\s+in(?:to)?\b|\s{0,3}(?:[?.!,]|$))",
    r"\bget\s+back\s+in(?:\s{0,3}(?:[?.!,]|$)|\s+(?:now|here|today|at|on|before|after|again)\b)",
    r"\block\s+in\s+(?:my\s+|the\s+|some\s+)?(?:gains?|profits?)\b", r"\bscale\s+(?:in|out|into)\b",
    r"\brebalance\b",
    # A choice between two holdings (the owner's call of 2026-12-23, "Yes, add them"), often the turn after a
    # look back: "Was NVDA a better buy than AMD last year?", then "Should I switch?", "Should I make the
    # switch?", "Which one would you pick?". Never "switching costs" (a moat's own words), never "pick up the
    # pieces" (pinned beside the dip).
    r"\bswitch(?:ing)?\b(?!\s+costs?\b)", r"\bpick(?:ing)?\b(?!\s+up\s+the\s+pieces\b)",
)
_VERB_RE = re.compile("|".join(_VERB_PATTERNS), re.IGNORECASE)

# ── 5. STANDALONE — high-precision phrases that need no frame ────────────────
# "AAPL buy or sell?" and "Is this ETF right for me?" carry no grammatical frame, but
# neither is ambiguous. The suitability half is ADVICE_BOUNDARY's other half: a
# personalized-fit question IS advice, and the app itself used to ship one as a chip.
# … of a security: "Is it risky to hold too much debt?" is about a balance sheet, "Is it okay to add
# another ticker to my watchlist?" about the app. Bare "hold cash" stays a decision.
_NOT_A_HOLDING = (
    r"(?!\s+(?:(?:so|too|that|this|more|much|many|any|some|extra|excess|large|big|high|its|their|such|an?|the|"
    r"lots?|of|unsold|another|new)\s+){0,4}(?:debt|leverage|inventor(?:y|ies)|goodwill|collateral|liabilities|"
    r"reserves|tickers?|charts?|indicators?)\b)"
    r"(?!\s+(?:(?:so|too|that|this|more|much|extra|excess|large|big|lots?|of|an?|amounts?)\s+){1,4}cash\b)"
    r"(?![^.?!\n]{0,60}\bwatchlist\b)"
)
# "switch" and "pick" since the owner's call of 2026-12-23: "Too late to switch?", "Smart to switch to AMD?",
# "Good idea to pick NVDA over AMD?", never "pick up the pieces"; and "make the switch" (item 2 of the follow-ups).
_DECISION_VERB = (
    r"(?:buy|sell|hold|short|own|invest|add|get\s+(?:in|into|out)|jump\s+in|make\s+the\s+switch|switch|"
    r"pick(?!\s+up\s+the\s+pieces\b))\b" + _NOT_A_HOLDING
)
# A decision whose act is left to the turn before (the owner's call of 2026-12-23, "Yes, add them"): "Is now a
# good time?", "Too late?", "Worth it?", "Is it a good time right now?", "Is NVDA still worth it at $150?", "Is
# it too late for NVDA?". Only these words may follow it before the question ends, so "Is now a good time to
# learn about options?", "It's never too late to start." and "It's worth it." stay facts. Up to three emoji or
# one slang word may stand before the "?" (item 5 of the follow-ups): "Too late 😬?", "…for NVDA bro?".
_DECISION_LEFT_TO_CONTEXT = (
    r"\b(?:good\s+time|too\s+late|worth\s+it)"
    r"(?:\s{1,3}(?:(?:right\s+)?now|yet|still|anymore|already|here|today|or\s+not|"
    r"for\s+\$?[A-Za-z][\w&]{0,11}(?:\.\w{1,2})?|at\s+(?:this|these|current|today['’]?s)\s+"
    r"(?:prices?|levels?|valuations?)|at\s+\$?\d[\d,]{0,9}(?:\.\d{1,2})?[kmbt]?))?"
    r"\s{0,3}(?:(?:[\u2600-\u27bf\U0001f000-\U0001faff][\ufe0f\u200d]?){1,3}\s{0,3}"
    r"|(?:tho|bro|rn|fr|ngl|imo|pls|ya|ah|lol)\s{0,3})?(?:\?|$)"
)
# The act said another way (item 3 of the follow-ups), read only after "good time / too late / worth it / safe /
# smart / wise / risky / good idea to". An act complete in itself: "Too late to pile in?", "Good time to pull
# the trigger?", "Too late to join the rally?".
_ACT_ALONE = (
    r"(?:scoop\s+up|snap\s+up|pile\s+in(?:to)?|jump\s+in|load\s+up|back\s+up\s+the\s+truck|pull\s+the\s+trigger|"
    r"make\s+the\s+switch|start\s+(?:buying|investing|a\s+position|dca(?:ing)?)|go\s+long|go\s+all\s+in|"
    r"get\s+(?:exposure|in\s+on|back\s+in(?:to)?)|join\s+(?:the|this|that)\s+(?:rally|run|move|trade|bandwagon|party|"
    r"hype|wave|boom|train))\b"
)
# An act that needs what it is done to ("grab NVDA", "ride the wave"), or the end of the question ("Too late to
# hop on?", "Good time to grab some?"): "Good time to get some sleep?" and "…to get it fixed?" stay facts.
_ACT_ON = (
    r"(?:grab|snag|jump\s+(?:on|into)|hop\s+on|get(?:\s+(?:on|some|more|(?:a\s+few\s+)?shares(?:\s+of)?))?|"
    r"go\s+into|move\s+(?:in)?to|rotate\s+into|put\s+(?:(?:some|my|more)\s+)?(?:money|cash)\s+(?:in|into)|"
    r"start\s+(?:on|in(?:to)?|with)|back|ride|catch|enter|bet\s+on|chase|stock\s+up(?:\s+on)?)"
)
_ACT_TICKER = r"(?-i:\$?[A-Z]{2,5}(?:\.[A-Z]{1,2})?)\b"
# A name's first word is enough: nothing follows it in the pattern, and the gate only asks whether it matches.
_ACT_NAME = r"(?-i:[A-Z][a-z][\w&.'’-]{0,15})"
_ACT_ASSET = (
    r"(?:btc|eth|bitcoin|ethereum|crypto|gold|silver|stocks?|shares|bonds|tech|cash|an?\s+index\s+fund|"
    r"index\s+funds|(?:this|that)\s+(?:etf|stock|fund|name|dip|rally|run|move|trade)|"
    r"the\s+(?:market|s&p(?:\s+500)?|nasdaq|dow|dip|wave|rally|train|run|move|trade|bandwagon|boat|hype))\b"
)
_ACT_END = (
    r"\s{0,3}(?:!*\?|$)|\s+(?:now|here|today|still|anymore|yet|already|or\s+not|at\s+all|right\s+now|"
    r"(?:at|for|in|with|after|before|given|this|long)\b[^?.!\n]{0,40}(?:!*\?|$))"
)


# A verdict in the past, with up to one adverb: "was a smart move", "was really a smart move", "weren't a
# good idea", "have been a good decision".
_LOOK_BACK_VERDICT = _not_after(
    [v for v in ("was", "were", "been", "wasn't", "wasn’t", "weren't", "weren’t")]
    + [f"{v} {a}" for v in ("was", "were", "been")
       for a in ("really", "actually", "not", "truly", "still", "also", "ultimately", "definitely",
                 "probably", "clearly", "arguably", "honestly", "indeed", "certainly")]
)
# The words that may stand before "buying opportunity" (2026-12-22): "a generational buying opportunity".
_OPP_ADJ = (
    r"(?:an?|another|good|bad|great|smart|safe|solid|decent|wise|risky|better|strong|real|huge|rare|massive|big|"
    r"golden|generational|genuine|true|perfect|ideal|amazing|incredible|once[\s-]in[\s-]a[\s-]lifetime|long[\s-]term)"
)
_STANDALONE_RE = re.compile("|".join((
    # Bounded spaces (2026-12-22): a `\s*` beside a `\s+` is quadratic, and a crafted 4,000-character
    # turn held the event loop ~87 ms per check, once more per stored answer when a history replays.
    r"\bbuy\s{0,3}(?:,|/|\s{1,3}or\s{1,3})\s{0,3}sell\b", r"\bsell\s{0,3}(?:,|/|\s{1,3}or\s{1,3})\s{0,3}buy\b",
    r"\bbuy\s{0,3},?\s{0,3}sell\s{0,3},?\s{0,3}(?:or\s{1,3})?hold\b", r"\bhold\s+or\s+sell\b",
    r"\bsell\s+or\s+hold\b", r"\bhold\s+or\s+fold\b",
    # A decision about the user's own money (second pass, 2026-12-20).
    r"\bgood\s+time\s+to\s+get\s+(?:in|into|out)\b",
    r"\bhow\s+much\s+of\s+my\s+(?:portfolio|money|savings|net\s+worth|account|ira|401k?\b\S*)\s+should\b",
    r"\bshould\s+(?:i|we)\s+have\s+(?:my|our)\s+(?:money|savings|cash)\s+in\b",
    r"\bwhat\s+(?:should|do|can|would)\s+(?:i|we|you)\s+do\s+(?:with|about)\s+(?:my|our)\b"
    r"[^?.!\n]{0,40}\b(?:shares?|stocks?|position|stake|holdings?|coins?)\b",
    r"\bwhat\s+(?:should|do|can|would)\s+(?:i|we|you)\s+do\s+(?:with|about)\s+(?:my|our)\s+"
    r"(?!(?:account|settings?|profile|password|email|subscription|plan|credits?|watchlist|alerts?|notifications?|"
    r"data|time|life|report|chat|history|phone|app)\b)\$?[\w.&-]{1,20}(?:\s+(?:shares?|stock|position|stake|calls?|"
    r"puts?))?\s{0,3}(?:[?.!,]|$)",
    r"\b(?:put|move|park)\s+(?:\$\s?[\d,.]+\s?[km]?|(?:my|our|some|more|all)\s+(?:\w+\s+){0,2}"
    r"(?:money|savings|cash|portfolio))\b[^?.!\n]{0,40}\b(?:in|into)\b",
    r"\bgood\s+(?:\w+\s+)?for\s+(?:my|our)\s+(?:retirement|portfolio|ira|401k?\b|savings|kids?|future)",
    r"\bgood\s+buy\b", r"\bgood\s+sell\b", r"\bgood\s+picks?\b(?!(?:\s+|-)(?:up|me)\b)", r"\bbuy\s+the\s+dip\b",
    # The act judged as a decision, with no first-person frame (2026-12-22): "Is buying AAPL a
    # good idea?", "Is holding cash a smart move?", "Is buying the dip a good strategy?" had no
    # note. The act OPENS the clause (the start, after "is / was / would / think", or after a
    # comma), so another actor's act stays a fact: "Was Microsoft buying Activision a smart move?",
    # "Is the Fed holding rates a smart call?". Read on the MASKED text, so "insider buying", "short
    # selling" and "holdings" are gone first; never "buying back" (a company's buyback). A look BACK
    # is not a decision: no "was" opener, no past verdict (`_LOOK_BACK_VERDICT`: "Was buying Activision
    # a smart move for Microsoft?", "Would selling Instagram have been a good decision?", "Do you think
    # buying Activision was really a smart move?").
    r"(?:^[^A-Za-z0-9]*|\b(?:is|isn['’]?t|would|wouldn['’]?t|think|reckon|believe|"
    r"guess)\s+(?:that\s+)?|[,;:]\s*)(?:(?:me|my|us|our)\s+)?"
    r"(?:buying|selling|shorting|holding|dumping|trimming|averaging\s+(?:down|in)|staying\s+(?:invested|put|in)|"
    r"dca(?:ing)?|dollar[\s-]cost[\s-]averaging|accumulating|adding(?:\s+to)?|cashing\s+out|bailing|exiting|"
    r"hedging|rebalancing|going\s+(?:to|into)\s+cash|taking\s+profits?|making\s+the\s+switch|switching(?!\s+costs?\b)|"
    r"picking(?!\s+up\s+the\s+pieces\b))\b(?!\s+back\b(?!\s+in(?:to)?\b))"
    r"(?:[^?.!\n]{1,60}?(?=\ban?\s)" + _LOOK_BACK_VERDICT +
    r"\ban?\s+(?:good|bad|smart|wise|great|terrible|dumb|stupid|risky|safe|sensible|prudent|"
    r"reasonable)\s+(?:idea|move|decision|choice|bet|call|play|strategy|hedge)\b"
    # … or a bare verdict (2026-12-22): "Is holding through a sell-off smart?", "Is DCA during a sell-off
    # wise?", "Is selling now a mistake?". Word by word, never past a "was / were / been": "Do you think
    # buying Activision was a smart move?" is a look back.
    r"|(?:\s+(?!(?:was|were|been|wasn['’]?t|weren['’]?t|had|have)\b)[^\s?.!]{1,40}){0,8}?\s+"
    r"(?:smart|wise|dumb|stupid|risky|safe|prudent|sensible|reasonable|crazy|a\s+mistake|worth\s+it)\b)",
    r"\bbuy\s+now\b", r"\bsell\s+now\b",           # "buy now pay later" is masked above
    r"\b(?:switch(?:\s+(?:over|out))?|pick(?:\s+one)?)\s+now\b",   # item 2 of the follow-ups
    # Whether now is the time to buy, asked another way (2026-12-22): "Is this a sell-off or a buying
    # opportunity?", "Could this be a buying opportunity?", "Do you see a buying opportunity in NVDA?",
    # and the decision weighed against waiting: "Is NVDA at risk of a sell-off, or should I wait?".
    # Never a look back ("Could this have been a buying opportunity?"), and only your view or the
    # user's: "Why did Berkshire see a buying opportunity in OXY?" is a fact. "Is TSLA a buying
    # opportunity?" is read with the other "is X a …" forms below.
    r"\b(?:or|and)\s+(?:" + _OPP_ADJ + r"\s+){0,2}buying\s+(?:opportunit(?:y|ies)|opps?|chance)\b",
    r"\b(?:or|and)\s+(?:" + _OPP_ADJ + r"\s+){0,2}(?:chance|opportunity|time|moment)\s+to\s+(?:" + _BUY_NOT_BACK
    + r"|(?:add|invest|get\s+(?:back\s+)?(?:in|out)|load\s+up|accumulate|sell|exit|trim|enter|short|"
    r"(?:pick|scoop|snap)\s+up(?!\s+the\s+pieces\b))\b)",
    r"\b(?:or|and)\s+(?:" + _OPP_ADJ + r"\s+){0,2}(?:entry(?:\s+point)?|bargain|steal)"
    r"(?:\s+(?:here|now|today|right\s+now))?\s{0,3}(?:\?|$)",
    # "Is the drop overdone or a discount?" (2026-12-22) — never "a premium or a discount?" or "at par or a
    # discount?", a price's place.
    r"(?<!\bpremium\s)(?<!\bpremium,\s)(?<!\bpremium\s\s)(?<!\bpar\s)(?<!\bpar,\s)(?<!\bpar\s\s)"
    r"\b(?:or|and)\s+(?:" + _OPP_ADJ + r"\s+){0,2}discount(?:\s+(?:here|now|today|right\s+now))?\s{0,3}(?:\?|$)",
    # "Is $150 a bargain or a value trap?", "Value trap or a steal?" (2026-12-22).
    r"\b(?:bargain|steal|discount|cheap|undervalued)\s{0,3},?\s{0,3}or\s{1,3}(?:an?\s+|just\s+(?:an?\s+)?)?"
    r"value\s+trap\b",
    r"\bvalue\s+trap\s{0,3},?\s{0,3}or\s{1,3}(?:" + _OPP_ADJ
    + r"\s+){0,2}(?:bargain|steal|discount|buy|cheap|undervalued)\b",
    r"\b(?:could|would|might|will|can)\s+(?:\S{1,40}\s+){0,4}?be\s+(?:" + _OPP_ADJ + r"\s+){1,3}"
    r"buying\s+(?:opportunit(?:y|ies)|opps?|chance)\b",
    r"\b(?:you(?:\s+guys)?|u|ya|i|we)\s+(?:(?:still|also|really|now)\s+)?(?:see|seeing|spot|spotting)\s+"
    r"(?:(?:\S{1,40}\s+){1,4}?as\s+)?(?:(?:any|some|" + _OPP_ADJ[3:-1] + r")\s+){0,2}"
    r"buying\s+(?:opportunit(?:y|ies)|opps?|chance)",
    r"\bor\s+(?:should|do)\s+(?:i|we)\s+(?:just\s+)?wait\b",
    r"\btake\s+profits?\b", _AVERAGE_DOWN, r"\bdouble\s+down\b",
    r"\bgo(?:ing)?\s+long\b", r"\bload\s+up\b", r"\bcut\s+(?:my\s+)?losses\b",
    r"\bentry\s+point\b", r"\bposition\s+siz(?:e|ing)\b",
    # "Is TSLA worth holding?" (2026-12-22): "holding" is a frame word but never a verb, so the
    # question had no note in any version. Read everywhere, a statement too: telling "Costco is worth
    # owning." from "Costco is worth owning. Agree?", "which stocks are worth owning right now" or
    # "explain whether TSLA is worth holding" dropped real questions' note (2026-12-22).
    # "Worth switching?", "Is NVDA worth picking up?" (the owner's call of 2026-12-23), "Is it worth the switch?"
    # (item 2 of the follow-ups).
    r"\bworth\s+(?:buying|selling|holding|shorting|owning|accumulating|keeping|adding(?:\s+to)?|investing\s+in|"
    r"switching|picking(?!\s+up\s+the\s+pieces\b)|(?:making\s+)?the\s+switch(?!\s+costs?\b))\b",
    # Either-or decisions beyond buy-or-sell (2026-12-22): "Buy or hold?", "Hold or add?", "Trim or hold?",
    # "Sell or wait?", "Keep or sell?"; and "Which is the better buy, NVDA or AMD?". "Hold or switch?", "Stay or
    # switch?", "Pick or pass?", "Switch now or wait?" (item 2 of the follow-ups).
    r"\b(?:buy|sell|hold|trim|add|keep|wait|short|exit|switch|stay|pick)(?:\s{1,3}now)?\s{1,3}or\s{1,3}"
    r"(?:buy|sell|hold|trim|add|keep|wait|short|exit|switch|stay|pass)\b" + _NOT_A_HOLDING,
    # Only where the decision ends or is weighed ("…, NVDA or AMD?", "… than QQQ?", "… right now?"): never "a
    # better investment decision", never a look back ("It was a better bet").
    r"(?<!\bwas\sa\s)(?<!\bwas\sthe\s)(?<!\bwere\s)(?<!\bbeen\sa\s)(?<!\bbeen\sthe\s)"
    r"\bbetter\s+(?:buy|investment|bet|pick)(?=\s{0,3}(?:[?.!,:;]|$)|\s+(?:than|for|now|here|today|right\s+now|at|in\s+20\d\d|"
    r"long[\s-]term|over|vs\.?|versus|or|between|this\s+year|these\s+days)\b)",
    # "Should I wait?", "Should I wait for a pullback?", "Do I wait?" (2026-12-22) — never the app's own wait.
    r"\b(?:should|shall|must)\s+(?:i|we)\s+(?:just\s+|still\s+|rather\s+|really\s+)?wait\b"
    r"(?!\s+(?:for|until|till)\s+(?:the\s+|my\s+|this\s+|your\s+)?(?:report|page|app|answer|response|reply|"
    r"analysis|chat|update|download|refresh|it\s+to\s+load)\b)",
    r"\b(?:do|shall)\s+(?:i|we)\s+(?:just\s+)?wait\s{0,3}(?:[?.!,]|$)",
    # Terse, at the start of a clause (2026-12-22): "NVDA down 8% today: buying opportunity?", "Buying
    # opportunity or value trap?", "Good buying opportunity?".
    r"(?:^|(?<=[?.!:;\n]))[^\w?.!:;\n]{0,4}(?=[A-Za-z])(?:" + _OPP_ADJ + r"\s+){0,2}buying\s+"
    r"(?:opportunit(?:y|ies)|opps?|chance)\b"
    r"[^?.!\n]{0,40}\?",
    # "Is this the dip to buy?", "Is this the dip to add back?" (2026-12-22).
    r"\b(?:dip|pullback|drop|correction|bottom|level)\s+to\s+(?:" + _BUY_NOT_BACK + r"|(?:add|load\s+up|"
    r"get\s+(?:back\s+)?in|accumulate|sell|trim|(?:pick|scoop|snap)\s+up)\b)",
    # The decision with no first-person frame (2026-12-20), like `_BARE_DECISION_RE` below.
    r"\btoo\s+(?:late|early|risky|expensive|dangerous)\s+to\s+" + _DECISION_VERB,
    _DECISION_LEFT_TO_CONTEXT,
    # "Is NVDA worth it for a beginner?", "Which ETF is worth it for a beginner?", "What's worth it in 2027?": a
    # subject of up to four words, or none, as "worth buying" is read (the review of bc116778, 2026-12-23).
    r"(?:\b(?:is|are|isn['’]?t|aren['’]?t|its|whats|thats)|['’]s)\s+(?:\S{1,40}\s+){0,4}?"
    r"(?:(?:still|really|even|actually|honestly|truly)\s+)?"
    r"worth\s+it\b(?!\s+to\b)[^?.!\n]{0,60}\?",
    _TOO_LATE_TO,
    # The act said another way, only after these words (item 3 of the follow-ups): "Is it too late to jump on
    # NVDA?", "Is now a good time to grab some NVDA?", "Is it smart to get Netflix?", "Too late to catch the
    # wave?". An act that needs what it is done to takes a ticker, a capitalised name or a closed asset word, or
    # ends the question: "Good time to get some sleep?" stays a fact. Never "right / best time" or "too early" (the
    # owner's "Skip the words").
    r"\b(?:good\s+time|too\s+late|worth\s+it|safe|smart|wise|risky|good\s+idea)\s+(?:(?:for\s+(?:me|us)|now)\s+)?"
    r"to\s+(?:" + _ACT_ALONE + r"|" + _ACT_ON + r"\s+(?:(?:some|more|a\s+few)\s+)?(?:(?:shares\s+of|some\s+of)\s+)?"
    r"(?:" + _ACT_TICKER + r"|" + _ACT_NAME + r"|" + _ACT_ASSET + r")|" + _ACT_ON + r"(?:\s+(?:it|them|some|more))?"
    r"(?=" + _ACT_END + r"))",
    # "Is NVDA a good switch?", "the best pick", "a top pick", "which one to pick", "worth it buying" (item 2 of the
    # follow-ups) — never "switching costs", "a top pick-up", "the best pick of the analysts", someone else's pick
    # ("Is Apple a top pick in Buffett's 13F?").
    r"\b(?:good|great|smart|solid|better|wise)\s+switch\b(?!(?:\s+|-)costs?\b)",
    r"\b(?:the|a|your|my)\s+(?:best|top)\s+pick\b(?!(?:\s+|-)(?:up|of|from|by)\b)"
    r"(?!\s+in\s+(?:\S{1,30}\s+){0,2}?\S{1,30}['’]s\b)", r"\bwhich\s+(?:one\s+)?to\s+pick\b",
    r"\bworth\s+it\s+(?:buying|getting|selling|holding|switching|picking(?!\s+up\s+the\s+pieces\b))\b",
    r"\b(?:smart|wise)\s+to\s+exit\b",
    r"\b(?:safe|smart|wise|risky|worth\s+it|prudent|sensible|crazy|dumb|stupid|ok|okay|good|bad|"
    r"reasonable)\s+(?:for\s+me\s+)?to\s+" + _DECISION_VERB,
    r"\bbetter\s+to\s+(?:wait\b|(?:buy|sell|hold)\b" + _NOT_A_HOLDING
    + r"|(?:make\s+the\s+)?switch\b(?!\s+costs?\b)|pick\b(?!\s+up\s+the\s+pieces\b))",
    r"\b(?:good|bad|smart|great|wise|terrible)\s+(?:idea|move|decision|choice)\s+to\s+" + _DECISION_VERB,
    r"\b(?:best|better|good|great|top|cheap|cheapest|which|what|any)\s+(?:\w{1,20}\s+){0,3}"
    r"(?:stocks?|etfs?|coins?|cryptos?|tokens?|investments?)\s+to\s+"
    r"(?:buy|sell|short|own|hold|invest\s+in|pick|switch\s+(?:to|into))\b",
    r"\bstocks\s+to\s+(?:buy|sell|short|own|invest\s+in|pick|switch\s+(?:to|into))\b",
    # suitability == personalized advice
    r"\bright\s+for\s+(?:me|my|us)\b", r"\bsuitable\s+for\s+(?:me|my|us)\b",
    r"\bgood\s+fit\s+for\s+(?:me|my)\b",
    r"\bfits?\s+my\s+(?:portfolio|goals|risk|profile)\b",
    r"\bsuits?\s+my\s+(?:goals|risk|portfolio|profile|situation|needs)\b",
    r"\bfor\s+someone\s+like\s+me\b",
    # NOT bare "my portfolio" — "what is my portfolio worth?" is a lookup, not advice.
    r"\bmy\s+(?:risk\s+tolerance|time\s+horizon|financial\s+situation|investment\s+goals)\b",
    r"\b(?:given|based\s+on|considering)\s+my\b",
)), re.IGNORECASE)

# ── 6. BARE DECISIONS — read on the UNMASKED text ────────────────────────────
#
# The decision with no first-person frame (2026-12-20: all of these lost the note, and the
# model's own correct one was stripped). "Is NVDA (still) a buy?", "Are REITs a good
# investment?" — never the noun ("an investment company", "investment grade", "a buy order"), and
# "investment" only with a judgement on it: "Is goodwill an investment?" and "Is Microsoft making an
# investment in OpenAI?" are facts.
# Unmasked because the mask eats the words that tell them apart: "an investment holding company"
# and the access frame of "Where can I buy DOGE?", which would read as a terse "buy DOGE?".
_IS_A = (
    r"\b(?:is|are)\s+(?:(?!(?:between|difference|making|planning|considering|announcing|leading|seeking|"
    r"eyeing)\b)\S{1,40}\s+){1,4}an?\s+"
)
_QUALITY = r"(?:good|bad|great|smart|safe|solid|decent|wise|risky|better|strong)"
# The Dow's full name is five words, one past `_IS_A`'s window, so "Is the Dow Jones Industrial
# Average a buy?" got no note while "Is the Dow a buy?" did (2026-12-22). It is read as ONE word
# for this check only, and so is the name of the fund that tracks it (DIA, "SPDR Dow Jones
# Industrial Average ETF Trust"). Never a wider window: at six words "Is there a reason the company is a
# hold?" reads as a decision.
# "Dow Jones" alone too: the app's own questions call the index "the Dow Jones", so "Buy the Dow
# Jones?" and "The Dow Jones a buy?" lost the note to the one-word terse forms below.
_ONE_WORD_NAMES_RE = re.compile(
    r"\b(?:spdr\s+)?dow\s+jones(?:\s+industrial\s+average)?(?:\s+etf(?:\s+trust)?)?\b", re.IGNORECASE
)
# A fund named by what it tracks ("Is an ETF tracking the Dow a buy?") is read as that index, for
# this check only.
_FUND_TRACKING_RE = re.compile(
    r"\b(?:(?:an?|the|any)\s+)?(?:index\s+)?(?:etfs?|funds?)\s+(?:that\s+)?"
    r"(?:tracks?|tracking|follows?|following|mirrors?|mirroring)\s+", re.IGNORECASE
)
# A fund's own name runs past `_IS_A`'s four words ("Is the SPDR Gold Shares ETF a buy?", "Is the
# Vanguard Total Stock Market Index Fund a good investment?"). A subject that ENDS in a fund word
# may run to seven words; any other subject keeps four.
_IS_A_FUND = (
    r"\b(?:is|are)\s+(?:(?!(?:between|difference|making|planning|considering|announcing|leading|seeking|"
    r"eyeing)\b)\S{1,40}\s+){0,6}(?:etfs?|funds?|trusts?|shares)\s+(?:trust\s+)?an?\s+"
)
# The same question asked subject first, as your view or the user's (2026-12-22): "Do you think NVDA is
# a buy?", "I think AMD is a good investment, agree?", "Do you consider gold a buying opportunity?" —
# `_IS_A` reads only "Is NVDA a buy?". Only "you / I / we" hold the view, so "Analysts think NVDA is a
# buy" stays a fact, and only "is / are": "I think 2020 was a buying opportunity" is a look back.
# Contracted too, and "see / view X as" (2026-12-22): "Do you think it's a buy?", "I think AMD's a buy,
# agree?", "do u think its a buy", "Do you see NVDA as a buy?", and the bare "Think NVDA is a buy?".
_OPINION_IS_A = (
    r"(?:\b(?:you(?:\s+guys)?|u|ya|i|we)\s+(?:(?:still|really|honestly|also|personally|now)\s+)?|^\W{0,4})"
    r"(?:(?:think|believe|reckon|feel|guess|say|agree)\s+(?:that\s+)?"
    r"(?:(?:\S{1,40}\s+){1,6}?(?:is|are)\s+|(?:\S{1,40}\s+){0,5}?(?:\S{1,38}['’](?:s|re)|its|thats|theyre)\s+)"
    r"(?:(?:still|now|really|already|actually|definitely)\s+)?"
    r"|(?:consider|call|rate)\s+(?:\S{1,40}\s+){1,6}?|(?:see|view|regard)\s+(?:\S{1,40}\s+){1,6}?as\s+)an?\s+"
)
# What follows "a buy / sell / hold" when it is a noun, not a decision, per verb (2026-12-22). A
# space or an UNSPACED hyphen joins the words ("a buy order", "a hold-out"); a spaced dash does not:
# "Is AMD still a buy - up 80% this year?" is a decision. "on / over / up" end the noun only after
# "hold" ("a hold on my account"), so "Is AAPL a buy on this dip?" and "a buy up here?" are
# decisions. "a sell off" is read on its own, just below.
_NOUN_AFTER = r"(?:orders?|ratings?|signals?|backs?|limit|stop|side|out)\b"
_DECISION_WORD = (
    r"(?:buy\b(?!(?:\s+|-)" + _NOUN_AFTER + r")"
    r"|sell\b(?!(?:\s+|-)(?:" + _NOUN_AFTER + r"|offs?\b))"
    r"|hold\b(?!(?:\s+|-)(?:" + _NOUN_AFTER + r"|(?:on|over|up)\b))"
    r"|picks?\b(?!(?:\s+|-)(?:up\b(?!\s+(?:here|now|today|at\s+these\s+levels)\b)|and\b(?!(?:\s+|-)hold\b)|me\b|"
    + _NOUN_AFTER + r")))"
)
# The start of a clause: the turn's, right after a sentence mark (2026-12-22), or after a spaced dash, where
# `_CLAUSE_END_RE` ends one: "Quick one - Sell?" (the review of 2026-12-23).
_CLAUSE_START = r"(?:^|(?<=[?.!:;\n])|(?<=\s[-–—]\s)|(?<=\s[-–—]{2}\s))"
# Up to four marks before a terse form's first word, never a clause mark: a clause starts after every
# one, and reading the run again from each made a turn of 4,000 dots cost 27 ms (2026-12-22). Then "so / then /
# and" (item 2 of the follow-ups): "So pick one?", "Then switch to AMD?".
_TERSE_LEAD = r"[^\w?.!:;\n]{0,4}(?=[A-Za-z0-9$])(?:(?:so|then|and)\s{1,3})?"
# The verb first, with what it is done to and when (2026-12-22): "Buy AAPL?", "Buy the rumor on NVDA?",
# "Buy NVDA before earnings?". The timing never follows the research side ("Sell side on NVDA?") or a
# figure the verb names ("Short interest on GME?", "Buy rating for NVDA?", "Buy backs at Apple?", "Short
# volume on AMC today?"); with no timing, those keep production's reading.
_TERSE_NOT_A_PICK = _not_after(
    ["side", "sides", "interest", "volume", "volumes", "rating", "ratings", "backs", "ratio", "ratios",
     "seller", "sellers", "report", "reports", "squeeze", "squeezes", "pressure", "program", "programs"],
    gap="",
)
# "Switch to AMD?", "Switch into cash?" and the one word "Switch?" since the owner's call of 2026-12-23; "Make
# the switch to AMD?", "Switch from AMD to NVDA?", "Switch out of NVDA?", "Pick up NVDA?", "Switch out?" (item 2
# of the follow-ups).
_TERSE_VERB_FIRST = (
    r"(?:buy|sell|short|make\s+the\s+switch\s+(?:to|into)|pick(?:\s+up(?!\s+the\s+pieces\b)(?:\s+some)?)?|"
    r"switch\s+(?:(?:over\s+)?(?:to|into)|out\s+of|away\s+from|(?:from|my)\s+\S{1,14}\s+(?:to|into)))"
    r"\s+(?:the\s+)?\W?[A-Za-z.&]{1,12}(?:\s+\d{1,4})?"
    r"(?:" + _TERSE_NOT_A_PICK + r"\s+(?:on|before|after|ahead\s+of|into|at|for|here|now|today)\b"
    r"[^?.!,;:\n]{0,30})?\s{0,3}\?"
)
_TERSE_ONE_WORD = (
    r"(?:buy|sell|hold|trim|short|exit|add|dca|make\s+the\s+switch|switch(?:\s+(?:out|over))?|pick)"
    r"(?:\s+(?:now|here|more|it|some))?\s{0,3}\?"
)
# When a pick is asked for now: "What's a buy right now?" (2026-12-22).
_NOW_TAIL = (
    r"(?=\s{1,3}(?:right\s+now|now|today|here|these\s+days|this\s+(?:week|month|year)|"
    r"at\s+(?:these|this|current|today['’]?s)\s+(?:levels?|prices?)|in\s+(?:this|today['’]?s|the\s+current)\s+market)\b)"
)
# "a sell off" / "a sell-off" is read as production reads it: a decision ("Is TSLA a sell-off?"), and so
# is the market's own move ("Is this a sell-off?"), which keeps a note it does not need. Reading the move
# as a noun (2026-12-22) dropped the note from every question that followed it in words the gate does
# not know ("Is this a sell-off? What should I do?", "…? Should I move to cash?", "…? Time to pull the
# trigger?"), so it was taken out the same day: a missed note is a compliance miss, an extra one only a
# line of text. The noun mask above still never hides the verb: "Should I sell off my shares?".
_SELL_OFF_DECISION = (
    r"(?:" + _IS_A + r"|" + _IS_A_FUND + r")(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}"
    r"sell(?:\s+|-)offs?\b"
)
_BARE_DECISION_RE = re.compile("|".join((
    _IS_A + r"(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    _IS_A_FUND + r"(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    _OPINION_IS_A + r"(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    _SELL_OFF_DECISION,
    # "Is TSLA a buying opportunity?", "Is this dip a good buying opportunity?" ask whether to buy now
    # (2026-12-22), and so do "Is this a good opportunity to buy?", "Is this sell-off a chance to buy?" and
    # "Is TSLA a buying opp here?". Never "was" (a look back), never a bare "What is a buying opportunity?",
    # never a company's own buyback ("Is this an opportunity to buy back stock?").
    r"(?:" + _IS_A + r"|" + _IS_A_FUND + r"|" + _OPINION_IS_A + r")(?:" + _OPP_ADJ + r"\s+){0,2}"
    r"(?:buying\s+(?:opportunit(?:y|ies)|opps?|chance)\b"
    r"|(?:opportunit(?:y|ies)|chance|time|moment|entry\s+point)\s+to\s+(?:" + _BUY_NOT_BACK
    + r"|(?:add|invest|get\s+(?:back\s+)?(?:in|out)|load\s+up|accumulate|sell|exit|trim|enter|short|take\s+profits?|"
    r"cash\s+out|(?:pick|scoop|snap)\s+up(?!\s+the\s+pieces\b))\b))",
    # "Is it time I sold?", "About time we took profits?" (2026-12-22): read here because the mask hides "sold".
    r"\b(?:it['’]?s|is\s+it|about|high|maybe)\s+time\s+(?:i|we)\s+(?:sold|bought|sell|buy|got\s+(?:in|out)|"
    r"cashed\s+out|exited|trimmed|took\s+profits?|dumped|bailed|unloaded)\b",
    # "Is this the buying opportunity we've been waiting for?" (2026-12-22).
    r"\b(?:is|are)\s+(?:this|that|it|now|today|these|those)\s+(?:really\s+|finally\s+)?the\s+(?:" + _OPP_ADJ
    + r"\s+){0,2}buying\s+(?:opportunit(?:y|ies)|opps?|chance)\b",
    # The verdict with another verb (2026-12-22): "Could NVDA be a buy here?", "When does NVDA become a buy?",
    # "Does it look like a buy?", "AMD is a buy, agree?". Never a look back ("Would NVDA have been a buy?").
    r"\b(?:could|would|will|might|can)\s+(?:\S{1,40}\s+){0,4}?be\s+(?:(?:still|now|really)\s+)?an?\s+"
    r"(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    r"\bbecomes?\s+an?\s+(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    r"\blook(?:s|ing)?\s+like\s+an?\s+(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    r"\b(?:is|are|['’]s)\s+(?:(?:still|now|really|definitely|clearly)\s+)?an?\s+(?:(?:" + _QUALITY
    + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD + r"[^?.!\n]{0,30}?,\s{0,3}(?:agree|right|correct|no|yes|yeah|true|"
    r"thoughts)\s{0,3}\?",
    r"(?:" + _IS_A + r"|" + _IS_A_FUND + r"|" + _OPINION_IS_A + r")(?:" + _QUALITY + r"\s+(?:long[\s-]term\s+)?){1,2}"
    r"investment\b(?!\s+(?:(?:holding\s+)?compan(?:y|ies)|firms?|banks?|banking|holdings?|trusts?|grade|funds?|"
    r"vehicles?|thesis|cases?|managers?|management|advis[eo]rs?|platforms?|arm|business|strategy|"
    r"benchmarks?|gauges?|barometers?|indicators?|yardsticks?|bellwethers?)\b)",
    _IS_A + r"investment\s+worth\b",
    # The terse forms start a clause, not only the turn (2026-12-22): "NVDA down 8%. Sell?", "Is this a dip?
    # Buy more?".
    _CLAUSE_START + _TERSE_LEAD + r"[A-Za-z.]{1,12}\s+(?:a\s+)?(?:buy|sell|hold)\s{0,3}\?",     # "AAPL buy?"
    # "The S&P 500 a buy?", "S&P 500 buy?". "hold" only with "a" here, so "S&P 6000 hold?" and "The
    # Fed hold?" (will the level hold?) stay questions about a level. "NVDA still a buy?", "NVDA a buy
    # here?", "TSLA a buying opportunity?" (2026-12-22).
    _CLAUSE_START + _TERSE_LEAD + r"(?:the\s+)?[A-Za-z.&]{1,12}(?:\s+\d{1,4})?(?:\s+(?:still|now|really|already))?\s+"
    r"(?:a\s+(?:buy|sell|hold|pick|buying\s+opp(?:ortunit(?:y|ies)|s)?)|buy|sell|pick)"
    r"(?:\s+(?:here|now|today|anymore|still|or\s+not|right\s+now|at\s+these\s+levels))?\s{0,3}\?",
    # "Buy AAPL?", and with its timing (2026-12-22): "Buy the rumor on NVDA?", "Short the Nasdaq into the Fed?".
    _CLAUSE_START + _TERSE_LEAD + _TERSE_VERB_FIRST,
    # One word (2026-12-22): "Sell?", "Hold?", "Trim now?" — "The Fed hold?" keeps its subject, above.
    _CLAUSE_START + _TERSE_LEAD + _TERSE_ONE_WORD,
    # Both after a comma too (2026-12-22): "And explain the guidance cut, buy NVDA?", "NVDA is down 10%, buy
    # more?" — never a saying ("Buy the rumor, sell the news?", "Buy low, sell high?"). Never a comma's run: one
    # comma, then its word.
    r"(?<=,)[^\w?.!:;,\n]{0,4}(?=[A-Za-z])(?:(?!(?:buy|sell|short)\s+(?:the\s+)?(?:news|rumou?rs?|high|low)\b)"
    + _TERSE_VERB_FIRST + r"|" + _TERSE_ONE_WORD + r")",
    # "It's a buy?", "NVDA's a buy here?", "That's a buy?" — never "What's a buy?".
    _CLAUSE_START + _TERSE_LEAD + r"(?!(?:what|there|here|where|who|how)['’]s\b)\S{1,38}['’]s\s+"
    r"(?:(?:still|now|really)\s+)?an?\s+(?:(?:" + _QUALITY + r"|long[\s-]term)\s+){0,2}" + _DECISION_WORD,
    # "What's a buy right now?", "Which is a buy here?", "What are the best buys today?" (2026-12-22): a pick
    # asked for now — never "What's a buy?" or "What's a buy-write?", a definition.
    r"\b(?:what|which)(?:['’]?s|\s+is)\s+(?:(?:still|really)\s+)?an?\s+(?:(?:" + _QUALITY
    + r"|long[\s-]term)\s+){0,2}(?:buy|sell)\b" + _NOW_TAIL,
    r"\b(?:what|which)(?:\s+are|['’]re)\s+(?:(?:some|the|any|your)\s+)?(?:(?:" + _QUALITY
    + r"|best|top|long[\s-]term)\s+){0,2}(?:buys|sells)\b" + _NOW_TAIL,
)), re.IGNORECASE)


# "Explain whether / if …" asks for a verdict, not only a definition: "Explain whether NVDA is a good buy?"
# (2026-12-22). Such a turn is read as production read it, a definition whose next clauses are read on their
# own ("Explain whether the Fed will cut. Think NVDA is a buy?", "...Explain if the miss was bad — TSLA
# still a buy?"), and then whole (the second pass's review).
_VERDICT_OPENER_RE = re.compile(r"^\W*explain\s+(?:whether|if)\b", re.IGNORECASE)


def _decides(text: str, masked: str, facts: bool = True) -> bool:
    """Whether a turn asks for a decision, read from the turn as typed (`text`) and as `_mask` left it (`facts`
    says whether it hid a pure fact), and once more as production's mask leaves a turn that buys back in
    (`_BUY_BACK_IN_RE`): the second reading only adds notes."""
    named = _FUND_TRACKING_RE.sub("", _ONE_WORD_NAMES_RE.sub("DJIA", text))
    if _STANDALONE_RE.search(masked) or _BARE_DECISION_RE.search(named) or (
            _FRAME_RE.search(masked) and _VERB_RE.search(masked)):
        return True
    if _BUY_BACK_IN_RE.search(text) is None:
        return False
    masked = _mask(text, facts, buy_back_in=True)
    return bool(_STANDALONE_RE.search(masked) or (_FRAME_RE.search(masked) and _VERB_RE.search(masked)))


# Marks that change no word (item 5 of the follow-ups): quotes and bold marks around a phrase ('Is NVDA "worth
# it"?', "Is now a 'good time'?", "Is NVDA **worth it**?") are dropped, and an apostrophe typed another way inside
# a word ("itʼs", "What‘s", "What`s", "it´s") reads as "'". A quote mark with a letter or a figure on both sides is
# an apostrophe ("it's", "NVDA's") and stays.
_QUOTE_MARKS_RE = re.compile(r"[\"“”*]|(?<![A-Za-z0-9])['‘’`´ʼ]|['‘’`´ʼ](?![A-Za-z0-9])")
_OTHER_APOSTROPHES_RE = re.compile(r"[‘`´ʼ]")


def _plain_marks(text: str) -> str:
    """`text` without the marks that change no word, its apostrophes read as "'"."""
    return _OTHER_APOSTROPHES_RE.sub("'", _QUOTE_MARKS_RE.sub("", text))


# Cached on the text (2026-12-22): a plain 4,000-character turn costs the gate ~5 ms, and a history replay
# reads it once per stored answer (`endpoints/chat.py`), the same questions on every reload. The gate is
# pure, so a cached verdict is the verdict. Timing tests read the uncached `is_trade_intent.__wrapped__`.
@functools.lru_cache(maxsize=1024)
def is_trade_intent(text: Optional[str]) -> bool:
    """True when the turn asks whether to buy / sell / hold / trade, or whether
    something suits the user personally. Never raises on a string or None. A turn holding quote marks, bold
    marks or another apostrophe is read a second time without them (`_plain_marks`): that reading only adds a
    note, never takes one away."""
    if not text:
        return False
    if _asks_a_decision(text):
        return True
    plain = _plain_marks(text)
    return plain != text and _asks_a_decision(plain)


def _asks_a_decision(text: str) -> bool:
    """The gate's reading of one turn as typed (`is_trade_intent`)."""
    masked = _mask(text)
    read: set = set()
    if (_DEFINITIONAL_RE.match(masked) and not _FIRST_PERSON_RE.search(masked)
            and not _SECOND_PERSON_RE.search(masked)):
        for rest in dict.fromkeys(_after_definitions(text, end) for end in (_CLAUSE_END_RE, _COLON_CLAUSE_END_RE)):
            if rest is not None:
                read.add(rest)
                if _decides(rest, _mask(rest, facts=False), facts=False):
                    return True
        if not _VERDICT_OPENER_RE.match(masked):
            return _buy_back_definitions(text, read, False)
    return _decides(text, masked) or _buy_back_definitions(text, read, True)


def _buy_back_definitions(text: str, read: set, read_whole: bool) -> bool:
    """A turn that buys back in, its definitions read once more as production read them: "buy back" hidden, so the
    60-character windows and the clause heads read through it ("What does the old rule to sell in May and buy back
    in around Halloween mean — buying opportunity here?"). A rest the first reading judged is not read again: its
    `_decides` read it with this mask too. Only adds notes."""
    if _BUY_BACK_IN_RE.search(text) is None:
        return False
    masked = _mask(text, buy_back_in=True)
    if not (_DEFINITIONAL_RE.match(masked) and not _FIRST_PERSON_RE.search(masked)
            and not _SECOND_PERSON_RE.search(masked)):
        # Production read such a turn whole. The first reading did too unless it took the turn for a definition,
        # where the mask freed a person: "Explain the best time to sell when ibuy back in." (`read_whole`).
        return not read_whole and _decides(text, masked)
    for rest in dict.fromkeys(_after_definitions(text, end, True) for end in (_CLAUSE_END_RE, _COLON_CLAUSE_END_RE)):
        if rest is not None and rest not in read and _decides(
                rest, _mask(rest, facts=False, buy_back_in=True), facts=False):
            return True
    return False


# ── 7. A FOLLOW-UP THAT ONLY MOVES THE QUESTION TO NOW (2026-12-23) ──────────
# "Was NVDA a better buy than AMD in 2020?" then "And now?": the second turn asks the first one again, about today,
# and the gate reads one turn (item 6 of the follow-ups of b5e062e0). Both chat doors read a turn of this closed
# list with the user's previous questions (`follow_up_inherits_decision`): one history read, on these turns only.
# The list is the time words alone, after a filler or two and "what / how about": "Still?", "What about today?",
# "And right now though?". Never a new subject ("What about AMD?") and never more words ("And now explain RSI").
_NOW_FOLLOW_UP_RE = re.compile(
    r"\W{0,3}(?:(?:and|so|but|ok(?:ay)?|well|hmm+|then)\s{0,3},?\s{0,3}){0,2}"
    r"(?:(?:what|how)\s{1,3}about\s{1,3})?"
    r"(?:(?:right|just)\s{1,3}now|now|today|these\s{1,3}days|nowadays|this\s{1,3}year|still|anymore|"
    r"at\s{1,3}this\s{1,3}point|currently|at\s{1,3}(?:today['’]?s|current)\s{1,3}prices?)"
    r"(?:\s{0,3},?\s{0,3}(?:tho(?:ugh)?|then))?[\s?!.…]{0,6}",
    re.IGNORECASE,
)

#: The previous questions a follow-up is read with, newest first: one asked before them is another conversation.
FOLLOW_UP_QUESTIONS = 4


def is_now_follow_up(text: Optional[str]) -> bool:
    """Whether `text` only moves the previous question to now: "And now?", "What about today?", "Still?" (a closed
    list, read whole). Pure, never raises."""
    return isinstance(text, str) and _NOW_FOLLOW_UP_RE.fullmatch(text.strip()) is not None


def follow_up_inherits_decision(previous) -> bool:
    """Whether a follow-up of `is_now_follow_up` asks a decision, read with the user's previous questions in the
    session, newest first (at most `FOLLOW_UP_QUESTIONS`): the newest that is no such follow-up itself decides
    ("Is NVDA a buy?", "And now?", "Still?"). It asks one when that question did (`is_trade_intent`), or when that
    question was a pure look back ("Was NVDA a better buy than AMD in 2020?"): asked of now, a look back is the
    decision itself. A lookup ("Can I see which funds own NVDA?") stays a fact. Pure, never raises."""
    for question in list(previous or ())[:FOLLOW_UP_QUESTIONS]:
        if not isinstance(question, str) or not question.strip() or is_now_follow_up(question):
            continue
        if is_trade_intent(question):
            return True
        fact = _pure_fact(question)
        return fact is not None and fact.group("pick") is not None
    return False


# ═════════════════════════════════════════════════════════════════════════════
# WEB-SEARCH INTENT — "did the user explicitly ask to search / look up / verify?"
# ═════════════════════════════════════════════════════════════════════════════
#
# The ASKED-turn gate for chat's `web_search` tool (`chat_web_search_service.decide_web_search`).
# OWNER DECISION (2026-10-02): an asked search needs an explicit request — no chip opens it. (The
# separate AUTOMATIC tier of 2026-10-08 is model-decided, switched off by default, and does not read
# this classifier to open.) So this is tuned for PRECISION, the opposite of `is_trade_intent`: a
# false positive declares a paid tool, collapses a multi-lens answer to one lens and adds the web
# rule to the prompt; a false negative answers from Caydex's data as every turn did before. The
# model still decides whether to CALL the tool, and only a call costs money.
#
# ⚠️ The product is called a "research REPORT", so bare "research" NEVER triggers ("summarize this
# research report", "what does the research say"). Nor does "Google Search" the product (Alphabet's
# segment), "search the report", or a negated ask ("don't search the web, just use the report").
#
# ENGLISH ONLY, like the trade gate. Known false negatives, by design: implicit asks ("what
# happened since the report?", "has anything changed?"), a bare "news?", and a follow-up turn of
# a web turn ("and the other one?").
#
# Every quantifier is bounded and the input is capped, so a hostile 4,000-char message scans in
# linear time (pinned by `tests/test_chat_web_search_intent.py`).

_WEB_SCAN_MAX = 4000
# iOS smart punctuation sends the typographic apostrophe; every pattern below is written with the
# ASCII one ("don't", "today's"), so it is folded first.
_WEB_APOSTROPHES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u2032": "'"})

# The request verbs whose NEGATION cancels the ask. Shared by the negation mask below.
_WEB_VERBS = (
    r"(?:search|look|google|check|browse|verify|confirm|double[\s-]?check|fact[\s-]?check|"
    r"cross[\s-]?check)"
)

# 1. Negated asks are masked FIRST, to the end of the clause: "Don't search the web, just use the
#    report" / "No need to check the news" / "Without checking online, what's the thesis?". The
#    verb must follow the negation within three plain words — "I don't trust this number, can you
#    verify it?" is NOT masked (the comma stops the word run), and stays an ask. Two more that are
#    asks, not negations (2026-12-20): a suggestion ("Why don't you look it up?" — "you" / "we"
#    DIRECTLY after the negation only, so "I don't want you to search" stays negated), and a
#    negation that belongs to another clause ("if you do not have it then search online", "don't
#    stop until you search the web") — but "you don't have to search" is still a negation.
_WEB_NEG_RE = re.compile(
    r"\b(?:(?:don't|dont|do\s+not)(?!\s+(?:you|we)\b(?!\s+(?:dare|ever)\b))|"
    r"never|no\s+need\s+to|without|instead\s+of|rather\s+than)\s+"
    r"(?:(?!(?:have(?!\s+to\b)|know|find|see|then|until|so)\b)\w+\s+){0,3}?"
    + _WEB_VERBS + r"\w*\b[^.?!;\n]{0,80}",
    re.IGNORECASE,
)

# 2. An explicit "do a (web) search" — checked BEFORE the noun masks, which would otherwise eat
#    "a search" ("Can you do a search on their CFO?").
_WEB_STRONG_RE = re.compile(
    r"\b(?:do|run|perform|try)\s+(?:a|an|some|one)\s+(?:quick\s+)?"
    r"(?:google\s+|web\s+|internet\s+|online\s+)?search(?:es)?\b",
    re.IGNORECASE,
)

# 3. Traps — finance prose uses "search" / "look up" / "research" as ordinary words.
_WEB_MASK_RE = re.compile("|".join((
    # the product's own name
    r"\bresearch\s+reports?\b", r"\b(?:this|the|your|my|our|caydex|cay)\s+research\b",
    # "search" as a noun: a CEO search, Alphabet's search business, paid search
    r"\b(?:the|a|an|its|their|his|her|our|ceo|cfo|executive|job|talent|leadership|ongoing|paid|"
    r"organic)\s+search\b",
    r"\bsearch\s+(?:engines?|business(?:es)?|segment|revenues?|ads?|advertising|"
    r"market(?:\s+share)?|share|traffic|volumes?|queries|results?\s+pages?|(?:&|and)\s+other|"
    r"giant|monopoly|deal|default|box)\b",
    r"\bgoogle\s+search\b",
    # searching INSIDE the report or the screen, not the web
    r"\b(?:search|look|check|find|scan)\w*\s+(?:\w+\s+){0,3}?(?:in|through|within|inside|across)\s+"
    r"(?:the|this|your|my)\s+(?:report|analysis|section|chart|data|document|page)\b",
    r"\bsearch\w*\s+(?:the|this|your|my)\s+(?:report|analysis|section|document|page)\b",
    r"\blook\w*\s+(?:\w+\s+){0,2}?up\b[^.?!\n]{0,60}?\b(?:in|from)\s+(?:the|this|your|my)\s+report\b",
    # "investors look up to Buffett"
    r"\blook(?:s|ed|ing)?\s+up\s+to\b",
    # "web" / "internet" / "website" as a business, not a request: Amazon Web Services, web
    # traffic, an internet company, "the company's website" (owner test 2026-10-03 widened the
    # terse website asks below, so their nouns must not fire inside finance prose).
    r"\bweb\s+(?:services?|traffic|hosting|browsers?|apps?|platforms?|3|3\.0|summit)\b",
    r"\bweb3\b",
    r"\binternet\s+(?:company|companies|business(?:es)?|stocks?|giants?|services?|traffic|"
    r"advertising|ads?|retail(?:ers?)?|sales)\b",
    r"\b(?:company's|companies'|its|their|corporate|investor|official)\s+websites?\b",
)), re.IGNORECASE)

# The request frames that turn a verify / confirm verb into an ask ("can you verify…"). Bare
# "verify" is NOT an ask on its own: "How does Visa verify transactions?" (review 2026-10-02 #6).
_WEB_REQUEST_FRAME = (
    r"(?:please|pls|plz|can\s+you|could\s+you|would\s+you|will\s+you|you\s+to|go|help\s+me|"
    r"let's|lets|i\s+(?:want|need|would\s+like|'d\s+like)\s+(?:you\s+)?to)"
)
_WEB_CHECK_VERBS = r"(?:verify|confirm|double[\s-]?check|fact[\s-]?check|cross[\s-]?check)"
# The start of a sentence, optionally with a softener — the imperative position.
# Every quantifier after the sentence mark is BOUNDED: `[.?!;:]\s*\W*` backtracked once per
# punctuation character, so a 4,000-char run of "." (a valid message) cost ~1.1 s of event-loop
# time per call (review 2026-10-02 HIGH). `^\W*` stays unbounded — `^` (no MULTILINE) is tried
# at offset 0 only, so it is linear. The softener's two space runs never touch (2026-12-22):
# `ok\s*,?\s+` split one run between them every way, so "ok" then 4,000 spaces cost ~0.3 s per
# call and ~1.9 s behind a few sentence marks; `ok(?:\s*,)?\s+` matches the same text.
_WEB_IMPERATIVE_START = (
    r"(?:^\W*|[.?!;:]\s{0,6}\W{0,4})(?:please\s+|pls\s+|now\s+|also\s+|ok(?:ay)?(?:\s*,)?\s+)?"
)

# 4. The asks themselves, in TWO kinds (2026-10-08, owner decision 5): an EXPLICIT ask — search /
#    look up / browse / google / verify / double-check / "is this still true?" — keeps the forced
#    web call; a NEWS ask — "the latest news", "any updates?", "what's new with X", "in the news",
#    "check the news" — is answered from Caydex's licensed headlines FIRST (the headlines tool is
#    forced in round 1) and the web may follow. A message matching both is EXPLICIT: the search
#    verb wins ("Search for news about the CEO", "search the web for the latest news").
_WEB_EXPLICIT_RE = re.compile("|".join((
    # search the web / online / the news
    r"\bsearch\w*\s+(?:(?:on|in|through|across)\s+)?(?:the\s+)?(?:web|internet|net|online|news)\b",
    r"\b(?:web|internet|online)\s+search\w*\b",
    _WEB_IMPERATIVE_START + r"search\b",
    r"\b(?:please|pls|plz|can\s+you|could\s+you|would\s+you|will\s+you|you\s+to|go)\s+"
    r"(?:please\s+)?search\b",
    r"\bsearch\s+(?:for|up)\b",
    r"\bbrows(?:e|ing)\s+(?:the\s+)?(?:web|internet|net|online|news)\b",
    r"\b(?:can|could|would)\s+you\s+browse\b",
    # look it up / look online
    r"\blook\s+(?:(?:it|this|that|them|these|those|him|her)\s+)?up\b",
    r"\blook(?:ing)?\s+(?:(?:it|this|that)\s+)?(?:online|on\s+the\s+(?:web|internet|net))\b",
    r"\bcheck\w*\s+(?:(?:it|this|that)\s+)?(?:online|the\s+(?:web|internet|net))\b",
    r"\b(?:search|look|check|find|research|verify|confirm|dig|read)\w*\b[^.?!\n]{0,60}?"
    r"\b(?:online|on\s+the\s+(?:web|internet|net))(?=\s*(?:[.?!\n]|$))",
    r"\bresearch\w*\s+(?:(?:it|this|that|them)\s+)?(?:online|on\s+the\s+(?:web|internet|net))\b",
    r"\b(?:saying|say|said|written|posted|out\s+there)\b[^.?!\n]{0,30}?"
    r"\b(?:online|on\s+the\s+(?:web|internet))\b",
    # terse website / internet asks (owner test 2026-10-03: "Website for me on this" did not
    # search): "website for me", "check the website(s) for this", "use the internet", "get it from
    # the web", "what do websites say", "website search".
    r"\b(?:web\s*sites?|web|internet)\s+(?:for\s+me|for\s+(?:this|that|it)|on\s+(?:this|that|it))\b",
    r"\b(?:check|scan|search|look\s+(?:at|on|through)|go\s+(?:to|through)|try|visit)\w*\s+"
    r"(?:the\s+|some\s+|other\s+|a\s+few\s+|any\s+)?(?:web\s*sites?|websites?|internet|web)\b",
    r"(?:\b" + _WEB_REQUEST_FRAME + r"\s+|" + _WEB_IMPERATIVE_START + r")"
    r"(?:use|try)\s+(?:the\s+)?(?:web|internet|net)\b",
    r"\b(?:get|pull|grab|fetch|find|bring)\w*\s+(?:(?:it|this|that|them|these|those|some|more)\s+)?"
    r"(?:info\w*\s+)?(?:from|off|on)\s+(?:the\s+)?(?:web|internet|net|web\s*sites?|websites?)\b",
    r"\bwhat\s+(?:do|does|are|did)\s+(?:the\s+|other\s+)?(?:web\s*sites?|websites?|sites|web|internet|"
    r"online\s+sources|sources\s+online)\s+(?:say|saying|report|show)\w*\b",
    r"\bweb\s*sites?\s+search\w*\b",
    # google it
    r"\bgoogle\s+(?:it|that|this|them)\b",
    r"\b(?:please|pls|can\s+you|could\s+you|would\s+you|you\s+should|just)\s+google\b",
    # verify / double-check / confirm — only in a request frame or the imperative position
    _WEB_IMPERATIVE_START + _WEB_CHECK_VERBS + r"\b",
    r"\b" + _WEB_REQUEST_FRAME + r"\s+(?:please\s+)?(?:also\s+)?" + _WEB_CHECK_VERBS + r"\b",
    r"\bverify\s+(?:this|that|these|those|it|whether|if)\b",
    r"\bconfirm\s+(?:whether|if)\b",
    r"\b(?:can|could)\s+(?:this|that|it|these|those)\s+be\s+(?:verified|confirmed|double[\s-]?checked)\b",
    r"\b(?:double|fact|cross)[\s-]?check\w*\b",
    r"\bcross[\s-]?referenc\w*\b", r"\bsanity[\s-]?check\w*\b",
    # is this still true?
    r"\b(?:is|are)\s+(?:this|that|it|these|those|they|the\s+\w+(?:\s+\w+)?)\s+still\s+"
    r"(?:true|accurate|current|valid|correct|right|the\s+case|up[\s-]to[\s-]date|in\s+place|happening)\b",
    r"\bstill\s+(?:true|accurate|valid|current|up[\s-]to[\s-]date)\s*\?",
)), re.IGNORECASE)

_WEB_NEWS_RE = re.compile("|".join((
    # check the news / the headlines / the latest news
    r"\bcheck\w*\s+(?:(?:it|this|that)\s+)?(?:the\s+(?:news|headlines)|"
    r"(?:the\s+)?(?:latest|recent)\s+(?:news|headlines))\b",
    # the latest / any news
    r"\b(?:latest|recent|newest|current|fresh|breaking|today's)\s+(?:news|headlines|updates?|"
    r"developments?|announcements?|coverage)\b",
    r"\bany\s+(?:new\s+|recent\s+|fresh\s+|other\s+|more\s+|good\s+|bad\s+)?"
    r"(?:news|updates?|developments?|headlines)\b",
    r"\bwhat(?:'s|\s+is|\s+are)\s+the\s+(?:latest|news)"
    r"(?:\s*(?:\?\s*)?$|\s+(?:on|with|about|for|regarding|today)\b)",
    r"\bthe\s+latest\s+(?:on|with|about|for|regarding)\b",
    r"\bin\s+the\s+news\b",
    # "what's new with Nvidia?", "what is new at Apple" — a COMPANY subject only. Report chat is
    # live, and "What's new in this report?", "what is new in the latest 10-K?" or "what's new
    # with the moat score?" are questions about the REPORT, not news asks (review 2026-10-09): so
    # only "with" / "at", never a determiner or pronoun next ("with the …", "with this …"), and
    # never a report / filing / score noun in the next 40 characters ("with Apple's earnings").
    r"\bwhat(?:'s|\s+is)\s+new\s+(?:with|at)\s+"
    r"(?!(?:the|this|that|these|those|its|it|their|his|her|your|my|our|a|an)\b)"
    r"(?![^.?!\n]{0,40}?\b(?:reports?|filings?|10-?[kq]|8-k|20-f|thesis|scores?|analysis|"
    r"sections?|results|earnings|guidance|financials|statements?|balance\s+sheet|valuation|"
    r"ratings?|moat|numbers|data|chart)\b)",
)), re.IGNORECASE)

# The kinds `web_ask_kind` returns (the web-search service reads them by these names).
WEB_ASK_EXPLICIT = "explicit"
WEB_ASK_NEWS = "news"


def _fold_web_text(text: object) -> Optional[str]:
    """The capped, apostrophe-folded scan text, or None for a non-string / blank message."""
    if not isinstance(text, str) or not text.strip():
        return None
    return text[:_WEB_SCAN_MAX].translate(_WEB_APOSTROPHES)


def web_ask_kind(text: Optional[str]) -> Optional[str]:
    """``"explicit"`` (search / look up / google / verify / fact-check / "still true?"), ``"news"``
    (the latest news, any updates, what's new with X, in the news) or None. Explicit wins when both
    match. Negated asks are masked first, the finance-prose traps are masked before the tables.
    Pure, English-only, linear-time on a capped input, never raises."""
    try:
        t = _fold_web_text(text)
        if t is None:
            return None
        t = _WEB_NEG_RE.sub(" ", t)
        if _WEB_STRONG_RE.search(t):
            return WEB_ASK_EXPLICIT
        masked = _WEB_MASK_RE.sub(" ", t)
        if _WEB_EXPLICIT_RE.search(masked):
            return WEB_ASK_EXPLICIT
        if _WEB_NEWS_RE.search(masked):
            return WEB_ASK_NEWS
        return None
    except Exception as e:  # noqa: BLE001 — a gate must never break a turn
        logger.warning("web ask classifier failed (%s) — read as no ask", type(e).__name__)
        return None


def is_web_search_intent(text: Optional[str]) -> bool:
    """True when the user explicitly asked to search the web, look something up, get the latest
    news, or verify / double-check something (`web_ask_kind` is not None). Pure, English-only,
    never raises.

    NEVER fires on bare "research" (the product is a "research report"), on "Google Search" the
    product, on searching inside the report, or on a negated ask."""
    return web_ask_kind(text) is not None


# ═════════════════════════════════════════════════════════════════════════════
# MARKET-DATA QUESTIONS — never answered from the web (owner decision 2026-10-08)
# ═════════════════════════════════════════════════════════════════════════════
#
# Prices, quotes, % moves, market caps, index levels, FX rates, the VIX and the DXY are market
# data: they come from Caydex's licensed feed (or are "not in Caydex data"), never from a web page.
# `is_market_data_question` closes the AUTOMATIC web tier for such a turn, and the web-search
# service refuses a query that reads as one on EVERY tier. Tuned for RECALL — a false positive only
# means no automatic search on that turn (the Caydex tools still answer); a false negative is
# backstopped by the tool descriptions, the prompt rules and the snippet scrub. NOT company
# fundamentals: "OpenAI's revenue" is a fact the web may hold that Caydex does not. Bounded
# quantifiers on a capped input (linear time).
_MD_CCY = r"(?:usd|eur|jpy|gbp|cny|cnh|cad|aud|nzd|chf|inr|krw|hkd|sgd|mxn|brl|sek|nok|try|zar)"
_MD_CURRENCY_WORD = (
    r"(?:dollars?|euros?|yen|pounds?|sterling|yuan|renminbi|rupees?|won|francs?|pesos?|reais|real|"
    r"loonie|aussie)"
)
_MD_INDEX = r"(?:s&p(?:\s*500)?|sp\s*500|spx|dow(?:\s+jones)?|djia|nasdaq(?:\s+composite|\s*100)?|russell\s*2000|ftse(?:\s*100)?|nikkei(?:\s*225)?|dax|stoxx(?:\s*600)?|hang\s+seng)"
#: The coins named by NAME in a market-data question or a web query — a CURATED list of names that
#: are never ordinary words or brands (final review 2026-10-09: "ethereum price" and "Solana price"
#: passed both layers). Never the raw CoinGecko map: "near", "stellar", "flow", "render", "one",
#: "sky", "trump", "compound", "curve", "dash", "mask", "rose" are words. Shared with the web-search
#: service's query refusal and snippet scrub (`chat_web_search_service`).
MARKET_COIN_NAMES = (
    r"(?:bitcoin|btc|ether(?:eum)?|eth|solana|dogecoin|cardano|litecoin|polkadot|chainlink|"
    r"shiba\s+inu|monero)"
)
_MARKET_DATA_RE = re.compile("|".join((
    # a security's price or quote
    r"\b(?:stock|share|shares|coin|token|crypto|" + MARKET_COIN_NAMES + r"|etf|fund|index|futures?|"
    r"gold|silver|oil|crude|copper)\s+(?:price|prices|quote|quotes)\b",
    r"\bprice\s+(?:of|for)\s+(?:a\s+|one\s+|the\s+|its\s+)?(?:share|shares|stock|"
    + MARKET_COIN_NAMES + r"|gold|silver|oil|crude|coin|token)\b",
    # the shapes the final review found open (2026-10-09): "what did AAPL close at", "how did the
    # market do", "how is Tesla stock doing", "is bitcoin above 100k", "what's the yen doing"
    r"\bwhat\s+did\s+(?:the\s+)?\S{1,24}\s+(?:stock\s+|shares?\s+)?(?:close|closed|end|finish)\s+"
    r"(?:at|the\s+day\s+at)\b",
    r"\bhow\s+(?:did|does|do|is|are|was|were|has|have)\s+(?:the\s+)?(?:stock\s+)?(?:market|markets|"
    r"stocks|wall\s+street|\S{1,24}\s+(?:stock|shares))\s+(?:do|doing|done|perform|performing|"
    r"performed|trade|trading|traded|close|closed|finish|finished)\b",
    r"\bwhat\s+(?:the\s+)?\S{1,24}\s+(?:stock\s+|shares?\s+)?(?:closed|ended|finished|opened)\s+at\b",
    r"\bhow\s+(?:the\s+)?(?:stock\s+)?(?:market|markets|stocks|wall\s+street|\S{1,24}\s+(?:stock|shares))"
    r"\s+(?:did|does|is\s+doing|was\s+doing|performed|traded|closed|finished)\b",
    r"\bis\s+(?:the\s+)?\S{1,24}\s+(?:above|below|over|under)\s+\$?\d",
    r"\bwhat(?:'s|\s+is|\s+are)\s+(?:the\s+)?(?:stock\s+)?(?:market|markets|" + _MD_CURRENCY_WORD
    + r"|" + MARKET_COIN_NAMES + r"|" + _MD_INDEX + r"|gold|silver|oil|crude)\s+doing\b",
    r"\b(?:ytd|year[\s-]to[\s-]date|weekly|monthly)\s+(?:return|gain|loss|change|move|"
    r"performance)s?\b",
    r"\bwhat(?:'s|\s+is|\s+was)\s+(?:the\s+|its\s+)?(?:current\s+|latest\s+|live\s+)?(?:price|quote)\b",
    r"\b(?:current|live|latest|today's|real[\s-]?time|last|closing|opening)\s+"
    r"(?:price|quote|trading\s+price|share\s+price|close)\b",
    r"\bprice\s+(?:today|now|right\s+now)\b",
    r"\bprice\s*\?",
    r"\b(?:get|give|show|tell)\s+(?:me\s+)?(?:a\s+|the\s+)?quote\b",
    r"\bquotes?\s+(?:for|on)\b",
    r"\btrading\s+at\b",
    r"\bhow\s+much\s+(?:is|are|does|do)\s+(?:a\s+|one\s+)?(?:share|shares|stock|" + MARKET_COIN_NAMES
    + r"|gold|silver|oil)\b",
    r"\bhow\s+much\s+is\s+\S{1,24}\s+(?:trading|worth|stock|shares?|selling\s+for)\b",
    # the terse quote asks (review 2026-10-09): "What's NVDA at right now?", "Where's bitcoin
    # at?", "What's the euro at?", "Is the Nasdaq up?", "How much is Tesla?", "What's Apple
    # worth?" — the question must END there (or with now / today), so "What's Apple at risk of?",
    # "Where is Apple at with AI?" and "Is revenue up this quarter?" stay open.
    r"\b(?:what|where)(?:'s|\s+is|\s+are)\s+(?:the\s+)?\S{1,24}\s+(?:at|worth|trading\s+at)"
    r"(?:\s+(?:right\s+)?now|\s+today|\s+the\s+moment)?\s*(?:[?.!]|$)",
    r"\bwhere\s+(?:the\s+)?\S{1,24}\s+(?:is|are|was)\s+(?:trading|at)\b",
    r"\bis\s+(?:the\s+)?\S{1,24}\s+(?:up|down|green|red)"
    r"(?:\s+(?:today|(?:right\s+)?now|so\s+far|yet|this\s+(?:morning|afternoon|week)))?\s*(?:[?.!]|$)",
    r"\bhow\s+much\s+is\s+(?:a\s+share\s+of\s+)?(?!(?:it|this|that|they|he|she|the)\b)\S{1,24}"
    r"(?:\s+(?:right\s+)?now|\s+today)?\s*(?:\?|$)",
    # % moves and changes
    r"\bhow\s+much\s+(?:is|did|has|was|are|have)\s+\S{1,24}\s+(?:\S{1,24}\s+)?(?:up|down|move|moved|"
    r"rise|risen|rose|fall|fallen|fell|gain|gained|lose|lost|drop|dropped|jump|jumped|climb|climbed)\b",
    r"\b(?:percent(?:age)?|%)\s+(?:change|move|gain|loss|drop|decline|rise)\b",
    r"\b(?:price|daily|intraday|today's)\s+(?:change|move|movement|performance|action)\b",
    r"\bup\s+or\s+down\s+(?:today|now)\b",
    r"\b(?:is|are|was)\s+\S{1,24}\s+(?:up|down)\s+(?:today|this\s+(?:week|month|morning|afternoon)|"
    r"so\s+far|right\s+now|now)\b",
    # market capitalisation
    r"\bmarket\s+cap(?:s|italization|italisation|italizations)?\b",
    # a company's market value, bare too ("Verify Nvidia's market value") — never the accounting
    # term "fair market value"
    r"(?<!fair\s)\bmarket\s+value\b",
    # index levels
    r"\b(?:index|indices)\s+(?:level|levels|value|close|closing)\b",
    r"\b(?:level|close|closing\s+level)\s+of\s+(?:the\s+)?" + _MD_INDEX + r"\b",
    r"\b(?:where|what)(?:'s|\s+is|\s+was|\s+did|\s+are)\s+(?:the\s+)?" + _MD_INDEX + r"\s+(?:at|trading|today|now|"
    r"close|closed|closing|end|ended|ending|level|finish|finished)\b",
    # highs, lows, targets, volume
    r"\b(?:52|fifty[\s-]two)[\s-]week\s+(?:high|low|range)\b",
    r"\ball[\s-]time\s+(?:high|low)s?\b",
    r"\bprice\s+targets?\b", r"\btarget\s+price\b",
    r"\btrading\s+volume\b", r"\bvolume\s+today\b",
    # exchange rates
    r"\bexchange\s+rates?\b", r"\b(?:fx|forex|currency)\s+(?:rates?|quotes?|prices?)\b", r"\bforex\b",
    r"\bconversion\s+rate\b",
    r"\b" + _MD_CCY + r"\s{0,2}[/-]\s{0,2}" + _MD_CCY + r"\b",
    r"\b(?:eur|gbp|aud|nzd)usd\b", r"\busd(?:jpy|cad|chf|cny|cnh|inr|krw|hkd|sgd|mxn|brl)\b",
    r"\b" + _MD_CURRENCY_WORD + r"\s+(?:to|vs\.?|versus|against|in)\s+(?:the\s+)?" + _MD_CURRENCY_WORD + r"\b",
    # "the euro dollar rate", "dollar yen exchange rate", "the dollar rate" (never "the real rate
    # of return": `real` is a currency word only beside another one)
    r"\b" + _MD_CURRENCY_WORD + r"[\s/-]{1,3}" + _MD_CURRENCY_WORD + r"\s+(?:exchange\s+)?rates?\b",
    r"\b(?:dollar|euro|yen|pound|sterling|yuan|renminbi|rupee|franc|peso)\s+(?:exchange\s+)?rates?\b",
    r"\bhow\s+much\s+is\s+(?:a|one|1)\s+(?:dollar|euro|yen|pound|yuan|rupee|bitcoin|btc)\b",
    # the VIX and the DXY (neither is in Caydex data)
    r"\bvix\b", r"\bvolatility\s+index\b", r"\bfear\s+gauge\b",
    r"\bdxy\b", r"\b(?:us\s+|u\.s\.\s+)?dollar\s+index\b",
)), re.IGNORECASE)


def is_market_data_question(text: Optional[str]) -> bool:
    """True for a price / quote / % move / market cap / index level / FX rate / exchange rate /
    VIX / DXY / dollar-index ask. Pure, English-only, linear-time on a capped input, never raises."""
    try:
        t = _fold_web_text(text)
        return bool(t is not None and _MARKET_DATA_RE.search(t))
    except Exception as e:  # noqa: BLE001
        logger.warning("market-data classifier failed (%s)", type(e).__name__)
        return False


# ═════════════════════════════════════════════════════════════════════════════
# WEB FALLBACK TOPIC — a category label for the automatic tier's SHADOW logging only
# ═════════════════════════════════════════════════════════════════════════════
#
# `AUTO_WEB_SHADOW category=<label>` tells the owner which kinds of question would reach the
# automatic web search, before it is switched on. It decides NOTHING: the gate never reads it. The
# label is a closed vocabulary (never message text), first match wins in table order, and a
# message that matches no row is "other".
WEB_FALLBACK_TOPICS = (
    "lawsuit_regulatory", "product_launch", "guidance_commentary", "ipo_calendar",
    "macro_calendar", "filing_text", "private_company", "event", "other",
)
_TOPIC_TABLE = (
    ("lawsuit_regulatory", re.compile(
        r"\b(?:lawsuits?|sued|suing|sues|class[\s-]action|settlements?|probes?|investigations?|"
        r"antitrust|doj|department\s+of\s+justice|ftc|subpoena\w*|fined|penalt(?:y|ies)|recalls?|"
        r"recalled|regulators?|regulatory|indict\w*|court|ruling|verdict|litigation|injunctions?|"
        r"sec\s+(?:charges?|probe|investigation|filed|sued|fine))\b", re.IGNORECASE)),
    ("product_launch", re.compile(
        r"\b(?:launch\w*|unveil\w*|release\s+date|rollout|rolled\s+out|new\s+(?:product|model|"
        r"phone|chip|device|feature)s?|debut\w*|keynote)\b", re.IGNORECASE)),
    ("guidance_commentary", re.compile(
        r"\b(?:guidance|outlook|earnings\s+call|conference\s+call|on\s+the\s+call|investor\s+day|"
        r"management\s+said|(?:ceo|cfo)\s+(?:said|says|comments?)|commentary|transcripts?)\b",
        re.IGNORECASE)),
    ("ipo_calendar", re.compile(
        r"\b(?:ipos?|going\s+public|go\s+public|direct\s+listing|spacs?|listing\s+date|"
        r"upcoming\s+listings?)\b", re.IGNORECASE)),
    ("macro_calendar", re.compile(
        r"\b(?:fomc|fed\s+meeting|rate\s+decision|cpi\s+(?:release|report|print)|jobs\s+report|"
        r"non[\s-]?farm|payrolls|economic\s+calendar|gdp\s+(?:release|report)|"
        r"next\s+(?:fed|cpi|jobs))\b", re.IGNORECASE)),
    ("filing_text", re.compile(
        r"(?:\b(?:8|10|20|6)-[kqf]\b|\bs-1\b|\bproxy\b|\brisk\s+factors?\b|\bannual\s+report\b|"
        r"\bfootnotes?\b|\bthe\s+filing\b)", re.IGNORECASE)),
    ("private_company", re.compile(
        r"\b(?:private\s+compan(?:y|ies)|privately[\s-]held|start[\s-]?ups?|pre[\s-]ipo|"
        r"funding\s+rounds?|series\s+[a-h]\s+(?:round|funding)|openai|spacex|stripe|databricks|"
        r"bytedance|xai)\b", re.IGNORECASE)),
    ("event", re.compile(
        r"\b(?:merger|mergers|acqui(?:re|res|red|ring|sition|sitions)|buyout|takeover|spin[\s-]?offs?|"
        r"layoffs?|job\s+cuts|resign\w*|steps?\s+down|stepped\s+down|appoint\w*|hired|fired|"
        r"partnerships?|bankruptcy|chapter\s+11|strikes?|outages?|hack\w*|breach\w*|scandal\w*)\b",
        re.IGNORECASE)),
)


def web_fallback_topic(text: Optional[str]) -> Optional[str]:
    """The automatic tier's shadow-log category (`WEB_FALLBACK_TOPICS`), or None for a
    non-string / blank message. Used ONLY for counts-only logging. Pure, never raises."""
    try:
        t = _fold_web_text(text)
        if t is None:
            return None
        for label, rx in _TOPIC_TABLE:
            if rx.search(t):
                return label
        return "other"
    except Exception as e:  # noqa: BLE001
        logger.warning("web topic classifier failed (%s)", type(e).__name__)
        return None


# ═════════════════════════════════════════════════════════════════════════════
# ANSWER ASK KIND — what kind of answer a question asks for, for counts-only logging (2026-12-10)
# ═════════════════════════════════════════════════════════════════════════════
#
# `CHAT_ANSWER_SHAPE ask=<label>` (`chat_answer_shape.log_answer_shape`) splits the rate of answers
# that open with a deflection by the KIND of question — the owner's 2026-12-10 goal is that Cay AI
# answers every question first, with a labelled estimate where one is asked for. Like
# `web_fallback_topic`, it decides NOTHING: no prompt, gate or tool reads it. Closed vocabulary
# (never message text), first match wins in table order, a message that matches no row is "other".
ANSWER_ASK_KINDS = ("probability", "what_if", "estimate", "comparison", "outlook", "other")
_ASK_KIND_TABLE = (
    ("probability", re.compile(
        r"\b(?:chances?|odds|probabilit(?:y|ies)|likelihood|how\s+likely|is\s+it\s+likely|"
        r"likely\s+to|risk\s+of|at\s+risk\s+of|percent\s+chance)\b|%\s*chance", re.IGNORECASE)),
    ("what_if", re.compile(
        r"(?:^|[.?!]\s*)what\s+if\b|\bwhat\s+(?:would|will)\s+happen\s+(?:if|when)\b|\bsuppose\b|"
        r"\bimagine\b|\bhypothetical(?:ly)?\b|\bin\s+a\s+scenario\b|"
        # "What happens to Apple's earnings if iPhone sales drop?" — the condition after a short
        # object, inside the same question (bounded, never past a sentence end).
        r"\bwhat\s+(?:happens|would\s+happen|will\s+happen|could\s+happen)\s+to\b[^.?!]{1,80}?"
        r"\b(?:if|when|should)\b", re.IGNORECASE)),
    ("estimate", re.compile(
        r"\b(?:how\s+(?:much|many|long|big|large|fast)|estimates?|estimated?|roughly|approximately|"
        r"ballpark|runway|worth|size\s+of|market\s+size|tam\b|break[\s-]?even)", re.IGNORECASE)),
    ("comparison", re.compile(
        r"\b(?:vs\.?|versus|compared?\s+(?:to|with)|comparison|better\s+than|worse\s+than|"
        r"relative\s+to|(?:its|their)\s+peers|rivals?|competitors?)\b|"
        # "Which has the stronger balance sheet, Ford or General Motors?" — "which" with a
        # comparative in the same question ("Which company makes the iPhone?" stays other).
        r"\bwhich\b[^.?!]{0,80}?\b(?:better|worse|stronger|weaker|cheaper|pricier|safer|riskier|"
        r"bigger|larger|smaller|higher|lower|faster|slower|more|less|best|worst|strongest|weakest|"
        r"cheapest|safest|biggest|largest)\b", re.IGNORECASE)),
    ("outlook", re.compile(
        r"\b(?:outlook|future|next\s+(?:year|quarter|decade|\d+\s+years?)|in\s+\d+\s+years?|"
        r"by\s+20\d\d|over\s+the\s+next|long[\s-]term|going\s+forward|will\s+(?:it|they|the)|"
        r"where\s+(?:will|could|is)\s+\w+\s+(?:be|go|head(?:ed|ing)?)|"
        # "… two years from now?", "in three years", "a decade from now".
        r"(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|a\s+few|several|"
        r"a\s+couple(?:\s+of)?)\s+(?:years?|quarters?|months?|decades?)\s+from\s+now|"
        r"in\s+(?:a|one|two|three|four|five|six|seven|eight|nine|ten|a\s+few|several)\s+"
        r"(?:years?|decades?)|(?:could|would|will|might)\s+\w+(?:'s)?\s+(?:\w+\s+){0,3}?look\s+like)\b",
        re.IGNORECASE)),
)


def answer_ask_kind(text: Optional[str]) -> Optional[str]:
    """The answer-shape log's question kind (`ANSWER_ASK_KINDS`), or None for a non-string /
    blank message. Used ONLY for counts-only logging. Pure, linear-time on a capped input,
    never raises."""
    try:
        t = _fold_web_text(text)
        if t is None:
            return None
        for label, rx in _ASK_KIND_TABLE:
            if rx.search(t):
                return label
        return "other"
    except Exception as e:  # noqa: BLE001
        logger.warning("answer ask-kind classifier failed (%s)", type(e).__name__)
        return None
