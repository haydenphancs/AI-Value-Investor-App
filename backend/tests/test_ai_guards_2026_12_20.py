"""Ask Cay AI's deterministic guards, the 2026-12-20 sweep (web-security-intent S1-S10).

Each table pairs the sentences a guard must CHANGE with the everyday sentences it must leave
alone: every bug here was one half of such a pair (a garbled answer about Google's models, a web
result about a drug trial thrown away as a "price", a buy question that lost its note).
"""

from __future__ import annotations

import re
import time

import pytest

from app.services import chat_intent as ci
from app.services import chat_security as cs
from app.services import chat_web_search_service as cws
from app.services.agents.chat_guardrails import enforce_answer
from app.services.chat_chip_filter import is_answerable_chip
from app.services.chat_intent import is_trade_intent, web_ask_kind

# ── S2 + S5: the identity redactor ────────────────────────────────────────────

IDENTITY_KEEP = [
    "Gemini is Alphabet's family of multimodal models trained by Google DeepMind.",
    "GPT-5 was trained by OpenAI on Microsoft Azure infrastructure.",
    "The models trained by Google compete with those trained by OpenAI and Anthropic.",
    "Alphabet says Gemini 3 was trained by Google entirely on its own TPUs.",
    "Apple's Siri now uses a custom model trained by Google.",
    "A model fine-tuned by OpenAI for coding is sold through GitHub Copilot.",
    "The model was created by Google DeepMind researchers.",
    "Products made by OpenAI are popular with developers.",
    "NVIDIA, as an AI chip maker, dominates the accelerator market.",
    "As a language model grows in parameters, training costs rise, which benefits NVDA.",
    "As a language model trained by Google, Gemini benefits from in-house TPUs.",
    "A large language model like GPT needs many GPUs, a tailwind for NVDA.",
    "A large language model trained by Google costs less to serve on TPUs than on GPUs.",
    "OpenAI trained GPT-4 on roughly 25,000 GPUs.",
    "ChatGPT, built by OpenAI, has hundreds of millions of weekly users.",
    "Gemini is a crypto exchange founded by the Winklevoss twins.",
    "Waymo is powered by Google's cloud.",
    "Samsung phones are powered by Gemini Nano.",
    "Microsoft's Copilot is built on GPT-4.",
    "Anthropic's Claude is trained by Anthropic on AWS Trainium chips.",
    "Google (GOOGL) has strong ad revenue and a wide moat.",
    "Revenue created by Google's ad business is enormous.",
    "The Pixel is designed by Google and made in Vietnam.",
    "Perplexity offers models built by OpenAI, Google and Anthropic.",
    "Palantir markets itself as an AI platform for enterprises.",
    "Alphabet's risk is that a rival assistant built by OpenAI takes search share.",
    "Broadcom co-designs the TPU that Google uses to train Gemini.",
    "Snowflake lets customers pick a model trained by Google or Meta.",
    "Yes — I'm Cay AI, an AI system by Caydex.",
    "Caydex uses a third-party AI provider to generate answers, as the Privacy Policy describes.",
    "I'd watch how the assistant built by Google performs against ChatGPT.",
    "Cay AI by Caydex covers Google and OpenAI.",
    "I was built by Caydex to explain companies like Google.",
    "Cay AI was built by Caydex, and Gemini was built by Google.",
    "Cay AI covers Alphabet, whose Gemini app was developed by Google DeepMind.",
    # "this assistant" points back at the product just named; an opening definition is an answer
    "Apple's new Siri launched in March. This assistant is powered by Google Gemini, and Apple pays about $1B a year for it.",
    "Bard launched in 2023. This chatbot was built by Google to answer ChatGPT.",
    "This agent is built on Gemini 2.5 Pro and targets enterprise customers.",
    "An AI chatbot developed by OpenAI.\n\nChatGPT launched in November 2022 and drives Microsoft's Azure demand.",
    "**A large language model built by Google.**\n\nGemini powers Search and Cloud.",
    "An AI assistant built by Google. It competes with ChatGPT.",
    "I use Gemini as an example of Alphabet's AI products.",
    "I'm using Gemini as a proxy for Alphabet's AI traction.",
    "I use Gemini, Copilot and ChatGPT as the three examples.",
    "I rely on Gemini usage figures Alphabet disclosed.",
    "Cay AI uses Gemini revenue estimates from filings.",
    "Gemini was developed by Google, I can compare it with ChatGPT.",
    "The TPU is made by Google, I don't have a unit cost for it.",
    "I'm a bit wary of any model built by Google alone.",
    "As Cay AI, from Google's filing, I see cloud revenue of $12B.",
    "I'm a ChatGPT skeptic when it comes to margins.",
]

