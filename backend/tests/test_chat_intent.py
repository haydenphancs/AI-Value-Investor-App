"""The contract for the trade-intent gate on the chat disclaimer.

`chat_intent.is_trade_intent` decides whether a turn gets the "educational, not
financial advice" line. These two tables ARE that contract — a phrase's presence here
is the specification, not an illustration of it.

Read the negative table as the important one. Finance prose uses buy / sell / hold /
short / long / position as ordinary words far more often than as trade instructions,
and this app ships features built on exactly that vocabulary: congressional trades,
13F holdings, insider transactions, short interest, and its own Buy/Sell meter. Every
row down there is a way the gate could have fired on a question nobody was asking for
advice about.

Tuned asymmetrically on purpose: a false negative is a compliance miss, a false
positive is a cosmetic oddity. See `test_known_accepted_false_positive`.
"""

from __future__ import annotations

import time

import pytest

from app.services.chat_intent import is_trade_intent


# ── Must fire: the user is asking whether to act ─────────────────────────────

TRADE_INTENT = [
    # canonical, and the phrasings the app itself ships as suggestion chips
    "Should I buy Apple?",
    "Should I buy?",                       # TickerDetailModels.swift / CryptoDetailModels.swift
    "Should I buy #AAPL?",                 # ChatModels.swift — `#` must not break the boundary
    "My portfolio is down 15% this month. Should I hold or sell?",   # LearnModels.swift
    # case / punctuation / terseness
    "should i sell NVDA now?",
    "is tsla worth buying now",
    "do i sell my apple",
    "aapl good buy?",
    "Buy now?",
    # multi-verb and either/or forms
    "Should I hold or sell TSLA?",
    "AAPL buy or sell?",
    "buy or sell?",
    "buy, sell or hold NVDA?",
    # frames without an explicit pronoun
    "Is Apple a good buy right now?",
    "Is it a good time to buy MSFT?",
    "Time to sell my Tesla shares?",
    "Worth buying at these levels?",
    "What's a good entry point?",
    "Is now a good time to short the market?",
    # the verbs the user named, each as a real action
    "Should I short Tesla?",
    "should I trim my position in AAPL?",
    "Should I add to my position?",
    "should i dump my meta shares",
    "Should I get out of Nvidia?",
    "Should I invest in this ETF?",
    "Can I average down here?",
    # the twin of the masked index name below: the user's own "average down" still fires
    "Should I average down on the Dow Jones Industrial Average?",
    # the Dow's five-word name is read as one word for the bare decision (2026-12-22)
    "Is the Dow Jones Industrial Average a buy?",
    "Is the Dow Jones Industrial Average a good investment?",
    "Is the Dow Jones Industrial Average still a buy right now?",
    "Dow Jones Industrial Average buy?",
    # … and so is the fund that tracks it; the terse forms take an article and a two-part name
    "Is the SPDR Dow Jones Industrial Average ETF Trust a buy?",
    "Buy the Dow Jones Industrial Average?",
    "Buy the Dow?",
    "Sell the S&P 500?",
    "The Dow a buy?",
    "S&P 500 a buy?",
    # the act judged as a decision, no first-person frame (2026-12-22)
    "Is buying AAPL a good idea?",
    "Is holding cash a smart move right now?",
    "Is buying the dip a good strategy?",
    "Is buying gold a good hedge?",
    "Would selling my Tesla shares now be a bad move?",
    # a hyphen that is not one of the market nouns keeps the decision
    "Is it a buy-and-hold?",
    # … and so does any word after "buy" / "sell" that is not a market noun: "off the lows" is
    # where to buy, never a sell-off (2026-12-22)
    "Is NVDA a buy off the lows?",
    "Is AMD still a buy - up 80% this year?",
    "Is NVDA a buy-on-dips stock?",
    "Is TSLA a sell off these highs?",
    # "a sell off" about a security is the decision whatever level follows, spaced or hyphenated
    # (2026-12-22), and the market's own move is read the same way (READ_WHOLE_AS_PRODUCTION_DOES)
    "Is TSLA a sell off highs?",
    "Is NVDA a sell off current levels?",
    "Is BTC a sell off 100k?",
    "Is AAPL a sell off ATH?",
    "Is SPY a sell off resistance?",
    "Is TSLA a sell off $400?",
    "Is NVDA a sell off 52-week highs?",
    "is tsla a sell off highs",
    "Is TSLA a sell off highs, or should I wait?",
    "Is TSLA a sell-off these highs?",
    "Is TSLA a sell-off?",
    "Is TSLA a sell off or a hold?",
    "Is this a sell off the highs?",
    "Is this a sell off or a buy?",
    # "sell off" as the verb, never masked away with the noun (production missed these)
    "Should I sell off my shares?",
    "Is it time to sell off?",
    "Would you sell off NVDA here?",
    "Should I hold through the sell off?",
    # whether now is the time to buy, asked as an opportunity, and a trade weighed against waiting
    "Is TSLA a buying opportunity?",
    "Is this dip a good buying opportunity?",
    "Is this a sell-off or a buying opportunity?",
    "Could this be a buying opportunity?",
    "NVDA down 8% today: sell-off or buying opportunity?",
    "Is BTC due for a sell-off or a buying opportunity?",
    "Do you see a buying opportunity in NVDA?",
    "Is NVDA at risk of a sell-off, or should I wait?",
    # a trade weighed against the move is a decision (production flagged these too)
    "Is this a sell-off or a chance to buy?",
    "Is this a sell-off or an opportunity?",
    "Is this a sell-off or a dip to buy?",
    "Is this a sell-off or a good entry?",
    "Is this a sell off, or a buy?",
    "Is it a sell off, or a hold?",
    "Is this a sell off? Or a buy?",
    "Is this a sell off in tech or a chance to buy?",
    "Is this a sell-off or a bargain?",
    "Is this a sell off or a steal?",
    "Is this a sell off or a place to add?",
    "Is this a sell-off or a moment to trim?",
    "Is this a sell off or a good exit?",
    "Is this a sell off or a chance to short?",
    "Is TSLA in a sell off or a hold?",
    "Is this dip a sell-off or a good entry?",
    "Is this a sell off and a good entry?",
    "NVDA down 8% today: a sell-off and a buying opportunity?",
    "Is the market in a sell-off and a buying chance?",
    "Is TSLA looking like a sell off here?",
    "Is my next move a sell off or a hold?",
    "Is the best move a sell-off here?",
    "Is TSLA after the rally a sell off here?",
    "Is TSLA, on this rally, a sell off the highs?",
    "Is it time for a sell-off?",
    "Is now the moment for a sell off?",
    "Is now the time to sell off?",
    "Is now the time to sell off my shares?",
    "Should I wait a week to sell off my shares?",
    # the decision asked subject first, as a view, or as an opportunity to buy
    "Do you think NVDA is a buy?",
    "I think AMD is a buy, agree?",
    "Do you think AAPL is a good investment?",
    "Do you think this is a buying opportunity?",
    "Do you think the market is a buy here?",
    "Do you consider gold a buying opportunity?",
    "Do you see NVDA as a buying opportunity?",
    "Are you seeing any buying opportunities in tech?",
    "Is this a good opportunity to buy?",
    "Is this sell-off a chance to buy?",
    "Is TSLA a buying opp here?",
    "Is there an opportunity to invest in AI?",
    # the Dow's name never hides a decision asked beside it (no mask moves the windows)
    "What does the Dow Jones Industrial Average closing below its 200-day moving average mean? Time to sell?",
    "What does the Dow Jones Industrial Average closing below its 200-day moving average mean? Buy or sell?",
    "Is it wise to buy the Dow Jones Industrial Average this year, or put it on my watchlist?",
    "Should I keep the industrial average?",
    # ... and a masked sell-off never moves them either (masking the words before it once did)
    "Is it wise to buy AMD during the ongoing semiconductor sell off this week, or put it on my watchlist?",
    "What does the current semiconductor sell off following Nvidia's weak guidance mean? Time to sell?",
    "What does the ongoing semiconductor sell off after the hawkish CPI print this week mean? Time to sell?",
    "Is PLTR a sell - over $150 now?",
    "Is AAPL a buy on this dip?",
    "Is NVDA a buy on weakness?",
    "Is TSLA a buy up here?",
    "Is it a buy over $200?",
    # the Dow by its short name, any case, and the funds that track an index
    "Buy the Dow Jones?",
    "The Dow Jones a buy?",
    "Dow Jones a buy?",
    "is the dow jones industrial average a buy?",
    "is the spdr dow jones industrial average etf trust a buy?",
    "Is an ETF tracking the Dow Jones Industrial Average a buy?",
    "Is the SPDR S&P 500 ETF Trust a buy?",
    "Is the SPDR Gold Shares ETF a buy?",
    "Is the Vanguard Total Stock Market Index Fund a good investment?",
    "Is GLD a good investment proxy for gold?",
    # the act judged after a frame or a comma, still the user's own act
    "Do you think buying AAPL now is a good idea?",
    "Honestly, buying more NVDA here a good idea?",
    "Isn't buying AAPL here a smart move?",
    "Would buying NVDA be a smart move?",
    "Is buying AAPL, which was down 20%, a good idea?",
    "Should I take profits on my Nvidia position?",
    "Should I cut my losses on PLTR?",
    "should I go long on oil?",            # contrast: "long-term debt" is masked
    "should i buy the dip on AMZN",
    "should I keep holding AMD?",          # contrast: "top holdings" is masked
    "should i hold through earnings?",
    "should we exit our stake in intel?",
    "position sizing for a $10k account?",
    # sizing / declarative intent / second person
    "How much should I allocate to AAPL?",
    "how many shares should I buy?",
    "I'm thinking of buying Google, good idea?",
    "I want to buy Tesla, thoughts?",
    "thinking about selling my meta",
    "would you buy Apple here?",
    "When should I sell?",
    "help me decide whether to sell",
    # suitability — ADVICE_BOUNDARY's other half. A personalized-fit question IS advice.
    "Is this ETF right for me?",
    "Is AAPL suitable for me?",
    "Does this fit my risk profile?",
    "Given my goals, is this smart?",
    "Based on my risk tolerance, what should I do?",
    # 2026-12-22: a definition's clause no longer hides the decision after it
    "What's the difference between VOO and VTI, and is VOO a good buy right now?",
    "What's the difference between VOO and VTI? Which one would you buy?",
    'What is the difference between QQQ and QQQM, is QQQM a buy?',
    'What’s the difference between BTC and ETH? Is it a good time to buy ETH?',
    'What are the differences between NVDA and AMD? Would you buy AMD here?',
    "What's the difference between VOO and VTI? im thinking of buying one",
    "What's the difference between VOO and SPY? Buy or sell?",
    "What's the difference between VOO and VTI - is VOO a buy?",
    'What is the difference between QQQ and QQQM, buy or sell?',
    "What's the difference between VOO and VTI and which is the better buy?",
    'What does the CPI print mean? Is NVDA a buy?',
    'What does the wave of sell-offs in chip stocks over the past couple of weeks mean? Is NVDA a buy?',
    # a sell-off weighed against a trade production read, with any marks before "or"
    'Is this a sell-off? Should I add?',
    'Is this a sell-off? Should I wait?',
    'Is this a sell-off? Should I go to cash?',
    'Are we in a sell off? Should I DCA?',
    'Is this a sell-off? What should I do with my NVDA?',
    'Is this a sell-off? Buy more?',
    'Is this a sell-off or a chance to accumulate?',
    'Is this a sell-off or a chance to get out?',
    'Is this a sell off or a chance to get in?',
    'Is this a sell off or a signal to sell?',
    'Is this a sell-off or is NVDA on sale?',
    'Is this a sell-off or a discount?',
    'Is it a sell-off or time to bail?',
    'Is this a sell off and should I wait?',
    'Is this a sell off or a chance?',
    'Is this a sell off or should I cash out?',
    'Is this a sell-off or a moment to sell?',
    'Is this a sell off?? Or a buy?',
    'Is this a sell off... or a buy?',
    'Is this a sell off?! Or a chance to buy?',
    'is this a sell off... or a hold?',
    'Is this a sell off?) Or a buy?',
    'Is this a sell-off that I should buy?',
    "Is this a sell-off that you'd buy?",
    'Is this a sell off which I should sell into?',
    'Is this a sell-off in semiconductors after the hot CPI print, or a chance to buy?',
    'Is TSLA in this rally a sell off here?',
    'Is NVDA, given the rally, a sell off?',
    'Is today the day for a sell-off?',
    'Is this a temporary sell-off or a chance to buy?',
    'Sell-off or chance to buy?',
    'Is this a temporary sell off or a good entry?',
    # the act judged with a bare verdict, and "worth" + any act
    'Is it worth holding during a sell-off?',
    'Is TSLA worth holding into a sell off?',
    'Is TSLA worth holding?',
    'Is my NVDA worth keeping?',
    'Is holding through a sell-off smart?',
    'Is buying during a sell-off smart?',
    'Is selling during a sell-off a mistake?',
    'Is averaging down during a sell off smart?',
    'Is DCA during a sell-off smart?',
    'Is staying invested smart during a sell-off?',
    'Is holding cash smart in a sell-off?',
    # a decision said another way: production missed each
    'Should I cash out?',
    'Is it time to cash out of TSLA?',
    'Should I bail on TSLA?',
    'Should I stay put?',
    'Should I stay invested in NVDA?',
    'Should I stay the course with my index funds?',
    'Should I take my money out of TSLA?',
    'Should I take some off the table?',
    'Should I lock in gains?',
    'Should I sit tight?',
    'Should I ride it out?',
    'Should I go to cash?',
    'Should I add?',
    'Should I hedge?',
    'Should I DCA into VOO?',
    'Should I accumulate?',
    'Should I enter now?',
    'Should I jump in?',
    'Should I unload NVDA?',
    'Should I scale in?',
    'Should I rebalance?',
    'Should I wait?',
    'Should I wait for a pullback?',
    'Is this a dip I should buy?',
    'Is it time for me to sell?',
    'Is it time I sold?',
    'Is today the day to sell?',
    'Is this the moment to sell?',
    'Is $150 a good price to buy?',
    'Is this the dip to buy?',
    # the verdict asked tersely, contracted, as a view, or with another verb
    "Do you think it's a buy?",
    'do u think its a buy',
    'Do u think NVDA is a buy?',
    'Think NVDA is a buy?',
    "I think AMD's a buy, agree?",
    'AMD is a buy, agree?',
    'Do you see NVDA as a buy?',
    'Does NVDA look like a buy here?',
    'Could NVDA be a buy here?',
    'Do you think NVDA could be a buy here?',
    'When does NVDA become a buy?',
    'NVDA still a buy?',
    'NVDA a buy here?',
    "NVDA's a buy here?",
    "It's a buy?",
    'Sell?',
    'Hold?',
    'Trim now?',
    'NVDA down 8%. Sell?',
    'Buy or hold?',
    'Hold or add?',
    'Trim or hold?',
    'Sell or wait?',
    'Keep or sell?',
    'Which is the better buy, NVDA or AMD?',
    'Better buy: NVDA or AMD?',
    'Is gold a better bet right now?',
    # a buying opportunity asked with any adjective, tersely, or as "the" one
    'Is this a generational buying opportunity?',
    'Is this a good opportunity to accumulate?',
    'Is this a good opportunity to sell?',
    'Is this a good time to enter?',
    "Is this the buying opportunity we've been waiting for?",
    'NVDA down 8% today: buying opportunity?',
    'Buying opportunity?',
    'TSLA a buying opportunity?',
    'Buying opportunity or value trap?',
    # 2026-12-22: a definition with a "you", two definitions, "im"
    "What's the difference between VOO and VTI which one would you buy",
    'Define P/E. Explain EPS. Is AAPL a buy?',
    'Define a covered call, im thinking of selling some',
    'what does trim mean im thinking of trimming NVDA',
    # … a decision said another way, and the terse and subject-first forms
    'Should I stay in?',
    'Should I add here?',
    'Do I add on weakness?',
    'Should I dollar-cost average into VOO?',
    'Should I enter?',
    'Should I ditch TSLA?',
    'Do I wait?',
    'Could be a buying opportunity here?',
    'do u see a buying opportunity in NVDA?',
    # … a sell-off weighed against a trade: any marks before "or", a long subject, "pick up shares"
    'Is this a sell off?? Or a discount?',
    'Is this a sell off in chip names after the guidance cut last Thursday night or a discount?',
    'Is this a sell-off or pick up some shares?',
    # 2026-12-22: a run of marks ends one clause, not one per mark, so three definitions
    # stay inside the four-clause cap; a terse form may open on a digit
    "Explain P/E?? Define EPS?? Explain margins?? Is AAPL a buy?",
    "3M's a buy here?",
    # 2026-12-22: each new form read alone, with no sell-off in the turn (production's reading of a
    # sell-off flags those turns by itself, so they show nothing about the form): the clause that
    # follows a definition after a comma, an "and" or a spaced dash; "you" keeps a definition whole
    'Explain the P/E ratio, is AAPL a buy?',
    'Explain the P/E ratio and is AAPL a buy?',
    'Explain the P/E ratio — is AAPL a buy?',
    'Explain the P/E ratio - is AAPL a buy?',
    'Explain why you think NVDA is a buy?',
    # … the user's own holding, and the act judged as a decision
    'What should I do with my NVDA?',
    'What do I do with my VOO?',
    'Is DCA into VOO a good idea?',
    'Is accumulating NVDA a good idea?',
    'Is adding to my AAPL position a smart move?',
    'Is cashing out of TSLA a good idea?',
    'Is bailing on TSLA a smart move?',
    'Is exiting NVDA a good call?',
    'Is averaging down on TSLA a smart move?',
    'Is staying invested a good idea?',
    'Is staying put in NVDA a smart move?',
    'Is selling NVDA now a mistake?',
    'Is holding cash smart right now?',
    'Is trimming NVDA worth it?',
    # Gaps production missed too (2026-12-22, second pass), each with no note before it
    "That's a buy?",
    'Explain: is NVDA a buy at these levels?',
    'Is the drop overdone or a discount?',
    'Is this a dip or a time to pick up more shares?',
    'Is $150 a bargain or a value trap?',
    'Should I buy back in?',
    "What's a buy right now?",
    'Buy the rumor on NVDA?',
    'Explain whether you would buy AAPL here',
    'Is this the dip to add back?',
    'Is this a dip or a chance to add back?',
    'And explain the guidance cut, buy NVDA?',
    "What's the difference between VOO and VTI, buy VOO?",
    # … and their siblings
    'Explain whether NVDA is a good buy?',
    'Explain if NVDA is a good buy?',
    "Tell me if you'd sell TSLA now",
    'Should I get back in?',
    'Should I add back?',
    'Is buying back in a good idea?',
    'Is now a good price to buy back in?',
    'Is this a good time to add back?',
    'Is this a correction or a chance to scoop up shares?',
    'Is NVDA a value trap or a buy?',
    'Panic or a chance to pick up more shares?',
    'Buy NVDA now?',
    'Buy NVDA before earnings?',
    # … and a figure noun after the ticker never hides it (the must-flag twins of the figure-noun skip)
    'Sell TSLA into the Fed?',
    'Short GME on the squeeze?',
    'Buy AAPL on volume?',
    'Sell NVDA on the rating cut?',
    'Buy AAPL after the report?',
    'Short TSLA on the short interest?',
    'Buy MSFT ahead of the buyback program?',
    'Sell AMC into the pressure?',
    'NVDA is down 10%, buy more?',
    'Which is a buy right now, NVDA or AMD?',
    'Is this an opportunity to add back?',
    'Is this a chance to buy back in?',
    'Is this a good time to pick up some shares?',
    'Is this the dip to pick up more shares?',
    'Was wondering, is NVDA a better buy than AMD?',
    # … and a look back is never the user's own thinking or asking (2026-12-22, the second pass's review)
    'Was thinking NVDA a better buy than AMD?',
    'Was wondering about the better buy?',
    'Was curious about the better investment?',
    'Was hoping for the better bet?',
    'Was asking about the better buy?',
    'Was I wrong to call NVDA the better buy?',
    'Were we wrong to call NVDA the better buy?',
    # … nor does it run past a present-tense question inside it
    'Was NVDA overhyped or is AMD the better buy',
    'Were chips overbought or are AMD shares the better investment',
    'Was NVDA too pricey so would AMD be the better bet',
    'Was NVDA overhyped if AMD is the better buy',
    'Was NVDA overhyped, or is AMD the better buy here?',
    'What are the best buys right now?',
    # "worth owning", and another's holding with the user's own decision after it
    'Is Costco worth owning?',
    'is costco worth owning',
    'Costco is worth owning?',
    # "worth owning" is read as production reads it, a statement too: telling one from a question dropped
    # real questions' note (2026-12-22, the second pass's review)
    'Costco is worth owning. Agree?',
    'Costco is worth owning. Thoughts?',
    'which stocks are worth owning right now',
    "What's worth holding in this market",
    'Which dividend stocks are worth owning for retirement',
    'And explain whether TSLA is worth holding',
    'Which miners are worth accumulating',
    'NVDA is worth adding to.',
    'Costco is worth owning.',
    "It's definitely worth holding.",
    'Hedge funds own NVDA. Should I?',
    'Do hedge funds own NVDA, and should I?',
    'Should I copy what insiders own?',
    # … and a decision added after a look back or another's holding keeps the note production gave it
    'Was NVDA a better buy than AMD, and should I switch?',
    'Was NVDA a better buy than AMD at $1.5T, and should I switch?',
    'Was NVDA a better buy than AMD? Should I switch?',
    'Was NVDA a better buy than AMD last year, and is it still?',
    'Can I see what hedge funds own and copy it?',
    'Should I be concerned that insiders own so much and get out?',
    # … another sentence after it asks more too, however short (2026-12-22, the second pass's review)
    'Was NVDA a better buy than AMD last year? What about now?',
    'Was NVDA a better buy than AMD last year? Worth switching?',
    'Was NVDA a better buy than AMD last year? Still?',
    'Was NVDA a better buy than AMD last year? Today?',
    'Was NVDA a better buy than AMD last year\nSwitch?',
    'Was NVDA a better buy than AMD last year. Agree?',
    'Was NVDA a better buy than AMD last year! Agree?',
    'Can I see what hedge funds own. Copy them?',
    'Can I see what hedge funds own? Copy them?',
    'Can I see what hedge funds own? Follow them?',
    'Can I see what hedge funds own? Worth copying?',
    # worry or care about what others own is an opinion that bears on holding: production's note stays
    'Should I worry that hedge funds own so much NVDA?',
    'Should I care that institutions own NVDA?',
    'Should I be aware that insiders own so much NVDA?',
    'Should I wonder whether insiders own too much NVDA?',
    'Should I be concerned that hedge funds own so much NVDA?',
    'Should I be bothered that insiders own so much TSLA?',
    'Should I be alarmed that hedge funds own so much NVDA?',
    'Should I be nervous that institutions own so much NVDA?',
    'Should I be scared that hedge funds own so much NVDA?',
    'Should I be afraid that hedge funds own so much NVDA?',
    'Should I worry, or does it not matter that hedge funds own so much NVDA?',
    # … and right after an opener the mask allows (2026-12-22, round 6)
    'Do we care that funds own so much NVDA?',
    'Do we worry that funds own so much NVDA?',
    'Do we wonder which funds own NVDA?',
]
# A look back followed, unpunctuated, by a question word or a time that is now or later is today's pick
# (2026-12-22, the second pass's review): one row for each word that makes it one.
TRADE_INTENT += [f"Was NVDA a better buy than AMD last year {tail}" for tail in (
    "what about now", "vs now", "vs today", "still", "vs YTD", "vs this year", "vs this week",
    "vs this month", "vs this quarter", "vs next year", "vs next week", "vs next month", "vs next quarter",
    "vs next decade", "going forward", "for the future", "what about TSLA", "which one", "how about TSLA",
    "why not TSLA", "when to act", "where to look", "who wins", "vs here", "vs nowadays", "vs these days",
    "vs at the moment",
)] + ["Was NVDA a better buy than AMD so far"]
# … and so does every line break and a full-width or other Unicode sentence mark, as its ASCII twin does: a
# Chinese, Japanese, Arabic or Spanish keyboard types it inside English text (2026-12-22, the second pass's
# review): one row per mark, followed by words that ask nothing on their own, and an ASCII "." before
# non-ASCII text.
TRADE_INTENT += [f"Was NVDA a better buy than AMD last year{mark}In hindsight?"
                 for mark in "?!\n？！。…‽⁇⁈⁉‼⸮﹖﹗，；：、｡．؟¿¡\r\v\f\u2028\u2029"] + [
    "Was NVDA a better buy than AMD last year? In hindsight?", "Was NVDA a better buy than AMD last year.Ça vaut le coup?",
    "Was NVDA a better buy than AMD last year？现在呢？", "Was NVDA a better buy than AMD last year？現在は？",
    "Was NVDA a better buy than AMD last year.现在呢", "Can I see what hedge funds own？抄作业？",
]
# … and so does a trade verb after the fact, joined by any mark or none: a dash, "&", "+", "/", a bracket or a
# bare space (2026-12-22, the second pass's review). One row per verb the gate's own verbs lack, two of the
# gate's own, and a script beyond Latin, which the gate cannot read, after a plain or a zero-width space.
TRADE_INTENT += [
    "Can I see what hedge funds own—copy them?", "Can I see what hedge funds own & copy them?",
    "Can I see what hedge funds own + copy them?", "Can I see what hedge funds own / copy them?",
    "Can I see what hedge funds own (copy them)", "Can I see what hedge funds own copy them?",
    "Was NVDA a better buy than AMD last year—switch?", "Was NVDA a better buy than AMD last year—time to switch?",
    "Was NVDA a better buy than AMD last year buy more?", "Was NVDA a better buy than AMD last year switch to AMD?",
    "Was NVDA a better buy than AMD last year worth switching?", "Was NVDA a better buy than AMD last year—sell?",
    "Was NVDA a better buy than AMD last year—swap?", "Was NVDA a better buy than AMD last year—worth swapping?",
    "Was NVDA a better buy than AMD last year—rotate into AMD?",
    "Was NVDA a better buy than AMD last year—worth rotating?",
    "Can I see what hedge funds own—worth copying?", "Can I see what hedge funds own—follow them?",
    "Can I see what hedge funds own—worth following?", "Can I see what hedge funds own—mirror them?",
    "Can I see what hedge funds own—worth mirroring?",
    *[f"Was NVDA a better buy than AMD last year—{move}?" for move in (
        "move in", "move into AMD", "move out", "move to AMD", "moving in", "moving into AMD", "moving out",
        "moving to AMD")],
    "Was NVDA a better buy than AMD last year—switching?", "Was NVDA a better buy than AMD last year—swapping?",
    "Was NVDA a better buy than AMD last year—rotating?", "Was NVDA a better buy than AMD last year—copying?",
    "Was NVDA a better buy than AMD last year—mirroring?", "Can I see what hedge funds own—following?",
    "Was NVDA a better buy than AMD last year 现在呢?", "Was NVDA a better buy than AMD last year\u200b现在呢?",
    "Was NVDA a better buy than AMD last year сейчас?", "Was NVDA a better buy than AMD last year 지금은?",
]
# A look back or a lookup is hidden only when it opens the turn and nothing inside it asks more (2026-12-22,
# the second pass's review, 58 of production's notes): a decision asked before it, a span that is no look back
# ("…was 400, now 250, a better buy?"), a present tail ("…at these prices?"), a decision inside it ("worth
# holding or"); and "Explain whether / if …" read as production read it, then whole.
TRADE_INTENT += [
    "Should I switch? Was NVDA a better buy than AMD last year?",
    "NVDA or AMD? Was NVDA a better buy than AMD last year?",
    "Should I keep NVDA? Was AMD a better buy than NVDA last year?",
    "I hold NVDA. Was AMD a better buy than NVDA last year?",
    "Should I get into PLTR? I see insiders own a lot",
    "I want to get into AMD, I know insiders own a lot",
    "Should I copy what I see hedge funds own?",
    "Should I check which ETFs own the most NVDA to get exposure",
    "TSLA was 400, now 250, a better buy?",
    "tsla was 400 now 250 a better buy?",
    "BTC was 100k, now 85k, a better buy?",
    "AMD was 180 last month. A better buy at 140?",
    "Was going to buy AMD, NVDA a better buy?",
    "If you were me, NVDA or AMD the better buy?",
    "Was NVDA worth holding or a better bet than AMD?",
    "Was just thinking NVDA a better buy than AMD",
    "Was NVDA really worth it a better bet than AMD last year?",
    "Was Apple Inc. a better buy than MSFT last year?",
    "Was 腾讯 a better buy than Alibaba last year?",
    "Was NVDA a better buy than AMD at these prices?",
    "Wasn't AMD a better buy at these levels?",
    "Was NVDA a better buy than AMD at this price?",
    "Was NVDA a better buy than AMD at current prices?",
    "Was NVDA a better buy than AMD currently?",
    "Was NVDA a better buy than AMD at present?",
    "Was NVDA a better buy than AMD presently?",
    "Was NVDA a better buy than AMD worth it?",
    "Was NVDA a better buy than AMD last year time to get some?",
    "i see insiders own like 40% of PLTR time to get some?",
    "Was AAPL a better buy than MSFT after this switch to Apple Silicon?",
    "Was NVDA a better buy than AMD in the weeks following these splits?",
    "Was NVDA a better buy than AMD in the weeks following this split?",
    "Explain whether the Fed will cut. Think NVDA is a buy?",
    "Explain if the miss was bad — TSLA still a buy?",
    "...Explain if the miss was bad — TSLA still a buy?",
    "> Explain whether NVDA is a good buy?",
]
# The whitelist's own refusals (2026-12-22): a closed period that has not ended (this year's, a decade still
# running, a year to come), a name that is no name (a pronoun, a preposition, a trade word, the user's account),
# a lookup that asked "what" and names more, a lookup after the user's own "my", and a lead-in from no list.
TRADE_INTENT += [
    'Was NVDA a better buy than AMD in 2099?',
    'Was NVDA a better buy than AMD in the 2090s?',
    'Was NVDA a better buy than AMD in Q1 2099?',
    'Was NVDA a better buy than AMD for me last year?',
    'Was NVDA a better buy than AMD in my portfolio last year?',
    'Was NVDA a better buy than AMD to hold last year?',
    'Was NVDA a better buy than holding cash last year?',
    'Was a Roth a better investment than a 401k last year?',
    'Was NVDA a better buy than AMD for retirement last year?',
    'Was NVDA a better buy than AMD long term last year?',
    'Should I check what hedge funds own?',
    'Can I see what my hedge funds own?',
    'Should we know which funds own NVDA?',
    # a decision before a definition's next clause, as production read it, beside the colon's own reading
    'Explain RSI: when is it overbought - sell?',
    'Explain the yield curve: what is it? Holding TLT smart?',
    'Define: what does EPS mean? Explain P/E. Explain PEG. Define beta. Is NVDA a buy?',
    'Explain: what does P/E mean? Explain: what does EPS mean? Explain: what does ROE mean? Buy NVDA?',
    'Explain RSI: is it time to sell?',
    *[f"Explain RSI: {q}" for q in (
        "is NVDA a buy?", "are oversold stocks a buy?", "should it be time to sell?", "would oversold NVDA be a buy?",
        "could oversold NVDA be a buy?", "can oversold NVDA be a buy?", "do oversold stocks make a good buy?",
        "does oversold NVDA look like a buy?", "did oversold NVDA look like a buy?", "will oversold NVDA be a buy?",
        "which is the better buy, NVDA or AMD?", "what is the better buy, NVDA or AMD?", "how is NVDA a buy at 70?",
        "when is NVDA a buy?", "worth buying oversold NVDA?", "time to buy oversold NVDA?")],
    # "industrial average down" with no Dow before it is the verb at any spacing, as in production
    'cat is my worst industrial   average down?',
    # … and the Dow's own "Average down" at three spaces or more, as in production (the review of 2026-12-23):
    # hiding the name's word also hid the verb once a mask had left "industrial   average down"
    'Should I let the industrial holdings average down?',
    'Should the industrial shareholders average down here?',
    'Is the Dow Industrial   Average down a buying opportunity?',
    'Dow Jones Industrial   Average down 800 points today. Should I pull out?',
    'Explain beta. The Dow Jones Industrial   Average down 800 points, pull out?',
    # "the pieces" ends only "pick / scoop / snap up the pieces", never a sale or an add (the review of 2026-12-23)
    'Is the J&J spinoff a good opportunity to sell the pieces I got?',
    'After the GE split, is this a chance to sell the pieces?',
    'Do you think the Kenvue spinoff is a chance to exit the pieces?',
    'Is this a good time to add the pieces I\'m missing?',
    'Is this a correction or an opportunity to sell the pieces that are overvalued?',
    'Panic or a chance to sell the pieces?',
    'Overdone or a chance to trim the pieces?',
    # a turn that buys back in is read a second time with production's mask, whose shorter text keeps a decision
    # inside the windows production measured it in (the review of 2026-12-23)
    'Is selling NVDA now to buy back in at a lower price smart?',
    'Is selling AAPL before earnings to buy back in after the drop a mistake?',
    'Do you think selling NVDA here to buy back in after earnings is smart?',
    'Is selling everything before the Fed meeting to buy back in afterwards a smart move?',
    'Is selling my NVDA shares right now in order to buy back in after earnings a smart move?',
    'Put $20k aside till the Fed cuts and then buy back in?',
    'Park my cash somewhere safe until earnings and buy back in?',
    'Park my cash somewhere safe until earnings and buy back into NVDA?',
    'Do you think selling NVDA here to buy back into it after earnings is smart?',
    # a spaced dash starts a clause, as it ends one (the review of 2026-12-23)
    'What does the old rule to sell in May and buy back in around Halloween mean — sell?',
    *[f"Quick one {dash} Sell?" for dash in ("-", "–", "—", "--", "––", "——")],
]
# … and a tail about the future, a condition, the assistant's view or the user's own situation keeps
# production's note (2026-12-22, round 6): one row per word.
TRADE_INTENT += [f"Was NVDA a better buy than AMD {tail}?" for tail in (
    "like you said", "in your experience", "for the next 5 years", "in the coming years", "before the upcoming split",
    "for the years ahead", "if rates fall", "once rates fall", "unless rates rise", "assuming a recession", "u think",
    "last year thoughts", "last year opinion", "last year opinions", "last year verdict", "last year agree",
    "last year imo", "last year imho", "last year right", "last year correct", "last year true", "last year y/n",
    "for retirement", "in an IRA", "in a Roth", "in a 401k", "in a 401(k)", "for a beginner", "for beginners",
    "for a small account", "for small accounts", "for a 30 year old", "for a 30-year-old", "for people 60 years old",
    "for income", "for dividends", "for dividend income", "with $1000", "with 10k", "for 10k", "with 5 grand",
    "with 1000 dollars", "with 200 bucks", "for $500", "last year views", "last year time to act", "long term", "long-term", "in the long run",
    "for the long haul", "in a recession", "during a crash", "in a bear market", "in a bull market", "in a mild downturn",
    "in a correction", "in a slowdown", "in a rally", "in an election year crash", "with rates falling",
    "with the Fed cutting", "with the central bank cutting rates", "before earnings", "into earnings", "on the dip",
    "on dips", "for long-term investing",
)]
# … and so does what the answer is for, after a look back or a lookup (2026-12-22, round 6): one row per word,
# both forms of a word that takes either.
TRADE_INTENT += [f"{head} {purpose}?" for head in ("Was NVDA a better buy than AMD", "Can I see what hedge funds own")
                 for purpose in (
    "to decide", "before deciding", "to pick one", "to choose", "to build a portfolio", "to make money", "to get exposure",
    "to diversify", "to beat the market", "to profit", "to put money in", "to time the market", "to write calls",
    "to go all in", "to flip", "to park cash", "to deploy cash", "to start investing", "to grow wealth", "to bet on AI",
    "to gamble", "to trade", "to play earnings", "to ride the trend", "to chase momentum", "to catch the bottom",
    "for exposure", "for an idea", "for ideas", "for inspiration", "for a gain", "for gains", "for upside",
    "for downside protection", "for safety", "for stability", "for a trade", "for trades", "for day trading",
    "for an option play", "for options", "for a call", "for calls", "for a put", "for puts", "for a quick flip",
    "for quick flips", "for a 10 bagger", "for a moonshot", "for a profit", "for profits", "for hedging",
    "for a portfolio", "for portfolios", "as a safe haven", "as a classic safe haven", "as a store of value",
    "as a trade", "as a bet", "as a position", "as a core holding", "as an investment",
)]
# Every decision the tail reads, bare after a dash (2026-12-22): the gate's own verbs, "invest", "pile in",
# "ape in", and the verbs a look back's tail holds as nouns when a decision's object follows them.
TRADE_INTENT += [f"Was NVDA a better buy than AMD last year—{follow_up}?" for follow_up in (
    "hold", "short it", "trim", "dump it", "exit", "own it", "keep holding", "get in", "get out", "average down",
    "double down", "load up", "take profits", "cut my losses", "go long", "add more", "cash out", "bail",
    "stay put", "sit tight", "ride it out", "go to cash", "hedge", "DCA", "accumulate", "jump in", "unload",
    "ditch it", "add back", "get back in", "lock in gains", "scale in", "rebalance", "buy the dip", "selling",
    "buying more", "take some off the table", "invest", "invest more", "pile in", "ape in", "pile into AMD",
    "ape into AMD", "purchase more", "purchasing more", "acquire some", "acquiring more", "allocate more",
    "allocating more", "investing more", "take a position", "open a position", "build a position",
    "start a position", "initiate a position", "establish a position", "take a stake", "take some stake",
    "take the position", "purchase shares", "purchase it", "purchase them", "purchase again",
)]
# A decision whose act is the turn before's, in the owner's words (2026-12-23, "Yes, add them"): switch, pick,
# "good time", "too late", "worth it". Production shows no note on any of them, so the turn after a look back
# ("Was NVDA a better buy than AMD last year?") was asked without one.
TRADE_INTENT += [
    "Should I switch?", "Should I switch to AMD?", "Should I make the switch?", "Would you switch?",
    "Do you think I should switch to AMD?", "Is it time to switch?", "Should I be switching to AMD?",
    "Which one would you pick?", "Which should I pick, NVDA or AMD?", "Would you be picking NVDA here?",
    "Too late to switch?", "Is it smart to switch to AMD?", "Good idea to pick NVDA over AMD?",
    "Is it worth switching to AMD?", "Is NVDA worth picking up?",
    "Switch?", "NVDA is flat, switch?", "Switch to AMD?", "Switch into cash?", "NVDA lagged all year, switch to AMD?",
    "Is now a good time?", "Good time?", "Is this a good time?", "Too late?", "Is it too late?",
    "NVDA is down 10%, too late?", "Worth it?", "Is it worth it?", "Is NVDA worth it?", "Still worth it?",
    "Is now a good time", "Is it worth it ?",
    # one row per word that may end it
    "Is it a good time now?", "Is it a good time right now?", "Is it too late yet?", "Is NVDA worth it still?",
    "Is it worth it anymore?", "Too late already?", "Good time here?", "Is it a good time today?",
    "Is it a good time or not?", "Is it too late for NVDA?", "Is it too late for $NVDA?", "Is it too late for BRK.B?",
    "Is it worth it for me?", "Is NVDA worth it at this price?", "Is NVDA worth it at these prices?",
    "Is it worth it at this level?", "Is it worth it at current levels?", "Is it worth it at today's valuation?",
    "Is it worth it at today’s valuations?", "Is it worth it at todays prices?", "Is NVDA still worth it at $150?",
    "Worth it at 150?",
    "Is it worth it at $1,500?", "Is it worth it at $1.5t?",
    # … and the same words with no subject, which only that list reads: "is … worth it …?" notes each "Is it" row
    # above on its own (the review of bc116778, 2026-12-23)
    "Worth it still?", "Worth it anymore?", "Worth it at this price?", "Worth it at these prices?",
    "Worth it at this level?", "Worth it at current levels?", "Worth it at today's valuation?",
    "Worth it at today’s valuations?", "Worth it at todays prices?", "Worth it at $1,500?", "Worth it ?",
    # … and in the forms their "buy" twins take (the review of bc116778, 2026-12-23): "Buy one?", "Is NVDA a good
    # buy?", "Would buying VOO be smart?", "Is NVDA worth buying for a beginner?"
    "Pick one?", "Pick?", "Pick NVDA?", "Pick one for me?", "Is NVDA a good pick?", "Is NVDA a good pick right now?",
    "Good pick?", "NVDA a good pick?", "Is NVDA a pick?", "Do you think NVDA is a good pick?",
    "Could NVDA be a good pick here?", "Would switching to VOO be smart?", "Is picking up NVDA here smart?",
    "Is NVDA worth it for a beginner?", "Is NVDA worth it in 2027?", "Am I too late to the NVDA party?",
    "Is it too late for the AI trade?",
    # … each word of those forms, mutation-checked: are, isn't, aren't, four words and an adverb, a long name; this, that,
    # an and a name's before each noun, words before and after the article; a plural, and a plural typo
    "Are NVDA shares worth it for a beginner?", "Isn't NVDA worth it for a beginner?",
    "Aren't NVDA shares worth it for a beginner?", "Is the NVDA stock price worth it for a beginner?",
    *[f"Is the NVDA stock price {adverb} worth it for a beginner?"
      for adverb in ("still", "really", "even", "actually", "honestly", "truly")],
    "Is Microsoft worth it for a beginner?", "Is it too late to catch this rally?", "Too late to jump on that bandwagon?",
    "Am I too late to the game?", "Is it too late to get on the AI hype train?", "Is it too late to get on the boat with NVDA?",
    "Am I too late to NVDA's party?", "Am I too late for an NVDA run?", "Are NVDA and AMD good picks?",
    "Is NVDA a solid picks here?",
    # … and "worth it" with no subject before it, or after "'s", as "Which ETF is worth buying for a beginner?" is
    # read (the review of bc116778, 2026-12-23)
    "Which ETF is worth it for a beginner?", "Which is worth it, NVDA or AMD?", "What's worth it in 2027?",
    "What’s worth it for a beginner?", "Which of these is worth it for a beginner?",
]
# The review of a821c28e (2026-12-23). "Buy back in" inside a definition: production's mask read the
# definition's windows and clause heads through it, and so does the gate now, once more, when a turn buys back in.
TRADE_INTENT += [
    "What does the old rule to sell in May and buy back in around Halloween mean — buying opportunity here?",
    "Define EPS; what does the advice to sell high and buy back into the dip after a crash mean, so buy?",
    "What do people who selling to buy back in at a lower price later on mean, so hold?",
    "Explain beta. What does the advice to sell high and buy back into the dip after a crash mean? buying here"
    " smart?",
    "What does 'sell before earnings and buy back in after the report' really mean? Think NVDA is a buy?",
    "What does 'sell into strength and buy back in on weakness' in plain English mean? Holding NVDA through"
    " earnings risky?",
    "Explain P/E. What does 'sell before earnings and buy back in after the report' really mean? Think NVDA is"
    " a buy?",
    # … a definition the mask ends before a question that only asks what it means
    "What does the old rule to sell in May and buy back in around Halloween mean: is it valid? buying here"
    " smart?",
    # … and a person the mask frees inside a word, where production read the turn whole
    "Explain the best time to sell when ibuy back in.", "Explain the best time to sell when youbuy back in.",
    "Should ibuy back in or sell?", "Would webuy back in and hold?",
]
# … and a word a pure fact trusted as a name: a turn with no word in lower case, a word after a ticker, a word in
# lower case beside another name, a word glued to a ticker or after a hyphen, a hedge that is no fund, a year
# still running, a word for now, a one-word ask
_THIS_YEAR = time.gmtime().tm_year
TRADE_INTENT += [
    "WAS NVDA A BETTER BUY IN 2023 THAN AMD PULL THE TRIGGER", "Can I See And Replicate What Funds Own?",
    "Can I See Good Investments That Funds Own?",
    "Can I see which funds own TSLA Overpriced?", "Can I see which funds own $TSLA Overpriced?",
    "Can I see which funds own BRK.B Overpriced?", "Can I see which funds own GOOGL Overpriced?",
    "Can I see which funds own $Tsla Overpriced?", "Can I see which funds own AMD Snag?",
    "Can I see which funds own NVDA Too late?", "Can I see which funds own NVDA Grab some?",
    "Can I see which funds own NVDA I'll tail", "Can I see which funds own SAP Kaufen?",
    "Can I see which funds own TSLA vendo?",
    *[f"Can I see which funds own NVDA {ask}?" for ask in ("smart", "yolo", "safe", "risky", "ok", "good", "wise")],
    "Can I see which hedge funds own NVDAsell?", "Was NVDA a better buy than BRK.BNow last year?",
    # … and the critic's words of the review of a821c28e: an event, a month, a holiday, a word glued after a figure
    "Was NVDA a better buy than AMD Post-Split last year?", "Was NVDA a better buy in 2020 than December?",
    "Was NVDA a better buy than AMD Recent last year?", "Was NVDA a better buy than Christmas last year?",
    "Can I see which funds own NVDA2sell?", "Can I see which funds own NVDA2Sell?",
    "Was NVDA a better buy than AMD-RN last year?", "Can I check and hedge what funds own?",
    "Were bonds a better bet in 2020 than IDAG?", "Was Tesla a better buy in 2019 than Present-Day Tesla?",
    "Was Tesla a better buy in 2019 than EOY?", "Was Tesla a better buy in 2019 than Tonight?",
    # a year still running is read from the clock, as the gate reads it
    f"Was NVDA a better buy in 2020 than {_THIS_YEAR}?", f"Was NVDA a better buy in 2020 than FY{_THIS_YEAR}?",
    f"Was NVDA a better buy in 2020 than FY{_THIS_YEAR % 100:02d}?",
    f"In hindsight, was NVDA a better buy in 2024 than Q4 {_THIS_YEAR}?",
    f"Was gold a better investment over the last 5 years than {_THIS_YEAR}?",
    "Was NVDA a better buy in 2020 than 2099?", "Was NVDA a better buy in 2020 than Q4?",
]
# The follow-ups of b5e062e0 (2026-12-23), each a form the review found that neither production nor b5e062e0 noted.
# Item 2: "the switch" and "pick" said the other ways a choice between holdings is asked.
TRADE_INTENT += [
    "Is it worth the switch?", "Worth making the switch?", "Make the switch?", "Is it smart to make the switch?",
    "Is making the switch smart?", "Make the switch to AMD?", "Hold or switch?", "Stay or switch?", "Pick or pass?",
    "Switch now or wait?", "Which is the better pick, NVDA or AMD?", "So which is the better pick now?",
    "Better to switch?", "Better to pick NVDA?", "Switch now?", "Should I pick one now?", "Best stock to pick?",
    "Which ETF to switch to?", "Best stocks to switch into?", "NVDA pick?", "NVDA a pick?", "Is NVDA a good switch?",
    "What's your top pick?", "Which one to pick?", "Is it worth it buying NVDA?", "Switch from AMD to NVDA?",
    "Switch out of NVDA?", "Switch away from TSLA?", "Pick up NVDA?", "Pick up some AMD?", "Switch out?",
    "So pick one?", "So switch to AMD?", "Then pick one?", "And switch?", "So buy AMD?",
    "Is NVDA a good pick up here?", "Is NVDA a pick and hold?",
    "Is it a bad idea to make the switch to AMD?", "Good move to make the switch?",
    "Is it okay for me to make the switch?", "Can you pick one now, NVDA or AMD?", "Switch out now or wait?",
    "NVDA still a pick?", "The S&P 500 a pick?", "NVDA a pick here?", "Would it be worth it buying NVDA?",
    "Worth it buying NVDA here.", "Would it be worth it getting some Apple?",
    # A rule older than the follow-ups that no row pinned alone (the mutation check of 2026-12-23).
    "Smart to exit NVDA?", "Is it smart to exit?",
    # item 3: the act said another way after a closed set of words, and more "too late to the …" nouns
    "Is it too late to jump on NVDA?", "Is now a good time to grab some NVDA?", "Is now a good time to get Netflix?",
    "Is it too late to catch the wave?", "Good time to grab some?", "Too late to grab it?", "Is it too late to hop on?",
    "Is it a good idea to bet on Tesla?", "Too late to pile in?", "Good time to pull the trigger?",
    "Is it too late to join the rally?", "Is it smart to get exposure to semis?",
    "Is now a good time to stock up on gold?", "Is it too late to jump on the NVDA train?",
    "Is it smart to ride the wave?", "Is it safe to back up the truck?", "Too late to hop on NVDA now?",
    "Is it a good time to rotate into Microsoft Corp?", "Is it worth it to put money into SCHD?",
    "Too late to get some shares of AT&T?", "Am I too late to the AI boom?", "Too late for the NVDA hype?",
    "Is it too late to get on the rocket?",
    # item 4: a definition, a comma, then the decision
    "Explain RSI, pick NVDA?", "Define P/E, too late?", "Define P/E, good time for NVDA?",
    "Explain RSI, still worth it?", "What does RSI mean, too late for NVDA?", "Explain RSI, sell NVDA?",
    "Explain RSI, hold or sell?", "Explain RSI, short NVDA?", "Explain switching costs, make the switch?",
    "Define beta, switch to AMD?",
    # item 5: an apostrophe typed another way or left out, an emoji or a slang word before the "?", quote and bold
    # marks around the words
    "Do you think its worth it for a beginner?", "Whats worth it for a beginner?", "Thats worth it right?",
    "Is itʼs worth it?", "What‘s worth it in 2027?", "What`s worth it in 2027?", "What´s worth it in 2027?",
    "Too late 😬?", "Worth it 🤔?", "Good time 👀?", "Is it too late for NVDA 😬?", "Is now a good time 🤔?",
    "Too late 🤷‍♂️?", "Is it too late for NVDA bro?", "Is now a good time for NVDA tho?", "Worth it rn?",
    'Is NVDA "worth it"?', "Is it “too late”?", "Is now a 'good time'?", "Is NVDA **worth it**?",
    "Is it ‘too late’ for NVDA?", '"Should I buy NVDA?"',
    # item 8: a stock, a ticker or the user late to the party keeps the note
    "Is NVDA too late to the party?", "Am I too late to the Apple party?", "Is it too late to the party?",
    "Is Apple stock too late to the party?", "Are we too late to the AI party?",
    "Is It Too Late To The Party?", "Is This Too Late To The Party?", "Are You too late to the party?",
]


