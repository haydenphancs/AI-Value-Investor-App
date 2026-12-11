"""Source-scan guards over the Portfolio Insights card UI for diversification score v2
(batch 2, 2026-12-10, package I2).

There is no XCTest target, so the UI invariants below are pinned from Python by reading the
Swift source:

  * ISOLATION (the owner's first concern): the weekly summary card and the "Ask Cay AI about
    this portfolio" entry are mounted for the ACTIVE portfolio only, keyed `.id(portfolioId)`
    so a switch tears the old one down, never over the offline estimate, and the Ask entry
    only while the LIVE insights answer said `ask_cay_ai: true` — never from a snapshot or
    the estimate (both halves: the ViewModel's live-answer id AND the score on screen).
  * WORDING: "the whole" comes from the donut's slice count, never `sectorCount` (v2 counts
    KNOWN groups only); "Smaller sectors" / "Other" / "Funds" are the backend's labels; a
    look-through status this build does not know reads "Shown whole", never a split; a
    `partial` answer says so in plain words; "at least" appears only for a `lower_bound` row;
    when the top sector's share came partly through a fund, the industries line says it
    covers directly held stocks only (the backend's `_concentration_v2` is pinned to match).
  * METHOD: the "How this score works" sheet quotes the backend's own numbers (20 holdings,
    6 sectors, 60 / 40 / 100 points) and holds no advice word; it is torn down by a
    presentation reset like every other sheet.
  * v1 UNCHANGED: every v2 line is gated on `usesBreadthScale`.

Per `.claude/rules/testing.md` §3: comments stripped (and previews cut) before asserting,
each check brace-bound to its declaration, and each check MUTATION-TESTED IN MEMORY below
(`test_each_guard_fails_on_its_mutation`): the real source is mutated as a string and the
check must fail on it — the Swift files on disk are never edited.
"""

import re
from pathlib import Path
from typing import Callable

import pytest

from app.services.portfolio_breadth import (
    CRYPTO_GROUP, POSITION_BUDGET, POSITION_BUDGET_ALONE, POSITION_LABEL, SECTOR_BUDGET,
    SECTOR_LABEL, TARGET_EFFECTIVE_HOLDINGS, TARGET_EFFECTIVE_SECTORS,
)
from app.services.portfolio_lookthrough import (
    BONDS_BUCKET, COMMODITIES_BUCKET, CURRENCIES_BUCKET, FUND_BUCKET, OTHER_LABEL,
    OVERLAP_MAX_ROWS, SMALLER_SECTORS,
)

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_CARD = _IOS / "Views/Molecules/DiversificationCard.swift"
_LOOK = _IOS / "Views/Molecules/LookThroughSummaryView.swift"
_SHEET = _IOS / "Views/Molecules/DiversificationMethodologySheet.swift"
_SECTION = _IOS / "Views/Organisms/PortfolioInsightsSection.swift"
_SCREEN = _IOS / "Views/Screens/TrackingView.swift"
_ASK = _IOS / "Views/Organisms/PortfolioAskCayAIEntry.swift"
_BREADTH = _IOS / "Core/Utilities/DiversificationCalculator.swift"


# ── helpers ─────────────────────────────────────────────────────────────────────────────


def _cut_line_comment(line: str) -> str:
    """`line` up to the first `//` that starts OUTSIDE a string literal: a trailing comment
    goes, the slashes of a `"https://…"` literal stay, and an escaped `\\"` inside a literal
    does not end it."""
    in_string = False
    i = 0
    while i < len(line):
        ch = line[i]
        if in_string:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif line.startswith("//", i):
            return line[:i]
        i += 1
    return line


def _strip_comments(src: str) -> str:
    """Drop `/* … */` blocks and EVERY `//` comment — whole-line and trailing. Stripping only
    whole-line comments let a revert pass that kept the old line as a trailing `// was: …`
    (skeptic review, 2026-12-10). Line structure is kept."""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join(_cut_line_comment(line) for line in src.split("\n"))


def _without_previews(src: str) -> str:
    at = src.find("#Preview")
    return src if at == -1 else src[:at]


def _code_of(raw: str) -> str:
    return _without_previews(_strip_comments(raw))


