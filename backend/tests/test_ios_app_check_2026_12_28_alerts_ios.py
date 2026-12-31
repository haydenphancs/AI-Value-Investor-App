"""Whole-app check of 2026-12-27, "important" list: the app half of seven points.

  S6   A price alert already past its line could be saved with no word that it waits. The form
       now shows the price and says what the alert waits for, the number pad can be closed, and
       the trash asks before it deletes.
  T2   Price Alerts stood below Activity, which loads more rows each time its end comes near, so
       the section was out of reach. It stands above Activity now, three rows, the rest on demand.
       Activity can start below the first screen since, so what is new there counts as read once
       it was on the screen, not when the tab opens.
  T3e  The Activity filter chips changed places while the list loaded.
  T5   Autocorrect rewrote names as they were typed ("Akre" became "Kate").
  H1   Home and Updates drew the tab bar without the unread count.
  S1   The symbol in the detail header broke inside the word ("GOOG / L").
  S2   A fast flick could leave a stock's news list stuck at 20 or 30 of 50 stories. Its cure must
       never reveal rows while the reader is somewhere else: each reveal is a paid AI summary.

SOURCE SCANS (testing.md §3; there is no XCTest target): nothing here compiles Swift. Comments and
previews are dropped first, each check reads the ONE declaration it is about, and every guard is
broken IN MEMORY by `test_each_guard_fails_on_its_mutation`. What depends on the order of events (a
page that lands, a header that scrolls, a key that is typed) is played through, with the Swift's own
few lines run as Python (`_as_python`).
"""
from __future__ import annotations

import itertools
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from app.services.price_alert_engine import (
    KIND_ABOVE,
    KIND_BELOW,
    KIND_PERCENT,
    REPEAT_ONCE,
    evaluate_alert,
)
from app.utils.market_hours import session_phase

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"

_FILES: Dict[str, Path] = {
    "models": _IOS / "Models/NotificationModels.swift",
    "sheet": _IOS / "Views/Screens/PriceAlertsSheet.swift",
    "row": _IOS / "Views/Molecules/PriceAlertRuleRow.swift",
    "card_row": _IOS / "Views/Molecules/ActivityRow.swift",
    "stock": _IOS / "Views/Screens/TickerDetailView.swift",
    "etf": _IOS / "Views/Screens/ETFDetailView.swift",
    "coin": _IOS / "Views/Screens/CryptoDetailView.swift",
    "commodity": _IOS / "Views/Screens/CommodityDetailView.swift",
    "index": _IOS / "Views/Screens/IndexDetailView.swift",
    "etf_vm": _IOS / "ViewModels/ETFDetailViewModel.swift",
    "coin_vm": _IOS / "ViewModels/CryptoDetailViewModel.swift",
    "alerts": _IOS / "Views/Organisms/AlertsTabContent.swift",
    "events": _IOS / "Views/Organisms/AlertsEventsSection.swift",
    "tracking_vm": _IOS / "ViewModels/TrackingViewModel.swift",
    "tracking_models": _IOS / "Models/TrackingModels.swift",
    "store": _IOS / "Core/Services/PriceAlertStore.swift",
    "tab_bar": _IOS / "Views/Organisms/CustomTabBar.swift",
    "content": _IOS / "ContentView.swift",
    "home": _IOS / "Views/Screens/HomeDashboardView.swift",
    "updates": _IOS / "Views/Screens/UpdatesView.swift",
    "header": _IOS / "Views/Molecules/TickerDetailHeader.swift",
    "news": _IOS / "Views/Organisms/TickerNewsContent.swift",
    "whales": _IOS / "Views/Screens/AllWhalesView.swift",
    "new_portfolio": _IOS / "Views/Organisms/NewPortfolioSheet.swift",
    "edit_portfolio": _IOS / "Views/Organisms/EditPortfolioSheet.swift",
    "picker": _IOS / "Views/Organisms/PortfolioPickerMenu.swift",
}


# ── extraction (the same rules as test_ios_delisted_phase2.py) ───────────────


def _strip(src: str) -> str:
    """Drop `/* */` blocks and `//` comments. A `//` inside a string literal is kept."""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    out = []
    for line in src.splitlines():
        in_str = False
        cut = len(line)
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "\\" and in_str:
                i += 2
                continue
            if ch == '"':
                in_str = not in_str
            elif not in_str and line.startswith("//", i):
                cut = i
                break
            i += 1
        out.append(line[:cut])
    return "\n".join(out)


def _span(code: str, at: int, opener: str = "{", closer: str = "}") -> Tuple[int, int]:
    start = code.find(opener, at)
    if start == -1:
        raise AssertionError(f"no {opener!r} after offset {at}: this scan has drifted")
    depth = 0
    for i in range(start, len(code)):
        if code[i] == opener:
            depth += 1
        elif code[i] == closer:
            depth -= 1
            if depth == 0:
                return start, i
    raise AssertionError(f"unbalanced {opener}{closer} after offset {at}")


def _braced(code: str, decl: str) -> str:
    """The brace-matched body of the FIRST match of the regex `decl`, or an AssertionError."""
    m = re.search(decl, code)
    if not m:
        raise AssertionError(f"{decl!r} not found: this scan has drifted")
    open_, close = _span(code, m.end())
    return code[open_:close + 1]


def _drop_previews(code: str) -> str:
    out = code
    while True:
        m = re.search(r"#Preview\b", out)
        if not m:
            return out
        _, close = _span(out, m.end())
        out = out[:m.start()] + out[close + 1:]


def _flat(text: str) -> str:
    return " ".join(text.split())


def _at(text: str, token: str) -> int:
    i = text.find(token)
    assert i >= 0, f"{token!r} not found: the guarded code is gone"
    return i


def _after(text: str, token: str) -> str:
    return text[_at(text, token) + len(token):]


def _live(raw: str) -> str:
    """What ships: no comments, no previews."""
    return _drop_previews(_strip(raw))


def _chain(code: str, at: int) -> str:
    """The `.modifier(…) { … }` chain that starts at `at`, across lines."""
    i = at
    while True:
        name = re.compile(r"\s*\.\s*[A-Za-z_]\w*").match(code, i)
        if not name:
            return code[at:i]
        i = name.end()
        while True:
            group = re.compile(r"[ \t]*([({])").match(code, i)
            if not group:
                break
            opener = group.group(1)
            i = _span(code, group.start(1), opener, ")" if opener == "(" else "}")[1] + 1


def _calls(code: str, name: str) -> Iterator[Tuple[str, str, int]]:
    """(arguments, modifier chain, offset) of every `name(…)` call in `code`."""
    for m in re.finditer(rf"\b{name}\(", code):
        open_, close = _span(code, m.end() - 1, "(", ")")
        yield code[open_ + 1:close], _chain(code, close + 1), m.start()


def _sources() -> Dict[str, str]:
    out = {}
    for key, path in _FILES.items():
        if not path.exists():
            pytest.fail(f"expected file is missing: {path}")
        out[key] = path.read_text(encoding="utf-8")
    return out


# ── a little Swift, run as Python ────────────────────────────────────────────

# One statement a line, and only the forms the few functions below are made of. Anything else is no
# Python, so a function that outgrows this list fails here instead of being passed over.
_TO_PYTHON = tuple((re.compile(swift), python) for swift, python in (
    (r"^try\? await Task\.sleep\(.+\)$", "went_by = yield 'pause'"),
    (r"!Task\.isCancelled\b", "went_by"), (r"!(?=\w)", "not "),
    (r"^guard let (\w+) = (\w+), (\w+) else \{ return \}$", r"if not ((\1 := \2) is not None and \3): return"),
    (r"^guard (.+) else \{( return \})?$", lambda m: f"if not ({m[1]}):" + (" return" if m[2] else "")),
    (r"^(?:\} )?(if|else)\b(.*?) \{$", r"\1\2:"),
    (r"^Task \{ await loadAll\(\) \}$", "a_new_load()"),
    (r"^Task \{ (.+) \}$", r"\1"),
    (r"^(?:async )?let (\w+)(?:: \w+)? = ", r"\1 = "),
    (r"await notifications\.loadAndWait\(\)", "(yield 'page')"),
    (r"\bawait loadAll\(\)", "yield from loadAll()"),
    (r"\bawait ", ""),
    (r"(?<![\w)\]])\.(\w+)", r"'\1'"),                        # `.loading`
    (r"\.lowercased\(\)", ".lower()"),
    (r" && ", " and "), (r" \|\| ", " or "),
    (r"\b(activityIsInFront|rowsAboveHaveLanded|digestIsLoading)\b", r"\1()"),
    (r"\bfalse\b", "False"), (r"\btrue\b", "True"), (r"\bnil\b", "None"),
))


def _as_python(name: str, swift: str, states: Tuple[str, ...] = (), args: str = "") -> str:
    """`swift`, the body of a small function or closure, as the Python function `name`. One that
    waits is a generator: it stops at a "page" (did it land?) and at a "pause" (did it end?)."""
    lines, depth = [f"def {name}({args}):"] + [f"    global {state}" for state in states], 1
    body = re.sub(r"^\s*\w+ in\b", "", swift.strip()[1:-1])
    for line in filter(None, map(str.strip, body.splitlines())):
        depth -= line.startswith("}")
        if line != "}":
            for pattern, python in _TO_PYTHON:
                line = pattern.sub(python, line)
            lines.append("    " * depth + line)
            depth += line.endswith(":")
    return "\n".join(lines) + "\n"


def _expression(name: str, swift: str) -> str:
    return _as_python(name, "{ return " + _flat(swift) + " }")


# ── S6: the rule that is already past its line ───────────────────────────────


def _check_when_a_rule_counts_as_already_passed(src: Dict[str, str]) -> None:
    body = _flat(_braced(_live(src["models"]), r"static func alreadyPassed\("))
    assert body == (
        "{ guard let price, price.isFinite, price > 0 else { return false } "
        "switch kind { case .above: return price >= threshold "
        "case .below: return price <= threshold case .percentMove: return false } }"
    ), f"the edges must stay the server's (`evaluate_alert`), and an unknown price claims nothing: {body}"


