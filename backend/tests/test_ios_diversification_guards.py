"""Source-scan guards over the Diversification card's Swift (E2 mirror + E4 hint).

There is no XCTest target, so the two invariants below are pinned from Python by reading
the Swift source. Both were TestFlight reports on the same card:

  * 1.0 (8) — "I have crypto, but it doesn't reflect in here": the OFFLINE mirror
    (`DiversificationCalculator`) must bucket a coin as "Crypto" in both donuts, keep it
    out of the equity size mix (the feed hands it CoinGecko's cap, which would file Dogecoin
    under "Large Cap"), and fold a placeholder sector ("N/A") into "Other" — the same set of
    literals the backend's `PLACEHOLDER_TEXT` uses. The legend renders a sub-half-percent
    slice as "<1%", not "0%".
  * 1.0 (7) — "add something like 'need to add new tickers'": a client-derived hint under
    the verdict, rendered as a plain caption (no Button, no lineLimit), threaded screen →
    section → card, keyed on the SCORED holdings count (`holdingsCount`, which the DTO
    decoded and the UI model used to drop) so it can never disagree with "Based on N of M".
    The copy is a data-entry instruction; the June-2026 decision removed advice from this
    card and the disclaimer sits three rows below it.

Per `.claude/rules/testing.md` §3 and `project_source_scan_guard_vacuity`: comment-stripped,
brace-bound, mutation-tested by hand (see the STATUS log).
"""

import re
from pathlib import Path

import pytest

from app.services._classification_common import PLACEHOLDER_TEXT
from app.services.portfolio_insights_service import (
    CRYPTO_BUCKET, MIN_HOLDINGS, OTHER_SECTOR, UNKNOWN_CAP,
)

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_CALC = _IOS / "Core/Utilities/DiversificationCalculator.swift"
_CARD = _IOS / "Views/Molecules/DiversificationCard.swift"
# Batch 3 (2026-12-11): the concentration rows moved from the card into its "How this score
# works" sheet; the card keeps the one rounding rule (`shareText`) and the sheet calls it.
_SHEET = _IOS / "Views/Molecules/DiversificationMethodologySheet.swift"
_DONUT = _IOS / "Views/Atoms/DonutChartView.swift"
_MODELS = _IOS / "Models/TrackingModels.swift"
_VM = _IOS / "ViewModels/TrackingViewModel.swift"
_SECTION = _IOS / "Views/Organisms/PortfolioInsightsSection.swift"
_SCREEN = _IOS / "Views/Screens/TrackingView.swift"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"^[ \t]*//.*$", "", src, flags=re.M)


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


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved — update this guard, do not delete it"
    return _strip_comments(path.read_text())


# ── 0. Anti-vacuity ────────────────────────────────────────────────────────────


def test_the_comment_stripper_actually_strips():
    raw = _CALC.read_text()
    phrase = "Bucketing mirrors the backend too"
    assert phrase in raw, "the calculator's header comment moved"
    assert phrase not in _code(_CALC)
    # `///` doc comments too — the hint enum's doc names every forbidden word.
    assert "never a buy/sell/sector recommendation" in raw
    assert "never a buy/sell/sector recommendation" not in _code(_CALC)


def test_the_decl_bounding_actually_bounds():
    src = _code(_CALC)
    assert ".crypto" not in _decl_body(src, "private static func capBucket("), (
        "capBucket must know nothing about asset class — the crypto arm lives in the callers"
    )
    assert ".crypto" in _decl_body(src, "static func sectorBucket(")


# ── 1. The offline mirror buckets like the server ─────────────────────────────