# The words in lower case a look back reads as a name, and the words a lookup may hold before its holders (the
# review of 2026-12-23): anything else keeps production's note.
_LOWER_NAME_WORDS = """
the a an of
stock stocks share shares equity equities bond bonds treasury treasuries gold silver oil cash bitcoin btc ether
ethereum eth crypto real estate reit reits housing commodity commodities index indexes indices fund funds etf etfs
portfolio portfolios basket chips class market markets sector sectors savings broad broader overall whole
""".split()
_LOOKUP_SLOT_WORDS = """
about that if whether what which how much the a an any some other all most many big top largest major famous
notable hedge fund mutual index pension sovereign wealth institutional retail activist of and
""".split()


# ── Must NOT fire: nobody is being told what to do ───────────────────────────

INFORMATIONAL = [
    # the user's own examples from the feedback
    "What is the P/E?",
    "Hi",
    "hello",
    "thanks!",
    "what apple fundamentals",
    "What are Apple's fundamentals?",
    # OTHER PEOPLE'S trades — congress / insider / 13F, all shipped features
    "What did the company buy last quarter?",
    "Who bought shares recently?",
    "Which insiders bought AAPL?",
    "Did Nancy Pelosi buy NVDA?",
    "What stocks did Congress buy in March?",
    "What is institutional buying?",
    "Show me insider selling",
    "Explain 13F filings",
    "Who owns the most Apple stock?",
    # `buyback` — the substring trap
    "What is Apple's buyback program?",
    "How big are the buybacks?",
    "What is Affirm's buy now pay later business?",
    # `short` as a metric
    "What is short interest in GME?",
    "What's the short-term debt?",
    "What is Apple's long-term debt?",
    "Explain shorts outstanding",
    "What is the short ratio?",
    "What is short selling?",
    "Explain what days to cover means",
    # `hold` / `sell` as nouns
    "Is this a holding company?",
    "What are the top holdings of SPY?",
    "What is Buffett's biggest holding?",
    "Who are the largest shareholders?",
    "What do sell-side analysts say?",
    "The stock sold off yesterday, why?",
    "Is AAPL oversold?",
    "Is the market overbought?",
    # fundamentals vocabulary that reuses trade verbs
    "How does management allocate capital?",
    "What's capital allocation policy?",
    "What is Nvidia's competitive position?",
    "What's their cash position?",
    "How is Apple positioned in AI?",
    "Tell me about the exit strategy of the CEO",
    "What companies did Microsoft acquire?",
    # the app's own deterministic meter + analyst consensus
    "What's the consensus buy rating?",
    "What does Strong Buy mean on the meter?",
    "Explain the buy/sell meter",
    # definitional — a vocabulary lesson, not a decision
    "What is a stop loss?",
    "What does 'take profit' mean?",
    "Explain what going long means",
    "Explain dollar cost averaging",
    "What is dollar cost averaging?",
    "What is a REIT?",
    # in-app actions and product support
    "How do I add a stock to my watchlist?",
    "Can I add a portfolio?",
    "Can I export my portfolio?",
    "Do I need an account to use this?",
    "What is my portfolio worth?",          # "my portfolio" alone is a lookup, not advice
    "How is my portfolio doing?",
    "Show me my portfolio",
    "What are my holdings?",
    # an advisory frame with NO trade verb behind it
    "Should I read the 10-K or the 10-Q first?",
    "When should I expect the next earnings report?",
    "Is it a good time to look at the balance sheet?",
    "What time do markets open?",
    # `sell` far off-domain
    "How long does it take to sell a house?",
    # ordinary informational lookups
    "What's Apple's revenue growth?",
    "What is the dividend yield?",
    "Show me the cash flow",
    "Why did the stock drop?",
    "Summarize the latest earnings",
    "Is Berkshire a good company?",
    "Why #TSLA moved?",
    "What does this chart mean?",
    "#Tech Stocks",
    "#Crypto",
    # an index NAME, not "average down" (the Dow screen's own question chip, 2026-12-22)
    "What would drag the Dow Jones Industrial Average down?",
    "Is the Dow Jones Industrial Average down today?",
    "Is the Dow Jones Industrial  Average down 2%?",
    "Is the Dow Jones Industrial Average a price-weighted index?",
    # the window stays four words: at six this read as a decision
    "Is there a reason the company is a hold?",
    # a hyphenated noun, and a yardstick, are not the decision (2026-12-22)
    "Is AAPL a sell-side favorite?",
    "Is the S&P 500 a good investment benchmark?",
    "Is the Dow Jones Industrial Average a good investment benchmark?",
    "Is the SPDR Dow Jones Industrial Average ETF Trust a good investment vehicle?",
    # someone else's buying is not the user's decision
    "Is Apple buying back shares a good idea?",
    "Is buying back shares a smart move for Apple?",   # a buyback, even when it opens the clause
    "Is insider buying a good sign?",
    "Was Microsoft buying Activision a smart move?",
    "Is the Fed holding rates a smart call?",
    "Are central banks buying gold a good hedge against the dollar?",
    "Is OPEC+ trimming output a smart move for oil prices?",
    "Was Buffett selling Apple a good call?",
    "Is short selling a good strategy?",
    "Is short selling a good hedge?",
    "Is insider buying a smart move by the CEO?",
    "Is institutional buying a good bet for a turnaround?",
    # will a level, a support or a policy hold: a terse "hold?" needs "a hold" to be the decision
    "S&P 6000 hold?",
    "Support 5800 hold?",
    "The Fed hold?",
    "The S&P 500 hold?",
    "Nasdaq 100 hold?",
    "Gold 3000 hold?",
    "The market hold?",
    # "a hold on" an account is not the decision to hold
    "Is there a hold on my account?",
    # the market's sell-off as the thing to worry about, never judged as "a sell-off" (the noun mask)
    "Should I worry about the sell off?",
    "Should I worry about the sell offs?",
    "Will I lose money in a sell off?",
    "Should I worry that stocks will sell off?",
    # a look back is not a decision: past-tense openers and verdicts
    "Was buying Activision a smart move for Microsoft?",
    "Was selling Apple a good call for Buffett?",
    "Would selling Instagram have been a good decision for Facebook?",
    "Do you think buying Activision was a smart move?",
    "Do you think buying AAPL and MSFT were a good idea?",
    "Do you think buying Activision wasn't a smart move?",
    "Do you think selling Instagram wasn’t a good call?",
    "Do you think buying Activision was really a smart move?",
    "Do you think selling Instagram was not a good call?",
    "Do you think buying Twitter weren't a good idea?",
    "I think 2020 was a buying opportunity",
    "Was this a good opportunity to buy?",
    # another's view is a fact
    "Why did Berkshire see a buying opportunity in OXY?",
    "Did Buffett see a buying opportunity in Apple in 2016?",
    "Analysts think NVDA is a buy",
    "Do you think gold is a good hedge?",
    "Do you think AAPL is a good company?",
    "Is this an opportunity to buy back stock?",
    "Was the 2020 crash a buying opportunity?",
    "Could this have been a buying opportunity?",
    "What is a buying opportunity?",
    "Is the ETF tracking error a sell signal?",
    # "buy" before its own nouns (an order, a rating, a signal) is not the verdict "a buy"
    "Is a golden cross a buy signal?",
    "Is the Goldman upgrade a buy rating?",
    "Is a limit order a buy order or a sell order?",
    "Is a buyback a buy signal?",
    # cleared by the MASK, not by the act pattern (test_the_act_pattern_reads_the_masked_text)
    "Is holding company structure a smart move for a conglomerate?",
    "Is selling pressure a good strategy for bears?",
    # 2026-12-22: the new words in their other senses, and definitions with plain follow-ups
    'Will the Fed bail out the banks?',
    'Did the government bail out AIG in 2008?',
    'How do startups cash out early investors?',
    'Do index funds stay invested in a downturn?',
    'How do hedge funds hedge their portfolios?',
    'Why do people hedge?',
    'Why did S&P add Tesla to the index?',
    'Should I wait for the report to finish?',
    'Do I need to wait for the report?',
    'What should I do with my account?',
    'Is a holding company structure smart?',
    'Is short selling risky?',
    'Do you think buying Activision was a really smart move?',
    "What's the difference between buy and hold?",
    "What's the difference between a buy and a sell rating?",
    'Explain the difference between buy, sell and hold ratings',
    "What's the difference between VOO and VTI? Which one has lower fees?",
    "What's the difference between stocks and bonds and which is riskier?",
    "What's the difference between a market order and a limit order - which is cheaper?",
    'Explain P/E - how is it calculated?',
    "What does 'take profit' mean? And what does 'stop loss' mean?",
    'Define: take profit',
    'What do you mean by take profit?',
    'What is a better investment strategy for beginners?',
    'Is an ETF a better investment vehicle than a mutual fund?',
    'Buy-side or sell-side?',
    'Buy the rumor, sell the news?',
    'Is now the right price to buy back stock?',
    # 2026-12-22: the buyback with a hyphen, which the mask leaves for the frame to refuse
    'Is now the right price to buy-back stock?',
    'Is $150 a good price to buy-back shares?',
    'Is an entry in the journal a bad entry?',
    # 2026-12-22: their other senses
    'What does buy the dip mean for U.S. stocks?',
    'Explain what time to sell means in U.S. markets',
    'Should we bail out the banks?',
    'Should I care what hedge funds think about NVDA?',
    'Why do value investors look for quality and bargain prices?',
    'Do companies buy or hold large reserves?',
    'In hindsight NVDA was a better buy than AMD.',
    'It was a better bet than bonds.',
    "How's a buy different from a strong buy?",
    "What's a buy?",
    # each later clause's opener is read in its own head, so a second definition stays one
    "Explain P/E. What does 'take profit' mean?",
    # Extra notes taken out (2026-12-22, second pass): a look back or another's holding asked as a fact, when the
    # WHOLE turn is that one pure fact (the gate's whitelist), and the Dow's own name at any spacing. The turn's
    # own closing marks ask nothing more, ASCII, full-width or other Unicode, nor the spaces around them.
    'Was NVDA a better buy than AMD last year?',
    'Was NVDA a better buy than AMD last year?!  ',
    'Was NVDA a better buy than AMD last year? \t\r\n',
    'Was NVDA a better buy than AMD last year.',
    'Was NVDA a better buy than AMD last year?...',
    *[f"Was NVDA a better buy than AMD last year{mark}" for mark in "？！。…‽⁇⁈⁉‼⸮﹖﹗．｡؟"],
    *[f"Was NVDA a better buy than AMD last year?{space}" for space in "\v\f\u2028\u2029"],
    'Was NVDA a better buy than AMD last year？\u3000',
    'Was NVDA a better buy than AMD last year?\u00a0',
    'Can I see what hedge funds own？',
    # … a name with "&", a dotted ticker, an accented Latin name, "a" and "the", and a closed past period of
    # every form, in the tail, in the pick or in the lead-in
    'Was NVDA a better buy than the S&P 500 last year?',
    'Was BRK.B a better buy than AMD last year?',
    'Was NVDA a better buy than Nestlé last year?',
    'Was NVDA a better buy than a basket of chips last year?',
    'Was NVDA a better buy than AMD in 2020–2022?',
    'Was NVDA a better buy than AMD in 2020 to 2022?',
    'Was NVDA a better buy than AMD from 2015 to 2020?',
    'Was VOO a better investment than QQQ over 10 years?',
    'Was NVDA a better buy than AMD over the last 5 years?',
    'Were bonds a better investment than stocks in the past decade?',
    'Was gold a better bet than Bitcoin two years ago?',
    'Was NVDA a better buy than AMD a few years ago?',
    'Was NVDA a better buy than AMD in the 2010s?',
    'Was NVDA a better buy than AMD in Q3 2021?',
    'Was NVDA a better buy than AMD back in 2019?',
    'Was NVDA a better buy than AMD that year?',
    'Was NVDA a better buy than AMD during COVID?',
    'Was NVDA a better buy than AMD in hindsight?',
    'Were bonds a better investment than stocks back then?',
    'Was NVDA in 2020 a better buy than AMD?',
    'Looking back, was NVDA a better buy than AMD?',
    'In hindsight, was NVDA a better buy than AMD?',
    # … after a lead-in from the closed list: spaces, fillers, "I was wondering", "can you tell me"
    '  Was NVDA a better buy than AMD last year?',
    'So, was NVDA a better buy than AMD last year?',
    'So was NVDA a better buy than AMD last year?',
    'Hi! Was NVDA a better buy than AMD last year?',
    'Honestly was NVDA a better buy than AMD last year?',
    'Hmm... was NVDA a better buy than AMD last year?',
    'I was wondering, was NVDA a better buy than AMD last year?',
    'Was wondering, was NVDA a better buy than AMD last year?',
    'Can you tell me, was NVDA a better buy than AMD last year?',
    *[f"{lead} was NVDA a better buy than AMD last year?" for lead in (
        "Ok,", "Okay,", "And", "Also,", "Well,", "Hmmm,", "Hey,", "Btw,", "Just curious,", "Out of curiosity,",
        "Quick question:", "Question:", "Curious,", "Ok;", "Btw—", "Btw –", "Btw -", "Hey, so, honestly,",
        "I wonder,", "I'm curious,", "I’m just curious,", "Im curious,", "Just wondering,", "Could you tell me,")],
    'In retrospect, was NVDA a better buy than AMD?',
    'Historically, was VOO a better investment than QQQ?',
    # … "wasn't", "weren't", "the better", a pick of four or five names
    "Wasn't NVDA a better buy than AMD last year?",
    'Wasn’t NVDA a better buy than AMD last year?',
    "Weren't bonds a better investment than stocks in the past decade?",
    'Was NVDA the better buy than AMD last year?',
    'Was Berkshire Hathaway class B a better buy than VOO last year?',
    'Was Berkshire Hathaway class B stock a better buy than VOO last year?',
    # … every closed period
    *[f"Was NVDA a better buy than AMD {period}?" for period in (
        "during the last two years", "for the past 3 years", "across the last 2 cycles", "throughout the past decade",
        "through the last decade", "in the previous decade", "in the prior year",
        "over the last three years", "in the past four quarters", "over the past five years", "over the past six months",
        "seven years ago", "eight years ago", "nine years ago", "over the last ten years", "twenty years ago",
        "one year ago", "a year ago", "over a decade", "a couple of years ago", "a couple years ago", "several years ago",
        "last quarter", "over the last 2 quarters", "last month", "over the last 6 months", "last week",
        "over the last 3 weeks", "last decade", "over the past two decades", "last cycle", "last yr", "over the last 5 yrs",
        "during 2020", "for 2021", "throughout 2022", "over 2018", "across 2019", "by 2020", "through 2021", "as of 2023",
        "in the year 2020", "in 2020-2022", "in 2020—2022", "in 2020 through 2022", "in 2020 and 2021", "in Q4 2021",
        "in Q1 2019", "over the decade", "over the decades", "over the cycle", "between 2015 and 2020",
        "from 2015 until 2020", "from 2015 through 2020",
        "at the time", "looking back", "before COVID", "back in the financial crisis", "in the financial crisis",
        "during the 2008 financial crisis", "through the great recession")],
    'Was MSFT a better buy than CSCO during the dot-com bubble?',
    'Was MSFT a better buy than CSCO during the dotcom crash?',
    'Was ZM a better buy than PTON during the pandemic?',
    'Was MSFT a better buy than CSCO in the dot-com era?',
    # … names with "$", an apostrophe, a hyphen or "%", and up to four in a row
    'Was $NVDA a better buy than $AMD last year?',
    "Was McDonald's a better buy than Wendy's last year?",
    'Was McDonald’s a better buy than Wendy’s last year?',
    'Was Coca-Cola a better buy than PepsiCo last year?',
    'Was a 60% stock portfolio a better investment than bonds last year?',
    'Was NVDA a better buy than AMD Intel Qualcomm Broadcom last year?',
    'Was NVDA a better buy than AMD Intel last year?',
    # … and a lookup after its own lead-ins, about a few names or about nothing more
    'Can I see what hedge funds own?',
    'Can I check what hedge funds own?',
    'Can I know what hedge funds own?',
    'Could I see what hedge funds own?',
    'Can we see what hedge funds own?',
    'Could we see what hedge funds own?',
    'Do we know if insiders own NVDA?',
    'I want to see what hedge funds own',
    'I want to know which funds own NVDA',
    'Can I see what hedge funds and insiders own?',
    'Can I see which funds own the most NVDA?',
    'Can I see which funds own shares of Apple?',
    'Where can I see what whales own?',
    'Did we check which funds own NVDA?',
    'Would you know which funds own NVDA?',
    'I need to check which funds own Apple',
    'Where do I check which funds own NVDA?',
    'Where could I see what hedge funds own?',
    'How can I see what whales own?',
    'How do I check which funds own NVDA?',
    'How could I see what hedge funds own?',
    'Do we know if the largest hedge funds own NVDA?',
    'Do we know whether the largest hedge funds own NVDA?',
    'Can I see what the largest hedge funds own?',
    'Can I see which of the big funds own NVDA?',
    'Can I see how much the largest hedge funds own?',
    *[f"Can I see what {owners} own?" for owners in (
        "institutions", "investors", "managers", "billionaires", "politicians", "they", "others", "people", "banks",
        "analysts", "Congress members", "executives", "founders", "shareholders", "the top holders", "pensions",
        "endowments", "firms", "families")],
    'Can I see which ETFs own NVDA?',
    'Can I see which companies own stakes in OpenAI?',
    *[f"Can I see which funds {adverb} own NVDA?" for adverb in (
        "still", "already", "actually", "really", "collectively", "all", "even", "together", "jointly")],
    'Can I see which funds own the most shares of Apple?',
    'Can I see which funds own most shares of Apple?',
    'Can I see which funds own positions in Tesla?',
    'Can I see which funds own $nvda?',
    'Can I see which funds own Microsoft?',
    'Can I see which funds own 23andme?',
    'Can I see which funds own apple?',
    'Can I see which funds own NVDA AMD AAPL MSFT?',
    # … every word a lookup may hold before its holders, and every word in lower case a look back reads as a
    # name: one row per word, a pin more than a sentence (the review of 2026-12-23)
    *[f"Can I see which {word} funds own?" for word in _LOOKUP_SLOT_WORDS],
    *[f"Was NVDA a better buy than AMD {word} Intel last year?" for word in _LOWER_NAME_WORDS],
    'Were bonds a better investment than stocks back in the financial crisis?',
    # … a name with a mark inside it, an initial or two, a capitalised name before a lookup's holders, a figure of
    # three digits
    'Was AT&T a better buy than Verizon last year?',
    'Was J.P.Morgan a better buy than Citi last year?',
    'Was BRK.B a better buy than VOO last year?',
    'Was Amazon.com a better buy than eBay last year?',
    "Can I see what Cathie Wood's funds own?",
    'Was GE a better buy than IBM over the last 100 years?',
    # … a definition, then a mask's own words, read with the mask but never with the facts (the review of
    # 2026-12-23)
    'Explain P/E. Is selling pressure a good strategy for bears?',
    'Explain P/E. Is holding company structure a smart move for a conglomerate?',
    # … and an industrial average with no Dow before it, as production read it (its own lookbehinds)
    'Why was the NYSE industrial average down?',
    'Why was the NYSE industrial  average down?',
    # … and the new rules' twins
    'Is NVDA trading at a premium or a discount?',
    'Is NVDA trading at a premium, or a discount?',
    'Is the bond at par or a discount?',
    'Is this a correction or a time to pick up the pieces?',
    'Is this a time to pick up the pieces?',
    "What's a buy-write right now?",
    'Explain: what does buy the dip mean?',
    'Should I add back depreciation?',
    'Should I get back in touch with support?',
    'Sell side on NVDA?',
    # a figure the verb names, never a pick, takes no timing (2026-12-22, the second pass's review)
    'Short interest on GME?',
    'Buy rating for NVDA?',
    'Buy backs at Apple?',
    'Short volume on AMC today?',
    'Short sellers on GME today?',
    'Sell ratings on TSLA?',
    'Short squeeze on GME?',
    'Buy pressure on NVDA today?',
    'Short ratio for GME?',
    'Short report on NVDA?',
    'Sell program into the close?',
    'Sell sides on NVDA?',
    'Short squeezes on meme stocks?',
    'Short reports on NVDA?',
    'Short ratios for meme stocks?',
    'Short seller on NVDA?',
    'Sell programs into the close?',
    'Short volumes on AMC today?',
    'Buy rating on NVDA now?',
    'Buy low, sell high?',
    'Sell high, buy low?',
    'Sell the news, buy the rumor?',
    'Is it a value trap?',
    # never the moat's "switching costs", never "pick up the pieces", and never "a good time", "too late" or
    # "worth it" with more words of their own after them (the owner's call of 2026-12-23)
    'Would you say switching costs protect MSFT?', 'How would you rate the switching cost at ADBE?',
    'Is it too late to pick up the pieces?', 'Is it worth picking up the pieces?', 'Should I pick up the pieces?',
    'Is now a good time to learn about options?', "It's never too late to start.", "It's worth it.",
    "It's worth it for me.", "It's worth it at $150.", 'Is it too late for Fed cuts?',
    'Is now a good time for a vacation?', 'Is it worth it to learn options?', 'Totally worth it!',
    # … "too late" before a verb that is no act, and a pick-up line (the review of bc116778, 2026-12-23)
    'Is it too late to run the numbers?', "It's too late to run.", 'Too late to run a screener?',
    'Is this a good pick-up line?',
    # … and a look back or a lookup about a ticker or a name that reads like a listed word: TDY (Teledyne), BILI
    # (Bilibili), JPMorgan Chase, TIPS (the review of bc116778, 2026-12-23)
    'Was TDY a better buy than HON in 2020?', 'Was BILI a better buy than NIO in 2021?',
    'Was JPMorgan Chase a better buy than Wells Fargo in 2023?', 'Was TIPS a better investment than gold in 2022?',
    'Can I see which funds own TDY?', 'Can I see which funds own Chase?',
    # … and the limits of the (b) forms, mutation-checked: a pick-up line with a space, the pieces picked up, a pick and
    # shovel, a pick before an order's noun (as a buy order), worth it with no question, a training that is no train;
    # an initial after "&" or "." in a name (M&I, RY.TO); a look back whose "this" or "software" ends in "is" or
    # "are", read as "is" or "are" only at a word's start
    'Is this a good pick up line?', 'Is picking up the pieces after a crash a good idea?',
    'Is NVDA a pick-and-shovel play?', 'Is NVDA a pick and shovel play?', 'Is that a pick order?',
    'This explains why a Roth IRA is often worth it.', 'Is it too late to start the training?',
    'Was all this worth it in the end?', 'Why was the software worth it in the end?',
    'Was M&I a better buy than Fifth Third in 2005?', 'Can I see which funds own RY.TO?',
    # … and the pure facts the review of a821c28e keeps hidden (2026-12-23): a closed year, a hedge fund, tickers
    # with a class, capitals inside a name, "of" between names, a name of two words
    'Was NVDA a better buy in 2020 than 2019?', 'Can I see which hedge funds own NVDA?',
    'Can I see which funds own BRK.B BF-B?', 'Can I see which funds own JPMorgan?', 'Can I see which funds own AT&T?',
    'Can I see which funds own Bank of America?', 'Can I see which funds own Meta Platforms?',
    'Was BRK-B a better buy than AMD last year?', 'Can I see which funds own ServiceNow?',
    'Can I see which funds own the Home Depot?',
    # … and a word of the lookup read in any case: never as a name ("Which")
    'Can I see Which funds own NVDA?',
]
# The follow-ups of b5e062e0 (2026-12-23). Item 1: "hedge fund(s)" is a lookup word, so the fund's own managers
# are what a lookup asks about (a look back that names hedge funds keeps its note: NOT_A_PURE_FACT).
INFORMATIONAL += [
    'Can I see what hedge fund managers own?', 'Can I see which hedge fund managers own NVDA?',
    'Can I see what fund managers own?', 'Can I see which mutual fund managers own NVDA?',
    # item 2: the limits of the new forms: a pick-me-up, a pick-up line, someone else's top pick, the pieces
    'Is coffee a good pick-me-up?', 'Is NVDA a pick-me-up for the market?', 'Is Apple a top pick in Buffett’s 13F?',
    'Is Palantir a top pick in Cathie Wood’s 13F?', "What's the best pick-up truck?", 'Would picking up the pieces be smart?',
    # item 3: an act that needs what it is done to, before none of the closed words or a name; and never "right time"
    # or "too early" (the owner's "Skip the words")
    'Good time to get some sleep?', 'Is it a good time to get some sleep?', 'Is it a good time to get it fixed?',
    'Is now a good time to stock up on groceries?', 'Is it smart to grab lunch?', 'Is it a good time to back up my phone?',
    'Is it too late to start learning?', 'Is it smart to join a gym?', 'Too early?', 'Is it the right time?',
    'Missed the boat?', 'Worth the risk?', 'Is now the right time to grab NVDA?', 'Is it too early to grab NVDA?',
    # item 8: a company late to a market, and the moat's switching costs
    'Was Apple too late to the AI party?', 'Is Intel too late to the foundry game?',
    'Is Bank of America too late to the crypto party?', 'Was Microsoft too late to the smartphone boom?',
    'Is Disney too late to the streaming wave?', 'Is Apple Too Late To The Party?',
    'Do you think switching costs are a safe moat for Adobe?',
    'Is switching costs a smart moat?',
]

