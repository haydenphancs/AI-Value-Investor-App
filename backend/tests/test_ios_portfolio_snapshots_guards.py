"""Source-scan guards over the portfolio Snapshots card (batch 3, 2026-12-11).

Owner 2026-12-11: the "Quality mix" bars became the stock screen's five-axis Snapshots radar for
the whole portfolio ("Keep all 5 axes", "Weighted by value"). The radar drawing was extracted
from `SnapshotRadarChart` into a generic atom (`RadarChartView`) that both screens draw, and
`PortfolioSnapshotsCard` replaced `PortfolioQualityMixCard`. There is no XCTest target, so the
invariants are pinned from Python by reading the Swift source:

  * a failed load (or an answer without the radar) shows "Couldn't load" + Retry and paints
    nothing else — no axes, no sample data;
  * opening the card asks again when the last answer was incomplete; ratings still loading show
    the pending line + Refresh;
  * all five star rows always draw, in the stock screen's order, and each opens onto EVERY
    holding the server listed (ids by position: a ticker can repeat);
  * a missing axis is "--" with no dot, and the polygon skips it — in the atom, never a zero;
  * the stock screen's radar keeps its axis order, labels and colours, and the atom keeps the
    drawing (sizes, rings, tokens, label placement) it had before the extraction;
  * the DTOs read every radar field leniently;
  * theming (card surface, no `.drawingGroup()`, no fixed text widths, rating colours only via
    `SnapshotRatingLevel.color`) and descriptive copy (no advice or valuation-verdict word).

Per `.claude/rules/testing.md` §3: every check runs on comment-stripped (whole-line AND trailing
`//`) and preview-free source, brace-bound to the declaration it means, and
`test_each_guard_fails_on_its_mutation` proves each one non-vacuous by mutating the real source
in memory (the Swift files are never edited). No Swift is compiled here.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_CARD = _IOS / "Views/Molecules/PortfolioSnapshotsCard.swift"
_SHEET = _IOS / "Views/Molecules/PortfolioSnapshotsInfoSheet.swift"
_STOCK_SHEET = _IOS / "Views/Organisms/TickerDetailSnapshotsSection.swift"
_ATOM = _IOS / "Views/Atoms/RadarChartView.swift"
_RADAR = _IOS / "Views/Molecules/SnapshotRadarChart.swift"
_MODELS = _IOS / "Models/TrackingModels.swift"
_SNAPSHOT_MODELS = _IOS / "Models/TickerDetailModels.swift"
_SECTION = _IOS / "Views/Organisms/PortfolioInsightsSection.swift"
_OLD_CARD = _IOS / "Views/Molecules/PortfolioQualityMixCard.swift"
_EARNINGS_CARD = _IOS / "Views/Molecules/HoldingsUpcomingEarningsCard.swift"
_VM = _IOS / "ViewModels/TrackingViewModel.swift"
_STORE = _IOS / "Core/Services/PortfolioStore.swift"
_SCREEN = _IOS / "Views/Screens/TrackingView.swift"


# ── helpers ─────────────────────────────────────────────────────────────────────────────


def _cut_line_comment(line: str) -> str:
    """`line` up to the first `//` outside a string literal (a trailing `// was: …` goes; the
    slashes of a `"https://…"` literal stay)."""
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
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join(_cut_line_comment(line) for line in src.split("\n"))


def _code_of(raw: str) -> str:
    code = _strip_comments(raw)
    at = code.find("#Preview")
    return code if at == -1 else code[:at]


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
    return re.sub(r"\s+", " ", src)


def _literals(src: str) -> list[str]:
    return re.findall(r'"((?:[^"\\\n]|\\.)*)"', src)


# ── 0. Anti-vacuity ─────────────────────────────────────────────────────────────────────


def test_the_comment_stripper_cuts_trailing_comments_but_keeps_strings():
    src = 'let a = 1 // was: let a = 2\nlet url = "https://x//y" // tail\n    // whole line'
    assert _strip_comments(src).split("\n") == ["let a = 1 ", 'let url = "https://x//y" ', "    "]
    raw = _raw(_CARD)
    assert "#Preview" in raw and "#Preview" not in _code_of(raw)


def test_the_seven_day_earnings_card_is_gone_and_nothing_names_it():
    """Owner 2026-12-12: "remove 'earning in the next 7 days', we already have Alerts tab to take
    care that". The file is deleted and no code anywhere names the card or its feed."""
    assert not _EARNINGS_CARD.exists(), "HoldingsUpcomingEarningsCard.swift is back"
    names = ("HoldingsUpcomingEarningsCard", "upcomingHoldingEarnings", "onEarningsTapped")
    users = [(p.relative_to(_IOS), n) for p in sorted(_IOS.rglob("*.swift"))
             for n in names if n in _strip_comments(p.read_text(encoding="utf-8"))]
    assert users == [], f"code still names the 7-day earnings card: {users}"


def test_the_old_card_is_gone_and_nothing_mounts_it():
    assert not _OLD_CARD.exists(), "PortfolioQualityMixCard.swift is back beside the new card"
    users = [p.relative_to(_IOS) for p in sorted(_IOS.rglob("*.swift"))
             if "PortfolioQualityMixCard" in _strip_comments(p.read_text(encoding="utf-8"))]
    assert users == [], f"code still names PortfolioQualityMixCard: {users}"


# ── 1. Load states: failed paints nothing, incomplete is asked again ────────────────────


def _check_failed_paints_nothing(card_raw: str) -> None:
    code = _code_of(card_raw)
    expanded = _flat(_decl_body(code, "private var expandedContent: some View"))
    assert re.search(r"case \.failed: failedContent case \.idle:", expanded), (
        "the failed state draws something besides the failed content"
    )
    assert re.search(
        r"case \.loaded: if let quality \{ if let axes = quality\.snapshotAxes \{ "
        r"loadedContent\(quality, axes: axes\) \} else \{ failedContent \}", expanded,
    ), "an answer without the radar is not the failed state (old bars or a blank card)"
    assert expanded.count("loadedContent(") == 1, "the radar is drawn from a second branch"
    failed = _flat(_decl_body(code, "private var failedContent: some View"))
    assert 'retryButton(title: "Retry")' in failed, "the failed state has no Retry"
    assert '"Couldn\'t load the Snapshots."' in failed
    for token in ("quality", "axes", "RadarChartView", "axisRow", "PreviewData", "sample"):
        assert token not in failed, f"the failed state paints data ({token})"
    retry = _flat(_decl_body(code, "private func retryButton("))
    assert "onLoad?()" in retry, "Retry does not ask again"
    # Sample answers exist for the previews only: declared once, used by no live code.
    assert code.count("PortfolioSnapshotsPreviewData") == 1, "live code reads the preview answers"


