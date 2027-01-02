"""
Shared helpers for insider (Form 4) data: transaction classification AND
name normalization.

Both ``holders_service`` (per-ticker detail view) and ``tracking_service``
(watchlist-wide alerts) need to agree on:
  * which FMP transactionType strings map to buys vs sells
  * which trades carry real signal ("Informative") vs mechanical compensation
    noise like option exercises and tax withholding ("Uninformative")
  * how to render insider names — FMP returns them in messy 'LAST FIRST
    MIDDLE' uppercase form ("ELLISON LAWRENCE JOSEPH"); both surfaces
    should display the natural 'First Middle Last' shape.

Keeping these in one place prevents the alert card, the Holders tab, and
the ticker report's "Insider & Management" section from disagreeing about
the same underlying Form 4 row.

The per-fetch row rules live here too (2026-10-03, NYAX): which security lines are
equity (`is_equity_line`), which rows belong to the issuer at all (`filter_issuer_rows`),
how a Form 4/A replaces the Form 4 it amends (`supersede_form4_amendments`), and the
365-day window (`insider_window_cutoff`). Each surface used to carry its own copy: the
report and the Holders tab kept a row only when its security name contained "common
stock", so every "Ordinary Shares" filer (NYAX, STX, TSM, ...) showed Buys 0 beside a Home
CEO Buys card listing the CEO's purchases.
"""

import logging
import math
import re
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from itertools import groupby
from statistics import median
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)


# A generational suffix belongs at the END of a name, in its own spelling: FMP's
# "ROBERTSON DONALD F. JR" read "Donald F. Jr Robertson" (2026-12-20).
_NAME_SUFFIXES = {"jr": "Jr.", "sr": "Sr.", "ii": "II", "iii": "III", "iv": "IV"}

# One of these in front opens a surname of several words ("ST JOHN FRANK A"), and an article may
# follow it ("de la Parra"). Not "le": in "LE DUY LOAN T" it is the whole surname.
_SURNAME_PARTICLES = frozenset(
    "st de del della di du da dos der den van von vander el mac o' d'".split())
_SURNAME_ARTICLES = frozenset({"la", "las", "los"})

# The SEC tells two filers of one name apart with a tag: "/TX/", "/FI", "/CAN/" or a bare "/".
_FILER_TAG_RE = re.compile(r" ?/(?:[A-Za-z]{2,3}/?)?$")


def _surname_length(parts: List[str]) -> int:
    """How many words of a "LAST FIRST MIDDLE" name are the surname: one, unless a particle opens
    it and a first name is still left behind it. An initial is none: "DU JAMES X" is James Du."""
    words = [part.strip(".").lower() for part in parts]
    n = 1
    while n < len(words) and (
        words[n - 1] in _SURNAME_PARTICLES or (n > 1 and words[n - 1] in _SURNAME_ARTICLES)
    ):
        n += 1
    first_name = any(len(word) > 1 and word not in _NAME_SUFFIXES for word in words[n:])
    return n if first_name else 1


def _without_tag(raw: str) -> str:
    text = " ".join(raw.split())
    return _FILER_TAG_RE.sub("", text) or text


def normalize_insider_name(raw: Optional[str]) -> str:
    """Convert an FMP-style insider name into a natural 'First Middle Last'.

    FMP's `reportingName` comes in two messy shapes:
      - 'ELLISON LAWRENCE JOSEPH'   (uppercase, space-separated, last-first)
      - 'Ellison, Lawrence Joseph'  (mixed case with a comma)

    Both collapse to 'Lawrence Joseph Ellison'. Single-letter middle tokens
    get a period appended ('Sicilia Michael D' → 'Michael D. Sicilia'), and a
    suffix goes last ('GATES WILLIAM H III' → 'William H. Gates III'). The
    SEC's tag at the end ('BALL JAMES R /TX/') is dropped.
    Falls back to 'Insider' for empty/None so callers can render without a
    None-check.

    A surname of several words is seen by the particle in front of it
    ('VAN DER BERG ALICE' → 'Alice Van Der Berg'). Two surnames in a row are
    not: 'GARCIA LOPEZ ANA' reads 'Lopez Ana Garcia'.
    """
    if not raw or not raw.strip():
        return "Insider"
    s = _without_tag(raw).rstrip(".")

    def _tok(t: str) -> str:
        t = t.strip(". ,")
        if not t:
            return ""
        if len(t) == 1:
            return t.upper() + "."
        # title() lowercases letters after the first; for "MC"/"MAC"
        # prefixes this gives "Mcdonald"/"Macarthur" — acceptable
        # without a special lookup table.
        return t[0].upper() + t[1:].lower()

    if "," in s:
        last_part, rest = s.split(",", 1)
        first_middle_part = rest
    else:
        parts = s.split()
        if len(parts) < 2:
            return _tok(s) or "Insider"
        n = _surname_length(parts)
        last_part = " ".join(parts[:n])
        first_middle_part = " ".join(parts[n:])

    suffixes: List[str] = []

    def _words(part: str) -> str:
        kept = []
        for token in part.replace(",", " ").split():
            suffix = _NAME_SUFFIXES.get(token.strip(".").lower())
            if suffix:
                if suffix not in suffixes:
                    suffixes.append(suffix)
            elif _tok(token):
                kept.append(_tok(token))
        return " ".join(kept)

    last_titled, first_middle_titled = _words(last_part), _words(first_middle_part)
    name = " ".join(p for p in (first_middle_titled, last_titled, *suffixes) if p)
    return name or "Insider"


# A name that is an entity, not a person: `normalize_insider_name` reorders "LAST FIRST", which
# turns "Magnetar Financial LLC" into "Financial Llc Magnetar". "Co" and the other short forms
# count only as the last word ("BOEING CO"): in front they are a surname ("CO JOHN").
_ENTITY_RE = re.compile(
    r"\b(?:llc|l\.l\.c|lp|l\.p|llp|inc|corp|corporation|company|fund|funds|trust|partners"
    r"|partnership|holdings|capital|management|ltd|limited|group|advisors|advisers|investments"
    r"|associates|foundation|bank|plc|gmbh|n\.v|s\.a)\b"
    r"|\b(?:co|ag|sa|se|nv|cv|kgaa|board)\b\W*$",
    re.I,
)


_ENTITY_CAPS_RE = re.compile(
    r"\b(?:llc|lp|llp|plc|ag|sa|se|nv|cv|kgaa|ii|iii|iv|vi|vii|viii|ix)\b", re.I)


def _display_name(raw: Any) -> str:
    """A person's name as 'First Middle Last'; an entity's (LLC, fund, trust…) as filed, without
    the SEC's tag."""
    text = _without_tag(raw) if isinstance(raw, str) else ""
    if _ENTITY_RE.search(text):
        if not text.isupper():
            return text
        # "MAGNETAR FINANCIAL LLC" → "Magnetar Financial LLC": the legal form stays in capitals.
        return _ENTITY_CAPS_RE.sub(lambda m: m.group(0).upper(), text.title())
    return normalize_insider_name(raw)


# ── The ONE Form 4 code table (2026-10-08) ─────────────────────────────────────────
#
# `classify_insider_transaction` (the Holders tab, the report, alerts) and
# `plain_transaction_phrase` (Ask Cay AI's ownership tool) both read a code through
# `transaction_family`, so the words a user reads in chat can never describe a row the tab
# counts differently. The family → label map reproduces the classifier exactly as it was
# (P informative buy; pure S informative sell; S+OE / S+DIS / S…EXEMPT, F, D, C and anything
# unknown uninformative sell; A, M, G uninformative buy).
_CODE_PREFIXES = (
    ("P", "purchase"),
    ("S", "sale"),            # refined by `transaction_family` (+OE / +DIS / EXEMPT)
    ("A", "award"),
    ("M", "exercise"),
    ("G", "gift"),
    ("F", "tax_withholding"),
    ("D", "return_to_issuer"),
    ("C", "conversion"),
)
_FAMILY_LABEL = {
    "purchase": "Informative Buy",
    "sale": "Informative Sell",
    "sale_option_exercise": "Uninformative Sell",
    "sale_award_settlement": "Uninformative Sell",
    "sale_exempt": "Uninformative Sell",
    "award": "Uninformative Buy",
    "exercise": "Uninformative Buy",
    "gift": "Uninformative Buy",
    "tax_withholding": "Uninformative Sell",
    "return_to_issuer": "Uninformative Sell",
    "conversion": "Uninformative Sell",
    "other": "Uninformative Sell",
}


def transaction_family(tx_type: Any) -> str:
    """The family of a FMP ``transactionType`` ("S-Sale", "F-InKind", "M-Exempt"…).

    One of the keys of `_FAMILY_LABEL`; "other" for an empty, non-string or unknown code."""
    tx = tx_type.strip().upper() if isinstance(tx_type, str) else ""
    for prefix, family in _CODE_PREFIXES:
        if tx.startswith(prefix):
            if family == "sale":
                if "+OE" in tx:
                    return "sale_option_exercise"
                if "+DIS" in tx:
                    return "sale_award_settlement"
                if "EXEMPT" in tx:
                    return "sale_exempt"
            return family
    return "other"


def classify_insider_transaction(tx_type: str) -> str:
    """Classify a FMP ``transactionType`` string into one of four labels.

    Only open-market purchases (P) and pure sales (S) are informative.
    Composite sale types (S-Sale+OE, S-Sale+DIS) indicate option exercises
    or RSU dispositions paired with sales — these are uninformative because
    they reflect compensation mechanics, not insider sentiment.

      - P-Purchase           → Informative Buy
      - S-Sale (pure)        → Informative Sell
      - S-Sale+OE / +DIS     → Uninformative Sell
      - A-*/M-*/G-*          → Uninformative Buy (awards, exercises, gifts)
      - F-*/D-*              → Uninformative Sell (tax withholding, disposition)

    Reads the shared code table (`transaction_family`).
    """
    return _FAMILY_LABEL[transaction_family(tx_type)]


