"""Overview review of the merged push tree, 2026-12-22, finding OV-COMPAT-1: a stock screen whose
`/overview` came back without its chart said "No chart data", never "Couldn't load this range".

Why: since the Overview deep check (2026-12-21) the FULL overview no longer raises when the chart read
fails (an FMP 429 / 5xx on `historical-chart/5min`, say): it serves every other section, `chart_data`
`[]` and `incomplete_sections: ["chart"]` (`stock_overview_service._get_volatile` → `chart_failed` →
`_build_overview`; `test_overview_deepcheck_2026_12_21_b1.py` pins that half). `applyOverview` never
read `incompleteSections`, so it recorded an EMPTY, NOT-failed chart write: `chartPlaceholder` stays
nil and the canvas draws "No chart data", which tells the user this stock has no prices; and nothing
re-read the bars until a range tap, a pull-to-refresh or the 30 s intraday timer.

The fix (`TickerDetailViewModel.applyOverview`): a branch AFTER `keepShownBars` (bars already on
screen for this stamp still win) for "the server said chart, and there are no bars": it records the
empty write as FAILED (`recordChartWrite([], stamp: requestedStamp, failed: true)` → "Couldn't load
this range"), skips `noteChartFetched` (nothing was fetched, and its stamp gates the evening re-read),
and starts ONE `/chart` re-read off the load's path, unless the selection changed during the load
(the catch-up fetch already reads the NEW range; re-reading the old one would land over it).

There is no XCTest target: SOURCE SCANS (comments stripped, brace-bound to `applyOverview`), each
mutation-checked below, plus the backend↔iOS literal both sides must agree on.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_VM_PATH = _ROOT / "frontend/ios/ios/ViewModels/TickerDetailViewModel.swift"
_MODELS_PATH = _ROOT / "frontend/ios/ios/Models/StockOverviewResponseModels.swift"
_SERVICE_PATH = _ROOT / "backend/app/services/stock_overview_service.py"

_APPLY = "private func applyOverview(_ response: StockOverviewResponseDTO"
_BRANCH = 'else if (response.incompleteSections ?? []).contains("chart") && display.chartPricePoints.isEmpty {'


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    """Drop `/* */` blocks, `//` lines and trailing `//` tails (a `//` after whitespace, so the
    `https://` inside a string literal survives)."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)
    out = []
    for line in src.splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _raw(path: Path) -> str:
    assert path.exists(), f"this scan has drifted — {path} moved"
    return path.read_text(encoding="utf-8")


def _walk(src: str, open_at: int) -> str:
    assert src[open_at] == "{", src[open_at: open_at + 40]
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_at: i + 1]
    pytest.fail("unbalanced braces")


