"""Index and commodity questions name the market, never its data code (2026-12-22).

On an index or commodity screen the route symbol is a data code ("^GSPC", "GCUSD"). The
question chips are templates ("What does {symbol} actually measure?") that
`ChatStartersStore.detailStarters` fills with whatever the screen passes. Those two screens
passed the code, so the chip, then the user's own question bubble and the chat's history
title, read "What does ^GSPC actually measure?" and "What is contango, and does GCUSD suffer
from it?". The index screen's AI Deep Research question read "Market Deep Dive of ^GSPC".

The fix is `MarketSubjectName` (Core/Utilities/MarketSubjectName.swift). It gives "the S&P 500"
and "gold", and "this index" / "this commodity" for a symbol it does not know. It never gives the
code. The chat stays grounded on the code (`stockId` / `referenceId`).

Pinned here (static: this file compiles no Swift; the helper itself is RUN by
test_ios_market_subject_name_exec.py, which needs a build slot):
1. Its names equal the backend's (`_TRACKED_INDEX`, `_COMMODITY_SUBJECTS`) and the index
   ViewModel's `trackedIndexName`. So the chip, the grounding block and the news subject can
   never name one market two ways. A question may use a SHORTER name ("the Dow Jones": the
   full name overflowed the chip row), never another market's, never the code.
2. Both screens fill their chips through it, and no index-screen question spells the code.
   The Updates tab's "Ask Cay AI" chips name their feed the same way ("Why is ^GSPC moving?",
   "Why is BTCUSD moving?" before).
3. Every question a market screen offers, filled with each real subject, reads right: its one
   `{symbol}` mid-sentence with no article before it on an index ("the S&P 500" brings its
   own), short enough for a chip, and one Cay AI answers.
4. The chat's grounding pill names the market through the same helper ("Grounded on Market ·
   S&P 500", never "· ^GSPC"), and a chip wider than its row (Display Zoom, Bold Text, larger
   text) wraps at the row's width instead of running past its edge.
The trade-intent gate's half ("…Industrial Average down?" is not "average down") is in
test_chat_intent.py.

Category 1 (pure): no network, no Supabase.
"""

import json
import re
from pathlib import Path

import pytest

from test_ios_chat_starters_guards import _code, _decl_block, _strip_comments

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"
_HELPER = _IOS / "Core" / "Utilities" / "MarketSubjectName.swift"
_INDEX_VIEW = _IOS / "Views" / "Screens" / "IndexDetailView.swift"
_COMMODITY_VIEW = _IOS / "Views" / "Screens" / "CommodityDetailView.swift"
_INDEX_VM = _IOS / "ViewModels" / "IndexDetailViewModel.swift"
_COMMODITY_VM = _IOS / "ViewModels" / "CommodityDetailViewModel.swift"
_CHAT_MODELS = _IOS / "Models" / "ChatModels.swift"
_UPDATES_VIEW = _IOS / "Views" / "Screens" / "UpdatesView.swift"
_CHAT_SCREEN = _IOS / "Views" / "Screens" / "AIChatScreen.swift"
_CONV_MODELS = _IOS / "Models" / "ChatConversationModels.swift"
_CHAT_BAR = _IOS / "Views" / "Molecules" / "CaydexAIChatBar.swift"
_MARQUEE = _IOS / "Views" / "Molecules" / "MarqueeChipRow.swift"
_THEME = _IOS / "Theme" / "AppTheme.swift"
_PBXPROJ = _REPO / "frontend" / "ios" / "ios.xcodeproj" / "project.pbxproj"
_CATALOGUES = (
    _REPO / "backend" / "data" / "chat_starters.json",
    _IOS / "Resources" / "ChatStarters" / "chat_starters.json",
)
#: The question subjects the helper gives, every one: the tracked names (the Dow shortened)
#: and the fallbacks. `test_the_question_subjects_are_these` reads them back out of the Swift.
_INDEX_SUBJECTS = ["the S&P 500", "the Nasdaq Composite", "the Dow Jones", "this index"]
_COMMODITY_SUBJECTS_SHIPPED = [
    "gold", "silver", "crude oil", "natural gas", "platinum", "palladium", "copper",
    "this commodity",
]
#: Mirrors test_chat_starters_catalog._MAX_CHIP_CHARS: a chip is a one-line pill.
_MAX_CHIP_CHARS = 70
#: A FILLED market chip must also fit, whole, on the chip row of the NARROWEST iPhone the app
#: runs on, at the default text size. iOS 18 runs on no iPhone narrower than 375 pt (SE 2nd and
#: 3rd generation, 12 and 13 mini), and the row is the screen less `AppSpacing.lg` each side.
#: Display Zoom (a 375-pt iPhone draws 320 pt: a 288-pt row), Bold Text and the larger text sizes
#: draw wider chips than the row: there a chip WRAPS at the row's width and the row grows to it
#: (`test_a_chip_wider_than_its_row_wraps_there_and_the_row_grows`), so the question is read
#: whole. One line at the default size is still the rule pinned here. The Swift these numbers
#: come from is pinned by `test_the_chip_width_check_is_the_apps_geometry`; the full Dow name
#: must still trip it (`test_the_chip_width_limit_catches_the_dow_overflow`). Characters are not
#: the measure: a 60-character question can be 300 pt or 356 pt.
_ROW_WIDTH = 375 - 2 * 16
#: The pill's own padding: `AppSpacing.md` each side.
_CHIP_PADDING = 2 * 12
#: The chip font (`AppTypography.caption`: the system font, 11 pt, regular) glyph by glyph.
#: Each advance was measured 2026-12-22 with AppKit (`NSFont.systemFont(ofSize: 11, weight:
#: .regular)`: SF Pro, the font iOS draws) and rounded UP to 0.01 pt. Summed, it was never more
#: than 0.02 pt under AppKit's measure of a whole shipped chip, and most sums read a little wide
#: (pairs kern only closer). Measured on the Mac's copy of the font, not on a device.
_CAPTION_ADVANCE = {
    ' ': 3.16, '!': 3.49, '"': 5.32, '#': 7.00, '$': 7.00, '%': 10.25, '&': 7.90, "'": 3.34, '(': 4.27,
    ')': 4.27, '*': 5.26, '+': 7.00, ',': 3.34, '-': 5.26, '.': 3.34, '/': 3.42, '0': 7.00, '1': 5.17,
    '2': 6.71, '3': 6.97, '4': 7.15, '5': 6.87, '6': 7.07, '7': 6.33, '8': 7.09, '9': 7.07, ':': 3.34,
    ';': 3.34, '<': 7.00, '=': 7.00, '>': 7.00, '?': 5.71, '@': 10.17, 'A': 7.48, 'B': 7.30, 'C': 7.94,
    'D': 8.06, 'E': 6.62, 'F': 6.36, 'G': 8.28, 'H': 8.23, 'I': 3.01, 'J': 5.99, 'K': 7.32, 'L': 6.32,
    'M': 9.68, 'N': 8.23, 'O': 8.56, 'P': 7.06, 'Q': 8.56, 'R': 7.26, 'S': 7.08, 'T': 7.04, 'U': 8.18,
    'V': 7.48, 'W': 10.71, 'X': 7.54, 'Y': 7.28, 'Z': 7.35, '[': 4.27, '\\': 3.42, ']': 4.27,
    '^': 7.00, '_': 6.49, '`': 5.57, 'a': 6.14, 'b': 6.83, 'c': 6.22, 'd': 6.83, 'e': 6.35, 'f': 4.05,
    'g': 6.77, 'h': 6.54, 'i': 2.79, 'j': 2.78, 'k': 6.04, 'l': 2.85, 'm': 9.64, 'n': 6.49, 'o': 6.57,
    'p': 6.78, 'q': 6.77, 'r': 4.26, 's': 5.83, 't': 4.07, 'u': 6.49, 'v': 6.03, 'w': 8.59, 'x': 5.84,
    'y': 6.04, 'z': 6.00, '{': 4.27, '|': 2.92, '}': 4.27, '~': 7.00, '°': 5.26, '×': 7.00, 'à': 6.14,
    'á': 6.14, 'ä': 6.14, 'ç': 6.22, 'è': 6.35, 'é': 6.35, 'ñ': 6.49, 'ö': 6.57, 'ü': 6.49, '–': 6.49,
    '—': 9.68, '‘': 3.34, '’': 3.34, '“': 5.12, '”': 5.12, '•': 5.26, '…': 8.92,
}

# ── one set of names, everywhere ────────────────────────────────────────────────────────────

