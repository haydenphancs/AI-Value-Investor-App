"""Stock-index moves over more than one session (PURE, stdlib only).

The Updates Market card is written once and then shown for hours, or for days over a holiday
weekend. "The S&P 500 up nearly 7% in the past week" (2026-12-24; that week was +1.8%) can be
wrong when it is written, since no code checks a point's figure against the stories, and it goes
out of date while the card is on screen. One named day's move stays true.

``index_period_moves`` finds a sentence that has all of these:

* a stock index as the thing that moved ("S&P 500 earnings rose 12%" is not one);
* a percentage tied to a move word ("up", "gained", "a 7% rally");
* a period of more than one session that belongs to that figure.

WHOSE TIME IS IT? "Fell 0.6% on fears of a shutdown this week" and "gained 1.8% on rate-cut
optimism this week" are built alike: no grammar tells the day's move from the week's, and two
attempts to list the words that do each lost everyday sentences. So:

* only small words between the figure and the period, on either side: the period is the
  figure's ("up 7% so far this year", "for the week, the Dow gained 1.9%");
* anything else between them: it counts only for a figure no ordinary session makes
  (``_MORE_THAN_A_DAY``), and never beside a named day.

A forecast, an average over many years, an "if" and a mark that was passed or was not ("its
third drop of more than 1%", "without a 5% pullback") are not moves.

HOW. The sentence is copied in lower case, with its index names, percentages and times painted
over by capital letters of the same length, so the rules below read like grammar::

    with the IIIIIII up nearly FF in the PPPPPPPPP

    I index name    F percentage    D one session    P more than one session
    O a period the figure comes before or after ("after a strong week")
    N a time that is not the figure's ("its biggest gain since March", "next year")

The text is cut at ``_MAX_TEXT``. A rule that may repeat for as long as it likes reads one mark
or one whole word at a time and never takes a word back (``_words``): "(?:[A-Z]+|the|…)*" over
one painted name has 2^n ways to fail, and an ordinary sentence held the server for minutes.
"""

from __future__ import annotations

import re
from typing import Callable, List, Tuple, Union

#: A card's field is at most a few hundred characters.
_MAX_TEXT = 1200
#: A returned sentence is quoted in a log line and in the repair prompt.
_MAX_QUOTE = 140
#: Percent. A stock index seldom moves this far in one session, and the reports of such a day
#: name it.
_MORE_THAN_A_DAY = 5.0


def _any(*lines: str) -> str:
    """An alternation of space-separated words (``_`` stands for a space inside one)."""
    return "|".join(w.replace("_", r"\s+") for line in lines for w in line.split())


def _words(*alternations: str) -> str:
    """One word of the lists, read whole: each word once, the longest first ("up to" before
    "up"), and never given back. For a rule that repeats without a limit."""
    once = dict.fromkeys("|".join(alternations).split("|"))
    return rf"(?>(?:{'|'.join(sorted(once, key=len, reverse=True))})\b)"


# ── Words ─────────────────────────────────────────────────────────────────────

_MOVE = _any(
    "up down higher lower rise rises rose risen rising climb climbs climbed climbing jump",
    "jumps jumped jumping surge surges surged surging soar soars soared soaring rally rallies",
    "rallied rallying gain gains gained gaining advance advances advanced advancing add adds",
    "added adding increase increases increased increasing spike spikes spiked leap leaps leapt",
    "rebound rebounds rebounded rebounding recover recovers recovered recovering return returns",
    "returned returning bounce bounces bounced bouncing fall falls fell fallen falling drop",
    "drops dropped dropping decline declines declined declining slide slides slid sliding slip",
    "slips slipped slipping sink sinks sank sunk tumble tumbles tumbled tumbling plunge plunges",
    "plunged plunging plummet plummets plummeted lose loses lost losing loss losses shed sheds",
    "shedding dip dips dipped dipping retreat retreats retreated retreating decrease decreases",
    "decreased slump slumps slumped crash crashes crashed correction pullback sell-off selloff",
    "run run-up move moves moved pop popped ease eases eased tack_on tacks_on tacked_on put_on",
    "puts_on pull_back pulls_back pulled_back give_back gives_back gave_back given_back",
)
#: Between a move word and its figure ("up nearly F", "rose by more than F") or between the
#: figure and its noun ("a F total return").
_SIZE = _any(
    "by a an the its of about around nearly almost roughly approximately some just only over",
    "under more less than at least most as_much_as up_to close_to well another further",
    "additional combined total cumulative whopping hefty solid strong sharp sharply",
    "slight slightly steep modest modestly impressive remarkable robust estimated full",
    "collective and or between higher lower",
)
#: What an index does before its move: "has now", "closed the week", "posted a".
_HELPER = _any(
    "is are was were be been being has have had having now still already also just again currently",
    "recently broadly finally even both all each together then closed closes closing ended ends",
    "ending finished finishes finishing settled opened stands stood sits remains remained trades",
    "traded posted posts logged notched recorded saw seen delivered booked scored enjoyed managed",
    "suffered extended wrapped on_track on_pace on_course set poised heading headed edged inched",
    "ticked crept eked_out",
)
#: Those, with the small words around them.
_LINK = _HELPER + "|" + _any(
    "a an the its it they their by with at for of on to index average averages composite futures",
    "s",
)
#: Between a figure and the time it was made in: "F so far in P", "F as of P".
_TAIL = _any(
    "so_far as_of in for on over during through throughout within across the its just now from",
    "versus vs against compared_with compared_to respectively than",
)
#: Nouns that make an index name an adjective: "S&P 500 earnings", "the Nasdaq's members".
_OTHER_NOUN = _any(
    "earnings profit profits revenue revenues sales income eps margin margins dividend",
    "dividends buyback buybacks valuation valuations multiple multiples yield yields ratio p/e",
    "price-to-earnings company companies firm firms member members constituent constituents",
    "component components name names stock stocks share shares sector sectors fund funds etf",
    "etfs volatility volume options inc inc. corp corp. chemical global ratings leader leaders",
    "laggard laggards bellwether bellwethers winner winners loser losers performer performers",
    "giant giants heavyweight heavyweights target targets forecast forecasts interest breadth",
    "exposure flows inflows outflows assets weight weighting concentration cap capitalization value",
)
#: What a stock rises or falls on, and a word for the rise itself: "on gains in Nvidia".
_OF_A_STOCK = _any(
    "gain gains loss losses jump rally surge slide drop decline rise rebound advance slump",
    "sell-off selloff strength weakness results earnings profit profits guidance outlook forecast",
    "sales numbers orders deal contract win warning",
)
_MONTH_NAMES = ("january february march april may june july august september october november "
                "december")
