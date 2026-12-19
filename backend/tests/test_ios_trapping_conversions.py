"""Swift conversions that TRAP (crash) rather than throw — none may ship.

Swift has two failure styles and they are not interchangeable. A `throw` is recoverable
and, in a decoder, costs one field. A TRAP is `fatalError` — it kills the app, cannot be
caught, and leaves no error anywhere. Three of these shipped:

  * `Int(Double)` traps on NaN, ±Infinity, and anything outside Int64's range.
    `TrackingView.formatNumber` ran `String(Int(value))` behind only a
    `truncatingRemainder(dividingBy: 1) == 0` check, so typing 20 digits into the
    unbounded `.decimalPad` Shares field and switching to Dollars crashed the config
    sheet. `MoneyMovesContentModels`' two "lenient" decoders — whose entire stated
    purpose is that one bad value cannot break the payload — had the same hole, where
    it is worse: a content JSONB carrying `1e30` crashes the app at DECODE time.

  * `Dictionary(uniqueKeysWithValues:)` traps on a duplicate key.
    `EarningsTimelineChart` keyed on fiscal YEAR, which the backend derives as
    `int(date[:4])` with no dedupe — a company that moved its fiscal year-end ships two
    points for one calendar year and the chart crashed on open. Six more sites keyed on
    `ticker.uppercased()`, where two rows differing only in case collapse onto one key.

Comment-stripped per .claude/rules/testing.md §3 — the fixes left prose naming every
token this file greps for, so an unstripped scan would pass on the explanation.
"""

from __future__ import annotations

import pathlib
import re

import pytest

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"

# Preview/mock scaffolding is allowed to be loose; it never sees server data.
_EXEMPT_SUFFIXES = ("PalettePreview.swift", "AppearanceProbe.swift", "ThemeContrastAudit.swift")


def _swift_files():
    for p in sorted(_IOS.rglob("*.swift")):
        if p.name.endswith(_EXEMPT_SUFFIXES):
            continue
        yield p


def _stripped(path: pathlib.Path) -> str:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def test_no_dictionary_is_built_with_the_trapping_initialiser():
    """`uniquingKeysWith:` is always available and never traps — use it."""
    offenders = []
    for p in _swift_files():
        for i, line in enumerate(_stripped(p).splitlines(), 1):
            if "uniqueKeysWithValues" in line:
                offenders.append(f"{p.relative_to(_IOS)}:{i}")
    assert offenders == [], (
        "Dictionary(uniqueKeysWithValues:) TRAPS on a duplicate key — a hard crash, not a "
        f"catchable error. Use `uniquingKeysWith:`. Offenders: {offenders}"
    )


def test_no_unguarded_int_conversion_of_a_double():
    """`Int(someDouble)` needs BOTH a finite check and a magnitude check.

    The guard must be within a few lines — `Int(...)` on an already-`Int` expression is
    fine, so this only flags conversions whose argument is a known Double-valued name.
    """
    offenders = []
    # `\$?` — closure shorthand: `Int($0.value)` was invisible to the old pattern (the
    # argument had to start with a letter), and two decoded signal counts in
    # HomeRepository shipped unguarded through exactly that form.
    pattern = re.compile(r"\bInt\((?!try|Int|UInt)(\$?[A-Za-z_0-9][A-Za-z0-9_.]*)\)")
    for p in _swift_files():
        lines = _stripped(p).splitlines()
        for i, line in enumerate(lines):
            for m in pattern.finditer(line):
                arg = m.group(1)
                # Only Double-ish argument names are candidates.
                if not re.search(r"(value|d|price|amount|shares|total|num)$", arg, re.I):
                    continue
                # `Int(String)` is FAILABLE (returns an Optional) and never traps — only
                # a Double argument is dangerous. A `guard let`/`if let` on the same line
                # proves the failable overload is in play.
                if re.search(r"\b(guard|if)\s+let\b", line):
                    continue
                window = "\n".join(lines[max(0, i - 8): i + 1])
                has_finite = "isFinite" in window or "finiteOrNil" in window
                has_bound = any(t in window for t in
                                ("magnitude", "9_007_199", "9.2e18", "Int64", "clamp"))
                if has_finite and has_bound:
                    continue
                # `rounded()`-only guards are NOT sufficient: 1e30 is a whole number.
                offenders.append(f"{p.relative_to(_IOS)}:{i + 1}  Int({arg})")
    assert offenders == [], (
        "Int(Double) TRAPS on NaN, +/-Infinity and anything outside Int64. A "
        "`truncatingRemainder`/`rounded()` check does NOT cover magnitude — 1e30 is a "
        f"whole number. Guard with isFinite AND a magnitude bound. Offenders: {offenders}"
    )