_ARM = re.compile(r'case\s+"([^"]+)"\s*:\s*return\s+"([^"]+)"')


def _arms(block: str) -> dict:
    return dict(_ARM.findall(block))


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


#: A string literal's opening: its `#`s (a raw string) and one quote or three (a multi-line one).
_STRING_OPEN = re.compile(r'(#*)("""|")')


def _strip_trailing_comments(text: str) -> str:
    """Each line less its trailing `// …` comment, cut outside string literals only.

    A small Swift lexer, not a quote toggle. A string's delimiter is its quotes and its `#`s:
    `#"…"#` is raw, so a backslash is plain text there and only `"#` ends it. `\\(…)` (`\\#(…)` in
    a raw string) opens code inside a string, and that code may hold strings of its own. A
    `\"\"\"` string runs across lines. So `Text("a // b")`, "https://x", `"\\(f("a // b"))"` and
    `#"say "hi // there"#` keep their text, and a comment after `#"\\"#` is still cut (2026-12-22:
    the quote toggle this replaced cut the first nested string and the raw one, and kept that
    comment; the regex before it cut any string holding "//" anywhere but after a colon)."""
    out, i, n = [], 0, len(text)
    # Innermost first: ("str", pounds, multi-line) or ("code", open parentheses).
    stack: list = []
    while i < n:
        top = stack[-1] if stack else None
        if top is None or top[0] == "code":
            if text.startswith("//", i):
                end = text.find("\n", i)
                i = n if end < 0 else end
                continue
            opened = _STRING_OPEN.match(text, i) if text[i] in '#"' else None
            if opened:
                out.append(opened.group(0))
                i = opened.end()
                stack.append(("str", len(opened.group(1)), opened.group(2) == '"""'))
                continue
            if top is not None and text[i] == "(":
                stack[-1] = ("code", top[1] + 1)
            elif top is not None and text[i] == ")":
                if top[1] == 0:
                    stack.pop()      # the interpolation ends: back inside its string
                else:
                    stack[-1] = ("code", top[1] - 1)
            out.append(text[i])
            i += 1
            continue
        _, pounds, multi = top
        close = ('"""' if multi else '"') + "#" * pounds
        escape = "\\" + "#" * pounds
        if text.startswith(close, i):
            out.append(close)
            i += len(close)
            stack.pop()
        elif text.startswith(escape, i) and i + len(escape) < n:
            after = i + len(escape)
            out.append(text[i:after + 1])
            i = after + 1
            if text[after] == "(":
                stack.append(("code", 0))
        else:
            if text[i] == "\n" and not multi:
                stack.pop()          # an unclosed one-line string ends with its line
            out.append(text[i])
            i += 1
    return "".join(out)


def _code_tight(path: Path) -> str:
    """`_code` plus trailing `// …` comments, so a comment beside a line can never satisfy a
    scan of that line."""
    return _strip_trailing_comments(_code(path))


def test_index_names_equal_the_backend_grounding_map():
    from app.services.chat_context_resolver import _TRACKED_INDEX

    block = _decl_block(_code(_HELPER), "static func index(")
    assert _arms(block) == dict(_TRACKED_INDEX), (
        "an index the chat grounds on must be named the same way in its questions"
    )
    assert re.search(r"default:\s*return\s+nil\b", block), "an unknown index is nil, never its code"
    assert "switchsymbol.trimmingCharacters(in:.whitespacesAndNewlines).uppercased(){" in _squash(block), (
        "match any spelling of the code: padded, lowercase"
    )


def test_commodity_names_equal_the_backend_news_subjects():
    from app.services.news_cache_service import _COMMODITY_SUBJECTS

    block = _decl_block(_code(_HELPER), "static func commodity(")
    assert _arms(block) == dict(_COMMODITY_SUBJECTS)
    assert re.search(r"default:\s*return\s+nil\b", block), "an unknown commodity is nil, never its code"
    assert 'hasSuffix("USD")' in block and "dropLast(3)" in block, "strip only a TRAILING USD"
    assert "replacingOccurrences" not in block, "a global replace rewrites a code holding USD inside"
    assert "letcode=symbol.trimmingCharacters(in:.whitespacesAndNewlines).uppercased()" in _squash(block)


def _subject_arms(block: str) -> dict:
    """`case "Dow Jones Industrial Average"?: return "the Dow Jones"` → {name: words}."""
    return dict(re.findall(r'case\s+"([^"]+)"\?\s*:\s*return\s+"([^"]+)"', block))


def test_the_question_subjects_are_these():
    """What the questions say, read out of the Swift: each tracked name with "the" (or its
    shorter form), else "this index"; each commodity name, else "this commodity". Never the
    symbol: the only place either body reads it is the name lookup."""
    helper = _code(_HELPER)
    names = _arms(_decl_block(helper, "static func index("))
    index_block = _decl_block(helper, "static func indexQuestionSubject(")
    short = _subject_arms(index_block)
    assert set(short) <= set(names.values()), "a shorter name for an index the helper does not know"
    squashed = _squash(index_block)
    assert squashed.startswith("{switchindex(symbol){"), squashed
    assert 'caseletname?:return"the\\(name)"' in squashed and 'casenil:return"thisindex"' in squashed
    assert squashed.count("symbol") == 1 and squashed.count("return") == len(short) + 2, squashed
    assert [short.get(n, f"the {n}") for n in names.values()] + ["this index"] == _INDEX_SUBJECTS
    assert short == {"Dow Jones Industrial Average": "the Dow Jones"}

    commodity_block = _squash(_decl_block(helper, "static func commodityQuestionSubject("))
    assert commodity_block == '{commodity(symbol)??"thiscommodity"}', commodity_block
    commodities = list(_arms(_decl_block(helper, "static func commodity(")).values())
    assert commodities + ["this commodity"] == _COMMODITY_SUBJECTS_SHIPPED


def test_the_index_view_model_names_the_same_indexes():
    """The ViewModel's own switch names the index in the chat's grounding block. It and the
    chips must agree, or one market gets two names in one conversation."""
    vm = _decl_block(_code(_INDEX_VM), "private var trackedIndexName: String")
    helper = _decl_block(_code(_HELPER), "static func index(")
    assert len(_arms(helper)) == 3
    assert _arms(vm) == _arms(helper)


# ── the two screens use it ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path, scope, helper, route", [
    (_INDEX_VIEW, "index", "indexQuestionSubject", "indexSymbol"),
    (_COMMODITY_VIEW, "commodity", "commodityQuestionSubject", "commoditySymbol"),
], ids=["index", "commodity"])
def test_the_chips_are_filled_with_the_name(path, scope, helper, route):
    code = _code(path)
    assert code.count("detailStarters(") == 1, "a second fill could pass the route code"
    block = _decl_block(code, "private var rotatingAISuggestions")
    want = f"detailStarters(for:.{scope},symbol:MarketSubjectName.{helper}({route}))"
    assert want in _squash(block), f"{path.stem}'s chips must be filled through MarketSubjectName.{helper}"


@pytest.mark.parametrize("path, token, seeded", [
    (_INDEX_VIEW, "\\(MarketSubjectName.indexQuestionSubject(indexSymbol))", 1),
    (_COMMODITY_VIEW, "\\(MarketSubjectName.commodityQuestionSubject(commoditySymbol))", 0),
], ids=["index", "commodity"])
def test_every_question_a_market_screen_seeds_names_the_market(path, token, seeded):
    """Not only `\\(indexSymbol)`: `\\(self.indexSymbol)`, `\\(viewModel.indexSymbol)` and
    `\\(indexData.symbol)` spell the code too. So every interpolation in every question the
    screen seeds must BE the subject helper, and every question is one whole literal or the
    user's own typed `query` (nothing glued on with `+`)."""
    code = _code_tight(path)
    args = re.findall(r'firstMessage\s*:\s*("(?:[^"\\\n]|\\.)*"|[^,)\n]+)\s*([,)]?)', code)
    assert args, f"{path.stem}: no question found — this scan has drifted"
    literals = []
    for arg, end in args:
        arg = arg.strip()
        assert end, f"{path.stem}: something is glued onto a question: {arg!r}"
        if arg.startswith('"'):
            literals.append(arg)
        else:
            assert arg == "query", f"{path.stem}: a question built from {arg!r}"
    assert len(literals) == seeded, (path.stem, literals)
    for lit in literals:
        assert lit.count("\\(") == lit.count(token) == 1, f"{path.stem}: {lit}"
    # `query` is the one the user sent from the bar, never a name bound to something else.
    assert re.findall(r"\b(?:let|var)\s+query\b", code) == ["let query"], path.stem
    assert ".onChange(of:viewModel.pendingAIQuery){oldValue,newValueinifletquery=newValue{" in _squash(code), (
        path.stem
    )