def _check_the_row_says_what_a_passed_rule_waits_for(src: Dict[str, str]) -> None:
    body = _flat(_braced(_live(src["models"]), r"var quietReason: String\?"))
    order = [
        'guard isActive else { return "Turned off" }',
        "guard !isPausedForDelisting else { return nil }",
        "guard !hasNoLivePrice else { return nil }",
        "guard armed else {",
        "guard let knownKind = PriceAlertKind(rawValue: kind), "
        "Self.alreadyPassed(kind: knownKind, threshold: threshold, price: lastPrice) "
        "else { return nil }",
        'return knownKind == .above ? "Already at or above. Waits for a drop below, then a rise." '
        ': "Already at or below. Waits for a rise above, then a drop."',
    ]
    at = -1
    for step in order:
        nxt = body.find(step, at + 1)
        assert nxt > at, f"missing or out of order in `quietReason`: {step}"
        at = nxt
    # `alertKind` turns a kind this build does not know into "above".
    assert "alertKind" not in body


def _check_the_row_always_says_how_often(src: Dict[str, str]) -> None:
    row = _flat(_braced(_live(src["row"]), r"struct PriceAlertRuleRow: View"))
    assert (
        "subtitle: alert.quietReason ?? alert.repeatRule.label, subtitleLineLimit: nil, "
        "footnote: alert.pausedCaption ?? (alert.quietReason == nil ? nil : alert.repeatRule.label), "
    ) in row, "a rule that waits no longer says whether it comes once or once a day"


def _check_the_reason_is_never_cut(src: Dict[str, str]) -> None:
    """A card's text stops after three lines. At a larger text size that cut the reason in the
    middle ("Already at or below. Waits for a rise above, then…"). The other cards keep the limit:
    a notification's body can be long."""
    row = _flat(_braced(_live(src["row"]), r"struct PriceAlertRuleRow: View"))
    assert "subtitleLineLimit: nil," in row, "a larger text size cuts the reason again"
    card = _flat(_braced(_live(src["card_row"]), r"struct ActivityRow<Trailing: View>: View"))
    assert "var subtitleLineLimit: Int? = 3 " in card
    assert re.search(r"Text\(subtitle\)[^{]*\.lineLimit\(subtitleLineLimit\)", card), "the limit is not used"


def _check_the_form_knows_and_shows_the_price(src: Dict[str, str]) -> None:
    code = _live(src["sheet"])
    init = _flat(code[_at(code, "init(ticker:"):_at(code, "var body: some View")])
    assert "currentPrice: Double? = nil" in init and "self.currentPrice = currentPrice" in init
    shown = _flat(_braced(code, r"private var shownPrice: Double\?"))
    assert shown == (
        "{ guard let currentPrice, currentPrice.isFinite, currentPrice > 0 else { return nil } "
        "return currentPrice }"
    )
    hints = _flat(_braced(code, r"private var thresholdHints: some View"))
    assert ('if let shownPrice { Text("\\(priceIsLive ? "Current price" : "Last close"): '
            '\\(PriceAlertDTO.priceLabel(shownPrice))")'
            in hints), "with no price known, nothing may be shown in its place"
    placeholder = _flat(_braced(code, r"private var thresholdPlaceholder: String"))
    assert 'guard let shownPrice else { return "0.00" }' in placeholder
    assert "PriceAlertDTO.priceLabel(shownPrice)" in placeholder


def _check_the_form_says_what_the_alert_waits_for(src: Dict[str, str]) -> None:
    code = _live(src["sheet"])
    body = _flat(_braced(code, r"private var waitingExplanation: String\?"))
    assert (
        "guard let threshold = viewModel.parsedThreshold, PriceAlertDTO.alreadyPassed("
        "kind: viewModel.draftKind, threshold: threshold, price: shownPrice) else { return nil }"
    ) in body, body
    above, below = _after(body, "if viewModel.draftKind == .above {").split("}", 1)
    assert '"\\(subject) is already at or above \\(line). "' in above
    assert "waits until the price drops below that, then rises to it again." in above
    assert '"\\(subject) is already at or below \\(line). "' in below
    assert "waits until the price rises above that, then falls to it again." in below
    hints = _flat(_braced(code, r"private var thresholdHints: some View"))
    assert "if let waitingExplanation { Text(waitingExplanation)" in hints
    # The alert stays allowed: Add is only ever held back by the number and the two caps.
    vm = _live((_IOS / "ViewModels/PriceAlertsViewModel.swift").read_text(encoding="utf-8"))
    assert "var canSave: Bool { parsedThreshold != nil && !isSaving && !atCap && !atAccountCap }" in vm
    assert ".disabled(!viewModel.canSave)" in _braced(code, r"private var createCard: some View")


def _check_the_percent_rule_is_explained_and_the_hints_sit_under_the_field(src: Dict[str, str]) -> None:
    code = _live(src["sheet"])
    body = _flat(_braced(code, r"private var percentExplanation: String"))
    coin, rest = _after(body, 'if viewModel.assetType.lowercased() == "crypto" {').split("}", 1)
    assert "Measured over the last 24 hours. " in coin and "previous close" not in coin
    assert "Measured from the previous close. " in rest and "24 hours" not in rest
    assert " ET on a trading day, " in rest and " ET " not in coin, "a coin's rule is read all the time"
    assert body.count("the alert can come right away.") == 2
    hints = _flat(_braced(code, r"private var thresholdHints: some View"))
    assert hints.startswith("{ if viewModel.draftKind.isPercent { Text(percentExplanation)"), hints
    card = _braced(code, r"private var createCard: some View")
    field, shown, repeat = (_at(card, t) for t in ("TextField(", "thresholdHints", 'Picker("Repeat"'))
    assert field < shown < repeat, "the hint belongs directly under the field it is about"


def _form_words(sheet: str, asset: str, session_open: bool) -> Tuple[str, str]:
    """(what the form calls the price, who "is already at or above" the line), read from the Swift."""
    code = _live(sheet)
    names = {
        "viewModel": SimpleNamespace(assetType=asset, ticker="AAPL"),
        "MarketHoursUtil": SimpleNamespace(isRegularSessionOpen=lambda: session_open),
    }
    exec(_expression("price_is_live", _braced(code, r"private var priceIsLive: Bool")[1:-1]), names)
    live = names["price_is_live"]()
    label = re.search(r'priceIsLive \? "([^"]+)" : "([^"]+)"',
                      _braced(code, r"private var thresholdHints: some View"))
    subject = re.search(r'let subject = priceIsLive \? viewModel\.ticker : "([^"]+)"\n',
                        _braced(code, r"private var waitingExplanation: String\?"))
    assert label and subject, "the form has one name for the price again, whatever the market does"
    return (label.group(1), "AAPL") if live else (label.group(2), subject.group(1))


def _check_the_form_calls_a_closed_market_price_the_last_close(src: Dict[str, str]) -> None:
    """The price of a stock or a fund is the regular session's. With that session over, the page
    behind the form can show a newer after-hours price, so the form may not call its own current."""
    for asset in ("stock", "etf", "Stock", ""):
        assert _form_words(src["sheet"], asset, True) == ("Current price", "AAPL"), asset
        assert _form_words(src["sheet"], asset, False) == ("Last close", "The last close"), asset
    for asset in ("crypto", "Crypto"):
        for session_open in (True, False):
            assert _form_words(src["sheet"], asset, session_open) == ("Current price", "AAPL"), asset


REST = "..."      # no key for as long as the form waits


def _note_while_typing(sheet: str, moves: List[str], price: float, old_pause_ends_first: bool) -> List[bool]:
    """Is the amber sentence on the form after each move of a person who sets "Rises above"? A move
    is what the field holds after a key, or `REST`. The first one is there as the form opens."""
    code = _live(sheet)
    card = _braced(code, r"private var createCard: some View")
    _, field = _span(card, _at(card, "HStack("))
    # On the field, which stays: a view that comes and goes would start the pause again.
    chain = _chain(card, field + 1)
    pause = _braced(chain, r"\.task\(id: viewModel\.draftThreshold\)")
    assert "Task.sleep(for: .milliseconds(600))" in pause
    rested = re.match(r"\{ guard (.+?) else \{ return nil \} guard let threshold = viewModel\.parsedThreshold,",
                      _flat(_braced(code, r"private var waitingExplanation: String\?")))
    assert rested, "the sentence is worked out from a number that is still being typed"
    names: Dict[str, Any] = {"restedThreshold": None, "viewModel": SimpleNamespace(draftThreshold="")}
    exec(_as_python("typed", pause, ("restedThreshold",)) + _expression("rested", rested.group(1)), names)

    def ends(task: Any, finished: bool) -> None:
        with pytest.raises(StopIteration):
            task.send(finished)

    def shown() -> bool:
        text = names["viewModel"].draftThreshold
        return bool(names["rested"]() and text and _swift_already_passed(KIND_ABOVE, float(text), price))

    out: List[bool] = []
    task = None
    for move in moves:
        if move == REST:
            ends(task, True)
            out.append(shown())
            continue
        names["viewModel"].draftThreshold = move
        at_once = shown()                    # the frame of the key, before its task has begun
        older, task = task, names["typed"]()
        if older is not None and older.gi_frame is not None and old_pause_ends_first:
            ends(older, False)
        next(task)
        if older is not None and older.gi_frame is not None:
            ends(older, False)
        out.append(at_once or shown())
    return out


# (the price, the moves, is the sentence there after each)
_TYPING = [
    (345.67, ["3", "35", "350", REST], [False] * 4),                       # an ordinary target
    (104567.89, ["1", "11", "110", "1100", "11000", "110000", REST], [False] * 7),
    (345.67, ["2", "25", "250", REST], [False, False, False, True]),
    (345.67, ["250", REST], [False, True]),                                # the number was there already
    (345.67, ["3", REST, "35", "3", REST], [False, True, False, False, True]),
    (345.67, ["3", "35", "3", REST], [False, False, False, True]),
    (345.67, ["250", REST, "", REST], [False, True, False, False]),        # Add clears the field
]


def _check_the_note_waits_for_a_pause_in_the_typing(src: Dict[str, str]) -> None:
    for price, moves, expected in _TYPING:
        for old_first in (True, False):
            shown = _note_while_typing(src["sheet"], moves, price, old_first)
            assert shown == expected, f"typing {moves} at {price}: the sentence was there {shown}"