def _raw(path: Path) -> str:
    assert path.exists(), f"{path} moved — update this guard, do not delete it"
    return path.read_text(encoding="utf-8")


def _decl_body(src: str, prefix: str) -> str:
    at = src.find(prefix)
    assert at != -1, f"{prefix!r} not found — this guard has drifted"
    start = src.index("{", at)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after {prefix!r}")


def _flat(src: str) -> str:
    """Whitespace collapsed to single spaces, so a re-wrapped line still matches."""
    return re.sub(r"\s+", " ", src)


def _literals(src: str) -> list[str]:
    return re.findall(r'"((?:[^"\\\n]|\\.)*)"', src)


# ── 0. Anti-vacuity ─────────────────────────────────────────────────────────────────────


def test_the_comment_stripper_and_preview_cut_actually_work():
    raw = _raw(_SECTION)
    phrase = "Both halves must agree"
    assert phrase in raw, "the section's askCayAIEntryId doc comment moved"
    assert phrase not in _code_of(raw)
    look = _raw(_LOOK)
    assert "#Preview" in look and "#Preview" not in _code_of(look)
    assert 'symbol: "SCHD"' in look and 'symbol: "SCHD"' not in _code_of(look), (
        "the preview's sample fund leaked past the preview cut"
    )


def test_the_comment_stripper_cuts_trailing_comments_but_never_string_slashes():
    src = "\n".join((
        "guard let id else { return nil } // was: guard let id, ok else { return nil }",
        'let url = "https://example.com/a//b" // tail',
        "    // a whole-line comment",
        'let quoted = "say \\"//\\" here" + rest // gone',
        "let a = 1 /* block */ + 2",
    ))
    out = _strip_comments(src).split("\n")
    assert len(out) == 5, "line structure must be kept"
    assert out[0].rstrip() == "guard let id else { return nil }"
    assert out[1].rstrip() == 'let url = "https://example.com/a//b"'
    assert out[2].strip() == ""
    assert out[3].rstrip() == 'let quoted = "say \\"//\\" here" + rest'
    assert out[4] == "let a = 1  + 2"


# ── 1. Isolation: the Ask entry ─────────────────────────────────────────────────────────


def _check_ask_entry_gate(section_raw: str) -> None:
    code = _code_of(section_raw)
    gate = _flat(_decl_body(code, "static func askCayAIEntryId("))
    assert "guard let liveAnswerId, !score.isOfflineEstimate, score.askCayAI == true else { return nil }" in gate, (
        "the Ask entry id no longer needs BOTH the live-answer id and the score's own cue"
    )
    assert "return liveAnswerId" in gate
    entries = _flat(_decl_body(code, "private func cayAIEntries("))
    assert "if let askId = Self.askCayAIEntryId(askCayAIPortfolioId, score: score) {" in entries, (
        "the Ask entry is mounted without the live-answer gate"
    )
    m = re.search(r"PortfolioAskCayAIEntry\(portfolioId: askId\)(.*?)\}", entries)
    assert m, "the Ask entry is not built from the gated id"
    chain = m.group(1)
    assert ".id(askId)" in chain, "the Ask entry is not keyed by its portfolio id"
    assert ".padding(" not in chain, "fixed padding leaves a gap when the entry steps aside"
    assert code.count("PortfolioAskCayAIEntry(") == 1, "a second, ungated Ask entry"


def _check_screen_passes_live_answer(screen_raw: str) -> None:
    section = _flat(_decl_body(_code_of(screen_raw), "private var insightsSection: some View {"))
    assert "askCayAIPortfolioId: viewModel.portfolioInsightsAskCayAIPortfolioId" in section, (
        "the screen no longer feeds the Ask entry from the live-answer gate"
    )
    assert section.count("askCayAIPortfolioId:") == 1


def test_the_ask_entry_mounts_only_for_a_live_answer_about_the_active_portfolio():
    _check_ask_entry_gate(_raw(_SECTION))
    _check_screen_passes_live_answer(_raw(_SCREEN))


