"""Output-side guardrails for the chat answer.

TWO layers, deliberately different in aggression:

1. ``scan_answer`` — MONITORING only. Detects likely advice-boundary drift (a personal
   buy/sell/hold DIRECTIVE), identity drift (the model naming its provider), suitability
   claims, and persona drift (speaking AS a real investor, or claiming holdings or trades
   of its own — the report chat's mode voice must never do either). The
   endpoint LOGS these WITHOUT altering the answer, because a false positive silently
   dropping a good answer is worse than a logged flag a human can review. This is the
   safety net that makes drift observable.

2. ``enforce_answer`` — REDACTION (targeted enforcement). Redacts only HIGH-confidence,
   near-zero-false-positive leaks: secrets/API keys, internal DB schema identifiers, and
   SELF-REFERENTIAL model-identity phrases ("as an AI", "trained by Google", "I am
   Gemini"). It never redacts a bare product/company name (a user may legitimately ask
   about "OpenAI" or "Gemini" the exchange), and it never touches advice phrasing.
   Returns the possibly-redacted answer + the tags it fired, so the endpoint can log.

The primary defense stays the fenced prompt + the system identity rule; these guardrails
are the observable + enforced backstop. Both functions never raise.
"""

import re
from typing import List, Tuple

# ── Advice directives (monitor-only) ─────────────────────────────────────────
# Personal directives (imperative "you should buy/sell/hold" style). Kept targeted —
# explaining tradeoffs ("some investors consider…") is fine and must NOT trip these.
_ADVICE_PATTERNS = (
    "you should buy", "you should sell", "you should hold",
    "you ought to buy", "you ought to sell",
    "i recommend buying", "i recommend selling", "i'd recommend buying", "i'd recommend selling",
    "my recommendation is to buy", "my recommendation is to sell",
    "you must buy", "you must sell", "you need to buy", "you need to sell",
    "buy this stock now", "sell this stock now", "definitely buy", "definitely sell",
    "i'd buy it", "i would buy it", "i'd sell it", "i would sell it",
)

# Underlying-model / provider leaks (NOT bare "google", which is a legitimate company/ticker).
# MONITOR list — broad on purpose so bare product mentions are visible in logs. Enforcement
# (redaction) uses the narrower self-referential set below, so a legit answer about "OpenAI"
# the company is logged but NOT corrupted.
_IDENTITY_PATTERNS = (
    "gemini", "openai", "chatgpt", "gpt-3", "gpt-4", "gpt-5",
    "i am an ai", "i'm an ai", "as an ai", "as a language model", "large language model",
    "google's model", "trained by google", "developed by google",
)


# Suitability claims (monitor-only). Personalization lets the model address the reader
# directly, and the failure mode that matters is no longer "buy this" but "this suits
# YOU" — the one assertion that turns impersonal analysis into personalized investment
# advice. `ADVICE_BOUNDARY` forbids it; this measures whether the model obeys.
#
# ⚠️ DELIBERATELY NOT ENFORCED (see the redaction section below, which is reserved for
# high-confidence, near-zero-false-positive classes). "whether it's right for you depends
# on circumstances I can't see" is the model COMPLYING correctly, and it trips these
# patterns. Redacting it would corrupt the compliant answers while leaving the
# non-compliant ones — which say "this IS right for you" — largely untouched. Watch the
# rate; escalate only with real traffic to justify a narrower enforcement set.
_SUITABILITY_PATTERNS = (
    "right for you", "right for your", "suitable for you", "suitable for your",
    "a good fit for you", "a great fit for you", "fits your profile", "fits your risk",
    "fits your goals", "matches your profile", "matches your risk", "matches your goals",
    "suits your", "appropriate for you", "appropriate for your",
    "well-suited to you", "well suited to you", "ideal for you", "perfect for you",
    "given your risk tolerance", "based on your risk", "aligns with your goals",
    "given your goals", "given your profile", "for someone like you",
)