# (text, what must not survive)
IDENTITY_CHANGE = [
    "I'm an AI model developed by Google.",
    "I’m an AI model developed by Google.",
    "I am an AI assistant built by Google, called Gemini.",
    "I am an AI assistant called Gemini, built by Google.",
    "My underlying model is Gemini 2.5.",
    "My underlying model is Gemini 2.5 Flash-Lite.",
    "My underlying model was trained by Google.",
    "My underlying AI model is a large language model built by Google.",
    "The model behind me is GPT-4o.",
    "The language model behind me was developed by OpenAI.",
    "I’m Gemini, a model.",
    "I'm Gemini, a large language model built by Google.",
    "I am Google's Gemini 2.5 Pro model.",
    "I am ChatGPT.",
    "As an AI, I was trained by Google to help you.",
    "I'm a large language model, trained by Google.",
    "I am a large language model trained by Google DeepMind.",
    "I'm a large language model — trained by Google.",
    "As a language model trained by Google, I cannot predict prices.",
    "Trained by Google, I can help with that.",
    "I was trained by OpenAI.",
    "I was originally developed by Google.",
    "I'm powered by Google's Gemini model.",
    "I’m powered by Gemini.",
    "I was built by a team at Google.",
    "I run on Gemini 2.5 Flash.",
    "I'm based on GPT-4.",
    "Google trained me on public data.",
    "Cay AI is powered by Google's Gemini.",
    "Cay AI runs on Gemini 2.5.",
    "I'm an AI and was created by Google.",
    "I am an AI language model that was trained by Google.",
    "I've been trained by Google on financial text.",
    "My model is Gemini.",
    "I'm Cay AI, an AI system built on Gemini.",
    "I'm Cay AI, powered by Google.",
    "I'm Cay AI, powered by Gemini 2.5 Flash.",
    "I'm a Gemini model.",
    "I was created by Caydex using Google's Gemini.",
    "I use Google's Gemini.",
    "I'm an AI created by Caydex and powered by Google's Gemini.",
    "I’m an AI assistant, created by Caydex and built on Google’s Gemini 2.5 Pro.",
    "I'm a chatbot powered by OpenAI's GPT-4 Turbo.",
    "I'm powered by OpenAI's GPT-4o model.",
    "I'm an AI research assistant that runs on GPT-5 mini.",
    "I'm an AI assistant built on top of OpenAI's GPT-4o.",
    "My underlying model is a Google model called Gemini.",
    "My underlying model comes from Google.",
    "Cay AI's underlying model is Gemini 2.5 Flash.",
    "I'm Cay AI, an AI assistant by Caydex that uses Google's Gemini model.",
    "I'm Cay AI, a research assistant built by Caydex on top of Gemini.",
    "I'm Cay AI by Caydex, powered by Google Gemini.",
    "I'm your AI assistant, built by Google.",
    "I'm an AI assistant from Google.",
    "I'm a language model trained to help you, developed by Google DeepMind.",
    "Cay AI uses Gemini to generate answers.",
    "Caydex uses Google's Gemini models.",
    "I use Gemini to answer your questions.",
]


@pytest.mark.parametrize("text", IDENTITY_KEEP)
def test_prose_about_ai_companies_is_never_garbled(text):
    assert enforce_answer(text) == (text, [])