def _check_open_and_reask(card_raw: str) -> None:
    code = _code_of(card_raw)
    on_open = _flat(_decl_body(code, "static func shouldLoadOnOpen("))
    assert "case .idle, .failed: return true" in on_open
    assert "case .loaded: return quality?.isIncomplete == true" in on_open, (
        "opening the card never re-asks an incomplete answer"
    )
    assert "case .loading: return false" in on_open
    header = _decl_body(code, "private var header: some View")
    assert "Self.shouldLoadOnOpen(phase: phase, quality: quality)" in header, (
        "the header's open action bypasses the re-ask rule"
    )
    loaded = _decl_body(code, "private func loadedContent(")
    pending = _flat(_decl_body(loaded, "if quality.isIncomplete"))
    assert "Self.pendingText(quality.pendingCount)" in pending
    assert 'retryButton(title: "Refresh")' in pending, "no Refresh for ratings still loading"


def _check_auto_load(card_raw: str) -> None:
    """Open by default (owner 2026-12-12): an open card with nothing asked yet asks ONCE — on
    appearing and when the group changes under it — never a failed or incomplete answer on
    its own (a failing server would be asked in a loop)."""
    code = _code_of(card_raw)
    auto = _flat(_decl_body(code, "static func shouldAutoLoad("))
    assert auto == "{ phase == .idle }", f"auto-load is wider than 'nothing asked yet': {auto}"
    helper = _flat(_decl_body(code, "private func autoLoadIfOpen()"))
    assert "guard isExpanded, Self.shouldAutoLoad(phase: phase) else { return }" in helper, (
        "a closed card asks on its own, or the auto-load bypasses shouldAutoLoad"
    )
    assert "onLoad?()" in helper
    body = _flat(_decl_body(code, "var body: some View"))
    assert ".onAppear { autoLoadIfOpen() }" in body, "the open card never asks when it appears"
    change = _flat(_decl_body(body, ".onChange(of: phase) { _, newPhase in"))
    assert change == "{ _, newPhase in if newPhase == .idle { autoLoadIfOpen() } }", (
        f"the phase observer re-asks on more than a fall back to idle: {change}"
    )
    assert code.count("autoLoadIfOpen()") == 3, "a second, unguarded auto-load call site"


def _check_subtitle(card_raw: str) -> None:
    """"All your stocks'" only when it is true: a complete answer that read EVERY holding (no
    largest-holdings cap) and rated at least one. Capped → it names the holdings read."""
    code = _code_of(card_raw)
    header = _flat(_decl_body(code, "private var header: some View"))
    assert ("Text(Self.subtitleText(phase: phase, quality: quality, "
            "everyHoldingCounted: everyHoldingCounted))") in header
    sub = _flat(_decl_body(code, "static func subtitleText("))
    assert ("guard phase == .loaded, let quality, !quality.isIncomplete, "
            "quality.radarHasAnyRating else { return defaultSubtitle }") in sub, (
        "the subtitle can claim 'All' before a complete, rated answer"
    )
    assert ("if quality.considered == quality.scored, everyHoldingCounted "
            "{ return allStocksSubtitle }") in sub, (
        "'All' is said for a capped answer, or while a ticker is 'Not counted'"
    )
    assert "var everyHoldingCounted: Bool = false" in code, "the card defaults to claiming 'All'"
    assert ("everyHoldingCounted: Bool = false, changes: PortfolioRatingChanges? = nil, "
            "startsExpanded: Bool = false") in _flat(code)
    assert "if quality.considered >= 2, quality.considered < quality.scored {" in sub
    assert sub.count("allStocksSubtitle") == 1, "a second path to 'All'"
    assert 'static let allStocksSubtitle = "All your stocks\' Snapshot ratings, weighted by value"' in code
    assert 'static let defaultSubtitle = "Your stocks\' Snapshot ratings, weighted by value"' in code


def _check_load_waits_for_queued_writes(vm_raw: str, store_raw: str) -> None:
    """The open card asks when a removal changes the holdings, and a GET sent ahead of the
    queued PUT rated the removed holding under the NEW signature: a complete answer nothing
    re-asks (review 2026-12-12). Every load waits for the group's queued writes first."""
    vm = _code_of(vm_raw)
    load = _flat(_decl_body(vm, "func loadPortfolioQuality() async"))
    wait = "await portfolioStore.waitForQueuedWrites(in: portfolioId)"
    assert load.count(wait) == 1, "the Snapshots load no longer waits for the group's queued writes"
    at_wait = load.index(wait)
    assert load.index("portfolioQualityPhase = .loading") < at_wait < load.index(
        "endpoint: .getPortfolioQuality(id: portfolioId)"), "the wait is not between .loading and the GET"
    after = load[at_wait:load.index("endpoint: .getPortfolioQuality(id: portfolioId)")]
    assert "guard token == qualityRequestToken else { return }" in after, "a superseded load still sends"
    assert "portfolioQualitySignature = qualitySignature(for: portfolioId)" in after, (
        "the signature is not re-taken after the wait (a rolled-back write is mislabelled)"
    )
    store = _code_of(store_raw)
    helper = _flat(_decl_body(store, "func waitForQueuedWrites(in portfolioId: String) async"))
    for token in ("let epoch = identityEpoch", "writeSequencer.hasPending(portfolioId)",
                  "let tail = writeTails[portfolioId], tail != lastAwaited", "await tail.value"):
        assert token in helper, f"waitForQueuedWrites no longer waits for the queue ({token})"
    save = _flat(_decl_body(vm, "func savePortfolioHoldings("))
    assert ("let loadIsForSavedHoldings = portfolioQualityPortfolioId == portfolioId "
            "&& portfolioQualityPhase != .idle "
            "&& portfolioQualitySignature == qualitySignature(for: portfolioId)") in save
    assert "if !loadIsForSavedHoldings { invalidatePortfolioQuality(for: portfolioId) }" in save, (
        "a save drops the load the open card started for the saved holdings, or keeps an old one"
    )


def _check_every_holding_counted(vm_raw: str, screen_raw: str) -> None:
    vm = _flat(_decl_body(_code_of(vm_raw), "var portfolioInsightsEveryHoldingCounted: Bool"))
    assert ("guard let statuses = statusesForPresentedGroup, !statuses.isEmpty "
            "else { return false }") in vm, "unknown statuses read as 'every holding counted'"
    assert "return statuses.allSatisfy { $0.status == .scored }" in vm
    screen = _code_of(screen_raw)
    assert "everyHoldingCounted: viewModel.portfolioInsightsEveryHoldingCounted," in screen