def test_no_other_view_mounts_the_ask_entry():
    """Only the section mounts it (its own file's preview aside): a second call site would
    bypass the live-answer gate."""
    offenders = []
    for path in sorted((_IOS / "Views").rglob("*.swift")):
        if path in (_ASK, _SECTION):
            continue
        if "PortfolioAskCayAIEntry(" in _strip_comments(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(_IOS)))
    assert not offenders, offenders


# ── 2. Isolation: the weekly summary card ───────────────────────────────────────────────


def _check_digest_mount(section_raw: str) -> None:
    code = _code_of(section_raw)
    entries = _flat(_decl_body(code, "private func cayAIEntries("))
    assert "if let digestId = digestPortfolioId, !score.isOfflineEstimate {" in entries, (
        "the summary card can mount over the offline estimate"
    )
    # The refresh token re-reads on pull-to-refresh (review b2 #9); the id still keys the card.
    m = re.search(
        r"PortfolioDigestSection\(portfolioId: digestId, refreshToken: digestRefreshToken\)(.*?)\}", entries
    )
    assert m and ".id(digestId)" in m.group(1), "the summary card is not keyed by its portfolio id"
    assert ".id(digestRefreshToken)" not in entries, (
        "keying the card by the refresh count rebuilds its ViewModel (and drops a POST) on every refresh"
    )
    assert code.count("PortfolioDigestSection(") == 1


def _check_entries_live_in_the_score_branch(section_raw: str) -> None:
    """The two surfaces sit in the server-answer branch only — never in the gate, resolving,
    failed or empty states."""
    content = _decl_body(_code_of(section_raw), "private var content: some View {")
    start = content.find("} else if let score = score {")
    end = content.find("} else if isResolving {")
    assert -1 < start < end, "the section's branch order drifted — update this guard"
    branch = content[start:end]
    assert "cayAIEntries(for: score)" in branch
    assert content.count("cayAIEntries(") == 1, "the Cay AI surfaces are mounted outside the score branch"


def _check_screen_passes_active_live_id(screen_raw: str) -> None:
    section = _flat(_decl_body(_code_of(screen_raw), "private var insightsSection: some View {"))
    assert (
        "let digestPortfolioId: String? = viewModel.canEditHoldings "
        "? viewModel.portfolioStore.activePortfolioId : nil"
    ) in section, "the summary card is not tied to the ACTIVE portfolio's LIVE rows"
    assert "digestPortfolioId: digestPortfolioId" in section
    assert "digestRefreshToken: viewModel.refreshGeneration" in section, (
        "a pull-to-refresh no longer re-reads the summary card (review b2 #9)"
    )


def test_the_summary_card_mounts_for_the_active_portfolio_only():
    _check_digest_mount(_raw(_SECTION))
    _check_entries_live_in_the_score_branch(_raw(_SECTION))
    _check_screen_passes_active_live_id(_raw(_SCREEN))


# ── 3. Wording ──────────────────────────────────────────────────────────────────────────


def _check_whole_wording(card_raw: str) -> None:
    section = _decl_body(_code_of(card_raw), "private func concentrationSection(")
    assert "let sectorIsWhole = score.sectorAllocations.count <= 1" in section
    assert "score.sectorCount" not in section, "whole-book wording reads sectorCount (known groups only on v2)"
    assert "isWhole: sectorIsWhole" in section


def test_whole_wording_comes_from_the_slice_count():
    _check_whole_wording(_raw(_CARD))


def _check_breakdown_notes(card_raw: str) -> None:
    code = _code_of(card_raw)
    notes = _flat(_decl_body(code, "static func breakdownNotes("))
    assert notes.startswith("{ guard breadthScale else { return [] }"), "v1 answers grow v2 notes"
    for token in (
        "names.contains(DiversificationBreadth.smallerSectors)",
        "names.contains(DiversificationBreadth.otherLabel)",
        "names.contains(DiversificationBreadth.fundBucket)",
    ):
        assert token in notes, f"breakdown note keyed on a literal, not the shared label ({token})"
    assert '"Other: value whose sector is not known."' in notes, "'Other' must say UNKNOWN"
    assert '"Company size is shown for reference and is not scored."' in notes
    rollup = _flat(_decl_body(code, "static func smallerSectorsLine("))
    assert "shareText(member.percentage, isWhole: false)" in rollup
    section = _flat(_decl_body(code, "private var breakdownSection: some View {"))
    assert "breadthScale: score.usesBreadthScale" in section
    assert "rollup: score.sectorRollup" in section


