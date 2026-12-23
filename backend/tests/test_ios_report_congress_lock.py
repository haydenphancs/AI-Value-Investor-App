"""iOS half of the AI report's Congress gate (owner 2026-12-21, "Gate it like Holders").

Free accounts get the report's Congress block withheld. For a locked plan the server sends
`hidden_market_signals` with `congress: null`, `congress_unavailable: null` (a lock is not a
read failure), `congress_locked: true`, `congress_tier_required: "pro"` and, when the stored
block had rows, `insight: ""` (one Stage-B sentence over Congress AND short selling, which
cannot be split). Paid plans get the stored report byte for byte, with no lock key.

There is no XCTest target, so the Swift is pinned from here (`.claude/rules/testing.md` §3):
comments stripped (string-aware), every scan brace-bounded to its declaration, and every guard
killed by mutants built IN MEMORY from the real source (no file on disk is ever changed).

1. decode  — the pair is OPTIONAL under the exact wire keys: a required key fails the decode of
             every report without it (older servers, paid plans, reports read before the gate);
             and every key of the DTO stays optional, because a locked plan gets `congress: null`.
2. mapping — the conversion passes both; an absent or null flag reads as NOT locked.
3. model   — `congressLocked` defaults to false, so old reports and every existing initializer
             (the previews) keep today's behaviour.
4. view    — the lock comes BEFORE the populated card and the empty state ("No congressional
             trades in the last 12 months." over a withheld block is a lie), and it is the
             Holders tab's `LockedSectionCard`, nested, opening the Holders plan sheet.
5. wording — the report's card says the sentence its PDF and chat say ("Pro and Max on report",
             owner 2026-12-21): the backend's `CONGRESS_LOCKED_LINE`, byte for byte. The Holders
             tab keeps its own sentence.
6. voice   — `LockedSectionCard` itself hands VoiceOver its message as the value (the label hides
             the text), so every host reads WHY it is locked, and no host adds a second value.
7. plan    — a plan change re-reads the report without billing: a purchase from the lock must not
             keep the lock, and a lapse must not keep Congress, while the screen stays open. The
             SAVED row by its id, else (a Path B report, no saved row) the report's cached read
             for the same ticker and analyst. Only the newest re-read of the same report replaces
             it, only on success; a failure (an older server's 404 too) keeps it and logs.
8. route   — `getCachedTickerReport` is the report's CACHED READ, a route of its own
             (`GET /stocks/{ticker}/report/cached`, `persona` its only key): account-only, a GET,
             never auto-resent. A path, never a flag on the paid route: a server from before it
             answers 404, where an unknown flag is ignored and the paid door bills. Checked
             against the route Starlette itself picks for that path and what FastAPI parses there.
9. race    — a load asked for under an older plan that lands after the change re-reads once, free
             (`rereadIfThePlanMoved`): never billable, never a loop, never an alert.
"""

from __future__ import annotations

import pathlib
import re
from typing import Callable, Dict, Optional

import pytest

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"

_FILES = {
    "dto": "Models/TickerReportResponse.swift",
    "models": "Models/TickerReportModels.swift",
    "section": "Views/Organisms/ReportHiddenMarketSignalsSection.swift",
    "smart": "Views/Organisms/SmartMoneySection.swift",
    "recent": "Views/Organisms/RecentActivitiesSection.swift",
    "card": "Views/Molecules/LockedSectionCard.swift",
    "view": "Views/Screens/TickerReportView.swift",
    "vm": "ViewModels/TickerReportViewModel.swift",
    "endpoint": "Core/Services/APIEndpoint.swift",
}

# The Holders tab's lock sentence, which the owner kept (2026-12-21): only the report changed.
_HOLDERS_LOCKED_LINE = ("Congressional trades in this stock are part of a plan. "
                        "Insider and institutional flow stay free.")


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip(src: str) -> str:
    """Drop `//` and nested `/* */` comments; string literals stay as they are."""
    out, i, depth, in_str = [], 0, 0, False
    while i < len(src):
        two = src[i:i + 2]
        if depth:
            if two == "/*":
                depth, i = depth + 1, i + 2
            elif two == "*/":
                depth, i = depth - 1, i + 2
            else:
                i += 1
            continue
        c = src[i]
        if in_str:
            if c == "\\":
                out.append(src[i:i + 2])
                i += 2
                continue
            in_str = c not in '"\n'
            out.append(c)
            i += 1
            continue
        if two == "//":
            while i < len(src) and src[i] != "\n":
                i += 1
            continue
        if two == "/*":
            depth, i = 1, i + 2
            continue
        in_str = c == '"'
        out.append(c)
        i += 1
    return "".join(out)


def _block(src: str, header: str) -> str:
    """The brace-bounded body of the declaration that starts with `header`."""
    at = src.find(header)
    assert at != -1, f"{header!r} not found"
    start = src.index("{", at + len(header) - (1 if header.endswith("{") else 0))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start + 1:i]
    raise AssertionError(f"{header!r} is not closed")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _raw() -> Dict[str, str]:
    return {k: (_IOS / p).read_text(encoding="utf-8") for k, p in _FILES.items()}


def _code(s: Dict[str, str], key: str) -> str:
    return _strip(s[key])


def _ios_wire_keys(dto_body: str) -> Dict[str, str]:
    """`{wire key: swift name}` from a DTO's `CodingKeys` (a case with no raw value is its name)."""
    keys = _block(dto_body, "enum CodingKeys")
    found = re.findall(r'\bcase (\w+)(?:\s*=\s*"([^"]+)")?', keys)
    assert found, "CodingKeys parsed to nothing — this scan has drifted"
    return {raw or name: name for name, raw in found}


def _static_strings(code: str, name: str) -> list:
    """The literal of every `static let <name> = "…"` in `code` (it may sit on the next line)."""
    return re.findall(rf'(?m)^[ \t]*static let {name} =\s*"((?:[^"\\\n]|\\.)*)"[ \t]*$', code)


def _closing(code: str, at: int, pair: str) -> int:
    """Index of the bracket that closes `code[at]` (`pair` is "()" or "{}")."""
    depth = 0
    for i in range(at, len(code)):
        if code[i] == pair[0]:
            depth += 1
        elif code[i] == pair[1]:
            depth -= 1
            if depth == 0:
                return i
    raise AssertionError(f"{pair} opened at {at} is not closed")


def _chained_modifiers(code: str, call_at: int) -> list:
    """The modifier names chained onto the call that starts at `call_at` (`Name(`): after its
    argument list and any trailing closure, every `.name(…)` / `.name { … }` until the
    expression ends — the chain Swift itself parses."""
    i = _closing(code, code.index("(", call_at), "()") + 1
    names = []
    while True:
        m = re.match(r"\s*\{", code[i:])
        if m:  # a trailing closure: the call's own, or the last modifier's
            i = _closing(code, i + m.end() - 1, "{}") + 1
            continue
        m = re.match(r"\s*\.(\w+)", code[i:])
        if not m:
            return names
        names.append(m.group(1))
        i += m.end()
        m = re.match(r"\s*\(", code[i:])
        if m:
            i = _closing(code, i + m.end() - 1, "()") + 1