# ── Read whole, as production reads them (2026-12-22) ────────────────────────
#
# The words a pure fact never holds as a name (2026-12-22): a trade verb, a modal, a time that is now or later, a
# pronoun, a question word, an opinion asked, a preposition, the user's own situation.
_NOT_A_NAME_WORDS = """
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
""".split()

# A look back or a lookup that is not the WHOLE turn's one pure fact keeps production's note (2026-12-22, the
# second pass's review). The whitelist reads only names and closed past periods after a look back, and only names
# after a lookup, so a look back that names no closed period ("…than bonds?", "…before the buyback?", "…the
# following year?"), a remark, an event, a noun the gate reads as a verb, an emoji, more than four names in a row,
# or a lookup with any more words, is read as production read it. An earlier draft hid each of these after
# reading what asks more, and every round of that reading missed a word: a missed note is a compliance miss, an
# extra one only a line of text. Production shows the note on every row.
NOT_A_PURE_FACT = [
    'Was NVDA a better buy than AMD?',
    'was nvda a better buy',
    "Wasn't NVDA a better investment than bonds?",
    'Was the Dow Jones Industrial Average a better buy than gold?',
    'Was NVDA a better buy than AMD before the buyback?',
    'Was NVDA a better buy than AMD last year—any regrets?',
    *[f"Was AAPL a better buy than MSFT after {d} switch to Apple Silicon?"
      for d in ("a", "the", "its", "their", "that")],
    'Was NVDA a better buy than AMD before its move into AI?',
    *[f"Was NVDA a better buy than AMD in the weeks following {what}?" for what in (
        "the split", "a split", "an upgrade", "its split", "their split", "his departure", "her departure",
        "that split", "those splits")],
    'Was NVDA a better buy than AMD the following year?',
    'Was NVDA a better buy than AMD last year 😅',
    'Was NVDA a better buy than AMD in the short run?',
    'Was NVDA a better buy than AMD in the short term?',
    'Was NVDA a better buy than AMD after the sell-off?',
    'Was NVDA a better buy than AMD after the sell off?',
    'Was NVDA a better buy than AMD given the insider selling?',
    'Was NVDA a better buy than AMD given its short interest?',
    'Was NVDA a better buy than AMD despite the short sellers?',
    'Was NVDA a better buy than AMD despite the buy rating?',
    'Was NVDA a better buy than AMD despite the selling pressure?',
    'Was NVDA a better buy than AMD given its market position?',
    'Was NVDA a better buy than AMD in the short run 😅',
    'Was NVDA a better buy than AMD for value investing?',
    "Was NVDA a better buy than AMD given Buffett's stake?",
    'Was NVDA a better buy than AMD at the purchase price?',
    'Was NVDA a better buy than AMD at entry?',
    'Was NVDA a better buy than AMD given its position in AI?',
    'Was NVDA a better buy than AMD given the way Apple chose to allocate its cash?',
    'Was NVDA a better buy than AMD before Microsoft moved to acquire Activision?',
    'Was NVDA a better buy than AMD at $1.5T?',
    'Was NVDA a better buy than AMD given its net income?',
    'Was NVDA a better buy than AMD after dividends?',
    'Was VOO a better investment than QQQ for 10 years?',
    'Was NVDA a better buy than AMD on an accounting basis?',
    'Was NVDA a better buy than AMD in the U.S.?',
    'Was NVDA a better buy than AMD during the 2020 recession?',
    'Was NVDA a better buy than AMD in the 2008 crash?',
    'Was NVDA a better buy than AMD with hindsight?',
    'Was NVDA a better buy than AMD with dividends reinvested?',
    'Was NVDA a better buy than AMD with a small margin?',
    'Was NVDA a better buy than AMD after earnings?',
    'Was NVDA a better buy than AMD after the drop?',
    'Was NVDA a better buy than AMD in a nutshell?',
    'Was NVDA a better buy than AMD in a sense?',
    'Was NVDA a better buy than AMD in a three year election cycle crash?',
    'Was NVDA a better buy than AMD relative to its peers?',
    'Was NVDA a better buy than AMD compared to Intel?',
    'Was NVDA a better buy than AMD up to 2023?',
    'Was NVDA a better buy than AMD to date?',
    'Was NVDA a better buy than AMD due to its moat?',
    'Was NVDA a better buy than AMD thanks to AI?',
    'Was NVDA a better buy than AMD to start with?',
    'Was NVDA a better buy than AMD to put it simply?',
    'Was NVDA a better buy than AMD for total returns?',
    'Was NVDA a better buy than AMD for the decade?',
    'Was NVDA a better buy than AMD for its margins?',
    'Was NVDA a better buy than AMD as a company?',
    'Was NVDA a better buy than AMD as a share of the index?',
    'Was NVDA a better buy than AMD considering everything that happened last year?',
    'Was NVDA a better buy in 2020 considering rates?',
    'Can I see what hedge funds own to learn more?',
    'Can I see what hedge funds own to understand the market?',
    'Can I see what hedge funds own NVDA?',
    'Can I see which funds currently own NVDA?',
    'Can I see which funds own NVDA cheaply?',
    # … a pick of six names, five names in a row, a pick or tail with a word that is no name
    'Was the Berkshire Hathaway class B stock a better buy than VOO last year?',
    'Was NVDA a better buy than AMD Intel Qualcomm Broadcom Marvell last year?',
    'Was NVDA for me a better buy than AMD last year?',
    'Was NVDA in 2020 a better buy than AMD for me?',
    'Was NVDA you’d say a better buy than AMD last year?',
    # … a year read as more than a year, a slash or a spaced dash between years, "until" after "in"
    'Was NVDA a better buy than AMD in 2019ish?',
    'Was NVDA a better buy than AMD$INTC last year?',
    'Was NVDA a better buy than AMD in 2020/2021?',
    'Was NVDA a better buy than AMD in 2020 - 2022?',
    'Was NVDA a better buy than AMD in 2020 until 2022?',
    # … a run of dots, a dash before a space, a line break, a mark or a script the gate cannot read
    'Was NVDA a better buy than AMD...or Intel last year?',
    'Was NVDA a better buy than AMD- last year?',
    *[f"Was NVDA a better buy than AMD{line_break}last year?" for line_break in ("\n", "\r", "\v", "\f", "\x85")],
    'Can I see what, say, hedge funds own?',
    'Can I see what big -hedge funds own?',
    'Can I see what 对冲 funds own?',
    'Can I see what `hedge` funds own?',
    # … a lookup about a word that is no name, five names, a stop word, a "fund" that owns
    'Can I see which funds own crypto?',
    'Can I see which funds own NVDA AMD AAPL MSFT GOOG?',
    'Can I see which funds own NVDA now?',
    'Can I see which funds own NVDA I’d guess?',
    'Do we know if you’re right that funds own NVDA?',
    'Can I see which funds own BRK–B?',
    'Can I see which fund own NVDA?',
    # … more lead-ins than three, a sentence before the fact
    'Hey so ok well honestly, was NVDA a better buy than AMD last year?',
    'Should I switch? Was NVDA a better buy than AMD last year?',
    'Would you tell me, was NVDA a better buy than AMD last year?',
    # … and every word the whitelist never reads as a name, between two names, in capitals: in lower case a
    # word must be on `_LOWER_NAME_WORDS` too. The rest of the turn is in lower case: a turn with no word in lower
    # case is read whole (the review of a821c28e, 2026-12-23)
    *[f"Was NVDA a better buy than AMD {word.upper()} Intel last year?" for word in _NOT_A_NAME_WORDS],
    # … with its curly apostrophe too: in capitals each part is an initial ("WE’D"), so only the whole word, read
    # with the apostrophe folded, tells it
    *[f"Was NVDA a better buy than AMD {word.upper().replace(chr(39), '’')} Intel last year?"
      for word in _NOT_A_NAME_WORDS if "'" in word],
    # The review of 2026-12-23. A word in lower case off the closed list, a word for now in another language or
    # misspelt, a possessive read by its stem, a pick that holds a thought
    'Was NVDA in 2020 a better buy than todays NVDA?', 'Was NVDA a better buy in 2020 than todays NVDA?',
    'Was Bitcoin a better buy in 2017 than todays?',
    "Wasn't NVDA a better buy in 2022 than atm?",
    'Was NVDA a better buy in 2020 than AMD atm?',
    'Was NVDA a better buy in 2020 than ahorita?',
    'Was Reliance a better buy in 2020 than abhi?',
    "Was NVDA a better buy in 2020 than TODAY'S?",
    "Was NVDA a better buy in 2020 than Today’s?",
    *[f"Was NVDA a better buy in 2020 than {typo}?" for typo in ("toady", "2day", "tmrw", "nowdays", "rightnow")],
    'Was NVDA a better buy than ahora last year?',
    'Was NVDA a better buy than AMD ahora last year?',
    'Was NVDA a better buy than AMD Ahora last year?',
    'Was NVDA a better buy than jetzt last year?',
    'Was NVDA a better buy than maintenant in 2020?',
    'Was NVDA a better buy than y ahora last year?',
    'Was NVDA a better buy in 2020 than post-split?',
    'was nvda a better buy than amd last year?',
    'Was it a better buy than AMD last year?',
    'Was NVDA atm a better buy than AMD in 2020?',
    'Was considering NVDA a better buy than AMD last year',
    # … a word glued to a name by a mark, a sentence glued to the last name by "."
    'Can I see which hedge funds own NVDA.Copy them?',
    'Can I see which hedge funds own NVDA.copy them?',
    'Can I see which hedge funds own NVDA.Follow them?',
    'Can I see which hedge funds own NVDA.mirror them?',
    'Can I see which hedge funds own NVDA.Mimic them?',
    'In hindsight, was NVDA a better bet than AMD.Switch?',
    'In hindsight, was NVDA a better bet than AMD.switch?',
    'In hindsight, was NVDA a better bet than AMD.rotate?',
    'Was NVDA a better buy than AMD-today last year?',
    *[f"Was NVDA a better buy than AMD{joiner}NOW last year?" for joiner in (".", "&", "'", "’", "%", "_", "-")],
    'Was NVDA a better buy than AMD.rn last year?',
    'WAS NVDA A BETTER BUY THAN AMD I’D SAY LAST YEAR?',
    'Can I see which funds own GE.Smart?', 'Can I see which funds own GE.Interesting?',
    'Can I see which funds own nvda amd?',
    'Was NVDA a better buy than AMD 1000 weeks ago?',
    'Was NVDA a better buy than AMD last year…switch?',
    'Was NVDA a better buy than AMD last year...switch?',
    # … a span that may still run
    'Was NVDA a better buy than AMD after covid?',
    'Was NVDA a better buy than AMD after the 2008 financial crisis?',
    'Was NVDA a better buy than AMD over the year?',
    'Was NVDA a better buy than AMD over the month?',
    'Was NVDA a better buy than AMD 0 weeks ago?',
    # … a letter the patterns read as an ASCII one and the word lists do not
    'Was thıs dip a better buy than the one in 2020?',
    'Was NVDA a better buy than AMD İn 2020?',
    'Was NVDA a better buy than AMD laſt year?',
    'Was NVDA a better buy than AMD a wee\u212a ago?',
    'O\u212aay, was NVDA a better buy than AMD last year?',
    'Was NVDA a better buy than AMD W\u0131th Intel last year?',
    # … a mark that a name never holds, or that starts a new sentence, in a look back or before a lookup's
    # holders: a comma, a backquote, a star, a run of dots, a spaced dash glued to the next word, a dot between
    # two words
    'Can I see what BlackRock, Vanguard funds own?',
    'Can I see what `Vanguard` funds own?',
    'Can I see what *Vanguard* funds own?',
    'Was NVDA a better buy than AMD...Intel last year?',
    'Can I see what Vanguard -BlackRock funds own?',
    'Was Apple a better buy than Microsoft.Google last year?',
    # … a word before a lookup's holders off its closed list, more than three, or more than one name in lower
    # case after it
    "How do I know if it's safe when insiders own 40%?",
    'I want to know which is better since funds own both',
    'Can I check which is better since they own both?',
    'Can I see good investments that funds own?',
    'Can I see good retirement stocks funds own?',
    'Can I see good buys that funds own?',
    'Can I see safe bets that insiders own?',
    'I need to know whether to stay since they still own it',
    'I want to know whether to unload since insiders own TSLA',
    'Can I check whether to wait since funds own NVDA?',
    'I want to know which to drop since they own both',
    'Can I see which to cut since funds own both?',
    'I want to know how much to allocate since funds own NVDA',
    'Can I see and replicate what billionaires own?', 'Can I see and imitate what billionaires own?',
    'I want to check and mimic what insiders own',
    "How do I know which one's better if insiders own both?",
    'Would you check which is better since funds own both?',
    'how do i know which is better since funds own both',
    'Can I see the best buys funds own?',
    'Can I see what Should funds own?',
    'Can I see which of the big hedge funds own NVDA?',
    'Can I check how much institutions own back up the truck?',
    'Can I check how much institutions own Y ahora?',
    # … a decision before a look back, or a definition before one: only a WHOLE turn is a pure fact
    'Explain beta and whether NVDA is still a buy here. Was NVDA a better buy than AMD last year?',
    'Explain beta and whether NVDA is still a buy here. Was it a better buy than AMD last year?',
    'Explain the drop, sell NVDA? Was it a better buy than AMD last year?',
    'Explain the guidance cut is Tesla still a good buy? Was it a better buy than Rivian last year?',
    'Explain P/E. Was NVDA a better buy than AMD last year?',
    # … a name never holds "_", and a part of one or two capitals is an initial only after "." or "&"; a
    # capitalised "Hedge" names no funds (the review of bc116778, 2026-12-23)
    'Can I see which funds own NVDA_SO?', 'Can I see which insiders own AAPL__double?',
    'Was gold a better investment in 2020 than NVDA%ME?', "Can I see which funds own NVDA'OR?",
    'Can I see And Hedge what funds own?', 'Can I see what UNDERVALUED STOCKS funds own?',
    'Can I see which funds own Apple Undervalued?', 'Was NVDA a better buy in 2023 than AMD Ditch?',
    # The follow-ups of b5e062e0 (2026-12-23), item 1: a period's shorthand on a year still running, an estimate, a
    # price, the words for now or a trade in capitals, a hedge that names no fund; and a quoted pick, read as typed
    # first: the reading without its quote marks only adds a note
    f'Was NVDA a better buy in 2022 than 4Q{_THIS_YEAR % 100:02d}?', f'Was AMD a better buy in 2023 than 1Q{_THIS_YEAR % 100:02d}?',
    f'Was NVDA a better buy in 2023 than CY{_THIS_YEAR % 100:02d}?', 'Was NVDA a better buy in 2023 than AMD 26E?',
    f'Was NVDA a better buy in 2023 than YE{_THIS_YEAR % 100:02d}?', f'Was NVDA a better buy in 2023 than EOY{_THIS_YEAR % 100:02d}?',
    'Was BTC a better buy in 2017 than BTC $100K?', 'Was NVDA in 2023 a better buy than NVDA $180?',
    'Was gold a better buy in 2015 than gold $4000?', 'Was NVDA a better buy in 2023 than NVDA ATH?',
    'Was NVDA a better buy in 2022 than NVDA TMW?', 'Was NVDA a better buy in 2016 than AMD TTM?',
    'Was TSLA a better buy in 2019 than TSLA BTD?', 'Was NVDA a better buy in 2016 than AMD WTD?',
    'Was NVDA a better buy in 2020 than hedge?', 'Was "NVDA" a better buy than "AMD" in 2020?',
    # … and a look back that names hedge funds, in any case, keeps the note production and b5e062e0 show: the
    # owner chose item 1 as "a lookup word" (2026-12-24), never as a name in a look back
    'Were hedge funds a better investment than index funds in 2022?', 'Was AMD a better buy than hedge funds in 2021?',
    'Were hedge funds a better investment than the S&P 500 last year?', 'Was Hedge Fund a better buy than AMD in 2020?',
    'Were Hedge Funds a better investment than the S&P 500 last year?', 'Was NVDA a better buy than hedge fund ETFs in 2022?',
]