def test_the_breakdown_notes_are_v2_only_and_use_the_shared_labels():
    _check_breakdown_notes(_raw(_CARD))


def test_the_swift_labels_equal_the_backend_labels():
    breadth = _strip_comments(_raw(_BREADTH))
    for name, value in (
        ("smallerSectors", SMALLER_SECTORS), ("otherLabel", OTHER_LABEL),
        ("fundBucket", FUND_BUCKET), ("cryptoGroup", CRYPTO_GROUP),
    ):
        assert f'static let {name} = "{value}"' in breadth, f"DiversificationBreadth.{name} != backend {value!r}"
    kinds = _decl_body(_code_of(_raw(_LOOK)), "static func fundKindText(")
    for bucket in (BONDS_BUCKET, COMMODITIES_BUCKET, CURRENCIES_BUCKET):
        assert f'case "{bucket}":' in kinds, f"the fund kind misses the backend bucket {bucket!r}"
    assert "case DiversificationBreadth.cryptoGroup:" in kinds


def _check_fund_status(look_raw: str) -> None:
    code = _code_of(look_raw)
    status = _flat(_decl_body(code, "static func statusText("))
    # Only the KNOWN split statuses count as looked into: never `!= .whole`, which would read
    # a status this build does not know (`.other`) as a split.
    assert "let sectors = fund.sectorsStatus == .split" in status
    assert "let holdings = fund.holdingsStatus == .lookedThrough" in status
    assert "!=" not in status, "an unknown status reads as looked through"
    assert "return wholeText(fund)" in status
    whole = _flat(_decl_body(code, "static func wholeText("))
    assert "default:" not in whole, "a new reason must get its own phrase, not a catch-all"
    assert 'case .shownWhole, .other: return "Shown whole"' in whole, (
        "a fund kept whole for its structure, or for an unknown reason, must say only 'Shown whole'"
    )


def test_an_unknown_status_reads_shown_whole():
    _check_fund_status(_raw(_LOOK))


def _check_partial_and_lower_bound(look_raw: str) -> None:
    code = _code_of(look_raw)
    assert 'static let partialNote = "Some funds could not be broken down right now."' in code
    body = _flat(_decl_body(code, "var body: some View {"))
    assert "if lookThrough.status == .partial { caption(Self.partialNote) }" in body, (
        "a partial answer no longer says so"
    )
    total = _flat(_decl_body(code, "static func overlapTotalText("))
    assert 'return row.lowerBound ? "at least \\(total) in total" : "\\(total) in total"' in total
    assert code.count("at least") == 1, "'at least' printed without lowerBound"


def test_partial_and_lower_bound_are_stated_honestly():
    _check_partial_and_lower_bound(_raw(_LOOK))


def test_the_overlap_rows_are_capped_like_the_server():
    code = _code_of(_raw(_LOOK))
    assert f"static let maxOverlapRows = {OVERLAP_MAX_ROWS}" in code


def _check_as_of_in_utc(look_raw: str) -> None:
    code = _code_of(look_raw)
    for name in ("isoDay", "shortDay"):
        fmt = _flat(_decl_body(code, f"private static let {name}: DateFormatter = {{"))
        assert 'formatter.locale = Locale(identifier: "en_US_POSIX")' in fmt
        assert "formatter.timeZone = TimeZone(secondsFromGMT: 0)" in fmt, (
            f"{name} reads a calendar day in the phone's zone (Denver shows the day before)"
        )
    as_of = _flat(_decl_body(code, "static func asOfText("))
    assert ".filter { $0.sectorsStatus == .split || $0.holdingsStatus == .lookedThrough }" in as_of, (
        "the as-of day may come from a fund that was not looked into"
    )


def test_the_as_of_day_is_read_in_utc_from_looked_through_funds():
    _check_as_of_in_utc(_raw(_LOOK))


# ── 4. The look-through block and the methodology sheet ────────────────────────────────