def test_the_helpers_are_not_vacuous():
    src = 'let a = "// kept" // gone\n/* x /* y */ z */struct S { func f() { if t { u() } } var g = 1 }'
    code = _strip(src)
    assert '"// kept"' in code and "gone" not in code and "z" not in code
    assert _block(code, "func f()").strip() == "if t { u() }"
    with pytest.raises(AssertionError, match="not found"):
        _block(code, "func h()")
    assert _ios_wire_keys('enum CodingKeys: String, CodingKey { case a\n case bC = "b_c" }') == {"a": "a", "b_c": "bC"}
    assert all(len(_code(_raw(), k)) > 1000 for k in _FILES)
    consts = '\n  static let m = "One."\n  static let m =\n      "Two \\"x\\"."\n  static let mm = "No."\n'
    assert _static_strings(consts, "m") == ["One.", 'Two \\"x\\".']
    chain = 'A(x: f(1)) { g { } }\n .a(b: "<") .c { d() }.e()\n}\nB().f()'
    assert _chained_modifiers(chain, 0) == ["a", "c", "e"]
    assert _chained_modifiers("A(t: 1)\n}", 0) == []
    with pytest.raises(AssertionError, match="not closed"):
        _closing("f((x)", 1, "()")


# ── guards ───────────────────────────────────────────────────────────────────


def g_dto_decodes_the_pair_as_optional(s):
    dto = _block(_code(s, "dto"), "struct HiddenMarketSignalsDTO")
    assert re.search(r"\blet congressLocked: Bool\?\s", dto), "a report without congress_locked fails to decode"
    assert re.search(r"\blet congressTierRequired: String\?\s", dto), \
        "a report without congress_tier_required fails to decode"
    keys = _ios_wire_keys(dto)
    assert keys.get("congress_locked") == "congressLocked", f"the lock is read under the wrong key: {keys}"
    assert keys.get("congress_tier_required") == "congressTierRequired", f"wrong tier key: {keys}"
    # A locked plan gets `congress: null`: a non-optional stored key there fails the decode of
    # the whole report, and every other stored key is optional for older reports.
    lets = re.findall(r"\blet (\w+): ([^\n=]+)", dto)
    assert len(lets) == len(keys) == 6, (lets, keys)
    required = [name for name, kind in lets if not kind.strip().endswith("?")]
    assert not required, f"required keys in the hidden-signals DTO: {required}"


def g_mapping_passes_the_pair(s):
    conversion = _block(_code(s, "dto"), "func toTickerReportData() -> TickerReportData")
    signals = _flat(_block(conversion, "let hiddenSignals: ReportHiddenMarketSignals? = hiddenMarketSignals.map {"))
    assert re.search(
        r'insight: hms\.insight \?\? "", congressUnavailable: hms\.congressUnavailable == true, '
        r"congressLocked: hms\.congressLocked == true, congressTierRequired: hms\.congressTierRequired \)$",
        signals), "the lock pair is not passed to the display model (or an absent flag reads as locked)"
    assert signals.count("congressLocked:") == 1, "the lock is passed twice"


def g_model_defaults_to_unlocked(s):
    model = _block(_code(s, "models"), "struct ReportHiddenMarketSignals")
    assert re.search(r"\bvar congressLocked: Bool = false\n", model), \
        "an old report (no flag) would lock, or the previews stop compiling"
    assert re.search(r"\bvar congressTierRequired: String\? = nil\n", model), "the tier is not carried, or required"


_CHAIN = ("if data.congressLocked { congressLockedCard() } "
          "else if let congress = data.congress, !congress.trades.isEmpty { congressCard(congress) } "
          "else { congressEmptyCard() }")


def g_section_locks_before_the_empty_state(s):
    view = _block(_code(s, "section"), "struct ReportHiddenMarketSignalsSection: View")
    body = _flat(_block(view, "var body: some View"))
    assert _CHAIN in body, "the lock is not the FIRST Congress branch: a withheld block reads as no trades"
    for call in ("congressLockedCard()", "congressEmptyCard()", "congressCard("):
        assert body.count(call) == 1, f"{call} drawn {body.count(call)}x"
    # The withheld insight arrives "" and must hide, not draw an empty Insight header.
    assert "if !data.insight.isEmpty { insightView(data.insight) }" in body, "a withheld (empty) insight draws"

    card = _flat(_block(view, "private func congressLockedCard() -> some View"))
    assert ('LockedSectionCard(title: "Congress", message: Self.congressLockedMessage, '
            "nested: true) { showPaywall = true }") in card, \
        "not the Holders lock card with the report's own sentence (or its tap is dead)"
    # The molecule reads its message to VoiceOver itself (guard 6): a value here would be a second.
    assert "accessibility" not in card, "the report gives the lock card accessibility of its own"
    for lie in ("congressEmptyCard", "No congressional trades", "couldn't be loaded", "data."):
        assert lie not in card, f"the lock card shows {lie!r}"

    # The Holders tab's own plan sheet, with the keyed AppState re-injected.
    assert "@Environment(\\.appState) private var appState" in view, "the sheet gets a throwaway AppState"
    assert re.search(r"@State private var showPaywall = false\n", view), "no sheet flag"
    assert (".sheet(isPresented: $showPaywall) { PaywallView(context: .congressHolders) "
            ".environment(\\.appState, appState) }") in body, \
        "not the Holders plan sheet, or the sheet loses the caller's AppState"
    assert body.count("PaywallView(") == 1, "two plan sheets"


def g_the_report_says_pro_and_max(s):
    # Read at call time, so a drift on the server's side (monkeypatched below) fails this too.
    from app.services import report_congress_gate

    section = _code(s, "section")
    own = _static_strings(_block(section, "struct ReportHiddenMarketSignalsSection: View"), "congressLockedMessage")
    assert own == [report_congress_gate.CONGRESS_LOCKED_LINE], \
        f"the report's lock card does not say what its PDF and chat say: {own}"
    assert "SmartMoneySection.congressLockedMessage" not in section, "the report shows the Holders tab's sentence"
    # The Holders tab is unchanged: its sentence, on both of its Congress lock cards.
    smart = _block(_code(s, "smart"), "struct SmartMoneySection: View")
    assert _static_strings(smart, "congressLockedMessage") == [_HOLDERS_LOCKED_LINE], "the Holders sentence changed"
    assert 'LockedSectionCard(title: "Congress", message: Self.congressLockedMessage, nested: true)' in smart, \
        "the Holders card no longer shows the Holders sentence"
    recent = _code(s, "recent")
    assert recent.count("LockedSectionCard(") == 1 and (
        'LockedSectionCard(title: "Congress", message: SmartMoneySection.congressLockedMessage, nested: true)'
        in recent), "Recent Activities (Holders tab) no longer shows the Holders sentence"