def _phrase_number(value: Any) -> Optional[float]:
    """A finite, non-negative int/float for the phrase, else None. Bools and strings are not
    figures (the tool's rows are already validated floats; anything else is not trusted)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _phrase_shares(shares: Optional[float]) -> str:
    if shares is None:
        return "an unreported number of shares"
    if float(shares).is_integer():
        text = f"{int(shares):,}"
    else:
        text = f"{shares:,.4f}".rstrip("0").rstrip(".")
    return f"{text} share" if shares == 1 else f"{text} shares"


def _phrase_dollars(value: float) -> str:
    if value >= 1e9:
        return f"${value / 1e9:,.2f} billion"
    if value >= 1e6:
        return f"${value / 1e6:,.2f} million"
    return f"${value:,.0f}"


def plain_transaction_phrase(
    code: Any, shares: Any, avg_price: Any, *, acquired: Optional[bool] = None,
) -> str:
    """One plain-English clause for a Form 4 transaction, from the SAME code table as
    `classify_insider_transaction`.

    The wording is what a model must not get wrong:
      * F (tax withholding) is shares the company kept to pay the tax on vesting stock — NOT
        a sale, and the filing reports no tax amount, so no dollar total is ever given;
      * a pure S is an open-market SALE whose dollar figure is sale PROCEEDS (shares ×
        average price) — never "the tax";
      * M is an option / restricted-stock-unit exercise or conversion, A a grant, G a gift,
        P an open-market purchase.
    `acquired` (the row's A/D flag) only picks the verb where the code alone cannot
    (a gift given or received, a conversion in or out). Never raises; a missing, NaN,
    negative or non-numeric share count or price is left out, never shown as 0.
    """
    family = transaction_family(code)
    count = _phrase_number(shares)
    price = _phrase_number(avg_price)
    price = price if price is not None and price > 0 else None
    amount = _phrase_shares(count)
    at = f" at an average ${price:,.2f}" if price is not None else ""
    if family == "purchase":
        text = f"bought {amount} in the open market{at}"
        if price is not None and count:
            text += f" (about {_phrase_dollars(count * price)} paid)"
        return text
    if family == "sale":
        text = f"sold {amount} in the open market{at}"
        if price is not None and count:
            text += f" (about {_phrase_dollars(count * price)} in sale proceeds)"
        return text
    if family == "sale_option_exercise":
        return f"sold {amount}{at} as part of an option exercise"
    if family == "sale_award_settlement":
        return f"sold {amount}{at} as part of a stock-award settlement"
    if family == "sale_exempt":
        return f"sold {amount}{at} in an exempt transaction"
    if family == "tax_withholding":
        value = f", valued at ${price:,.2f} a share" if price is not None else ""
        return f"had {amount} withheld to cover taxes (not a sale; no tax amount is reported){value}"
    if family == "exercise":
        verb = "disposed of" if acquired is False else "acquired"
        return f"{verb} {amount} through an option or restricted-stock-unit exercise or conversion"
    if family == "award":
        return f"received {amount} as a grant or award"
    if family == "gift":
        if acquired is True:
            return f"received {amount} as a gift"
        if acquired is False:
            return f"gave {amount} as a gift"
        return f"reported a gift of {amount}"
    if family == "return_to_issuer":
        return f"returned {amount} to the company"
    if family == "conversion":
        if acquired is True:
            return f"received {amount} in a conversion from another class or security"
        if acquired is False:
            return f"converted {amount} into another class or security"
        return f"reported a conversion of {amount}"
    label = code.strip()[:20] if isinstance(code, str) and code.strip() else ""
    return f"reported a transaction of {amount}" + (f" (code {label})" if label else "")


# ── Form 4 row predicates (CEO Buys signal, home E2 2026-09-23) ────────
#
# FMP folds every role a reporting person holds into ONE `typeOfOwner` string, officer
# title last: "director, officer: Chief Executive Officer", "director, 10 percent owner,
# officer: President and CEO", "officer: CEO", "10 percent owner". There is no separate
# title field. `ticker_report_data_collector._role_rank` is NOT reused here: it ranks
# "President and CEO" as a president, and importing the agents collector is heavy.

_CEO_RE = re.compile(r"\bceo\b|chief\s+executive", re.I)
# Not the SITTING CEO: a former/retired/incoming one still files Form 4s for a while.
_NOT_SITTING_RE = re.compile(
    r"\b(?:former|retired|previous|past|emeritus|outgoing|elect)\b|\bex[-\s]?(?:ceo|chief)\b", re.I
)
# A title that CONTAINS "CEO" but is someone else's: "Chief of Staff to the CEO", "EVP, Office
# of the CEO", "Deputy CEO", "Spouse of CEO". Adjacency on purpose: "Vice Chairman and CEO"
# IS the CEO, "Vice CEO" is not.
_SUBORDINATE_RE = re.compile(
    r"\b(?:deputy|vice|assistant|associate|regional|divisional|division|segment)[\s-]+"
    r"(?:ceo|chief\s+executive)\b"
    r"|\b(?:to|of)\s+the\s+(?:ceo|chief\s+executive)\b|\bspouse\b",
    re.I,
)
# The CEO of a SEGMENT or a subsidiary, not of the issuer: "CEO, Consumer & Community Banking",
# "President & CEO of Subsidiary Bank", "Chief Executive Officer - Europe". "of the Company"
# stays the company. A comma alone is fine ("CEO, President and Director").
_SEGMENT_RE = re.compile(
    r"(?:\bceo\b|chief\s+executive(?:\s+officer)?)\s*"
    r"(?:[-–—:]\s*\w"
    r"|,\s*(?:consumer|commercial|corporate|global|international|north\s+america|americas|europe"
    r"|emea|asia|apac|wealth|retail|investment|banking|operations|division|segment|group|unit"
    r"|business|subsidiary)\b"
    r"|\s+of\s+(?!the\s+company\b|company\b)\w)",
    re.I,
)
# A CEO title whose last words are a REGION is a segment CEO with no punctuation for
# _SEGMENT_RE to key on: NYAX's "CEO NAYX North America". At most one word may sit between
# the CEO token and the region, and the region must END the title, so a company name that
# merely contains a place ("President & CEO ASRV & Bank", "Chief Executive Officer and
# Director USA Compression", "CEO, Marriott International") is still the issuer's CEO.
# `international` and `usa` are deliberately absent: both are common in company names.
_REGION_TAIL_RE = re.compile(
    r"(?:\bceo\b|chief\s+executive(?:\s+officer)?)\s+(?:[\w.&'-]+\s+)?"
    r"(?:north\s+america|americas|europe|emea|asia(?:\s+pacific)?|apac|latam|latin\s+america"
    r"|china|japan|india|uk)[\s.,;]*$",
    re.I,
)
# A business line right after the CEO token, again with no punctuation for _SEGMENT_RE: JPMorgan's
# "CEO CCB", "Co-CEO CIB", "CEO Asset & Wealth Management" ranked as its CEO, filled the five
# rows of Key Management and left out the CFO and COO (2026-11-06). Named lines only, so a company
# name after the title ("CEO Consumer Portfolio Services") stays the issuer's CEO.
_BUSINESS_LINE_RE = re.compile(
    r"(?:\bceo\b|chief\s+executive(?:\s+officer)?)\s+"
    r"(?:cib|ccb|awm|asset\s*(?:&|and)\s*wealth|asset\s+management|wealth\s+management"
    r"|consumer\s*(?:&|and)\s*community|consumer\s+bank|commercial\s+bank|investment\s+bank"
    r"|corporate\s*(?:&|and)\s*investment)",
    re.I,
)
# Equity share lines, tuned on 11,000 live Form 4 rows (2026-10-03): "Common Stock",
# "Common Shares", "Ordinary Shares", "Class A Ordinary Stock", Alphabet's "Class C Capital
# Stock", REIT/trust "Shares of Beneficial Interest", Canadian "Subordinate Voting Shares".
_COMMON_RE = re.compile(
    r"\bcommon\b|\bordinary\s+(?:shares?|stock)\b|\bcapital\s+stock\b"
    r"|\b(?:shares?|units?)\s+of\s+beneficial\s+interest\b"
    r"|\b(?:subordinate|limited)\s+voting\s+shares?\b",
    re.I,
)
# Not the stock itself, even when the label names it: derivatives, debt, preferred, unit
# awards and deferred-comp equivalents.
# Debt "notes" by their debt shape, not the bare word: "Common Stock (Note 1)" is the stock.
_NON_COMMON_RE = re.compile(
    r"preferred|preference|warrant|debenture|\boptions?\b|\brights?\b"
    r"|\b(?:senior|convertible|subordinated|promissory|exchangeable|secured|unsecured)\s+(?:\w+\s+)?notes?\b"
    r"|\bnotes?\s+(?:due|convertible|exchangeable|payable)\b|^\W*notes?\b"
    r"|restricted stock unit|\bstock\s+units?\b|\brsus?\b|phantom|equivalent|swap"
    r"|\bltips?\b|profits?\s+interests?",
    re.I,
)
# American Depositary Shares/Receipts ARE the stock, but the share-COUNTING surfaces exclude
# them on purpose (owner decision 2026-10-03): one ADS is several ordinary shares (TSM 1:5,
# BABA 1:8), so counting both lines would mix units in the share-denominated insider chart.
# The dollar-denominated alerts (`is_equity_line(strict=False)`) keep them.
_DEPOSITARY_RE = re.compile(r"deposit[ao]ry|\bads\b|\badss\b|\badrs?\b", re.I)
# "Common Stock and associated Preferred Stock Purchase Rights" is the common stock with
# its poison-pill rights attached: that tail must not trip the derivative test above. Only a
# tail ENDING in "rights" is stripped, and BOTH tests then read what is left, so "Common Stock
# with attached Warrants" or "LTIP Units and related Common Stock" are not laundered by it.
_ATTACHED_RIGHTS_TAIL_RE = re.compile(
    r"\s*\b(?:and|with|including)\b[^,;]*?\brights?\b[\s.)]*$", re.I
)
_ROLE_LABEL_MAX = 60


def _officer_title(type_of_owner: str) -> str:
    """The reporting person's OFFICER title, or ``""`` when they are not filing as an officer.

    Only this text may make someone a CEO — never the free-text ``other:`` field on its own
    ("director, other: Retired CEO" and "director, other: Spouse of CEO" are not the CEO).
    Two live shapes (2026-09-23, 3,000 P rows): ``"…officer: <title>"`` for 498 of the 499
    CEO-matching rows, and ``"director, officer, other: President & CEO"`` — the bare officer
    FLAG with its title carried in ``other:`` — which is accepted.
    """
    low = type_of_owner.lower()
    at = low.rfind("officer:")
    if at >= 0:
        title = type_of_owner[at + len("officer:"):]
        cut = title.lower().find("other:")
        if cut >= 0:
            title = title[:cut]
        return " ".join(title.split()).strip(" ,;")
    roles = [part.strip() for part in low.split(",")]
    if "officer" in roles:
        other_at = low.rfind("other:")
        if other_at >= 0:
            return " ".join(type_of_owner[other_at + len("other:"):].split()).strip(" ,;")
    return ""


def officer_title(type_of_owner: object) -> str:
    """Public alias of `_officer_title` (Company Weekly's CFO role, `_insider_buys_common`); ``""`` for a non-string."""
    return _officer_title(type_of_owner) if isinstance(type_of_owner, str) else ""


def is_ceo_role(type_of_owner: object) -> bool:
    """True when a Form 4 ``typeOfOwner`` names the issuer's SITTING CEO / co-CEO.

    Strings only — FMP has sent ``None`` and numbers here, and neither is a role. The match
    runs on the officer title alone (see ``_officer_title``) and rejects former/incoming CEOs,
    someone else's title that merely mentions the CEO, and segment/subsidiary CEOs.
    """
    if not isinstance(type_of_owner, str):
        return False
    title = _officer_title(type_of_owner)
    return (
        bool(title)
        and bool(_CEO_RE.search(title))
        and not _NOT_SITTING_RE.search(title)
        and not _SUBORDINATE_RE.search(title)
        and not _SEGMENT_RE.search(title)
        and not _REGION_TAIL_RE.search(title)
        and not _BUSINESS_LINE_RE.search(title)
    )


def ceo_role_label(type_of_owner: object) -> str:
    """The officer title to show under a CEO's name ("Chief Executive Officer", "President
    and CEO"), else ``"CEO"``."""
    if isinstance(type_of_owner, str):
        title = _officer_title(type_of_owner)
        if title and _CEO_RE.search(title):
            return title[:_ROLE_LABEL_MAX].rstrip()
    return "CEO"


def is_common_stock(security_name: object) -> bool:
    """True for a common / ordinary share line — not preferred, warrants, notes,
    options, rights or RSUs, which a "CEO bought the stock" headline must not count.
    A blank or missing name is False: the CEO headline never counts an unlabeled row
    (the per-ticker surfaces use `is_equity_line`, which keeps them)."""
    if not isinstance(security_name, str):
        return False
    head = _ATTACHED_RIGHTS_TAIL_RE.sub("", security_name[:_SECURITY_NAME_MAX])
    return (
        bool(_COMMON_RE.search(head))
        and not _NON_COMMON_RE.search(head)
        and not _DEPOSITARY_RE.search(head)
    )


# Every regex here reads at most this much of a label (Form 4 security titles are short).
_SECURITY_NAME_MAX = 200


def _is_non_equity(security_name: str) -> bool:
    head = _ATTACHED_RIGHTS_TAIL_RE.sub("", security_name[:_SECURITY_NAME_MAX])
    return bool(_NON_COMMON_RE.search(head))


def is_equity_line(security_name: object, *, strict: bool = True) -> bool:
    """Whether a Form 4 row's security line is the issuer's stock, for the per-ticker
    surfaces (the report's Insider table, the Holders chart and list) and the alerts.

    * blank, ``None`` or a non-string → True: an unlabeled row was always counted on these
      surfaces (Form 3 holdings rows arrive blank), and a number must not crash ``.lower()``;
    * ``strict`` (the default; report + Holders) → ``is_common_stock``, the SAME rule as the
      Home CEO Buys card, so the three surfaces cannot disagree about one row again;
    * ``strict=False`` (watchlist alerts and pushes) → reject only lines that are clearly
      NOT the stock (derivatives, debt, preferred, unit awards). An allow-list there would
      silently drop real alerts on labels like "Class A Limited Voting Shares" or
      "Exchangeable Shares". ADS lines count there: an alert is in dollars, so the
      ADS-to-ordinary unit ratio that keeps them off the share charts does not matter.
    """
    if not isinstance(security_name, str) or not security_name.strip():
        return True
    if strict:
        return is_common_stock(security_name)
    return not _is_non_equity(security_name)


def is_informative(classification: str) -> bool:
    """True when the classification carries real insider-sentiment signal."""
    return classification in ("Informative Buy", "Informative Sell")


def action_word(classification: str) -> str:
    """Return ``"bought"`` or ``"sold"`` from a classification label."""
    return "bought" if "Buy" in classification else "sold"


def classify_for_alerts(tx_type: str) -> Tuple[str, bool]:
    """Convenience for the alerts pipeline.

    Returns ``(action_word, is_informative)`` where ``action_word`` is
    ``"bought"`` or ``"sold"``. Callers that want only real signals can
    gate on the second element.
    """
    classification = classify_insider_transaction(tx_type)
    return action_word(classification), is_informative(classification)


# ── Thesis-bullet self-labeling ───────────────────────────────────────
#
# Bull/Bear thesis bullets on the Ticker Report render with NO section header, so
# each must name its own signal. A bullet like "55 sells ($1.9B) vs 1 buy ($112K)
# in 12 months" is unreadable out of context — the reader can't tell it describes
# INSIDER activity (vs institutions, congress, or analysts, which also have
# buyers/sellers). The synthesis prompt asks the model to write "10 insider
# sales…", but the model doesn't reliably comply, and a leading "Insider:" prefix
# can't survive because narrative_prompts._post_process strips leading "Word:"
# labels. So the label is enforced deterministically, inlined before the sell word.

_THESIS_SELL_RE = re.compile(r"\b(?:sell|sale)\w*", re.I)
_THESIS_BUY_RE = re.compile(r"\bbuy\w*", re.I)
# Other "buyers vs sellers" sources — never relabel one of these as insider.
_THESIS_OTHER_SOURCE_RE = re.compile(
    r"congress|senat|repres|\bhouse\b|institution|hedge|analyst|\bfund", re.I
)


def ensure_insider_label(point: str) -> str:
    """Inject "insider" into a thesis bullet that describes insider buy/sell
    activity but never says so, so the bullet stands on its own.

    Conservative — acts ONLY when the bullet pairs a sell-count with a buy-count
    and a number, isn't already labeled "insider", and doesn't name a different
    source (congress / institutions / hedge funds / analysts). Otherwise the
    bullet is returned unchanged. The label is inlined before the sell word
    ("55 sells…" → "55 insider sells…") rather than prefixed, because a leading
    "Insider:" would be stripped by _post_process downstream.
    """
    if not isinstance(point, str) or not point or "insider" in point.lower():
        return point
    if not (
        _THESIS_SELL_RE.search(point)
        and _THESIS_BUY_RE.search(point)
        and any(ch.isdigit() for ch in point)
    ):
        return point
    if _THESIS_OTHER_SOURCE_RE.search(point):
        return point
    m = _THESIS_SELL_RE.search(point)
    if m.start() == 0:
        # Rare: bullet leads with the sell word — prefix instead of inlining.
        return "Insider " + point[0].lower() + point[1:]
    return f"{point[:m.start()]}insider {point[m.start():]}"


# ── Per-fetch row rules (report + Holders + alerts) ───────────────────
#
# Applied ONCE to the rows a service fetched, in this order, before any builder sees them:
#   filter_issuer_rows → equity lines (is_equity_line) → supersede_form4_amendments
# so the report's table, the Holders chart and the Holders list count the same rows. The
# watchlist alerts run the last two steps (lenient equity mode) but NOT the issuer filter:
# they have no issuer CIK on that path (a recorded gap — a holding company's 10%-owner
# purchases elsewhere can still alert). Pure: no I/O, no logging (callers log what they drop).

INSIDER_WINDOW_DAYS = 365
# Per-symbol insider window fetch (`FMPClient.get_insider_trades_since(symbol=...)`), shared by
# the report collector and the Holders tab. FMP honours limit=1000 per symbol (probed
# 2026-10-03: one page covers 3+ years for AMZN and 4+ for JPM), so 5 pages bound a year
# generously — the same page shape as the CEO drill-down.
INSIDER_PAGE_SIZE = 1000
INSIDER_MAX_PAGES = 5


def insider_window_cutoff(now: Optional[datetime] = None) -> str:
    """The inclusive ``YYYY-MM-DD`` lower bound of the trailing-365-day insider window.

    Every window site compares this STRING against a row's ``insider_row_date``. Two sites
    used to compare a datetime that carried the current time of day, so a trade dated on
    the cutoff day was in the list and the Holders summary but not in the bars or the
    report's table.
    """
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=INSIDER_WINDOW_DAYS)).strftime("%Y-%m-%d")