def test_a_snapshots_load_waits_for_the_groups_queued_writes():
    _check_load_waits_for_queued_writes(_raw(_VM), _raw(_STORE))


def test_all_your_stocks_needs_every_ticker_counted():
    _check_every_holding_counted(_raw(_VM), _raw(_SCREEN))


def test_the_open_card_asks_once_and_never_in_a_loop():
    _check_auto_load(_raw(_CARD))


def test_the_subtitle_says_all_only_when_every_holding_was_read():
    _check_subtitle(_raw(_CARD))


def _check_models_lenient(models_raw: str) -> None:
    models = _code_of(models_raw)
    dto = _decl_body(models, "struct PortfolioQualityDTO: Codable")
    assert re.search(r"var axes: \[QualityAxisDTO\]\? = nil", dto), "axes must be Optional"
    assert re.search(r"var radarRatedValuePct: Double\? = nil", dto)
    count = _flat(_decl_body(dto, "var pendingCount: Int"))
    assert "if let radar = snapshotAxes { return radar.reduce(0) { $0 + $1.pending } }" in count, (
        "the pending count ignores the radar the card draws"
    )
    assert "max(0, $1.pending ?? 0)" in count, "a missing or negative band count must read as 0"
    assert re.search(r"var isIncomplete: Bool \{ pendingCount > 0 \|\| snapshotAxes == nil \}", dto), (
        "an answer without the radar must be re-asked like a failed one"
    )
    init = _flat(_decl_body(models, "extension PortfolioQualityDTO {"))
    assert "lenientQualityField(c, [LenientElement<QualityAxisDTO>].self, .axes)? .compactMap(\\.value)" in init
    assert "lenientQualityField(c, Double.self, .radarRatedValuePct)" in init
    assert "lenientQualityField(c, [LenientElement<QualityDimensionDTO>].self, .dimensions)?" in init
    for strict in ("forKey: .axes", "forKey: .radarRatedValuePct", "forKey: .dimensions"):
        assert strict not in init, f"a radar field is decoded strictly ({strict})"
    axis = _decl_body(models, "struct QualityAxisDTO: Codable")
    stored = re.findall(r"^\s*(?:let|var) (\w+): ([^=\n]+?)(?: = (.+))?$", axis, flags=re.M)
    assert {n for n, _, _ in stored} == {"key", "label", "score", "level", "ratedValuePct", "pending", "holdings"}
    for name, typ, default in stored:
        if name == "holdings":
            assert typ.strip() == "[QualityAxisHoldingDTO]" and default.strip() == "[]"
        else:
            assert typ.strip().endswith("?") and default and default.strip() == "nil", (
                f"QualityAxisDTO.{name} is required: one missing field would fail the answer"
            )
    axis_init = _flat(_decl_body(models, "extension QualityAxisDTO {"))
    for line in ("key = lenientQualityField(c, String.self, .key)",
                 "label = lenientQualityField(c, String.self, .label)",
                 "score = lenientQualityField(c, Double.self, .score)",
                 "level = lenientQualityField(c, LenientInt.self, .level)?.value",
                 "ratedValuePct = lenientQualityField(c, Double.self, .ratedValuePct)",
                 "pending = lenientQualityField(c, LenientInt.self, .pending)?.value",
                 "holdings = lenientQualityField(c, [LenientElement<QualityAxisHoldingDTO>].self, .holdings)? "
                 ".compactMap(\\.value) ?? []"):
        assert line in axis_init, f"QualityAxisDTO reads a field strictly (`{line}` missing)"
    assert "try c.decode" not in axis_init
    holding_init = _flat(_decl_body(models, "extension QualityAxisHoldingDTO {"))
    for line in ("ticker = lenientQualityField(c, String.self, .ticker)",
                 "weightPct = lenientQualityField(c, Double.self, .weightPct)",
                 "rating = lenientQualityField(c, LenientInt.self, .rating)?.value",
                 "pending = lenientQualityField(c, Bool.self, .pending)"):
        assert line in holding_init, f"QualityAxisHoldingDTO reads a field strictly (`{line}` missing)"
    mapping = _flat(_decl_body(models, "private static func snapshotAxis("))
    assert "let isRated = (1...5).contains(level) && score.isFinite" in mapping, (
        "an axis is drawn as rated without both a 1-5 level and a finite score"
    )
    assert "id: position," in mapping, "a holding row's id is not its position"


def test_a_failed_load_or_an_answer_without_the_radar_shows_retry_and_nothing_else():
    _check_failed_paints_nothing(_raw(_CARD))


def test_ratings_still_loading_offer_refresh_and_are_asked_again():
    _check_open_and_reask(_raw(_CARD))
    _check_models_lenient(_raw(_MODELS))


# ── 2. Rows never disappear; the missing axis is skipped, never zeroed ──────────────────


def _check_rows(card_raw: str) -> None:
    code = _code_of(card_raw)
    m = re.search(r"static let rowOrder: \[SnapshotCategory\] = \[(.*?)\]", code, flags=re.S)
    assert m, "rowOrder moved"
    assert re.findall(r"\.(\w+)", m.group(1)) == [
        "profitability", "growth", "price", "financialHealth", "insidersOwnership",
    ], "the star rows left the stock screen's order"
    loaded = _flat(_decl_body(code, "private func loadedContent("))
    assert re.search(
        r"ForEach\(Self\.rowOrder, id: \\\.self\) \{ category in axisRow\(category, axis: byCategory\[category\]\) \}",
        loaded,
    ), "a star row can be skipped (every row draws, rated or not)"
    row = _flat(_decl_body(code, "private func axisRow("))
    assert "let canOpen = !holdings.isEmpty" in row
    assert "if isOpen, let axis { holdingsList(axis) }" in row
    holdings = _flat(_decl_body(code, "private func holdingsList("))
    assert "DiversificationCard.percentTexts(axis.holdings.map { $0.weightPct ?? .nan })" in holdings, (
        "the holding shares are not the shared, sliver-aware rounding"
    )
    assert "ForEach(Array(axis.holdings.enumerated()), id: \\.element.id)" in holdings, (
        "a holding row is filtered out or keyed by something a ticker can repeat"
    )
    assert ".filter" not in holdings, "a holding disappears from its row"
    status = _flat(_decl_body(code, "static func holdingRatingText("))
    assert 'if holding.isPending { return "Loading" }' in status
    assert 'return "Not rated"' in status
    # An axis whose every rating is still loading reads "Loading", never "Not rated": not read
    # in time is not "no rating" (review nit, 2026-12-11).
    axis_text = _flat(_decl_body(code, "static func axisRatingText("))
    assert 'if let axis, axis.pending > 0 { return "Loading" }' in axis_text, (
        "an axis still loading reads Not rated"
    )
    assert axis_text.index('return "Loading"') < axis_text.index('return "Not rated"')