def _check_card_gates(card_raw: str) -> None:
    code = _code_of(card_raw)
    shown = _flat(_decl_body(code, "private var shownLookThrough: PortfolioLookThrough? {"))
    assert "guard score.usesBreadthScale, !score.isOfflineEstimate," in shown, (
        "the look-through block can render on a v1 answer or the offline estimate"
    )
    body = _flat(_decl_body(code, "var body: some View {"))
    assert ".sheet(isPresented: $showsMethodology) { DiversificationMethodologySheet() }" in body
    assert ".onPresentationReset { showsMethodology = false }" in body, (
        "a widget or push tap would land under the methodology sheet"
    )
    bars = _flat(_decl_body(code, "private var pointBars: some View {"))
    assert "if score.usesBreadthScale { methodologyButton" in bars, "the v2 sheet opens from a v1 card"
    assert code.count("showsMethodology = true") == 1


def test_the_look_through_block_and_method_sheet_are_v2_only():
    _check_card_gates(_raw(_CARD))


_INDUSTRIES_SCOPE = "Industries cover directly held stocks only, not holdings inside funds."


def _check_industries_scope(card_raw: str) -> None:
    """The top sector's share counts value seen inside funds, but its industries list direct
    stocks only: the card says so exactly when some of the TOP sector came through a fund."""
    code = _code_of(card_raw)
    assert f'static let industriesScopeText = "{_INDUSTRIES_SCOPE}"' in code
    note = _flat(_decl_body(code, "static func industriesScopeNote("))
    assert "guard breadthScale, let lookThrough, lookThrough.sectorsSplit else { return nil }" in note, (
        "the industries note can appear on a v1 answer or a book whose funds were not split"
    )
    assert "share.name == topSector && share.percentage.isFinite && share.percentage > 0" in note, (
        "the industries note can appear when no fund fed the TOP sector"
    )
    assert "return viaFunds ? industriesScopeText : nil" in note
    section = _flat(_decl_body(code, "private func concentrationSection("))
    industries = section.find("if !c.topSectorIndustries.isEmpty {")
    call = section.find(
        "if let scope = Self.industriesScopeNote(topSector: c.topSector, "
        "lookThrough: shownLookThrough, breadthScale: score.usesBreadthScale) { Text(scope)"
    )
    assert -1 < industries < call, "the industries note is not drawn under the industries line"
    assert code.count("industriesScopeNote(") == 2, "a second, ungated industries note"


def test_the_industries_line_says_it_covers_direct_stocks_only():
    _check_industries_scope(_raw(_CARD))


def test_the_backend_still_lists_industries_from_direct_stocks_only():
    """The card's sentence is only true while `_concentration_v2` reads industries from STOCK
    rows (a fund's constituents carry no industry). If the server starts drawing them from
    inside funds, this fails and the sentence must change with it."""
    import inspect

    from app.services import portfolio_insights_service as svc

    source = inspect.getsource(svc._concentration_v2)
    assert 'if _v2_kind(h) != "stock" or _v2_group(h) != top_sector:' in source
    assert "lookthrough" not in source.split("industries: List[AllocationResponse] = []")[1].split(
        "def _top(")[0], "industries now read the look-through"


def _sheet_copy(sheet_raw: str) -> str:
    return " ".join(_literals(_code_of(sheet_raw)))


def _check_method_numbers(sheet_raw: str) -> None:
    copy = _sheet_copy(sheet_raw)
    holdings = int(TARGET_EFFECTIVE_HOLDINGS)
    sectors = int(TARGET_EFFECTIVE_SECTORS)
    assert holdings == TARGET_EFFECTIVE_HOLDINGS and sectors == TARGET_EFFECTIVE_SECTORS
    assert f"Full points at about {holdings} holdings of equal size" in copy
    assert f"Full points at about {sectors} sectors of equal size" in copy
    assert f"{POSITION_LABEL} · up to {POSITION_BUDGET} points" in copy
    assert f"{SECTOR_LABEL} · up to {SECTOR_BUDGET} points" in copy
    assert f"{POSITION_LABEL} carries all {POSITION_BUDGET_ALONE} points" in copy
    assert "It is not part of the score" in copy, "the sheet must say company size is not scored"
    assert "not personalized investment advice" in copy


