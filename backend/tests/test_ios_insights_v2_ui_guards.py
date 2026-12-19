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
  * THE 1.04 CARD (batch 3, 2026-12-11, owner: "just 2 or 3 about the holdings spread and
    sector spread ... put all the detail ... inside the how this score works"; "Like 1.04"):
    the card draws the overall block, the Sector / Size chart with only the Size tab's "not
    scored" line, and the bars as label + bar + points. The reason lines, the concentration
    rows, "Inside your funds" and the slice notes live in the sheet, which is built from the
    card's own `score` — so the wording and gating rules above are pinned in the SHEET now.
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
_SNAPSHOTS_CARD = _IOS / "Views/Molecules/PortfolioSnapshotsCard.swift"
_DIGEST_SECTION = _IOS / "Views/Organisms/PortfolioDigestSection.swift"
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
    entries = _flat(_decl_body(code, "private func askCayAI("))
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
    entries = _flat(_decl_body(code, "private func weeklySummary("))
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
    for mount in ("weeklySummary(", "askCayAI("):
        assert f"{mount}for: score)" in branch, f"{mount} is not mounted"
        assert content.count(mount) == 1, "the Cay AI surfaces are mounted outside the score branch"


def _check_card_order(section_raw: str) -> None:
    """Owner 2026-12-18: "the order: weekly top movers, Snapshots, then diversification card". Then
    the Ask entry, Edit holdings and the Data Disclaimer. Every card after the first keeps the same
    gap (the host's xs plus the card's own xs)."""
    content = _decl_body(_code_of(section_raw), "private var content: some View {")
    branch = content[content.find("} else if let score = score {"):content.find("} else if isResolving {")]
    parts = ("weeklySummary(for: score)", "PortfolioSnapshotsCard(", "DiversificationCard(",
             "askCayAI(for: score)", "onConfigureTapped?()", "AnalysisDisclaimerText(")
    at = [branch.find(part) for part in parts]
    assert -1 not in at and at == sorted(at), f"the cards are out of order: {dict(zip(parts, at))}"
    assert all(branch.count(part) == 1 for part in parts[:4]), "a card is drawn twice"
    flat = _flat(branch)
    assert "uncountedLine: uncountedLine) .padding(.top, AppSpacing.xs)" in flat, "the Diversification card lost its gap"
    assert "startsExpanded: true) .padding(.top, AppSpacing.xs)" in flat, "the Snapshots card lost its gap"


def test_the_three_cards_are_in_the_owners_order():
    _check_card_order(_raw(_SECTION))


def _check_title_style(anchor: str, what: str):
    """Owner 2026-12-18: "Diversification" keeps the size and font of the "Snapshots" and "Weekly Top
    Movers" titles. One check per card: the title's font, in that card's own file."""
    def check(raw: str) -> None:
        flat = _flat(_code_of(raw))
        assert flat.count(anchor) == 1, f"the {what} title is not headingSmall like the other two card titles"
    return check


_check_diversification_title = _check_title_style(
    'Text("Diversification") .font(AppTypography.headingSmall) .foregroundColor(AppColors.textPrimary)',
    "Diversification")
_check_snapshots_title = _check_title_style(
    'Text("Snapshots") .font(AppTypography.headingSmall) .foregroundColor(AppColors.textPrimary)', "Snapshots")
_check_movers_title = _check_title_style(
    "title: PortfolioDigestCopy.title, trailing: week, titleFont: AppTypography.headingSmall,", "Weekly Top Movers")


def test_the_three_card_titles_share_one_style():
    _check_diversification_title(_raw(_CARD))
    _check_snapshots_title(_raw(_SNAPSHOTS_CARD))
    _check_movers_title(_raw(_DIGEST_SECTION))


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


def _check_whole_wording(sheet_raw: str) -> None:
    """The concentration rows moved to the sheet (batch 3): "the whole" is still the donut's
    SLICE count there, never `sectorCount`."""
    section = _decl_body(_code_of(sheet_raw), "private func concentrationSection(")
    assert "let sectorIsWhole = score.sectorAllocations.count <= 1" in section
    assert "score.sectorCount" not in section, "whole-book wording reads sectorCount (known groups only on v2)"
    assert "isWhole: sectorIsWhole" in section


def test_whole_wording_comes_from_the_slice_count():
    _check_whole_wording(_raw(_SHEET))


_SIZE_NOT_SCORED = "Company size is shown for reference and is not scored."
_OTHER_NOTE = "Other: value whose sector is not known."
_SLICE_NOTES = (
    _OTHER_NOTE,
    "Funds: funds shown whole, not split by sector.",
    "Funds: all funds together, not sorted by company size.",
)


def _check_card_size_note(card_raw: str) -> None:
    """The ONE footnote the card keeps: the Size tab of a v2 answer says size is not scored.
    Never on the Sector tab, never on a v1 answer, and no slice note left on the card."""
    code = _code_of(card_raw)
    assert f'static let sizeNotScoredText = "{_SIZE_NOT_SCORED}"' in code
    note = _flat(_decl_body(code, "static func breakdownNote("))
    assert note == "{ guard breadthScale, breakdown == .size else { return nil } return sizeNotScoredText }", (
        "the size line can appear on the Sector tab or a v1 answer, or says something else"
    )
    section = _flat(_decl_body(code, "private var breakdownSection: some View {"))
    assert "if let note = Self.breakdownNote(activeBreakdown, breadthScale: score.usesBreadthScale) {" in section
    for gone in _SLICE_NOTES:
        assert gone not in code, f"a slice note is back on the card (it lives in the sheet): {gone!r}"
    for gone in ("DiversificationBreadth.smallerSectors", "sectorRollup", "breakdownNotes("):
        assert gone not in code, f"the card builds the slice notes again ({gone})"


def test_the_card_keeps_only_the_size_tab_line():
    _check_card_size_note(_raw(_CARD))


def _check_chart_notes(sheet_raw: str) -> None:
    code = _code_of(sheet_raw)
    notes = _flat(_decl_body(code, "static func chartNotes("))
    assert notes.startswith("{ guard breadthScale else { return [] }"), "v1 answers grow v2 notes"
    for token in (
        "sectorNames.contains(DiversificationBreadth.smallerSectors)",
        "sectorNames.contains(DiversificationBreadth.otherLabel)",
        "sectorNames.contains(DiversificationBreadth.fundBucket)",
        "sizeNames.contains(DiversificationBreadth.fundBucket)",
    ):
        assert token in notes, f"slice note keyed on a literal, not the shared label ({token})"
    assert "let sectorNames: Set<String> = Set(sectors.map(\\.name))" in notes
    assert "let sizeNames: Set<String> = Set(sizes.map(\\.name))" in notes
    for literal in _SLICE_NOTES:
        assert f'"{literal}"' in notes, f"slice note missing or reworded: {literal!r}"
    assert _SIZE_NOT_SCORED not in code, "the size line is the card's, not the sheet's"
    rollup = _flat(_decl_body(code, "static func smallerSectorsLine("))
    assert "DiversificationCard.shareText(member.percentage, isWhole: false)" in rollup
    shown = _flat(_decl_body(code, "private var shownChartNotes: [String] {"))
    assert (
        "Self.chartNotes(sectors: score.sectorAllocations, sizes: score.marketcapAllocations, "
        "rollup: score.sectorRollup, breadthScale: score.usesBreadthScale)"
    ) in shown, "the sheet's slice notes are not built from the card's own answer"


def test_the_slice_notes_are_v2_only_and_use_the_shared_labels():
    _check_chart_notes(_raw(_SHEET))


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
    """The sheet opens from a v2 card only, is handed the card's CURRENT score (never a copy
    kept in state, which could outlive the answer on the card), and a presentation reset
    tears it down."""
    code = _code_of(card_raw)
    body = _flat(_decl_body(code, "var body: some View {"))
    assert ".sheet(isPresented: $showsMethodology) { DiversificationMethodologySheet(score: score) }" in body
    assert ".onPresentationReset { showsMethodology = false }" in body, (
        "a widget or push tap would land under the methodology sheet"
    )
    assert code.count("DiversificationMethodologySheet(") == 1, "a second sheet presentation"
    assert not re.search(r"@State[^\n]*DiversificationScore", code), (
        "the card keeps a copy of a score in state: the sheet could describe an answer the card no longer shows"
    )
    bars = _flat(_decl_body(code, "private var pointBars: some View {"))
    assert "if score.usesBreadthScale { methodologyButton" in bars, "the v2 sheet opens from a v1 card"
    assert code.count("showsMethodology = true") == 1


def _check_sheet_look_through_gate(sheet_raw: str) -> None:
    """"Inside your funds" moved into the sheet with the SAME gate: a v2 server answer about a
    book that holds a fund — never the offline estimate, never a v1 answer."""
    code = _code_of(sheet_raw)
    shown = _flat(_decl_body(code, "private var shownLookThrough: PortfolioLookThrough? {"))
    assert (
        "{ guard score.usesBreadthScale, !score.isOfflineEstimate, "
        "let lookThrough = score.lookThrough, !lookThrough.funds.isEmpty else { return nil } "
        "return lookThrough }"
    ) == shown, "the look-through block can render on a v1 answer, the offline estimate or no fund"
    part = _flat(_decl_body(code, "private var portfolioPart: some View {"))
    assert (
        "if let lookThrough = shownLookThrough { partCard { "
        "LookThroughSummaryView(lookThrough: lookThrough, holdingsCount: score.holdingsCount) } }"
    ) in part, "the look-through block is not drawn from the gated value"
    assert code.count("LookThroughSummaryView(") == 1, "a second, ungated look-through block"


def test_the_look_through_block_and_method_sheet_are_v2_only():
    _check_card_gates(_raw(_CARD))
    _check_sheet_look_through_gate(_raw(_SHEET))


_INDUSTRIES_SCOPE = "Industries cover directly held stocks only, not holdings inside funds."


def _check_industries_scope(sheet_raw: str) -> None:
    """The top sector's share counts value seen inside funds, but its industries list direct
    stocks only: the sheet (where the concentration rows moved, batch 3) says so exactly when
    some of the TOP sector came through a fund."""
    code = _code_of(sheet_raw)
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
    _check_industries_scope(_raw(_SHEET))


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
    """Every literal of the sheet (its method paragraphs AND the moved "Your portfolio"
    labels: concentration rows, slice notes, the industries note), of the look-through block
    and of the whole card."""
    sheet = _sheet_copy(_raw(_SHEET))
    # Anti-vacuity: the moved labels really are in the scanned text.
    for moved in ("Your portfolio", "Largest holding", "Top 3 holdings", _OTHER_NOTE, _INDUSTRIES_SCOPE):
        assert moved in sheet, f"{moved!r} left the sheet — update this scan"
    card = " ".join(_literals(_code_of(_raw(_CARD))))
    assert "How this score works" in card and _SIZE_NOT_SCORED in card, "the card scan drifted"
    sources = {
        "sheet": sheet,
        "look-through": " ".join(_literals(_code_of(_raw(_LOOK)))),
        "card": card,
    }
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
    # The regular (non-accessibility) layout: the `else` branch, brace-bound (batch 3: the bar
    # has no reason line any more, so the branch is bounded by its own braces).
    regular = _flat(_decl_body(body, "} else {"))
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


# ── 4b. Batch 3: the card back to the 1.04 shape, the detail in the sheet ──────────────


def _check_card_is_the_104_shape(card_raw: str) -> None:
    """The card draws no concentration rows, no "Inside your funds" block and no reason line
    (owner 2026-12-11: "Like 1.04"); a bar is label + bar + points, read by VoiceOver as the
    label and the points."""
    code = _code_of(card_raw)
    body = _flat(_decl_body(code, "var body: some View {"))
    assert body.startswith("{ VStack(alignment: .leading, spacing: AppSpacing.lg) { overallSection divider "
                           "breakdownSection if !score.subScores.isEmpty { divider pointBars } }"), (
        "the card's sections are no longer overall → breakdown → bars"
    )
    for gone in ("concentrationSection", "concentrationRow", "score.concentration", "LookThroughSummaryView",
                 "shownLookThrough", "lookThrough", "industriesScope", '"Largest holding"', '"Concentration"'):
        assert gone not in code, f"the card draws moved detail again ({gone})"
    assert not re.search(r"\bdetail\b", code), "the card reads a bar's reason line again"
    bar_view = _decl_body(code, "private struct PointBar: View {")
    assert re.search(r"\.accessibilityValue\(accessibilityPoints\)", bar_view), (
        "VoiceOver no longer reads the bar's points (or reads more than label + points)"
    )
    assert _flat(bar_view).count("Text(") == 2, "the bar draws text beyond its label and points"


def _check_sheet_holds_the_detail(sheet_raw: str) -> None:
    """Everything the card dropped is in the sheet's "Your portfolio" part, drawn only when
    the answer carries it."""
    code = _code_of(sheet_raw)
    assert "let score: DiversificationScore" in code, "the sheet no longer takes the card's score"
    part = _flat(_decl_body(code, "private var portfolioPart: some View {"))
    for token in (
        "let reasons = Self.reasonRows(score.subScores) if !reasons.isEmpty { partCard { reasonsSection(reasons) } }",
        "if let concentration = score.concentration { partCard { concentrationSection(concentration) } }",
        "let notes = shownChartNotes if !notes.isEmpty { partCard { chartNotesSection(notes) } }",
        "if score.isOfflineEstimate { caption(DiversificationCard.offlineEstimateText) }",
    ):
        assert token in part, f"'Your portfolio' lost a part or its gate: {token}"
    has = _flat(_decl_body(code, "private var hasPortfolioPart: Bool {"))
    assert has == (
        "{ if !Self.reasonRows(score.subScores).isEmpty { return true } "
        "if score.concentration != nil { return true } "
        "if shownLookThrough != nil { return true } "
        "return !shownChartNotes.isEmpty }"
    ), "'Your portfolio' is hidden when only one of its parts exists"
    rows = _flat(_decl_body(code, "static func reasonRows("))
    assert "guard let detail = sub.detail else { return false }" in rows
    assert "return !detail.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty" in rows, (
        "a bar with a blank reason line is drawn as an empty row"
    )
    reasons = _flat(_decl_body(code, "private func reasonsSection("))
    assert "Text(sub.label)" in reasons and 'Text(sub.detail ?? "")' in reasons, (
        "a reason line is no longer drawn under its bar's name"
    )
    concentration = _flat(_decl_body(code, "private func concentrationSection("))
    for label in ('"Largest holding"', '"Top 3 holdings"', '"Top 5 holdings"', '"Inside \\(c.topSector) ('):
        assert label in concentration, f"a concentration row is missing ({label})"
    assert "if count > 3 { concentrationRow(\"Top 3 holdings\"" in concentration
    assert "if count > 5 { concentrationRow(\"Top 5 holdings\"" in concentration
    body = _flat(_decl_body(code, "var body: some View {"))
    method = body.find("sectionTitle(Self.methodTitle)")
    assert -1 < body.find("if hasPortfolioPart { portfolioPart }") < method < body.find("ForEach(Self.points)"), (
        "'Your portfolio' no longer sits above the fixed method paragraphs"
    )


def test_the_card_is_the_104_shape_and_the_sheet_holds_the_detail():
    _check_card_is_the_104_shape(_raw(_CARD))
    _check_sheet_holds_the_detail(_raw(_SHEET))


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
     "} else if isResolving {", "} else if isResolving {\n                weeklySummary(for: score)"),
    ("ask-in-empty-state", _SECTION, _check_entries_live_in_the_score_branch,
     "} else if isResolving {", "} else if isResolving {\n                askCayAI(for: score)"),
    ("diversification-first-again", _SECTION, _check_card_order,
     "                weeklySummary(for: score)\n\n",
     "                DiversificationCard(score: score)\n\n                weeklySummary(for: score)\n\n"),
    ("diversification-title-bigger", _CARD, _check_diversification_title,
     'Text("Diversification")\n                    .font(AppTypography.headingSmall)',
     'Text("Diversification")\n                    .font(AppTypography.heading)'),
    ("snapshots-title-smaller", _SNAPSHOTS_CARD, _check_snapshots_title,
     'Text("Snapshots")\n            .font(AppTypography.headingSmall)',
     'Text("Snapshots")\n            .font(AppTypography.bodyEmphasis)'),
    ("movers-title-smaller", _DIGEST_SECTION, _check_movers_title,
     "            titleFont: AppTypography.headingSmall,\n", ""),
    ("movers-after-snapshots", _SECTION, _check_card_order,
     "                weeklySummary(for: score)\n\n", ""),
    ("movers-twice", _SECTION, _check_card_order,
     "                askCayAI(for: score)\n\n",
     "                weeklySummary(for: score)\n\n                askCayAI(for: score)\n\n"),
    ("diversification-gap", _SECTION, _check_card_order,
     "uncountedLine: uncountedLine)\n                    .padding(.top, AppSpacing.xs)", "uncountedLine: uncountedLine)"),
    ("screen-digest-over-snapshot", _SCREEN, _check_screen_passes_active_live_id,
     "viewModel.canEditHoldings\n            ? viewModel.portfolioStore.activePortfolioId : nil",
     "viewModel.portfolioStore.activePortfolioId"),
    ("whole-from-sectorcount", _SHEET, _check_whole_wording,
     "let sectorIsWhole = score.sectorAllocations.count <= 1", "let sectorIsWhole = score.sectorCount <= 1"),
    ("notes-on-v1", _SHEET, _check_chart_notes, "guard breadthScale else { return [] }\n", ""),
    ("other-means-small", _SHEET, _check_chart_notes,
     '"Other: value whose sector is not known."', '"Other: smaller sectors."'),
    ("size-funds-note-dropped", _SHEET, _check_chart_notes,
     "if sizeNames.contains(DiversificationBreadth.fundBucket) {",
     "if sizeNames.contains(\"Funds\") {"),
    ("chart-notes-from-another-answer", _SHEET, _check_chart_notes,
     "rollup: score.sectorRollup, breadthScale: score.usesBreadthScale)",
     "rollup: [], breadthScale: score.usesBreadthScale)"),
    ("smaller-sectors-own-rounding", _SHEET, _check_chart_notes,
     "\\(DiversificationCard.shareText(member.percentage, isWhole: false))",
     "\\(Int(member.percentage.rounded()))%"),
    ("size-note-on-sector-tab", _CARD, _check_card_size_note,
     "guard breadthScale, breakdown == .size else { return nil }", "guard breadthScale else { return nil }"),
    ("size-note-on-v1", _CARD, _check_card_size_note,
     "guard breadthScale, breakdown == .size else { return nil }", "guard breakdown == .size else { return nil }"),
    ("slice-note-back-on-card", _CARD, _check_card_size_note,
     "    static let sizeNotScoredText",
     "    static let otherNote = \"Other: value whose sector is not known.\"\n    static let sizeNotScoredText"),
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
    ("look-through-on-estimate", _SHEET, _check_sheet_look_through_gate,
     "guard score.usesBreadthScale, !score.isOfflineEstimate,", "guard score.usesBreadthScale,"),
    ("look-through-on-v1", _SHEET, _check_sheet_look_through_gate,
     "guard score.usesBreadthScale, !score.isOfflineEstimate,", "guard !score.isOfflineEstimate,"),
    ("look-through-revert-kept-as-trailing-comment", _SHEET, _check_sheet_look_through_gate,
     "guard score.usesBreadthScale, !score.isOfflineEstimate,",
     "guard score.usesBreadthScale, // was: guard score.usesBreadthScale, !score.isOfflineEstimate,"),
    ("look-through-drawn-ungated", _SHEET, _check_sheet_look_through_gate,
     "if let lookThrough = shownLookThrough {", "if let lookThrough = score.lookThrough {"),
    ("industries-note-on-v1", _SHEET, _check_industries_scope,
     "guard breadthScale, let lookThrough, lookThrough.sectorsSplit else",
     "guard let lookThrough, lookThrough.sectorsSplit else"),
    ("industries-note-without-fund-share", _SHEET, _check_industries_scope,
     "share.name == topSector && share.percentage.isFinite && share.percentage > 0",
     "share.name == topSector"),
    ("industries-note-ungated-look-through", _SHEET, _check_industries_scope,
     "lookThrough: shownLookThrough,", "lookThrough: score.lookThrough,"),
    ("industries-note-wrong-claim", _SHEET, _check_industries_scope,
     "directly held stocks only, not holdings inside funds", "every holding, funds included"),
    ("sheet-not-reset", _CARD, _check_card_gates,
     ".onPresentationReset {\n            showsMethodology = false\n        }", ".onPresentationReset {\n        }"),
    ("button-on-v1", _CARD, _check_card_gates,
     "if score.usesBreadthScale {\n                methodologyButton", "if true {\n                methodologyButton"),
    ("sheet-from-a-kept-copy", _CARD, _check_card_gates,
     "DiversificationMethodologySheet(score: score)", "DiversificationMethodologySheet(score: sheetScore ?? score)"),
    ("sheet-score-kept-in-state", _CARD, _check_card_gates,
     "    @State private var showsMethodology = false",
     "    @State private var shownScore: DiversificationScore? = nil\n    @State private var showsMethodology = false"),
    # Batch 3: the card is the 1.04 shape; the detail is in the sheet.
    ("card-draws-concentration", _CARD, _check_card_is_the_104_shape,
     "            divider\n            breakdownSection\n",
     "            divider\n            breakdownSection\n"
     "            if let c = score.concentration { Text(c.largestTicker) }\n"),
    ("card-draws-look-through", _CARD, _check_card_is_the_104_shape,
     "            divider\n            breakdownSection\n",
     "            divider\n            breakdownSection\n"
     "            if let lt = score.lookThrough { LookThroughSummaryView(lookThrough: lt) }\n"),
    ("bar-draws-reason", _CARD, _check_card_is_the_104_shape,
     "                    pointsLabel\n                        .frame(minWidth: 44, alignment: .trailing)\n"
     "                }\n            }\n",
     "                    pointsLabel\n                        .frame(minWidth: 44, alignment: .trailing)\n"
     "                }\n            }\n            Text(note)\n"),
    ("bar-reads-reason-to-voiceover", _CARD, _check_card_is_the_104_shape,
     ".accessibilityValue(accessibilityPoints)", ".accessibilityValue(accessibilityPoints + reason)"),
    ("bar-keeps-detail", _CARD, _check_card_is_the_104_shape,
     "                    color: zoneColor(sub.zone),\n",
     "                    color: zoneColor(sub.zone),\n                    detail: sub.detail,\n"),
    ("sheet-drops-concentration", _SHEET, _check_sheet_holds_the_detail,
     "if let concentration = score.concentration {", "if false, let concentration = score.concentration {"),
    ("sheet-drops-reasons", _SHEET, _check_sheet_holds_the_detail,
     'Text(sub.detail ?? "")', "Text(sub.label)"),
    ("sheet-keeps-blank-reasons", _SHEET, _check_sheet_holds_the_detail,
     "return !detail.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty", "return true"),
    ("sheet-hides-part-with-concentration-only", _SHEET, _check_sheet_holds_the_detail,
     "        if score.concentration != nil { return true }\n", ""),
    ("sheet-hides-part-with-funds-only", _SHEET, _check_sheet_holds_the_detail,
     "if shownLookThrough != nil { return true }", "if shownLookThrough != nil { return false }"),
    ("sheet-drops-slice-notes", _SHEET, _check_sheet_holds_the_detail,
     "if !notes.isEmpty {", "if notes.isEmpty {"),
    ("sheet-hides-estimate-label", _SHEET, _check_sheet_holds_the_detail,
     "            if score.isOfflineEstimate {\n                caption(DiversificationCard.offlineEstimateText)\n",
     "            if false {\n                caption(DiversificationCard.offlineEstimateText)\n"),
    ("sheet-top-5-on-small-book", _SHEET, _check_sheet_holds_the_detail, "if count > 5 {", "if count > 3 {"),
    ("sheet-detail-under-the-method", _SHEET, _check_sheet_holds_the_detail,
     "                    if hasPortfolioPart {\n                        portfolioPart\n                    }\n"
     "                    sectionTitle(Self.methodTitle)\n",
     "                    sectionTitle(Self.methodTitle)\n"
     "                    if hasPortfolioPart {\n                        portfolioPart\n                    }\n"),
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