def _check_missing_axis_on_the_card(card_raw: str) -> None:
    code = _code_of(card_raw)
    level = _flat(_decl_body(code, "static func ratingLevel("))
    assert "guard let axis, axis.score != nil else { return .unavailable }" in level
    radar = _flat(_decl_body(code, "static func radarAxes("))
    assert "SnapshotRadarChart.radarAxes {" in radar, "the card maps the radar on its own"
    assert "let normalized: Double? = axis?.score.map { $0 / 5.0 }" in radar
    assert "return (rating: ratingLevel(axis), normalized: normalized)" in radar
    loaded = _flat(_decl_body(code, "private func loadedContent("))
    assert "RadarChartView(axes: Self.radarAxes(byCategory))" in loaded


def _check_atom_missing_axis(atom_raw: str) -> None:
    code = _code_of(atom_raw)
    axis = _flat(_decl_body(code, "struct RadarAxis"))
    assert "let normalized: Double?" in axis
    plotted = _flat(_decl_body(axis, "var plotted: Double?"))
    assert "guard let normalized, normalized.isFinite else { return nil }" in plotted, (
        "a NaN or an infinity is plotted"
    )
    assert "return min(max(normalized, 0), 1)" in plotted, "a value past the rings is not clamped"
    poly = _flat(_decl_body(code, "private func dataPolygonPath("))
    assert "guard let value = axis.plotted else { continue }" in poly, (
        "the polygon no longer skips a missing axis"
    )
    dots = _flat(_decl_body(code, "private func scoreDots("))
    assert "if let value = axis.plotted {" in dots, "a missing axis gets a dot"
    fill = _flat(_decl_body(code, "private func dataPolygon("))
    assert "guard axes.contains(where: { $0.plotted != nil }) else { return }" in fill
    assert "plotted ??" not in code and ".normalized ??" not in code, "a missing axis is read as a number"
    assert "var isPlottable: Bool { axes.count >= 3 }" in code
    assert re.search(r"var body: some View \{\s*if isPlottable \{\s*chart\s*\}\s*\}", code)


def test_every_star_row_draws_and_opens_onto_every_holding():
    _check_rows(_raw(_CARD))


def test_a_missing_axis_is_skipped_never_zeroed():
    _check_missing_axis_on_the_card(_raw(_CARD))
    _check_atom_missing_axis(_raw(_ATOM))


# ── 3. The stock screen's radar is unchanged ──────────────────────────────────────────


def _check_stock_radar(radar_raw: str) -> None:
    code = _code_of(radar_raw)
    m = re.search(r"static let orderedCategories: \[SnapshotCategory\] = \[(.*?)\]", code, flags=re.S)
    assert m, "orderedCategories moved"
    assert re.findall(r"\.(\w+)", m.group(1)) == [
        "profitability", "growth", "insidersOwnership", "financialHealth", "price",
    ], "the stock screen's axis order changed (clockwise from the top)"
    axes = _flat(_decl_body(code, "static func radarAxes("))
    for token in ("orderedCategories.map { category in",
                  "title: category.rawValue,",
                  "valueLabel: entry.rating.displayName,",
                  "valueColor: entry.rating.color,",
                  "normalized: entry.rating.isAvailable ? entry.normalized : nil"):
        assert token in axes, f"the radar mapping changed (`{token}` missing)"
    stock = _flat(_decl_body(code, "private var axes: [RadarAxis]"))
    assert "snapshots.first(where: { $0.category == category })?.rating ?? .unavailable" in stock
    assert "Double(rating.rawValue) / 5.0" in stock
    body = _flat(_decl_body(code, "var body: some View"))
    assert body == "{ RadarChartView(axes: axes) }", "the stock radar draws something of its own"
    for drawing in ("Canvas", "Path(", "Circle(", ".offset("):
        assert drawing not in code, f"the mapper draws again ({drawing}); the atom owns the drawing"


# The drawing as `SnapshotRadarChart` had it before the extraction (git 4dd7db7f; checked token
# by token, the label block only renamed from `item.category.rawValue` / `item.rating.*` to the
# axis fields): moving any of these changes the stock screen.
_DRAWING = (
    "private let chartSize: CGFloat = 200",
    "private let rings = 5",
    "private let startAngle: CGFloat = -.pi / 2",
    "let frameSize = chartSize + 100",
    ".frame(width: frameSize, height: frameSize) .frame(maxWidth: .infinity)",
    "guard ring % 2 == 1 else { continue }",
    "context.fill(bandPath, with: .color(AppColors.textSecondary.opacity(0.03)), style: FillStyle(eoFill: true))",
    "context.stroke(path, with: .color(AppColors.textMuted.opacity(0.12)), lineWidth: 0.5)",
    "context.stroke(spoke, with: .color(AppColors.textMuted.opacity(0.12)), lineWidth: 0.5)",
    "context.fill(path, with: .color(AppColors.primaryBlue.opacity(0.2)))",
    "context.stroke(path, with: .color(AppColors.primaryBlue), style: StrokeStyle(lineWidth: 2))",
    ".fill(AppColors.primaryBlue) .frame(width: 6, height: 6) .shadow(color: AppColors.primaryBlue.opacity(0.6), radius: 4)",
    "let labelRadius = chartSize / 2 + 36",
    "VStack(spacing: 1) { Text(axis.title) .font(AppTypography.caption) .foregroundColor(AppColors.textSecondary) "
    ".multilineTextAlignment(.center) Text(axis.valueLabel) .font(AppTypography.captionEmphasis) "
    ".foregroundColor(axis.valueColor) } .frame(width: 80)",
    "return startAngle + CGFloat(index) * (2 * .pi / CGFloat(total))",
)


def _check_atom_drawing(atom_raw: str) -> None:
    code = _flat(_code_of(atom_raw))
    for token in _DRAWING:
        assert token in code, f"the radar drawing moved (`{token}` missing)"
    assert ".drawingGroup()" not in code, "a raster cache needs .id(colorScheme); the chart has none"


def _check_atom_is_generic(atom_raw: str) -> None:
    code = _code_of(atom_raw)
    for domain in ("Snapshot", "Portfolio", "Ticker", "Quality", "Stock", "Moat", "Holding", "AppState"):
        assert domain not in code, f"the atom knows a domain model ({domain})"
    assert re.search(r"struct RadarChartView: View \{\s*let axes: \[RadarAxis\]\s*\n", code), (
        "the atom takes something besides its axes"
    )