def _check_the_screens_pass_the_price_they_show(src: Dict[str, str]) -> None:
    wanted = {
        "stock": "currentPrice: viewModel.tickerData?.currentPrice ?? viewModel.coreData?.currentPrice",
        # Read in the view model: these views may not touch the fast slice themselves
        # (test_ios_detail_fast_core_guards).
        "etf": "currentPrice: viewModel.alertFormPrice",
        "coin": "currentPrice: viewModel.alertFormPrice",
    }
    for key, argument in wanted.items():
        calls = [_flat(args) for args, _, _ in _calls(_live(src[key]), "PriceAlertsSheet")]
        assert len(calls) == 1, f"{key}: {len(calls)} calls of the form"
        assert argument in calls[0], f"{key} opens the form without the price on its screen: {calls[0]}"
    # A coin's price is never a "last close", and its rules are kept apart from a share of the same letters.
    for key, opened in (("stock", 'ticker: tickerSymbol, assetType: "stock"'),
                        ("etf", 'ticker: etfSymbol, assetType: "etf"'),
                        ("coin", 'ticker: cryptoSymbol, assetType: "crypto"'),
                        ("commodity", 'ticker: commoditySymbol, assetType: "commodity"'),
                        ("index", 'ticker: indexSymbol, assetType: "index"')):
        calls = [_flat(args) for args, _, _ in _calls(_live(src[key]), "PriceAlertsSheet")]
        assert len(calls) == 1 and calls[0].lstrip("( ").startswith(opened), f"{key}: {calls}"
    for key, full in (("etf_vm", "etfData"), ("coin_vm", "cryptoData")):
        price = _flat(_braced(_live(src[key]), r"var alertFormPrice: Double\?"))
        assert price == f"{{ {full}?.currentPrice ?? coreData?.currentPrice }}", (
            f"{key}: the header shows the fast answer's price while the full one loads, or after it "
            f"failed, and the form must know the same: {price}"
        )


def _check_the_number_pad_can_be_closed(src: Dict[str, str]) -> None:
    code = _live(src["sheet"])
    fields = list(_calls(code, "TextField"))
    assert len(fields) == 1
    assert ".focused($isThresholdFocused)" in fields[0][1]
    # The placeholder is a number, so VoiceOver needs a name for the field.
    assert '.accessibilityLabel(viewModel.draftKind.isPercent ? "Percent" : "Price")' in fields[0][1]
    body = _braced(code, r"var body: some View")
    _, end = _span(body, _at(body, "ScrollView("))
    assert ".scrollDismissesKeyboard(.interactively)" in _chain(body, end + 1)
    bar = _flat(_braced(body, r"ToolbarItemGroup\(placement: \.keyboard\)"))
    assert "Button { isThresholdFocused = false }" in bar
    assert '.accessibilityLabel("Hide keyboard")' in bar
    card = _flat(_braced(code, r"private var createCard: some View"))
    assert "Button { isThresholdFocused = false Task {" in card, (
        "Add leaves the number pad open over the alert it just made"
    )


def _check_the_trash_asks_first(src: Dict[str, str]) -> None:
    code = _live(src["row"])
    struct = _braced(code, r"struct PriceAlertRuleRow: View")
    # Declared once, and run once: from the question's own button.
    uses = [m.start() for m in re.finditer(r"\bonDelete\b", struct)]
    assert len(uses) == 2, "`onDelete` may run only from the question"
    question = _after(struct, '.alert("Delete this alert?", isPresented: $asksBeforeDeleting)')
    buttons = _flat(question[:_at(question, "message:")])
    assert 'Button("Cancel", role: .cancel) {}' in buttons
    assert 'Button("Delete", role: .destructive, action: onDelete)' in buttons
    assert 'Text("\\(alert.ticker) · \\(alert.summary)")' in _braced(question, r"message:"), (
        "the question must name the alert it deletes"
    )
    controls = _flat(_braced(struct, r"private var trailingControls: some View"))
    assert "Button { asksBeforeDeleting = true } label: {" in controls
    assert ".frame(width: HitSlop.minimumTarget, height: HitSlop.minimumTarget) .contentShape(Rectangle())" in controls
    # A push or widget tap opens behind a question that stays up (test_ios_widget_deep_links).
    assert ".onPresentationReset { asksBeforeDeleting = false }" in _flat(struct)


# ── T2: the price alerts above Activity ──────────────────────────────────────


def _check_the_price_alerts_stand_above_activity(src: Dict[str, str]) -> None:
    body = _braced(_live(src["alerts"]), r"var body: some View")
    assert body.count("LazyVStack") == 1
    stack = _flat(_braced(body, r"LazyVStack\("))
    assert stack == (
        "{ upcomingSection() priceAlertsSection() .id(Self.priceAlertsAnchor) activitySection() }"
    ), f"Activity loads more rows as its end comes near, so nothing may stand below it: {stack}"


def _check_a_long_list_of_price_alerts_opens_on_demand(src: Dict[str, str]) -> None:
    code = _live(src["alerts"])
    assert "private static let closedPriceAlertCount = 3" in code
    assert "@State private var showsAllPriceAlerts = false" in code
    shown = _flat(_braced(code, r"private var shownPriceAlerts: \[PriceAlertDTO\]"))
    assert shown == (
        "{ guard !showsAllPriceAlerts else { return priceAlerts.alerts } "
        "return Array(priceAlerts.alerts.prefix(Self.closedPriceAlertCount)) }"
    )
    section = _flat(_braced(code, r"private func priceAlertsSection\(\) -> some View"))
    assert section.count("ForEach(") == 1 and "ForEach(shownPriceAlerts) { rule in" in section
    # At three or fewer the button would open nothing.
    assert ("if priceAlerts.alerts.count > Self.closedPriceAlertCount { priceAlertsFoldButton"
            in section), "the button must stand exactly when a row is hidden"
    button = _flat(_braced(code, r"private var priceAlertsFoldButton: some View"))
    assert ('Text(showsAllPriceAlerts ? "Show less" : '
            '"See all \\(priceAlerts.alerts.count) price alerts")') in button
    assert "if showsAllPriceAlerts { didFoldPriceAlerts = true } showsAllPriceAlerts.toggle()" in button
    assert "minHeight: HitSlop.minimumTarget" in button and ".contentShape(Rectangle())" in button


def _check_folding_brings_the_reader_back(src: Dict[str, str]) -> None:
    body = _flat(_braced(_live(src["alerts"]), r"var body: some View"))
    assert (
        ".onChange(of: didFoldPriceAlerts) { _, didFold in guard didFold else { return } "
        "withAnimation { proxy.scrollTo(Self.priceAlertsAnchor, anchor: .top) } "
        "didFoldPriceAlerts = false }"
    ) in body, "after a fold the reader stands in the middle of Activity"


def _check_the_next_account_starts_closed(src: Dict[str, str]) -> None:
    reset = _flat(_braced(_live(src["alerts"]), r"\.reloadOnIdentityChange"))
    for line in ("showsAllPriceAlerts = false", "activityChipOrder = []", "waitingPageUnread = nil"):
        # Before the way out, too: a tab that is not in front resets and returns.
        assert _at(reset, line) < _at(reset, "guard isActive"), f"{line!r} is reset too late"


def _check_the_caption_counts_the_active_alerts(src: Dict[str, str]) -> None:
    section = _flat(_braced(_live(src["alerts"]), r"private func priceAlertsSection\(\) -> some View"))
    assert (
        'Text("\\(priceAlerts.activeCount()) active. You can have up to \\(priceAlerts.maxPerUser).")'
    ) in section, "under three rows of a longer list, \"3 of 20 alerts\" read as how many are shown"


def _check_the_rows_above_load_beside_the_inbox(src: Dict[str, str]) -> None:
    code = _live(src["alerts"])
    for name, loads in (("loadAll", ("priceAlerts.loadIfStale()",)),
                        ("refreshAll", ("priceAlerts.load()", "trackingViewModel.refresh()"))):
        body = _flat(_braced(code, rf"private func {name}\(\) async"))
        inbox = _at(body, "if await notifications.loadAndWait()")
        for load in loads:
            begun = re.search(rf"async let (\w+): Void = {re.escape(load)}", body)
            assert begun and begun.start() < inbox < body.find(f"await {begun[1]}", inbox), (
                f"{name}: {load} after the inbox pushes down the activity rows being read")


def _check_a_load_without_rows_is_a_first_load(src: Dict[str, str]) -> None:
    """`_AlertsTab` counts on it: a failure or a refusal is over when the next load begins."""
    body = _flat(_braced(_live(src["store"]), r"private func performLoad\(\) async"))
    assert body.startswith("{ if state != .loaded { state = .loading } let generation = mutationGeneration "), (
        "the notice of the last failure passes for rows that have taken their places")


def _check_the_digest_says_when_it_is_loading(src: Dict[str, str]) -> None:
    """Its cards stand above Activity too. Until they came, "Nothing scheduled" is not known."""
    load = _flat(_braced(_live(src["tracking_vm"]), r"private func performLoad\(\) async"))
    assert _at(load, "isLoading = true") < _at(load, "async let")
    assert _at(load, "await (feedTask, portfoliosTask)") < _at(load, "hasAttemptedLoad = true") < load.rindex(
        "isLoading = false"), "the digest counts as landed before its answer"
    section = _flat(_braced(_live(src["alerts"]), r"private func upcomingSection\(\) -> some View"))
    assert "isLoading: digestIsLoading || trackingViewModel.isAskingForUpcoming," in section
    body = _flat(_braced(_live(src["events"]), r"var body: some View"))
    assert "if alerts.isEmpty && isLoading { ProgressView()" in body
    assert _at(body, "if alerts.isEmpty && isLoading {") < _at(body, "else if alerts.isEmpty { InlineRetryNotice(")