def test_the_method_sheet_quotes_the_backend_numbers():
    _check_method_numbers(_raw(_SHEET))


# Words that would turn a description into advice. Word-bounded, case-insensitive.
_ADVICE = re.compile(
    r"\b(?:should|consider|rebalanc\w*|trim\w*|recommend\w*|buy\w*|sell\w*|sold|reduce|"
    r"increase|add more|you need|ought|must|too concentrated|over-?weight\w*|"
    r"under-?weight\w*|diversify your)\b",
    re.I,
)


def _advice_hits(text: str) -> list[str]:
    return sorted({m.group(0) for m in _ADVICE.finditer(text)})


def test_the_new_copy_holds_no_advice_word():
    sources = {
        "sheet": _sheet_copy(_raw(_SHEET)),
        "look-through": " ".join(_literals(_code_of(_raw(_LOOK)))),
    }
    card = _code_of(_raw(_CARD))
    for decl in ("static func breakdownNotes(", "private var methodologyButton: some View {",
                 "static func smallerSectorsLine("):
        sources[decl] = " ".join(_literals(_decl_body(card, decl)))
    scope = re.search(r'static let industriesScopeText = "([^"]*)"', card)
    assert scope, "the industries note moved — update this scan"
    sources["industriesScopeText"] = scope.group(1)
    hits = {name: _advice_hits(text) for name, text in sources.items() if _advice_hits(text)}
    assert not hits, f"advice wording in the score v2 copy: {hits}"


def test_the_advice_scan_is_not_vacuous():
    assert _advice_hits("You should trim this and rebalance.") == ["rebalance", "should", "trim"]
    assert _advice_hits("Too concentrated: consider selling.") == ["Too concentrated", "consider", "selling"]
    assert not _advice_hits("Holdings Spread · up to 60 points")


def test_the_new_views_size_with_dynamic_type():
    """No fixed widths and no one-line clamps on the new text: a large Dynamic Type size must
    wrap, never truncate."""
    for path in (_LOOK, _SHEET):
        code = _code_of(_raw(path))
        assert not re.search(r"\.frame\(width:", code), f"{path.name} fixes a width"
        assert ".lineLimit(1)" not in code, f"{path.name} clamps text to one line"


def _check_points_column_fits_its_text(card_raw: str) -> None:
    """Review b2 #10: score v2's Holdings Spread alone is out of 100, and "57/100" / "100/100"
    are wider than the old fixed 44 pt points column from the xLarge text size up, so the
    number was cut or wrapped mid-number ("57/10" over "0"). The points text is one line at its
    full width in BOTH layouts, its column is at least (never exactly) 44 pt, and the bar —
    the only flexible child — gives up the width."""
    bar_view = _decl_body(_code_of(card_raw), "private struct PointBar: View {")
    points = _flat(_decl_body(bar_view, "private var pointsLabel: some View {"))
    assert ".lineLimit(1)" in points, "the points text can wrap onto a second line"
    assert ".fixedSize(horizontal: true, vertical: false)" in points, (
        "the points text can be squeezed below its width (cut or wrapped mid-number)"
    )
    for shrink in ("minimumScaleFactor", "truncationMode"):
        assert shrink not in points, f"the points text is shrunk or truncated ({shrink})"
    body = _decl_body(bar_view, "var body: some View {")
    regular = _flat(body[body.index("} else {"):body.index("if let detail")])
    assert re.search(r"pointsLabel \.frame\(minWidth: 44, alignment: \.trailing\)", regular), (
        "the points column is no longer a minimum-width column"
    )
    assert not re.search(r"\.frame\(width: 44\b", _flat(bar_view)), (
        "a fixed 44 pt points column cuts \"100/100\""
    )
    between = regular[regular.index(" bar "):regular.index("pointsLabel")]
    assert ".frame(" not in between, "the bar has a fixed width: nothing gives way to the points"
    assert "pointsLabel" in _flat(body[:body.index("} else {")]), "the accessibility layout lost the points"


def test_the_points_column_fits_score_v2_points():
    _check_points_column_fits_its_text(_raw(_CARD))


# ── 5. Mutation tests (in memory; the Swift files are never edited) ─────────────────────