@pytest.mark.parametrize("view, vm", [(_INDEX_VIEW, _INDEX_VM), (_COMMODITY_VIEW, _COMMODITY_VM)],
                         ids=["index", "commodity"])
def test_the_bar_only_ever_holds_a_chip_or_what_the_user_typed(view, vm):
    """What `query` carries: the Ask bar's text, which only a chip (`suggestion.text`, filled
    through `MarketSubjectName`) or the user's own typing puts there. So every write to the bar
    and to the pending question, in the screen and its ViewModel, is one of these. Read for
    these two properties only: the ViewModels are other features' files too."""
    allowed = {"query", "aiInputText", "suggestion.text", '""', "nil"}
    writes = []
    for path in (view, vm):
        for prop, rhs in re.findall(
            r"(?:\b(?:self|viewModel)\.)?\b(pendingAIQuery|aiInputText)\s*=(?!=)\s*([^\n]+)",
            _code_tight(path),
        ):
            writes.append((path.stem, prop, rhs.strip()))
    assert len(writes) >= 6, f"the scan has drifted: {writes}"
    assert [w for w in writes if w[2] not in allowed] == [], writes
    assert ("aiInputText", "suggestion.text") in {(p, r) for _, p, r in writes}, "a chip fills the bar"


def test_no_index_screen_question_spells_the_code():
    code = _code(_INDEX_VIEW)
    seeds = re.findall(r'firstMessage:\s*("(?:[^"\\\n]|\\.)*")', code)
    assert seeds, "no canned question found — this scan has drifted"
    spelled = [s for s in seeds if re.search(r"\\\(\s*indexSymbol\s*\)", s)]
    assert spelled == [], f"a question would read '^GSPC': {spelled}"
    deep = [s for s in seeds if "Market Deep Dive of" in s]
    assert len(deep) == 1, deep
    assert "Market Deep Dive of \\(MarketSubjectName.indexQuestionSubject(indexSymbol))." in deep[0], (
        "the AI Deep Research question must name the index"
    )
    assert deep[0].count("\\(") == 1, "the subject is its only interpolation"


def test_the_updates_chips_name_the_feed_the_same_way():
    """The Updates tab's "Ask Cay AI" chips ("Why is {subject} moving?") took the tab's title,
    which is the stored code: "Why is ^GSPC moving?", "Why is BTCUSD moving?"."""
    view = _code_tight(_UPDATES_VIEW)
    assert view.count("SuggestionChip.forUpdates(") == 1, "a second chip set could pass the title"
    at = view.index("SuggestionChip.forUpdates(")
    call = _squash(view[at:view.index(")", view.index("focus:", at))])
    assert call.startswith("SuggestionChip.forUpdates(subject:tab.isMarketTab?nil:tab.chatQuestionSubject,"), call
    assert "title" not in call, call
    head = _squash(_decl_block(_code_tight(_CHAT_MODELS), "static func forUpdates("))
    # A blank subject is the Market feed's set, and `t` is the trimmed subject and nothing else.
    assert head.startswith(
        "{lettexts:[String]ifletraw=subject?.trimmingCharacters(in:.whitespacesAndNewlines),"
        "!raw.isEmpty{lett=rawswitchfocus{"
    ), head[:160]
    assert head.count("lett=") == 1 and re.search(r"[^.\w]t=", head.replace("lett=", "")) is None
    subject = _squash(_decl_block(_code_tight(_CHAT_MODELS), "var chatQuestionSubject: String"))
    # The whole body, not its arms: an early `return title` (an `#if`, a shape test, a `where`
    # on an arm) would otherwise pass beside the four arms. The server's asset class decides.
    assert subject == (
        '{switchassetType?.lowercased(){'
        'case"index":returnMarketSubjectName.indexQuestionSubject(scope)'
        'case"commodity":returnMarketSubjectName.commodityQuestionSubject(scope)'
        'case"crypto":returnCryptoSymbol.bare(scope)'
        'default:returntitle}}'
    ), subject
    # One declaration in the whole app: a second one (another extension, a backticked name)
    # could be the one `tab.chatQuestionSubject` resolves to.
    declared = [
        p.name for p in sorted(_IOS.rglob("*.swift"))
        for _ in re.findall(r"\b(?:var|let|func)\s+`?chatQuestionSubject`?\b", _code_tight(p))
    ]
    assert declared == ["ChatModels.swift"], declared


def test_the_grounding_pill_names_the_market_too():
    """The pill at the top of the chat still read "Grounded on Market · ^GSPC" after the questions
    stopped saying the code (2026-12-22). It asks the same helper now: "Grounded on Market · S&P
    500", "Grounded on Commodity · Gold", and an Updates index or commodity feed by its name. The
    chat stays grounded on the code (`currentReferenceId`); only the label changed.

    Since 2026-12-28 the rule is `ChatContextType.subjectLabel`, so that the history row names a chat
    the way its pill does, and a coin reads "BTC" there, not its data pair "BTCUSD"."""
    chip = _squash(_decl_block(_code_tight(_CHAT_SCREEN), "private var groundingReferenceLabel: String?"))
    assert chip == "{viewModel.currentContextType?.subjectLabel(referenceId:viewModel.currentReferenceId)}"
    models = _code_tight(_CONV_MODELS)
    label = _squash(_decl_block(models, "func subjectLabel(referenceId: String?) -> String?"))
    assert 'letsymbol=ref.split(separator:"|",omittingEmptySubsequences:false).first.map(String.init)??""' in label
    assert ("case.tickerReport,.stock,.etf:returnSelf.tickerSubject(symbol)"
            "case.crypto:returnSelf.tickerSubject(CryptoSymbol.bare(symbol))case.index:") in label, label[:400]
    assert "case.index:returnMarketSubjectName.indexLabel(symbol)case.commodity:" in label
    assert "case.commodity:returnMarketSubjectName.commodityLabel(symbol)case.updatesScope:" in label
    assert "case.updatesScope:returnSelf.symbolSubject(symbol)case.book:" in label
    assert "uppercased()" not in label, "a second spelling of the reference for the pill"
    # A feed by its market's name, else its ticker (a coin without the pair's "USD"). A futures code
    # nobody named has no name: "ZSUSD" cut like a coin's would read "ZS", a stock's ticker.
    assert _squash(_decl_block(models, "static func symbolSubject(_ symbol: String) -> String?")) == (
        '{ifsymbol==UpdatesScope.market{return"Market"}'
        "ifletmarket=MarketSubjectName.feedLabel(symbol){returnmarket}"
        "letcode=symbol.trimmingCharacters(in:.whitespacesAndNewlines).uppercased()"
        "ifMarketHoursUtil.commoditySymbols.contains(code){returnnil}"
        "returntickerSubject(CryptoSymbol.bare(code))}")
    assert _squash(_decl_block(models, "static func tickerSubject(_ symbol: String) -> String?")) == (
        "{letticker=symbol.trimmingCharacters(in:.whitespacesAndNewlines).uppercased()"
        'returnticker.isEmpty||ticker.hasPrefix("^")?nil:ticker}')

    helper = _code_tight(_HELPER)
    # The pill names an index the way its questions do ("Dow Jones"), without their "the".
    assert _squash(_decl_block(helper, "static func indexLabel(")) == (
        "{guardindex(symbol)!=nilelse{returnnil}letsubject=indexQuestionSubject(symbol)"
        'returnsubject.hasPrefix("the")?String(subject.dropFirst(4)):subject}')
    commodity = _squash(_decl_block(helper, "static func commodityLabel("))
    assert commodity.startswith("{commodity(symbol).map{") and "word.prefix(1).uppercased()+word.dropFirst()" in commodity
    # A feed is named only from an unambiguous code: an index's, or a commodity PAIR ("CL" is a stock).
    assert _squash(_decl_block(helper, "static func feedLabel(")) == (
        "{ifletname=indexLabel(scope){returnname}"
        "letcode=scope.trimmingCharacters(in:.whitespacesAndNewlines).uppercased()"
        'guardcode.count>3,code.hasSuffix("USD")else{returnnil}returncommodityLabel(code)}')