def test_the_stock_screen_radar_keeps_its_order_labels_and_drawing():
    _check_stock_radar(_raw(_RADAR))
    _check_atom_drawing(_raw(_ATOM))
    _check_atom_is_generic(_raw(_ATOM))


def test_the_axis_keys_and_labels_match_the_backend():
    """The card maps the server's `RADAR_AXES` keys onto the stock screen's categories, whose
    names ARE the server's labels; the rows run in `RADAR_AXES` order."""
    from app.services.portfolio_insights_service import RADAR_AXES

    snapshot_models = _code_of(_raw(_SNAPSHOT_MODELS))
    enum = _decl_body(snapshot_models, "enum SnapshotCategory: String")
    raw_values = dict(re.findall(r'case (\w+) = "([^"]+)"', enum))
    card = _code_of(_raw(_CARD))
    mapping = dict(re.findall(r'case "(\w+)": return \.(\w+)', _decl_body(card, "static func category(forAxisKey")))
    assert list(mapping) == [k for k, _ in RADAR_AXES], mapping
    for key, label in RADAR_AXES:
        assert raw_values[mapping[key]] == label, f"{key}: the app says {raw_values[mapping[key]]!r}, the server {label!r}"
    m = re.search(r"static let rowOrder: \[SnapshotCategory\] = \[(.*?)\]", card, flags=re.S)
    assert [raw_values[c] for c in re.findall(r"\.(\w+)", m.group(1))] == [label for _, label in RADAR_AXES]
    keys = re.search(r"static let snapshotAxisKeys = \[(.*?)\]", _code_of(_raw(_MODELS)))
    assert keys and re.findall(r'"(\w+)"', keys.group(1)) == [k for k, _ in RADAR_AXES]


# ── 4. Mount, theming, presentation, copy ─────────────────────────────────────────────


def _check_section_mount(section_raw: str) -> None:
    content = _flat(_decl_body(_code_of(section_raw), "private var content: some View {"))
    assert (
        "if let onLoadQuality, !score.isOfflineEstimate { "
        "PortfolioSnapshotsCard(quality: quality, phase: qualityPhase, onLoad: onLoadQuality, "
        "everyHoldingCounted: everyHoldingCounted, "
        "changes: Self.ratingChanges(ratingChanges, for: digestPortfolioId), startsExpanded: true)"
    ) in content, (
        "the Snapshots card is not mounted open where the quality mix was (never over the estimate)"
    )
    assert content.count("PortfolioSnapshotsCard(") == 1
    code = _code_of(section_raw)
    assert "var everyHoldingCounted: Bool = false" in code, "the section defaults to claiming 'All'"
    # Owner 2026-12-12: "remove 'earnings in the next 7 days', we already have Alerts tab".
    assert "HoldingsUpcomingEarningsCard" not in content and "upcomingEarnings" not in content, (
        "the 7-day earnings card is back inside Portfolio Insights"
    )


def _check_card_theming(card_raw: str) -> None:
    code = _code_of(card_raw)
    body = _flat(_decl_body(code, "var body: some View"))
    assert ".cardSurface(cornerRadius: AppCornerRadius.large)" in body
    assert ".drawingGroup()" not in code
    assert "Color(hex:" not in code and "Color.black" not in code and ".shadow(" not in code
    for clamp in (".lineLimit(1)", ".frame(width:", "minimumScaleFactor"):
        assert clamp not in code, f"a fixed width or one-line clamp on the card's text ({clamp})"
    for token in ("AppColors.gain", "AppColors.loss", "AppColors.bullish", "AppColors.bearish", "Graphic"):
        assert token not in code, f"a rating colour not taken from SnapshotRatingLevel.color ({token})"
    reset = _flat(_decl_body(body, ".onPresentationReset {"))
    assert "showsInfo = false" in reset, "a widget or push tap leaves the sheet up"
    assert ".sheet(isPresented: $showsInfo)" in body


_ADVICE = re.compile(
    r"\b(?:should|consider|rebalanc\w*|trim\w*|recommend\w*|buy\w*|sell\w*|sold|reduce|"
    r"increase|add more|you need|ought|must|too concentrated|over-?weight\w*|"
    r"under-?weight\w*|diversify your|cheap\w*|expensive|undervalued|overvalued|bargain\w*|"
    r"under-?priced|over-?priced|attractive\w*)\b",
    re.I,
)


def _check_copy(card_raw: str) -> None:
    copy = " ".join(_literals(_code_of(card_raw)))
    for anchor in ("Snapshots", "Your stocks' Snapshot ratings, weighted by value",
                   "All your stocks' Snapshot ratings, weighted by value", "largest holdings' Snapshot ratings",
                   "Couldn't load the Snapshots."):
        assert anchor in copy, f"{anchor!r} left the card — update this scan"
    hits = sorted({m.group(0) for m in _ADVICE.finditer(copy)})
    assert not hits, f"advice or valuation-verdict wording on the Snapshots card: {hits}"


def _check_info_button(card_raw: str) -> None:
    """Owner 2026-12-18: "i want the "What's this?" become a "i" information, the same row with
    Snapshots. you can move the "^" down a bit." The "i" sits ON TOP of the toggle (a button
    inside a button's label never gets its own tap), with a 44-point tap area."""
    code = _code_of(card_raw)
    assert "What's this?" not in " ".join(_literals(code)), "the old bottom link is back"
    header = _decl_body(code, "private var header: some View")
    toggle = _decl_body(header, "label: {")
    overlay = _decl_body(header, ".overlay(alignment: .topLeading) {")
    assert "infoButton" in overlay and "infoButton" not in toggle, \
        "the \"i\" must be its own button over the toggle, never inside its label"
    assert re.search(r"titleText\.hidden\(\)\s*infoButton", overlay), \
        "an invisible copy of the title keeps the \"i\" right after it at every text size"
    assert header.index("} label: {") < header.index(".overlay(alignment: .topLeading)")
    row = _decl_body(toggle, "HStack(alignment: .center, spacing: AppSpacing.sm) {")
    assert toggle.index("titleText") < toggle.index("HStack("), "the title is above the subtitle row"
    assert "Self.subtitleText(" in row and "chevron.up" in row, "the chevron sits on the subtitle's row"
    assert header.count("Self.infoTapInset") == 3 and ".padding(.top, -Self.infoTapInset)" in header, \
        "the header makes room for the tap area and takes it back from the card's padding"
    info = _decl_body(code, "private var infoButton: some View")
    assert "showsInfo = true" in info and 'Image(systemName: "info.circle")' in info
    assert ".hitSlop(Self.infoTapInset)" in info and '.accessibilityLabel("About portfolio Snapshots")' in info
    inset = re.search(r"static let infoTapInset: CGFloat = (\d+)", code)
    assert inset and 16 + 2 * int(inset.group(1)) >= 44, "the \"i\" needs a 44-point tap area"
    assert code.count("showsInfo = true") == 1, "the sheet opens from the \"i\" alone"