def test_the_mirror_buckets_a_coin_as_crypto_in_both_donuts():
    src = _code(_CALC)
    assert f'static let cryptoBucket = "{CRYPTO_BUCKET}"' in src
    sector = _decl_body(src, "static func sectorBucket(")
    size = _decl_body(src, "static func sizeBucket(")
    for body in (sector, size):
        assert ".crypto" in body and "cryptoBucket" in body
    assert f'"{OTHER_SECTOR}"' in sector
    assert f'"{UNKNOWN_CAP}"' in size

    # v1 (an older server's scale, kept as `calculateV1`).
    calc = _decl_body(src, "private static func calculateV1(")
    assert "sectorWeights[sectorBucket(h)" in calc, "the sector loop must key on sectorBucket"
    assert "capAlloc[sizeBucket(h)" in calc, "the size donut must key on sizeBucket"
    # The equity size MIX skips coins: the guard sits inside the cap loop, before capBucket.
    cap_loop_at = calc.index("var capWeights")
    guard_at = calc.index("guard h.assetType != .crypto else { continue }")
    first_cap_bucket = calc.index("capBucket(h.marketCap)", cap_loop_at)
    assert cap_loop_at < guard_at < first_cap_bucket
    # v2 (2026-12-10): the size donut keys on sizeBucket too, and a coin is the "Crypto" group.
    v2 = _decl_body(src, "private static func calculateV2(")
    assert "sizeShares[sizeBucket(h)" in v2, "the v2 size donut must key on sizeBucket"
    assert "group: breadthGroup(h)" in v2, "the v2 rows must take their group from breadthGroup"
    group = _decl_body(src, "static func breadthGroup(")
    assert "isCrypto: h.assetType == .crypto" in group and "placeholders: placeholderText" in group


def test_the_swift_placeholder_set_equals_the_python_one():
    src = _code(_CALC)
    at = src.index("static let placeholderText: Set<String> = [")
    literal = src[at:src.index("]", at)]
    swift = set(re.findall(r'"((?:[^"\\]|\\.)*)"', literal))
    swift = {s.replace("\\u{2014}", "—").replace("\\u{2013}", "–") for s in swift}
    assert swift == set(PLACEHOLDER_TEXT), swift ^ set(PLACEHOLDER_TEXT)
    assert "unknown" not in swift


def test_the_legend_never_prints_zero_for_a_real_slice():
    body = _decl_body(_code(_DONUT), "struct DonutChartLegendItem")
    assert '"<1%"' in body and "value < 0.5" in body
    assert 'Text(formattedValue)' in body


# ── 2. holdingsCount reaches the UI model on both paths (S1) ──────────────────


def test_scored_holdings_count_reaches_the_ui_model_on_both_paths():
    models = _code(_MODELS)
    score = _decl_body(models, "struct DiversificationScore")
    assert "let holdingsCount: Int?" in score, "Int?, never Int = 0 — a forgotten constructor would fire the small-book hint"
    assert "holdingsCount: Int? = nil" in score
    mapper = _decl_body(models, "func toDiversificationScore()")
    assert "holdingsCount: holdingsCount" in mapper, "the DTO decodes it; the mapper used to drop it"
    for decl in ("private static func calculateV1(", "private static func calculateV2("):
        calc = _decl_body(_code(_CALC), decl)
        assert re.search(r"holdingsCount: n\b", calc), (
            f"the offline mirror must report its own count (not nil) — `{decl}`"
        )

    note = _decl_body(_code(_VM), "var portfolioInsightsCoverageNote")
    assert "displayedDiversificationScore?.holdingsCount" in note
    assert note.index("holdingsCount") < note.index("isHolding"), "scored count first, client count as fallback"
    # Clamped to the local total: the score is the LAST server answer and an in-tab removal
    # shrinks the group first — "Based on 3 of 2 tickers" otherwise.
    assert re.search(r"let used = min\(", note), "the scored count must be clamped to the local total"
    assert note.index("let total") < note.index("let used"), "the clamp needs the total first"


# ── 3. The hint (E4) ──────────────────────────────────────────────────────────


def test_hint_rules_are_the_three_branch_table():
    src = _code(_CALC)
    make = _decl_body(src, "static func make(scoredHoldings: Int, enteredTickers: Int, totalTickers: Int) -> String?")
    assert "DiversificationThresholds.smallBookHoldings" in make
    assert "totalTickers - enteredTickers" in make
    assert make.rstrip().endswith("return nil\n    }"), "the default must be nil (no hint)"
    returns = re.findall(r'return "', make)
    assert len(returns) == 3, f"expected exactly 3 copy branches, found {len(returns)}"


def test_hint_copy_never_reads_as_investment_advice():
    body = _decl_body(_code(_CALC), "enum DiversificationHint")
    strings = re.findall(r'"((?:[^"\\]|\\.)*)"', body)
    assert len(strings) >= 3, "anti-vacuity: the copy strings were not found"
    forbidden = ("buy", "sell", "should", "diversif", "improve", "across sectors", "risk")
    for s in strings:
        low = s.lower()
        for word in forbidden:
            assert word not in low, f"hint copy reads as advice: {word!r} in {s!r}"