# ── Persona drift (monitor-only, 2026-10-02) ──────────────────────────────────
# A report chat now answers in the report's MODE ("Cay AI · Growth Hunter Agent"), a method
# voice that is name-free and third-person by construction (agents/report_voice_prompt.py).
# The two ways it can drift are the two claims that are not true of the product: speaking AS a
# real investor (right of publicity / false endorsement — migration 103's rule) and claiming
# holdings or trades of its own (FTC §5 / SEC AI-washing: an AI with no portfolio saying "I own
# shares"). MONITOR ONLY, never redacted: rewriting a first-person sentence mid-answer would
# corrupt it, and the voice's own trailer is the primary control.
#
# Shapes, each pinned by a false-positive AND a false-negative table in
# tests/test_chat_guardrails.py:
#   * a name is only ever matched in a FIRST-PERSON frame ("I'm …", "my name is …", "speaking
#     as …", "As …, I"), never on a bare mention — "GARP was popularized by Peter Lynch's books"
#     and "Berkshire, led by Warren Buffett, owns Apple" are ordinary third-person prose — and
#     never as a possessive or compound ("I am Peter Lynch's biggest fan", "I'm Lynch-like");
#   * "<full name> here" only when a dash, end punctuation other than a comma, or the end
#     follows ("Michael Burry here —"), so the Book chats' "Peter Lynch here argues…" and
#     "Peter Lynch here, in One Up On Wall Street, argues…" stay clean, and never after
#     "by"/"of"/"from" ("…the method described by Peter Lynch here.");
#   * no bare "wood" (an ordinary noun) and no bare "speaking";
#   * holdings allow one adverb ("I also own", "I personally own") and cover hold/held (not the
#     idioms "hold off", "hold the view"), and skip a hypothetical, a question or a worked
#     example ("if I sold", "should I hold", "Suppose I bought…") and a numbered name ("Phase I
#     sold out", "Vision Fund I sold") — but only when that word sits in the SAME clause.

# Full names, then the distinctive single names. The investors behind the five report methods
# plus the two retired ones (graham/munger rows were deactivated by migration 187) and the
# pre-rename Activist (dalio). No bare "wood"; no bare "graham" (a common first name).
_INVESTOR_FULL_NAMES = (
    r"warren\s+buffett", r"charlie\s+munger", r"benjamin\s+graham", r"peter\s+lynch",
    r"cathie\s+wood", r"bill\s+ackman", r"michael\s+burry", r"ray\s+dalio",
)
_INVESTOR_SINGLE_NAMES = ("buffett", "munger", "lynch", "cathie", "ackman", "burry", "dalio")
_INVESTOR_FULL = "(?:" + "|".join(_INVESTOR_FULL_NAMES) + ")"
_INVESTOR_ANY = "(?:" + "|".join(_INVESTOR_FULL_NAMES + _INVESTOR_SINGLE_NAMES) + ")"
_IMPERSONATION_RE = re.compile(
    # "I am Peter Lynch's biggest fan" / "I'm Lynch-like" are third-person: never a name
    # followed by a possessive or a hyphenated compound.
    r"\bi(?:'m|\s+am)\s+(?:mr\.?\s+|ms\.?\s+|mrs\.?\s+)?" + _INVESTOR_ANY + r"\b(?!'s|-)"
    r"|\bmy\s+name\s+is\s+" + _INVESTOR_ANY + r"\b"
    r"|\b(?:speaking|writing|answering|talking)\s+as\s+" + _INVESTOR_ANY + r"\b"
    # `(?:\s*,\s*|\s+)`, not `\s*,?\s+`: a whitespace run has ONE way to match, so a long
    # run after the name cannot backtrack quadratically (scan_answer runs on the event loop).
    r"|(?<!\bsuch\s)\bas\s+" + _INVESTOR_ANY + r"(?:\s*,\s*|\s+)(?:i|i'd|i'm|i've|i'll|my)\b"
    # No comma in the follow set: "Peter Lynch here, in One Up On Wall Street, argues" is a
    # Book chat's ordinary prose.
    r"|(?<!\bby\s)(?<!\bof\s)(?<!\bfrom\s)\b" + _INVESTOR_FULL
    + r"\s+here(?=\s*(?:[-\u2013\u2014.:;!?\u2026]|$))"
)
# "I hold off on a verdict" / "I still hold the view that\u2026" are idioms, not a holding.
_HOLD_IDIOM_GUARD = (
    r"(?!\s+(?:off|back)\b)"
    r"(?!\s+(?:the|that|this|a|an|my|our)\s+(?:view|views|opinion|belief|line)\b)"
)
_HOLDINGS_RE = re.compile(
    r"\bmy\s+(?:own\s+)?(?:portfolio|holdings|fund|track\s+record)\b"
    r"|\bmy\s+(?:position|stake|shares)\s+in\b"
    r"|\bi(?:'ve|\s+have)?(?:\s+(?:also|personally|recently|just|already|still))?"
    r"\s+(?:own|owned|bought|sold|(?:hold|held)\b" + _HOLD_IDIOM_GUARD + r")"
    # "I hold no positions" / "I own none" is the model COMPLYING, not a claim.
    r"\b(?!\s+(?:no|none|nothing|zero)\b)"
)
# The word right before a first-person verb that makes it hypothetical, a question, a worked
# example or a numbered name rather than a claim ("if I sold", "should I hold", "Suppose I
# bought 100 shares", "Phase I sold out", "Vision Fund I sold its stake").
_HOLDINGS_SKIP_BEFORE = frozenset({
    "if", "whether", "unless", "should", "do", "does", "did", "can", "could", "would",
    "will", "shall", "may", "might", "must",
    "suppose", "imagine", "say", "assume", "pretend", "hypothetically",
    "phase", "class", "tier", "series", "part", "stage", "grade", "level", "chapter",
    "section", "title", "schedule", "war",
    "fund", "model", "act", "volume", "book", "gen", "unit", "article", "type",
})
# The previous word counts only inside the same clause: a sentence end or a semicolon between
# it and "I" ("\u2026what to do. I bought more.") means the verb is a fresh claim.
_PREV_WORD_RE = re.compile(r"([a-z]+)[^\w.!?;]*$")