def _check_the_digest_says_when_it_has_no_answer(src: Dict[str, str]) -> None:
    """No answer, or half of one, is not "Nothing scheduled for what you track"."""
    body = _flat(_braced(_live(src["events"]), r"var body: some View"))
    assert (_at(body, "if alerts.isEmpty && isLoading {") < _at(body, "else if alerts.isEmpty, let problem { problem ")
            < _at(body, "else if alerts.isEmpty { InlineRetryNotice( message: emptyMessage,"))
    code = _live(src["alerts"])
    assert "problem: digestProblem," in _flat(_braced(code, r"private func upcomingSection\(\) -> some View"))
    shown = _flat(_braced(code, r"private var digestProblem: InlineRetryNotice\?"))
    away = _at(shown, "if trackingViewModel.assetsIsReconnecting { return InlineRetryNotice( "
                      'message: "Reconnecting your account…",')
    out = _at(shown, "if trackingViewModel.assetsRequiresSignIn { return InlineRetryNotice( "
                     'message: "Sign in to see what\'s coming up for the stocks you track.",')
    failed = _at(shown, "return trackingViewModel.digestProblem.map { message in InlineRetryNotice("
                        "message: message) { Task { await trackingViewModel.refresh() } } }")
    assert away < out < failed, "a person who is signed in is asked to sign in, or a refusal is called a failure"
    model = _live(src["tracking_vm"])
    assert _flat(_braced(model, r"var digestProblem: String\?")) == (
        "{ if hasLiveHoldings && lastFeedKnewUpcoming { return nil } "
        "return (hasLiveHoldings ? nil : holdingsErrorMessage) ?? \"We couldn't load what's coming up.\" }")
    # The re-ask that waits is the task itself, so none of the ways it ends can leave a spinner.
    assert _flat(_braced(model, r"private var feedCatchUpTask: Task<Void, Never>\?")) == (
        "{ didSet { let isWaiting: Bool = feedCatchUpTask != nil "
        "if isAskingForTheRest != isWaiting { isAskingForTheRest = isWaiting } } }")
    assert "@Published private(set) var isAskingForTheRest = false" in model
    assert len(re.findall(r"\bisAskingForTheRest = ", _flat(model))) == 2, "written in one place only"
    # The re-ask is for the whole feed. A line that is late says nothing about what is scheduled.
    assert "var isAskingForUpcoming: Bool { isAskingForTheRest && !lastFeedKnewUpcoming }" in _flat(model)
    load = _flat(_braced(model, r"private func loadTrackingFeed\(\) async -> Bool"))
    assert "self.hasLiveFeed = true self.lastFeedKnewUpcoming = feed.upcomingKnown ?? feedComplete " in load
    assert len(re.findall(r"\blastFeedKnewUpcoming = ", _flat(model))) == 2, "set by an answer only"
    assert "let upcomingKnown: Bool?" in _flat(_braced(_live(src["tracking_models"]), r"struct TrackingFeedResponse"))


def _check_the_doors_of_a_visit(src: Dict[str, str]) -> None:
    """What `_AlertsTab` takes for granted: who loads the tab again, and how long it looks."""
    code = _live(src["alerts"])
    body = _flat(_braced(code, r"var body: some View"))
    for door in (
        ".refreshable { await refreshAll() }",
        ".task(id: isActiveTab) { guard isActiveTab else { return } await loadAll() }",
        "for: UIApplication.didBecomeActiveNotification ) ) { _ in guard isActiveTab else { return } "
        "Task { await loadAll() } }",
        ".onChange(of: appState.auth.status) { _, status in "
        "guard status == .authenticated, isAuthBlocked else { return } Task { await loadAll() } }",
    ):
        assert door in body, f"nothing loads the tab again here: {door}"
    settle = _flat(_braced(code, r"\.task\(id: rowsAboveHaveLanded\)"))
    assert "try? await Task.sleep(for: .milliseconds(300))" in settle, "the rows need a moment to move"


# ── T2: what is new counts as read once it was on the screen ─────────────────


class _AlertsTab:
    """The tab's own few lines of Swift, with what SwiftUI does around them: the header reports when
    it comes on or leaves the screen, and only then; a task ends when its id changes, and it keeps
    the `isActiveTab` it began with."""

    def __init__(self, raw: str) -> None:
        view = _braced(_live(raw), r"struct AlertsTabContent: View")
        bars = [chain for _, chain, _ in _calls(view, "ActivityFilterBar")]
        tasks = [(m.group(1), _braced(view[m.start():], r"\.task\(id: [^\n]+\)"))
                 for m in re.finditer(r"\.task\(id: ([^\n]+)\) \{", view)]
        settles = [task for task in tasks if "readWaitingPage()" in task[1]]
        assert len(bars) == len(settles) == 1, "Activity has one header, looked at once more after a pause"
        flags = re.findall(r"@State private var (\w+) = (true|false)", view)
        states = tuple(name for name, _ in flags) + ("waitingPageUnread", "activityChipOrder")

        self.marks = 0
        self.unread, self.listed = {"the new one"}, set()        # on the server, and in the rows
        self.waiting: Dict[str, Tuple[Any, bool]] = {}
        self.digest = SimpleNamespace(hasLiveHoldings=True, hasAttemptedLoad=True, isLoading=False,
                                      refresh=self._ask_for_the_digest)
        self.names: Dict[str, Any] = {name: value == "true" for name, value in flags}
        self.names.update(
            waitingPageUnread=None, isActiveTab=True, Analytics=MagicMock(), trackingViewModel=self.digest,
            priceAlerts=MagicMock(state="loading"), notifications=MagicMock(unreadCount=0),
            appState=MagicMock(unreadNotificationCount=1), a_new_load=self.open)
        self.names["notifications"].markAllReadOnView.side_effect = self._mark
        self.names["priceAlerts"].reset.side_effect = lambda: self._price_alerts("loading")
        for load in ("load", "loadIfStale"):
            getattr(self.names["priceAlerts"], load).side_effect = self._ask_for_price_alerts
        code = [_as_python(name, _braced(view, rf"private func {name}\(\)"), states)
                for name in ("loadAll", "refreshAll", "readWaitingPage")]
        code += [
            _as_python("header", _braced(bars[0], r"\.onScrollVisibilityChange\(threshold: 0\.5\)"),
                       states, "visible"),
            _as_python("header_left_the_list", _braced(bars[0], r"\.onDisappear"), states),
            _as_python("another_account", _braced(view, r"\.reloadOnIdentityChange"), states, "isActive"),
            _as_python("settle", settles[0][1], states),
            _expression("settle_id", settles[0][0]),
        ]
        code += [_expression(name, _braced(view, rf"private var {name}: Bool")[1:-1])
                 for name in ("digestIsLoading", "rowsAboveHaveLanded", "activityIsInFront")]
        exec("\n".join(code), self.names)
        self.settle_id: Optional[bool] = None

    def _mark(self) -> None:
        # The server marks every alert it has, not the rows of the list.
        assert self.unread <= self.listed, "an alert the list does not show is marked read"
        self.marks += 1
        self.unread.clear()
        self.count()

    def _price_alerts(self, state: str) -> None:
        self.names["priceAlerts"].state = state

    def _ask_for_price_alerts(self) -> None:           # `_check_a_load_without_rows_is_a_first_load`
        if self.names["priceAlerts"].state != "loaded":
            self._price_alerts("loading")

    def _ask_for_the_digest(self) -> None:             # `_check_the_digest_says_when_it_is_loading`
        self.digest.isLoading = True

    def _digest(self, landed: bool) -> None:
        vars(self.digest).update(hasLiveHoldings=landed, hasAttemptedLoad=True, isLoading=False)
        self._new_ids()

    def _go_on(self, task: Tuple[Any, bool], answer: Optional[bool]) -> None:
        run, was_in_front = task
        now, self.names["isActiveTab"] = self.names["isActiveTab"], was_in_front
        try:
            self.waiting[run.send(answer)] = task
        except StopIteration:
            pass
        self.names["isActiveTab"] = now

    def _start(self, name: str, *args: Any) -> None:
        run = self.names[name](*args)
        if run is not None:
            self._go_on((run, self.names["isActiveTab"]), None)

    def _answer(self, waits_for: str, answer: bool) -> None:
        if waits_for in self.waiting:
            self._go_on(self.waiting.pop(waits_for), answer)

    def _load(self, name: str, *args: Any) -> None:
        older = self.waiting.pop("page", None)       # a new load replaces it, and it answers false
        self._start(name, *args)
        if older:
            self._go_on(older, False)
        self._new_ids()

    def _new_ids(self) -> None:
        wanted = self.names["settle_id"]()
        if wanted != self.settle_id:
            self.settle_id = wanted
            self._answer("pause", False)
            self._start("settle")

    # What can happen, in the words of `_VISITS`.
    def known(self): self._price_alerts("loaded")                      # from an earlier visit
    def open(self): self._load("loadAll")
    def reload(self): self._load("loadAll")            # back in the app, a retry, a healed session
    def pull(self): self._load("refreshAll")
    def fails(self): self._answer("page", False)
    def pause(self): self._answer("pause", True)
    def seen(self): self._start("header", True)
    def gone(self): self._start("header", False)
    def dropped(self): self._start("header_left_the_list")

    def page(self):
        self.listed = set(self.unread)
        self.count()
        self._answer("page", True)

    def alert(self):                                   # a push comes in: the badge knows, the rows do not
        self.unread.add(f"one more, {len(self.unread)}")
        self.names["appState"].unreadNotificationCount = len(self.unread)

    def count(self):                                   # a page and a mark say it; the app also asks for it alone
        for name, count in (("notifications", "unreadCount"), ("appState", "unreadNotificationCount")):
            setattr(self.names[name], count, len(self.unread))

    def alerts(self):                                  # they land, and Activity stays on the screen
        self._price_alerts("loaded")
        self._new_ids()

    def push(self):                                    # they land, and Activity goes below the fold
        self.alerts()
        self.gone()

    def failed(self):                                  # one line in their place, and Activity stays
        self._price_alerts("error")
        self._new_ids()

    def refused(self):                                 # the same, while the session heals
        self._price_alerts("reconnecting")
        self._new_ids()

    def cold(self):                                    # Tracking opens on Alerts: no digest card yet
        vars(self.digest).update(hasLiveHoldings=False, hasAttemptedLoad=False)

    def cards(self): self._digest(True)                # they land above Activity
    def nocards(self): self._digest(False)             # the digest cannot be loaded

    def leave(self):
        self.names["isActiveTab"] = False
        self._answer("page", False)                    # the visit is over (`loadAndWait`)
        self._new_ids()

    def back(self):
        self.names["isActiveTab"] = True
        self._load("loadAll")

    def account(self): self._load("another_account", self.names["isActiveTab"])