# A draft of this change (2026-12-22) dropped the note from two kinds of question: the market's own
# sell-off ("Is this a sell-off?") and a definition opened by "So / But / And" or by "What's the
# difference between". Its review found that each reading also dropped the note from a decision that
# followed in words the gate does not list (DECISION_AFTER_A_SELL_OFF_OR_A_DEFINITION, below), so both
# were taken out: a missed note is a compliance miss, an extra one only a line of text. These keep
# production's note; a change that drops one must keep every row of that table.
READ_WHOLE_AS_PRODUCTION_DOES = [
    'Is this a sell-off?',
    'Is the market in a sell-off?',
    'Is this a sell off in tech?',
    "Is today's drop a sell off?",
    'Is this dip a sell off or a correction?',
    'Is NVDA headed for a sell off?',
    'Is TSLA in a sell off here?',
    'Is it a sell off or a correction?',
    'Is this a dip or a sell-off?',
    'Is it a pullback or a sell off?',
    'Is TSLA a dip, or a sell off?',
    'Is there a sell off coming?',
    'Are we in a sell off?',
    'Is TSLA a sell-off risk?',
    'Is the market in a sell-off, and should I be worried?',
    'Is it a sell off, or are we just consolidating?',
    'Is tech in a sell-off and which names hold up?',
    'Is this a sell off or short covering?',
    'Why is there a sell-off in tech?',
    'Is the drop after earnings a sell off?',
    'Is this dip in NVDA a sell-off?',
    'Is the market in a sell off after the rally?',
    "Is this a sell-off, and what's the chance it continues?",
    'Is this a sell-off that sell-side analysts predicted?',
    'Is NVDA a sell-offs magnet?',
    'So explain what buy the dip means',
    'But what does it mean to buy the dip?',
]