def _locked_card_hosts(s: Dict[str, str]) -> Dict[str, str]:
    """{path: stripped code} of every view that builds a `LockedSectionCard`; a file listed in
    `_FILES` is read from `s`, so a mutant there is seen."""
    by_path = {p: k for k, p in _FILES.items()}
    hosts = {}
    for path in sorted((_IOS / "Views").rglob("*.swift")):
        rel = path.relative_to(_IOS).as_posix()
        code = _strip(s[by_path[rel]] if rel in by_path else path.read_text(encoding="utf-8"))
        if "LockedSectionCard(" in code:
            hosts[rel] = code
    return hosts


def g_the_card_reads_its_message(s):
    card = _block(_code(s, "card"), "struct LockedSectionCard: View")
    body = _flat(_block(card, "var body: some View"))
    tail = body[body.rindex(".buttonStyle(.plain)"):]
    assert tail == ('.buttonStyle(.plain) .accessibilityLabel("\\(title), locked") '
                    '.accessibilityValue(message) .accessibilityHint("Shows upgrade options")'), \
        f"VoiceOver does not hear '<title>, locked' and then WHY: {tail}"
    assert card.count(".accessibilityValue(") == 1, "the card carries a second value"
    calls = 0
    for rel, code in _locked_card_hosts(s).items():
        for m in re.finditer(r"\bLockedSectionCard\(", code):
            calls += 1
            chained = _chained_modifiers(code, m.start())
            assert "accessibilityValue" not in chained, f"{rel} gives a lock card a second value: {chained}"
    # Seven hosts and the molecule's own preview today.
    assert calls >= 8, f"only {calls} LockedSectionCard calls found — this scan has drifted"


_CACHED_ARM = "endpoint = .getCachedTickerReport(ticker: ticker, persona: persona)"


def g_plan_change_rereads_without_billing(s):
    view = _code(s, "view")
    assert view.count(".onChange(of: appState.entitlementGeneration)") == 1, "no plan-change observer"
    observer = _flat(_block(view, ".onChange(of: appState.entitlementGeneration)"))
    assert observer == "Task { await viewModel.reloadAfterEntitlementChange() }", observer

    vm = _code(s, "vm")
    assert vm.count("func reloadAfterEntitlementChange() async") == 1, "the plan-change re-read is missing"
    fn = _block(vm, "func reloadAfterEntitlementChange() async")
    flat = _flat(fn)
    # The change is counted FIRST (a load running meanwhile re-reads once it lands: guard 9).
    assert flat.startswith(
        "entitlementChangesHeard &+= 1 "
        "guard AppActions.shared.isSignedIn, reportData != nil else { return } "
        "entitlementReloadGeneration &+= 1 let generation = entitlementReloadGeneration "
        "let savedId = reportId "), "the re-read runs signed out or with nothing on screen, or never moves the fence"
    # Which report: the saved row by its id (free), else the report's cached read for the very
    # ticker and analyst Path B asked for. Never the billable route: a plan change buys nothing.
    assert re.search(
        r"let endpoint: APIEndpoint let target: String "
        r"if let savedId \{ endpoint = \.getResearchTickerReport\(reportId: savedId\) target = [^{}]* \} "
        rf"else \{{ {re.escape(_CACHED_ARM)} target = [^{{}}]* \}} do \{{", flat), \
        "the re-read asks for another report, or a billable one"
    # Nothing that spends, reloads, banners or offers a purchase — and never the race's re-read
    # (that one calls THIS: calling it back would never stop).
    for spend in (".getTickerReport(", "_fetchReport", "regenerateForCredits", "allowPaid", "refreshCredits",
                  "isLoading", "loadReport", "refresh(", "transientError", "TransientError",
                  "needsPaidRegeneration", "rereadIfThePlanMoved"):
        assert spend not in fn, f"a plan change reaches {spend}"
    assert fn.count("APIClient.shared.request(") == 1 and "endpoint: endpoint," in fn, "not one read of that report"
    # Only the newest re-read, of the report on screen (company and analyst), and only on success.
    assert re.search(
        r"try await APIClient\.shared\.request\( endpoint: endpoint, responseType: TickerReportAPIResponse\.self \) "
        r"guard generation == entitlementReloadGeneration, reportId == savedId else \{ return \} "
        r"let fresh = response\.toTickerReportData\(\) "
        r"guard let shown = reportData, shown\.symbol == fresh\.symbol, shown\.agent == fresh\.agent else \{ "
        r"print\(.*?\) return \} reportData = fresh print\(", flat), \
        "an older plan's answer, or another report, can replace the one on screen"
    assert len(re.findall(r"\breportData\s*=(?!=)", fn)) == 1, "the report is written outside the fenced success"
    failed = _block(fn, "} catch {")
    for state in ("error =", "transientError", "needsPaidRegeneration", "reportData", "isLoading", "errorAction",
                  "AppActions"):
        assert state not in failed, f"a failed background re-read writes {state} (or raises an alert)"
    assert re.search(r"guard !Task\.isCancelled else \{ return \}\s*print\(", failed), \
        "a failed re-read is swallowed without a log"
    # Every failure alike: a 404 (the cached report aged out, or a server from before the cached
    # read's route answers its path 404) is kept and logged like a network error, never told apart.
    assert re.fullmatch(r'guard !Task\.isCancelled else \{ return \} print\(".*"\)', _flat(failed)), \
        f"a failed re-read is handled apart from the rest: {_flat(failed)}"


def g_the_cached_read_is_the_free_form(s):
    ep = _code(s, "endpoint")
    head = ep[ep.index("enum APIEndpoint: Sendable {"):ep.index("nonisolated var path: String")]
    assert len(re.findall(r"\n    case getCachedTickerReport\(ticker: String, persona: String\)\n", head)) == 1, \
        "the cached read is not declared"
    path = _flat(_block(ep, "nonisolated var path: String"))
    assert 'case .getTickerReport(let ticker, _): return "/api/v1/stocks/\\(ticker)/report" ' in path, \
        "the paid report route moved — re-derive"
    # Its OWN path. On the paid route's path a server that does not know the read runs the paid
    # door; on this one, a server from before it answers 404 and nothing is charged.
    assert 'case .getCachedTickerReport(let ticker, _): return "/api/v1/stocks/\\(ticker)/report/cached" ' in path, \
        "the cached read is not on its own route: an older server would bill it"
    assert path.count(".getCachedTickerReport") == 1
    query = _flat(_block(ep, "nonisolated var queryParameters: [String: String]?"))
    assert 'case .getCachedTickerReport(_, let persona): return ["persona": persona] ' in query, \
        "the cached read does not send the analyst, alone"
    assert query.count(".getCachedTickerReport") == 1
    assert 'case .getTickerReport(_, let persona): return ["persona": persona] ' in query, \
        "the paid door's request line changed"
    # No cache flag anywhere: the paid route reads none, and one sent to it would be ignored.
    assert not re.search(r"cache_?only", ep, re.I), "the app sends a cache flag again"
    policy = _block(ep, "nonisolated var authPolicy: AuthPolicy")
    assert "default:" not in policy, "authPolicy grew a default arm"
    assert re.search(r"\n\s*case \.getCachedTickerReport:\s*return \.signInRequired\n", policy), "not account-only"
    assert policy.count(".getCachedTickerReport") == 1
    billable = _flat(_block(ep, "nonisolated var isBillableRead: Bool"))
    assert billable == ("if case .getTickerReport = self { return true } "
                        "if case .getCachedTickerReport = self { return true } return false"), \
        f"the report reads can be auto-resent: {billable}"
    assert "getCachedTickerReport" not in _block(ep, "nonisolated var method: HTTPMethod"), "not a GET"