# The five levels by the server's band, strongest first, and the lowest average that reaches each
# (`portfolio_insights_service._axis_level`: the weighted average, rounded half up).
_LEVEL_FLOORS = (("excellent", 5), ("strong", 4), ("average", 3), ("weak", 2), ("poor", 1))


def _check_sheet(sheet_raw: str) -> None:
    """"About portfolio Snapshots": descriptive only, every level's range the one the server uses,
    the five ratings in the card's order."""
    from app.services.portfolio_insights_service import _axis_level

    code = _code_of(sheet_raw)
    copy = " ".join(_literals(code))
    for anchor in ("About portfolio Snapshots", "weighted by value", "lower multiples than its peers",
                   "It is not a fair value", "ETFs, funds and coins have no Snapshot rating",
                   "Recent changes shows which ratings moved between your last two weekly summaries",
                   "Not personalized investment advice"):
        assert anchor in copy, f"{anchor!r} left the info sheet"
    hits = sorted({m.group(0) for m in _ADVICE.finditer(copy)})
    assert not hits, f"advice or valuation-verdict wording in the info sheet: {hits}"
    order = re.findall(r"^\s*\(\.(\w+), \"", code, flags=re.M)
    card_order = re.search(r"static let rowOrder: \[SnapshotCategory\] = \[(.*?)\]", _code_of(_raw(_CARD)), flags=re.S)
    assert card_order, "the card's rowOrder moved — update this scan"
    assert order[:5] == re.findall(r"\.(\w+)", card_order.group(1)), f"ratings out of the card's order: {order[:5]}"
    assert order[5:] == [name for name, _ in _LEVEL_FLOORS], f"levels out of order: {order[5:]}"
    for name, band in _LEVEL_FLOORS:
        text = re.search(rf'\(\.{name}, "([^"]*)"\)', code).group(1)
        floor = band - 0.5
        if band > 1:
            assert _axis_level(floor) == band and _axis_level(floor - 0.01) == band - 1
            assert str(floor) in text, f"{name} starts at an average of {floor}: {text!r}"
        if band < 5:
            assert str(band + 0.5) in text and "under" in text, f"{name} ends just under {band + 0.5}: {text!r}"


def _check_soft_is_red(stock_raw: str) -> None:
    """The stock screen's sheet painted Soft orange while every row paints it red (owner-approved
    2026-12-18); both sheets now agree with the rows."""
    code = _code_of(stock_raw)
    soft = re.search(r'rating: "Soft",\s*color: AppColors\.(\w+),', code)
    low = re.search(r'rating: "Low",\s*color: AppColors\.(\w+),', code)
    assert soft and low and soft.group(1) == low.group(1) == "bearish"


def test_the_card_mounts_where_the_quality_mix_was():
    _check_section_mount(_raw(_SECTION))


def test_the_card_follows_the_theming_rules():
    _check_card_theming(_raw(_CARD))


def test_the_card_copy_is_descriptive_only():
    _check_copy(_raw(_CARD))


def test_the_info_button_sits_beside_the_title():
    _check_info_button(_raw(_CARD))


def test_the_info_sheet_matches_the_server_and_the_card():
    _check_sheet(_raw(_SHEET))


def test_soft_reads_red_on_the_stock_sheet_too():
    _check_soft_is_red(_raw(_STOCK_SHEET))


def test_the_advice_scan_is_not_vacuous():
    assert _ADVICE.findall("You should buy the cheap one; it looks undervalued.")
    assert not _ADVICE.findall("High means lower multiples than its peers.")


# ── 5. Each guard fails on its mutation ───────────────────────────────────────────────

