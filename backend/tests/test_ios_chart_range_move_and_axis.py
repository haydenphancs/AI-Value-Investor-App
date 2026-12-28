"""The detail chart, 2026-12-27: dates that sat under the wrong bars, and a line coloured by the
wrong question.

DATES. `ChartXAxisLabels` places each label with an `alignmentGuide(.leading)` inside a ZStack. A
ZStack starts at its FIRST label, and the frame around it then put that label at the left edge: the
whole row slid left by the first label's own offset. Apple's 3-month chart read "Dec 14" above
Dec 4, the 6-month one "Dec 2" above Nov 12, and "2010" sat over early 2004 on SPY's ALL. The fix is
a clear line as wide as the axis, first in each stack, so the stack starts where the axis does.

COLOUR. The line took TODAY's direction on every range: NVIDIA down 26% over six months and Bitcoin
down 44% over a year were drawn green. Every range but 1D now takes its own move (first price to
newest), and that change is printed above the chart with BOTH its dates: while a market trades, a
fund's daily chart still ends at yesterday's close, and "Since Jun 26 +1.47%" under a live price
already below Jun 26 would be false.

Source scans (comments stripped, brace-bound, each killed by the mutations at the end), plus one
EXECUTED test that runs the real Swift maths under `xcrun swift -` (a build slot on the owner's Mac;
"executed" is in its name). No network.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"

PATHS: Dict[str, Path] = {
    "axis": _IOS / "Views/Molecules/Chart/ChartXAxisLabels.swift",
    "chart": _IOS / "Views/Molecules/TickerChartView.swift",
    "canvas": _IOS / "Views/Molecules/Chart/MainChartCanvas.swift",
    "line": _IOS / "Views/Molecules/Chart/ChartRangeMoveLine.swift",
    "series": _IOS / "Core/ChartSeries.swift",
    "models": _IOS / "Models/TickerDetailModels.swift",
    "stock": _IOS / "Views/Screens/TickerDetailView.swift",
    "etf": _IOS / "Views/Screens/ETFDetailView.swift",
    "crypto": _IOS / "Views/Screens/CryptoDetailView.swift",
    "index": _IOS / "Views/Screens/IndexDetailView.swift",
    "commodity": _IOS / "Views/Screens/CommodityDetailView.swift",
}
_SCREENS = ("stock", "etf", "crypto", "index", "commodity")

Source = Dict[str, str]


# ── helpers ───────────────────────────────────────────────────────────────────


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for raw in src.splitlines():
        if raw.strip().startswith("//"):
            continue
        out.append(re.sub(r"(?<!:)//.*$", "", raw))
    return "\n".join(out)


def _walk(src: str, start: int, open_ch: str = "{") -> str:
    close_ch = {"{": "}", "(": ")"}[open_ch]
    assert src[start] == open_ch, src[start: start + 40]
    depth = 0
    for j in range(start, len(src)):
        if src[j] == open_ch:
            depth += 1
        elif src[j] == close_ch:
            depth -= 1
            if depth == 0:
                return src[start: j + 1]
    raise AssertionError(f"unbalanced {open_ch}{close_ch}")


def _block(src: str, header: str) -> str:
    """The braces after `header`, which must name one declaration."""
    assert src.count(header) == 1, f"guard is stale: {header!r} found {src.count(header)} times"
    return _walk(src, src.index("{", src.index(header)))


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src).strip()


@pytest.fixture(scope="module")
def code() -> Source:
    return {key: _strip_comments(path.read_text(encoding="utf-8")) for key, path in PATHS.items()}


# ── the dates ─────────────────────────────────────────────────────────────────


def guard_every_label_stack_opens_on_the_full_width_anchor(code: Source) -> None:
    axis = code["axis"]
    struct = _block(axis, "struct ChartXAxisLabels: View")
    stacks: List[str] = []
    for m in re.finditer(r"\bZStack\b[^{]*\{", struct):
        body = _walk(struct, m.end() - 1)
        if ".alignmentGuide(" in body:
            assert "alignment: .topLeading" in m.group(0), "the labels are counted from the leading edge"
            stacks.append(_flat(body[1:-1]))
    assert len(stacks) == 2, f"expected the bar labels and the 1D times, found {len(stacks)} stacks"
    assert struct.count(".alignmentGuide(") == 2, "a label is placed outside the two anchored stacks"
    for body in stacks:
        assert body.startswith("axisAnchor(width: geometry.size.width) ForEach("), (
            "the stack starts at its first label again: every date slides left by that label's offset"
        )


def guard_the_anchor_is_as_wide_as_the_axis_and_adds_no_height(code: Source) -> None:
    anchor = _flat(_block(code["axis"], "private func axisAnchor(width: CGFloat) -> some View"))
    assert anchor == "{ Color.clear.frame(width: width, height: 0) }", anchor


# ── the colour ────────────────────────────────────────────────────────────────


def guard_the_line_takes_the_ranges_own_direction(code: Source) -> None:
    chart = _block(code["chart"], "struct TickerChartView: View")
    body = _block(chart, "var body: some View")
    call = _walk(body, body.index("MainChartCanvas(") + len("MainChartCanvas"), "(")
    assert re.search(r"\bisPositive: move\?\.rose \?\? isPositive,", call), (
        "the canvas is handed today's direction on every range again"
    )
    assert body.count("let move = rangeMove(of: series)") == 1
    # `series` first: building it is what refreshes the key `rangeMove(of:)` reads.
    assert body.index("let series = self.series") < body.index("let move = rangeMove(of: series)")


def guard_only_one_day_keeps_the_days_direction(code: Source) -> None:
    fn = _flat(_block(code["chart"], "private func rangeMove(of series: ChartSeries) -> ChartRangeMove?"))
    assert fn == (
        "{ let drawnRange = seriesBox.builtKey?.stamp.range ?? displayedRange "
        "return drawnRange == .oneDay ? nil : series.rangeMove }"
    ), fn


def guard_the_move_is_the_chosen_range_not_the_window_in_view(code: Source) -> None:
    move = _flat(_block(code["series"], "var rangeMove: ChartRangeMove?"))
    assert move.startswith(
        "{ let start = rangeStartIndex guard start >= 0, start < count - 1, let last = close.last else { return nil }"
    ), move
    assert "let first = close[start]" in move
    assert "guard first.isFinite, last.isFinite, first != 0, last != 0 else { return nil }" in move
    for window in ("frame", "visibleRange", "window", "drawRange"):
        assert window not in move, f"the colour follows the {window}: it would flip under the finger"


def guard_the_colour_and_the_figure_read_one_move(code: Source) -> None:
    struct = _block(code["series"], "nonisolated struct ChartRangeMove: Equatable, Sendable")
    assert _flat(_block(struct, "var rose: Bool")) == "{ last >= first }"
    percent = _flat(_block(struct, "var percent: Double?"))
    assert "guard first > 0 else { return nil }" in percent
    assert "let value = (last - first) / first * 100" in percent
    assert "return value.isFinite ? value : nil" in percent


# ── the change above the chart ────────────────────────────────────────────────


def guard_the_change_is_drawn_in_a_strip_of_fixed_height(code: Source) -> None:
    body = _flat(_block(_block(code["chart"], "struct TickerChartView: View"), "var body: some View"))
    assert body.count(".padding(.top, ChartRangeMoveLine.rowHeight)") == 1, (
        "the strip above the canvas must be kept on every range, or a pill tap moves the chart"
    )
    assert re.search(
        r"\.padding\(\.top, ChartRangeMoveLine\.rowHeight\) \.overlay\(alignment: \.topTrailing\) \{ "
        r"if let move \{ ChartRangeMoveLine\(move: move\) "
        r"\.frame\(height: ChartRangeMoveLine\.rowHeight, alignment: \.bottom\)", body
    ), "the change is no longer drawn over the reserved strip"
    row = _flat(_block(code["line"], "static var rowHeight: CGFloat"))
    assert row.startswith("{ max(AppSpacing.lg,"), "the strip is lower than the gap it replaced"


def guard_no_screen_adds_a_second_gap(code: Source) -> None:
    for key in _SCREENS:
        src = code[key]
        assert src.count("TickerChartView(") == 1, key
        start = src.index("TickerChartView(") + len("TickerChartView")
        after = src[start + len(_walk(src, start, "(")):].lstrip()
        assert not after.startswith("."), (
            f"{key}: the screen pads the chart again, over the strip the chart now keeps itself"
        )


def guard_the_line_names_both_dates_and_asserts_no_flat_direction(code: Source) -> None:
    line = _block(code["line"], "struct ChartRangeMoveLine: View")
    body = _flat(_block(line, "var body: some View"))
    assert ("if let percent = move.percent, "
            "let period = Self.period(from: move.startDate, to: move.endDate) {") in body, (
        "the change no longer names the day it ends: under a live price it would read as `until now`")
    assert "Text(period.text)" in body
    assert ".accessibilityLabel(Self.spoken(percent, over: period.spoken))" in body
    tone = _flat(_block(line, "private func tone(_ percent: Double) -> Color"))
    assert tone == (
        "{ guard !Self.readsFlat(percent) else { return AppColors.textSecondary } "
        "return percent > 0 ? AppColors.bullish : AppColors.bearish }"
    ), tone
    move = _flat(_block(code["series"], "var rangeMove: ChartRangeMove?"))
    assert ("ChartRangeMove(startDate: dates[start], endDate: dates[count - 1], "
            "first: first, last: last)") in move, "a date belongs to another bar than its price"


_GUARDS: Tuple[Callable[[Source], None], ...] = (
    guard_every_label_stack_opens_on_the_full_width_anchor,
    guard_the_anchor_is_as_wide_as_the_axis_and_adds_no_height,
    guard_the_line_takes_the_ranges_own_direction,
    guard_only_one_day_keeps_the_days_direction,
    guard_the_move_is_the_chosen_range_not_the_window_in_view,
    guard_the_colour_and_the_figure_read_one_move,
    guard_the_change_is_drawn_in_a_strip_of_fixed_height,
    guard_no_screen_adds_a_second_gap,
    guard_the_line_names_both_dates_and_asserts_no_flat_direction,
)


@pytest.mark.parametrize("guard", _GUARDS, ids=lambda g: g.__name__)
def test_guard(guard: Callable[[Source], None], code: Source) -> None:
    guard(code)


# ── each guard fails on the code it is there to refuse ────────────────────────

_MUTATIONS: List[Tuple[str, str, str, str, int, Callable[[Source], None]]] = [
    # (name, file, old, new, which occurrence, guard)
    ("bar labels without the anchor", "axis", "                    axisAnchor(width: geometry.size.width)\n", "", 0,
     guard_every_label_stack_opens_on_the_full_width_anchor),
    ("1D times without the anchor", "axis",
     "                axisAnchor(width: geometry.size.width)\n                ForEach(Array", "                ForEach(Array", 0,
     guard_every_label_stack_opens_on_the_full_width_anchor),
    ("anchor of no width", "axis", "Color.clear.frame(width: width, height: 0)", "Color.clear.frame(width: 0, height: 0)", 0,
     guard_the_anchor_is_as_wide_as_the_axis_and_adds_no_height),
    ("anchor that takes the row's height", "axis", "Color.clear.frame(width: width, height: 0)",
     "Color.clear.frame(width: width)", 0, guard_the_anchor_is_as_wide_as_the_axis_and_adds_no_height),
    ("today's colour on every range", "chart", "isPositive: move?.rose ?? isPositive,", "isPositive: isPositive,", 0,
     guard_the_line_takes_the_ranges_own_direction),
    ("1D coloured by its first bar", "chart", "return drawnRange == .oneDay ? nil : series.rangeMove",
     "return series.rangeMove", 0, guard_only_one_day_keeps_the_days_direction),
    ("the tapped pill instead of the drawn bars", "chart",
     "let drawnRange = seriesBox.builtKey?.stamp.range ?? displayedRange", "let drawnRange = selectedRange", 0,
     guard_only_one_day_keeps_the_days_direction),
    ("the first loaded bar, not the range's", "series", "let start = rangeStartIndex\n        guard start >= 0",
     "let start = 0\n        guard start >= 0", 0, guard_the_move_is_the_chosen_range_not_the_window_in_view),
    ("a missing price counts", "series", "first.isFinite, last.isFinite, first != 0, last != 0",
     "first.isFinite, last.isFinite", 0, guard_the_move_is_the_chosen_range_not_the_window_in_view),
    ("one bar is a move", "series", "start < count - 1, let last", "start < count, let last", 0,
     guard_the_move_is_the_chosen_range_not_the_window_in_view),
    ("flat is a fall", "series", "var rose: Bool { last >= first }", "var rose: Bool { last > first }", 0,
     guard_the_colour_and_the_figure_read_one_move),
    ("a percentage of a price below zero", "series", "guard first > 0 else { return nil }",
     "guard first != 0 else { return nil }", 0, guard_the_colour_and_the_figure_read_one_move),
    ("measured from the newest price", "series", "(last - first) / first * 100", "(last - first) / last * 100", 0,
     guard_the_colour_and_the_figure_read_one_move),
    ("the strip only when there is a change", "chart", ".padding(.top, ChartRangeMoveLine.rowHeight)",
     ".padding(.top, move == nil ? 0 : ChartRangeMoveLine.rowHeight)", 0,
     guard_the_change_is_drawn_in_a_strip_of_fixed_height),
    ("a lower strip", "line", "max(AppSpacing.lg,", "max(AppSpacing.xs,", 0,
     guard_the_change_is_drawn_in_a_strip_of_fixed_height),
    ("a screen's own gap", "commodity", "afterHoursTail: viewModel.extendedHours?.tail\n                        )\n",
     "afterHoursTail: viewModel.extendedHours?.tail\n                        )\n                        .padding(.top, AppSpacing.lg)\n",
     0, guard_no_screen_adds_a_second_gap),
    ("no dates", "line", "Text(period.text)", 'Text("Change")', 0,
     guard_the_line_names_both_dates_and_asserts_no_flat_direction),
    ("the end is taken for now", "line", "to: move.endDate)", "to: ChartDateFormatters.fullDate.string(from: Date()))", 0,
     guard_the_line_names_both_dates_and_asserts_no_flat_direction),
    ("the end date of another bar", "series", "endDate: dates[count - 1]", "endDate: dates[start]", 0,
     guard_the_line_names_both_dates_and_asserts_no_flat_direction),
    ("a flat move in red", "line", "guard !Self.readsFlat(percent) else { return AppColors.textSecondary }\n", "", 0,
     guard_the_line_names_both_dates_and_asserts_no_flat_direction),
]


@pytest.mark.parametrize("name,key,old,new,nth,guard", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_the_guard_refuses(name: str, key: str, old: str, new: str, nth: int,
                           guard: Callable[[Source], None], code: Source) -> None:
    src = code[key]
    assert src.count(old) >= 1, f"stale mutation {name!r}: {old!r} is not in {PATHS[key].name}"
    broken = dict(code)
    broken[key] = src.replace(old, new, 1)
    assert broken[key] != src
    with pytest.raises(AssertionError):
        guard(broken)


def test_every_guard_has_a_mutation() -> None:
    assert {m[5] for m in _MUTATIONS} == set(_GUARDS)


# ── the real Swift, run ───────────────────────────────────────────────────────


def _run_swift(source: str) -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=source, text=True, encoding="utf-8",
                              capture_output=True, timeout=240)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"xcrun swift did not run: {type(exc).__name__}")
    assert proc.returncode == 0, f"swift failed:\n{proc.stderr[-4000:]}"
    return proc.stdout


def _whole(src: str, header: str) -> str:
    """`header` and its braces, without the isolation keywords a script does not need."""
    return (header + " " + _block(src, header)).replace("nonisolated ", "")


_HARNESS = """
import Foundation