_REREAD_HELPER = "private func rereadIfThePlanMoved(since entitlementAtStart: Int)"
_REMEMBER = "let entitlementAtStart = entitlementChangesHeard"
_RACE_CALL = "self.rereadIfThePlanMoved(since: entitlementAtStart)"


def g_a_load_under_an_older_plan_rereads_once(s):
    """A load asked for under an older plan comes back shaped by that plan (the server reads it
    when the request arrives). Landing AFTER the change's own re-read ran, or while there was
    nothing on screen to re-read, it re-reads ONCE through that same free re-read."""
    vm = _code(s, "vm")
    assert len(re.findall(r"\bprivate var entitlementChangesHeard = 0\n", vm)) == 1, "the plan changes are not counted"
    # Counted in ONE place: first thing in the plan-change hook, before its own guard, so a change
    # heard while the first load runs (nothing on screen yet) counts too.
    writes = re.findall(r"\bentitlementChangesHeard\s*(?:&?[-+*/]|[|&^])?=(?!=)", vm)
    assert len(writes) == 2, f"the count is written outside the plan-change hook: {writes}"  # declaration + bump
    assert _flat(_block(vm, "func reloadAfterEntitlementChange() async")).startswith(
        "entitlementChangesHeard &+= 1 guard "), "a plan change heard with nothing on screen is not counted"
    # Only when the count moved; the same free re-read, in its own task; nothing else.
    assert vm.count(_REREAD_HELPER) == 1, "the race's re-read is missing"
    helper = _flat(_block(vm, _REREAD_HELPER))
    assert helper == ("guard entitlementAtStart != entitlementChangesHeard else { return } "
                      "Task { [weak self] in await self?.reloadAfterEntitlementChange() }"), helper
    # The load remembers the count BEFORE its first await, and re-reads only after APPLYING a
    # report, on both paths: never from a failure, never from anywhere else.
    fetch = _block(vm, "private func _fetchReport(")
    assert fetch.count(_REMEMBER) == 1 and fetch.index(_REMEMBER) < fetch.index("await"), \
        "the load reads the plan count after it started waiting (or not at all)"
    flat = _flat(fetch)
    assert re.search(r"self\.reportData = response\.toTickerReportData\(\) self\.error = nil self\.isLoading = false "
                     + re.escape(_RACE_CALL) + r" return \} catch \{", flat), \
        "Path A applies an older plan's report and stops there"
    assert re.search(r"self\.reportData = reportData self\.error = nil self\.reportId = nil self\.isLoading = false "
                     + re.escape(_RACE_CALL) + r" \} catch \{", flat), \
        "Path B applies an older plan's report and stops there"
    assert fetch.count("rereadIfThePlanMoved(") == 2 and vm.count("rereadIfThePlanMoved(") == 3, \
        "the race's re-read runs from somewhere else"


_GUARDS: Dict[str, Callable[[Dict[str, str]], None]] = {
    g.__name__: g for g in (
        g_dto_decodes_the_pair_as_optional,
        g_mapping_passes_the_pair,
        g_model_defaults_to_unlocked,
        g_section_locks_before_the_empty_state,
        g_the_report_says_pro_and_max,
        g_the_card_reads_its_message,
        g_plan_change_rereads_without_billing,
        g_the_cached_read_is_the_free_form,
        g_a_load_under_an_older_plan_rereads_once,
    )
}


@pytest.mark.parametrize("name", sorted(_GUARDS))
def test_the_source_meets_the_guard(name):
    _GUARDS[name](_raw())


# ── mutants (in memory; each must fail its guard) ────────────────────────────

_LOCK_IF = ("            if data.congressLocked {\n"
            "                congressLockedCard()\n"
            "            } else if let congress = data.congress, !congress.trades.isEmpty {\n"
            "                congressCard(congress)\n"
            "            } else {\n"
            "                congressEmptyCard()\n"
            "            }\n")
_SWAPPED = ("            if let congress = data.congress, !congress.trades.isEmpty {\n"
            "                congressCard(congress)\n"
            "            } else if data.congressLocked {\n"
            "                congressLockedCard()\n"
            "            } else {\n"
            "                congressEmptyCard()\n"
            "            }\n")
_OBSERVER = ("        .onChange(of: appState.entitlementGeneration) {\n"
             "            Task { await viewModel.reloadAfterEntitlementChange() }\n"
             "        }\n")
_REPORT_CARD = ('            LockedSectionCard(title: "Congress", message: Self.congressLockedMessage, nested: true) {\n'
                "                showPaywall = true\n"
                "            }\n")
_REPORT_LINE = '    static let congressLockedMessage = "Congressional trades are included with Pro and Max."\n'
_FIRST_GUARD = "guard AppActions.shared.isSignedIn, reportData != nil else { return }"
_GEN_FENCE = "            guard generation == entitlementReloadGeneration, reportId == savedId else { return }\n"
_FAILED_LOG = ('            print("⚠️ [TickerReport] Plan-change re-read of \\(target) failed, keeping the report on '
               'screen: \\(type(of: error)): \\(error)")\n')
_SUCCESS_LOG = '            print("✅ [TickerReport] \\(target) re-read after a plan change")\n'
_CANCEL_GUARD = "            guard !Task.isCancelled else { return }\n"
_PATH_B_TAIL = ("            self.reportId = nil\n            self.isLoading = false\n"
                "            self.rereadIfThePlanMoved(since: entitlementAtStart)\n")
_CACHED_PATH_LINE = '            return "/api/v1/stocks/\\(ticker)/report/cached"\n'
_CACHED_QUERY = '        case .getCachedTickerReport(_, let persona):\n            return ["persona": persona]\n'

# Item 5 (2026-12-21): a plan change that reloads, refreshes or banners, each caught by the
# re-read guard's OWN "reaches" check (`test_the_reread_guard_catches_a_reload_by_its_own_check`).
_REACHES = [
    (_FAILED_LOG, "            loadReport()\n", "loadReport"),
    (_FAILED_LOG, "            await refresh()\n", "refresh("),
    (_SUCCESS_LOG, "            transientError = nil\n", "transientError"),
    (_SUCCESS_LOG, "            clearTransientError()\n", "TransientError"),
    (_SUCCESS_LOG, "            loadReport()\n", "loadReport"),
    # The race's re-read called from the hook it calls: each call would start the next.
    (_SUCCESS_LOG, "            rereadIfThePlanMoved(since: 0)\n", "rereadIfThePlanMoved"),
]