def test_small_book_threshold_sits_above_the_scoring_floor():
    thresholds = _decl_body(_code(_CALC), "enum DiversificationThresholds")
    small = int(re.search(r"static let smallBookHoldings = (\d+)", thresholds).group(1))
    minimum = int(re.search(r"static let minimumHoldings = (\d+)", thresholds).group(1))
    assert small > minimum
    assert minimum == MIN_HOLDINGS, "the iOS floor must equal the backend MIN_HOLDINGS"


def test_the_card_renders_the_hint_under_the_score_row_as_a_plain_caption():
    card = _code(_CARD)
    overall = _decl_body(card, "private var overallSection")
    assert "GradientProgressBar(" in overall and "Text(coverageNote)" in overall, "scan drifted"
    assert "if let hint" in overall and "Text(hint)" in overall
    assert overall.index("Text(hint)") > overall.index("Text(coverageNote)"), "the hint sits under the score row"
    assert "Button" not in overall, "the hint is a caption, not a control"
    assert "lineLimit(" not in overall, "the hint must wrap at large Dynamic Type"
    assert "fixedSize(horizontal: false, vertical: true)" in overall
    # Control: brace-bounding separates the two declarations — the picker DOES hold a Button.
    assert "Button" in _decl_body(card, "private var breakdownPicker")


def test_the_hint_is_threaded_screen_to_section_to_card():
    section = _decl_body(_code(_SECTION), "private var content")
    # `uncountedLine:` may follow (2026-12); the three threaded arguments stay first, in order.
    assert re.search(r"DiversificationCard\(\s*score:\s*score,\s*coverageNote:\s*coverageNote,\s*hint:\s*hint\s*[,)]", section)
    screen = _decl_body(_code(_SCREEN), "struct AssetsTabContent")
    assert "hint: viewModel.portfolioInsightsHint" in screen
    accessor = _decl_body(_code(_VM), "var portfolioInsightsHint")
    assert "let scored = score.holdingsCount" in accessor, "keyed on the SCORED count, nil → no hint"
    assert "DiversificationHint.make(" in accessor
    assert "scoredHoldings: min(scored, active.items.count)" in accessor, "clamp like the caption"
    assert "enteredTickers: enteredHoldingsCount" in accessor
    assert "totalTickers: active.items.count" in accessor


# ── Review 2026-12-10: a rounded-down sliver, and palette colours that never repeat ────

_THEME = _IOS / "Theme/AppTheme.swift"


def test_a_listed_bucket_never_reads_zero_percent():
    """The server lists a bucket only when its weight is > 0, then rounds it to 1 decimal:
    a $50 coin beside $300k of stock arrives as 0.0. It must read "<1%" and count as a
    slice, so the big bucket reads ">99%" — never "100%" beside "0%" (TestFlight 1.0 (8))."""
    body = _decl_body(_code(_CARD), "static func percentTexts(")
    assert '"0%"' not in body, "percentTexts can still print 0% for a listed bucket"
    assert "let slices = values.filter { $0.isFinite && $0 >= 0 }.count" in body, (
        "a 0.0 sliver must count as a slice, or the dominant bucket reads 100%"
    )
    assert "return values.map { shareText($0, isWhole: slices <= 1) }" in body
    share = _decl_body(_code(_CARD), "static func shareText(")
    assert 'guard pct.isFinite, pct >= 0 else { return "—" }' in share, "malformed values read —"
    assert 'if pct < 0.5 { return "<1%" }' in share, "a listed 0.0 must read <1%, never 0%"
    assert "pct > 0 && pct < 0.5" not in share, "a listed 0.0 reads 0% again"


def _cut_trailing_comment(line: str) -> str:
    """`line` up to the first `//` outside a string literal (an escaped quote stays inside)."""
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


def _sheet_code(sheet_raw: str) -> str:
    """The sheet with EVERY comment gone, trailing ones included: a revert that keeps the old
    line as a trailing `// was: …` must not pass the moved guards below."""
    src = re.sub(r"/\*.*?\*/", "", sheet_raw, flags=re.S)
    return "\n".join(_cut_trailing_comment(line) for line in src.split("\n"))