_MUTATIONS: list[tuple[str, Path, Callable[[str], None], str, str]] = [
    ("drop-retry", _CARD, _check_failed_paints_nothing,
     'retryButton(title: "Retry")', "EmptyView()"),
    ("paint-on-failure", _CARD, _check_failed_paints_nothing,
     "        case .failed:\n            failedContent\n",
     "        case .failed:\n            if let quality, let axes = quality.snapshotAxes {\n"
     "                loadedContent(quality, axes: axes)\n            } else {\n                failedContent\n            }\n"),
    ("no-radar-not-failed", _CARD, _check_failed_paints_nothing,
     "                } else {\n                    failedContent\n                }",
     "                } else {\n                    EmptyView()\n                }"),
    ("live-code-reads-preview-data", _CARD, _check_failed_paints_nothing,
     "            if let quality {\n                if let axes = quality.snapshotAxes {",
     "            if let quality = quality ?? PortfolioSnapshotsPreviewData.withoutRadar as PortfolioQualityDTO? {\n"
     "                if let axes = quality.snapshotAxes {"),
    ("no-refresh", _CARD, _check_open_and_reask, 'retryButton(title: "Refresh")', "EmptyView()"),
    ("open-never-reasks", _CARD, _check_open_and_reask,
     "case .loaded: return quality?.isIncomplete == true", "case .loaded: return false"),
    ("revert-kept-as-trailing-comment", _CARD, _check_open_and_reask,
     "case .loaded: return quality?.isIncomplete == true",
     "case .loaded: return false // was: case .loaded: return quality?.isIncomplete == true"),
    ("header-bypasses-reask", _CARD, _check_open_and_reask,
     "if isExpanded, Self.shouldLoadOnOpen(phase: phase, quality: quality) {", "if isExpanded, quality == nil {"),
    ("incomplete-ignores-no-radar", _MODELS, _check_models_lenient,
     "var isIncomplete: Bool { pendingCount > 0 || snapshotAxes == nil }", "var isIncomplete: Bool { pendingCount > 0 }"),
    ("pending-from-bands-only", _MODELS, _check_models_lenient,
     "        if let radar = snapshotAxes {\n            return radar.reduce(0) { $0 + $1.pending }\n        }\n", ""),
    ("axes-strict", _MODELS, _check_models_lenient,
     "lenientQualityField(c, [LenientElement<QualityAxisDTO>].self, .axes)?",
     "try c.decodeIfPresent([QualityAxisDTO].self, forKey: .axes)?"),
    ("axis-level-strict", _MODELS, _check_models_lenient,
     "level = lenientQualityField(c, LenientInt.self, .level)?.value",
     "level = try c.decodeIfPresent(Int.self, forKey: .level)"),
    ("axis-field-required", _MODELS, _check_models_lenient,
     "    var label: String? = nil\n    /// The value-weighted mean", "    let label: String\n    /// The value-weighted mean"),
    ("holding-rating-strict", _MODELS, _check_models_lenient,
     "rating = lenientQualityField(c, LenientInt.self, .rating)?.value",
     "rating = try c.decodeIfPresent(Int.self, forKey: .rating)"),
    ("level-without-score-rated", _MODELS, _check_models_lenient,
     "let isRated = (1...5).contains(level) && score.isFinite", "let isRated = (1...5).contains(level)"),
    ("holding-id-by-ticker", _MODELS, _check_models_lenient,
     "                id: position,\n", "                id: ticker.hashValue,\n"),
    ("row-order", _CARD, _check_rows,
     ".profitability, .growth, .price, .financialHealth, .insidersOwnership,",
     ".profitability, .growth, .financialHealth, .price, .insidersOwnership,"),
    ("row-hidden-when-not-rated", _CARD, _check_rows,
     "axisRow(category, axis: byCategory[category])",
     "if byCategory[category] != nil { axisRow(category, axis: byCategory[category]) }"),
    ("holdings-filtered", _CARD, _check_rows,
     "ForEach(Array(axis.holdings.enumerated()), id: \\.element.id)",
     "ForEach(Array(axis.holdings.filter { $0.rating > 0 }.enumerated()), id: \\.element.id)"),
    ("holdings-keyed-by-ticker", _CARD, _check_rows,
     "ForEach(Array(axis.holdings.enumerated()), id: \\.element.id)",
     "ForEach(Array(axis.holdings.enumerated()), id: \\.element.ticker)"),
    ("pending-shown-as-not-rated", _CARD, _check_rows,
     'if holding.isPending { return "Loading" }', ""),
    ("axis-pending-shown-as-not-rated", _CARD, _check_rows,
     'if let axis, axis.pending > 0 { return "Loading" }', ""),
    ("card-missing-axis-drawn", _CARD, _check_missing_axis_on_the_card,
     "guard let axis, axis.score != nil else { return .unavailable }",
     "guard let axis else { return .unavailable }"),
    ("card-radar-from-level", _CARD, _check_missing_axis_on_the_card,
     "let normalized: Double? = axis?.score.map { $0 / 5.0 }",
     "let normalized: Double? = Double(axis?.level ?? 0) / 5.0"),
    ("atom-missing-axis-zeroed", _ATOM, _check_atom_missing_axis,
     "guard let value = axis.plotted else { continue }", "let value = axis.plotted ?? 0"),
    ("atom-missing-axis-dot", _ATOM, _check_atom_missing_axis,
     "if let value = axis.plotted {", "if let value = axis.normalized {"),
    ("atom-no-clamp", _ATOM, _check_atom_missing_axis,
     "return min(max(normalized, 0), 1)", "return normalized"),
    ("atom-nan-plotted", _ATOM, _check_atom_missing_axis,
     "guard let normalized, normalized.isFinite else { return nil }", "guard let normalized else { return nil }"),
    ("atom-two-axes-trap", _ATOM, _check_atom_missing_axis,
     "var isPlottable: Bool { axes.count >= 3 }", "var isPlottable: Bool { true }"),
    ("stock-axis-order", _RADAR, _check_stock_radar,
     "        .insidersOwnership,  // lower-right\n        .financialHealth,    // lower-left",
     "        .financialHealth,    // lower-right\n        .insidersOwnership,  // lower-left"),
    ("stock-missing-axis-plotted", _RADAR, _check_stock_radar,
     "normalized: entry.rating.isAvailable ? entry.normalized : nil", "normalized: entry.normalized"),
    ("stock-label-from-elsewhere", _RADAR, _check_stock_radar,
     "valueLabel: entry.rating.displayName,", 'valueLabel: "\\(entry.rating.rawValue)",'),
    ("atom-size-moved", _ATOM, _check_atom_drawing,
     "private let chartSize: CGFloat = 200", "private let chartSize: CGFloat = 220"),
    ("atom-label-width", _ATOM, _check_atom_drawing, ".frame(width: 80)", ".frame(width: 96)"),
    ("atom-raster-cache", _ATOM, _check_atom_drawing,
     "        .frame(maxWidth: .infinity)\n    }\n\n    // MARK: - Grid",
     "        .frame(maxWidth: .infinity)\n        .drawingGroup()\n    }\n\n    // MARK: - Grid"),
    ("atom-domain-model", _ATOM, _check_atom_is_generic,
     "    let axes: [RadarAxis]\n", "    let axes: [RadarAxis]\n    var snapshots: [SnapshotItem] = []\n"),
    ("section-mounts-old-card", _SECTION, _check_section_mount,
     "PortfolioSnapshotsCard(quality: quality, phase: qualityPhase, onLoad: onLoadQuality,",
     "PortfolioQualityMixCard(quality: quality, phase: qualityPhase, onLoad: onLoadQuality,"),
    ("section-starts-closed", _SECTION, _check_section_mount,
     "for: digestPortfolioId),\n                                           startsExpanded: true)",
     "for: digestPortfolioId))"),
    ("section-claims-all-by-default", _SECTION, _check_section_mount,
     "var everyHoldingCounted: Bool = false", "var everyHoldingCounted: Bool = true"),
    ("earnings-card-back", _SECTION, _check_section_mount,
     "                cayAIEntries(for: score)\n",
     "                HoldingsUpcomingEarningsCard(alerts: upcomingEarnings, onTap: nil)\n"
     "                cayAIEntries(for: score)\n"),
    ("auto-load-retries-failures", _CARD, _check_auto_load,
     "        phase == .idle\n", "        phase == .idle || phase == .failed\n"),
    ("auto-load-when-closed", _CARD, _check_auto_load,
     "guard isExpanded, Self.shouldAutoLoad(phase: phase) else { return }",
     "guard Self.shouldAutoLoad(phase: phase) else { return }"),
    ("auto-load-on-every-phase", _CARD, _check_auto_load,
     "            if newPhase == .idle { autoLoadIfOpen() }", "            autoLoadIfOpen()"),
    ("no-auto-load-on-appear", _CARD, _check_auto_load,
     "        .onAppear { autoLoadIfOpen() }\n", ""),
    ("all-for-a-capped-answer", _CARD, _check_subtitle,
     "if quality.considered == quality.scored, everyHoldingCounted { return allStocksSubtitle }",
     "if quality.considered <= quality.scored, everyHoldingCounted { return allStocksSubtitle }"),
    ("all-while-a-ticker-is-not-counted", _CARD, _check_subtitle,
     "if quality.considered == quality.scored, everyHoldingCounted { return allStocksSubtitle }",
     "if quality.considered == quality.scored { return allStocksSubtitle }"),
    ("card-claims-all-by-default", _CARD, _check_subtitle,
     "    var everyHoldingCounted: Bool = false\n", "    var everyHoldingCounted: Bool = true\n"),
    ("all-before-an-answer", _CARD, _check_subtitle,
     "guard phase == .loaded, let quality, !quality.isIncomplete,",
     "guard let quality,"),
    ("all-with-nothing-rated", _CARD, _check_subtitle,
     "              quality.radarHasAnyRating else { return defaultSubtitle }",
     "              true else { return defaultSubtitle }"),
    ("section-over-estimate", _SECTION, _check_section_mount,
     "if let onLoadQuality, !score.isOfflineEstimate {", "if let onLoadQuality {"),
    ("card-raster-cache", _CARD, _check_card_theming,
     "        .cardSurface(cornerRadius: AppCornerRadius.large)\n",
     "        .cardSurface(cornerRadius: AppCornerRadius.large)\n        .drawingGroup()\n"),
    ("card-fixed-text-width", _CARD, _check_card_theming,
     "                        .font(AppTypography.labelSmall)\n",
     "                        .font(AppTypography.labelSmall)\n                        .frame(width: 60)\n"),
    ("card-gain-colour", _CARD, _check_card_theming,
     "        return level.color\n", "        return level.isAvailable ? AppColors.gain : AppColors.loss\n"),
    ("card-sheet-survives-a-deep-link", _CARD, _check_card_theming,
     "            showsInfo = false\n", "            _ = showsInfo\n"),
    ("advice-copy", _CARD, _check_copy,
     '"All your stocks\' Snapshot ratings, weighted by value"',
     '"All your stocks\' Snapshot ratings, weighted by value. You should buy the cheap ones."'),
    ("sheet-advice-copy", _SHEET, _check_sheet, "For education only. ", "For education only. You should buy the cheap ones. "),
    ("sheet-valuation-verdict-copy", _SHEET, _check_sheet,
     "High means lower multiples than its peers.", "High means lower multiples than its peers, so it looks undervalued."),
    ("sheet-wrong-level-floor", _SHEET, _check_sheet, "average 3.5 to just under 4.5.", "average 3.4 to just under 4.5."),
    ("sheet-ratings-out-of-order", _SHEET, _check_sheet, "(.growth, ", "(.price, "),
    ("sheet-levels-out-of-order", _SHEET, _check_sheet, "(.weak, ", "(.poor, "),
    ("info-back-at-the-bottom", _CARD, _check_info_button, '.accessibilityLabel("About portfolio Snapshots")',
     '.accessibilityLabel("What\'s this?")'),
    ("info-inside-the-toggle", _CARD, _check_info_button,
     "            VStack(alignment: .leading, spacing: AppSpacing.xxs) {\n                titleText\n",
     "            VStack(alignment: .leading, spacing: AppSpacing.xxs) {\n                HStack { titleText; infoButton }\n"),
    ("info-without-its-tap-area", _CARD, _check_info_button, "                .hitSlop(Self.infoTapInset)\n", ""),
    ("info-tap-area-too-small", _CARD, _check_info_button, "infoTapInset: CGFloat = 14", "infoTapInset: CGFloat = 6"),
    ("info-dead", _CARD, _check_info_button, "            showsInfo = true\n", "            showsInfo = false\n"),
    ("soft-orange-again", _STOCK_SHEET, _check_soft_is_red,
     'rating: "Soft",\n                                color: AppColors.bearish,',
     'rating: "Soft",\n                                color: AppColors.alertOrange,'),
]