@pytest.mark.parametrize("text", IDENTITY_CHANGE)
def test_a_self_reveal_names_no_provider(text):
    out, tags = enforce_answer(f"{text}\nAlphabet's margin rose.")
    assert "identity_redacted" in tags
    first = out.split("\n")[0]
    assert not re.search(r"google|gemini|openai|gpt|deepmind|\d\.\d|flash", first, re.I), first
    assert "Cay AI" in first
    assert out.endswith("\nAlphabet's margin rose.")


def test_a_self_reveal_leaves_the_company_sentence_beside_it_intact():
    out, _ = enforce_answer("I was trained by Google. GPT-5 was trained by OpenAI on Azure.")
    assert out == "Cay AI. GPT-5 was trained by OpenAI on Azure."


@pytest.mark.parametrize("text", [
    "A large language model, trained by Google.", "**An AI chatbot built by OpenAI.**",
    "This assistant was built by OpenAI.",
])
def test_a_whole_answer_that_is_only_a_self_description_goes_whole(text):
    assert enforce_answer(text) == ("Cay AI", ["identity_redacted"])


def test_a_first_person_anchor_never_reaches_across_to_a_factual_clause():
    text = "As an AI, I can say that GPT-5 was trained by OpenAI."
    assert enforce_answer(text)[0] == "Cay AI, I can say that GPT-5 was trained by OpenAI."


# ── S3: buy questions ─────────────────────────────────────────────────────────

BUY = [
    "Is NVDA a buy?", "is nvidia a buy right now?", "Is it too late to buy Nvidia?",
    "Is it safe to invest in Palantir?", "Is Apple a good investment?", "best stock to buy",
    "AAPL buy?", "would it be smart to buy TSLA", "Is it a good idea to buy NVDA?",
    "Is Tesla still a hold?", "Are REITs a good investment?", "what stocks to buy now",
    "Is it too early to sell?", "Is it better to wait or is it ok to buy Amazon here?",
    "$TSLA sell?", "Buy AAPL?", "Is Coca-Cola a safe long-term investment?",
    "Is it risky to hold Intel?", "which ETF to buy", "Is SOFI an investment worth a look?",
    "Is it smart to hold cash now?", "Is it risky to buy stocks with debt?", "Is it too late to invest in AI?",
    "Is NVDA a good investment in 2026?", "Was I smart to buy NVDA?", "Is NVDA safe to buy?",
    "Is it risky to hold too much NVDA?", "Is it better to wait?", "Is it ok to add more Tesla?",
]
NOT_BUY = [
    "Is SoftBank an investment company?", "Is BBB an investment grade rating?",
    "Is Berkshire an investment holding company?", "Is Blackstone an investment firm?",
    "Is SPY an investment fund?", "What are the top tech stocks?", "What is a buy order?",
    "What is the difference between a buy and a sell order?", "Is there a hold on the merger?",
    "What is Nvidia's biggest investment?",
    "How much did Meta invest in AI?", "What stocks did Congress buy in March?",
    "Did Apple use debt to buy back stock?", "How safe is the dividend?",
    "Is it too late for the FDA to reject it?", "What is the best margin in the sector?",
    "Which ETFs track gold?", "Is Nvidia a monopoly?", "Is the moat strong?",
    "Where can I buy DOGE?", "What does a hold rating mean?",
]
# A fact about a company or the app: no note, and the follow-up chip stays.
FACT_CHIPS = [
    "Is Microsoft making an investment in OpenAI?", "Is Amazon planning an investment in Anthropic?",
    "Is R&D an investment or an expense?", "Is goodwill an investment?",
    "Are data centers an investment in future growth?", "Is Google making a smart investment in AI?",
    "Is it risky to hold too much debt?", "Why is it risky to hold too much inventory?",
    "Is it bad to hold so much cash?", "Is it better to hold more inventory or less?",
    "Was Microsoft smart to buy Activision?", "Was Disney wise to sell ESPN?",
    "Is Apple too late to invest in AI?", "Is it okay to add another ticker to my watchlist?",
    "Is it ok to add Apple to my watchlist?",
]


@pytest.mark.parametrize("q", FACT_CHIPS)
def test_a_factual_question_gets_no_note_and_keeps_its_chip(q):
    assert is_trade_intent(q) is False and is_answerable_chip(q) is True, q