def test_the_sheet_comment_stripper_cuts_trailing_comments_but_keeps_strings():
    src = 'let a = 1 // was: let a = 2\nlet url = "https://x//y" // tail\n    // whole line'
    assert _sheet_code(src).split("\n") == ["let a = 1 ", 'let url = "https://x//y" ', "    "]


def _check_sheet_percents(sheet_raw: str) -> None:
    """Every share the concentration rows print (now in the sheet) goes through the card's
    ONE rule, `DiversificationCard.shareText` — the sheet has no rounding of its own."""
    sheet = _sheet_code(sheet_raw)
    section = _decl_body(sheet, "private func concentrationSection(")
    assert section.count("DiversificationCard.shareText(") == 5, "a concentration percent is formatted by hand"
    assert not re.search(r"\\\(Int\(", section), "a percent printed with Int(...) bypasses the rule"
    assert "String(format:" not in section
    assert "func shareText(" not in sheet and "func percentTexts(" not in sheet, (
        "the sheet grew a second rounding rule"
    )
    rollup = _decl_body(sheet, "static func smallerSectorsLine(")
    assert "DiversificationCard.shareText(member.percentage, isWhole: false)" in rollup


def test_every_percent_on_the_card_is_rounded_by_one_rule():
    """Review round 2: the legend used largest-remainder rounding while every other percent
    (and the server's reason line) rounded half up on its own — [40.4, 30.3, 29.3] read
    "41%" in the legend under "40%" in the line above. One per-value rule now."""
    card = _code(_CARD)
    texts = _decl_body(card, "static func percentTexts(")
    for token in ("byRemainder", "left -= 1", ".rounded(.down)", "sorted"):
        assert token not in texts, f"percentTexts rounds on its own again ({token})"
    share = _decl_body(card, "static func shareText(")
    assert "let rounded = Int((pct + 0.5).rounded(.down))" in share, "half up, like _pct_text"
    assert 'if rounded >= 100 && !isWhole { return ">99%" }' in share
    _check_sheet_percents(_SHEET.read_text())
    # The portfolio Snapshots card (batch 3: it replaced the quality mix) prints the capped
    # scope and the radar's coverage through shareText, and every holding row through
    # percentTexts — no rounding of its own.
    snapshots = _snapshots_code()
    assert snapshots.count("DiversificationCard.shareText(") == 2
    assert snapshots.count("DiversificationCard.percentTexts(") == 1
    assert not re.search(r"\\\(Int\(", snapshots) and "String(format:" not in snapshots


def _hex_pair(theme: str, name: str, depth: int = 0):
    m = re.search(
        rf'static let {name} = Color\(lightHex: "([0-9A-Fa-f]{{6}})", darkHex: "([0-9A-Fa-f]{{6}})"\)',
        theme,
    )
    if m:
        return m.group(1).upper(), m.group(2).upper()
    alias = re.search(rf"static var {name}: Color \{{ (\w+) \}}", theme)
    assert alias and depth < 3, f"cannot resolve AppColors.{name} to two hex values"
    return _hex_pair(theme, alias.group(1), depth + 1)


def _rgb_distance(a: str, b: str) -> float:
    pa = [int(a[i:i + 2], 16) for i in (0, 2, 4)]
    pb = [int(b[i:i + 2], 16) for i in (0, 2, 4)]
    return sum((x - y) ** 2 for x, y in zip(pa, pb)) ** 0.5


def test_the_breakdown_palette_is_pairwise_distinct_in_light_and_dark():
    """`neutral` is `caution` — the same #F59E0B as `cautionGraphic` in dark — so a book with
    7 sectors drew two slices in one colour. Every pair must differ in BOTH modes."""
    card = _code(_CARD)
    m = re.search(r"private static let palette: \[Color\] = \[(.*?)\]", card, flags=re.S)
    assert m, "the palette declaration moved"
    tokens = re.findall(r"AppColors\.(\w+)", m.group(1))
    assert len(tokens) >= 6, tokens
    assert not {"gain", "loss", "gainGraphic", "lossGraphic", "bullish", "bearish"} & set(tokens), (
        "a sector is not good or bad: no gain/loss colours in the breakdown"
    )
    theme = _THEME.read_text()
    pairs = {t: _hex_pair(theme, t) for t in tokens}
    for mode in (0, 1):
        for i, a in enumerate(tokens):
            for b in tokens[i + 1:]:
                d = _rgb_distance(pairs[a][mode], pairs[b][mode])
                assert d >= 40, (
                    f"{a} and {b} are near-identical in {'light' if mode == 0 else 'dark'} "
                    f"mode ({pairs[a][mode]} vs {pairs[b][mode]}, distance {d:.0f})"
                )