%(money)s
%(dates)s
%(move)s

struct ChartSeries {
    let dates: [String]
    let close: [Double]
    let rangeStartIndex: Int
    var count: Int { close.count }
    %(range_move)s
}

enum Line {
    %(places)s
    %(flat)s
    %(percent)s
    %(period)s
    %(spoken)s
}

func show(_ name: String, _ closes: [Double], from start: Int = 0) {
    let dates = closes.indices.map { String(format: "2026-03-%%02d", $0 + 1) }
    guard let m = ChartSeries(dates: dates, close: closes, rangeStartIndex: start).rangeMove else {
        print("\\(name)|nil"); return
    }
    let text = m.percent.map { Line.percentText($0) } ?? "none"
    print("\\(name)|\\(m.rose)|\\(text)|\\(m.startDate)|\\(m.endDate)")
}

show("nvda", [150, 192.53, 200, 141.83], from: 1)
show("rise", [100, 90, 110])
show("flat", [100, 90, 100])
show("tiny loss", [100_000, 99_999.9999])
show("one bar", [100])
show("empty", [])
show("start is the last bar", [100, 90], from: 1)
show("start past the end", [100, 90], from: 2)
show("nan first", [.nan, 90])
show("infinite last", [100, .infinity])
show("missing first", [0, 90])
show("missing last", [100, 0])
show("from below zero", [-37.63, 70])
show("aapl", [0.152, 271.4])
show("overflow", [.leastNonzeroMagnitude, 1e300])