@pytest.mark.parametrize("label, path, check, old, new", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_guard_fails_on_its_mutation(label, path, check, old, new):
    raw = _raw(path)
    assert old in raw, f"[{label}] the mutation anchor moved — update the mutation, not the guard"
    check(raw)  # the real source passes
    mutated = raw.replace(old, new, 1)
    assert mutated != raw
    with pytest.raises(AssertionError):
        check(mutated)


# ── 6. The two-file checks fail on their mutations (in memory; no Swift file is edited) ──

_PAIR_MUTATIONS = [
    ("load-reads-ahead-of-writes", _check_load_waits_for_queued_writes, "vm",
     "        await portfolioStore.waitForQueuedWrites(in: portfolioId)\n", ""),
    ("load-keeps-pre-wait-signature", _check_load_waits_for_queued_writes, "vm",
     "        // The holdings the server now holds (a failed write rolled back while this waited).\n"
     "        portfolioQualitySignature = qualitySignature(for: portfolioId)\n",
     "        // The holdings the server now holds (a failed write rolled back while this waited).\n"),
    ("wait-returns-at-once", _check_load_waits_for_queued_writes, "store",
     "            await tail.value\n        }\n    }\n\n    /// A superseded write's real outcome",
     "            _ = tail\n        }\n    }\n\n    /// A superseded write's real outcome"),
    ("save-always-invalidates", _check_load_waits_for_queued_writes, "vm",
     "        if !loadIsForSavedHoldings {\n            invalidatePortfolioQuality(for: portfolioId)\n        }",
     "        invalidatePortfolioQuality(for: portfolioId)"),
    ("unknown-statuses-read-as-all", _check_every_holding_counted, "vm",
     "        guard let statuses = statusesForPresentedGroup, !statuses.isEmpty else { return false }",
     "        guard let statuses = statusesForPresentedGroup, !statuses.isEmpty else { return true }"),
    ("screen-hardcodes-all", _check_every_holding_counted, "screen",
     "everyHoldingCounted: viewModel.portfolioInsightsEveryHoldingCounted,", "everyHoldingCounted: true,"),
]


@pytest.mark.parametrize("label, check, which, old, new", _PAIR_MUTATIONS, ids=[m[0] for m in _PAIR_MUTATIONS])
def test_each_two_file_guard_fails_on_its_mutation(label, check, which, old, new):
    files = {"vm": _raw(_VM), "store": _raw(_STORE), "screen": _raw(_SCREEN)}
    second = "store" if check is _check_load_waits_for_queued_writes else "screen"
    args = lambda f: (f["vm"], f[second])
    check(*args(files))  # the real source passes
    assert old in files[which], f"[{label}] the mutation anchor moved — update the mutation, not the guard"
    mutated = dict(files)
    mutated[which] = files[which].replace(old, new, 1)
    assert mutated[which] != files[which]
    with pytest.raises(AssertionError):
        check(*args(mutated))