def test_buckets_past_the_palette_never_wrap_onto_a_bigger_buckets_colour():
    card = _code(_CARD)
    assert "% Self.palette.count" not in card and "% palette.count" not in card, (
        "wrapping round the palette gives the 8th bucket the 1st bucket's colour"
    )
    color = _decl_body(card, "static func paletteColor(_ index: Int) -> Color")
    assert "palette[min(max(index, 0), palette.count - 1)]" in color
    assert card.count("Self.paletteColor(index)") >= 3, "the donut and the ranked bars must share it"


# ── Review 2026-12-10 (round 2): shares of the WHOLE book, buckets that hold a holding ──

# Batch 3 (2026-12-11): the portfolio Snapshots radar replaced the quality mix card; its own
# guards (with a self-run mutation list) are tests/test_ios_portfolio_snapshots_guards.py.
_QUALITY = _IOS / "Views/Molecules/PortfolioSnapshotsCard.swift"


def _snapshots_code() -> str:
    """`_code(_QUALITY)` with TRAILING `//` comments cut too (outside string literals): a
    revert kept as `return false // was: return quality?.isIncomplete == true` must fail."""
    out = []
    for line in _code(_QUALITY).split("\n"):
        in_string, i = False, 0
        while i < len(line):
            if in_string and line[i] == "\\":
                i += 2
                continue
            if line[i] == '"':
                in_string = not in_string
            elif not in_string and line.startswith("//", i):
                line = line[:i]
                break
            i += 1
        out.append(line)
    return "\n".join(out)


def _check_industry_whole(sheet_raw: str) -> None:
    section = _decl_body(_sheet_code(sheet_raw), "private func concentrationSection(")
    # Score v2 (2026-12-10): "the whole" is the donut's SLICE count, never `sectorCount` —
    # on v2 that counts KNOWN groups only, so Technology 99.7% + a 0.3% "Other" slice has
    # sectorCount 1 and would read "100%" beside a two-slice donut.
    assert "let sectorIsWhole = score.sectorAllocations.count <= 1" in section
    assert "let industryIsWhole = sectorIsWhole && c.topSectorIndustries.count == 1" in section
    assert "score.sectorCount" not in section, "the whole-book wording reads sectorCount again"
    assert "isWhole: industryIsWhole" in section
    assert "isWhole: c.topSectorIndustries.count == 1" not in section, (
        "an industry reads 100% under a sector that reads >99%"
    )


def test_an_industry_is_the_whole_book_only_when_its_sector_is():
    """`top_sector_industries[].percentage` is a share of the WHOLE book (schemas/tracking.py).
    NVDA $99.6k + BTC $390 → "Inside Technology (>99% of value)" over "Semiconductors 100%"
    was the bug: an industry claimed more of the book than its own sector. The rows moved to
    the "How this score works" sheet in batch 3 (2026-12-11); the rule moved with them."""
    _check_industry_whole(_SHEET.read_text())