_PLACES = ("america asia brazil britain canada china europe france frankfurt germany hong india iran "
           "israel italy japan kong korea london mexico paris russia seoul spain switzerland taiwan "
           "tokyo ukraine vietnam")
_PEOPLE = "Bessent|Fed|Powell|Trump|Waller|Warsh"
#: With a capital, and no company: "on strong demand in Asia", "on calmer words from Warsh". A word
#: that opens a company's name too stands with the next one ("North American Construction"), or
#: counts only without one ("in Shanghai", never "in Shanghai Electric").
_NO_COMPANY = "|".join(word.capitalize() for word in (
    _MONTH_NAMES + " " + _PLACES + " beijing berlin brussels gaza moscow tehran washington brent "
    "chair chairman congress governor president saudi secretary").split()
) + (rf"|{_PEOPLE}|ADP|AI|CPI|GDP|ISM|OPEC|PCE|PPI|VIX|WTI|Treasur\w+|[A-Z]{{2,4}}s"
     r"|(?:Q[1-4]|Australia|Mumbai|Shanghai|Sydney|Toronto)(?![\s-]+[A-Z])"
     r"|(?:North|South)\s+Korea|South\s+Africa|New\s+(?:York|Zealand)|Silicon\s+Valley"
     r"|Wall\s+Street|Black\s+Friday|Cyber\s+Monday|Big\s+(?:Tech|Oil|Pharma)")
_COUNT = (
    r"(?:\d+|(?:a\s+)?(?:couple(?:\s+of)?|few)|several|two|three|four|five|six|seven|eight|"
    r"nine|ten|eleven|twelve)"
)
_RUN = r"(?:(?:full|straight|consecutive|trading|business|short|successive)\s+)*"
#: ("A half-day session", "the second half of the session" and "a year-end rally" are none.)
_UNIT = (
    r"(?:(?:week|month|quarter|year|decade)(?!-end)"
    r"|half(?!-|\s+(?:hour|day|an)\b|\s+of\s+(?:the\s+)?(?:session|day|trading)\b))"
)
_UNITS = r"(?:weeks|months|quarters|years|decades|days|sessions)"
_MONTH = (
    r"(?:(?:january|february|march|april|may|june|july|august|september|october|november|"
    r"december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?)"
)
_MONTH_OR_YEAR = rf"(?:{_MONTH}(?!\s*\d)|(?:19|20)\d\d\b)"
_DATE = rf"(?:{_MONTH}\s*\d{{1,2}}\b|(?:mon|tues|wednes|thurs|fri)day\b)"
#: The rest of "since …" or "… in six months", up to the end of its clause.
_REST = r"(?:(?!\b(?:and|but|while|as|with)\b)[^,;:()A-Z]){0,60}"

#: Behind "Wall Street": its banks, with their people and their pay ("has added F more jobs", "added
#: 4,000 jobs", "lost F of its staff"). What else is lost or gained is the market's ("F of its value"),
#: and so is a move beside somebody else's jobs ("rallied after the economy added 119,000 jobs") …
_THE_BANKS = (
    rf"\s+(?:(?:{_HELPER}|{_SIZE}|{_MOVE}|to)\s+){{1,7}}"
    r"(?:\d[\d,]*\s+(?:more\s+|new\s+)?"
    r"|F+\s+(?:(?:fewer|more(?!\s+(?:this|in|over|since|for|on)\b))\s+"
    r"|(?:(?:of|to)\s+(?:its|their|the(?!\s+[a-z]+\s+of\b)|all)|from\s+(?:its|their))\s+)"
    r"(?:(?!(?:as|on|amid|before|after|when|while|for|and|despite|in)\b)[a-z-]+\s+){0,2})"
    r"(?:jobs|people|positions|roles|staff|staffers|workforce|headcount|payrolls?|employees|workers"
    r"|bankers|traders|brokers|analysts|bonus(?:es)?|pay|salaries|fees|deals|revenues?|profits?"
    r"|branches|offices)\b"
)
#: … "has increased its price targets for Micron", "is losing faith in Nike", "is rallying behind Nvidia".
_THEIR_VIEW = (
    r"\s+(?:behind|aboard|(?:faith|confidence|interest)\s+in|(?:to\s+)?(?:its|their)\s+"
    r"(?:[a-z]+\s+)?(?:targets?|estimates|forecasts?|bets|stakes?|holdings|views?))\b"
)