def _chip_width(text: str) -> float:
    """The drawn width of a chip holding `text`, in points: its glyphs plus its padding."""
    missing = sorted({c for c in text if c not in _CAPTION_ADVANCE})
    assert not missing, f"no measured width for {missing} in {text!r}: measure it, then add it"
    return sum(_CAPTION_ADVANCE[c] for c in text) + _CHIP_PADDING


def test_the_chip_width_limit_catches_the_dow_overflow():
    """The limit is earned: with the Dow's full name, most index chips are wider than the row
    on a 375-pt iPhone (the widest needed 396 pt). With the name the screen now uses, none is."""
    full = []
    for path in _CATALOGUES:
        detail = json.loads(path.read_text(encoding="utf-8"))["detail"]
        full += [str(t).replace("{symbol}", "the Dow Jones Industrial Average") for t in detail["index"]]
    over = [q for q in full if _chip_width(q) > _ROW_WIDTH]
    assert len(over) >= 2 * 10, f"the full name should overflow most chips in each catalogue: {over}"
    assert max(_chip_width(q) for q in full) > 390


def test_the_width_table_reads_the_font():
    """The table is the font, not a guess: summed, it reads two whole strings AppKit measured
    (372.20 and 234.52 pt of text) within 1% (the sum skips kerning, which only narrows), and
    never under them by more than the rounding allows."""
    for text, measured in (
        ("How does the Dow Jones Industrial Average compare to other indexes?", 372.20),
        ("What does the Dow Jones actually measure?", 234.52),
    ):
        read = _chip_width(text) - _CHIP_PADDING
        assert measured - 0.02 <= read <= measured * 1.01, (text, read, measured)
    assert len(_CAPTION_ADVANCE) >= 95, "every printable ASCII character, at least"
    assert all(2.0 < w < 13.0 for w in _CAPTION_ADVANCE.values())
    assert _CAPTION_ADVANCE["W"] > _CAPTION_ADVANCE["n"] > _CAPTION_ADVANCE["i"]


def test_the_chip_width_check_is_the_apps_geometry():
    """`_ROW_WIDTH`, `_CHIP_PADDING` and the table's font come from this Swift. If the pill's
    font or padding, the row's inset or the oldest supported iOS moves, so must they."""
    chip = _squash(_decl_block(_code_tight(_CHAT_BAR), "struct CaydexAISuggestionChip"))
    assert chip.count("Text(") == 1 and "Image(" not in chip, "the pill holds the question alone"
    # Every modifier on the pill's text that can change its width, in order. Colour, fill and
    # stroke may change freely; a second font, `.bold()`, `.tracking`, `.kerning`, `.fontWidth`
    # or any other padding widens every pill past the measured table.
    text_mods, text_end = _chain(chip, chip.index("Text(text)") + len("Text(text)"))
    assert [(n, a) for n, a in text_mods if n not in ("foregroundColor", "foregroundStyle")] == [
        ("font", "AppTypography.caption")], text_mods
    # The text is the wrap layout's one child (its one-line width, or the row's: see
    # `test_a_chip_wider_than_its_row_wraps_there_and_the_row_grows`), and the pill is that plus
    # its padding.
    layout = chip.index("ChipTextLayout(maxWidth:textMaxWidth){Text(text)")
    assert chip.count("ChipTextLayout(") == 1 and chip[text_end] == "}", chip[layout:text_end + 40]
    mods, end = _chain(chip, text_end + 1)
    shaped = [(n, a) for n, a in mods if n not in ("background", "overlay", "contentShape")]
    assert shaped == [("padding", ".horizontal,AppSpacing.md"), ("padding", ".vertical,AppSpacing.sm"),
                      ("padding", ".vertical,AppSpacing.xxs"),
                      ("frame", "minHeight:Self.hitTargetHeight")], shaped
    assert chip[end] == "}" and _chain(chip, end + 1)[0] == [("buttonStyle", "PlainButtonStyle()")], chip[end:end + 60]
    # The text's limit is the pill's less exactly that horizontal padding: a wrapped pill is the
    # row's width, never wider.
    assert "letwidth=maxWidth-2*AppSpacing.md" in chip and "returnwidth>0?width:nil" in chip

    bar = _squash(_code_tight(_CHAT_BAR))
    assert bar.count("MarqueeChipRow(") == 1
    assert ("MarqueeChipRow(chips:suggestions,drifts:marquee,onTap:{fill(with:$0)})"
            ".padding(.horizontal,AppSpacing.lg)}") in bar, "the row's inset is AppSpacing.lg"
    body = bar[bar.index("varbody:someView{"):]
    assert body.startswith("varbody:someView{VStack(spacing:AppSpacing.sm){"), body[:80]
    assert "CaydexAISuggestionChip(text:chip,maxWidth:chipMaxWidth)" in _squash(_code_tight(_MARQUEE))

    theme = _squash(_code_tight(_THEME))
    spacing = _squash(_decl_block(_code_tight(_THEME), "struct AppSpacing"))
    # The value ends where the next declaration starts: never "12.5", "120" or "12 + x".
    assert re.search(r"staticletmd:CGFloat=12(?=static|\})", spacing), "the pill's padding is 12 pt"
    assert re.search(r"staticletlg:CGFloat=16(?=static|\})", spacing), "the row's inset is 16 pt"
    assert "staticvarcaption:Font{scaled(11,.caption2,weight:.regular)}" in theme

    targets = re.findall(r"IPHONEOS_DEPLOYMENT_TARGET = ([0-9.]+);", _PBXPROJ.read_text(encoding="utf-8"))
    assert targets, "no deployment target found: this scan has drifted"
    # iOS 16 dropped the last 320-pt iPhone (the first SE): from 16 on, 375 pt is the narrowest.
    assert min(float(t) for t in targets) >= 16.0, targets
    # iPhone only: an iPad build adds Slide Over, 320 pt wide. Re-measure the chips before adding it.
    families = re.findall(r"TARGETED_DEVICE_FAMILY = \"?([0-9,]+)\"?;", _PBXPROJ.read_text(encoding="utf-8"))
    assert families and set(families) == {"1"}, families