def _check_industry_rows(sheet_raw: str) -> None:
    """Owner 2026-12-12: each industry under "Inside <sector>" on its own line, never one
    " · "-joined line; past the row limit the rest are counted ("+N more"), never dropped."""
    code = _sheet_code(sheet_raw)
    section = re.sub(r"\s+", " ", _decl_body(code, "private func concentrationSection("))
    assert "let shownIndustries = Array(c.topSectorIndustries.prefix(Self.industryRowLimit))" in section
    assert "let hiddenIndustries = c.topSectorIndustries.count - shownIndustries.count" in section
    assert ("ForEach(Array(shownIndustries.enumerated()), id: \\.offset) { _, industry in "
            "industryRow(industry.name, DiversificationCard.shareText(industry.percentage, "
            "isWhole: industryIsWhole)) }") in section, "the industries are not one row each"
    assert 'if hiddenIndustries > 0 { Text("+\\(hiddenIndustries) more")' in section, (
        "industries past the limit vanish without a count"
    )
    assert "joined(separator:" not in section, "the industries went back to one joined line"
    assert re.search(r"static let industryRowLimit = [3-9]\b", code), "the row limit is gone or out of range"
    # The block stays one VoiceOver element and never clamps (Dynamic Type): no one-line limit
    # anywhere in the concentration rows, the combine after the industries list.
    assert ".lineLimit(" not in section, "a one-line clamp in the concentration rows"
    tail = section[section.index("if hiddenIndustries > 0 {"):]
    assert (".frame(maxWidth: .infinity, alignment: .leading) "
            ".accessibilityElement(children: .combine)") in tail, (
        "the industries block is no longer one VoiceOver element"
    )
    row = re.sub(r"\s+", " ", _decl_body(code, "private func industryRow("))
    assert "Text(name)" in row and "Text(share)" in row
    for clamp in (".lineLimit(1)", ".frame(width:", "minimumScaleFactor"):
        assert clamp not in row, f"an industry row clamps its text ({clamp})"


def test_each_industry_has_its_own_line():
    _check_industry_rows(_SHEET.read_text())


# The industries block's closing modifiers (unique: it is the last block before `industryRowLimit`).
_INDUSTRIES_TAIL = ("                .frame(maxWidth: .infinity, alignment: .leading)\n"
                    "                .accessibilityElement(children: .combine)\n"
                    "            }\n        }\n    }\n\n"
                    "    /// The most industries listed under the top sector, one per line.")

# Each moved guard must fail on its mutation (in memory; the Swift file is never edited).
_SHEET_MUTATIONS = [
    ("industries-joined-again", _check_industry_rows,
     "                    ForEach(Array(shownIndustries.enumerated()), id: \\.offset) { _, industry in\n",
     "                    Text(shownIndustries.map(\\.name).joined(separator: \" · \"))\n"
     "                    ForEach(Array(shownIndustries.enumerated()), id: \\.offset) { _, industry in\n"),
    ("industries-past-limit-dropped", _check_industry_rows,
     "                    if hiddenIndustries > 0 {\n", "                    if false {\n"),
    ("industries-block-clamped", _check_industry_rows,
     _INDUSTRIES_TAIL, "                .lineLimit(1)\n" + _INDUSTRIES_TAIL),
    ("industries-block-not-combined", _check_industry_rows,
     _INDUSTRIES_TAIL, _INDUSTRIES_TAIL.replace("                .accessibilityElement(children: .combine)\n", "")),
    ("industry-row-one-line", _check_industry_rows,
     "            Text(name)\n                .font(AppTypography.bodySmall)\n",
     "            Text(name)\n                .lineLimit(1)\n                .font(AppTypography.bodySmall)\n"),
    ("industry-whole-ignores-sector", _check_industry_whole,
     "let industryIsWhole = sectorIsWhole && c.topSectorIndustries.count == 1",
     "let industryIsWhole = c.topSectorIndustries.count == 1"),
    ("industry-whole-from-sectorcount", _check_industry_whole,
     "let sectorIsWhole = score.sectorAllocations.count <= 1", "let sectorIsWhole = score.sectorCount <= 1"),
    ("industry-whole-revert-kept-as-trailing-comment", _check_industry_whole,
     "let industryIsWhole = sectorIsWhole && c.topSectorIndustries.count == 1",
     "let industryIsWhole = c.topSectorIndustries.count == 1 // was: let industryIsWhole = sectorIsWhole && "
     "c.topSectorIndustries.count == 1"),
    ("percent-by-hand", _check_sheet_percents,
     "concentrationRow(\"Top 3 holdings\", DiversificationCard.shareText(c.top3Pct, isWhole: false))",
     "concentrationRow(\"Top 3 holdings\", \"\\(Int(c.top3Pct))%\")"),
    ("sheet-own-rounding-rule", _check_sheet_percents,
     "    private func concentrationRow(",
     "    static func shareText(_ pct: Double) -> String { \"\\(pct)%\" }\n\n    private func concentrationRow("),
    ("smaller-sectors-own-rounding", _check_sheet_percents,
     "\\(DiversificationCard.shareText(member.percentage, isWhole: false))",
     "\\(Int(member.percentage.rounded()))%"),
]