_INDEX_NAME = (
    r"s\s?&(?:amp;)?\s?p(?:\s*/\s*(?:tsx|asx))?(?:\s+(?:\d{3,4}|midcap\s+400|smallcap\s+600))?"
    r"|nasdaq(?:[-\s]100|\s+composite)?|djia|dow(?:\s+jones)?(?:\s+industrials?)?(?:\s+average)?"
    r"|russell\s+[123]000|nikkei(?:\s+225)?|topix|ftse(?:\s+100)?|dax|cac(?:\s+40)?|hang\s+seng"
    r"|kospi|sensex|nifty(?:\s+50)?|csi\s+300|shanghai\s+composite|(?:euro\s+)?stoxx(?:\s+\d+)?"
    r"|(?:major|main|leading|key|both|three|u\.?s\.?)\s+(?:major\s+|main\s+)?(?:stock\s+)?"
    r"(?:indexes|indices|averages)|stock\s+markets?|the\s+(?:broad(?:er)?\s+|overall\s+)?market"
    r"|(?:u\.?s\.?|american)\s+(?:stocks|equities)"
    r"|(?:benchmark|blue-chip|tech-heavy|small-cap)(?=\s+(?:stock\s+)?(?:index|average)\b)"
    # "Stocks rallied F": the subject, with nothing before it.
    rf"|(?<![a-z0-9]\s)(?:(?:stocks|equities)(?=\s+(?:{_MOVE}|{_HELPER})\b)"
    # "Wall Street is up nearly F", not "Wall Street is bullish on Micron, up F". What it "climbed
    # behind" is a cause.
    rf"|wall\s+street(?=\s+(?:{_MOVE})\s+behind\b)"
    rf"|wall\s+street(?!{_THE_BANKS})"
    rf"(?=\s+(?:(?:{_LINK}|{_SIZE}|F+|week|month|quarter|year|weekly|monthly|annual|"
    rf"yearly)\s+){{0,8}}(?:{_MOVE})\b(?!{_THEIR_VIEW})))"
)
_IN_WORDS = ("one two three four five six seven eight nine ten eleven twelve fifteen twenty "
             "thirty forty fifty").split()
_NUMBER = rf"(?:{'|'.join(_IN_WORDS)})"
_PCT = r"(?:\s?%\+?|\s*(?:percent|per\s+cent|pct)\b)"


#: "its best week since May", "to its lowest in more than three weeks", "a third straight loss".
_RANKED = (
    rf"\b(?:for\s+|in\s+|on\s+)?(?:(?:its|the|their|a|an)\s+)?"
    rf"(?:(?:best|worst|biggest|largest|strongest|weakest|steepest|sharpest|highest|lowest|longest|"
    rf"record|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th)|"
    rf"new|fresh)\s+(?P<what>(?:(?!(?:and|but|as|of|in|with|at|to|time|after|before|on|"
    rf"from|by|for)\b)[a-z-]+\s+){{0,3}}?"
    rf"(?:day|session|{_UNIT}|close|finish|highs?|lows?|records?(?!\s+(?:close|finish|high|low))|"
    rf"level|streak|stretch|trading|performance|showing|rout|"
    rf"start(?:\s+(?:to|of)\s+(?:a|the|any)\s+{_UNIT})?|{_MOVE}))"
    rf"|(?:highest|lowest|strongest|weakest|most|least)(?=\s+(?:since|in)\b))\b"
    rf"(?:\s+(?:since|in|of)\b{_REST}|\s+this\s+{_UNIT}\b)?"
)


# ── Painting ──────────────────────────────────────────────────────────────────

def _lower(text: str) -> str:
    """Lower case, same length ("İ" would become two characters)."""
    return "".join(c.lower() if c.isascii() else c for c in text)


def _ranked(match: "re.Match[str]") -> str:
    """"Its worst day this month" is one day, "its best week since May" a week, and "its
    biggest gain since March" does not say."""
    words = match.group("what") or ""
    if re.search(rf"\b(?:{_COUNT}[\s-]+(?:trading[\s-]+)?(?:day|session)|{_UNIT}|weekly|monthly|"
                 rf"quarterly|yearly|annual)\b", words):
        return "P"
    return "D" if re.search(r"\b(?:day|session|daily|one-day|single-day)\b", words) else "N"