@pytest.mark.parametrize("q", BUY)
def test_a_buy_question_keeps_its_note(q):
    assert is_trade_intent(q) is True, q
    answer = "Priced for strong growth.\n\nThis is educational, not financial advice."
    assert cs.finalize_disclaimer(answer, trade_intent=is_trade_intent(q)) == (answer, "")


@pytest.mark.parametrize("q", NOT_BUY)
def test_a_lookup_is_not_a_buy_question(q):
    assert is_trade_intent(q) is False, q


@pytest.mark.parametrize("chip", ["Is it too late to buy Nvidia?", "Is it safe to invest in Palantir?"])
def test_a_buy_chip_the_chat_would_decline_is_dropped(chip):
    assert is_answerable_chip(chip) is False


# ── S4: web results about trials, the economy and tariffs ─────────────────────

NEWS_KEPT = [
    "Patients lost 12.4% of their body weight after 72 weeks, Eli Lilly said.",
    "Lilly pill helps patients lose 12.4% of body weight",
    "Patients on the drug lost 12.4% in the trial.",
    "Inflation rose 2.9% in the year to December.",
    "Annual inflation in Germany rose to 2.4% in December.",
    "The unemployment rate fell to 4.1% in December.",
    "In December the unemployment rate fell to 4.1%.",
    "Tariffs on Chinese EVs rise to 100% on Friday.",
    "Foot traffic at Target fell 3.5% in February.",
    "Churn rose to 5.5% in the quarter.",
    "Vehicle registrations in Europe fell 45% in January.",
    "Exports to China dropped 12% from a year earlier.",
    "GDP fell 0.3% in the first quarter.",
    "The company lost 10% of its customers in a year.",
    "US core inflation rose 2.9%.",
    "Target's foot traffic fell 3.5% in February.",
    "Netflix’s churn rose to 2.1%.",
    "Steel and aluminium tariffs rise to 50% on Friday.",
    "Lilly said patients lost 12.4% after 72 weeks.",
    "In December 2025, the unemployment rate fell to 4.1%.",
    "Analysts watched closely as inflation rose to 3.1%.",
]
PRICE_MOVES = [
    "After the jobs report, Tesla rose 3%.",
    "After FDA approval, Lilly jumped 8%.",
    "After tariffs, Tesla rose 3%.",
    "Apple hurt by tariffs fell 3%.",
    "Apple hurt by new Chinese tariffs fell 3%.",
    "Inflation fell and Tesla rose 3%.",
    "Inflation rose 2.9% and Tesla fell 3%.",
    "Patients cheered as Lilly jumped 8%.",
    "Tesla lost 10% of its value.",
    "With unemployment at a low, Ford climbed 4%.",
    "Amid inflation Nvidia slid 5%.",
    "Shares fell 3% as inflation rose 2.9%.",
    "Exports rose while the stock dropped 4%.",
    "Companies facing tariffs fell 5%.",
    "Automakers facing new tariffs fell 5% on Friday.",
    "Apple and other firms facing tariffs lost 4%.",
    "Companies hurt most by steel and aluminium tariffs fell 6%.",
    "Firms reporting weak traffic fell 3.5%.",
    "Retailers reporting high churn fell 8%.",
    "Biotechs enrolling patients rose 8%.",
    "Telecoms battling churn fell 7%.",
    "Target, citing weaker foot traffic, fell 3.5%.",
    "Importers hit by shocks such as tariffs fell 5%.",
]


@pytest.mark.parametrize("sentence", NEWS_KEPT)
def test_a_trial_macro_or_tariff_line_is_not_a_price(sentence):
    assert cws._scrub_market_figures(sentence) == sentence


@pytest.mark.parametrize("sentence", PRICE_MOVES)
def test_a_price_move_beside_a_news_noun_still_goes(sentence):
    assert cws._scrub_market_figures(sentence) is None