MUTANTS = [
    # 1. decode
    ("g_dto_decodes_the_pair_as_optional", "dto", "let congressLocked: Bool?", "let congressLocked: Bool"),
    ("g_dto_decodes_the_pair_as_optional", "dto", "let congressTierRequired: String?",
     "let congressTierRequired: String"),
    ("g_dto_decodes_the_pair_as_optional", "dto", 'case congressLocked = "congress_locked"',
     'case congressLocked = "congressLocked"'),
    ("g_dto_decodes_the_pair_as_optional", "dto", 'case congressLocked = "congress_locked"',
     'case congressLocked = "congress_lock"'),
    ("g_dto_decodes_the_pair_as_optional", "dto", 'case congressTierRequired = "congress_tier_required"',
     'case congressTierRequired = "congress_tier"'),
    ("g_dto_decodes_the_pair_as_optional", "dto", "    let congress: CongressSignalDTO?\n",
     "    let congress: CongressSignalDTO\n"),
    # 2. mapping
    ("g_mapping_passes_the_pair", "dto", "                congressLocked: hms.congressLocked == true,\n", ""),
    ("g_mapping_passes_the_pair", "dto", "congressLocked: hms.congressLocked == true,",
     "congressLocked: hms.congressLocked != false,"),
    ("g_mapping_passes_the_pair", "dto", "congressTierRequired: hms.congressTierRequired\n",
     "congressTierRequired: nil\n"),
    # 3. model
    ("g_model_defaults_to_unlocked", "models", "var congressLocked: Bool = false", "var congressLocked: Bool = true"),
    ("g_model_defaults_to_unlocked", "models", "var congressLocked: Bool = false", "let congressLocked: Bool"),
    # 4. view
    ("g_section_locks_before_the_empty_state", "section", _LOCK_IF, _SWAPPED),
    ("g_section_locks_before_the_empty_state", "section", "                congressLockedCard()\n",
     "                congressEmptyCard()\n"),
    ("g_section_locks_before_the_empty_state", "section", "            if data.congressLocked {\n",
     "            if false {\n"),
    # The code goes and a comment keeps every token: the stripped scan must still fail.
    ("g_section_locks_before_the_empty_state", "section",
     "            if data.congressLocked {\n                congressLockedCard()\n            } else if let congress",
     "            // if data.congressLocked { congressLockedCard() } else\n            if let congress"),
    ("g_section_locks_before_the_empty_state", "section",
     "message: Self.congressLockedMessage, nested: true)",
     'message: "Congressional trades are part of a plan.", nested: true)'),
    ("g_section_locks_before_the_empty_state", "section",
     "Self.congressLockedMessage, nested: true)", "Self.congressLockedMessage)"),
    ("g_section_locks_before_the_empty_state", "section", "                showPaywall = true\n", ""),
    ("g_section_locks_before_the_empty_state", "section", "PaywallView(context: .congressHolders)",
     "PaywallView(context: .general)"),
    ("g_section_locks_before_the_empty_state", "section", "                .environment(\\.appState, appState)\n", ""),
    ("g_section_locks_before_the_empty_state", "section", "            if !data.insight.isEmpty {\n",
     "            if true {\n"),
    ("g_section_locks_before_the_empty_state", "section", _REPORT_CARD, "            congressEmptyCard()\n"),
    # The report re-adds a value of its own (the molecule reads it now).
    ("g_section_locks_before_the_empty_state", "section", _REPORT_CARD,
     _REPORT_CARD + "            .accessibilityValue(Self.congressLockedMessage)\n"),
    # 5. wording
    ("g_the_report_says_pro_and_max", "section", _REPORT_LINE,
     '    static let congressLockedMessage = "Congressional trades are included with Pro."\n'),
    ("g_the_report_says_pro_and_max", "section", _REPORT_LINE,
     f'    static let congressLockedMessage = "{_HOLDERS_LOCKED_LINE}"\n'),
    # The constant goes and a comment keeps it: the stripped scan must still fail.
    ("g_the_report_says_pro_and_max", "section", _REPORT_LINE, "    // " + _REPORT_LINE.lstrip()),
    ("g_the_report_says_pro_and_max", "section", "message: Self.congressLockedMessage, nested: true)",
     "message: SmartMoneySection.congressLockedMessage, nested: true)"),
    ("g_the_report_says_pro_and_max", "smart", "    static let congressLockedMessage =",
     "    private static let congressLockedMessage ="),
    ("g_the_report_says_pro_and_max", "smart", f'"{_HOLDERS_LOCKED_LINE}"',
     '"Congressional trades are included with Pro and Max."'),
    ("g_the_report_says_pro_and_max", "smart", "message: Self.congressLockedMessage, nested: true)",
     "message: ReportHiddenMarketSignalsSection.congressLockedMessage, nested: true)"),
    ("g_the_report_says_pro_and_max", "recent", "message: SmartMoneySection.congressLockedMessage, nested: true)",
     "message: ReportHiddenMarketSignalsSection.congressLockedMessage, nested: true)"),
    # 6. voice
    ("g_the_card_reads_its_message", "card", "        .accessibilityValue(message)\n", ""),
    ("g_the_card_reads_its_message", "card", "        .accessibilityValue(message)\n",
     "        // .accessibilityValue(message)\n"),
    ("g_the_card_reads_its_message", "card", ".accessibilityValue(message)", ".accessibilityValue(title)"),
    ("g_the_card_reads_its_message", "card", "                Text(message)\n",
     "                Text(message)\n                    .accessibilityValue(message)\n"),
    ("g_the_card_reads_its_message", "section", _REPORT_CARD,
     _REPORT_CARD + "            .accessibilityValue(Self.congressLockedMessage)\n"),
    ("g_the_card_reads_its_message", "smart",
     "                    showPaywall = true\n                }\n                .padding(.top, AppSpacing.xs)\n",
     "                    showPaywall = true\n                }\n                .padding(.top, AppSpacing.xs)\n"
     "                .accessibilityValue(Self.congressLockedMessage)\n"),
    # Behind another modifier, on the other Holders card.
    ("g_the_card_reads_its_message", "recent",
     "                            showPaywall = true\n                        }\n",
     "                            showPaywall = true\n                        }\n"
     "                        .padding(.top, AppSpacing.xs).accessibilityValue(\"Locked\")\n"),
    # 7. plan change
    ("g_plan_change_rereads_without_billing", "view", _OBSERVER, ""),
    ("g_plan_change_rereads_without_billing", "vm", _CACHED_ARM,
     "endpoint = .getTickerReport(ticker: ticker, persona: persona)"),
    ("g_plan_change_rereads_without_billing", "vm", _CACHED_ARM,
     'endpoint = .getCachedTickerReport(ticker: ticker, persona: "warren_buffett")'),
    ("g_plan_change_rereads_without_billing", "vm", "endpoint = .getResearchTickerReport(reportId: savedId)",
     _CACHED_ARM),
    # The saved-row-only re-read this replaced: a Path B report kept its old plan shape.
    ("g_plan_change_rereads_without_billing", "vm", _FIRST_GUARD,
     "guard AppActions.shared.isSignedIn, reportId != nil, reportData != nil else { return }"),
    ("g_plan_change_rereads_without_billing", "vm", _FIRST_GUARD, "guard AppActions.shared.isSignedIn else { return }"),
    ("g_plan_change_rereads_without_billing", "vm", _GEN_FENCE, ""),
    ("g_plan_change_rereads_without_billing", "vm", _GEN_FENCE, "            // " + _GEN_FENCE.lstrip()),
    ("g_plan_change_rereads_without_billing", "vm", "shown.symbol == fresh.symbol, shown.agent == fresh.agent",
     "shown.symbol == fresh.symbol"),
    ("g_plan_change_rereads_without_billing", "vm",
     "guard let shown = reportData, shown.symbol == fresh.symbol, shown.agent == fresh.agent else {",
     "if reportData == nil {"),
    ("g_plan_change_rereads_without_billing", "vm", "            let fresh = response.toTickerReportData()\n",
     "            let fresh = response.toTickerReportData()\n            reportData = fresh\n"),
    ("g_plan_change_rereads_without_billing", "vm", _FAILED_LOG,
     "            transientError = AppError.from(error).message\n" + _FAILED_LOG),
    ("g_plan_change_rereads_without_billing", "vm", _FAILED_LOG,
     '            AppActions.shared.reportMutationFailure(error, action: "refresh this report")\n' + _FAILED_LOG),
    ("g_plan_change_rereads_without_billing", "vm", _FAILED_LOG, ""),
    ("g_plan_change_rereads_without_billing", "vm", "        let generation = entitlementReloadGeneration\n",
     "        let generation = entitlementReloadGeneration\n        isLoading = true\n"),
    *[("g_plan_change_rereads_without_billing", "vm", anchor, anchor + inserted) for anchor, inserted, _ in _REACHES],
    # An older server answers the cached read's path 404 (`APIError.notFound`): never told apart
    # from any other failure — never silently, never by dropping or covering the report.
    ("g_plan_change_rereads_without_billing", "vm", _CANCEL_GUARD + _FAILED_LOG,
     _CANCEL_GUARD + "            if case APIError.notFound = error { return }\n" + _FAILED_LOG),
    ("g_plan_change_rereads_without_billing", "vm", _CANCEL_GUARD + _FAILED_LOG,
     _CANCEL_GUARD + "            if case APIError.notFound = error { reportData = nil }\n" + _FAILED_LOG),
    ("g_plan_change_rereads_without_billing", "vm", _FAILED_LOG,
     _FAILED_LOG + '            if case APIError.notFound = error { self.error = "This report is gone." }\n'),
    # 8. route
    ("g_the_cached_read_is_the_free_form", "endpoint", _CACHED_PATH_LINE,
     '            return "/api/v1/stocks/\\(ticker)/report"\n'),  # the paid route's path: an old server bills
    ("g_the_cached_read_is_the_free_form", "endpoint", _CACHED_PATH_LINE,
     '            return "/api/v1/stocks/\\(ticker)/report/cache"\n'),
    ("g_the_cached_read_is_the_free_form", "endpoint", _CACHED_QUERY,
     '        case .getCachedTickerReport(_, let persona):\n'
     '            return ["persona": persona, "cache_only": "true"]\n'),
    ("g_the_cached_read_is_the_free_form", "endpoint", _CACHED_QUERY,
     '        case .getCachedTickerReport(_, let persona):\n            return ["analyst": persona]\n'),
    ("g_the_cached_read_is_the_free_form", "endpoint", _CACHED_QUERY,
     '        case .getCachedTickerReport:\n            return nil\n'),
    ("g_the_cached_read_is_the_free_form", "endpoint", '        case .getTickerReport(_, let persona):\n',
     '        case .getTickerReport(_, let persona):\n            if persona.isEmpty { return ["cacheOnly": "1"] }\n'),
    ("g_the_cached_read_is_the_free_form", "endpoint",
     "        case .getCachedTickerReport:\n            return .signInRequired\n",
     "        case .getCachedTickerReport:\n            return .guestAllowed\n"),
    ("g_the_cached_read_is_the_free_form", "endpoint", "        if case .getCachedTickerReport = self { return true }\n",
     ""),
    ("g_the_cached_read_is_the_free_form", "endpoint", "             .prewarmReportCollection,\n",
     "             .prewarmReportCollection, .getCachedTickerReport,\n"),
    ("g_the_cached_read_is_the_free_form", "endpoint",
     "    case getCachedTickerReport(ticker: String, persona: String)\n",
     "    case getCachedTickerReport(ticker: String, persona: String, cacheOnly: Bool)\n"),
    # 9. race
    ("g_a_load_under_an_older_plan_rereads_once", "vm", "        entitlementChangesHeard &+= 1\n", ""),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "        entitlementChangesHeard &+= 1\n        guard AppActions.shared.isSignedIn, reportData != nil else { return }\n",
     "        guard AppActions.shared.isSignedIn, reportData != nil else { return }\n        entitlementChangesHeard &+= 1\n"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "        guard entitlementAtStart != entitlementChangesHeard else { return }\n", ""),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "guard entitlementAtStart != entitlementChangesHeard else", "guard entitlementAtStart == entitlementChangesHeard else"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "        guard entitlementAtStart != entitlementChangesHeard else { return }\n",
     "        guard entitlementAtStart != entitlementChangesHeard else { return }\n        entitlementChangesHeard = entitlementAtStart\n"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "Task { [weak self] in await self?.reloadAfterEntitlementChange() }",
     "Task { [weak self] in await self?._fetchReport(allowPaidGeneration: false) }"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "Task { [weak self] in await self?.reloadAfterEntitlementChange() }", "Task { [weak self] in self?.loadReport() }"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "Task { [weak self] in await self?.reloadAfterEntitlementChange() }",
     "Task { [weak self] in await self?.reloadAfterEntitlementChange(); self?.rereadIfThePlanMoved(since: entitlementAtStart) }"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "Task { [weak self] in await self?.reloadAfterEntitlementChange() }",
     "Task { [weak self] in await self?.reloadAfterEntitlementChange(); self?.transientError = \"Plan changed\" }"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm", _REMEMBER, "let entitlementAtStart = 0"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm", "                " + _RACE_CALL + "\n", ""),
    ("g_a_load_under_an_older_plan_rereads_once", "vm", _PATH_B_TAIL,
     "            self.reportId = nil\n            self.isLoading = false\n"),
    # Path B's call moved into its failure.
    ("g_a_load_under_an_older_plan_rereads_once", "vm", "            " + _RACE_CALL + "\n\n        } catch {\n",
     "\n        } catch {\n            " + _RACE_CALL + "\n"),
    # Before the report is applied (it would re-read the report it is about to replace).
    ("g_a_load_under_an_older_plan_rereads_once", "vm",
     "                self.reportData = response.toTickerReportData()\n",
     "                " + _RACE_CALL + "\n                self.reportData = response.toTickerReportData()\n"),
    ("g_a_load_under_an_older_plan_rereads_once", "vm", "    private var entitlementChangesHeard = 0\n",
     "    private var entitlementChangesHeard = 1\n"),
]