def _close(code: str, at: int) -> int:
    """Index of the bracket that closes the one at `at`, string literals skipped."""
    pairs, depth, i, in_str = {"(": ")", "{": "}", "[": "]"}, 0, at, False
    while i < len(code):
        c = code[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in pairs:
            depth += 1
        elif c in pairs.values():
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise AssertionError(f"no close for {code[at:at + 40]!r}")


def _directive_end(code: str, i: int) -> int:
    """Where a compile-time line starting at `i` ends once squashed ("#ifDEBUG", "#if!DEBUG",
    "#ifos(iOS)", "#if(DEBUG)", "#if!(os(iOS)&&DEBUG)", "#else", "#endif"), or -1 when none starts
    there. Read by hand, so a parenthesized condition nests: before 2026-12-22 "#if (DEBUG)" ended the
    chain, unread."""
    if code.startswith("#endif", i):
        return i + len("#endif")
    if code.startswith("#else", i) and not code.startswith("#elseif", i):
        return i + len("#else")
    m = re.match(r"#(?:if|elseif)", code[i:i + 7])
    if not m:
        return -1
    j = i + m.end()
    while True:
        while j < len(code) and code[j] == "!":
            j += 1
        if j < len(code) and code[j] == "(":
            j = _close(code, j) + 1
        else:
            word = re.match(r"\w+", code[j:j + 80])
            if not word:
                return -1
            j += word.end()
            if j < len(code) and code[j] == "(":
                j = _close(code, j) + 1
        if code.startswith(("&&", "||"), j):
            j += 2
            continue
        return j


def _chain_read(code: str, i: int) -> list:
    """`_chain`'s modifiers, refusing a chain that stopped at a compile-time line it could not read:
    everything after it would go unchecked (2026-12-22)."""
    mods, end = _chain(code, i)
    assert not code.startswith(("#if", "#else", "#endif"), end), (
        f"a compile-time line this scan cannot read: {code[end:end + 60]!r}")
    return mods


def _chain(code: str, i: int) -> tuple:
    """The modifiers chained at the top level from `i`, as (name, arguments) — `.padding(.bottom,x)`
    is ("padding", ".bottom,x") — and the index where the chain ends. A trailing closure is skipped,
    never read as a modifier, and so is a labeled one after it (`} message: { … }`). An `#if` /
    `#else` / `#endif` is read through, so every branch's modifiers are in the chain: before
    2026-12-22 the read stopped at either, and nothing after it was checked."""
    out = []
    while i < len(code):
        directive = _directive_end(code, i)
        label = re.match(r"\w+:(?=\{)", code[i:]) if i and code[i - 1] == "}" else None
        if directive != -1 or label:
            i = directive if directive != -1 else _close(code, i + label.end()) + 1
            continue
        m = re.match(r"\.(\w+)", code[i:])
        if not m:
            break
        name, i, args = m.group(1), i + m.end(), ""
        if i < len(code) and code[i] == "(":
            end = _close(code, i)
            args, i = code[i + 1:end], end + 1
        while i < len(code) and code[i] == "{":
            i = _close(code, i) + 1
        out.append((name, args))
    return out, i


def _open_brackets(code: str, at: int) -> list:
    """Every bracket still open at `at`, outermost first, string literals skipped."""
    stack, i, in_str = [], 0, False
    while i < at:
        c = code[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "({[":
            stack.append(i)
        elif c in ")}]":
            stack.pop()
        i += 1
    return stack


def _padding_edges(args: str) -> list:
    """The edges a `.padding(…)` pads: ".horizontal,8" → [".horizontal"], "[.top,.bottom],4" →
    [".top", ".bottom"], "8", "AppSpacing.md" or "" → every edge."""
    if args.startswith("["):
        return args[1:args.index("]")].split(",")
    first = args.split(",")[0]
    return [first] if first.startswith(".") else [".all"]


_INFINITE = r"(?:CGFloat)?\.(?:infinity|greatestFiniteMagnitude)\b"


def _narrowing(mods: list) -> list:
    """The modifiers that take width from what they wrap: a padding on any edge but the top or the
    bottom, a width or maximum width short of infinity, and the inset modifiers. A minimum width
    never narrows: `.frame(minWidth: 0, maxWidth: .infinity)` is the full width."""
    bad = []
    for name, args in mods:
        if name in ("safeAreaPadding", "contentMargins") and all(
                e in (".bottom", ".top", ".vertical") for e in _padding_edges(args)) and args[:1] in (".", "["):
            continue
        if name in ("safeAreaPadding", "contentMargins", "containerRelativeFrame", "scenePadding"):
            bad.append((name, args))
        elif name == "padding" and not all(e in (".bottom", ".top", ".vertical") for e in _padding_edges(args)):
            bad.append((name, args))
        elif name == "frame" and re.search(r"(?<![a-zA-Z])(?:width|idealWidth|maxWidth):(?!" + _INFINITE + ")", args):
            bad.append((name, args))
    return bad


#: The modifiers reviewed for the chip row's path (every container and holder use from a bar host
#: up to its screen, and the bar's own chain): none takes width from the row or restyles its text.
#: Any other modifier fails `_path_problems` until someone checks it and adds it here. From iOS 16 a
#: `.fontWeight`, `.tracking`, `.kerning`, `.textCase` or `.bold` on ANY of these views restyles
#: every chip inside, and the widest chip has 0.73 pt to spare; `.offset(x:)` pushes the row off the
#: screen; a custom modifier can pad. The custom ones here were read (2026-12-22):
#: `globalAudioOverlay` adds a bottom inset and overlays, `inAppBrowser` and `aiChatCover` a cover or
#: a sheet, `backSwipe` a gesture.
_REVIEWED = frozenset({
    "accessibilityElement", "accessibilityHidden", "accessibilityIdentifier", "accessibilityLabel",
    "aiChatCover", "alert", "animation", "background", "backSwipe", "confirmationDialog", "contentShape",
    "disabled", "fullScreenCover", "globalAudioOverlay", "id", "ignoresSafeArea", "inAppBrowser",
    "navigationBarBackButtonHidden",
    "navigationBarHidden", "navigationDestination", "onAppear", "onChange", "onDisappear", "onReceive",
    "opacity", "overlay", "sheet", "task", "transition", "zIndex",
    "portfolioPicker",  # the star's popup: an overlay above the whole screen, no layout or text of its own
    "chartIntervalMenu",  # the chart's "Daily" menu, the same kind of overlay
})
#: Reviewed with these arguments only: an environment value that shapes no text, a vertical offset,
#: an inset at the top or the bottom.
_REVIEWED_WITH = {
    "environment": ("\\.chartTouchRegion,", "\\.appState,", "\\.colorScheme,"),
    "offset": ("y:",),
    "safeAreaInset": ("edge:.bottom", "edge:.top"),
}


def _path_problems(mods: list) -> list:
    """What `_narrowing` refuses, and every modifier `_REVIEWED` does not cover."""
    bad = _narrowing(mods)
    for name, args in mods:
        if name in ("padding", "frame", "safeAreaPadding", "contentMargins") or (name, args) in bad:
            continue
        if name in _REVIEWED_WITH:
            if not args.startswith(_REVIEWED_WITH[name]):
                bad.append((name, args))
        elif name not in _REVIEWED:
            bad.append((name, args))
    return bad


#: Containers that lay the row out beside something or inset it (2026-12-22): on the path from a bar to
#: its screen they leave the row less than the screen's width, whatever their modifiers say. A
#: `ScrollView` only when horizontal.
_SIDE_BY_SIDE = ("HStack", "LazyHStack", "Grid", "GridRow", "LazyHGrid", "LazyVGrid", "ViewThatFits", "List",
                 "Form", "Table")


def _owner(code: str, o: int) -> tuple:
    """(the name the bracket at `o` belongs to, its arguments): ("HStack", "spacing:8") for
    `HStack(spacing:8){`, (".overlay", "") for `.overlay{`. Squashed, a closure's parameter is glued
    to it ("geometryinZStack")."""
    j, args = o, ""
    if code[o] == "{" and o and code[o - 1] == ")":
        j = _open_brackets(code, o - 1)[-1]
        args = code[j + 1:o - 1]
    m = re.search(r"\.?\w+$", code[max(0, j - 120):j])
    return (m.group(0) if m else ""), args


def _holder_problems(code: str, o: int) -> list:
    name, args = _owner(code, o)
    for side in _SIDE_BY_SIDE + ("ScrollView",):
        if re.fullmatch(r"(?:\w*in|return)?" + side, name):
            if side != "ScrollView" or ".horizontal" in args:
                return [(side, args)]
    return []


_VIEW_VAR = re.compile(r"var(\w+):someView\{$")
_VIEW_FUNC = re.compile(r"func(\w+)(?:<[^{}]*?>)?\([^{}]*\)->someView\{$")
#: What may stand glued before a view's name once the whitespace is squashed out: nothing that makes
#: it part of another name, or the keyword `in` / `return` ("tile in singleRow" is "tileinsingleRow"),
#: or `self.`.
_USE_BEFORE = r"(?:(?<![\w.])|(?<=in)|(?<=return)|(?<=self\.))"


def _placement_problems(code: str, at: int, depth: int = 0) -> list:
    """What narrows the view whose call starts at `at`, or restyles its text: the chain of every
    container that holds it and, when it sits in a `var x: some View` or a `func x() -> some View`
    other than `body`, every place `x` is shown. A view held anywhere else fails: this scan could
    not follow it (before 2026-12-22 a func holder ended the walk with no word)."""
    assert depth < 4, "the view properties call each other in a loop"
    opened = _open_brackets(code, at)
    assert opened, "the call is not inside any declaration: this scan has drifted"
    bad = []
    for o in opened:
        bad += _holder_problems(code, o)
        bad += _path_problems(_chain_read(code, _close(code, o) + 1))
    for o in reversed(opened):
        window = code[max(0, o - 400):o + 1]
        holder = _VIEW_VAR.search(window) or _VIEW_FUNC.search(window)
        if not holder:
            continue
        name = holder.group(1)
        if name == "body":
            break
        if holder.re is _VIEW_VAR:
            uses = [(m.start(), m.end()) for m in re.finditer(_USE_BEFORE + re.escape(name) + r"(?![\w:])", code)]
        else:
            uses = [(m.start(), _close(code, m.end() - 1) + 1)
                    for m in re.finditer(_USE_BEFORE + re.escape(name) + r"\(", code)]
        assert uses, f"{name} is never shown: this scan has drifted"
        for start, end in uses:
            bad += _path_problems(_chain_read(code, end))
            bad += _placement_problems(code, start, depth + 1)
        break
    else:
        raise AssertionError("the view sits in no `body`, `var x: some View` or `func x() -> some View`: "
                             "this scan cannot follow it")
    return bad


#: Every call on the marquee row's views, reviewed: none takes width from its viewport or restyles
#: the chips' text. `offset` drifts the chips and `fixedSize` lays them out at their own width;
#: `task` hands the measured width to the chips one update later (pinned below).
_MARQUEE_REVIEWED = frozenset({
    "accessibilityElement", "accessibilityHidden", "accessibilityLabel", "accessibilityScrollAction",
    "background", "clipped", "contentShape", "enumerated", "fixedSize", "frame", "offset", "onAppear",
    "onChange", "onDisappear", "onPreferenceChange", "overlay", "preference", "simultaneousGesture",
    "task",
})


def _view_calls(code: str) -> list:
    """Every call chained onto a value inside `code`'s `var x: some View` and `func x() -> some View`
    blocks: `content.offset(x: 0)` and `.frame(height: 4)` count, an argument such as
    `.animation(…)` does not."""
    calls = []
    for m in re.finditer(r"(?:var\w+:|func\w+(?:<[^{}]*?>)?\([^{}]*\)->)someView\{", code):
        block = code[m.end() - 1:_close(code, m.end() - 1) + 1]
        calls += re.findall(r"(?<=[\w)}])\.([A-Za-z_]\w*)(?=[({])", block)
    return calls


#: The chip row's own inset is the ONLY horizontal space taken from the screen.
_BAR_HOSTS = (
    (_IOS / "Views" / "Screens" / "AIChatScreen.swift", "CaydexAIChatBar("),
    (_IOS / "Views" / "Molecules" / "IndexDetailAIBar.swift", "CaydexAIChatBar("),
    (_IOS / "Views" / "Molecules" / "CommodityDetailAIBar.swift", "CaydexAIChatBar("),
    (_INDEX_VIEW, "IndexDetailAIBar("),
    (_COMMODITY_VIEW, "CommodityDetailAIBar("),
)


def _reviewed_hint(problems: list) -> str:
    return (f"{problems}: each narrows the chip row, restyles its text, or was never reviewed. One that "
            "does neither is added to _REVIEWED (or _REVIEWED_WITH, with its arguments) once read.")


def test_nothing_narrows_the_chip_row():
    """`_ROW_WIDTH` is the screen less the row's own inset. The row is the bar's first child,
    the bar keeps vertical padding only, and every screen that shows index, commodity or
    Updates chips hands the bar the full width: a horizontal padding anywhere on that path
    narrows the row under the width check. Every other modifier on the path is one reviewed for
    it (`_REVIEWED`): a text modifier on any view there restyles every chip."""
    bar = _squash(_decl_block(_code_tight(_CHAT_BAR), "struct CaydexAIChatBar"))
    start = bar.index("varbody:someView{")
    body = bar[start:_close(bar, start + len("varbody:someView")) + 1]
    row = ("varbody:someView{VStack(spacing:AppSpacing.sm){if!suggestions.isEmpty{MarqueeChipRow(chips:"
           "suggestions,drifts:marquee,onTap:{fill(with:$0)}).padding(.horizontal,AppSpacing.lg)}")
    assert body.startswith(row), body[:200]
    stack_close = _close(body, body.index("{", len("varbody:someView{")))
    mods, end = _chain(body, stack_close + 1)
    assert mods and body[end:] == "}", f"the bar's chain was not read to its end: {body[end:end + 60]}"
    assert _path_problems(mods) == [], _reviewed_hint(_path_problems(mods))

    for path, call in _BAR_HOSTS:
        code = _squash(_code_tight(path))
        assert code.count(call) == 1, (path.name, call)
        at = code.index(call) + len(call) - 1
        after = code[_close(code, at) + 1:]
        assert after.startswith("}"), (
            f"{path.name}: {call} is followed by {after[:60]!r}, not the end of its block: a modifier on "
            "it, or a view beside it, is not read by this check")
        assert _placement_problems(code, at) == [], (path.name, _reviewed_hint(_placement_problems(code, at)))

    # The row itself: one viewport the screen's full width, nothing inset inside it, and the chips
    # laid out with nothing around them.
    marquee = _squash(_code_tight(_MARQUEE))
    assert ("returnColor.clear.frame(height:max(Self.rowHeight,tileHeight)).frame(maxWidth:.infinity)"
            ".overlay(alignment:.leading){") in marquee, "the row's viewport is the full width"
    assert marquee.count(".frame(") == 2, "a second frame can narrow the row"
    for inset in (".padding(", ".safeAreaPadding(", ".contentMargins(", ".containerRelativeFrame(", ".scenePadding("):
        assert inset not in marquee, inset
    calls = _view_calls(marquee)
    assert {"frame", "offset", "accessibilityHidden"} <= set(calls), "the marquee scan has drifted"
    assert set(calls) <= _MARQUEE_REVIEWED, sorted(set(calls) - _MARQUEE_REVIEWED)
    at = marquee.index("CaydexAISuggestionChip(text:chip,maxWidth:chipMaxWidth)") + len("CaydexAISuggestionChip")
    tap = _close(marquee, at) + 1
    assert marquee[tap] == "{" and marquee[_close(marquee, tap) + 1] == "}", "the chip carries a modifier in the row"


def test_a_chip_wider_than_its_row_wraps_there_and_the_row_grows():
    """Display Zoom on a 375-pt iPhone leaves a 288-pt row, and at the default text size 62 of the
    410 shipped questions (filled) are wider than that, up to 342 pt; at the 1.4× cap 89 are wider
    than a 390-pt iPhone's 358-pt row, up to 450 pt; Bold Text adds ~4% (measured 2026-12-22 from
    the system font). Before, such a chip stayed on one line and ran past the row's edge, so no drag
    could ever show the whole question. Now its text wraps AT the row's measured width and the row
    grows to the tallest chip, so every question is read whole. The width stays the text's and
    the row's alone, never the proposal's: the marquee's loop unit needs that to settle."""
    bar = _squash(_code_tight(_CHAT_BAR))
    layout = _decl_block(_code_tight(_CHAT_BAR), "private struct ChipTextLayout: Layout")
    squashed = _squash(layout)
    # Measured at its one-line width; proposed the limit only when wider than it.
    assert ("guardletmaxWidth,text.sizeThatFits(.unspecified).width>maxWidthelse{return.unspecified}"
            "returnProposedViewSize(width:maxWidth,height:nil)") in squashed, squashed
    # Sized and placed with that one proposal, and never with the parent's.
    assert "returntext.sizeThatFits(textProposal(text))" in squashed
    assert "text.place(at:bounds.origin,anchor:.topLeading,proposal:textProposal(text))" in squashed
    rest = squashed.replace("proposal:ProposedViewSize", "").replace("proposal:textProposal(text)", "")
    assert squashed.count("proposal:ProposedViewSize") == 2 and "proposal" not in rest, (
        "the layout read the size its parent proposed")
    # The text is never cut to a line count: wrapped, it shows every line.
    chip = _squash(_decl_block(_code_tight(_CHAT_BAR), "struct CaydexAISuggestionChip"))
    assert ".lineLimit(" not in chip and ".truncationMode(" not in chip and ".minimumScaleFactor(" not in chip
    assert "varmaxWidth:CGFloat?=nil" in chip
    # The row hands each chip its own MEASURED width, and its height follows the tallest tile.
    marquee = _squash(_code_tight(_MARQUEE))
    assert "privatevarchipMaxWidth:CGFloat?{wrapWidth>0?wrapWidth:nil}" in marquee
    assert marquee.count("CaydexAISuggestionChip(text:chip,maxWidth:chipMaxWidth)") == 1
    assert "Color.clear.frame(height:max(Self.rowHeight,tileHeight))" in marquee, "a wrapped chip is clipped"
    assert ".preference(key:MarqueeTileHeightKey.self,value:proxy.size.height)" in marquee
    assert ".onPreferenceChange(MarqueeTileHeightKey.self){heightinifabs(height-tileHeight)>0.5{tileHeight=height}}" in marquee
    assert marquee.count("tileHeight=") == 1, "the tile's height is written from its measure alone"
    assert bar.count("ChipTextLayout(") == 1


def test_the_chips_wrap_one_update_after_the_row_is_measured():
    """Found 2026-12-22 on the Simulator (Caydex B, Default text size): the row is first laid out
    narrower than it ends up (252 pt, then 358 on a 390-pt iPhone). With the wrap width written
    straight from the measure, the chips wrapped and unwrapped in ONE frame, and SwiftUI drops a
    bound preference's second change in a frame for good — its own log said "Bound preference
    MarqueeTileHeightKey tried to update multiple times per frame" (and MarqueeTileWidthKey). The
    unwrap was never delivered: the row stayed a line too tall (86 px round 82-px chips) and the
    loop unit stayed the wrapped tile's, so the row jumped back mid-drag. So the chips read a
    second width, `wrapWidth`, which ONLY a task keyed on the measure writes: each new width is
    then laid out in a frame of its own, and its one change is delivered."""
    marquee = _squash(_code_tight(_MARQUEE))
    assert "@StateprivatevarwrapWidth:CGFloat=0" in marquee
    # The chips wrap at it, never at the measure itself.
    assert "privatevarchipMaxWidth:CGFloat?{wrapWidth>0?wrapWidth:nil}" in marquee
    getter = marquee.split("privatevarchipMaxWidth:CGFloat?{", 1)[1].split("}", 1)[0]
    assert "viewportWidth" not in getter, "the chips wrap in the frame that measured the row"
    # Written by exactly one thing: a task restarted by each new measure, holding that measure.
    assert ".task(id:viewportWidth){[width=viewportWidth]inwrapWidth=width}" in marquee
    assert marquee.count("wrapWidth=") == 1, "the wrap width is written outside its task"
    # The measure itself is still written by its handler alone, as on main.
    assert ".onPreferenceChange(MarqueeViewportWidthKey.self){widthinifabs(width-viewportWidth)>0.5{viewportWidth=width}}" in marquee
    assert marquee.count("viewportWidth=") == 1


def test_these_scans_are_not_vacuous():
    """The comment stripper and the arm reader must see real code. The helper's header
    explains the bug with the codes in prose, so a scan of raw text would pass on prose."""
    raw = _HELPER.read_text(encoding="utf-8")
    stripped = _strip_comments(raw)
    assert "^GSPC actually measure" in raw and "^GSPC actually measure" not in stripped
    assert len(_arms(stripped)) == 10, "3 index arms + 7 commodity arms"
    assert len(_subject_arms(stripped)) == 1, "the Dow's shorter question name"
    snippet = 'let u = "https://x/y" // a note .padding(.horizontal, 9)\nlet v = 1 // two'
    assert _strip_trailing_comments(snippet) == 'let u = "https://x/y" \nlet v = 1 ', "the strip ate a URL or kept a comment"
    in_string = 'Text("a // b").padding(.horizontal, 8) // why\nText("x\\"//y") // z'
    assert _strip_trailing_comments(in_string) == 'Text("a // b").padding(.horizontal, 8) \nText("x\\"//y") '
    # A string inside an interpolation, a raw string, a multi-line string (2026-12-22, second pass):
    # each keeps its "//", and the comment after it is still cut.
    for code, kept in (
        (r'Text("\(f("a // b"))").padding(8) // c', r'Text("\(f("a // b"))").padding(8) '),
        (r'Text("\(f("\(g("// x"))"))") // c', r'Text("\(f("\(g("// x"))"))") '),
        (r'let r = #"say "hi // there"# // c', r'let r = #"say "hi // there"# '),
        (r'let r = #"a \#(f("x // y")) b"# // c', r'let r = #"a \#(f("x // y")) b"# '),
        (r'let r = #"\"# // c', r'let r = #"\"# '),
        (r'let r = ##"a "# // b"## // c', r'let r = ##"a "# // b"## '),
        ('let m = """\nhttps://x // y\n"""\nlet v = 1 // two', 'let m = """\nhttps://x // y\n"""\nlet v = 1 '),
        ('#if DEBUG // dev\n.padding(8) // c', '#if DEBUG \n.padding(8) '),
        ('Text("open // a\nlet v = 1 // two', 'Text("open // a\nlet v = 1 '),
    ):
        assert _strip_trailing_comments(code) == kept, (code, _strip_trailing_comments(code))
    # Every `#if` form is read through (2026-12-22), and a chain never stops unread at one.
    for directive in ("#ifDEBUG", "#if!DEBUG", "#ifos(iOS)", "#if(DEBUG)", "#if!(DEBUG)", "#if!(os(iOS)&&DEBUG)",
                      "#ifcanImport(UIKit)||DEBUG"):
        read = _chain(directive + ".padding(.horizontal,8)#else.task{}#endif.id(1)", 0)[0]
        assert [n for n, _ in read] == ["padding", "task", "id"], (directive, read)
    with pytest.raises(AssertionError, match="cannot read"):
        _chain_read("#if.padding(8)#endif", 0)
    # A side-by-side container on the path is refused, a horizontal scroll too; a vertical one is not.
    def held_in(container):
        code = "structS:View{varbody:someView{" + container + "CaydexAIChatBar(a:1)" + "}" * (2 + container.count("{"))
        return _placement_problems(code, code.index("CaydexAIChatBar(") + len("CaydexAIChatBar"))
    for container in ("HStack{", "HStack(spacing:8){", "LazyVGrid(columns:c){", "List{", "xinHStack{",
                      "ScrollView(.horizontal){", "VStack{HStack{"):
        assert held_in(container) != [], container
    for container in ("VStack{", "ZStack{", "ScrollView{", "GeometryReader{geometryinZStack{", "VStack(spacing:0){"):
        assert held_in(container) == [], (container, held_in(container))
    # The chain reader sees past a labeled trailing closure and an `#if`, and the walk follows a
    # view held by a func and shown after `in`.
    chain = '.alert("x",isPresented:$y){Button("OK"){}}message:{Text("m")}#ifDEBUG.padding(.horizontal,8)#endif.task{}'
    assert [n for n, _ in _chain(chain, 0)[0]] == ["alert", "padding", "task"]
    holder = ('structS:View{varbody:someView{ForEach(xs,id:\\.self){xinrow().fontWeight(.medium)}}'
              'funcrow()->someView{VStack{CaydexAIChatBar(a:1)}.onAppear{}}}')
    at = holder.index("CaydexAIChatBar(") + len("CaydexAIChatBar")
    assert _placement_problems(holder, at) == [("fontWeight", ".medium")]
    with pytest.raises(AssertionError, match="cannot follow it"):
        _placement_problems("letv=AnyView(VStack{CaydexAIChatBar(a:1)})", len("letv=AnyView(VStack{CaydexAIChatBar"))
    # What narrows and what does not, and what was never reviewed.
    assert _narrowing([("padding", "[.top,.bottom],4"), ("padding", ".vertical,2"), ("frame", "minWidth:0,maxWidth:.infinity"),
                       ("frame", "maxWidth:CGFloat.infinity"), ("frame", "height:4"), ("safeAreaPadding", ".vertical,8"),
                       ("contentMargins", ".bottom,4,for:.scrollContent")]) == []
    assert _path_problems([("environment", "\\.appState,appState"), ("ignoresSafeArea", ".keyboard"),
                           ("safeAreaPadding", ".vertical,8"), ("contentMargins", "[.top,.bottom],4")]) == []
    assert _path_problems([("safeAreaPadding", ".horizontal,8"), ("contentMargins", "8")]) == [
        ("safeAreaPadding", ".horizontal,8"), ("contentMargins", "8")]
    narrow = [("padding", "[.top,.leading],4"), ("padding", "8"), ("padding", ""), ("frame", "maxWidth:320"),
              ("frame", "width:300"), ("safeAreaPadding", ".horizontal,8"), ("safeAreaPadding", "8"),
              ("contentMargins", "8"), ("safeAreaPadding", "AppSpacing.md")]
    assert _narrowing(narrow) == narrow
    assert _path_problems([("offset", "y:4"), ("environment", "\\.chartTouchRegion,r"), ("sheet", "item:$x"),
                           ("safeAreaInset", "edge:.bottom")]) == []
    unreviewed = [("offset", "x:4"), ("environment", "\\.legibilityWeight,.bold"), ("tracking", "0.3"),
                  ("modifier", "HorizontalInset()"), ("safeAreaInset", "edge:.leading"), ("fontWeight", ".medium")]
    assert _path_problems(unreviewed) == unreviewed
    assert _view_calls("varx:someView{Color.clear.frame(height:4).overlay{ifw>0.5{content.kerning(0.2)}}}") == [
        "frame", "overlay", "kerning"], "a number is no call"


# ── the templates read right with a lowercase subject ──────────────────────────────────────

@pytest.mark.parametrize("path", _CATALOGUES, ids=["backend", "ios_bundle"])
def test_every_index_and_commodity_template_has_its_subject_mid_sentence(path):
    """"the S&P 500" and "gold" are lowercase. A template that opened with {symbol} would
    start its question in lowercase ("the S&P 500 …"), so none may."""
    detail = json.loads(path.read_text(encoding="utf-8"))["detail"]
    for scope in ("index", "commodity"):
        templates = [str(t) for t in detail[scope]]
        assert len(templates) >= 10, f"{scope}: the pool shrank to {len(templates)}"
        for t in templates:
            assert t.count("{symbol}") == 1, t
            assert not t.lstrip().startswith("{symbol}"), t
    # "the S&P 500" and "this index" bring their own article: "the {symbol}" would read
    # "the the S&P 500". (A commodity takes one: "the {symbol} price" is "the gold price".)
    doubled = [t for t in detail["index"] if re.search(r"\b(?:the|a|an|this|that)\s+\{symbol\}", t, re.I)]
    assert doubled == [], doubled


def test_the_producers_chip_names_the_commodity_plainly(monkeypatch):
    """Filled with the commodity's name, "Who are the biggest producers behind {symbol}?" read "…behind
    gold?" (2026-12-22, second pass). Both catalogues ask "…producers of {symbol}?", and a stored row
    still holding the old wording (the pool is seeded by hand) is served in the new one."""
    from types import SimpleNamespace

    from app.services import chat_starters_service as cs

    for path in _CATALOGUES:
        commodity = json.loads(path.read_text(encoding="utf-8"))["detail"]["commodity"]
        assert "Who are the biggest producers of {symbol}?" in commodity, path.name
        assert [t for t in commodity if "producers behind" in t] == [], path.name
    rows = [{"text": t, "scope": "commodity"} for t in (
        "Who are the biggest producers behind {symbol}?", "  who are the biggest PRODUCERS behind {symbol}? ",
        "Who are the biggest producers of {symbol}?", "How cyclical is {symbol}?")]
    query = SimpleNamespace(execute=lambda: SimpleNamespace(data=rows))
    for name in ("select", "eq", "limit"):
        setattr(query, name, lambda *a, **k: query)
    monkeypatch.setattr(cs, "get_supabase", lambda: SimpleNamespace(table=lambda name: query))
    pools = cs.ChatStartersService.__new__(cs.ChatStartersService)._read_pool_rows()
    assert sorted(pools["commodity"]) == ["How cyclical is {symbol}?", "Who are the biggest producers of {symbol}?"]


def _theme_categories() -> set:
    """Every `trending_themes.category` a migration seeded or renamed a theme to: the names the live
    "What's driving {name} …?" chip fills in. A category typed in Studio is not here."""
    names: set = set()
    for path in sorted((_REPO / "backend" / "database" / "migrations").glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        for rows in re.findall(r"INSERT\s+INTO\s+public\.trending_themes\s*\(\s*slug\s*,\s*category\b[^)]*\)"
                               r"\s*VALUES(.*?);", sql, re.S | re.I):
            names |= set(re.findall(r"\(\s*'[^']*'\s*,\s*'([^']+)'", rows))
        names |= set(re.findall(r"UPDATE\s+public\.trending_themes\s+SET\s+category\s*=\s*'([^']+)'", sql, re.I))
    return names


def _server_chips() -> list:
    """The chips the server writes from the live tape (`chat_starters_service`), filled with every
    sector and theme name and the widest of each other part: the session word, a six-letter ticker
    of the widest glyph and a four-digit move. The two fixed ones too."""
    from app.integrations.fmp import FMPClient
    from app.services import chat_starters_service as cs

    whens = ["today"] + [f"on {day}" for day in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")]
    themes = _theme_categories()
    assert len(themes) >= 8 and {"Critical Minerals", "AI & Semiconductors"} <= themes, sorted(themes)
    sectors = list(FMPClient._SECTOR_ETFS)
    assert len(sectors) == 11 and "Communication Services" in sectors, sectors
    symbol, pct = "WWWWWW", "1000%"
    chips = list(cs._FIXED_TAPE_TEXTS)
    for when in whens:
        chips += [cs._HOT_SECTOR_TEMPLATE.format(name=n, direction=d, when=when)
                  for n in sectors for d in ("leading", "lagging")]
        chips += [cs._HOT_TOPIC_TEMPLATE.format(name=n, when=when) for n in sorted(themes)]
        chips += [t.format(symbol=symbol, pct=pct, when=when) for _, t in cs._HOT_TICKER_TEMPLATES]
    chips.append(cs._TRENDING_TEMPLATE.format(symbol=symbol))
    assert len(chips) >= 2 + 8 * (22 + 8 + 2) + 1, len(chips)
    # Each is a chip the server can write: its tape reading knows every one of them.
    assert [q for q in chips if not cs.is_tape_bound(q)] == [], "a template here has drifted"
    return chips


def test_the_rows_other_chips_fit_it_too():
    """The same row shows the Updates Market tab's four questions, the general starters (`global`),
    which have no subject to fill, and the server's live chips. Each must fit it too: before 2026-12-22
    the width check read only the index, commodity and named-feed chips, so a 380-pt chip in any of
    these passed; the server's own chips were never measured until the second pass (its widest,
    "Why is Communication Services lagging on Wed?", is 282.9 of the row's 343 pt)."""
    block = _decl_block(_code_tight(_CHAT_MODELS), "static func forUpdates(")
    market = re.findall(r'"((?:[^"\\\n]|\\.)*)"', block[block.index("} else {"):])
    assert len(market) == 4 and "What's driving the market today?" in market, market
    chips = list(market)
    for path in _CATALOGUES:
        pool = json.loads(path.read_text(encoding="utf-8"))["global"]
        assert isinstance(pool, list) and len(pool) >= 50, (path.name, type(pool))
        chips += [str(q) for q in pool]
    assert [q for q in chips if "{" in q or "\\(" in q] == [], "a template here would show its placeholder"
    chips += _server_chips()
    assert [q for q in chips if len(q) > _MAX_CHIP_CHARS] == []
    wide = {q: round(_chip_width(q), 1) for q in chips if _chip_width(q) > _ROW_WIDTH}
    assert wide == {}, f"wider than the chip row on a 375-pt iPhone: {wide}"


def _updates_templates() -> list:
    """The four Updates "Ask Cay AI" questions for a named feed, `\\(t)` = the subject."""
    block = _decl_block(_code_tight(_CHAT_MODELS), "static func forUpdates(")
    named = block[:block.index("} else {")]
    found = re.findall(r'"((?:[^"\\\n]|\\.)*)"', named)
    templates = [t for t in found if "\\(t)" in t]
    assert len(templates) == 4 and len(found) == 4, found
    return templates


def _deep_dive_seed() -> str:
    seeds = re.findall(r'firstMessage:\s*"(Give me a comprehensive [^"\n]*)"', _code(_INDEX_VIEW))
    assert len(seeds) == 1, seeds
    return seeds[0]


def test_every_question_a_market_screen_offers_reads_right_with_each_real_subject():
    """Filled with every subject the helper gives (not "AAPL", not "WWWWW"): the catalogue's
    index and commodity chips, the Updates questions and the index's Deep Research question.
    Each is short enough for a chip (the Deep Research one is sent, never shown as a chip),
    one Cay AI answers, and never a trade question."""
    from app.services.chat_chip_filter import is_answerable_chip
    from app.services.chat_intent import is_trade_intent

    chips, sent = [], []
    for path in _CATALOGUES:
        detail = json.loads(path.read_text(encoding="utf-8"))["detail"]
        for scope, subjects in (("index", _INDEX_SUBJECTS), ("commodity", _COMMODITY_SUBJECTS_SHIPPED)):
            chips += [str(t).replace("{symbol}", s) for t in detail[scope] for s in subjects]
    for t in _updates_templates():
        chips += [t.replace("\\(t)", s) for s in _INDEX_SUBJECTS + _COMMODITY_SUBJECTS_SHIPPED]
    seed = _deep_dive_seed()
    token = "\\(MarketSubjectName.indexQuestionSubject(indexSymbol))"
    assert token in seed
    sent += [seed.replace(token, s) for s in _INDEX_SUBJECTS]

    assert len(chips) >= 400 and len(sent) == 4, (len(chips), len(sent))
    assert "What does the Dow Jones actually measure?" in chips, "the scan drifted"
    assert [q for q in chips if len(q) > _MAX_CHIP_CHARS] == []
    wide = {q: round(_chip_width(q), 1) for q in chips if _chip_width(q) > _ROW_WIDTH}
    assert wide == {}, f"wider than the chip row on a 375-pt iPhone: {wide}"
    assert [q for q in chips if not is_answerable_chip(q)] == []
    assert [q for q in chips + sent if is_trade_intent(q)] == []
    assert [q for q in chips + sent if "^" in q or "{" in q or "\\(" in q] == []