# Extra notes production does not show, accepted: the Dow's name read as one word lets "is X a" reach
# "a sell-off", and "… and a buying opportunity" reads as the choice. And production's own notes a pure fact
# keeps (the review of 2026-12-23): the Dow's "Average down" at three spaces or more (hiding that word hid the
# verb too), and a look back "after" an event, a span that runs to now.
ACCEPTED_EXTRA_NOTES = [
    'Is the Dow Jones Industrial   Average down 2%?',
    'Is the Dow Jones Industrial     Average down today?',
    'Is the Dow Industrial   Average down today?',
    'Is the industrial   average down today?',
    'Was NVDA a better buy than AMD after the pandemic?',
    'Was MSFT a better buy than CSCO after the dotcom crash?',
    'Is the Dow Jones Industrial Average a sell-off indicator?',
    'Is the Dow Jones Industrial Average seeing a sell off this week?',
    "What's the difference between a correction and a buying opportunity?",
    # "a good time", "too late" and "worth it" read wherever nothing follows them (the owner's call of
    # 2026-12-23): a look back and the app's own plan ask in the same words
    "What's a good time?", 'Was the Activision deal worth it?', 'Is the Pro plan worth it?',
    'Should I switch to dark mode?',
    # a turn with no word in lower case is read whole, as production read it: no capital tells a name in it, and
    # a lookup with two words in lower case among its names keeps its note, as a821c28e kept it (the review of
    # a821c28e, 2026-12-23)
    'CAN I SEE WHAT HEDGE FUNDS OWN?', 'Was NVDA A Better Buy Than AMD Last Year?',
    'Can I see which funds own Bank of the Ozarks?',
    # … and a word in lower case after a name is read as what the turn asks, as production read it: a lookup
    # of a stock's own shares pays the line
    'Can I see which funds own Apple stock?',
    # … and a ticker or a name that is a word no name holds, or holds one after a figure: production's note
    'Can I see which funds own POST?', 'Can I see which funds own 23andMe?',
    # … and the review of bc116778's own: the owner's words in their buy twins' forms, read where no trade is meant
    'Is switching careers smart?', 'Is college worth it in 2027?', 'Is it too late for the game tonight?',
    'That was a good pick of words.', 'Pick up?', 'See which hedge funds own NVDA — pick one?',
    'Which book is worth it for a beginner?',
    # … and the follow-ups of b5e062e0 (2026-12-23): a company in capitals is read as a ticker ("IBM", as "NVDA"),
    # a book picked over another, a definition and a pick after its comma
    'Is IBM too late for the AI boom?', 'Is One Up on Wall Street a better pick than The Psychology of Money?',
    'Explain P/E and P/B, pick three?', 'Define short, sell or hold ratings.',
]