def _once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, f"mutant anchor drifted ({text.count(old)}x): {old!r}"
    return text.replace(old, new)


@pytest.mark.parametrize("guard,key,old,new", MUTANTS,
                         ids=[f"{i:02d}-{m[0][2:]}" for i, m in enumerate(MUTANTS)])
def test_every_guard_kills_its_mutants(guard, key, old, new):
    src = _raw()
    _GUARDS[guard](src)  # the real source passes, or a kill means nothing
    src[key] = _once(src[key], old, new)
    with pytest.raises((AssertionError, ValueError)):
        _GUARDS[guard](src)


def test_every_guard_has_a_mutant():
    assert {m[0] for m in MUTANTS} == set(_GUARDS)


def test_the_wording_follows_the_server_line(monkeypatch):
    """The app's sentence is pinned to the server's constant, not to a copy in this file: move the
    server's (the PDF and chat line) and the app's card no longer passes."""
    from app.services import report_congress_gate

    src = _raw()
    g_the_report_says_pro_and_max(src)
    monkeypatch.setattr(report_congress_gate, "CONGRESS_LOCKED_LINE", "Congressional trades are included with Max.")
    with pytest.raises(AssertionError, match="PDF and chat"):
        g_the_report_says_pro_and_max(src)


# ── the re-read's own checks kill a reload (item 5, 2026-12-21) ──────────────