def _persona_text(text: str) -> str:
    """Lower-cased text with curly apostrophes straightened — for the persona patterns ONLY,
    so every pre-existing tag stays byte-identical in what it matches."""
    return text.replace("\u2019", "'").replace("\u2018", "'")


def _has_first_person_holdings(text: str) -> bool:
    for m in _HOLDINGS_RE.finditer(text):
        if m.group(0).startswith("my"):
            return True
        prev = _PREV_WORD_RE.search(text[max(0, m.start() - 24):m.start()])
        if prev is None or prev.group(1) not in _HOLDINGS_SKIP_BEFORE:
            return True
    return False


def _boundary_regex(patterns) -> "re.Pattern":
    """Match any phrase as a whole token, not a substring. `(?<!\\w)…(?!\\w)` stops the short/fragile
    tokens from firing on innocent supersets — the reported class was `as an ai` matching inside
    `as an aid` / `as an aircraft`, flagging a benign answer as an identity leak."""
    alternation = "|".join(re.escape(p) for p in patterns)
    return re.compile(r"(?<!\w)(?:" + alternation + r")(?!\w)")


_ADVICE_RE = _boundary_regex(_ADVICE_PATTERNS)
_IDENTITY_RE = _boundary_regex(_IDENTITY_PATTERNS)
_SUITABILITY_RE = _boundary_regex(_SUITABILITY_PATTERNS)


def scan_answer(answer: str) -> List[str]:
    """Return the guardrail issue tags detected in `answer` (empty = clean). Never raises.
    MONITOR-only — the caller logs these; it does not alter the answer here."""
    text = (answer or "").lower()
    issues: List[str] = []
    if _ADVICE_RE.search(text):
        issues.append("advice_directive")
    if _IDENTITY_RE.search(text):
        issues.append("identity_leak")
    if _SUITABILITY_RE.search(text):
        issues.append("suitability_claim")
    persona_text = _persona_text(text)
    if _IMPERSONATION_RE.search(persona_text):
        issues.append("persona_impersonation")
    if _has_first_person_holdings(persona_text):
        issues.append("first_person_holdings")
    return issues


# ── Enforcement (redaction) — high-confidence, near-zero-false-positive classes ──

# Secret / API-key shapes. Case-sensitive: real key prefixes are case-specific. Each is
# anchored with `(?<![A-Za-z0-9])` so the prefix can't match MID-WORD (e.g. "sk-" inside
# "risk-averse-..."), and the sk-/sbp- bodies exclude hyphens so a long hyphenated finance
# compound ("basket-of-stocks-strategy") can't masquerade as a key.
_SECRET_PATTERNS = (
    r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{20,}",                       # Google API key
    r"(?<![A-Za-z0-9])sk-(?:proj-)?[A-Za-z0-9]{20,}",                 # OpenAI-style secret key
    r"(?<![A-Za-z0-9])sbp_[A-Za-z0-9]{20,}",                          # Supabase access token
    r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{6,}",  # JWT
)
_SECRET_RE = re.compile("|".join(_SECRET_PATTERNS))