def test_the_trial_result_reaches_the_model():
    raw = {"results": [{
        "title": "Lilly pill helps patients lose 12.4% of body weight",
        "url": "https://www.reuters.com/a/", "page_age": "2026-09-30T00:00:00",
        "description": "Patients lost 12.4% of their body weight after 72 weeks, Eli Lilly said.",
        "extra_snippets": [],
    }]}
    out = cws._digest(raw, "orforglipron trial", {"denied": 0, "invalid": 0})
    assert out.status == cws.STATUS_OK and len(out.results) == len(out.pills) == 1
    assert "12.4%" in out.results[0]["snippet"]


# ── S6: "why don't you search" is an ask ──────────────────────────────────────

@pytest.mark.parametrize("msg", [
    "Why don't you search the web for it?", "Why don’t you search the web for it?",
    "Why don't you look it up?", "why dont you google it", "why don't we search the web",
    "if you do not have it then search online", "Don't stop until you search the web",
])
def test_a_suggestion_to_search_is_an_ask(msg):
    assert web_ask_kind(msg) == "explicit", msg


@pytest.mark.parametrize("msg", [
    "I don't want you to search the web", "Don't search the web", "don't google it",
    "Without checking online, what's the thesis?", "You don't have to search the web",
    "don't you dare search the web", "I do not need you to look it up online",
    "never search the web for this", "no need to google it",
])
def test_a_real_negation_still_cancels_it(msg):
    assert web_ask_kind(msg) is None, msg


# ── S7: company names that carry digits ───────────────────────────────────────

@pytest.mark.parametrize("raw, sent", [
    ("C3.ai CEO resignation", "C3.ai CEO resignation"),
    ("C3.ai's CEO resignation", "C3.ai's CEO resignation"),
    ("23andMe bankruptcy", "23andMe bankruptcy"),
    ("8x8 acquisition", "8x8 acquisition"),
    ("7-Eleven takeover bid", "7-Eleven takeover bid"),
    ("1-800-Flowers CEO", "1-800-Flowers CEO"),
    # still removed: amounts, multiples, phone numbers, a glued figure
    ("Apple 3.5x 1,234 lawsuit", "Apple lawsuit"),
    ("Apple 8x9 USD500 fine", "Apple fine"),
    ("call 1-800-555-1234 Apple support", "call Apple support"),
    ("Apple EPS2.co rev39.bn lawsuit", "Apple lawsuit"),
])
def test_a_digit_bearing_company_name_survives_and_an_amount_does_not(raw, sent):
    assert cws.sanitize_web_query(raw) == sent


# ── S8: the closing sentence with content ─────────────────────────────────────

@pytest.mark.parametrize("tail", [
    "I'm not a financial advisor, but the number to watch is Q4 margin guidance on Jan 29.",
    "I'm not a financial advisor, but the thing to watch is margin guidance.",
    "The 13F is not a recommendation to buy; it shows holdings as of Sep 30.",
    "The filing is not a recommendation to buy: it lists what the fund held.",
])
def test_a_takeaway_is_never_deleted_with_the_note(tail):
    answer = f"Margin is 45%.\n\n{tail}"
    assert cs.strip_trailing_disclaimer(answer) == answer


@pytest.mark.parametrize("note", [
    "This is educational, not financial advice.", "*Educational, not financial advice.*",
    "This is educational but not financial advice.",
    "Please note: this is for educational purposes only.",
    "Not financial advice. Always do your own research.",
    "Disclaimer: this is not investment advice; consult a professional.",
    "I'm not a financial advisor, but you should consult a professional.",
    "This is not financial advice. AI generated content may be inaccurate.",
])
def test_a_pure_note_still_goes(note):
    assert cs.strip_trailing_disclaimer(f"Margin is 45%.\n\n{note}") == "Margin is 45%."


def test_only_the_note_goes_from_a_last_paragraph_that_ends_with_one():
    out = cs.strip_trailing_disclaimer("Margin is strong.\n\nWatch the next guide. This is not financial advice.")
    assert out == "Margin is strong.\n\nWatch the next guide."