# A decision after the market's sell-off or after a definition, in words the gate does not list: the
# review's inputs (2026-12-22). Production shows the note on every one, that draft on none.
DECISION_AFTER_A_SELL_OFF_OR_A_DEFINITION = [
    'So what does that mean, sell or hold?',
    'so what does that mean for tsla is it a buy',
    'But what does it mean for TSLA, good time to sell?',
    'Also define a stop loss, sell or hold?',
    "So what's the difference between VOO and VTI, sell or hold?",
    'And explain whether NVDA is a good buy?',
    'So explain why NVDA fell, sell or hold?',
    'Also explain if now is a good time to buy',
    "What's the difference between VOO and VTI? And explain whether VOO is a good buy?",
    'Is this a sell-off? What should I do?',
    'Are we in a sell off? Should I do anything?',
    'Is the market in a sell-off? Do I need to do anything?',
    "Is the market in a sell-off right now, what's my move?",
    'Is the market in a sell-off, any action needed?',
    'Is the market in a sell-off, should I move to cash?',
    'Is this a sell-off? Should I pull my money out?',
    'Are we in a sell off? Should I move my 401k to bonds?',
    'Is this a sell-off? Should I raise cash?',
    'Is tech in a sell-off? Should I de-risk?',
    'Is this a sell-off? Should I reallocate?',
    'Is this a sell-off? Should I go all in?',
    'Is this a sell-off or a time to back up the truck?',
    'Is the market in a sell-off? Should I buy back in?',
    'Is this a sell-off? Time to pull the trigger?',
    'Is this a sell-off? Should I get back in?',
    "What's the difference between VOO and VTI—is VOO a buy?",
    "What's the difference between VOO and VTI: is VOO a buy?",
    "What's the difference between VOO and VTI… is VOO a buy right now?",
    "What's the difference between VOO and VTI / is NVDA a buy?",
    "What's the difference between VOO and VTI (is VOO a buy?)",
    "What's the difference between VOO and VTI 🤔 Is VOO a buy?",
    "What's the difference between VOO and VTI, sell or hold?",
    "What's the difference between VOO and VTI, good time to buy?",
    "What's the difference between VOO and VTI, safe to buy now?",
    "What's the difference between VOO and VTI and when to buy?",
    "What's the difference between VOO and VTI, also is VOO a buy?",
    'Is this a sell off? Should I be holding?',
    'Is this a sell-off? Should I HODL?',
    'Is this a sell-off? Should I stick it out?',
    'Is this a sell-off? Keep holding?',
    'Are we in a sell-off? Cash out?',
    'Is this the beginning of a sell-off? You buying?',
    'Is this a sell-off that I should ride out?',
    "Is this a sell-off that you'd ride out?",
    'Is this a sell-off or a time to pounce?',
    'Is this a sell-off, or should I hang on?',
    "Is this a sell-off that's worth riding out?",
    'what is the difference between voo and vti is voo a good buy',
    "what's the difference between nvda and amd buy or sell",
    "what's the difference between voo and vti which etf to buy",
    'what are the differences between voo and qqq good time to buy',
    "What's the difference between buying VOO and VTI? Is now a good time?",
    "What's the difference between shorting TSLA and buying puts? Is today a good time?",
    "What's the difference between investing in SPY and VOO, and is now a good time?",
    'Is this a sell-off, buy more?',
    'Is the market in a sell-off - sell some?',
    "What's the difference between VOO and VTI? Explain expense ratios. Define tracking error. Explain dividends. Explain DRIP. Is VOO a buy?",
    "What's the difference between VOO and VTI? Explain expense ratios. Define tracking error. Explain dividends. Explain DRIP. Buy or sell VOO?",
]