# What happens in a visit, and how often everything is marked read.
_VISITS = {
    # Three price alerts fill the first screen. The new alert is below it, and stays new.
    "open push page pause leave": 0,
    "open page push pause leave": 0,
    # While they load there is only a spinner: Activity is on the screen for a moment.
    "open seen push pause page": 0,
    "open seen page push pause": 0,
    "open seen pause page push pause": 0,
    # Both answers come at once: the page is in before the header has moved.
    "open seen alerts page gone pause": 0,
    # Scrolled to: read then, once.
    "open push page pause seen": 1,
    "open push page pause seen gone seen page": 1,              # nor is the list asked for again
    "open push page seen pause": 1,
    "open push pause seen page gone": 1,
    # Few price alerts: Activity stays where it is, so no event says it is there.
    "open seen alerts page pause": 1,
    "open seen page alerts pause": 1,
    "open seen alerts pause page": 1,
    "open seen alerts page leave pause": 0,
    # The price alerts could not be loaded: one line stands there, and Activity under it is read.
    "open seen failed pause page": 1,
    "open seen refused page pause": 1,
    # The next load may bring them, so it is waited for like the first: a retry, back in the app,
    # a healed session, a pull.
    "open seen failed pause fails reload page push pause": 0,
    "open seen failed pause fails reload page push pause seen": 1,
    "open seen refused pause fails reload page push pause": 0,
    "open seen failed pause fails pull page push pause": 0,
    "open seen failed pause page reload page push pause": 1,
    "open seen failed pause fails reload page alerts pause": 1,
    "open seen failed pause fails reload page failed pause": 1,         # not unread for ever
    # The cards of the digest stand above Activity too.
    "cold known open seen page pause cards gone pause": 0,
    "cold known open seen page pause cards gone pause seen": 1,
    "cold known open seen page pause cards pause": 1,
    "cold known open seen page nocards pause": 1,
    "cold known open seen page cards leave pause": 0,
    "cold known open seen nocards pause fails pull page cards gone pause": 0,
    "known open seen page pause pull cards page": 2,                    # known: nothing to wait for
    # A later visit knows the price alerts already.
    "known open seen pause page": 1,
    "known open seen page pause": 1,
    "known open seen pause page leave back pause page": 2,      # still on the screen: no event again
    "known open seen pause page gone leave back pause page": 1,
    "known open pause page leave back pause page": 0,
    "known open pause page leave seen pause": 0,                # the layout can move on a hidden tab
    "known open pause leave seen reload page pause": 0,         # a session heals behind another tab
    # On the screen before the page came, and not since: its rows were never there.
    "known open seen pause gone page": 0,
    "known open seen pause gone page seen": 1,
    # A page that fails brought nothing to read. Its retry stands under the header.
    "known open seen pause fails": 0,
    "known open pause fails seen": 0,
    "known open seen pause fails reload page": 1,
    # Back in the app, or a pull, while Activity is out of sight: what is new stays new.
    "known open seen pause page gone reload page": 1,
    "known open seen pause page gone reload page seen": 2,
    "known open seen pause page gone pull page": 1,
    "known open seen pause page pull page": 2,
    "known open pause page pull page seen": 1,
    "known open seen pause reload page": 1,
    "known open pause page reload seen page": 1,                # for the page that comes, not before
    "known open pause page pull seen page": 1,
    # An alert that comes in while a page waits is not in its rows: they are read again first.
    "known open pause page alert seen": 0,
    "known open pause page alert seen page": 1,
    "known open pause page alert count seen page": 1,           # the count alone was asked for
    "open seen page alert alerts pause page": 1,
    # "See all" pushes the header out of the list, which may come without a last event.
    "known open seen pause page dropped reload page": 1,
    # Another account signs in: here in front, then behind another tab.
    "known open pause page account seen pause": 0,
    "known open pause page account seen page push pause": 0,
    "known open pause page account seen alerts page pause": 1,
    "known open pause page leave account seen": 0,
}


def _marks(raw: str, visit: str) -> int:
    tab = _AlertsTab(raw)
    for step in visit.split():
        getattr(tab, step)()
    return tab.marks


def _check_what_is_new_is_read_once_it_was_on_the_screen(src: Dict[str, str]) -> None:
    for visit, expected in _VISITS.items():
        marks = _marks(src["alerts"], visit)
        assert marks == expected, f"{visit!r}: marked everything read {marks} times, not {expected}"


# ── T3e: the filter chips keep their places ──────────────────────────────────


def _check_the_chip_rule(src: Dict[str, str]) -> None:
    body = _flat(_braced(_live(src["models"]), r"static func keepingPlaces\("))
    assert body == (
        "{ shown.filter { available.contains($0) } + available.filter { !shown.contains($0) } }"
    ), "the port in `test_a_chip_keeps_its_place` no longer matches the Swift"


def _check_the_chips_are_drawn_in_their_kept_places(src: Dict[str, str]) -> None:
    code = _live(src["alerts"])
    body = _flat(_braced(code, r"private func activitySection\(\) -> some View"))
    kept = "let chips = ActivityFilter.keepingPlaces(activityChipOrder, available: available)"
    assert kept in body
    bar = list(_calls(body, "ActivityFilterBar"))
    assert len(bar) == 1 and "available: chips," in bar[0][0], "the bar draws the fixed order again"
    assert ".onAppear { keepPlaces(of: chips) }" in bar[0][1]
    assert ".onChange(of: chips) { _, shown in keepPlaces(of: shown) }" in bar[0][1]
    keep = _flat(_braced(code, r"private func keepPlaces\(of chips: \[ActivityFilter\]\)"))
    # One chip is not drawn, so its place was never on screen.
    assert keep == "{ if chips.count >= 2 { activityChipOrder = chips } }"
    # What the list shows is still decided by what is available, never by the kept order.
    assert "activityFilters.wrappedValue.intersection(available)" in body


# ── H1: the badge on every tab ───────────────────────────────────────────────


def _check_the_tab_bar_count_has_no_default(src: Dict[str, str]) -> None:
    struct = _braced(_live(src["tab_bar"]), r"struct CustomTabBar: View")
    declared = re.findall(r"var unreadNotifications: Int([^\n]*)", struct)
    assert declared == [""], f"a default lets a tab forget the count in silence: {declared}"


def _tab_bars_without_the_count(files: Dict[str, str]) -> Tuple[int, List[str]]:
    seen, wrong = 0, []
    for name, raw in files.items():
        if "CustomTabBar(" not in raw:
            continue
        for args, _, _ in _calls(_live(raw), "CustomTabBar"):
            seen += 1
            if "unreadNotifications: appState.unreadNotificationCount" not in _flat(args):
                wrong.append(f"{name}: CustomTabBar({_flat(args)})")
    return seen, wrong


def _check_every_tab_bar_shows_the_count(src: Dict[str, str]) -> None:
    seen, wrong = _tab_bars_without_the_count({k: src[k] for k in ("content", "home", "updates")})
    assert not wrong, f"no unread badge on: {wrong}"
    assert seen >= 6, f"only {seen} tab bars found: this scan has drifted"


# ── S1: the symbol stays in one piece ────────────────────────────────────────


def _check_the_header_symbol_cannot_break(src: Dict[str, str]) -> None:
    struct = _braced(_live(src["header"]), r"struct TickerDetailHeader: View")
    labels = _braced(struct, r"private var symbolThenPrice: some View")
    for text in ("tickerSymbol", "price"):
        chains = [chain for args, chain, _ in _calls(labels, "Text") if args == text]
        assert len(chains) == 1, f"Text({text}) is drawn {len(chains)} times"
        assert ".lineLimit(1)" in chains[0] and ".minimumScaleFactor(0.75)" in chains[0], (
            f"Text({text}) may wrap or be cut"
        )
    fits = _flat(_braced(struct, r"private var symbolAndPrice: some View"))
    assert fits == (
        "{ ViewThatFits(in: .horizontal) { "
        "HStack(spacing: AppSpacing.xs) { symbolThenPrice } "
        "VStack(alignment: .leading, spacing: 0) { symbolThenPrice } } }"
    ), f"side by side while both fit, else the price goes under the symbol: {fits}"
    body = _braced(struct, r"var body: some View")
    assert body.count("symbolAndPrice") == 1
    assert "Text(tickerSymbol)" not in body and "Text(price)" not in body


# ── S2: the end of the news list ─────────────────────────────────────────────


def _end_row_and_stack(src: Dict[str, str]) -> Tuple[str, str]:
    """(the end row's modifiers, the outer lazy stack's modifiers)."""
    body = _braced(_live(src["news"]), r"var body: some View")
    open_, close = _span(body, _at(body, "LazyVStack("))
    row = _braced(body[open_:close + 1], r"\} else if hasMoreNews ")
    assert "Color.clear" in row
    return _flat(row), _flat(_chain(body, close + 1))


def _check_the_end_row_asks_only_while_it_is_visible(src: Dict[str, str]) -> None:
    row, _ = _end_row_and_stack(src)
    assert (
        ".onScrollVisibilityChange(threshold: 0.01) { visible in endIsVisible = visible "
        "if visible { onLoadMore?() } }"
    ) in row, row
    # A lazy stack draws rows ahead of the screen, so "appeared" is not "seen".
    assert ".onAppear" not in row
    assert ".onDisappear { endIsVisible = false }" in row, (
        "a row pushed out by new stories would count as visible for ever, and every reveal "
        "would start the next one"
    )
    assert ".id(" not in row


def _check_a_refused_ask_is_repeated_only_at_the_end(src: Dict[str, str]) -> None:
    code = _live(src["news"])
    row, stack = _end_row_and_stack(src)
    assert ".onChange(of: loadMoreToken) { askAgainAtTheEnd() }" in stack
    assert ".onChange(of: isLoading) { _, loading in if !loading { askAgainAtTheEnd() } }" in stack
    assert "loadMoreToken" not in row, "the end row leaves the stack with every page"
    again = _flat(_braced(code, r"private func askAgainAtTheEnd\(\)"))
    assert again == "{ guard endIsVisible else { return } onLoadMore?() }", (
        "each reveal is a paid AI summary: none while the reader is somewhere else"
    )
    # Two places ask, no third one without the check.
    struct = _braced(code, r"struct TickerNewsContent: View")
    assert struct.count("onLoadMore?()") == 2
    assert "@State private var endIsVisible = false" in struct


# ── T5: names are not dictionary words ───────────────────────────────────────


def _check_the_name_fields_keep_what_is_typed(src: Dict[str, str]) -> None:
    for key, title in (("whales", '"Search whales..."'), ("new_portfolio", '"Portfolio name"'),
                       ("edit_portfolio", '"Portfolio name"'), ("picker", '"Portfolio name"')):
        chains = [c for args, c, _ in _calls(_live(src[key]), "TextField") if args.startswith(title)]
        assert len(chains) == 1, f"{key}: {len(chains)} fields named {title}"
        assert ".autocorrectionDisabled()" in chains[0], f"{key}: autocorrect rewrites the name"
        # A portfolio name keeps its capital letter; a search does not need one.
        assert (".textInputAutocapitalization(.never)" in chains[0]) == (key == "whales"), key