#: In this order: a phrase that is painted can no longer be read as another one.
_PAINT: Tuple[Tuple[Union[str, Callable[["re.Match[str]"], str]], "re.Pattern[str]"], ...] = tuple(
    (mark, re.compile(pattern)) for mark, pattern in (
        ("F", rf"(?<![\w.])(?:[+\-−–]\s?)?(?:\d[\d.,]*(?:{_PCT})?\s*(?:-|–|to|and)\s*[+\-−]?)?"
              rf"\d[\d,]*(?:\.\d+)?{_PCT}|\b{_NUMBER}(?:-{_NUMBER})?\s+(?:percent|per\s+cent)\b"),
        # The name is read whole ("(?>"): "S&P" out of "the S&P 500's laggards" is no index.
        ("I", rf"(?<![\w&/])(?>(?:{_INDEX_NAME})(?:\s+(?:stock\s+)?(?:index|average|futures))?"
              rf"(?:\s+of\s+(?:small|large|big)[a-z]*[-\s](?:(?:cap|company|u\.s\.)\s+)?"
              rf"(?:companies|stocks|caps))?)"
              rf"(?![\w&]|-[a-z])(?!(?:['’]s)?(?:\s+(?!(?:{_MOVE}|{_LINK})\b)[a-z&/'’-]+){{0,2}}"
              rf"\s+(?:{_OTHER_NOUN})(?![\w-]))"),
        # "The I outperforms the I, gaining F P": one subject, and it is an index either way.
        ("I", r"I+\s+(?:(?:has|have|had|is|are|was|were)\s+)?(?:been\s+)?(?:[a-z]+ly\s+)?"
              r"(?:(?:out|under)perform(?:s|ed|ing)?|(?:outpac|outshin|lead|lagg?|trail|topp?|"
              r"surpass|beat|edg)(?:e?s|ed|en|e|ing)?|led|outshone)\s+(?:out\s+)?(?:the\s+)?I+"),
        (_ranked, _RANKED),
        ("P", rf"\bsince\b{_REST}"
              rf"|\bfrom\s+the\s+(?:start|beginning)\s+of\s+(?:the|this)\s+{_UNIT}\b"
              rf"|\bto\s+(?:start|begin)\s+(?:the|this)\s+(?!week)(?:{_UNIT}|{_MONTH_OR_YEAR})\b"),
        # The first session: "opened the year higher", "a quiet start to the week". A year or a
        # month that "started" is more than its first session.
        ("N", rf"\b(?:open(?:s|ed|ing)?\s+(?:(?:to|of)\s+)?(?:the|this|a|its)\s+"
              rf"(?:[a-z-]+\s+){{0,2}}?{_UNIT}|(?:start(?:s|ed|ing)?|beg(?:in|ins|an|inning)|"
              rf"kick(?:s|ed|ing)?(?:\s+|-)off)\s+(?:(?:to|of|off|out)\s+)?"
              rf"(?:(?:the|this|a|its)\s+)?(?:[a-z-]+\s+){{0,2}}?week"
              rf"(?:\s+of\s+(?:the|this)\s+{_UNIT})?)\b"),
        ("N", rf"\b(?:next|coming|following)\s+(?:{_COUNT}\s+)?(?:{_UNITS}|{_UNIT})\b"
              rf"|\bthe\s+{_UNIT}\s+ahead\b"),
        ("P", rf"\b{_UNIT}[-\s](?:to[-\s]date|over[-\s]{_UNIT})\b|\b[wmqy]-?t-?d\b"
              rf"|\b(?:in|for|during|over|through)\s+(?:q[1-4]|h[12])\b"
              rf"|\bover\s+(?:the|that)\s+(?:same\s+)?(?:period|span|stretch)\b"
              rf"|\by/y\b|\byoy\b|\bon\s+an?\s+(?:weekly|monthly|quarterly|yearly|annual)"
              rf"\s+basis\b"),
        ("P", rf"\b(?:past|last|previous|prior|preceding|latest|recent|trailing|final)\s+"
              rf"(?:(?:{_COUNT}\s+)?{_RUN}{_UNITS}|{_RUN}{_UNIT})\b"
              rf"|\b(?:{_MONTH}['’]s\s+)?first\s+{_COUNT}\s+{_RUN}{_UNITS}\b"),
        # "in just six trading days", "over a week"
        ("P", rf"\b(?:over|in|during|for|across|within|after|through)\s+(?:[a-z]+\s+){{0,2}}?"
              rf"(?:{_COUNT}\s+{_RUN}{_UNITS}|(?:a|one)\s+{_RUN}{_UNIT})\b"),
        # "this week", "for the holiday-shortened week", "10% a year"
        ("P", rf"\b(?:this|the|that|a|per|each)\s+(?:[a-z-]+\s+){{0,2}}?{_UNIT}\b"),
        ("P", rf"\b(?:in|for|during|over|throughout|clos[a-z]+|end[a-z]*|finish[a-z]*)\s+"
              rf"(?:(?:out|early|late)\s+)?{_MONTH_OR_YEAR}"),
        # The headline's "Ends Week Up F", "Starts Year Up F", "Caps Week With F Gain", "Up F on
        # Week"
        ("P", rf"\b(?:(?:clos|end|finish|start|begin|began|wrap)[a-z]*|caps?|capped)\s+"
              rf"(?:(?:out|up)\s+)?{_UNIT}\b|\b(?:on|for)\s+(?:week|month|quarter|year)\b(?!-)"),
        # "between Dec. 16 and Dec. 23", "through Dec. 22", "from last Friday"
        ("P", rf"\b(?:between|from)\s+{_DATE}\s+(?:and|to|through)\s+{_DATE}"
              rf"|\b(?:through|as\s+of)\s+{_DATE}|\b(?:from|than)\s+last\s+{_DATE}"),
        # "from its April low", "off April lows"
        ("P", rf"\b(?:from|off)\s+(?:(?:its|the|their)\s+)?(?:[a-z0-9'’-]+\s+){{0,2}}?"
              rf"(?:(?:(?:early|mid|late)-?\s*)?{_MONTH}(?:\s*\d{{1,2}}\b)?|(?:19|20)\d\d|52-week)"
              r"\s+(?:[a-z]+\s+)?"
              r"(?:lows?|highs?|peak|bottom|trough)\b"),
        ("P", rf"\b(?:in|over|during)\s+(?:an?|its|the)\s+{_COUNT}-(?:trading-)?"
              rf"(?:day|session|week|month)\s+(?!losing|winning)[a-z]+\b"),
        # "a F weekly gain", "posted weekly gains", "a five-day rally of F"; "a five-day losing
        # streak" is not the figure's.
        ("P", rf"\b(?:weekly|monthly|quarterly|yearly|annual|(?:19|20)\d\d)"
              rf"(?=\s+(?:F|(?:{_MOVE})\b))"
              rf"|(?:(?<=F\s)|\b(?=[a-z0-9-]+,?\s+(?:F|(?:{_MOVE})\s+of\b)))"
              rf"(?:(?!mid-)[a-z0-9]+-(?:week|month|quarter|year)|"
              rf"{_COUNT}-(?:trading-)?(?:day|session))\b"),
        ("D", rf"(?:\bon\s+)?\b{_DATE}|\b(?:today|yesterday|tonight|overnight|premarket|"
              rf"christmas\s+eve|daily|one-day|single-day|intraday)\b"
              rf"|\b(?:on|for|in|during|at)\s+(?:the|a|one|its)\s+(?:[a-z-]+\s+){{0,2}}?"
              rf"(?:day|session|open|close|bell)\b"
              rf"|\bin\s+(?:early|late|morning|afternoon|midday|extended|regular)\s+trading\b"),
        # "A six-day rally has taken the I up F": near the figure, like the next two.
        ("O", rf"\b{_COUNT}-(?:trading-)?(?:day|session|week|month)\b(?!\s+(?:moving\s+)?average)"),
        # From a high or a low that has no date: "from its peak", "off its record high".
        ("O", r"\b(?:from|off)\s+(?:N+|(?:(?:its|the|their|a)\s+)?(?:[a-z0-9'’-]+\s+){0,2}?"
              r"(?:lows?|highs?|peak|bottom|trough|record))\b"),
        # Before or after a period is not in it: "after a strong week", "with three sessions
        # left P". An "after" with a move of its own ("after falling F P") is left alone.
        ("O", rf"\b(?:after|before|until|despite|amid|following|into|off|ahead\s+of)\s+"
              rf"(?:(?!(?:{_MOVE})\b)[a-z0-9.'’-]+\s+){{0,3}}?P+(?:\s+of\s+P+)?"
              rf"|\bwith\s+(?:[a-z0-9-]+\s+){{1,5}}?left\b(?:\s+(?:in|of|to))?(?:\s+the)?"
              rf"(?:\s*[PN]+)?"
              rf"|\b(?:of|to|into|after|before|following|despite)\s+(?:an?\s+)?(?:[a-z-]+\s+)?"
              rf"{_MONTH_OR_YEAR}"),
    )
)
#: "The index", once a stock index was named. ("The benchmark 10-year yield" is another one.)
_THE_INDEX = re.compile(
    rf"\bthe\s+(?:index\b(?!\s+of\b)|(?:benchmark|gauge)(?=\s+(?:{_MOVE}|{_HELPER})\b|['’]s\b|"
    r"\s*(?:[,.;:)]|$)))"
)
#: "The consumer price index cooled": from here on "the index" is that one.
_OTHER_INDEX = re.compile(r"\b(?:prices?|dollar|confidence|sentiment|activity|cost)\s+index\b")
#: "gained 612 points, or 1.3%" and "1.3% to 6,932.05": the same move, and where it ended.
_POINTS = re.compile(
    r"(?:\bor\s+)?\b\d[\d,]*(?:\.\d+)?\s+points?\b(?:,?\s+or\b)?"
    r"|(?<=[%t]\s)to\s+(?:a\s+record\s+)?\d[\d,]*(?:\.\d+)?"
    rf"(?![\d.,]*\d|{_PCT})(?:\s+points?\b)?"
)