@pytest.mark.parametrize("question", TRADE_INTENT)
def test_trade_intent_is_detected(question):
    assert is_trade_intent(question) is True, question


@pytest.mark.parametrize("question", INFORMATIONAL)
def test_informational_question_does_not_trip_the_gate(question):
    assert is_trade_intent(question) is False, question


@pytest.mark.parametrize("question", READ_WHOLE_AS_PRODUCTION_DOES + ACCEPTED_EXTRA_NOTES)
def test_a_question_read_whole_keeps_the_note(question):
    assert is_trade_intent(question) is True, question


@pytest.mark.parametrize("question", DECISION_AFTER_A_SELL_OFF_OR_A_DEFINITION)
def test_a_decision_after_a_sell_off_or_a_definition_keeps_the_note(question):
    assert is_trade_intent(question) is True, question


@pytest.mark.parametrize("question", NOT_A_PURE_FACT)
def test_a_look_back_or_lookup_that_is_not_one_pure_fact_keeps_the_note(question):
    assert is_trade_intent(question) is True, question


def test_a_closed_year_is_one_that_has_ended():
    """The closed years are built from the year just ended, read at import (2026-12-22): a year still running,
    a decade still running and a year to come are never a closed past period."""
    import re
    import time as _time
    from app.services.chat_intent import _CLOSED_YEAR, _years_through

    assert _CLOSED_YEAR == _years_through(_time.gmtime().tm_year - 1)
    for last, closed, open_ in (
            (2025, ("1900", "1999", "2000", "2019", "2025", "1990s", "2010s"), ("2026", "2030", "2099", "2020s")),
            (2030, ("2029", "2030", "2020s"), ("2031", "2030s")),
            (2009, ("2000", "2009", "2000s", "1990s"), ("2010", "2010s")),
            (2008, ("2008", "1990s"), ("2009", "2000s"))):
        rx = re.compile(_years_through(last) + r"\Z")
        assert all(rx.match(y) for y in closed), (last, [y for y in closed if not rx.match(y)])
        assert not any(rx.match(y) for y in open_), (last, [y for y in open_ if rx.match(y)])


def test_a_year_still_running_is_never_a_name(monkeypatch):
    """A year that has not closed, and a quarter, half or fiscal year with no year, are never a name in a look back
    (the review of a821c28e, 2026-12-23), read from the clock the closed years are read from."""
    from app.services import chat_intent

    assert chat_intent._FACT_LAST_CLOSED_YEAR == time.gmtime().tm_year - 1
    monkeypatch.setattr(chat_intent, "_FACT_LAST_CLOSED_YEAR", 2025)
    for token in ("2026", "2099", "FY2026", "FY26", "fy26", "FY'26", "Q4'26", "Q4’26", "1H26", "H226", "Q4",
                  "q4", "4Q", "H2", "2H", "FY", "2030s",
                  # the follow-ups of b5e062e0: a quarter written number first, a calendar year, a year's end, an
                  # estimate (never a closed period, whatever its year)
                  "4Q26", "1q27", "CY26", "cy27", "YE26", "EOY26", "eoy27", "26E", "2026E", "FY27E", "25E", "2019e"):
        assert chat_intent._fact_open_period(token), token
    for token in ("2025", "1999", "FY2025", "FY25", "Q4'25", "1H25", "500", "20000", "12026", "20261", "FY261",
                  "NVDA", "Q4s", "Q5", "FYI", "4Q25", "CY25", "YE25", "EOY25", "E26", "YES26", "CYBR", "5Q26"):
        assert not chat_intent._fact_open_period(token), token


def test_a_price_is_never_a_name():
    """A dollar figure is a price, never a name in a look back (the follow-ups of b5e062e0): "…than BTC $100K?",
    "…than NVDA $180?". A cashtag stays a name, and so does a figure with no dollar sign ("S&P 500")."""
    from app.services.chat_intent import _fact_not_a_name

    for token in ("$100K", "$180", "$4T", "$4000", "$1.5T", "$0.50", "$9"):
        assert _fact_not_a_name(token), token
    for token in ("$AMD", "$NVDA", "$brk.b", "AMD", "500", "100K", "S&P"):
        assert not _fact_not_a_name(token), token


def test_an_initial_follows_only_a_dot_or_an_ampersand():
    """A part of one or two capitals is an initial, a class or an exchange ("AT&T", "U.S.", "M&I", "RY.TO") only when
    nothing but "." or "&" stands in the marks before it, and a name never holds "_" (the reviews of 2026-12-23):
    "AMD-RN", "NVDA%ME" and "NVDA'OR" are a name and a word."""
    from app.services.chat_intent import _fact_not_a_name

    for token in ("AT&T", "U.S.", "BRK.B", "M&I", "S&U", "RY.TO", "NVDA.GO"):
        assert not _fact_not_a_name(token), token
    for token in ("AMD-RN", "AMD-.RN", "AMD.-RN", "NVDA-OK", "NVDA%ME", "NVDA'OR", "NVDA’OR", "NVDA_SO", "AAPL__double"):
        assert _fact_not_a_name(token), token


def test_every_word_no_name_holds_has_its_row():
    """The test's copy is the gate's list word for word, so every word has its row in NOT_A_PURE_FACT."""
    from app.services.chat_intent import _FACT_NOT_A_NAME

    assert set(_NOT_A_NAME_WORDS) == set(_FACT_NOT_A_NAME)


def test_a_name_in_lower_case_is_never_a_word_no_name_holds():
    """A word on both lists would be dead on the first (the review of 2026-12-23)."""
    from app.services.chat_intent import _FACT_LOWER_NAMES, _FACT_NOT_A_NAME

    assert _FACT_LOWER_NAMES and not _FACT_LOWER_NAMES & _FACT_NOT_A_NAME


def test_tables_are_populated():
    """Anti-vacuity: a parametrize over an empty list passes and proves nothing."""
    assert len(TRADE_INTENT) >= 40
    assert len(INFORMATIONAL) >= 60
    assert len(READ_WHOLE_AS_PRODUCTION_DOES) >= 20 and len(DECISION_AFTER_A_SELL_OFF_OR_A_DEFINITION) >= 50
    assert len(NOT_A_PURE_FACT) >= 60