_MUTATIONS: list[tuple[str, Path, Callable[[str], None], str, str]] = [
    ("ask-drops-live-cue", _SECTION, _check_ask_entry_gate,
     "!score.isOfflineEstimate, score.askCayAI == true else", "!score.isOfflineEstimate else"),
    ("ask-allows-estimate", _SECTION, _check_ask_entry_gate,
     "guard let liveAnswerId, !score.isOfflineEstimate,", "guard let liveAnswerId,"),
    # A revert that keeps the old line as a trailing comment (the comment stripper must cut it).
    ("ask-revert-kept-as-trailing-comment", _SECTION, _check_ask_entry_gate,
     "guard let liveAnswerId, !score.isOfflineEstimate, score.askCayAI == true else { return nil }",
     "guard let liveAnswerId else { return nil } // was: guard let liveAnswerId, "
     "!score.isOfflineEstimate, score.askCayAI == true else { return nil }"),
    ("ask-unkeyed", _SECTION, _check_ask_entry_gate, ".id(askId)", ""),
    ("ask-padded", _SECTION, _check_ask_entry_gate,
     ".id(askId)", ".id(askId)\n                .padding(.top, AppSpacing.xs)"),
    ("ask-from-raw-id", _SECTION, _check_ask_entry_gate,
     "if let askId = Self.askCayAIEntryId(askCayAIPortfolioId, score: score) {",
     "if let askId = askCayAIPortfolioId {"),
    ("screen-ask-from-store", _SCREEN, _check_screen_passes_live_answer,
     "askCayAIPortfolioId: viewModel.portfolioInsightsAskCayAIPortfolioId",
     "askCayAIPortfolioId: viewModel.portfolioStore.activePortfolioId"),
    ("digest-over-estimate", _SECTION, _check_digest_mount,
     "if let digestId = digestPortfolioId, !score.isOfflineEstimate {",
     "if let digestId = digestPortfolioId {"),
    ("digest-unkeyed", _SECTION, _check_digest_mount, ".id(digestId)", ""),
    ("digest-keyed-by-refresh", _SECTION, _check_digest_mount,
     ".id(digestId)", ".id(digestId)\n                .id(digestRefreshToken)"),
    ("digest-no-refresh-token", _SECTION, _check_digest_mount,
     "PortfolioDigestSection(portfolioId: digestId, refreshToken: digestRefreshToken)",
     "PortfolioDigestSection(portfolioId: digestId, refreshToken: 0)"),
    ("screen-digest-no-refresh", _SCREEN, _check_screen_passes_active_live_id,
     "digestRefreshToken: viewModel.refreshGeneration,", "digestRefreshToken: 0,"),
    ("entries-in-empty-state", _SECTION, _check_entries_live_in_the_score_branch,
     "} else if isResolving {", "} else if isResolving {\n                cayAIEntries(for: score)"),
    ("screen-digest-over-snapshot", _SCREEN, _check_screen_passes_active_live_id,
     "viewModel.canEditHoldings\n            ? viewModel.portfolioStore.activePortfolioId : nil",
     "viewModel.portfolioStore.activePortfolioId"),
    ("whole-from-sectorcount", _CARD, _check_whole_wording,
     "let sectorIsWhole = score.sectorAllocations.count <= 1", "let sectorIsWhole = score.sectorCount <= 1"),
    ("notes-on-v1", _CARD, _check_breakdown_notes, "guard breadthScale else { return [] }\n", ""),
    ("other-means-small", _CARD, _check_breakdown_notes,
     '"Other: value whose sector is not known."', '"Other: smaller sectors."'),
    ("unknown-status-split", _LOOK, _check_fund_status,
     "let sectors = fund.sectorsStatus == .split", "let sectors = fund.sectorsStatus != .whole"),
    ("unknown-reason-labelled", _LOOK, _check_fund_status,
     "case .shownWhole, .other:", "case .shownWhole:\n            return \"Shown whole\"\n        default:"),
    ("partial-silent", _LOOK, _check_partial_and_lower_bound,
     "if lookThrough.status == .partial {", "if lookThrough.status == .complete {"),
    ("at-least-always", _LOOK, _check_partial_and_lower_bound,
     'row.lowerBound ? "at least \\(total) in total" : "\\(total) in total"',
     '"at least \\(total) in total"'),
    ("as-of-local-zone", _LOOK, _check_as_of_in_utc, "formatter.timeZone = TimeZone(secondsFromGMT: 0)\n", ""),
    ("look-through-on-estimate", _CARD, _check_card_gates,
     "guard score.usesBreadthScale, !score.isOfflineEstimate,", "guard score.usesBreadthScale,"),
    ("look-through-revert-kept-as-trailing-comment", _CARD, _check_card_gates,
     "guard score.usesBreadthScale, !score.isOfflineEstimate,",
     "guard score.usesBreadthScale, // was: guard score.usesBreadthScale, !score.isOfflineEstimate,"),
    ("industries-note-on-v1", _CARD, _check_industries_scope,
     "guard breadthScale, let lookThrough, lookThrough.sectorsSplit else",
     "guard let lookThrough, lookThrough.sectorsSplit else"),
    ("industries-note-without-fund-share", _CARD, _check_industries_scope,
     "share.name == topSector && share.percentage.isFinite && share.percentage > 0",
     "share.name == topSector"),
    ("industries-note-ungated-look-through", _CARD, _check_industries_scope,
     "lookThrough: shownLookThrough,", "lookThrough: score.lookThrough,"),
    ("industries-note-wrong-claim", _CARD, _check_industries_scope,
     "directly held stocks only, not holdings inside funds", "every holding, funds included"),
    ("sheet-not-reset", _CARD, _check_card_gates,
     ".onPresentationReset {\n            showsMethodology = false\n        }", ".onPresentationReset {\n        }"),
    ("button-on-v1", _CARD, _check_card_gates,
     "if score.usesBreadthScale {\n                methodologyButton", "if true {\n                methodologyButton"),
    ("method-wrong-target", _SHEET, _check_method_numbers,
     "about 20 holdings of equal size", "about 15 holdings of equal size"),
    ("method-wrong-budget", _SHEET, _check_method_numbers, "up to 40 points", "up to 35 points"),
    # Review b2 #10: the points column must fit "100/100".
    ("points-fixed-column", _CARD, _check_points_column_fits_its_text,
     "pointsLabel\n                        .frame(minWidth: 44, alignment: .trailing)",
     "pointsLabel\n                        .frame(width: 44, alignment: .trailing)"),
    ("points-fixed-column-kept-as-trailing-comment", _CARD, _check_points_column_fits_its_text,
     ".frame(minWidth: 44, alignment: .trailing)",
     ".frame(width: 44, alignment: .trailing) // was: .frame(minWidth: 44, alignment: .trailing)"),
    ("points-squeezable", _CARD, _check_points_column_fits_its_text,
     "            .lineLimit(1)\n            .fixedSize(horizontal: true, vertical: false)\n",
     "            .lineLimit(1)\n"),
    ("points-wrap", _CARD, _check_points_column_fits_its_text,
     "            .lineLimit(1)\n            .fixedSize(horizontal: true, vertical: false)\n",
     "            .fixedSize(horizontal: true, vertical: false)\n"),
    ("points-shrunk", _CARD, _check_points_column_fits_its_text,
     "            .lineLimit(1)\n            .fixedSize(horizontal: true, vertical: false)\n",
     "            .lineLimit(1)\n            .minimumScaleFactor(0.5)\n"),
    ("bar-fixed-width", _CARD, _check_points_column_fits_its_text,
     "                    bar\n                    pointsLabel",
     "                    bar\n                        .frame(width: 80)\n                    pointsLabel"),
]


@pytest.mark.parametrize(
    "label, path, check, old, new", _MUTATIONS, ids=[m[0] for m in _MUTATIONS],
)
def test_each_guard_fails_on_its_mutation(label, path, check, old, new):
    raw = _raw(path)
    assert old in raw, f"[{label}] the mutation anchor moved — update the mutation, not the guard"
    check(raw)  # the real source passes
    mutated = raw.replace(old, new, 1)
    assert mutated != raw
    with pytest.raises(AssertionError):
        check(mutated)