def _blank(match: "re.Match[str]") -> str:
    return " " * len(match.group(0))


def _paint(low: str, index_named: bool) -> str:
    """A sentence in lower case (`_lower`) with the marks of the module's docstring."""
    coded = _POINTS.sub(_blank, low)
    for step, (mark, pattern) in enumerate(_PAINT):
        coded = pattern.sub(
            lambda m, mark=mark: (mark if isinstance(mark, str) else mark(m)) * len(m.group(0)),
            coded,
        )
        if step == 1 and (index_named or "I" in coded) and not _OTHER_INDEX.search(coded):
            coded = _THE_INDEX.sub(lambda m: "I" * len(m.group(0)), coded)
    return coded


# ── Grammar over the painted sentence ─────────────────────────────────────────

#: "up nearly F", "rose F, the I F and the I F" (the last figure), "lifted the I nearly F",
#: "its gain for the year to F".
_MOVE_BEFORE = re.compile(
    rf"(?<!makes )(?<!made )(?<!make )(?<!making )\b(?:(?:{_MOVE}|off)\b|(?:(?:lift|push|boost|driv|"
    rf"carr|pull|drag|knock)[a-z]*|sent|drove)\s+(?:the\s+)?I+)"
    rf"(?:(?:\s+(?:for|in|on|over|so\s+far))?(?:\s+P+)?"
    rf"\s+(?:to|(?:now\s+)?(?:is|was|stands?\s+at)(?:\s+now)?)\b)?"
    rf"(?:[\s,(–—-]+(?:(?:{_SIZE})\b|[A-Z]+)){{0,8}}[\s,(]*$"
)
#: "F gain", "F weekly gain", "F higher".
_MOVE_AFTER = re.compile(rf"[\s-]*(?:(?:{_SIZE}|[PD]+)[\s-]+){{0,3}}(?:{_MOVE})\b")
#: "+1.8%": the sign is the move.
_SIGNED = re.compile(r"[+\-−]\d")
#: "a F jump in oil prices", "a F gain P in tech stocks": something else moved.
_IN_OTHER = re.compile(r"(?:\s+P+)?\s+(?:in|of|for|by)\s+(?!(?:the\s+)?(?:[A-Z]|[a-z-]+\s+I))")
_IN_INDEX = re.compile(r"\s+(?:in|of|for|by)\s+(?:the\s+)?(?:[a-z-]+\s+)?I+")
#: "could deliver a “normal” return of F", "expected to end P up F". What the move before it
#: led to is no forecast ("rose F D to end P up F"), nor is where the index stands ("on pace to
#: end P up F").
_FORECAST = re.compile(
    r"\b(?:could|may|might|will|would|should|can|must|forecasts?|potential|implies|imply|"
    r"expects?|predicts?|projects?|sees?|targets?|(?:is|are)\s+seen)\b"
    r"|(?<![DF]\s)(?<!pace\s)(?<!track\s)(?<!course\s)(?<!set\s)(?<!poised\s)(?<!managed\s)"
    rf"\bto\s+(?!(?:{_SIZE})\b)(?:[a-z]+|P+)\s+(?:(?:(?!with\b)[a-z]+|[A-Z]+)\s+){{0,2}}$"
)
#: "… rallied to end P up F": the same, for a move without a figure of its own.
_LED_TO = re.compile(rf"(?<!to )\b(?:{_MOVE})\s+(?=to\s+(?:close|end|finish|P))")
#: A mark that was passed, or was not: "its third decline of more than F P", "12 gains of at
#: least F", "a daily move of F", "has not fallen F in six weeks".
_A_MARK = re.compile(
    rf"(?:N|\b{_COUNT}\s+(?:[a-z-]+\s+)?(?:{_MOVE})\s+of|D\s+(?:{_MOVE})\s+of)"
    rf"(?:\s+(?:{_SIZE})\b)*\s*$|\b(?:not|never|without|avoid[a-z]*|[a-z]+n['’]t)\b"
)
_OR_MORE = re.compile(r"\s+or\s+(?:more|less|greater|worse|better)\b")
#: Before the index: "when the I drops F in a month".
_IF = re.compile(r"\b(?:if|when|whenever|once|unless)\s+(?:the\s+)?$")
#: What the figure says about many years is no news of this one.
_STATISTIC = re.compile(
    r"(?<!moving )(?<!day )(?<!week )\baverage[ds]?\b|\b(?:annualized|historically|typically|"
    r"usually|days\s+of)\b"
)
_STATISTIC_AFTER = re.compile(
    r"\b(?:on\s+average|annualized|each\s+of|times\s+since|since\s+(?:19\d|20[01])\d)\b"
)
#: "bank stocks in the I", "trading volume on the I", "shares that trailed the I": not the index.
_PART_OF = re.compile(
    rf"\b(?!(?:{_MOVE})\b)[a-z]+\s+(?:in|on|of|for|from|across|among|than|like|versus|"
    r"that\s+[a-z]+)\s+(?:the\s+)?$"
)
#: Where one clause ends and the next begins. (A comma inside "7,000" is not one.)
_BREAK = re.compile(
    r",(?!\d)|[;:()—–]|\s-\s|\b(?:and|but|yet|while|whereas|as|after|before|though|although|"
    r"when|because|(?<!compared )with)\b"
)
#: A clause that starts here has a time of its own ("the I and the I" is one subject).
_NEW_CLAUSE = re.compile(
    r"[;()—–]|(?<!I\s)\band\b|\b(?:but|while|whereas|as|after|before|though|although|when|"
    r"because)\b"
)
#: Nothing between the index and its move but helper words, times and other indexes.
_LINKED = re.compile(rf"(?:[\s'’\"“”&/A-Z-]|{_words(_LINK, _SIZE, _MOVE)})*")
#: The same, across a comma: "P, with the I up F", "a strong P in which the I rose F".
_NEAR = re.compile(rf"(?:[\s,'’\"“”&/A-Z-]|{_words(_LINK, _SIZE, _MOVE, _any('in_which'))})*")
#: A time with a figure of its own ("F P"), not one that this figure ends ("F to end P up F").
_ITS_OWN = re.compile(r"F(?![^,:]*\bto\s+(?:[a-z]+\s+)?$)[^,:]*$")
#: The time right after the figure, and one that belongs to its noun ("this week's report");
#: "this week's rally" and "from last week's close" are the index's.
_TIME_AFTER = re.compile(rf"(?:[\s,(]|{_words(_TAIL)})*([PD])+")
_OWNED = re.compile(rf"['’]s?\s+(?!(?:(?:{_SIZE}|holiday|market|stock)\s+)?(?:{_MOVE}|close)\b)")
#: A clause without a subject of its own: "… and is up", "…, leaving it up", "…, bringing its
#: gain".
_GOES_ON = re.compile(
    rf"\s*(?:(?:{_HELPER}|it|they)\b|[a-z]+ing\s+(?:it|its|them|the\s+I)\b)"
)
#: "… as chip stocks, up F this year, paused", "helped by its largest member, now up F": an
#: aside about its own noun. ("As yields fell, up F" is about the index.)
_ASIDE = re.compile(
    r"\b(?:(?:as|while|whereas|when|because|though|although|and|but)\s+(?:[a-z'’-]+\s+)?"
    rf"(?!(?:{_MOVE}|[a-z]+ed)\b)[a-z'’-]+,(?:[^,;]*,)?\s*(?:{_words(_HELPER)}\s+)*"
    r"|(?:(?:with|after|before|to|(?:strength|weakness)\s+in)\s+(?:[a-z'’-]+\s+)?"
    r"|by\s+(?:[a-z'’-]+\s+){0,3})(?!(?:record|high|low)\b)[a-z'’-]+,(?:[^,;]*,)?"
    r"\s*(?:(?:now|still|already)\s+)?)$"
)
#: "on gains in Nvidia, up F", "helped by strong results at chipmaker Micron, up F": the figure is
#: the company's. Read with the sentence's capitals ("by a rally in tech, up F P" is the index's).
_AT_A_COMPANY = re.compile(
    rf"\b(?:on|by)\s+(?:(?:[a-z'’-]+\s+){{0,3}}(?P<stock>{_OF_A_STOCK})|(?:[a-z'’-]+\s+){{0,2}}[a-z'’-]+)"
    rf"\s+(?:in|at|from|for)\s+(?:(?!the\b)[a-z'’-]+\s+)?(?!(?:{_NO_COMPANY})\b)"
    rf"(?!(?:[A-Z][\w.'’-]*\s+){{1,2}}(?:{_PEOPLE})\b)"          # "Kevin Warsh", "Chicago Fed"
    r"(?:[A-Z][\w.&'’-]*\s+){0,2}[A-Z][\w.&'’-]*,\s*(?:(?:now|still|already)\s+)?$"
)
#: "up F for the week": a wrap-up's words for the index itself, whatever name stands before them.
_FOR_THE_WEEK = re.compile(
    r"[^,;]{0,24}?\b(?:for|on)\s+the\s+(?:holiday-shortened\s+)?(?:week|month|quarter|year)\b",
    re.IGNORECASE)