GUARDS: Dict[str, Callable[[Dict[str, str]], None]] = {
    "passed_rule": _check_when_a_rule_counts_as_already_passed,
    "row_reason": _check_the_row_says_what_a_passed_rule_waits_for,
    "row_repeat": _check_the_row_always_says_how_often,
    "row_whole": _check_the_reason_is_never_cut,
    "form_price": _check_the_form_knows_and_shows_the_price,
    "form_last_close": _check_the_form_calls_a_closed_market_price_the_last_close,
    "form_waits": _check_the_form_says_what_the_alert_waits_for,
    "form_pause": _check_the_note_waits_for_a_pause_in_the_typing,
    "form_percent": _check_the_percent_rule_is_explained_and_the_hints_sit_under_the_field,
    "screens_pass_price": _check_the_screens_pass_the_price_they_show,
    "number_pad": _check_the_number_pad_can_be_closed,
    "trash_asks": _check_the_trash_asks_first,
    "section_order": _check_the_price_alerts_stand_above_activity,
    "fold": _check_a_long_list_of_price_alerts_opens_on_demand,
    "fold_back": _check_folding_brings_the_reader_back,
    "fold_reset": _check_the_next_account_starts_closed,
    "caption": _check_the_caption_counts_the_active_alerts,
    "loads_beside": _check_the_rows_above_load_beside_the_inbox,
    "first_load_again": _check_a_load_without_rows_is_a_first_load,
    "digest_loading": _check_the_digest_says_when_it_is_loading,
    "digest_unknown": _check_the_digest_says_when_it_has_no_answer,
    "visit_doors": _check_the_doors_of_a_visit,
    "read_once_seen": _check_what_is_new_is_read_once_it_was_on_the_screen,
    "chip_rule": _check_the_chip_rule,
    "chips_drawn": _check_the_chips_are_drawn_in_their_kept_places,
    "badge_no_default": _check_the_tab_bar_count_has_no_default,
    "badge_everywhere": _check_every_tab_bar_shows_the_count,
    "header_symbol": _check_the_header_symbol_cannot_break,
    "news_end": _check_the_end_row_asks_only_while_it_is_visible,
    "news_again": _check_a_refused_ask_is_repeated_only_at_the_end,
    "name_fields": _check_the_name_fields_keep_what_is_typed,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_the_guard_holds_on_the_real_source(name):
    GUARDS[name](_sources())


@pytest.mark.parametrize("visit", _VISITS)
def test_what_a_visit_marks_read(visit):
    assert _marks(_sources()["alerts"], visit) == _VISITS[visit]


def test_the_hours_in_the_percent_words_are_the_hours_of_the_server():
    """Outside them the server does not look at a stock or a fund (`run_price_alert_loop`), and the
    next morning it no longer uses yesterday's move, so an evening may not promise "right away"."""
    words = _flat(_braced(_live(_sources()["sheet"]), r"private var percentExplanation: String"))
    opens, closes = re.search(r"Between (\d+) AM and (\d+) PM ET on a trading day", words).groups()
    monday = datetime(2026, 12, 28, tzinfo=ZoneInfo("America/New_York"))

    def looked_at(day: datetime) -> List[int]:
        return [m for m in range(24 * 60) if session_phase(day + timedelta(minutes=m)) != "closed"]

    assert looked_at(monday) == list(range(int(opens) * 60, (int(closes) + 12) * 60))
    assert looked_at(monday - timedelta(days=1)) == []            # a Sunday
    assert looked_at(datetime(2027, 1, 1, tzinfo=ZoneInfo("America/New_York"))) == []


# ── each guard can fail ──────────────────────────────────────────────────────

# A page is asked for in two places, word for word the same, so what follows it tells them apart.
_WAITS_FOR_THE_READER = (
    "            } else {\n                waitingPageUnread = appState.unreadNotificationCount\n"
    "            }\n        }\n")
_MARKS_WHEN_SEEN = (
    "        if await notifications.loadAndWait() {\n            if activityIsInFront {\n"
    "                await notifications.markAllReadOnView()\n" + _WAITS_FOR_THE_READER)
_MARKS_AT_ONCE = (
    "        if await notifications.loadAndWait() {\n"
    "            await notifications.markAllReadOnView()\n        }\n")
_PULL_ALERTS = "        async let priceAlertsLoad: Void = priceAlerts.load()\n"
_PULL_DIGEST = "        async let digestLoad: Void = trackingViewModel.refresh()\n"

# (guard, file key, exact text, replacement): applied to an IN-MEMORY copy only.
MUTATIONS: List[Tuple[str, str, str, str]] = [
    # S6
    ("passed_rule", "models", "case .above: return price >= threshold", "case .above: return price > threshold"),
    ("passed_rule", "models", "case .below: return price <= threshold", "case .below: return price < threshold"),
    ("passed_rule", "models", "guard let price, price.isFinite, price > 0 else { return false }",
     "guard let price else { return false }"),
    ("passed_rule", "models", "case .percentMove: return false", "case .percentMove: return price >= threshold"),
    ("row_reason", "models",
     "              Self.alreadyPassed(kind: knownKind, threshold: threshold, price: lastPrice)\n",
     "              false\n"),
    ("row_reason", "models", "guard let knownKind = PriceAlertKind(rawValue: kind),",
     "guard let knownKind = Optional(alertKind),"),
    ("row_reason", "models", "        return knownKind == .above\n", "        return knownKind == .below\n"),
    ("row_repeat", "row", " ?? (alert.quietReason == nil ? nil : alert.repeatRule.label)", ""),
    ("row_repeat", "row", "(alert.quietReason == nil ? nil : alert.repeatRule.label)", "alert.repeatRule.label"),
    ("row_whole", "row", "            subtitleLineLimit: nil,\n", ""),
    ("row_whole", "row", "            subtitleLineLimit: nil,\n", "            subtitleLineLimit: 3,\n"),
    ("row_whole", "card_row", ".lineLimit(subtitleLineLimit)", ".lineLimit(3)"),
    ("row_whole", "card_row", "    var subtitleLineLimit: Int? = 3\n", "    var subtitleLineLimit: Int? = nil\n"),
    ("form_price", "sheet", "        self.currentPrice = currentPrice\n", "        self.currentPrice = nil\n"),
    ("form_price", "sheet",
     "        guard let currentPrice, currentPrice.isFinite, currentPrice > 0 else { return nil }\n", ""),
    ("form_price", "sheet",
     'Text("\\(priceIsLive ? "Current price" : "Last close"): \\(PriceAlertDTO.priceLabel(shownPrice))")',
     'Text("\\(priceIsLive ? "Current price" : "Last close"): \\(viewModel.draftThreshold)")'),
    ("form_last_close", "sheet", ' || MarketHoursUtil.isRegularSessionOpen()\n', "\n"),
    ("form_last_close", "sheet", 'viewModel.assetType.lowercased() == "crypto" || MarketHours', "MarketHours"),
    ("form_last_close", "sheet", 'viewModel.assetType.lowercased() == "crypto" ||',
     'viewModel.assetType == "crypto" ||'),
    ("form_last_close", "sheet", 'priceIsLive ? "Current price" : "Last close"',
     'priceIsLive ? "Last close" : "Current price"'),
    ("form_last_close", "sheet", 'let subject = priceIsLive ? viewModel.ticker : "The last close"',
     "let subject = viewModel.ticker"),
    ("form_waits", "sheet",
     "              PriceAlertDTO.alreadyPassed(kind: viewModel.draftKind, threshold: threshold, price: shownPrice)\n",
     "              false\n"),
    ("form_waits", "sheet", "        if viewModel.draftKind == .above {\n", "        if viewModel.draftKind == .below {\n"),
    ("form_waits", "sheet", "            if let waitingExplanation {\n                Text(waitingExplanation)\n",
     "            if let shownPrice {\n                Text(PriceAlertDTO.priceLabel(shownPrice))\n"),
    ("form_waits", "sheet", '"\\(subject) is already at or above \\(line). "',
     '"\\(viewModel.ticker) is already at or above \\(line). "'),
    ("form_waits", "sheet", '"\\(subject) is already at or below \\(line). "',
     '"\\(viewModel.ticker) is already at or below \\(line). "'),
    ("form_pause", "sheet", "        guard restedThreshold == viewModel.draftThreshold else { return nil }\n", ""),
    ("form_pause", "sheet", "                restedThreshold = nil\n", ""),
    ("form_pause", "sheet", "                restedThreshold = typed\n", ""),
    ("form_pause", "sheet", "                guard !Task.isCancelled else { return }     // the next key came\n", ""),
    ("form_pause", "sheet", ".milliseconds(600)", ".milliseconds(60)"),
    ("form_pause", "sheet", ".task(id: viewModel.draftThreshold) {", ".task {"),
    ("form_percent", "sheet", 'if viewModel.assetType.lowercased() == "crypto" {', 'if viewModel.assetType == "" {'),
    ("form_percent", "sheet", "Between 4 AM and 8 PM ET on a trading day, ", ""),
    ("form_percent", "sheet", '            return "Measured over the last 24 hours. "\n',
     '            return "Measured from the previous close. "\n'),
    ("form_percent", "sheet", "            thresholdHints\n\n            Picker(\"Repeat\"", "            Picker(\"Repeat\""),
    ("screens_pass_price", "stock",
     "                             currentPrice: viewModel.tickerData?.currentPrice ?? viewModel.coreData?.currentPrice,\n",
     ""),
    ("screens_pass_price", "etf",
     ',\n                             currentPrice: viewModel.alertFormPrice)', ")"),
    ("screens_pass_price", "coin",
     ',\n                             currentPrice: viewModel.alertFormPrice)', ")"),
    ("screens_pass_price", "coin", 'PriceAlertsSheet(ticker: cryptoSymbol, assetType: "crypto",',
     'PriceAlertsSheet(ticker: cryptoSymbol, assetType: "stock",'),
    ("screens_pass_price", "etf", 'PriceAlertsSheet(ticker: etfSymbol, assetType: "etf",', "PriceAlertsSheet(ticker: etfSymbol,"),
    ("screens_pass_price", "commodity", 'PriceAlertsSheet(ticker: commoditySymbol, assetType: "commodity")',
     'PriceAlertsSheet(ticker: commoditySymbol, assetType: "index")'),
    ("screens_pass_price", "index", 'PriceAlertsSheet(ticker: indexSymbol, assetType: "index")',
     "PriceAlertsSheet(ticker: indexSymbol)"),
    ("screens_pass_price", "etf_vm", "etfData?.currentPrice ?? coreData?.currentPrice }", "etfData?.currentPrice }"),
    ("screens_pass_price", "coin_vm", "cryptoData?.currentPrice ?? coreData?.currentPrice }",
     "cryptoData?.currentPrice }"),
    ("number_pad", "sheet",
     "                // Closed on Add, so the new alert is not created behind the number pad.\n"
     "                isThresholdFocused = false\n", ""),
    ("number_pad", "sheet", "                .scrollDismissesKeyboard(.interactively)\n", ""),
    ("number_pad", "sheet", "                    .focused($isThresholdFocused)\n", ""),
    ("number_pad", "sheet", "ToolbarItemGroup(placement: .keyboard) {", "ToolbarItemGroup(placement: .bottomBar) {"),
    ("trash_asks", "row", "                asksBeforeDeleting = true\n", "                onDelete()\n"),
    ("trash_asks", "row", '            Button("Delete", role: .destructive, action: onDelete)\n',
     '            Button("Delete", role: .destructive) {}\n'),
    ("trash_asks", "row", "                    .frame(width: HitSlop.minimumTarget, height: HitSlop.minimumTarget)\n", ""),
    ("trash_asks", "row", "        .onPresentationReset { asksBeforeDeleting = false }\n", ""),
    # T2
    ("section_order", "alerts",
     "                    upcomingSection()\n                    priceAlertsSection()\n"
     "                        .id(Self.priceAlertsAnchor)\n",
     "                    upcomingSection()\n                    activitySection()\n"
     "                    priceAlertsSection()\n                        .id(Self.priceAlertsAnchor)\n"),
    ("fold", "alerts", "        return Array(priceAlerts.alerts.prefix(Self.closedPriceAlertCount))\n",
     "        return priceAlerts.alerts\n"),
    ("fold", "alerts", "if priceAlerts.alerts.count > Self.closedPriceAlertCount {",
     "if priceAlerts.alerts.count >= Self.closedPriceAlertCount {"),
    ("fold", "alerts", '"See all \\(priceAlerts.alerts.count) price alerts"',
     '"See all \\(priceAlerts.activeCount()) price alerts"'),
    ("fold", "alerts", "            if showsAllPriceAlerts { didFoldPriceAlerts = true }\n", ""),
    ("fold_back", "alerts",
     "                withAnimation { proxy.scrollTo(Self.priceAlertsAnchor, anchor: .top) }\n", ""),
    ("fold_reset", "alerts", "            showsAllPriceAlerts = false\n", ""),
    ("fold_reset", "alerts", "            activityChipOrder = []\n", ""),
    ("fold_reset", "alerts", "            waitingPageUnread = nil\n", ""),
    ("read_once_seen", "alerts", _MARKS_WHEN_SEEN + "        await priceAlertsLoad\n    }\n",
     _MARKS_AT_ONCE + "        await priceAlertsLoad\n    }\n"),
    ("read_once_seen", "alerts", _MARKS_WHEN_SEEN + "        await priceAlertsLoad\n        await digestLoad\n",
     _MARKS_AT_ONCE + "        await priceAlertsLoad\n        await digestLoad\n"),
    ("read_once_seen", "alerts", _WAITS_FOR_THE_READER + "        await priceAlertsLoad\n    }\n",
     "            }\n        }\n        await priceAlertsLoad\n    }\n"),
    ("read_once_seen", "alerts", _WAITS_FOR_THE_READER + "        await priceAlertsLoad\n        await digestLoad\n",
     "            }\n        }\n        await priceAlertsLoad\n        await digestLoad\n"),
    ("read_once_seen", "alerts", "(.notificationInboxOpened)\n        waitingPageUnread = nil\n",
     "(.notificationInboxOpened)\n"),
    ("read_once_seen", "alerts", "func refreshAll() async {\n        waitingPageUnread = nil\n",
     "func refreshAll() async {\n"),
    ("read_once_seen", "alerts", "activityIsInFront else { return }\n        waitingPageUnread = nil\n",
     "activityIsInFront else { return }\n"),
    ("read_once_seen", "alerts", "guard let unread = waitingPageUnread, activityIsInFront else",
     "guard let unread = waitingPageUnread, isActiveTab else"),
    ("read_once_seen", "alerts", "guard appState.unreadNotificationCount == unread else {",
     "guard notifications.unreadCount == unread else {"),
    ("read_once_seen", "alerts", "guard appState.unreadNotificationCount == unread else {",
     "guard appState.unreadNotificationCount == notifications.unreadCount else {"),
    ("read_once_seen", "alerts", "            Task { await loadAll() }\n            return\n", "            return\n"),
    ("read_once_seen", "alerts", "        activityIsOnScreen && rowsAboveAreInPlace\n",
     "        rowsAboveAreInPlace\n"),
    ("read_once_seen", "alerts", "        activityIsOnScreen && rowsAboveAreInPlace\n",
     "        activityIsOnScreen\n"),
    ("read_once_seen", "alerts", "        isActiveTab && priceAlerts.state !=", "        priceAlerts.state !="),
    ("read_once_seen", "alerts", "            rowsAboveAreInPlace = false\n", ""),
    ("read_once_seen", "alerts", "            guard rowsAboveHaveLanded else { return }\n", ""),
    ("read_once_seen", "alerts", ".milliseconds(300))\n            guard !Task.isCancelled else { return }\n",
     ".milliseconds(300))\n"),
    ("read_once_seen", "alerts", "            rowsAboveAreInPlace = true\n", ""),
    ("read_once_seen", "alerts", "            rowsAboveAreInPlace = true\n            readWaitingPage()\n",
     "            rowsAboveAreInPlace = true\n"),
    ("read_once_seen", "alerts", ".onScrollVisibilityChange(threshold: 0.5) { visible in\n"
     "            activityIsOnScreen = visible\n", ".onAppear {\n            activityIsOnScreen = true\n"),
    ("read_once_seen", "alerts", "            activityIsOnScreen = visible\n            readWaitingPage()\n",
     "            activityIsOnScreen = visible\n"),
    ("read_once_seen", "alerts", "        .onDisappear { activityIsOnScreen = false }\n", ""),
    ("caption", "alerts",
     '"\\(priceAlerts.activeCount()) active. You can have up to \\(priceAlerts.maxPerUser)."',
     '"\\(priceAlerts.alerts.count) of \\(priceAlerts.maxPerUser) alerts"'),
    ("loads_beside", "alerts", "        async let priceAlertsLoad: Void = priceAlerts.loadIfStale()\n",
     "        async let priceAlertsLoad: Void = trackingViewModel.refresh()\n"),
    ("loads_beside", "alerts", _PULL_ALERTS, ""),
    ("loads_beside", "alerts", _PULL_DIGEST, ""),
    ("read_once_seen", "alerts", _PULL_ALERTS + _PULL_DIGEST + _MARKS_WHEN_SEEN + "        await priceAlertsLoad\n",
     _PULL_DIGEST + _MARKS_WHEN_SEEN + "        await priceAlerts.load()\n"),
    ("read_once_seen", "alerts",
     _PULL_DIGEST + _MARKS_WHEN_SEEN + "        await priceAlertsLoad\n        await digestLoad\n",
     _MARKS_WHEN_SEEN + "        await priceAlertsLoad\n        await trackingViewModel.refresh()\n"),
    ("read_once_seen", "alerts", "priceAlerts.state != .loading && !digestIsLoading", "priceAlerts.state == .loaded && !digestIsLoading"),
    ("read_once_seen", "alerts", "priceAlerts.state != .loading && !digestIsLoading", "priceAlerts.state != .loading"),
    ("read_once_seen", "alerts", "        !trackingViewModel.hasLiveHoldings\n            && (",
     "        ("),
    ("read_once_seen", "alerts", "(trackingViewModel.isLoading || !trackingViewModel.hasAttemptedLoad)",
     "trackingViewModel.isLoading"),
    ("read_once_seen", "alerts", "(trackingViewModel.isLoading || !trackingViewModel.hasAttemptedLoad)",
     "!trackingViewModel.hasAttemptedLoad"),
    ("first_load_again", "store", "        if state != .loaded { state = .loading }\n", ""),
    ("first_load_again", "store", "        if state != .loaded { state = .loading }\n", "        state = .loading\n"),
    ("digest_loading", "alerts", "            isLoading: digestIsLoading || ", "            isLoading: "),
    ("digest_loading", "alerts", "digestIsLoading || trackingViewModel.isAskingForUpcoming,", "digestIsLoading,"),
    ("digest_loading", "alerts", "trackingViewModel.isAskingForUpcoming,", "trackingViewModel.isAskingForTheRest,"),
    ("digest_loading", "events", "            if alerts.isEmpty && isLoading {\n                ProgressView()\n"
     "                    .tint(AppColors.textSecondary)\n                    .frame(maxWidth: .infinity)\n"
     "            } else if alerts.isEmpty, let problem {\n", "            if alerts.isEmpty, let problem {\n"),
    ("digest_loading", "tracking_vm", "        hasAttemptedLoad = true\n", ""),
    ("digest_unknown", "alerts", "            problem: digestProblem,\n", ""),
    ("digest_unknown", "alerts", "        if trackingViewModel.assetsIsReconnecting {\n",
     "        if trackingViewModel.assetsRequiresSignIn {\n"),
    ("digest_unknown", "alerts", "InlineRetryNotice(message: message) { Task { await trackingViewModel.refresh() } }",
     "InlineRetryNotice(message: message)"),
    ("digest_unknown", "events", "            } else if alerts.isEmpty, let problem {\n                problem\n"
     "                    .padding(.horizontal, AppSpacing.lg)\n", ""),
    ("digest_unknown", "tracking_vm", "        if hasLiveHoldings && lastFeedKnewUpcoming { return nil }\n",
     "        if hasLiveHoldings { return nil }\n"),
    ("digest_unknown", "tracking_vm", "        if hasLiveHoldings && lastFeedKnewUpcoming { return nil }\n",
     "        if hasLiveHoldings && lastFeedComplete { return nil }\n"),
    ("digest_unknown", "tracking_vm", "isAskingForTheRest && !lastFeedKnewUpcoming }", "isAskingForTheRest }"),
    ("digest_unknown", "tracking_vm", "feed.upcomingKnown ?? feedComplete\n", "feed.upcomingKnown ?? true\n"),
    ("digest_unknown", "tracking_vm", "feed.upcomingKnown ?? feedComplete\n", "feedComplete\n"),
    ("digest_unknown", "tracking_models", "    let upcomingKnown: Bool?\n", "    let upcomingKnown: Bool\n"),
    ("digest_unknown", "tracking_vm", "(hasLiveHoldings ? nil : holdingsErrorMessage) ?? \"We couldn't load what's coming up.\"",
     "hasLiveHoldings ? nil : holdingsErrorMessage"),
    ("digest_unknown", "tracking_vm", "            let isWaiting: Bool = feedCatchUpTask != nil\n",
     "            let isWaiting: Bool = false\n"),
    ("digest_unknown", "tracking_vm", "    @Published private(set) var isAskingForTheRest = false\n",
     "    private(set) var isAskingForTheRest = false\n"),
    ("visit_doors", "alerts", ".milliseconds(300)", ".milliseconds(3)"),
    ("visit_doors", "alerts", ".refreshable { await refreshAll() }", ".refreshable { await trackingViewModel.refresh() }"),
    ("visit_doors", "alerts", "            guard isActiveTab else { return }\n            Task { await loadAll() }\n",
     "            guard isActiveTab else { return }\n"),
    ("visit_doors", "alerts", "            guard isActiveTab else { return }\n            await loadAll()\n        }\n"
     "        // The rows above", "            guard isActiveTab else { return }\n        }\n        // The rows above"),
    ("visit_doors", "alerts", "isAuthBlocked else { return }\n            Task { await loadAll() }\n",
     "isAuthBlocked else { return }\n"),
    # T3e
    ("chip_rule", "models",
     "        shown.filter { available.contains($0) } + available.filter { !shown.contains($0) }\n",
     "        available\n"),
    ("chips_drawn", "alerts", "            available: chips,\n", "            available: available,\n"),
    ("chips_drawn", "alerts", "        .onChange(of: chips) { _, shown in keepPlaces(of: shown) }\n", ""),
    ("chips_drawn", "alerts", "        if chips.count >= 2 { activityChipOrder = chips }\n",
     "        activityChipOrder = chips\n"),
    # H1
    ("badge_no_default", "tab_bar", "    var unreadNotifications: Int\n", "    var unreadNotifications: Int = 0\n"),
    ("badge_everywhere", "home",
     "                    selectedTab: $selectedTab,\n"
     "                    unreadNotifications: appState.unreadNotificationCount\n",
     "                    selectedTab: $selectedTab\n"),
    ("badge_everywhere", "updates", "unreadNotifications: appState.unreadNotificationCount",
     "unreadNotifications: 0"),
    # S1
    ("header_symbol", "header",
     "            .foregroundColor(AppColors.textPrimary)\n            .lineLimit(1)\n",
     "            .foregroundColor(AppColors.textPrimary)\n"),
    ("header_symbol", "header", "            VStack(alignment: .leading, spacing: 0) { symbolThenPrice }\n", ""),
    # S2
    ("news_end", "news", "                            if visible { onLoadMore?() }\n",
     "                            onLoadMore?()\n"),
    ("news_end", "news", "                        .onDisappear { endIsVisible = false }\n", ""),
    ("news_end", "news", "                        .onScrollVisibilityChange(threshold: 0.01) { visible in\n",
     "                        .onAppear { onLoadMore?() }\n"
     "                        .onScrollVisibilityChange(threshold: 0.01) { visible in\n"),
    ("news_again", "news", "        guard endIsVisible else { return }\n", ""),
    ("news_again", "news", "        .onChange(of: loadMoreToken) { askAgainAtTheEnd() }\n", ""),
    ("news_again", "news", "            if !loading { askAgainAtTheEnd() }\n", ""),
    # T5
    ("name_fields", "whales", "                                .autocorrectionDisabled()\n", ""),
    ("name_fields", "whales", "                                .textInputAutocapitalization(.never)\n", ""),
    ("name_fields", "new_portfolio", "                        .autocorrectionDisabled()\n", ""),
    ("name_fields", "edit_portfolio", "                            .autocorrectionDisabled()\n", ""),
    ("name_fields", "picker", "                .autocorrectionDisabled()\n", ""),
]


@pytest.mark.parametrize("index", range(len(MUTATIONS)),
                         ids=[f"{i:02d}-{m[0]}" for i, m in enumerate(MUTATIONS)])
def test_each_guard_fails_on_its_mutation(index):
    name, key, old, new = MUTATIONS[index]
    src = _sources()
    assert src[key].count(old) == 1, f"the text to break is there {src[key].count(old)} times: {old!r}"
    src[key] = src[key].replace(old, new)
    with pytest.raises(AssertionError):
        GUARDS[name](src)


def test_every_guard_has_a_mutation():
    assert {m[0] for m in MUTATIONS} == set(GUARDS)


def test_the_comments_beside_the_fixes_do_not_count():
    """Anti-vacuity: they name the very words asserted on, so an unstripped scan passes on prose."""
    raw = _FILES["alerts"].read_text(encoding="utf-8")
    assert "LAST: it loads more rows" in raw and "LAST: it loads more rows" not in _live(raw)
    raw = _FILES["header"].read_text(encoding="utf-8")
    assert "#Preview" in raw and '"^IXIC"' not in _live(raw)


# ── S6: "already passed" means exactly "the next price cannot fire it" ───────


def _swift_already_passed(kind: str, threshold: float, price: float) -> bool:
    """`PriceAlertDTO.alreadyPassed`, with the operators READ from the Swift source."""
    body = _braced(_live(_FILES["models"].read_text(encoding="utf-8")), r"static func alreadyPassed\(")
    case = {KIND_ABOVE: "above", KIND_BELOW: "below"}.get(kind)
    if case is None:
        return False
    operator = re.search(rf"case \.{case}: return price (>=|<=|>|<) threshold", body).group(1)
    return {">=": price >= threshold, "<=": price <= threshold,
            ">": price > threshold, "<": price < threshold}[operator]


_PRICES = [0.0000123, 0.01, 99.99, 100.0, 100.01, 299.99, 300.0, 300.01, 345.67, 1_000_000.0]


@pytest.mark.parametrize("kind", [KIND_ABOVE, KIND_BELOW])
def test_the_form_says_waiting_exactly_when_no_next_price_can_fire(kind):
    """The form speaks from the price on screen, the server from the price it saves with the rule.
    For every price and line: "it waits" is said when, and only when, no single next price fires."""
    said = set()
    for price, line in itertools.product(_PRICES, _PRICES):
        next_prices = _PRICES + [line * 2, line / 2, line]
        can_fire = any(
            evaluate_alert(kind=kind, threshold=line, repeat_mode=REPEAT_ONCE, armed=True,
                           last_price=price, price=after).fire
            for after in next_prices
        )
        waits = _swift_already_passed(kind, line, price)
        assert waits is not can_fire, (kind, price, line)
        said.add(waits)
    assert said == {True, False}


def test_a_percent_rule_is_never_said_to_wait():
    """It compares the size of the move, so it can fire at the very next check."""
    fired = evaluate_alert(kind=KIND_PERCENT, threshold=5, repeat_mode=REPEAT_ONCE, armed=True,
                           last_price=100.0, price=106.0, change_percent=6.0)
    assert fired.fire
    assert _swift_already_passed(KIND_PERCENT, 5, 106.0) is False


# ── T3e: the rule itself ─────────────────────────────────────────────────────


def _keeping_places(shown: List[str], available: List[str]) -> List[str]:
    """`ActivityFilter.keepingPlaces`; `_check_the_chip_rule` pins the Swift to this."""
    return [c for c in shown if c in available] + [c for c in available if c not in shown]


@pytest.mark.parametrize("shown, available, expected", [
    ([], [], []),
    ([], ["prices", "earnings"], ["prices", "earnings"]),                      # first look
    (["earnings", "reports"], ["prices", "earnings", "reports"],               # a later page brings
     ["earnings", "reports", "prices"]),                                       # prices: at the end
    (["earnings", "reports", "prices"], ["prices", "reports"], ["reports", "prices"]),   # one is gone
    (["reports", "prices"], ["prices", "earnings", "reports"], ["reports", "prices", "earnings"]),
    (["prices"], [], []),
    (["prices", "earnings"], ["smart_money", "reports"], ["smart_money", "reports"]),    # all new
], ids=["empty", "first", "joins-at-the-end", "leaves", "comes-back-last", "none-left", "all-new"])
def test_a_chip_keeps_its_place(shown, available, expected):
    result = _keeping_places(shown, available)
    assert result == expected
    assert sorted(result) == sorted(available), "a chip was lost or doubled"


# ── whole-app scans ──────────────────────────────────────────────────────────


def _app_sources() -> Dict[str, str]:
    files = {str(p.relative_to(_IOS)): p.read_text(encoding="utf-8") for p in _IOS.rglob("*.swift")}
    assert len(files) > 400, f"only {len(files)} Swift files found"
    return files


def test_no_tab_bar_anywhere_leaves_the_count_out():
    seen, wrong = _tab_bars_without_the_count(_app_sources())
    assert not wrong and seen >= 6, (seen, wrong)


# Free text a person writes in sentences: autocorrect helps there.
_SENTENCES = {
    "Views/Molecules/ChatInputBar.swift": 1,
    "Views/Molecules/CaydexAIChatBar.swift": 1,
    "Views/Screens/FeedbackView.swift": 1,
}


def _fields_with_autocorrect(files: Dict[str, str]) -> Tuple[int, Dict[str, int]]:
    seen, found = 0, {}
    for name, raw in files.items():
        if "TextField(" not in raw:
            continue
        for _, chain, _ in _calls(_live(raw), "TextField"):
            seen += 1
            # The number pads have no autocorrect.
            if (".autocorrectionDisabled()" in chain
                    or re.search(r"\.keyboardType\(\.(decimalPad|numberPad)\)", chain)):
                continue
            found[name] = found.get(name, 0) + 1
    return seen, found


def test_autocorrect_stays_on_only_where_people_write_sentences():
    """A name, a ticker, an address or a search is not dictionary text. A new field says so with
    `.autocorrectionDisabled()`, or joins `_SENTENCES` because people write sentences in it."""
    files = _app_sources()
    seen, found = _fields_with_autocorrect(files)
    assert found == _SENTENCES
    assert seen >= 25, f"only {seen} text fields found: this scan has drifted"

    key = "Views/Screens/AllWhalesView.swift"
    broken = dict(files)
    broken[key] = files[key].replace(".autocorrectionDisabled()", "")
    assert _fields_with_autocorrect(broken)[1] == {**_SENTENCES, key: 1}, "this scan cannot fail"