# `Int(x.rounded())` in the layers that hold decoded values, with no finite + magnitude check in
# sight, that were read one by one (2026-12-19). "bounded": the operand cannot be huge.
# "DEBT": a huge served value still traps there; fix it and delete the entry. Never add a DEBT one.
_ROUNDED_TRIAGED = {
    ("Models/ChartViewport.swift", "Int((left - 0.5).rounded(.down))"): "bounded: screen geometry",
    ("Models/ChartViewport.swift", "Int((left + w.visibleCount + 0.5).rounded(.up))"): "bounded: geometry",
    ("Models/ChatConversationModels.swift", "Int((Double(elapsedMs ?? 0) / 1000).rounded())"): "bounded: an Int / 1000",
    ("Models/FairValueModels.swift", "Int((days / 30.44).rounded())"): "bounded: two parsed dates",
    ("Models/FairValueModels.swift", "Int((Double(months) / 12).rounded())"): "bounded: an Int / 12",
    ("Models/FairValueModels.swift", "Int(abs(gap).rounded())"): "DEBT: a near-zero estimate",
    ("Models/TickerDetailModels.swift", "Int(abs(gap).rounded())"): "DEBT: a near-zero price",
    ("Models/ResearchModels.swift", "Int(score.rounded())"): "DEBT: overall_score",
    ("Models/TickerReportModels.swift", "Int(score.rounded())"): "DEBT: the report score",
    ("Models/TrillionClubModels.swift", "Int(size.rounded())"): "bounded: guarded <= 1000 above",
    ("Models/TrillionClubModels.swift", "Int((fraction * 100).rounded())"): "bounded: guarded <= 1.0005",
    ("Services/JourneyContentStore.swift", "Int((seconds / 60.0).rounded(.up))"): "bounded: a word count",
}
_ROUNDED = re.compile(r"\bInt\((?:\((?:[^()]|\([^()]*\))*\)|[\w.$]+(?:\([^()]*\))?)\.rounded\([^()]*\)\)")


def test_no_unguarded_int_conversion_of_a_rounded_double():
    """`Int(d.rounded())` traps exactly like `Int(d)`, and the pattern above cannot see it: the
    Money Moves decoder crashed on `1e30` through this form while that test was green."""
    offenders, seen = [], set()
    for p in _swift_files():
        rel = p.relative_to(_IOS).as_posix()
        if not rel.startswith(("Models/", "Services/", "Core/Repositories/")):
            continue
        lines = _stripped(p).splitlines()
        for i, line in enumerate(lines):
            for m in _ROUNDED.finditer(line):
                window = "\n".join(lines[max(0, i - 8): i + 1])
                if "isFinite" in window and re.search(r"magnitude|\bmin\(|abs\(\w+\) <", window):
                    continue
                seen.add((rel, m.group(0)))
                if (rel, m.group(0)) not in _ROUNDED_TRIAGED:
                    offenders.append(f"{rel}:{i + 1}  {m.group(0)}")
    assert offenders == [], (
        "Int(x.rounded()) TRAPS on NaN, infinity and anything outside Int64. Guard it with "
        f"isFinite AND a magnitude bound: {offenders}"
    )
    assert len(seen) >= 5, "the pattern stopped matching — this guard has gone vacuous"


@pytest.mark.parametrize("name", [
    "Views/Screens/TrackingView.swift",
    "Models/MoneyMovesContentModels.swift",
    "Views/Molecules/EarningsTimelineChart.swift",
])
def test_the_three_files_that_shipped_a_trap_still_carry_their_guard(name):
    """Anti-vacuity: pins the specific fixes, so a whole-tree regex change cannot hide one."""
    src = _stripped(_IOS / name)
    assert "isFinite" in src or "uniquingKeysWith" in src, (
        f"{name} lost the guard that stopped it trapping"
    )