#: "the I rose F on data showing consumer prices rose": a cause, then another noun with a verb of
#: its own. (Not "the I on that basis has gained" or "its rally on AI optimism has added".)
_ANOTHER_SUBJECT = re.compile(
    rf"\s+(?>(?:{_words(_HELPER)}\s+)*)(?!(?:in|on|at|by|for|of|against|under)\b)\S.{{0,120}}"
    r"\b(?:on|amid|despite|that|show(?:s|ed|ing)?|news|data|reports?|word|signs?)\s+(?:.{0,80}\s)?"
    rf"(?!(?:{_LINK}|{_SIZE}|{_MOVE}|far|that|which)\b)[a-z][a-z.'’-]*\s+"
    rf"(?:(?:{_words(_HELPER)}|[a-z]+ly)\s+)*"
)
#: What it takes when the figure's own words begin with "up" or "down": "that oil is up F".
_ITS_CLAUSE = re.compile(r"\b(?:that|show(?:s|ed|ing)?)\b|\b(?:is|are|was|were)\s+$")
#: "Nvidia's F surge P lifted the I": the surge is Nvidia's. ("Wall Street's", "December's",
#: "Japan's" and "the year's" are the market's.)
_ANOTHERS = re.compile(r"(?<!wall street)(?<=[a-z])" + "".join(
    rf"(?<!\b{word})" for word in
    (_MONTH_NAMES + " " + _PLACES + " australia mumbai shanghai sydney toronto"
     " market stocks year quarter month week").split()) + r"['’]s\b")