let now = ChartDateFormatters.parseDate("2026-12-27")!
for (a, b) in [("2026-06-26", "2026-12-24"), ("2025-12-24", "2026-12-24"), ("2019-06-26", "2019-12-24"),
               ("2018-12-24", "2019-12-24"), ("2026-12-17 13:00:00", "2026-12-24 12:30:00"),
               ("2026-12-24 09:30:00", "2026-12-24 12:30:00"), ("2019-12-24 09:30:00", "2019-12-24 12:30:00"),
               ("1980-12-31", "2026-12-24"), ("", "2026-12-24"), ("2026-06-26", "soon")] {
    let period = Line.period(from: a, to: b, now: now)
    print("period|\\(a)>\\(b)|\\(period?.text ?? "nil")|\\(period?.spoken ?? "nil")")
}
let newYear = ChartDateFormatters.parseDate("2027-01-02")!
print("period|new year|\\(Line.period(from: "2026-06-26", to: "2026-12-31", now: newYear)!.text)|-")
print("spoken|" + Line.spoken(-26.334, over: "from Jun 26 to Dec 24"))
print("spoken|" + Line.spoken(1234.56, over: "from Dec 31, 1980 to Dec 24, 2026"))
print("spoken|" + Line.spoken(-0.0001, over: "on Dec 24"))
"""


def test_the_range_move_and_its_words_executed(code: Source) -> None:
    line = code["line"]
    out = _run_swift(_HARNESS % {
        "money": _whole(code["models"], "nonisolated enum HeaderMoney"),
        "dates": _whole(code["models"], "enum ChartDateFormatters"),
        "move": _whole(code["series"], "nonisolated struct ChartRangeMove: Equatable, Sendable"),
        "range_move": _whole(code["series"], "var rangeMove: ChartRangeMove?"),
        "places": _whole(line, "private static func places(_ percent: Double) -> Int").replace("private ", ""),
        "flat": _whole(line, "static func readsFlat(_ percent: Double) -> Bool"),
        "percent": _whole(line, "static func percentText(_ percent: Double) -> String"),
        "period": _whole(line, """static func period(from first: String, to last: String,
                       now: Date = Date()) -> (text: String, spoken: String)?"""),
        "spoken": _whole(line, "static func spoken(_ percent: Double, over period: String) -> String"),
    }).splitlines()
    rows = {r.split("|")[0]: r.split("|")[1:] for r in out if not r.startswith(("period|", "spoken|"))}
    assert rows["nvda"] == ["false", "-26.33%", "2026-03-02", "2026-03-04"]
    assert rows["rise"] == ["true", "+10.00%", "2026-03-01", "2026-03-03"]
    assert rows["flat"] == ["true", "0.00%", "2026-03-01", "2026-03-03"]
    assert rows["tiny loss"] == ["false", "0.00%", "2026-03-01", "2026-03-02"], "a loss that reads zero carries no minus"
    for name in ("one bar", "empty", "start is the last bar", "start past the end", "nan first",
                 "infinite last", "missing first", "missing last"):
        assert rows[name] == ["nil"], name
    assert rows["from below zero"] == ["true", "none", "2026-03-01", "2026-03-02"], "it rose, but no percentage of it is honest"
    assert rows["aapl"] == ["true", "+178,453%", "2026-03-01", "2026-03-02"]
    assert rows["overflow"] == ["true", "none", "2026-03-01", "2026-03-02"]
    periods = {r.split("|")[1]: r.split("|")[2:] for r in out if r.startswith("period|")}
    assert periods["2026-06-26>2026-12-24"] == ["Jun 26 – Dec 24", "from Jun 26 to Dec 24"]
    assert periods["2025-12-24>2026-12-24"][0] == "Dec 24, 2025 – Dec 24, 2026"
    assert periods["2019-06-26>2019-12-24"][0] == "Jun 26 – Dec 24, 2019", "a delisted company's last months"
    assert periods["2018-12-24>2019-12-24"][0] == "Dec 24, 2018 – Dec 24, 2019"
    assert periods["2026-12-17 13:00:00>2026-12-24 12:30:00"][0] == "Dec 17 – Dec 24"
    assert periods["2026-12-24 09:30:00>2026-12-24 12:30:00"] == ["Dec 24", "on Dec 24"]
    assert periods["2019-12-24 09:30:00>2019-12-24 12:30:00"][0] == "Dec 24, 2019"
    assert periods["1980-12-31>2026-12-24"][0] == "Dec 31, 1980 – Dec 24, 2026"
    assert periods[">2026-12-24"] == ["nil", "nil"] and periods["2026-06-26>soon"] == ["nil", "nil"]
    assert periods["new year"][0] == "Jun 26 – Dec 31, 2026", "seen in January, the year is said"
    assert [r.split("|")[1] for r in out if r.startswith("spoken|")] == [
        "Down 26.33 percent from Jun 26 to Dec 24",
        "Up 1235 percent from Dec 31, 1980 to Dec 24, 2026", "Unchanged on Dec 24",
    ]