def _block(src: str, header: str) -> str:
    """The brace-balanced body of the first declaration (or branch) starting with `header`."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    return _walk(src, src.index("{", start + len(header) - 1))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def test_the_scanners_are_not_vacuous():
    src = "func a() {\n    // b()\n    let y = 1 /* c() */\n    if y { d() }\n}\nfunc e() { f() }"
    body = _block(_strip_comments(src), "func a()")
    assert "b()" not in body and "c()" not in body and "d()" in body and "f()" not in body
    assert '"https://x"' in _strip_comments('let u = "https://x"')
    with pytest.raises(AssertionError):
        _block(src, "func missing()")


# ── the source checks (each run on the live file, and on mutants below) ──────


def _apply_body(vm_raw: str) -> str:
    return _flat(_block(_strip_comments(vm_raw), _APPLY))


def _branch_body(vm_raw: str) -> str:
    apply = _apply_body(vm_raw)
    assert _BRANCH in apply, "applyOverview no longer has the chart-unavailable branch"
    return _block(apply, _BRANCH)


def _check_the_branch_follows_the_kept_bars(vm_raw: str) -> None:
    """Bars already on screen for this stamp (a pull-to-refresh blip) still win: the branch is the
    `else if` straight after `if keepShownBars`, and the ordinary write is the `else` after it."""
    apply = _apply_body(vm_raw)
    keep = apply.find("if keepShownBars {")
    assert keep != -1, "applyOverview no longer branches on keepShownBars"
    keep_body = _block(apply[keep:], "if keepShownBars {")
    after_keep = apply[keep + len("if keepShownBars ") + len(keep_body):]
    assert after_keep.lstrip().startswith(_BRANCH), after_keep[:160]
    branch = _block(after_keep, _BRANCH)
    rest = after_keep[after_keep.find(_BRANCH) + len(_BRANCH) - 1 + len(branch):]
    assert rest.lstrip().startswith("else { self.tickerData = display self.recordChartWrite("
                                    "display.chartPricePoints, stamp: requestedStamp)"), rest[:160]


def _check_the_write_is_a_failed_one(vm_raw: str) -> None:
    branch = _branch_body(vm_raw)
    assert "self.tickerData = display" in branch
    assert branch.count("self.recordChartWrite([], stamp: requestedStamp, failed: true)") == 1, branch
    assert branch.count("recordChartWrite(") == 1, "one write, and it is the failed one"
    assert "noteChartFetched" not in branch, "nothing was fetched: the fetch stamp must not move"
    assert "chartRequestGen" not in branch, "no bars landed: an in-flight /chart may still land"


def _check_one_re_read_unless_the_selection_moved(vm_raw: str) -> None:
    branch = _branch_body(vm_raw)
    guard = _block(branch, "if !selectionChanged {")
    assert "let range: ChartTimeRange = requestedStamp.range" in guard
    assert "Task { [weak self] in await self?.fetchChartData(ticker, range: range) }" in guard, guard
    assert branch.count("fetchChartData(") == 1, "exactly one re-read, inside the selection guard"
    assert "reportFailure: false" not in guard, "a failed re-read must keep 'Couldn't load this range'"
    assert "await self.fetchChartData" not in branch, "off the load's path: the screen must not wait"


_CHECKS = (
    _check_the_branch_follows_the_kept_bars,
    _check_the_write_is_a_failed_one,
    _check_one_re_read_unless_the_selection_moved,
)


@pytest.mark.parametrize("check", _CHECKS, ids=lambda c: c.__name__)
def test_the_live_view_model_passes(check):
    check(_raw(_VM_PATH))


def test_a_failed_write_is_what_the_placeholder_reads():
    """The note the branch relies on: `chartLoadFailed` on the stamp the pills show →
    "Couldn't load this range", and `recordChartWrite` sets that flag from `failed`."""
    vm = _flat(_strip_comments(_raw(_VM_PATH)))
    placeholder = _block(vm, "var chartPlaceholder: ChartPlaceholder? {")
    assert ('if chartLoadFailed { return lastChartStamp == selectedChartStamp ? '
            'ChartPlaceholder.note("Couldn\'t load this range") : .loading }') in placeholder, placeholder
    record = _block(vm, "private func recordChartWrite(_ bars: [StockPricePoint], stamp: ChartBarsStamp, "
                        "failed: Bool = false) {")
    assert "if chartLoadFailed != failed { chartLoadFailed = failed }" in record
    # Set BEFORE the same-stamp early return, so a failed write on the stamp already shown sticks.
    assert record.find("chartLoadFailed = failed") < record.find("guard stamp != lastChartStamp")


def test_the_backend_and_the_app_name_the_section_alike():
    """The section name is a contract: the service appends "chart" and the DTO decodes
    `incomplete_sections` as `incompleteSections`."""
    service = _raw(_SERVICE_PATH)
    assert 'if isinstance(volatile, dict) and volatile.get("chart_failed"):\n            incomplete.append("chart")' \
        in service
    models = _flat(_strip_comments(_raw(_MODELS_PATH)))
    assert "let incompleteSections: [String]?" in models
    assert 'case incompleteSections = "incomplete_sections"' in models


# ── mutation checks: every guard above fails on the bug it pins ──────────────


def _mutant(old: str, new: str) -> str:
    src = _raw(_VM_PATH)
    assert src.count(old) == 1, f"mutation anchor drifted: {old!r} x{src.count(old)}"
    return src.replace(old, new)


_MUTANTS = {  # name → (source text, its replacement, the checks that must catch it)
    "branch removed (the old behaviour)": (
        _BRANCH, _BRANCH.replace("else if", "else if false &&"),
        (_check_the_branch_follows_the_kept_bars, _check_the_write_is_a_failed_one),
    ),
    "a not-failed write": (
        "self.recordChartWrite([], stamp: requestedStamp, failed: true)",
        "self.recordChartWrite([], stamp: requestedStamp)",
        (_check_the_write_is_a_failed_one,),
    ),
    "no re-read": (
        "await self?.fetchChartData(ticker, range: range)\n",
        "_ = range\n",
        (_check_one_re_read_unless_the_selection_moved,),
    ),
    "re-read even when the selection moved": (
        "if !selectionChanged {\n                let range: ChartTimeRange",
        "if true {\n                let range: ChartTimeRange",
        (_check_one_re_read_unless_the_selection_moved,),
    ),
    "the re-read reports no failure": (
        "await self?.fetchChartData(ticker, range: range)\n",
        "await self?.fetchChartData(ticker, range: range, reportFailure: false)\n",
        (_check_one_re_read_unless_the_selection_moved,),
    ),
    "the fetch stamp moves": (
        "self.recordChartWrite([], stamp: requestedStamp, failed: true)\n",
        "self.recordChartWrite([], stamp: requestedStamp, failed: true)\n            self.noteChartFetched(at: fetchedAt)\n",
        (_check_the_write_is_a_failed_one,),
    ),
}


@pytest.mark.parametrize("name", sorted(_MUTANTS))
def test_each_guard_fails_on_its_mutant(name):
    old, new, checks = _MUTANTS[name]
    mutated = _mutant(old, new)
    for check in checks:
        with pytest.raises(AssertionError):
            check(mutated)


def test_a_moved_branch_fails_the_order_check():
    """Before `keepShownBars`, the branch would blank bars a pull-to-refresh blip should keep."""
    src = _raw(_VM_PATH)
    flat = _flat(_strip_comments(src))
    assert "if keepShownBars {" in flat
    swapped = src.replace("        if keepShownBars {\n", "        if false {\n", 1)
    with pytest.raises(AssertionError):
        _check_the_branch_follows_the_kept_bars(swapped)