#: Before an index that is its clause's subject: "with the", "Meanwhile, the benchmark".
_OPENS = re.compile(
    rf"(?:[\s'’\"“”A-Z]|(?>(?:(?:hong|south|wall)\s+)?[a-z.]+['’]s\b)|" + _words(_any(
        "the a an broad broader benchmark blue-chip tech-heavy large-cap small-cap overall",
        "meanwhile still both also even for in following despite about nearly up down gains",
        "losses of falling rising gaining losing climbing slipping sliding",
    )) + ")*"
)
#: From a figure to an index named after it: "a F rally in the I", "Up F P, the I".
_TO_INDEX = re.compile(
    r"(?:(?>['’]s\b)|[\s,'’\"“”PDON-]|" + _words(_MOVE, _any(
        "the in for by of on over broad broader benchmark has is carried pushed lifted sent took",
        "taken",
    )) + ")*"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])(?<![A-Z]\.)\s+(?=[A-Z\"“'‘(])")


def _clause_before(coded: str, end: int) -> str:
    """The words of ``coded[:end]`` since its last break."""
    lead = coded[:end]
    return lead[max((m.end() for m in _BREAK.finditer(lead)), default=0):]


def _percent(figure: str) -> float:
    """The largest number in "nearly 7%", "5% to 7%" or "seven percent"."""
    numbers = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", figure)]
    values = (*range(1, 13), 15, 20, 30, 40, 50)
    numbers += [float(v) for word, v in zip(_IN_WORDS, values)
                if re.search(rf"\b{word}\b", figure)]
    return max(numbers, default=0.0)


def _covers_a_period(coded: str, lo: int, hi: int, percent: float) -> bool:
    """Does the move at ``lo:hi`` cover more than one session? The time inside it, right after it
    or right before it says so; one further off only for a figure no ordinary session makes."""
    inside = re.search(r"[PD]", coded[lo:hi])
    if (named := _IN_INDEX.match(coded, hi)) is not None:
        hi = named.end()
    after = _TIME_AFTER.match(coded, hi)
    if after is not None and _OWNED.match(coded, after.end()) is not None:
        after = None
    # "rose F D and F P": the time inside is the first figure's.
    if inside is not None and not (after and "F" in coded[lo:lo + inside.start()]):
        return inside.group(0) == "P"
    if after is not None:
        return after.group(1) == "P"
    lead = coded[max((m.end() for m in _NEW_CLAUSE.finditer(coded, 0, lo)), default=0):lo]
    before = re.search(r"([PDO])[^PDO]*$", lead)
    if (before is not None and before.group(1) != "O" and _NEAR.fullmatch(lead, before.end(1))
            and not _ITS_OWN.search(lead[:before.start()].rstrip("PD"))):
        return before.group(1) == "P"
    if percent < _MORE_THAN_A_DAY or "D" in coded:
        return False
    stop = _BREAK.search(coded, hi)
    rest = coded[hi:stop.start() if stop else len(coded)]
    return re.search(r"[PO](?![PO]|['’]s\b)", lead + "|" + rest.split("F", 1)[0]) is not None


def _is_a_companys(said: str, start: int, lo: int, hi: int) -> bool:
    """Is the figure at ``lo:hi`` that of a company named after the index, which ends at ``start``?
    Only behind a word for a stock's move or results, or when the index has its own figure by then:
    "the S&P 500 rose on fresh enthusiasm for OpenAI, up 2.2% this week" is about the index, and so is
    "the Nasdaq fell on weak guidance from Nvidia, losing 2.4% this week"."""
    if _FOR_THE_WEEK.match(said, hi) or re.match(r"[a-z]+ing\b", said[lo:]):
        return False
    named = _AT_A_COMPANY.search(said, start, lo)
    return named is not None and (
        named["stock"] is not None or re.search(r"\d\s?%|\bpercent\b", said[start:lo]) is not None)


def _moved_an_index(coded: str, lo: int, hi: int, said: str) -> bool:
    """Is a stock index the thing that moved at ``lo:hi``? ``said``: the sentence as written."""
    if "I" in coded[lo:hi]:                                     # "rose F, the I F"
        return True
    if coded[hi - 1] != "F" and _IN_INDEX.match(coded, hi):     # "a F gain in the I"
        return True
    names = [m.span() for m in re.finditer(r"I+", coded)]
    earlier = [span for span in names if span[1] <= lo]
    if earlier:
        start, end = earlier[-1]
        gap = re.sub(r"^\s*,\s+which\b", "", coded[end:lo])     # "the I, which has gained F"
        owned = re.match(r"['’]s\b", gap) is not None           # "the I's F gain"
        if _OTHER_INDEX.search(gap):
            return False
        if _FORECAST.search(re.sub(r"\bthe\s+$", "", _clause_before(coded, start))):
            return False
        if _IF.search(coded, 0, start) or (_PART_OF.search(coded, 0, start) and not owned):
            return False
        breaks = [m.end() for m in _BREAK.finditer(gap)]
        if not breaks and _LINKED.fullmatch(gap):
            return True
        if _OPENS.fullmatch(_clause_before(coded, start)) and not (
                re.search(r"[a-z]['’]s\b", gap) or _ASIDE.search(gap)
                or _is_a_companys(said, end, lo, hi)):
            last = gap[breaks[-1]:] if breaks else gap
            if _LINKED.fullmatch(last) or (breaks and _GOES_ON.match(last)):
                return True
            if _ANOTHER_SUBJECT.fullmatch(gap) and (
                    not re.match(r"(?:up|down|higher|lower)\b", coded[lo:])
                    or _ITS_CLAUSE.search(gap)):
                return False
            if not breaks and not re.search(rf"(?<![\w-])(?:{_OTHER_NOUN})(?![\w-])", gap):
                return True                                     # "the I recovered from a F drop"
    later = next((span for span in names if span[0] >= hi), None)
    # "Up F P, the I", not "Bank stocks, up F P, lifted the I": a comma begins no clause here.
    return (later is not None and _TO_INDEX.fullmatch(coded, hi, later[0]) is not None
            and _OPENS.fullmatch(_clause_before(coded.replace(",", " "), lo)) is not None
            and _ANOTHERS.search(_clause_before(coded, lo)) is None)


def _states_a_move(coded: str, low: str, sentence: str) -> bool:
    said = re.sub(_RANKED, _blank, low)         # "its worst start since 2018" is no statistic
    for figure in re.finditer(r"F+", coded):
        lo, hi = figure.span()
        if (after := _MOVE_AFTER.match(coded, hi)) is not None:
            hi = after.end()
            if _IN_OTHER.match(coded, hi):
                continue
        elif (before := _MOVE_BEFORE.search(coded[max(0, lo - 140):lo])) is not None:
            lo = max(0, lo - 140) + before.start()
        elif _SIGNED.match(low, lo) is None:
            continue
        said_before = _clause_before(coded, figure.start())
        if _FORECAST.search(_LED_TO.sub("D ", said_before)):
            continue
        if _A_MARK.search(said_before) or _OR_MORE.match(coded, figure.end()):
            continue
        if _STATISTIC.search(coded, 0, figure.start()) or _STATISTIC_AFTER.search(said, hi):
            continue
        percent = _percent(low[figure.start():figure.end()])
        if _covers_a_period(coded, lo, hi, percent) and _moved_an_index(coded, lo, hi, sentence):
            return True
    return False


def index_period_moves(text: str) -> List[str]:
    """The sentences of ``text`` that give a stock index's percentage move over more than one
    session (each cut to a quotable length). Never raises: a non-str ``text`` gives []."""
    if not isinstance(text, str) or not text.strip():
        return []
    found: List[str] = []
    index_named = False
    for sentence in _SENTENCE_END.split(text[:_MAX_TEXT]):
        low = _lower(sentence)
        coded = _paint(low, index_named)
        index_named = (index_named or "I" in coded) and not _OTHER_INDEX.search(low)
        if _states_a_move(coded, low, sentence):
            found.append(sentence.strip()[:_MAX_QUOTE])
    return found


__all__ = ["index_period_moves"]