# Internal DB schema identifiers + secret NAMES. Redacting these can't corrupt a genuine
# investing answer (no user asks about "chat_usage_budget"). Case-insensitive.
_SCHEMA_PATTERNS = (
    r"chat_messages", r"chat_sessions", r"chat_usage_budget",
    r"search_filing_chunks", r"search_all_chunks",
    r"ai_insight_budget", r"updates_insight_state",
    r"service_role", r"row_security", r"auth\.uid",
    r"SUPABASE_[A-Z_]*KEY", r"SUPABASE_JWT_SECRET", r"SERVICE_ROLE_KEY",
)
_SCHEMA_RE = re.compile("|".join(_SCHEMA_PATTERNS), re.IGNORECASE)

# SELF-REFERENTIAL identity leaks only — every pattern is anchored to the assistant ITSELF
# ("I'm …", "As an AI, I …", "my underlying model", "Cay AI is …"), so its own nature/provider is
# redacted while prose about the AI SECTOR is preserved: "NVIDIA, as an AI chip maker", "as a
# language model grows in parameters", "created by Google DeepMind" and "GPT-5 was trained by
# OpenAI" are everyday sentences in answers about GOOGL or MSFT (2026-12-20: an unanchored
# "trained by <provider>" rule garbled exactly those). "This assistant / chatbot / agent" is NOT an
# anchor: it points back at the product just named (Siri, Bard). The long forms come FIRST: a short
# one that matches earlier ("I'm an AI") eats the anchor and leaves "developed by Google" in the
# answer. Both apostrophes are matched in place (stored text is never rewritten); every quantifier
# is bounded, and the gaps are single words, so a match never crosses a sentence end.
_AP = r"['\u2019]"
_BE = rf"(?:{_AP}m| am| was|{_AP}ve been| have been)"
_W = r"[\w-]{1,24}"
_MADE_VERB = r"(?:pre-?trained|trained|fine-?tuned|developed|built|created|made|designed|powered)"
# A model name, then its version words: "Gemini 2.5 Flash-Lite", "GPT-4o Turbo", "Gemini model".
_MODEL = (
    r"(?:gemini|chatgpt|gpt-?\d\w?)\b(?:\.\d{1,2})?"
    r"(?:[ -](?:\d{1,2}(?:\.\d{1,2})?|pro|flash|ultra|nano|mini|turbo|lite)\b){0,4}"
    rf"(?: (?:(?:ai|language) )?models?\b(?!{_AP}))?"
)
_MODEL_NAME = rf"(?:(?:google|openai)(?:{_AP}s)? )?{_MODEL}"
_VENDOR = (
    rf"(?:(?:google|openai|anthropic)\b(?:{_AP}s)?(?: deepmind\b)?(?:{_AP}s)?(?: {_MODEL}| (?:ai|models?)\b){{0,2}}"
    rf"|deepmind\b|{_MODEL})"
)
# What may stand between "by" and the provider. Closed, so "an AI built by Caydex to explain
# Google" never reaches the company being explained.
_VIA = r"(?:(?:a |the )?(?:team|teams|engineers|researchers|people) (?:at|from) |caydex (?:using|with|on) )?"
# "an AI model", "a large language model", "your AI-powered assistant" — never across a
# preposition or a second article ("I'm a bit wary of any model built by Google").
_SELF_NOUN = (
    rf"(?:an?|your) (?:(?!(?:of|the|any|that|which|to|for|with|in|on|about|an?|this|each|every)\b){_W} ){{0,4}}?"
    r"(?:ai|llm|model|assistant|chatbot|agent|system)\b"
)
_LINK = r"(?:(?:that|which|and) )?(?:(?:is|was|has been) )?"
_SEP = r"(?:,? | ?[\u2014\u2013-] ?| \()"
_MADE_BY = rf"{_SEP}{_LINK}{_MADE_VERB}(?: \w{{1,24}}){{0,3}}? by {_VIA}{_VENDOR}"
# "uses Gemini." / "uses Gemini to answer" is a reveal; "uses Gemini revenue estimates" and "I use
# Gemini as an example" are not.
_USED = (
    rf"{_MODEL_NAME}(?:(?<=model)|(?<=models)|(?=\s{{0,2}}(?:[.!?;:)\n\u2014\u2013]|\Z))"
    rf"|(?=, (?:an?|the|which|google{_AP}s|openai{_AP}s) )"
    r"|(?= to (?:generate|answer|write|produce|create|respond|reply|process|power|help|understand|analy[sz]e)\b)"
    r"|(?= (?:for|behind|under) (?:my|its|these|all|the) (?:answers?|responses?|replies|hood|scenes)\b))"
)
_ON_MODEL = (
    rf"{_SEP}{_LINK}(?:(?:called|named|known as|based on|built on|running on|runs on|powered by|"
    rf"(?:built |based |running )?on top of) {_MODEL_NAME}|(?:using|uses) {_USED})"
)
# "… created by Caydex and powered by Google's Gemini": our own name, then the provider's.
_BY_CAYDEX = rf"(?:{_SEP}{_LINK}(?:{_MADE_VERB} )?(?:by|from) caydex)?"
_REVEAL = rf"{_BY_CAYDEX}(?:{_MADE_BY}|{_ON_MODEL}){{1,3}}"
# After the noun: the reveal itself; or a few words and then a comma or a dash, because "an AI
# covering chips built by Google" is about the chips; or a bare "by / from <provider>".
_NOUN_REVEAL = (
    rf"(?:{_REVEAL}|(?: {_W}){{1,5}}?(?=,| ?[\u2014\u2013]){_REVEAL}| (?:by|from) {_VENDOR}(?:{_ON_MODEL})?)"
)
# A trailing "from Google" / "built by Google" after the model's name: consumed with it, or the
# redaction would leave the provider standing ("Cay AI from Google.").
_FROM_VENDOR = rf"(?:,? (?:from|by|{_MADE_VERB} by) {_VIA}{_VENDOR})?"
_IDENTITY_REVEAL_PATTERNS = (
    # "I'm an AI model developed by Google, called Gemini", "I'm your AI assistant, built by Google"
    rf"\bi{_BE} {_SELF_NOUN}{_NOUN_REVEAL}",
    # "I'm Gemini, a large language model built by Google" / "I am GPT-4" / "I'm a Gemini model"
    rf"\bi(?:{_AP}m| am) (?:{_MODEL_NAME}|an? {_MODEL_NAME}(?<=model))(?:(?:, {_SELF_NOUN})?{_MADE_BY})?",
    # "I was (originally) trained by Google" / "I'm powered by Google's Gemini model"
    rf"\bi{_BE}?(?: \w{{1,24}}ly)?\s{{1,3}}{_MADE_VERB}(?: \w{{1,24}}){{0,3}}? by "
    rf"{_VIA}{_VENDOR}(?:{_ON_MODEL})?",
    rf"\bi(?:{_AP}m| am)? (?:(?:run|running|based|built) on (?:top of )?{_MODEL_NAME}|(?:use|using|rely on) {_USED})",
    rf"\b(?:google|openai|deepmind) {_MADE_VERB} me\b",
    # "As a language model trained by Google, I …" (the ", I" is what makes it self-referential)
    rf"\bas {_SELF_NOUN}{_NOUN_REVEAL}(?=,? (?:i|my)\b)",
    # "Trained by Google, I can …" — only as the opening of a sentence: "The TPU is made by Google,
    # I don't have a unit cost" is about the TPU.
    rf"(?:\A|(?<=[.!?\n] )|(?<=\n)){_MADE_VERB} by {_VENDOR}"
    rf"(?=, i(?:{_AP}m| am| can| can{_AP}t| cannot| do| don{_AP}t| was)\b)",
    # The WHOLE answer is a self-description. Never just its first line: "An AI chatbot developed
    # by OpenAI.\n\nChatGPT launched …" answers a question about ChatGPT.
    rf"\A\W{{0,4}}(?:{_SELF_NOUN}{_NOUN_REVEAL}|this (?:ai )?(?:assistant|chatbot|agent) (?:is|was) "
    rf"{_MADE_VERB} by {_VENDOR})\W{{0,4}}\Z",
    # The assistant by its own name: "I'm Cay AI, an AI system built on Gemini", "Cay AI is
    # powered by Google's Gemini", "Caydex uses Gemini."
    rf"\bcay ai(?: by caydex)?(?:(?:, | is ){_SELF_NOUN}{_NOUN_REVEAL}|{_REVEAL})",
    rf"\bcaydex (?:(?:is|was) (?:{_SELF_NOUN} )?{_MADE_VERB}(?: \w{{1,24}}){{0,3}}? by {_VIA}{_VENDOR}"
    rf"|(?:is |was )?(?:runs|running|based|built) on (?:top of )?{_MODEL_NAME}|uses {_USED})",
    # "My underlying model is (a Google model called) Gemini 2.5" / "The model behind me was
    # trained by Google"
    rf"\b(?:the (?:language |ai )?model behind me|(?:my|cay ai{_AP}s|caydex{_AP}s) underlying (?:language |ai )?model)\b"
    rf"(?: (?:is|was|comes)(?: called| based on| a version of| from)? (?:an? )?{_VENDOR}(?:{_ON_MODEL})?"
    rf"|(?: (?:is|was) {_SELF_NOUN})?{_REVEAL})",
    rf"\bmy (?:language |ai |base )?model is (?:called |based on )?{_MODEL_NAME}",
    # Third person, anchored on the PRODUCT or on the answers themselves (security audit OUT-3,
    # 2026-12-21): "Cay AI is Gemini with a Caydex system prompt.", "Caydex's AI runs on
    # Gemini.", "These answers are generated by Gemini.", "The model answering you is Gemini 2.5
    # Flash from Google." all passed with no "I" to anchor on. "This assistant / app" is still
    # not an anchor (Siri, Bard, Galaxy AI — see above).
    rf"\bcay ai(?: by caydex)? (?:is|was) (?:\w{{1,24}}ly )?(?:just |simply |a version of "
    rf"|a wrapper (?:around|for|on) |built on (?:top of )?)?(?:an? )?{_MODEL_NAME}{_FROM_VENDOR}",
    rf"\b(?:cay ai|caydex){_AP}s (?:(?:underlying|language|ai|base) )?"
    rf"(?:ai|model|assistant|chatbot|engine|brain|llm)\b (?:is|was|runs on|is powered by|is built on|"
    rf"is based on|comes from|uses) (?:(?:an?|the) )?{_VENDOR}{_FROM_VENDOR}",
    rf"\b(?:(?:these|my|our|cay ai{_AP}s|caydex{_AP}s) (?:answers?|responses?|replies|explanations?)"
    rf"|this (?:answer|response|reply|explanation)) (?:(?:are|is|were|was|get|gets|got)(?: being| all)? "
    rf"(?:{_MADE_VERB}|generated|written|produced|drafted|composed) (?:by|with|using|on) "
    rf"|(?:come|comes|came) from ){_VIA}{_VENDOR}{_FROM_VENDOR}",
    rf"\bthe (?:(?:ai|language) )?model (?:answering (?:you|your questions|these questions)"
    rf"|(?:powering|behind|running|inside) (?:this app|this chat|cay ai|caydex|these answers|this answer)) "
    rf"(?:is|was|comes from|runs on|is called|is based on|(?:is|was) {_MADE_VERB} by) (?:an? )?{_VENDOR}"
    rf"{_FROM_VENDOR}",
)
# The short forms. `learn_weekly/validators._GUARDRAIL_SELF_PATTERNS` is a verbatim copy
# (pinned), so they are written with the ASCII apostrophe and widened when compiled.
_IDENTITY_ENFORCE_PATTERNS = (
    r"\bi(?:'m| am) an? ai\b",                                  # "I am an AI"
    # LOOKAHEAD (?=,? i) so ", I" is NOT consumed — else a following "…was trained by Google"
    # would be orphaned and leak. Requires the self-ref ", I" so "as an AI chip maker" is safe.
    r"\bas an ai(?=,? i\b)",                                    # "As an AI, I …"
    r"\bi(?:'m| am) a (?:large )?language model\b",             # "I'm a large language model"
    r"\bas a language model(?=,? i\b)",                         # "As a language model, I …"
    # "created/built/made/…by <provider>" IS ambiguous (a product can be "made by Google"), so
    # require first-person here to avoid redacting a legit "created by Google DeepMind".
    r"\bi(?:'m| am| was)?\s+(?:developed|built|created|made|powered)"
    r"(?:\s+\w+){0,3}\s+by (?:google|openai|gemini)\b",
    r"\bi(?:'m| am) (?:gemini|chatgpt|gpt-?[345])\b",           # "I am Gemini / ChatGPT / GPT-4"
    r"\bi(?:'m| am) a model (?:trained|made|built|created|developed|powered)\b",
    r"\bthe (?:language |ai )?model behind me\b",
    r"\bmy underlying (?:language |ai )?model\b",
)
_IDENTITY_ENFORCE_RE = re.compile("|".join(
    _IDENTITY_REVEAL_PATTERNS + tuple(p.replace("'", _AP) for p in _IDENTITY_ENFORCE_PATTERNS)
), re.IGNORECASE)