@pytest.mark.parametrize("label, check, old, new", _SHEET_MUTATIONS, ids=[m[0] for m in _SHEET_MUTATIONS])
def test_the_moved_sheet_guards_fail_on_their_mutation(label, check, old, new):
    raw = _SHEET.read_text()
    assert old in raw, f"[{label}] the mutation anchor moved — update the mutation, not the guard"
    check(raw)  # the real source passes
    mutated = raw.replace(old, new, 1)
    assert mutated != raw
    with pytest.raises(AssertionError):
        check(mutated)


def test_a_snapshots_axis_row_with_holdings_never_disappears():
    """The server rounds `weight_pct` to 1 decimal: $300 of a coin beside $1M of stock is a
    "Not rated" row of weight 0.0. The quality mix once dropped such a bucket, so the rest read
    "100%" while the footnote still counted the coin. The Snapshots card (batch 3) draws all
    five axis rows whether rated or not, and each opens onto EVERY holding the server listed,
    a 0.0 share reading "<1%" through the shared rule."""
    card = _snapshots_code()
    loaded = _decl_body(card, "private func loadedContent(")
    assert re.search(
        r"ForEach\(Self\.rowOrder, id: \\\.self\) \{\s*category in\s*axisRow\(category, axis: byCategory\[category\]\)\s*\}",
        loaded,
    ), "an axis row can be skipped"
    holdings = _decl_body(card, "private func holdingsList(")
    assert "ForEach(Array(axis.holdings.enumerated()), id: \\.element.id)" in holdings
    assert ".filter" not in holdings and "weightPct > 0" not in holdings, "a holding row is filtered out"
    assert "DiversificationCard.percentTexts(axis.holdings.map { $0.weightPct ?? .nan })" in holdings, (
        "the holding shares must share the sliver-aware percentTexts"
    )


def test_the_insights_answer_decodes_new_fields_leniently():
    """A bad optional field must never fail the whole answer (the card would read "Couldn't
    load"). Pins the custom decoder field by field, and the sub-score `detail` that sits
    inside the REQUIRED `sub_scores` array."""
    models = _code(_MODELS)
    dto = _decl_body(models, "struct PortfolioInsightsDTO: Codable {")
    assert "init(from decoder: Decoder) throws {" in dto, "PortfolioInsightsDTO is back to synthesized decoding"
    for token in (
        "computedAt = Self.lenient(c, String.self, .computedAt)",
        "holdings = Self.lenient(c, [LenientElement<PortfolioHoldingStatusDTO>].self, .holdings)?",
        ".compactMap(\\.value)",
        "concentration = Self.lenient(c, ConcentrationDTO.self, .concentration)",
    ):
        assert token in dto, f"a 2026-12 field is decoded strictly (`{token}` missing)"
    lenient = _decl_body(dto, "private static func lenient<")
    assert "return try c.decodeIfPresent(type, forKey: key)" in lenient and "return nil" in lenient
    element = _decl_body(models, "private struct LenientElement<Wrapped: Decodable>: Decodable {")
    assert "value = try Wrapped(from: decoder)" in element and "value = nil" in element
    sub = _decl_body(models, "extension DiversificationSubScoreDTO {")
    detail = sub[sub.index("do {"):]
    assert "detail = try c.decodeIfPresent(String.self, forKey: .detail)" in detail and "detail = nil" in detail, (
        "a non-string sub-score detail fails the whole insights answer"
    )
    assert "detail = try c.decode(" not in sub


# ── Review round 3: a rating not read in time is "still loading", and is asked again ────