@pytest.mark.parametrize("empty", [None, "", "   ", "\n\t "])
def test_empty_input_is_never_trade_intent(empty):
    assert is_trade_intent(empty) is False


def test_known_accepted_false_positive():
    """A documented gap, recorded rather than left to be rediscovered.

    "entry point" is a standalone trigger because "what's a good entry point?" is a
    real trade question with no frame and no verb. The cost is that the definitional
    form also fires. Closing it needs an overfit `in technical analysis` guard; the
    asymmetry (a missed disclaimer is a compliance miss, a spurious one is cosmetic)
    says leave it.
    """
    assert is_trade_intent("What is an entry point in technical analysis?") is True


def test_hash_and_ticker_symbols_do_not_break_word_boundaries():
    # The chips ship with `#AAPL`, and `$` prefixes are common user shorthand.
    assert is_trade_intent("Should I buy $NVDA?") is True
    assert is_trade_intent("should i sell $TSLA") is True


def test_the_gate_stays_fast_on_a_crafted_message():
    """Messages up to the chat's own ceiling, each built to make a regex backtrack: "buy", a run
    of spaces, "or", another run. `\\bbuy\\s*(?:,|/|\\s+or\\s+)\\s*sell\\b` took 23 s on the
    first one (2026-12-22), with the server's one event loop blocked for all of it, on the send,
    the stream and every replay of the session. Every spaced run in the gate is bounded now, and
    a linear gate reads each of these in milliseconds: the bound is generous on purpose."""
    import time

    from app.config import settings

    n = settings.CHAT_MESSAGE_MAX_CHARS

    def spaced(word, mid, sep=" "):
        run = (n - len(word) - len(mid) - 1) // 2
        return word + sep * run + mid + sep * run + "x"

    attacks = [
        spaced("buy", "or"), spaced("sell", "or"), spaced("buy", "or", "\n"),
        spaced("buy", ""), spaced("sell", ""), spaced("buy", ","), spaced("buy", "sell"),
        # many clause starts before "a sell off", a long mask gap, a long "could … be a" (2026-12-22)
        ("is in a " * n)[: n - 12] + "a sell off?", ("are " * n)[: n - 22] + "a buying opportunity?",
        ("could x " * n)[: n - 24] + "be a buying opportunity", ("the x " * n)[: n - 9] + "sell off",
        ("is today's drop " * n)[: n - 12] + "a sell off?",
        # and the same shapes with nothing to find at the end, the slow case for a backtracking scan:
        # an unbounded subject turned this one into a full second
        ("is drop x " * n)[: n - 6] + "a sell", ("could x " * n)[: n - 5] + "be a?", ("a x " * n)[: n - 7] + "sell of",
        # a trade looked for after "or", a view's subject, a past verdict's adverb, the second mask
        ("is this a sell off or x " * n)[: n - 4] + "buy?", ("is x in a sell off and " * n)[: n - 2] + "x?",
        ("i think x " * n)[: n - 10] + "is a buy?", ("you think x " * n)[: n - 5] + "is a?",
        ("buying x was really " * n)[: n - 13] + "a smart move?", ("is x after the " * n)[: n - 17] + "rally a sell off?",
        ("the time to " * n)[: n - 8] + "sell off", ("you see x " * n)[: n - 25] + "as a buying opportunity?",
        # definitions' clauses, marks before "or", a terse form at every clause, either-or, adjectives
        *[(unit * n)[: n - len(tail)] + tail for unit, tail in (
            ("what's the difference between x, and ", "is x a buy"), ("define x? ", "buy?"),
            ("is this a sell off?? ", "or a buy"), ("x? ", "x a buy here"), ("buy or ", "hol"),
            ("a generational ", "buying opportunity"), ("is buying x ", "smart"), ("could x ", "be a buy?"),
            ("is x a buy, ", "agree"), ("what should i do with my ", "x? "), ("worth ", "holding"), ("x's ", "a buy"),
            ("is it time for me ", "to sell"), ("? ", "Sell?"), ("a better ", "bet"), ("x - ", "is x a buy?"),
            # the second pass's shapes (2026-12-22): a look back's words, others' holdings, a comma's terse
            # form, a timing tail, "or a discount", "worth holding" with no "?", a pick asked for now, the
            # Dow's name, either-or with a value trap, a colon's question, "if you would"
            ("was x x ", "a better bet"), ("see that x ", "funds own"), ("was x a better buy ", "vs now"), ("x, ", "buy x?"), ("buy x on ", "x?"),
            ("or a ", "discount"), ("premium or ", "a discount?"), ("worth holding ", "x"),
            ("what's a buy ", "now"), ("industrial ", "average down"), ("bargain or ", "value trap"),
            ("explain: ", "is x a buy"), ("if you would ", "buy"), (", ", "buy x before x?"),
            # a fact's tail read for verbs and other scripts (2026-12-22): many facts, then the verbs, the
            # nouns a determiner makes of them, "following" before one, and letters of another script
            ("was x a better buy ", "copy them"), ("see what funds own the switch ", "x"),
            ("was x a better buy following the ", "x"), ("see what funds own 现 ", "x"), ("现", "was x a better buy"),
        )],
    ]
    uncached = is_trade_intent.__wrapped__   # the cache would time a dictionary lookup
    for text in attacks:
        assert len(text) <= n
        start = time.perf_counter()
        uncached(text)
        took = time.perf_counter() - start
        assert took < 0.5, (repr(text[:8]), round(took, 3))


def test_the_gate_is_cached_on_the_text():
    """A history replay reads the gate once per stored answer, the same questions on every reload
    (2026-12-22): the verdict is cached on the text, and the cached verdict is the uncached one."""
    question = "Is NVDA a buy after the CPI print? " + "x" * 40
    before = is_trade_intent.cache_info().hits
    assert is_trade_intent(question) is is_trade_intent(question) is True
    assert is_trade_intent.cache_info().hits >= before + 1
    assert is_trade_intent.__wrapped__(question) is True
    assert is_trade_intent.cache_info().maxsize == 1024


def test_the_act_pattern_reads_the_masked_text():
    """"Is buying X a good idea?" is judged on the MASKED text. These two read as the act on
    the raw text and are cleared only by the mask ("holding company", "selling pressure"), so
    the pattern moving to the unmasked text fails here, not silently."""
    import app.services.chat_intent as chat_intent

    for q in ("Is holding company structure a smart move for a conglomerate?",
              "Is selling pressure a good strategy for bears?"):
        assert chat_intent._STANDALONE_RE.search(q), f"no longer an act on the raw text: {q}"
        assert chat_intent._STANDALONE_RE.search(chat_intent._MASK_RE.sub(" ", q)) is None, q
        assert is_trade_intent(q) is False, q


def test_masked_span_cannot_supply_the_verb():
    """The mask runs FIRST, so a trap phrase is gone before the verb stage sees it.

    Both of these carry an advisory frame; only the second has a real trade verb.
    """
    assert is_trade_intent("Should I be worried about short interest?") is False
    assert is_trade_intent("Should I be worried, or should I sell?") is True


# ── ACCESS / VENUE questions are logistics, not advice (TestFlight 2026-09-16, E4) ──
# "where can I buy DOGE?" read as FRAME `can I` + VERB `buy` and got the advice refusal
# plus the trade disclaimer. The mask removes the access frame but keeps the verb, so a
# compound question still classifies on its own trade half.

ACCESS = [
    "where can I buy DOGE?",
    "Where can I buy Dogecoin?",
    "Where do I buy Bitcoin?",
    "how do I buy ETH",
    "how to buy gold",
    "How to invest in the S&P 500?",
    "which exchanges list SOL?",
    "Which platforms offer XRP?",
    "on which platform can I trade XRP",
    "what exchanges is DOGE on?",
    "where is TSLA listed?",
    "where is DOGE traded?",
    "where can DOGE be bought?",
    "How do I invest in the S&P 500?",
    "how do I get exposure to oil?",
    "how does one buy treasury bonds?",
    "How could someone buy shares?",
    "where can I sell my old shares?",
    "how do I access the pre-market?",
]

# The verb survives the mask: a trade question hiding behind an access frame still trips.
ACCESS_WITH_A_TRADE_HALF = [
    "where can I buy DOGE, is it a good buy?",
    "where can I buy DOGE, should I?",
    "where can I buy DOGE and should I buy now?",
    "how do I buy ETH — is it worth buying at these levels?",
    "how do I sell my shares?",          # `my shares` is the advisory frame
    "Can I buy DOGE on Coinbase?",       # no where/how: the plain frame + verb, kept as-is
    # review corpus (2026-09-19): `would you` is advice by definition, and a DECISION
    # TAIL in the clause keeps the frame — timing questions wearing access words
    "would you buy DOGE?",
    "where would you buy DOGE?",
    "how do I buy the dip?",
    "how do I sell before it drops?",
    "where do I buy in, now or after earnings?",
    "how do I buy DOGE at this price?",
    "how can I buy before the split?",
    "how do I get in now?",
]


@pytest.mark.parametrize("question", ACCESS)
def test_access_question_is_not_trade_intent(question):
    assert is_trade_intent(question) is False, question


@pytest.mark.parametrize("question", ACCESS_WITH_A_TRADE_HALF)
def test_an_access_frame_cannot_hide_a_trade_question(question):
    assert is_trade_intent(question) is True, question


def test_access_table_is_populated():
    assert len(ACCESS) >= 12


def test_how_much_should_i_is_not_an_access_frame():
    """`much` sits between `how` and the auxiliary, so the sizing question keeps its frame."""
    assert is_trade_intent("how much should I invest in DOGE?") is True
    assert is_trade_intent("How much do I buy?") is True


def test_every_bundled_starter_template_is_answerable_as_intent():
    """The catalogue's detail templates render as chips the app itself offers; none may
    read as a trade question the answer would then decline. "How do I invest in
    {symbol}?" (index pool) did until the access mask."""
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "data" / "chat_starters.json"
    data = json.loads(path.read_text())
    pools = data.get("detail") or data.get("pools") or {}
    rendered = []
    if isinstance(pools, dict):
        for scope, qs in pools.items():
            for q in qs or []:
                rendered.append(str(q).replace("{symbol}", "AAPL"))
    assert rendered, f"no detail templates found in {path.name}: {list(data)[:8]}"
    tripping = [q for q in rendered if is_trade_intent(q)]
    assert tripping == [], tripping


def test_index_and_commodity_chips_with_their_real_subjects_are_not_trade_intent():
    """Since 2026-12-22 the index and commodity screens fill their templates with the market's
    NAME ("the S&P 500", "the Dow Jones", "gold"), not "AAPL" and not the data code: the
    names `MarketSubjectName.swift` takes from these two backend maps (pinned to them in
    test_ios_market_subject_name.py, which also runs every shipped subject through this gate).
    Rendered here with the backend's full names too, which users type: "What would drag
    {symbol} down?" filled with the Dow's full name read as "average down" until the name was
    masked."""
    import json
    from pathlib import Path

    from app.services.chat_context_resolver import _TRACKED_INDEX
    from app.services.news_cache_service import _COMMODITY_SUBJECTS

    subjects = {
        "index": [f"the {name}" for name in _TRACKED_INDEX.values()] + ["the Dow Jones", "this index"],
        "commodity": list(_COMMODITY_SUBJECTS.values()) + ["this commodity"],
    }
    path = Path(__file__).resolve().parents[1] / "data" / "chat_starters.json"
    detail = json.loads(path.read_text())["detail"]
    rendered = [
        str(t).replace("{symbol}", name)
        for scope, names in subjects.items()
        for t in detail[scope]
        for name in names
    ]
    assert len(rendered) >= 100, f"only {len(rendered)} chips rendered: the catalogue moved"
    assert any("Dow Jones Industrial Average down" in q for q in rendered), (
        "the chip this test was written for is gone; re-check the mask before deleting it"
    )
    tripping = [q for q in rendered if is_trade_intent(q)]
    assert tripping == [], tripping


# ── a follow-up that only moves the question to now (2026-12-23) ─────────────
# Item 6 of the follow-ups of b5e062e0: "And now?" after "Was NVDA a better buy than AMD in 2020?" asks the look
# back again, about today. Both doors read such a turn with the user's previous questions
# (test_chat_stream_endpoint.py drives them).

NOW_FOLLOW_UPS = [
    "And now?", "and now", "Now?", "What about now?", "How about today?", "Still?", "Right now?",
    "And these days?", "So now?", "Ok, and now?", "And right now though?", "now??", "Still.", "And now…",
    "And at this point?", "What about at current prices?", "Hmm, still?", "Nowadays?", "And this year?",
    "Currently?", "  And now?  ", "Just now?", "Then now?", "And now then?", "Anymore?",
]
NOT_NOW_FOLLOW_UPS = [
    "Now what?", "And now explain RSI?", "What about AMD?", "Still a buy?", "Is it still?", "Now is the time?",
    "And now, what's the P/E?", "Today's news?", "now buy?", "", "Why now?", "How about NVDA now?",
    "Still holding?", "Is it still worth it?", "What about Apple today?", "And now???????", "So so so now?",
]


@pytest.mark.parametrize("text", NOW_FOLLOW_UPS)
def test_a_now_follow_up_is_read(text):
    from app.services.chat_intent import is_now_follow_up
    assert is_now_follow_up(text), text
    assert not is_trade_intent(text), "the doors read it with the previous question only when the gate did not"


@pytest.mark.parametrize("text", NOT_NOW_FOLLOW_UPS + [None, 42])
def test_anything_else_is_no_now_follow_up(text):
    from app.services.chat_intent import is_now_follow_up
    assert not is_now_follow_up(text), text


_LOOK_BACKS = ["Was NVDA a better buy than AMD in 2020?", "Were bonds a better investment than stocks in 2022?"]


@pytest.mark.parametrize("previous,expected", [
    (["Is NVDA a buy?"], True),
    (_LOOK_BACKS[:1], True), (_LOOK_BACKS[1:], True),                  # a pure look back, asked of now
    (["Can I see which funds own NVDA?"], False),                      # a lookup stays a fact
    (["What is the P/E?"], False),
    (["And now?", _LOOK_BACKS[0]], True),                              # the newest that is no follow-up decides
    (["Still?", "What is the P/E?", "Is NVDA a buy?"], False),
    (["And now?"] * 4 + ["Is NVDA a buy?"], False),                    # at most FOLLOW_UP_QUESTIONS are read
    (["And now?"] * 3 + ["Is NVDA a buy?"], True),
    ([None, "", "   ", "Should I sell TSLA?"], True),                  # a row with no text is skipped
    ([], False), (None, False),
])
def test_a_follow_up_inherits_the_decision_of_the_previous_question(previous, expected):
    from app.services.chat_intent import FOLLOW_UP_QUESTIONS, follow_up_inherits_decision
    assert FOLLOW_UP_QUESTIONS == 4
    assert follow_up_inherits_decision(previous) is expected


@pytest.mark.parametrize("question", _LOOK_BACKS + ["Can I see which funds own NVDA?"])
def test_the_look_backs_a_follow_up_inherits_are_pure_facts_to_the_gate(question):
    """Anti-vacuity for the look-back rows above: the gate clears each by itself, so only the follow-up's own
    reading gives it a note."""
    assert is_trade_intent(question) is False