def insider_row_date(row: Dict[str, Any]) -> str:
    """A row's trade date (``YYYY-MM-DD``), else its filing date, else ``""``. FMP's
    ``filingDate`` can carry a time ("2026-09-22 16:05:00"), so only the date is kept."""
    for key in ("transactionDate", "filingDate"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()[:10]
    return ""


def _normalize_cik(value: object) -> Optional[str]:
    """CIK digits without leading zeros ("0001901279" → "1901279"), else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value <= 0 or value != int(value):
            return None
        return str(int(value))
    text = str(value).strip()
    if not text.isdigit():
        return None
    text = text.lstrip("0")
    return text or None


def filter_issuer_rows(
    rows: Any, issuer_cik: object
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Keep only the rows about THIS issuer's stock.

    FMP's per-symbol insider feed also carries filings the company made as a 10% OWNER of
    OTHER issuers (it keys the symbol on the filing's EDGAR folder): BRK-B's feed holds
    Berkshire's purchases of other companies' "Class A/B Common Stock", which turned the
    BRK-B report into "Net Buying $212.9M" when its own insiders bought $0.5M and sold $20M.
    Those rows carry the other issuer's ``companyCik``.

    Returns ``(kept, dropped)``, ``dropped`` mapping each foreign CIK to its row count.
    A row with no ``companyCik`` is kept (nothing proves it foreign), and an unknown issuer
    CIK keeps every row. A holding-company reorganisation that changed the issuer's CIK
    drops the pre-reorganisation rows; callers log the drop so that stays visible.
    """
    if not isinstance(rows, list):
        return [], {}
    issuer = _normalize_cik(issuer_cik)
    dict_rows = [r for r in rows if isinstance(r, dict)]
    if issuer is None:
        return dict_rows, {}
    kept: List[Dict[str, Any]] = []
    dropped: Dict[str, int] = {}
    for r in dict_rows:
        cik = _normalize_cik(r.get("companyCik"))
        if cik is None or cik == issuer:
            kept.append(r)
        else:
            dropped[cik] = dropped.get(cik, 0) + 1
    return kept, dropped


def insider_reporter_key(row: Dict[str, Any]) -> str:
    """Stable per-person identity: the SEC reporting CIK, else the normalised name.
    ``""`` when neither identifies anyone (``normalize_insider_name`` answers "Insider")."""
    # Normalised, so 1903011, "0001903011" and 1903011.0 are one person, and an all-zero or
    # non-digit CIK falls back to the name instead of pooling unrelated reporters.
    cik = _normalize_cik(row.get("reportingCik"))
    if cik:
        return f"cik:{cik}"
    name = row.get("reportingName")
    if isinstance(name, str) and name.strip():
        normalized = normalize_insider_name(name).lower()
        if normalized and normalized != "insider":
            return f"name:{normalized}"
    return ""


# "Series" names a security exactly as "Class" does: Liberty-style trackers (FWONA/FWONK,
# LBRDA/LBRDK, BATRA/BATRK, QRTEA) file "Series A" and "Series B/C Common Stock". Matching
# only "Class" put every series in ONE amendment group, so a 4/A on one series consumed
# another series' original line (2026-10-07). The word is kept in the token, so a "Class A"
# line and a "Series A" line never merge either.
_SHARE_CLASS_RE = re.compile(r"\b(class|series)\s+[\"'“”]?([a-z0-9])\b", re.I)


def _share_class_token(security_name: object) -> str:
    """"class-a" for "Class A Common Stock", "series-c" for "Series C Common Stock", "" for an
    unclassed line. Grouping on the class or series, not the raw label, lets a 4/A that
    rewords the label ("Ordinary shares" for "Ordinary Shares") still replace its original,
    while BRK-A and BRK-B lines — and Series A and Series C lines — stay apart."""
    if not isinstance(security_name, str):
        return ""
    m = _SHARE_CLASS_RE.search(security_name[:_SECURITY_NAME_MAX])
    return f"{m.group(1).lower()}-{m.group(2).lower()}" if m else ""


def _finite_number(value: object) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# Issuers whose share classes are not worth the same, in common units of the cheaper class.
# One Berkshire Class A converts into 1,500 Class B; a Biglari Class B carries 1/5 of a Class
# A's economic rights; one Erie Class B converts into 2,400 Class A (10-K; Class B is not
# listed). Form 4 lines of both classes reach one report, so without this "21 shares" of
# Class A was added to Class B lines as 21. An issuer not listed here is read 1:1, so a
# dual-class issuer with another ratio needs a row.
_CLASS_UNITS: Dict[str, Dict[str, float]] = {
    "BRK": {"class-a": 1500.0, "class-b": 1.0},
    "BH": {"class-a": 5.0, "class-b": 1.0},
    "ERIE": {"class-a": 1.0, "class-b": 2400.0},
}
# The report symbol names the class the figures are stated in.
_SYMBOL_CLASS: Dict[str, Tuple[str, str]] = {
    "BRK-A": ("BRK", "class-a"),
    "BRK-B": ("BRK", "class-b"),
    "BH-A": ("BH", "class-a"),
    "BH": ("BH", "class-b"),
    "ERIE": ("ERIE", "class-a"),
}
_CLASS_RATIO_TEXT: Dict[str, str] = {
    "BRK": "1 Class A share equals 1,500 Class B shares",
    "BH": "1 Class A share equals 5 Class B shares",
    "ERIE": "1 Class B share equals 2,400 Class A shares",
}
_CLASS_LABEL = {"class-a": "Class A", "class-b": "Class B"}


def symbol_share_class(symbol: object) -> Optional[str]:
    """The class token a listed two-class symbol trades as ("class-b" for BH, "class-a" for BRK-A), or None for every
    other symbol (`_SYMBOL_CLASS`)."""
    entry = _SYMBOL_CLASS.get(str(symbol or "").strip().upper())
    return entry[1] if entry else None


def share_class_note(symbol: object) -> Optional[str]:
    """How to read share totals for an issuer whose classes differ, None for every other."""
    entry = _SYMBOL_CLASS.get(str(symbol or "").strip().upper())
    if entry is None:
        return None
    family, own_class = entry
    return (f"Share totals here are stated in {_CLASS_LABEL[own_class]} terms: "
            f"{_CLASS_RATIO_TEXT[family]}. A person's own holding keeps its filed class.")


def share_class_multiple(symbol: object, security_name: object) -> float:
    """How many shares of `symbol`'s own class one share on this line is worth. 1.0 for an
    issuer outside `_CLASS_UNITS`, and for a line that names no class (never guess a 1,500x)."""
    entry = _SYMBOL_CLASS.get(str(symbol or "").strip().upper())
    if entry is None:
        return 1.0
    family, own_class = entry
    units = _CLASS_UNITS[family]
    token = _share_class_token(security_name)
    if token not in units:
        logger.info("insider: %s line names no known class: %r", symbol, security_name)
        return 1.0
    return units[token] / units[own_class]


def insider_percent_base(listed: Any, company: Any) -> float:
    """The share count an insider's holding is a percent of; 0.0 when none is known.

    The whole `company`'s own (`free_float.company_count`), the count behind its market cap, as for
    the 13F holders. FMP's `listed` count stands in only while that is unknown. It can leave a
    class out (Buffett's estate read 19.5% of Berkshire where it holds 12.8%) or be an old one
    (NuScale's insiders read three times too much, 2026-12-31)."""
    return max(_finite_number(company) or 0.0, 0.0) or max(_finite_number(listed) or 0.0, 0.0)


#: How `insider_row_value` reached a row's dollars.
VALUE_FILED = "filed"
VALUE_ESTIMATED = "estimated"
VALUE_UNPRICED = "unpriced"
#: The nearest close may be this many calendar days before the trade (weekends, halts).
_CLOSE_MAX_GAP_DAYS = 7
#: Told to a model wherever an insider total reaches it. Only when one of these marks is there.
INSIDER_VALUE_NOTE = (
    "A value starting with ~ is an estimate from closing prices, not a filed figure: say "
    "\"about\" and never state it as exact. N/A means a trade's value is unknown: state no "
    "dollar total for that side."
)
#: Told to a model wherever an insider purchase or sale reaches it. The prompt used to ask for the
#: motive, and Teradyne's report called 35 sales "routine estate planning" (2026-12-27). "The
#: data", not "the filings": a Form 4 footnote can name a tax bill or a plan, and we read none.
INSIDER_MOTIVE_NOTE = (
    "The data does not say why an insider bought or sold: never state or suggest a reason."
)


def close_lookup(points: Iterable[Tuple[Any, Any]]) -> Callable[[str], Optional[float]]:
    """`close_on(iso_date)` from (date, close) pairs: the last close on or before that day.

    No forward look: a close after the trade is not its price. A gap of more than a week
    reads None."""
    closes: Dict[str, float] = {}
    for day, close in points:
        value = _finite_number(close)
        if isinstance(day, str) and len(day) >= 10 and value is not None and value > 0:
            closes[day[:10]] = value
    days = sorted(closes)

    def close_on(iso_date: str) -> Optional[float]:
        wanted = str(iso_date or "")[:10]
        index = bisect_right(days, wanted) - 1
        if index < 0:
            return None
        try:
            gap = date.fromisoformat(wanted) - date.fromisoformat(days[index])
        except ValueError:
            return None
        return closes[days[index]] if gap.days <= _CLOSE_MAX_GAP_DAYS else None

    return close_on


def insider_row_value(
    row: Dict[str, Any],
    *,
    symbol: object = "",
    close_on: Optional[Callable[[str], Optional[float]]] = None,
) -> Tuple[float, str]:
    """(dollars, how) for one Form 4 line.

    A line with its own price is shares x price: that price is already per share of the line's
    own class, so the class multiple must NOT touch it. FMP leaves `price` at 0 on real
    open-market rows, which read as $0 and hid Berkshire's CEO buying about $15M of Class A.
    Those use the report symbol's close on the trade date, converted to that symbol's class,
    and are ESTIMATED: never print one as a filed figure. With no close it is UNPRICED, an
    unknown amount, so a caller must not state a dollar total or verdict that it could flip.
    `close_on` comes from `priced_close_lookup`, which refuses a close on another share basis.
    """
    shares = abs(_finite_number(row.get("securitiesTransacted")) or 0.0)
    if shares <= 0:
        return 0.0, VALUE_FILED
    price = _finite_number(row.get("price"))
    if price is not None and price > 0:
        return shares * price, VALUE_FILED
    close = close_on(insider_row_date(row)) if close_on is not None else None
    if close is None or close <= 0:
        return 0.0, VALUE_UNPRICED
    return shares * share_class_multiple(symbol, row.get("securityName")) * close, VALUE_ESTIMATED


def needs_close(rows: Any) -> bool:
    """True when an open-market line carries shares but no price, so a close would value it.
    Uninformative lines (grants, gifts) are never valued, so they never cost a split lookup."""
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(row, dict):
            continue
        if not is_informative(classify_insider_transaction(row.get("transactionType") or "")):
            continue
        price = _finite_number(row.get("price"))
        if (_finite_number(row.get("securitiesTransacted")) or 0.0) and not (price and price > 0):
            return True
    return False


async def insider_split_days(source: Any, symbol: str) -> Optional[List[str]]:
    """Split dates over the insider window, from `corporate_actions_source`. None = could not
    check, which is never "no split": `priced_close_lookup` then refuses every close."""
    rows = await _read_split_rows(source, symbol, "rows with no price stay unvalued")
    return None if rows is None else split_days_of(rows)


def split_days_of(rows: Iterable[Any]) -> List[str]:
    """The dates of `get_split_rows`' rows, oldest first (`priced_close_lookup`'s input)."""
    return sorted(str(r.get("date") or "")[:10] for r in rows if isinstance(r, dict))


async def _read_split_rows(
    source: Any, symbol: str, consequence: str,
) -> Optional[List[Dict[str, Any]]]:
    """`get_split_rows` over the insider window; None (logged) when it could not be read."""
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        rows = await source.get_split_rows(symbol, insider_window_cutoff(), today)
    except Exception as e:  # noqa: BLE001 — a failed lookup degrades to "unknown", never a guess
        logger.warning(
            "[insider-split-lookup] %s: %s: %s — %s", symbol, type(e).__name__, e, consequence,
        )
        return None
    if rows is None:
        logger.warning("[insider-split-lookup] %s: no answer — %s", symbol, consequence)
        return None
    return [r for r in rows if isinstance(r, dict)]


#: The same split dated twice: FMP's traded closes before the last session ahead of a split can be
#: divided twice (measured 2026-12-19: ZYN, WFF), so the derivation names it on two sessions.
_SAME_SPLIT_DAYS = 7


def split_steps(splits: Any) -> List[Tuple[str, float]]:
    """(first session on the new share count, new shares per old share), oldest first, from
    `get_split_rows`' rows. A row with no date or no usable ratio is skipped, and one split counts
    once: named twice for one day, by its simplest name, or dated on two sessions, on the later
    one."""
    found: Dict[date, Tuple[float, float]] = {}
    for row in splits if isinstance(splits, (list, tuple)) else []:
        if not isinstance(row, dict):
            continue
        num, den = _finite_number(row.get("numerator")), _finite_number(row.get("denominator"))
        try:
            day = date.fromisoformat(str(row.get("date") or "")[:10])
        except ValueError:
            continue
        if num and den and num > 0 and den > 0 and num != den:
            found[day] = min((num + den, num / den), found.get(day, (math.inf, 1.0)))
    out: List[Tuple[date, float]] = []
    for day, (_, ratio) in sorted(found.items()):
        if (out and math.isclose(out[-1][1], ratio, rel_tol=1e-9)
                and (day - out[-1][0]).days <= _SAME_SPLIT_DAYS):
            out.pop()
        out.append((day, ratio))
    return [(day.isoformat(), ratio) for day, ratio in out]


def new_split_steps(splits: Any, known: Any) -> List[Tuple[str, float]]:
    """The `split_steps` of ``splits`` that ``known`` has not heard of. One split can carry another
    name or the next session's date there, so any of its splits within a week is the same one."""
    held = [date.fromisoformat(day) for day, _ in split_steps(known)]
    return [
        (day, ratio) for day, ratio in split_steps(splits)
        if all(abs((date.fromisoformat(day) - other).days) > _SAME_SPLIT_DAYS for other in held)
    ]


def splits_since(day: Any, splits: Any) -> str:
    """The `split_steps` after `day` in words ("10-for-1 split of 2025-11-17"), the ones
    `restated_share_count` multiplies a count of that day by; "" for none."""
    day = str(day or "")[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return ""
    named = []
    for on, ratio in split_steps(splits):
        if day < on:
            shares = Fraction(ratio).limit_denominator(10 ** 6)
            named.append(f"{shares.numerator}-for-{shares.denominator} split of {on}")
    return " and the ".join(named)


def restated_share_count(
    shares: Any,
    trade_date: Any,
    splits: Any,
    *,
    price: Optional[float] = None,
    close: Optional[float] = None,
    filed: Any = None,
) -> float:
    """A share count from `trade_date` in TODAY's shares: multiplied by every split dated after
    that day (a trade on a split's first session is already on the new count).

    For share COUNTS only. A filed dollar amount is count x price as filed, which no split
    changes. A Form 4 filed after a split may already state the trade in new shares: the row's
    `price` beside that day's split-adjusted `close` tells, and only splits between the trade
    and the `filed` day are in question (any later one when that day is unknown). An unreadable
    count or date changes nothing."""
    count = _finite_number(shares) or 0.0
    day = str(trade_date or "")[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return count
    known = str(filed or "")[:10]
    if known < day:
        known = ""                   # none, or a typo: nobody files before the trade
    factor = after_filing = 1.0
    for split_day, ratio in split_steps(splits):
        if day < split_day:
            factor *= ratio
            if known and known < split_day:
                after_filing *= ratio
    if factor != after_filing and price and close and price > 0 and close > 0:
        seen = math.log(price / close)
        if abs(seen - math.log(after_filing)) < abs(seen - math.log(factor)):
            factor = after_filing
    if factor == 1.0:
        return count
    out = count * factor
    return out if math.isfinite(out) else count


def insider_row_shares(
    row: Dict[str, Any],
    *,
    symbol: object = "",
    splits: Any = (),
    close_on: Optional[Callable[[str], Optional[float]]] = None,
) -> float:
    """One Form 4 line's shares (positive) in `symbol`'s own class and in today's share count:
    what the report's table, the Holders bars and both summaries add up. Never multiply a price
    by it; dollars come from `insider_row_value`.

    `close_on` is `close_lookup(split-adjusted closes)`, NOT `priced_close_lookup`, which hides
    exactly the days before a split."""
    multiple = share_class_multiple(symbol, row.get("securityName"))
    shares = abs(_finite_number(row.get("securitiesTransacted")) or 0.0) * multiple
    if not splits:
        return shares
    day = insider_row_date(row)
    price = _finite_number(row.get("price"))
    return restated_share_count(
        shares, day, splits,
        price=price / multiple if price else None,
        close=close_on(day) if close_on is not None else None,
        filed=_filing_date(row),
    )


#: A filed price this far from the same day's split-adjusted close is worth a split lookup: two
#: price-series calls, so never made for an ordinary ticker. Below a 5-for-4 split.
_BASIS_UP, _BASIS_DOWN = 1.2, 0.84
#: No nameable split moves a price this far (the classifier stops at 1-for-100).
_BASIS_UNNAMED = 50.0


def prices_per_share(
    rows: Any, close_on: Callable[[str], Optional[float]], symbol: object = "",
    ads_ratio: Optional[float] = 1.0,
) -> List[Dict[str, Any]]:
    """The rows, with the price of ONE share on a line filed with what all its shares were worth.

    Mizuho's page read "1,805 shares at $86929.24": each was worth $48.16. Such a price is further off
    the day's close than any split explains, and it is the line's total only when it lands near that
    close once divided by the line's shares. Of 26,553 stored lines of 12 months that holds for
    Mizuho's 18 and no other (2027-01-01). A line of under about fifty shares stays as filed: a split
    could explain it as well.

    `close_on` is `close_lookup(split-adjusted closes)`, a price per US share; `ads_ratio` is how many
    of these shares one of those is (`read_ads_ratio`), and None, nobody knows, changes nothing. Every
    other row comes back as the very object handed in."""
    out: List[Dict[str, Any]] = []
    for row in rows if isinstance(rows, (list, tuple)) else []:
        price = _finite_number(row.get("price")) or 0.0
        shares = abs(_finite_number(row.get("securitiesTransacted")) or 0.0)
        close = close_on(insider_row_date(row)) if ads_ratio and shares and price > 0 else None
        if close:
            worth = close * share_class_multiple(symbol, row.get("securityName")) / ads_ratio
            if price > worth * _BASIS_UNNAMED and _BASIS_DOWN < price / shares / worth < _BASIS_UP:
                row = {**row, "price": price / shares}
        out.append(row)
    return out


#: The families filed at the day's market price. An award's or a gift's price is 0, an exercise's
#: the option's strike.
_MARKET_PRICED = frozenset({
    "purchase", "sale", "sale_option_exercise", "sale_award_settlement", "tax_withholding"})


def _market_lines(
    rows: Any, close_on: Callable[[str], Optional[float]], symbol: object,
) -> List[Tuple[str, float, float]]:
    """(day, filed price in `symbol`'s class, that day's split-adjusted close) of every line in the
    window that was filed at a market price (`_MARKET_PRICED`)."""
    cutoff = insider_window_cutoff()
    out: List[Tuple[str, float, float]] = []
    for row in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(row, dict) or not is_equity_line(row.get("securityName")):
            continue
        if transaction_family(row.get("transactionType")) not in _MARKET_PRICED:
            continue
        day, price = insider_row_date(row), _finite_number(row.get("price"))
        if day < cutoff or not price or price <= 0:
            continue
        close = close_on(day)
        if close and close > 0:
            out.append((day, price / share_class_multiple(symbol, row.get("securityName")), close))
    return out


def _basis_gaps(
    rows: Any, close_on: Callable[[str], Optional[float]], symbol: object,
) -> List[Tuple[str, float]]:
    """(day, filed price / close) of the `_market_lines` off their close by a split's size."""
    ratios = ((day, price / close) for day, price, close in _market_lines(rows, close_on, symbol))
    return [(day, ratio) for day, ratio in ratios if ratio >= _BASIS_UP or ratio <= _BASIS_DOWN]


#: What a Holders build lists as degraded when a look-up for splits failed: its insiders' share
#: counts may be from before one. Neither the build nor the chat keeps it for a day.
INSIDER_SPLITS_UNREAD = "Insider share basis"


def split_lookup_needed(rows: Any, closes: Iterable[Tuple[Any, Any]], symbol: object = "") -> bool:
    """Could a split change these Form 4 share counts? Free: True when a filed price sits far from
    its own day's split-adjusted close, or a line has no price to compare. False for an ordinary
    ticker, and with no closes held: the caller's own price history failed, which it reports."""
    return needs_close(rows) or bool(_basis_gaps(rows, close_lookup(closes or []), symbol))


async def insider_split_rows(
    source: Any,
    symbol: str,
    rows: Any,
    closes: Iterable[Tuple[Any, Any]],
    *,
    is_adr: bool = False,
    known: Iterable[Any] = (),
) -> Optional[List[Dict[str, Any]]]:
    """The splits to restate this ticker's Form 4 share counts for (`insider_row_shares`).

    `closes` are the (date, split-adjusted close) pairs the caller already holds. [] = nothing to
    restate, with no lookup unless `split_lookup_needed`; None = the lookup was needed and could
    not be made, so a total may mix two share counts. Never raises. Never asked for an ADR: its
    splits are the ADS's, while its Form 4 lines count ordinary shares. `known`: rows of splits the
    caller has found another way, which no unnamed adjustment of their days can hide."""
    pairs = list(closes or [])
    if is_adr or not split_lookup_needed(rows, pairs, symbol):
        return []
    found = await _read_split_rows(source, symbol, "share counts stay as filed")
    far = [d for d, r in _basis_gaps(rows, close_lookup(pairs), symbol)
           if r >= _BASIS_UNNAMED or r <= 1 / _BASIS_UNNAMED]
    if found == [] and far:
        # Too far off for any split `get_split_rows` can name: it leaves a reverse split past
        # 1-for-100 out of its answer.
        day = min(far)
        today = datetime.now(timezone.utc).date().isoformat()
        try:
            unnamed = await source.unclassified_adjustment_dates_or_none(
                symbol, insider_window_cutoff(), today)
        except Exception as e:  # noqa: BLE001 — unknown, stated as unknown
            logger.warning("[insider-split-lookup] %s: %s: %s — share counts stay as filed",
                           symbol, type(e).__name__, e)
            return None
        found_days = split_days_of(known)
        if unnamed is None or any(
                str(d)[:10] > day and str(d)[:10] not in found_days for d in unnamed):
            logger.warning("[insider-split-lookup] %s: a share adjustment with no nameable ratio "
                           "follows a trade — share counts stay as filed", symbol)
            return None
    return found


def priced_close_lookup(
    points: Iterable[Tuple[Any, Any]],
    split_days: Optional[List[str]],
    *,
    is_adr: bool = False,
) -> Optional[Callable[[str], Optional[float]]]:
    """`close_on` for a Form 4 line with no price, or None when no close is comparable.

    The closes are split-adjusted and a Form 4 share count is as filed, so a line dated before
    a split would read 10 times too small after a 10:1 split: it stays unpriced. An ADR's close
    is per ADS while its Form 4 lines count ordinary shares (TSM 1:5, BABA 1:8), so nothing on
    an ADR symbol is priced this way, and `split_days` None means the check could not be made.
    """
    if is_adr or split_days is None:
        return None
    close_on = close_lookup(points)
    last_split = max(split_days, default="")
    if not last_split:
        return close_on

    def after_splits(iso_date: str) -> Optional[float]:
        return close_on(iso_date) if str(iso_date or "")[:10] >= last_split else None

    return after_splits


# ── An ADR: a price per US share, filings in the shares behind it ──────────────────────
#
# FMP's price, market cap and share counts of an ADR are all per US share (ADS). Its insiders' filings
# count ordinary shares, and one ADS can be several of them: Toyota's is ten, so its chairman's
# $544M and 0.21% read $5,440.6M and 2.07% (2026-12-31). Nothing FMP sends gives that number. The
# filings do: the ADS's close of the day, over the price filed for one ordinary share.

#: How many ordinary shares an ADS is, in practice. No 9, 11 or 12: an ADS can trade a tenth dearer
#: or cheaper than its shares do at home, and that must not make another number of a ten.
_ADS_SHARES = (*range(2, 9), 10, 13, 15, *range(20, 51, 5), *range(100, 1001, 100), 2000)
_ADS_NEAR = 0.05
#: Or it is a part of one share (1/2, 1/4). A price filed in another currency can look the same, and
#: the dollars would read several times too high: only when closer, and on several trade days.
_ADS_PARTS = (2, 3, 4, 5)
_ADS_PART_NEAR, _ADS_PART_DAYS = 0.02, 3
#: The trade days that must say the same number. With fewer, two kinds of line stand side by side.
_ADS_AGREE = 0.75
#: So far off the newest trade day alone can be: the stock jumped. A 4-for-3 split at home is further
#: off, and after a 5-for-4 the second sale is as far off as the first.
_ADS_JUMP = 1.3
#: Where the prices cannot tell: the number, and the day it was looked up. A split after that day ends
#: it, of the ADS or of the shares behind it (`_split_at_home`). TSMC's ADS cost 3% to over 20% more than
#: its five shares during 2026, so its filings would read five, six or nothing. Those of the others have
#: no market price of an ordinary share, or one in Taiwan dollars.
#: A new one needs two proofs: the company's own document of the year, and its count of ordinary shares
#: over FMP's count of US shares. Not Sumitomo Mitsui (1.2 since October 1, 2026): FMP's count of it is
#: one of ordinary shares.
_ADS_KNOWN: Dict[str, Tuple[float, str]] = {
    "TSM": (5.0, "2026-12-31"),
    "ASX": (2.0, "2027-01-01"),     # results of Q3 2026 (6-K): NT$6.13 a share, US$0.384 an ADS
    "HMC": (3.0, "2027-01-01"),     # 20-F of March 2026
    "ITUB": (1.0, "2027-01-01"),    # 20-F of 2025: one preferred share
    "LU": (20.0, "2027-01-01"),     # circular of November 2026. Two until October 23, 2026: its 20-F says so still
    "MFG": (0.2, "2027-01-01"),     # its investor page. The cover of its 20-F still says two (until 2020)
    "MUFG": (1.0, "2027-01-01"),    # 20-F of March 2026
    "NIO": (1.0, "2027-01-01"),     # 20-F of 2025
    "NTES": (5.0, "2027-01-01"),    # results of Q3 2026 (6-K)
    "PDD": (4.0, "2027-01-01"),     # 20-F of 2025
    "TAK": (0.5, "2027-01-01"),     # annual report of March 2026
    "TCOM": (1.0, "2027-01-01"),    # results of Q3 2026 (6-K)
    "UMC": (5.0, "2027-01-01"),     # results of Q3 2026 (6-K)
}
#: Filed prices further off than this count the ADS, or the number is no longer true. Only one in Taiwan
#: dollars or yen, thirty to one and more, says nothing against it.
_ADS_KNOWN_NEAR, _ADS_KNOWN_ABROAD = 1.5, 1 / 20
#: What a split at home makes of one share.
_HOME_SPLITS = range(2, 11)


def _nearest_ads_ratio(seen: float, days: int) -> Optional[float]:
    """The number a close of ``seen`` times the filed price stands for; None when near none."""
    if 1 / _BASIS_UP < seen < 1 / _BASIS_DOWN:
        return 1.0
    shares = min(_ADS_SHARES, key=lambda n: abs(seen / n - 1))
    if abs(seen / shares - 1) <= _ADS_NEAR:
        return float(shares)
    parts = min(_ADS_PARTS, key=lambda n: abs(seen * n - 1))
    if days >= _ADS_PART_DAYS and abs(seen * parts - 1) <= _ADS_PART_NEAR:
        return 1.0 / parts
    return None


def _split_at_home(rows: Any, looked_up: str) -> bool:
    """Have the ordinary shares split since that day, and the ADS has not? No price shows it where no line
    has one. What people hold does: before the first trade of a filing it is exactly two to ten times
    what the same person's filing before had left. All five who filed at Sumitomo Mitsui after October 1,
    2026 show its 2-for-1, and none of the other 698 pairs of filings at 31 companies (2027-01-01).

    Direct holdings only: an indirect line does not say whose it is. A split seen before that day is in
    the number already, also for somebody who files for the first time since."""
    direct = [row for row in rows if isinstance(row, dict) and insider_reporter_key(row)
              and _folded(row.get("directOrIndirect")) == "D" and is_equity_line(row.get("securityName"))
              ] if isinstance(rows, (list, tuple)) else []
    left: Dict[Tuple[str, str], set] = {}
    times: Dict[bool, set] = {False: set(), True: set()}
    for filed, filing in groupby(sorted(direct, key=_filing_date), key=_filing_date):
        before: Dict[Tuple[str, str], set] = {}
        after: Dict[Tuple[str, str], set] = {}
        for row in filing:
            owned = _finite_number(row.get("securitiesOwned")) or 0.0
            moved = abs(_finite_number(row.get("securitiesTransacted")) or 0.0)
            if _folded(row.get("acquisitionOrDisposition")) == "A":
                moved = -moved
            holding = insider_reporter_key(row), _share_class_token(row.get("securityName"))
            before.setdefault(holding, set()).add(owned + moved)
            after.setdefault(holding, set()).add(owned)
        for holding, now in before.items():
            then = left.get(holding, set())
            if not then & now:
                times[filed > looked_up].update(
                    new / old for old in then if old > 0 for new in now if new / old in _HOME_SPLITS)
        left.update(after)
    return bool(times[True] - times[False])


def read_ads_ratio(
    rows: Any,
    close_on: Callable[[str], Optional[float]],
    splits: Any = (),
    symbol: object = "",
    expected: Optional[float] = None,
) -> Optional[float]:
    """How many of the ordinary shares its Form 4 lines count one US share (ADS) of this ADR is:
    10.0 for Toyota, 1.0 for Sony. None when its filings do not tell.

    Ask only for an ADR. At any other company a filed price ten times its close is a split
    (`insider_split_rows`); nothing in the prices tells the two apart.

    `close_on` is `close_lookup(split-adjusted closes)`. Only lines filed at the day's market price
    count, never an exercise price. Every trade day has one vote, the middle of its lines: one day's
    thirty tax lines do not decide. A line from before the newest of the ADR's own `splits` has none:
    its price can be that of an old share. Three in four must fit the number, and the newest must
    (`_ADS_JUMP`): after a split at home that the ADS does not follow, only the newest show the new
    one, and for months the old one would give a wrong stake. So a typing error on the newest day
    leaves None until the next line; on an older one it changes nothing.

    A company in `_ADS_KNOWN` has its number without a price, until a split ends it.

    `expected` is what a build of up to a day ago read. It holds where these lines say nothing. When
    they say something else, the ADS has come to stand for another number, or both shares have
    split: nobody knows which, so None."""
    since = max((day for day, _ in split_steps(splits)), default="")
    by_day: Dict[str, List[float]] = {}
    for day, price, close in _market_lines(rows, close_on, symbol):
        if day >= since:
            by_day.setdefault(day, []).append(close / price)
    votes = [median(by_day[day]) for day in sorted(by_day)]          # the newest trade day last
    known, looked_up = _ADS_KNOWN.get(str(symbol or "").strip().upper(), (None, ""))
    ended = bool(known) and (since > looked_up or _split_at_home(rows, looked_up))
    if ended:
        known = None
    found = known or (_nearest_ads_ratio(median(votes), len(votes)) if votes else None)
    if found and votes:
        off = [vote / found for vote in votes]
        if known:
            fits = [far < _ADS_KNOWN_ABROAD or 1 / _ADS_KNOWN_NEAR < far < _ADS_KNOWN_NEAR for far in off]
        else:
            fits = [1 / _BASIS_UP < far < 1 / _BASIS_DOWN for far in off]
            fits[-1] = fits[-1] or (fits[-2] and 1 / _ADS_JUMP < off[-1] < _ADS_JUMP)
        if not fits[-1] or sum(fits) < _ADS_AGREE * len(votes):
            found = None
    if expected is not None and not known and found != expected:
        found = None if votes or ended else expected
    logger.log(
        logging.WARNING if (votes or ended) and found is None else logging.INFO,
        "[insider-ads-ratio] %s: one US share is %s ordinary share(s); its close was %s times the "
        "price filed on %d trade day(s), %s on the newest; expected: %s", symbol,
        "an unknown number of" if found is None else f"{found:g}",
        round(median(votes), 3) if votes else "?", len(votes), round(votes[-1], 3) if votes else "?",
        expected)
    return found


_ACCESSION_RE = re.compile(r"\b(\d{10}-\d{2}-\d{6})\b")


def _filing_id(row: Dict[str, Any]) -> str:
    """The SEC filing a row was read from: the accession number in its ``url`` (else the url
    itself), "" when FMP gave none."""
    url = row.get("url")
    if not isinstance(url, str) or not url.strip():
        return ""
    found = _ACCESSION_RE.search(url[:_FILING_URL_MAX])
    return found.group(1) if found else url.strip()[:_FILING_URL_MAX]


_FILING_URL_MAX = 300


def drop_copied_filings(rows: Any) -> List[Dict[str, Any]]:
    """The rows without the lines one filer repeats in ANOTHER filing of the same day.

    A group of joint filers too large for one Form 4 files several, and FMP names the first
    owner on each: Neos Partners' one sale of 43,650,000 Forgent shares came three times, from
    three filings of 2026-07-08 (2026-12-28: 131M shares and $6.2B shown for a $2.1B sale). It is
    one trade when everything on the line is equal INCLUDING the balance after it: same issuer,
    filer, form, filing day, trade day, ownership, code, security, shares and price. In 28,246
    stored lines no such pair was ever a second trade.

    Lines repeated on ONE filing are separate fills and all count, so of a repeated line the
    filing with the most copies is kept. A line with no balance or no filing address is never
    matched. The rows returned are the very objects handed in, in their order."""
    if not isinstance(rows, (list, tuple)):
        return []
    copies: Dict[Tuple[Any, ...], Dict[str, List[int]]] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        reporter, filing = insider_reporter_key(row), _filing_id(row)
        shares = _finite_number(row.get("securitiesTransacted"))
        balance = _finite_number(row.get("securitiesOwned"))
        if not reporter or not filing or not shares or balance is None:
            continue
        line = (
            _normalize_cik(row.get("companyCik")) or _folded(row.get("symbol")), reporter,
            _form_type(row), _filing_date(row), insider_row_date(row),
            _folded(row.get("directOrIndirect")), _folded(row.get("transactionType")),
            _folded(row.get("securityName")), shares, _finite_number(row.get("price")), balance,
        )
        copies.setdefault(line, {}).setdefault(filing, []).append(i)
    dropped: set = set()
    for filings in copies.values():
        if len(filings) > 1:
            kept = max(filings.values(), key=len)       # the first filing wins a tie
            dropped.update(i for found in filings.values() if found is not kept for i in found)
    if dropped:
        logger.info("[insider-rows] %d line(s) repeated by the same filer in another filing "
                    "counted once", len(dropped))
    return [row for i, row in enumerate(rows) if isinstance(row, dict) and i not in dropped]


def _folded(value: object) -> str:
    return " ".join(value.split()).upper() if isinstance(value, str) else ""


def distinct_trades(rows: Any) -> List[Dict[str, Any]]:
    """One row per transaction. Joint filers (a trust and its trustee) each report the same
    Form 4 line: same issuer, day, code, shares, price, class and post-trade balance, under two
    reporters, so summing them counted Rollins' $50M purchase as $99.9M. Only a line with a
    reported balance can be matched, and only across different reporters (one reporter's copy in
    another filing: `drop_copied_filings`, applied first). The separate rows stay in the feed for
    each person's holdings; this is for totals and trade lists.

    Two people who BOTH hold the shares directly ("D"), each on a filing of their own, own two
    stakes, so their equal lines are two trades: Astera Labs' founders hold equal stakes and sold
    the same number at the same average price on the same days of 2025, and merging them hid one
    founder's sales (2026-12-28). Owners of ONE filing report one trade, whatever its line says."""
    kept: List[Tuple[Dict[str, Any], Optional[Tuple[Any, ...]], str]] = []
    owners: Dict[Tuple[Any, ...], Dict[str, Tuple[set, set]]] = {}
    for row in drop_copied_filings(rows):
        shares = _finite_number(row.get("securitiesTransacted"))
        balance = _finite_number(row.get("securitiesOwned"))
        if not shares or balance is None:
            kept.append((row, None, ""))
            continue
        key = (
            row.get("companyCik") or row.get("symbol"), insider_row_date(row),
            row.get("transactionType"), abs(shares), _finite_number(row.get("price")),
            row.get("securityName"), balance,
        )
        reporter = str(row.get("reportingCik") or row.get("reportingName") or "")
        how, filings = owners.setdefault(key, {}).setdefault(reporter, (set(), set()))
        how.add(_folded(row.get("directOrIndirect")))
        filings.add(_filing_id(row))
        kept.append((row, key, reporter))
    counted = {key: _separate_owners(held) for key, held in owners.items()}
    return [row for row, key, reporter in kept if key is None or reporter in counted[key]]


def _separate_owners(held: Dict[str, Tuple[set, set]]) -> set:
    """Of the reporters of one equal line ({reporter: (ownership codes, filings)}, in feed order),
    those whose copy is a trade of its own: everyone who holds directly on a filing no other of
    them signed. Fewer than two such owners, or a filing FMP does not name: one trade, the first
    reporter's."""
    own: set = set()
    signed: set = set()
    for reporter, (how, filings) in held.items():
        if how == {"D"} and "" not in filings and not filings & signed:
            own.add(reporter)
            signed |= filings
    return own if len(own) > 1 else {next(iter(held))}


# ── One trade = one person, one trade day, one direction (2026-12-28) ─────────────
#
# A Form 4 has one line per price, so one order filled at ten prices read as ten sales: Tesla's
# "67 insider sales" were 10 sales by 4 people. The report's count (`count_insider_trades`, raw
# rows) and its list (`merge_same_day_trades`, the Holders rows) group by the same rule, so the
# table, the list and the month popup show one number. Shares and dollars never change.

#: What `normalize_insider_name` answers for a row without a name. Two of them may be two people,
#: so such a row is never joined with another.
_UNNAMED = "Insider"


def insider_trader_name(row: Dict[str, Any]) -> str:
    """The name the Holders list prints for a row: the filed name, else the CIK."""
    raw = row.get("reportingName") or row.get("reportingCik") or ""
    return _display_name(raw if isinstance(raw, str) else str(raw))


def count_insider_trades(rows: Iterable[Dict[str, Any]]) -> Tuple[int, Optional[int]]:
    """(trades, people) for the Form 4 lines of ONE direction. A line with no share count is not
    a trade (the list drops it too). People is None when a line has no name: unknown, not fewer."""
    trades: set = set()
    people: set = set()
    unnamed = 0
    for row in rows:
        if not _finite_number(row.get("securitiesTransacted")):
            continue
        name = insider_trader_name(row)
        if name == _UNNAMED:
            unnamed += 1
            continue
        people.add(name)
        trades.add((name, insider_row_date(row)))
    return len(trades) + unnamed, None if unnamed else len(people)


def merge_same_day_trades(activities: Iterable[Any]) -> List[Any]:
    """The Holders activity rows with one row per trade, in the order given. A joined row is a
    copy: the rows handed in belong to the Holders answer other readers share."""
    groups: Dict[Tuple[Any, ...], List[Any]] = {}
    for i, row in enumerate(activities):
        key = (i,) if row.name == _UNNAMED else (row.name, row.date, row.transaction_type)
        groups.setdefault(key, []).append(row)
    return [parts[0] if len(parts) == 1 else _one_trade(parts) for parts in groups.values()]


def _one_trade(parts: List[Any]) -> Any:
    """Several lines as one trade: the shares added up at their average price. A line without a
    price is left out of the average, which is then marked estimated; no price at all stays 0."""
    priced = [p for p in parts if p.price_at_transaction > 0]
    shares = sum(abs(p.change_in_millions) for p in priced)
    dollars = sum(abs(p.change_in_millions) * p.price_at_transaction for p in priced)
    estimated = len(priced) < len(parts) or any(p.price_estimated for p in priced)
    return parts[0].model_copy(update={
        "change_in_millions": round(sum(p.change_in_millions for p in parts), 10),
        "price_at_transaction": round(dollars / shares, 2) if shares > 0 else 0.0,
        "price_estimated": True if shares > 0 and estimated else None,
    })


def insider_count_text(row: Dict[str, Any]) -> str:
    """"Sells 10 by 4 insiders" for a prompt, from one row of the report's table. Without the
    people when their number is unknown, or was never stored (reports before 2026-12-28)."""
    text = f"{row.get('type', '?')} {row.get('count', '?')}"
    people = row.get("people")
    if not isinstance(people, int) or isinstance(people, bool) or people < 1:
        return text
    return f"{text} by {people} insider{'' if people == 1 else 's'}"


def insider_prompt_notes(table: Any) -> List[str]:
    """What a model must be told beside the report's Buys/Sells table: how to read an estimated or
    unknown value, and that the data holds no reason. Each only when the table calls for it."""
    rows = [t for t in table if isinstance(t, dict)] if isinstance(table, (list, tuple)) else []
    notes: List[str] = []
    if any(str(t.get("value", ""))[:1] == "~" or t.get("value") == "N/A" for t in rows):
        notes.append(INSIDER_VALUE_NOTE)
    if any((_finite_number(t.get("count")) or 0) > 0 for t in rows):
        notes.append(INSIDER_MOTIVE_NOTE)
    return notes


def _form_type(row: Dict[str, Any]) -> str:
    form = row.get("formType")
    return str(form).strip().upper() if form not in (None, "") else "4"


def _filing_date(row: Dict[str, Any]) -> str:
    """A row's filing date (``YYYY-MM-DD``), the filing identity — the CEO card's too, so the
    two rules agree on the same rows. Two filings on one day read as one filing (identical
    lines on them are all kept, as separate fills); a row without one reads as one filing."""
    filed = row.get("filingDate")
    return str(filed)[:10] if isinstance(filed, str) else ""


def supersede_form4_amendments(rows: Any) -> List[Dict[str, Any]]:
    """Drop the Form 4 lines a later Form 4/A replaces, and the same line filed twice.

    FMP lists an amendment as new rows beside the original's, so every per-ticker total
    counted a restated trade twice: NYAX's CTO filed a 4/A on 2026-09-29 repeating three
    lines of his 09-24 Form 4, and a June 4/A corrected a 13,596-share sale to 12,180 while
    both stayed counted ($6.1M of NYAX insider selling shown against $3.8M filed).

    Generalised from ``signals_service._extract_ceo_buys`` (the CEO card), for every
    transaction type. Rows are grouped by (symbol, reporter, trade date, direct/indirect,
    raw ``transactionType``, share class or series — `_share_class_token`). Within a group,
    the amendment that counts is
    every 4/A filed on the LATEST amendment date, and:

      * when it restates at least as many lines as the originals (a 4/A re-files the whole
        form: NYAX's CTO, JCTC's three new lines for two old ones) it replaces the group;
      * a PARTIAL 4/A (fewer lines) is matched ONE-TO-ONE against the originals: each of
        its lines consumes the identical original (a re-filed line), else the nearest
        original of the same size at a new price, or the same positive price at a new size
        (a correction), else nothing (an omitted line it adds). Every original it did not
        consume is kept. (The CEO card's rule removes EVERY original sharing a size or a
        price with any amended line — harmless on its CEO buys, wrong on a day of round-lot
        sales or $0 awards, so it is not copied: a $0 price matches nothing.)
      * the same (shares, price) line on two filing DATES counts once (the earliest);
        identical lines on one date are separate fills and all count — unless they are one
        filer's copies in several filings, balance included (`drop_copied_filings`).

    Passed through untouched: non-Form-4 rows (Form 3/3A/5 — a missing ``formType`` reads
    as "4"), rows with no reporter identity, and rows with no finite share count. Input
    order (FMP's newest-first) is preserved. Known limits — the 4/A lands in another group
    and both count: it corrects the trade DATE or the transaction code, or its label adds
    a share class the original lacked (a 4/A does not cite the filing it amends).
    """
    if not isinstance(rows, list):
        return []
    # First: one amendment must meet one original, not each of its copies.
    rows = drop_copied_filings(rows)
    keep: set = set()
    groups: Dict[Tuple[str, ...], List[int]] = {}
    for i, row in enumerate(rows):
        reporter = insider_reporter_key(row)
        shares = _finite_number(row.get("securitiesTransacted"))
        if not _form_type(row).startswith("4") or not reporter or shares is None:
            keep.add(i)
            continue
        symbol = row.get("symbol")
        own = row.get("directOrIndirect")
        tx = row.get("transactionType")
        key = (
            symbol.strip().upper() if isinstance(symbol, str) else "",
            reporter,
            insider_row_date(row),
            own.strip().upper() if isinstance(own, str) else "",
            tx.strip().upper() if isinstance(tx, str) else "",
            _share_class_token(row.get("securityName")),
        )
        groups.setdefault(key, []).append(i)

    def _line(i: int) -> Tuple[float, float]:
        price = _finite_number(rows[i].get("price"))
        return (
            round(abs(_finite_number(rows[i].get("securitiesTransacted")) or 0.0), 4),
            round(price, 4) if price is not None else -1.0,
        )

    for members in groups.values():
        amendments = [i for i in members if "/A" in _form_type(rows[i])]
        if amendments:
            latest = max(_filing_date(rows[i]) for i in amendments)
            amended = [i for i in amendments if _filing_date(rows[i]) == latest]
            originals = [i for i in members if "/A" not in _form_type(rows[i])]
            if len(amended) >= len(originals):
                members = amended
            else:
                members = _match_partial_amendment(originals, amended, _line) + amended
        by_line: Dict[Tuple[float, float], List[int]] = {}
        for i in members:
            by_line.setdefault(_line(i), []).append(i)
        for line in by_line.values():
            first = min(_filing_date(rows[i]) for i in line)
            keep.update(i for i in line if _filing_date(rows[i]) == first)
    return [row for i, row in enumerate(rows) if i in keep]


def _match_partial_amendment(originals: List[int], amended: List[int], line) -> List[int]:
    """The originals a partial 4/A leaves standing (see `supersede_form4_amendments`)."""
    remaining = list(originals)
    for a in amended:
        shares_a, price_a = line(a)
        exact = next((o for o in remaining if line(o) == (shares_a, price_a)), None)
        if exact is not None:
            remaining.remove(exact)
            continue
        candidates = []
        for o in remaining:
            shares_o, price_o = line(o)
            if shares_o == shares_a and price_a >= 0 and price_o >= 0:
                candidates.append((abs(price_o - price_a) / max(price_a, price_o, 1e-9), o))
            elif price_o == price_a and price_a > 0:
                candidates.append((abs(shares_o - shares_a) / max(shares_a, shares_o, 1e-9), o))
        if candidates:
            remaining.remove(min(candidates, key=lambda c: c[0])[1])
    return remaining


def prepare_insider_rows(
    rows: Any, issuer_cik: object
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """The per-fetch pipeline for the report and the Holders tab, in its one order:
    ``filter_issuer_rows`` → equity lines → ``supersede_form4_amendments``.

    Returns ``(rows, dropped_foreign_ciks)``. Equity filtering comes BEFORE supersession so
    a derivative line (an option exercise on the same day, same reporter) can never be
    taken for an amendment of a stock line.
    """
    kept, dropped = filter_issuer_rows(rows, issuer_cik)
    equity = [r for r in kept if is_equity_line(r.get("securityName"))]
    return supersede_form4_amendments(equity), dropped


def clean_role_title(title: Optional[str]) -> str:
    """Strip FMP's ``officer:`` tag from a ``typeOfOwner`` / roster title so it reads
    cleanly in the UI ("officer: Chief Executive Officer" → "Chief Executive Officer").
    Other tags (``director,``, ``10 percent owner,``) are kept. Blank → "Officer"."""
    if not isinstance(title, str) or not title.strip():
        return "Officer"
    cleaned = _OFFICER_PREFIX_RE.sub(r"\1 ", title[:_ROLE_TITLE_MAX])
    # FMP writes "director, 10 percent owner:" when the form names no office after the tag.
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,").rstrip(" ,:")
    return cleaned or "Officer"


# Only FMP's role TAG (at the start or after a comma), so "Chief Operating Officer: Ops" keeps
# its word; read on a capped title (the old leading `\s*` scanned whitespace quadratically).
_OFFICER_PREFIX_RE = re.compile(r"(^|,)\s*officer:\s*", flags=re.IGNORECASE)
_ROLE_TITLE_MAX = 200


def issuer_roster(roster: Any, issuer_cik: object) -> List[Dict[str, Any]]:
    """The insider roster (``FMPClient.get_insider_roster``) with other issuers' "insiders"
    dropped — BRK-B's listed Berkshire itself — then de-duplicated by normalised name: the
    roster is keyed on (name, CIK), so one person can appear once per CIK before the filter."""
    kept, _ = filter_issuer_rows(roster if isinstance(roster, list) else [], issuer_cik)
    seen: set = set()
    out: List[Dict[str, Any]] = []
    for r in kept:
        key = normalize_insider_name(r.get("owner")).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out