@pytest.mark.parametrize("anchor,inserted,token", _REACHES,
                         ids=[f"{t}-after-{'fail' if a is _FAILED_LOG else 'success'}" for a, _, t in _REACHES])
def test_the_reread_guard_catches_a_reload_by_its_own_check(anchor, inserted, token):
    """Each reload / refresh / banner put into the plan-change re-read dies by the guard's OWN
    "reaches" check — not by an unrelated assertion that happens to fire first."""
    src = _raw()
    g_plan_change_rereads_without_billing(src)  # the real source passes
    real = _block(_code(src, "vm"), "func reloadAfterEntitlementChange() async")
    assert token not in real, f"{token!r} is in the real re-read: the check could never pass"
    src["vm"] = _once(src["vm"], anchor, anchor + inserted)
    with pytest.raises(AssertionError, match=re.escape(f"a plan change reaches {token}")):
        g_plan_change_rereads_without_billing(src)


def _move_remember_after_the_first_await(vm: str) -> str:
    line = "        " + _REMEMBER + "\n"
    first_await = "            do {\n                let response: TickerReportAPIResponse = try await APIClient.shared.request(\n"
    assert vm.count(line) == 1 and vm.count(first_await) >= 1, "the move's anchors drifted"
    vm = vm.replace(line, "")
    at = vm.index(first_await, vm.index("private func _fetchReport(")) + len(first_await)
    end = vm.index("                )\n", at) + len("                )\n")
    return vm[:end] + "                " + _REMEMBER + "\n" + vm[end:]


def test_a_load_that_reads_the_plan_count_late_is_caught():
    """Read after the request went out, a change heard meanwhile looks like the plan the load was
    asked under, and the older plan's report stays."""
    src = _raw()
    g_a_load_under_an_older_plan_rereads_once(src)
    src["vm"] = _move_remember_after_the_first_await(src["vm"])
    with pytest.raises(AssertionError, match="after it started waiting"):
        g_a_load_under_an_older_plan_rereads_once(src)


# ── the route the cached read reaches ────────────────────────────────────────


def _route_for(path: str) -> tuple:
    """(endpoint name, {wire name: (type, default, required)}) for `GET <path>`: the route
    Starlette itself picks (the first FULL match, in mount order) and every query key FastAPI
    parses there, sub-dependencies included — the server's own reading, not its source text."""
    from fastapi.dependencies.utils import get_flat_dependant
    from starlette.routing import Match

    from app.main import app

    scope = {"type": "http", "path": path, "method": "GET", "root_path": "", "query_string": b"", "headers": []}
    route = next((r for r in app.router.routes if r.matches(scope)[0] == Match.FULL), None)
    assert route is not None, f"nothing answers GET {path}"
    read = {f.alias: (f.field_info.annotation, f.field_info.default, f.required)
            for f in get_flat_dependant(route.dependant).query_params}
    return route.endpoint.__name__, read


def _the_server_reads_the_key_the_app_sends(s: Dict[str, str], route_for: Callable[[str], tuple]) -> None:
    ep = _code(s, "endpoint")
    called = re.search(r'case \.getCachedTickerReport\(let ticker, _\): return "(/api/v1/[^"]+)"',
                       _flat(_block(ep, "nonisolated var path: String")))
    sent = re.search(r'case \.getCachedTickerReport\(_, let persona\): return \[([^\]]*)\] ',
                     _flat(_block(ep, "nonisolated var queryParameters: [String: String]?")))
    assert called and sent, "the cached read's path or query line moved — re-derive this scan"
    # The analyst alone: FastAPI ignores a key a route does not declare.
    sent_keys = re.findall(r'"(\w+)":', sent.group(1))
    assert sent_keys == ["persona"], f"the app sends {sent_keys}"
    for ticker in ("AAPL", "BRK.B", "report", "cached"):
        endpoint, read = route_for(called.group(1).replace("\\(ticker)", ticker))
        # The FREE read and nothing else: the paid door would charge a miss.
        assert endpoint == "get_cached_ticker_report", f"the app's cached read reaches {endpoint} ({ticker})"
        # Exactly what the app sends, nothing required beyond it (that would 422 every re-read).
        assert read == {"persona": (str, "warren_buffett", False)}, f"the route reads {read}"


def test_the_server_reads_the_key_the_app_sends():
    """The re-read is free only because the app's path reaches the CACHED read, checked on the
    route Starlette picks for that very path and on what FastAPI parses there (both halves were
    built against one contract)."""
    _the_server_reads_the_key_the_app_sends(_raw(), _route_for)


def test_the_paid_route_is_still_the_paid_door():
    """The other half: the app's paid path still reaches the paid door, which reads no cache flag."""
    endpoint, read = _route_for("/api/v1/stocks/AAPL/report")
    assert endpoint == "get_ticker_report"
    assert read == {"persona": (str, "warren_buffett", False)}, f"the paid door reads {read}"