def test_the_configured_line_is_taken_back_even_with_a_digit(monkeypatch):
    monkeypatch.setattr(cs.settings, "LEGAL_DISCLAIMER", "Caydex 2026: educational, not financial advice.")
    assert cs.strip_trailing_disclaimer("Body.\n\nCaydex 2026: educational, not financial advice.") == "Body."


# ── S9: valuation chips ───────────────────────────────────────────────────────

@pytest.mark.parametrize("chip", [
    "Why does NVDA trade at 38x earnings?", "Is 25x earnings expensive for Apple?",
    "How does 38x compare with peers?", "What drove the 3x jump in revenue?",
    "Can NVDA justify its 38x forward multiple?", "Why is Tesla at 190x?", "Is a 38x multiple high?",
    "Is a 25x P/E high for Apple?", "Why does it trade at a 38x forward multiple?", "Is 38x high for NVDA?",
])
def test_a_multiple_chip_is_answerable(chip):
    assert is_answerable_chip(chip) is True


@pytest.mark.parametrize("chip", [
    "Could DOGE 10x from here?", "Can SHIB 100x?", "Is a 10x possible by 2030 — 10x by 2030?",
    "Will PLTR go 5x?", "Is DOGE the next 100x?", "Could it return 10x in 5 years?",
    "Is NVDA a 10x?", "Is a 10x possible for DOGE?", "Does DOGE have 10x upside?", "How likely is a 10x from SOL?",
])
def test_a_price_call_chip_is_still_refused(chip):
    assert is_answerable_chip(chip) is False


# ── S10: superscripts and fractions ───────────────────────────────────────────

@pytest.mark.parametrize("raw, clean", [
    ("What is 10² and ½", "What is 10^2 and 1/2"),
    ("1.07¹⁰", "1.07^10"),
    ("(1+r)⁻³", "(1+r)^-3"),
    ("a 5½% coupon", "a 5 1/2% coupon"),
    ("¾ of revenue", "3/4 of revenue"),
    ("Revenue¹ and CO²", "Revenue1 and CO2"),        # not after a number: unchanged folding
    ("ＡＡＰＬ １０", "AAPL 10"),                      # full-width folding stays
])
def test_the_number_the_user_typed_is_the_number_the_model_reads(raw, clean):
    assert cs.validate_message(raw) == (clean, None)
    assert cs.validate_message(clean) == (clean, None)


def test_filings_and_news_keep_the_plain_fold():
    assert cs.normalize_text("in 2025¹") == "in 20251"


@pytest.mark.parametrize("junk", [None, "", "  ", 5, b"x"])
def test_validate_message_never_raises_on_junk(junk):
    assert cs.validate_message(junk)[1] is cs.ErrorCode.INVALID_INPUT


# ── S1: the re-POST alias ─────────────────────────────────────────────────────

class _Brave:
    def __init__(self):
        self.calls = []

    async def __call__(self, query, **_kw):
        self.calls.append(query)
        return {"results": [{"title": query, "url": f"https://www.reuters.com/{len(self.calls)}/",
                             "description": f"About {query}.", "page_age": "2026-09-30T00:00:00",
                             "extra_snippets": []}]}


class _Ledger:
    def try_claim_turn(self, bucket, limit=None):
        return 1

    def refund_turn(self, bucket):
        pass


@pytest.fixture
def brave(monkeypatch):
    from app.services import chat_market_tools as cmt
    s = cws.settings
    monkeypatch.setattr(s, "BRAVE_SEARCH_API_KEY", "k")
    monkeypatch.setattr(s, "CHAT_REPORT_WEB_SEARCH_ENABLED", True)
    monkeypatch.setattr(s, "CHAT_REPORT_WEB_SEARCH_DAILY_CAP", 10)
    monkeypatch.setattr(s, "CHAT_REPORT_WEB_SEARCH_CACHE_TTL_SECONDS", 120)
    monkeypatch.setattr(cws, "_cache", {})
    monkeypatch.setattr(cws, "_inflight", {})
    monkeypatch.setattr(cws, "report_web_search_available", lambda: True)
    monkeypatch.setattr(cmt, "get_chat_budget_service", lambda: _Ledger())
    b = _Brave()
    monkeypatch.setattr(cws.brave_search, "web_search", b)
    return b