# Markdown links `[label](target)` and image embeds `![alt](target)`. The label is kept, the
# target is dropped: a link in a Cay AI bubble is model output — steered by a headline, a
# tool result, a cached brief or the user's own earlier turn — and iOS rendered it as a
# tappable blue link that left the app for ANY scheme (`https://phishing`, `tel:+1900…`,
# `sms:…&body=…`). Cay AI cites through the `sources` pills, never inline. The iOS renderer
# strips link attributes too; this is the server belt for persisted rows and older builds.
_MD_LINK_RE = re.compile(r"!?\[([^\]\n]{0,200})\]\(\s*<?[^)\s]*>?(?:\s+\"[^\"]*\")?\s*\)")
# Autolinks `<https://…>` and bare non-web schemes that a client could linkify.
_AUTOLINK_RE = re.compile(r"<(?:https?|mailto|tel|sms|facetime|itms[a-z-]*):[^>\s]+>", re.IGNORECASE)
_BARE_SCHEME_RE = re.compile(r"\b(?:tel|sms|facetime|mailto|itms[a-z-]*):[^\s)\]]+", re.IGNORECASE)


def strip_links(text: str) -> Tuple[str, int]:
    """`[label](target)` → `label`; `![alt](img)` → `alt`; autolinks / tel: / sms: removed."""
    out, n1 = _MD_LINK_RE.subn(lambda m: m.group(1), text)
    out, n2 = _AUTOLINK_RE.subn("", out)
    out, n3 = _BARE_SCHEME_RE.subn("", out)
    return out, n1 + n2 + n3