def test_snapshots_with_ratings_still_loading_offer_refresh_and_are_asked_again():
    """Ratings not read in time show the pending line + Refresh and are asked for again (on
    open and on pull-to-refresh); a failed load — or an answer without the radar — shows
    Retry and nothing else. Batch 3: the Snapshots card replaced the quality mix."""
    card = _snapshots_code()
    on_open = _decl_body(card, "static func shouldLoadOnOpen(")
    assert re.search(r"case \.loaded:\s*return quality\?\.isIncomplete == true", on_open), (
        "opening the card never re-asks an answer that still had ratings loading"
    )
    assert re.search(r"case \.idle, \.failed:\s*return true", on_open)
    assert re.search(r"case \.loading:\s*return false", on_open)
    header = _decl_body(card, "private var header: some View")
    assert "Self.shouldLoadOnOpen(phase: phase, quality: quality)" in header, (
        "the header's open action bypasses the re-ask rule"
    )
    loaded = _decl_body(card, "private func loadedContent(")
    pending_block = _decl_body(loaded, "if quality.isIncomplete")
    assert "Self.pendingText(quality.pendingCount)" in pending_block
    assert 'retryButton(title: "Refresh")' in pending_block, "no Refresh for ratings still loading"
    failed = _decl_body(card, "private var failedContent: some View")
    assert 'retryButton(title: "Retry")' in failed, "a failed load offers no Retry"
    expanded = _decl_body(card, "private var expandedContent: some View")
    assert re.search(r"case \.failed:\s*failedContent\s*case \.idle:", expanded)
    assert re.search(r"if let axes = quality\.snapshotAxes \{\s*loadedContent\(quality, axes: axes\)\s*\}"
                     r"\s*else \{\s*failedContent\s*\}", expanded), "an answer without the radar is not the failed state"

    models = _code(_MODELS)
    dto = _decl_body(models, "struct PortfolioQualityDTO")
    count = _decl_body(dto, "var pendingCount: Int")
    assert "max(0, $1.pending ?? 0)" in count, "a missing or negative count must read as 0"
    assert "if let radar = snapshotAxes {" in count, "the pending count ignores the radar's axes"
    assert re.search(r"var isIncomplete: Bool \{ pendingCount > 0 \|\| snapshotAxes == nil \}", dto)

    vm = _code(_VM)
    refresh = _decl_body(vm, "func refresh() async")
    reask = _decl_body(refresh, "if Self.qualityNeedsReask(")
    assert "Task { await self.loadPortfolioQuality() }" in reask, (
        "pull-to-refresh must re-ask without holding the spinner for the 20 s fan-out"
    )
    assert refresh.index("await loadData()") < refresh.index("Self.qualityNeedsReask(")
    rule = _decl_body(vm, "static func qualityNeedsReask(")
    assert re.search(r"case \.failed:\s*return true", rule)
    assert re.search(r"case \.loaded:\s*return quality\?\.isIncomplete == true", rule)
    assert re.search(r"case \.idle, \.loading:\s*return false", rule)


def test_the_offline_estimate_hands_the_card_the_servers_one_decimal_percent():
    """Review round 3: the card rounds the 1-decimal percent the server sends (40.46 → 40.5
    → "41%"). The offline estimate passed the raw 40.46 ("40%"), so the same holdings read
    differently online and offline."""
    calc = _code(_CALC)
    body = _decl_body(calc, "private static func calculateV1(")
    maps = re.findall(r"\.map \{ SectorAllocation\(name: \$0\.key, percentage: ([^)]*\))", body)
    assert len(maps) == 2, f"expected the sector and size allocations, found {maps}"
    assert all(m.startswith("wirePercent($0.value)") for m in maps), maps
    assert "* 100.0) }" not in body, "a raw percentage is back"
    # v2: the sector donut, its rolled-up members and the size donut — all through wirePercent.
    v2 = _decl_body(calc, "private static func calculateV2(")
    v2_allocs = re.findall(r"SectorAllocation\(name: \$0\.name, percentage: ([^\n]*)", v2)
    assert len(v2_allocs) == 3, f"expected 3 v2 allocations, found {v2_allocs}"
    assert all(a.startswith("wirePercent($0.share))") for a in v2_allocs), v2_allocs
    assert "* 100.0) }" not in v2
    # 2026-12-10: Python's `round(x, 1)` exactly (the exact binary value, ties to even) —
    # `(weight * 1000).rounded() / 10` read 0.15 % as 0.2 where the server sends 0.1.
    wire = _decl_body(calc, "static func wirePercent(")
    assert "DiversificationBreadth.roundTenth(weight * 100.0)" in wire, "not rounded like the server"
    tenth = _decl_body(calc, "static func roundTenth(")
    assert 'String(format: "%.1f", x)' in tenth and "Double(text)" in tenth