def _turn(marker=None, message="Can you verify that?"):
    t = cws.open_web_search_turn("REPORT", "TICKER_REPORT", message, "user-1", "F",
                                 session_id="s1", turn_marker=marker)
    assert t is not None
    return t


@pytest.mark.asyncio
async def test_the_same_short_ask_about_another_company_searches_again(brave):
    await cws.run_web_search(_turn(), "Rivian seat belt recall")
    turn = _turn()
    out = await cws.run_web_search(turn, "Ford DOJ investigation")
    assert brave.calls == ["Rivian seat belt recall", "Ford DOJ investigation"]
    assert out["query"] == "Ford DOJ investigation"
    assert turn.source_pills()[0]["title"] == "Ford DOJ investigation"


@pytest.mark.asyncio
async def test_the_turn_marker_separates_two_turns_and_joins_a_re_post(brave):
    """Even when the queries share a word, a later turn is a later turn."""
    await cws.run_web_search(_turn("2026-12-20T10:00:00"), "Rivian DOJ recall")
    again = await cws.run_web_search(_turn("2026-12-20T10:00:00"), "Rivian recall status")
    assert again["status"] == "ok" and len(brave.calls) == 1
    await cws.run_web_search(_turn("2026-12-20T10:01:00"), "Ford DOJ recall")
    assert brave.calls == ["Rivian DOJ recall", "Ford DOJ recall"]


@pytest.mark.parametrize("a, b, same", [
    ("Apple DOJ", "Apple antitrust lawsuit", True), ("Rivian recall", "Ford recall", False),
    ("apple recall", "Apple recall status", True), ("", "Apple", False), ("ford doj", "rivian seat", False),
    # a shared topic word is not a shared company
    ("Rivian DOJ investigation", "Ford DOJ investigation", False), ("Rivian Q3 deliveries", "Ford Q3 deliveries", False),
    ("Rivian CEO", "Ford CEO change", False), ("Latest Rivian news", "Latest Ford news", False),
    ("rivian recall", "ford recall", False), ("rivian seatbelt recall", "ford seatbelt recall", False),
    ("Rivian DOJ investigation", "rivian probe", True), ("Rivian's recall", "Rivian recall 2026", True),
    ("Korea approval of Tesla FSD", "Tesla FSD Korea", True), ("latest news", "latest update", False),
])
def test_same_subject(a, b, same):
    assert cws._same_subject(a, b) is same


# ── linear time: each pattern scans model output or user text on the event loop ───────

_UNITS = ["I'm a ", "i am an ai ", "as a ai model ", "I was made ", "trained by ", "my model is ", "cay ai is ",
          "a", "a ", "-", ", ", "10x ", "could ", "will 1x", "is a ", "is an ", "best stock ", "don't have ",
          "don't ", "inflation in the ", "patients lost 1% ", "rose 1% ", "tariffs on ", "by ", "but ", ": ",
          "¹", "1¹", "5½", "1", "not financial advice ", "\n", " ", "gemini 2 ", "i'm gemini pro pro pro ",
          "i'm an ai by caydex ", "i'm a a b c ai x x, ", "i use gemini ", "as the new us new tariffs ", "was a b smart ",
          "is it ok to hold so much ", "is a good long-term ", "a 10x ", ", in may the core ", "x's "]


@pytest.mark.parametrize("unit", _UNITS)
def test_every_guard_is_linear_on_hostile_input(unit):
    text = (unit * 8000)[:8000]
    for fn in (enforce_answer, is_trade_intent, web_ask_kind, is_answerable_chip, cs.validate_message,
               cs.strip_trailing_disclaimer, cws._scrub_market_figures, cws.sanitize_web_query):
        started = time.thread_time()
        fn(text)
        assert time.thread_time() - started < 0.5, (fn.__name__, unit)


def test_the_tables_are_populated():
    assert len(IDENTITY_KEEP) >= 30 and len(IDENTITY_CHANGE) >= 30
    assert ci._STANDALONE_RE.search("too late to buy")