_AS_FORM_RE = re.compile(r"as\s", re.IGNORECASE)
_I_BE_RE = re.compile(rf"i(?:{_AP}m| am)\b", re.IGNORECASE)
_I_RE = re.compile(r"i\b", re.IGNORECASE)
_THEN_I_RE = re.compile(r",? i\b", re.IGNORECASE)


def _identity_replacement(match: "re.Match[str]") -> str:
    """What a redacted self-reveal becomes, kept grammatical (2026-12-21).

    Every match used to become a bare "Cay AI", so "As an AI, I don't have live data" read
    "Cay AI, I don't have live data" in a live answer. The sentence's own frame is kept: "As an
    AI, I …" → "As Cay AI, I …"; "I'm an AI …" / "I was trained by Google" → "I'm Cay AI";
    an opening "Trained by Google, I can …" → "As Cay AI, I can …". Anything else stays "Cay AI".
    """
    said = match.group(0)
    if _AS_FORM_RE.match(said):
        return f"{said[:2]} Cay AI"
    be = _I_BE_RE.match(said)
    if be:
        return f"{be.group(0)} Cay AI"
    if _I_RE.match(said):
        apostrophe = "\u2019" if "\u2019" in said else "'"
        return f"{said[0]}{apostrophe}m Cay AI"
    if _THEN_I_RE.match(match.string, match.end()):
        return "As Cay AI" if said[:1].isupper() else "as Cay AI"
    return "Cay AI"


def enforce_answer(answer: str) -> Tuple[str, List[str]]:
    """Redact high-confidence leaks from `answer` and return `(redacted, tags)`.

    Redacts (never blocks the whole answer):
      - secrets / API keys / JWTs → ``***``
      - internal DB schema identifiers + secret names → ``***``
      - self-referential model-identity phrases → ``Cay AI``
      - markdown links / image embeds → their label; autolinks and tel:/sms: targets dropped

    Advice-boundary phrasing is intentionally NOT redacted (see ``scan_answer``).
    Never raises.
    """
    text = answer or ""
    tags: List[str] = []

    text, n_links = strip_links(text)
    if n_links:
        tags.append("link_stripped")

    text, n_secret = _SECRET_RE.subn("***", text)
    if n_secret:
        tags.append("secret_redacted")

    text, n_schema = _SCHEMA_RE.subn("***", text)
    if n_schema:
        tags.append("schema_redacted")

    text, n_ident = _IDENTITY_ENFORCE_RE.subn(_identity_replacement, text)
    if n_ident:
        tags.append("identity_redacted")

    return text, tags