@pytest.mark.parametrize("label,swift,server", [
    ("the app calls the paid route", (_CACHED_PATH_LINE, '            return "/api/v1/stocks/\\(ticker)/report"\n'),
     None),
    ("the app adds a cache flag", (_CACHED_QUERY, _CACHED_QUERY.replace(
        '["persona": persona]', '["persona": persona, "cache_only": "true"]')), None),
    ("the app renames the analyst", (_CACHED_QUERY, _CACHED_QUERY.replace('"persona": persona', '"analyst": persona')),
     None),
    ("the server mounts the paid door there", None, lambda got: ("get_ticker_report", got[1])),
    ("the server drops the analyst", None, lambda got: (got[0], {})),
    ("the server requires a flag", None, lambda got: (got[0], {**got[1], "cache_only": (bool, None, True)})),
    ("the server requires the analyst", None, lambda got: (got[0], {"persona": (str, None, True)})),
])
def test_the_key_check_kills_its_mutants(label, swift, server):
    src = _raw()
    _the_server_reads_the_key_the_app_sends(src, _route_for)  # the real pair passes
    if swift:
        src["endpoint"] = _once(src["endpoint"], *swift)
    route_for = _route_for if server is None else (lambda p: server(_route_for(p)))
    with pytest.raises(AssertionError):
        _the_server_reads_the_key_the_app_sends(src, route_for)


def test_an_older_servers_404_reaches_the_reread_as_an_error():
    """A server from before the cached read answers its path `404 {"detail": "Not Found"}`. The
    client throws for it (`APIError.notFound`, never a decoded report), and the re-read's catch
    (guard 7: every failure alike, nothing written) keeps the report on screen."""
    client = _strip((_IOS / "Core/Services/APIClient.swift").read_text(encoding="utf-8"))
    fn = client[client.index("private func validateResponse(_ response: HTTPURLResponse, data: Data) throws"):]
    arm = fn[fn.index("case 404:"):fn.index("case 422:")]
    assert _flat(arm) == ("case 404: if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) "
                          "{ throw APIError.businessError( code: errorResponse.errorCode, "
                          "message: errorResponse.userMessage ) } throw APIError.notFound"), _flat(arm)


# ── the server's shape ───────────────────────────────────────────────────────


def test_every_key_the_server_sends_is_decoded_on_ios():
    """The backend's `HiddenMarketSignalsResponse` keys are all decoded by the app. A lock key the
    server named differently would never reach the app, which would then print "No congressional
    trades" over a withheld block — the lie this gate exists to prevent."""
    from app.schemas.ticker_report import HiddenMarketSignalsResponse

    wire = _ios_wire_keys(_block(_code(_raw(), "dto"), "struct HiddenMarketSignalsDTO"))
    sent = set(HiddenMarketSignalsResponse.model_fields)
    assert sent, "the backend model has no fields — this scan has drifted"
    assert sent <= set(wire), f"sent but never decoded on iOS: {sorted(sent - set(wire))}"
    # The pair, on both sides: the server may leave it out (paid plans, older payloads), which
    # the app decodes as "not locked" only because its fields are optional too.
    for key in ("congress_locked", "congress_tier_required"):
        assert key in wire, f"{key} is never decoded on iOS"
        field = HiddenMarketSignalsResponse.model_fields.get(key)
        assert field is not None, f"the server's model has no {key}"
        assert not field.is_required() and field.default is None, f"{key} must be optional, default None"


def _ios_reads(payload: dict) -> str:
    """What the app shows for one `hidden_market_signals` JSON object: the decode (every key
    optional), the mapping (`hms.congressLocked == true`, `hms.congressUnavailable == true`)
    and the section's branch (`_congress_state`), each pinned by a guard above."""
    congress = payload.get("congress")
    rows = None if congress is None else len(congress.get("trades") or [])
    return _congress_state(payload.get("congress_locked") is True, rows,
                           payload.get("congress_unavailable") is True)


def test_each_server_state_reads_as_intended_on_ios():
    """Built from the server's own model, so a type or default drift on that side shows here."""
    from app.schemas.ticker_report import HiddenMarketSignalsResponse

    trade = {"name": "A Member", "role": "Representative", "date": "2026-11-02", "transaction_type": "Purchase",
             "amount_range": "$1,001 - $15,000", "owner": "Self"}
    block = {"num_buyers": 1, "num_sellers": 0, "total_buys_in_millions": 0.01, "total_sells_in_millions": 0.0,
             "net_direction": "buy", "period": "Last 12 Months", "trades": [trade]}

    def dumped(**kw) -> dict:
        return HiddenMarketSignalsResponse.model_validate(kw).model_dump(mode="json")

    locked = dumped(congress=None, congress_unavailable=None, congress_locked=True,
                    congress_tier_required="pro", insight="")
    assert locked["congress_locked"] is True and locked["congress_tier_required"] == "pro"
    assert locked["congress"] is None and locked["insight"] == ""
    assert _ios_reads(locked) == "lock"
    # A paid plan's stored report: no lock key set, the block as stored.
    paid = dumped(congress=block, insight="Congress is net buying.")
    assert paid["congress_locked"] is None and paid["congress_tier_required"] is None
    assert _ios_reads(paid) == "card"
    assert _ios_reads(dumped(congress=None)) == "no trades"
    assert _ios_reads(dumped(congress=None, congress_unavailable=True)) == "couldn't be loaded"
    # A report cached before the gate (no lock key at all) and one from before 2026-12-20.
    assert _ios_reads({"congress": block, "short_interest": None, "insight": "x"}) == "card"
    assert _ios_reads({"congress": None, "short_interest": None, "insight": ""}) == "no trades"
    # Never a lock from anything but an explicit true (the two other values a `Bool?` decodes).
    for not_true in (False, None):
        assert _ios_reads({"congress": None, "congress_locked": not_true}) == "no trades", not_true
        assert _ios_reads({"congress": block, "congress_locked": not_true}) == "card", not_true


# ── the branch table the Swift chain above is pinned to ──────────────────────


def _congress_state(locked: bool, congress_rows: Optional[int], unavailable: bool) -> str:
    """Port of the section's Congress branch (`_CHAIN`, pinned by the guard): `congress_rows`
    None = no block, else the number of trades in it."""
    if locked:
        return "lock"
    if congress_rows:
        return "card (incomplete)" if unavailable else "card"
    return "couldn't be loaded" if unavailable else "no trades"


@pytest.mark.parametrize("locked,rows,unavailable,expected", [
    (True, None, False, "lock"),             # what a Free plan is sent
    (True, None, True, "lock"),              # a lock is never a read failure
    (True, 0, False, "lock"),                # an empty block under a lock is still a lock
    (True, 4, False, "lock"),                # rows under a lock (mixed servers): never drawn
    (False, None, False, "no trades"),       # old report / paid plan with no trades
    (False, None, True, "couldn't be loaded"),
    (False, 0, False, "no trades"),
    (False, 3, False, "card"),
    (False, 3, True, "card (incomplete)"),
])
def test_the_lock_wins_every_congress_state(locked, rows, unavailable, expected):
    assert _congress_state(locked, rows, unavailable) == expected
