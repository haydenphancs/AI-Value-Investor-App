"""Source-scan guards and ports for the Financials-tab PROFIT POWER and SIGNAL OF CONFIDENCE view
fixes of the 2026-12-21 deep check (group "profitsoc").

* PP-IOS-1 — both margin charts (the tab's Profit Power and the report's Profitability
  drill-down) anchor their axis on the NEWEST period: an extreme value sets the axis only within
  `newestAnchorFactor` × max(extreme, the newest period's reach). JOBY's 2025, the one year with
  real revenue, was a strip at 0% under a −50k% axis built by its ~$1M-revenue years.
* PP-IOS-2 — Profit Power's gridlines and axis labels sit on the numbers they print ("-1.8k%"
  is the line at −1,800, never a line at −1,850).
* PP-IOS-3 — the legend lists only the lines the chart draws (a bank has no gross or FCF line),
  and none under the chart's empty state.
* SOC-IOS-1 — the Capital view's cells and axis carry the reporting currency, never converted.
* SOC-IOS-2 — the "nothing returned" note and the blank baseline follow the shared per-view rule
  (`SignalOfConfidenceScale.showsNothingReturned`): never over real trailing-12-month yield bars.
* SOC-IOS-4 — ONE snapped tick list draws the gridlines AND the left-axis labels.

No Swift is compiled here. Comments are stripped (string-aware) before every scan, every scan is
brace-bound to the declaration it means, and every guard was mutation-checked once
(testing.md §3).
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend" / "ios" / "ios"
_MOLECULES = _IOS / "Views" / "Molecules"
_PP_CHART = _MOLECULES / "ProfitPowerChartView.swift"
_PROF_CHART = _MOLECULES / "ProfitabilityChartView.swift"
_LEGEND = _MOLECULES / "ProfitPowerLegendView.swift"
_PP_CARD = _IOS / "Views" / "Organisms" / "ProfitPowerSectionCard.swift"
_DOMAIN = _IOS / "Core" / "Utilities" / "ChartDomain.swift"
_FORMAT = _IOS / "Core" / "Utilities" / "CompactNumberFormat.swift"
_SOC_CHART = _MOLECULES / "SignalOfConfidenceChartView.swift"
_SOC_MODELS = _IOS / "Models" / "SignalOfConfidenceModels.swift"
_DIVIDEND_CARD = _MOLECULES / "DividendInfoCard.swift"


# ── Swift source helpers ─────────────────────────────────────────────────────────────────────


def _skip_string(src: str, i: int) -> int:
    """Index just past the string literal that starts at `i` (a `"`, `\"\"\"` or `#"` raw
    string). Interpolations `\\( … )` are skipped with their nested strings."""
    n = len(src)
    hashes = 0
    while i + hashes < n and src[i + hashes] == "#":
        hashes += 1
    j = i + hashes
    if src.startswith('"""', j):
        close = '"""' + "#" * hashes
        end = src.find(close, j + 3)
        return n if end == -1 else end + len(close)
    if hashes:
        close = '"' + "#" * hashes
        end = src.find(close, j + 1)
        return n if end == -1 else end + len(close)
    j += 1
    while j < n and src[j] != '"' and src[j] != "\n":
        if src[j] == "\\":
            if j + 1 < n and src[j + 1] == "(":
                k, depth = j + 2, 1
                while k < n and depth:
                    if src[k] == '"':
                        k = _skip_string(src, k)
                        continue
                    if src[k] == "(":
                        depth += 1
                    elif src[k] == ")":
                        depth -= 1
                    k += 1
                j = k
                continue
            j += 2
            continue
        j += 1
    return min(n, j + 1)


def _strip_swift_comments(src: str) -> str:
    """Drop `//` and (nested) `/* */` comments, keeping string literals intact — so a `"//"`
    inside a string survives and a token named only in a comment does not."""
    out: List[str] = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == '"' or (c == "#" and re.match(r'#+"', src[i:i + 8])):
            j = _skip_string(src, i)
            out.append(src[i:j])
            i = j
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            depth, j = 0, i
            while j < n:
                if src.startswith("/*", j):
                    depth += 1
                    j += 2
                    continue
                if src.startswith("*/", j):
                    depth -= 1
                    j += 2
                    if depth == 0:
                        break
                    continue
                j += 1
            out.append("\n" * src.count("\n", i, j))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return _strip_swift_comments(path.read_text(encoding="utf-8"))


def _block(code: str, signature: str) -> str:
    """The brace-balanced body of the ONE declaration that starts with `signature`."""
    count = code.count(signature)
    assert count == 1, f"{signature!r} found {count} times — the guard cannot tell which one"
    i = code.index(signature)
    j = code.index("{", i + len(signature) - (1 if signature.endswith("{") else 0))
    depth = 0
    for k in range(j, len(code)):
        if code[k] == "{":
            depth += 1
        elif code[k] == "}":
            depth -= 1
            if depth == 0:
                return code[j + 1:k]
    raise AssertionError(f"unbalanced braces after {signature!r}")


def _norm(text: str) -> str:
    return " ".join(text.split())


def _swift_number(scope: str, declaration: str) -> float:
    m = re.search(rf"{re.escape(declaration)} = ([0-9_.]+)\b", scope)
    assert m, f"{declaration} not found — the port cannot read the Swift constant"
    return float(m.group(1).replace("_", ""))


def _pp_view() -> str:
    return _block(_code(_PP_CHART), "struct ProfitPowerChartView: View {")


def _prof_view() -> str:
    return _block(_code(_PROF_CHART), "struct ProfitabilityChartView: View {")


def _legend_view() -> str:
    return _block(_code(_LEGEND), "struct ProfitPowerLegendView: View {")


def _pp_card() -> str:
    return _block(_code(_PP_CARD), "struct ProfitPowerSectionCard: View {")


def _chart_domain() -> str:
    return _block(_code(_DOMAIN), "enum ChartDomain {")


def _soc_view() -> str:
    return _block(_code(_SOC_CHART), "struct SignalOfConfidenceChartView: View {")


# ── Python ports: Swift rounding, ChartDomain, the formatters ────────────────────────────────


def _round_away(x: float) -> float:
    """Swift `.rounded()` (`.toNearestOrAwayFromZero`)."""
    return math.copysign(math.floor(abs(x) + 0.5), x)


def _round(x: float, rule: str) -> float:
    if rule == "nearest":
        return _round_away(x)
    assert rule == "toward_zero", rule
    return float(math.trunc(x))


_MIN_SPAN = 1.0


def _make(values, include_zero=True, headroom=0.15, fallback=(0.0, 1.0)):
    """Port of `ChartDomain.make`."""
    finite = [v for v in values if math.isfinite(v)]
    if not finite:
        return fallback
    lo, hi = min(finite), max(finite)
    if include_zero:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    span = hi - lo
    pad = max(span * headroom, _MIN_SPAN / 2 if span == 0 else 0.0)
    if hi > 0 or span == 0:
        hi += pad
    if lo < 0:
        lo -= pad
    if hi - lo < _MIN_SPAN:
        mid = (hi + lo) / 2
        lo, hi = mid - _MIN_SPAN / 2, mid + _MIN_SPAN / 2
        if include_zero:
            lo, hi = min(lo, 0.0), max(hi, _MIN_SPAN)
    return (lo, hi)


def _robust(values, include_zero=True, headroom=0.15, fallback=(0.0, 1.0)):
    """Port of `ChartDomain.robust` (Tukey far-out fences)."""
    finite = sorted(v for v in values if math.isfinite(v))
    n = len(finite)
    if n < 4:
        return _make(finite, include_zero, headroom, fallback)
    q1 = finite[n // 4]
    q3 = finite[min((n * 3) // 4, n - 2)]
    iqr = max(q3 - q1, abs(q3) * 0.1, _MIN_SPAN)
    return _make([max(finite[0], q1 - 3 * iqr), min(finite[-1], q3 + 3 * iqr)],
                 include_zero, headroom, fallback)


def _off_scale(v: float, domain: Tuple[float, float]) -> bool:
    return math.isfinite(v) and (v < domain[0] or v > domain[1])


def _fifths(domain: Tuple[float, float], count: int = 4) -> List[float]:
    """Port of `ChartDomain.gridValues(in:count:)`."""
    lo, hi = domain
    span = hi - lo
    if not (math.isfinite(span) and span > 0):
        return []
    step = span / (count + 1)
    return [lo + step * k for k in range(1, count + 1)]


def _snap_label(value: float, rule: str, step: Callable[[float], float]) -> float:
    """Port of `ChartDomain.snappedLabelValue(_:_:step:)`."""
    if not math.isfinite(value):
        return value
    size = step(abs(value))
    if not (math.isfinite(size) and size > 0):
        return value
    scaled = value / size * (1 + 1e-12)
    snapped = _round(scaled, rule) * size
    return 0.0 if snapped == 0 else snapped


def _distinct(values: Sequence[float], domain: Tuple[float, float]) -> List[float]:
    """Port of `ChartDomain.distinctTicks(_:in:)`."""
    kept: List[float] = []
    for v in values:
        if not math.isfinite(v) or not (domain[0] <= v <= domain[1]) or v in kept:
            continue
        kept.append(0.0 if v == 0 else v)
    return kept


def _snapped_ticks(domain: Tuple[float, float], plot_height: float,
                   step: Callable[[float], float], min_gap: float = 24) -> List[float]:
    """Port of `ChartDomain.snappedTicks(in:plotHeight:minGap:step:)` (unchanged by this fix)."""
    lo, hi = domain
    span = hi - lo
    if not (math.isfinite(span) and span > 0 and plot_height > 0):
        return []

    def snap(value: float, rule: str) -> float:
        size = step(abs(value))
        if not (math.isfinite(size) and size > 0):
            return value
        return _round(value / size * (1 + 1e-12), rule) * size

    candidates: List[float] = []
    if hi > 0:
        candidates.append(min(snap(hi, "toward_zero"), hi))
    if lo < 0:
        candidates.append(max(snap(lo, "toward_zero"), lo))
    if hi > 0:
        candidates += [snap(2 * hi / 3, "nearest"), snap(hi / 3, "nearest")]
    if lo < 0:
        candidates += [snap(lo / 3, "nearest"), snap(2 * lo / 3, "nearest")]
    ticks = [0.0] if lo <= 0 <= hi else []
    for c in candidates:
        if math.isfinite(c) and lo <= c <= hi and all(
            abs(k - c) / span * plot_height >= min_gap for k in ticks
        ):
            ticks.append(c)
    return sorted(ticks, reverse=True)


def _percent_string(value: float) -> str:
    """Port of `CompactNumberFormat.percentString`."""
    if not math.isfinite(value):
        return "—"
    magnitude = abs(value)
    sign = "-" if value < 0 else ""

    def scaled(v: float) -> str:
        if v >= 10:
            return "%.0f" % v
        one_decimal = _round_away(v * 10) / 10
        if one_decimal == _round_away(one_decimal):
            return "%.0f" % one_decimal
        return "%.1f" % one_decimal

    if magnitude >= 1_000_000:
        return sign + scaled(magnitude / 1_000_000) + "M%"
    if magnitude >= 1_000:
        return sign + scaled(magnitude / 1_000) + "k%"
    return f"{int(_round_away(value))}%"


def _parse_percent(text: str) -> float:
    m = re.fullmatch(r"(-?[0-9.]+)([kM]?)%", text)
    assert m, text
    return float(m.group(1)) * {"": 1.0, "k": 1_000.0, "M": 1_000_000.0}[m.group(2)]


def _money(millions: float) -> str:
    """Port of `SignalOfConfidenceFormat.money(millions:)` (amounts in millions)."""
    if not math.isfinite(millions):
        return "—"
    sign = "-" if millions < 0 else ""
    m = abs(millions)
    if m == 0:
        return "$0"
    if m < 0.05:
        return sign + "<$0.1M"
    if m < 9.95:
        return sign + "$%.1fM" % m
    if m >= 1_000_000 or _round_away(m / 1_000) >= 1_000:
        return sign + "$%.1fT" % (m / 1_000_000)
    if m >= 10_000:
        return sign + "$%.0fB" % (m / 1_000)
    if m >= 1_000 or _round_away(m) >= 1_000:
        return sign + "$%.1fB" % (m / 1_000)
    return sign + "$%.0fM" % m


def _in_currency(dollars: str, currency: Optional[str]) -> str:
    """Port of `SignalOfConfidenceFormat.inCurrency` for a valid ISO code."""
    return dollars if currency in (None, "USD") else dollars.replace("$", currency + " ")


def _parse_money(text: str) -> float:
    m = re.fullmatch(r"(-?)(?:\$|[A-Z]{3} )([0-9.]+)([MBT]?)", text)
    assert m, text
    value = float(m.group(2)) * {"": 1.0, "M": 1.0, "B": 1_000.0, "T": 1_000_000.0}[m.group(3)]
    return -value if m.group(1) else value


def _same(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


# ═════════════════════════════════════════════════════════════════════════════════════════════
# PP-IOS-1 — the axis anchors on the newest period (both margin charts)
# ═════════════════════════════════════════════════════════════════════════════════════════════

# A Profit Power row: (gross, operating, net, fcf, peer) for one period, oldest first.
Row = Tuple[Optional[float], Optional[float], Optional[float], Optional[float], Optional[float]]


def _pp_all_values(rows: Sequence[Row]) -> List[float]:
    """`allValues`: per period in `plottedTypes` order — gross, net, peer, operating, FCF."""
    out: List[float] = []
    for gross, op, net, fcf, peer in rows:
        for v in (gross, net, peer, op, fcf):
            if v is not None:
                out.append(float(v))
    return out


def _pp_anchor_limit(rows: Sequence[Row], extreme: float, factor: float) -> float:
    """Port of `newestAnchorLimit`: the newest period with a COMPANY margin, never the peer."""
    for gross, op, net, fcf, _peer in reversed(rows):
        company = [abs(float(v)) for v in (gross, op, fcf, net) if v is not None and math.isfinite(v)]
        if company:
            return factor * max(extreme, max(company))
    return math.inf


def _pp_domain(rows: Sequence[Row], anchored: bool = True) -> Tuple[float, float]:
    """Port of `marginDomain` over `axisValues` (thresholds read from the Swift)."""
    view = _pp_view()
    extreme = _swift_number(view, "private static let extremeMarginPct: Double")
    factor = _swift_number(view, "private static let newestAnchorFactor: Double")
    finite = [v for v in _pp_all_values(rows) if math.isfinite(v)]
    lo, hi = _robust(finite, True, 0.0, (0.0, 50.0))
    limit = _pp_anchor_limit(rows, extreme, factor) if anchored else math.inf
    kept = [v for v in finite if abs(v) <= extreme or lo <= v <= hi]
    kept = [v for v in kept if abs(v) <= limit]
    rounded = [math.ceil(v / 10) * 10 for v in kept] + [math.floor(v / 10) * 10 for v in kept]
    return _make(rounded, True, 0.0, (0.0, 50.0))


def _prof_domain(company: Sequence[Optional[float]], sector: Sequence[Optional[float]],
                 anchored: bool = True) -> Tuple[float, float]:
    """Port of the drill-down's `yDomain` over `axisValues` (thresholds read from the Swift)."""
    view = _prof_view()
    extreme = _swift_number(view, "private static let extremeValuePct: Double")
    factor = _swift_number(view, "private static let newestAnchorFactor: Double")
    values = [float(v) for v in list(company) + list(sector) if v is not None and math.isfinite(v)]
    lo, hi = _robust(values, True, 0.0, (0.0, 1.0))
    newest = next((v for v in reversed(company) if v is not None and math.isfinite(v)), None)
    limit = factor * max(extreme, abs(newest)) if (anchored and newest is not None) else math.inf
    kept = [v for v in values if (abs(v) <= extreme or lo <= v <= hi) and abs(v) <= limit]
    d_lo = min(min(kept, default=0.0), 0.0)
    d_hi = max(max(kept, default=1.0), 0.0)
    if d_hi > 0:
        d_hi *= 1.12
    if d_lo < 0:
        d_lo *= 1.12
    if d_lo == d_hi:
        d_hi = d_lo + 1
    return (d_lo, d_hi)


def _depth(v: float, domain: Tuple[float, float]) -> float:
    """How far down the plot `v` is drawn: 0 at the top edge, 1 at the bottom edge."""
    return (domain[1] - v) / (domain[1] - domain[0])


# JOBY, FY2023-25 (gross, operating, net, FCF, peer): ~$1M of revenue in 2023 and ~$0.1M in
# 2024, then the first year with real revenue.
_JOBY_ANNUAL: List[Row] = [
    (None, -48_900.0, -49_720.0, -33_285.0, 6.0),
    (None, -439_000.0, -447_000.0, -351_000.0, 6.1),
    (-27.8, -1_331.0, -1_850.0, -1_044.0, 5.9),
]

# JOBY-shaped quarters: ten tiny-revenue quarters (30 of the 50 company margins), then five
# quarters with real revenue.
_JOBY_TINY_QUARTERS: List[Row] = [
    (None, -60_000.0, -61_000.0, -45_000.0, 6.0),
    (None, -85_000.0, -90_000.0, -70_000.0, 6.0),
    (None, -120_000.0, -118_000.0, -95_000.0, 6.1),
    (None, -150_000.0, -149_000.0, -110_000.0, 6.1),
    (None, -42_000.0, -44_000.0, -30_000.0, 6.0),
    (None, -39_000.0, -41_000.0, -28_000.0, 6.2),
    (None, -55_000.0, -57_000.0, -40_000.0, 6.2),
    (None, -71_000.0, -73_000.0, -52_000.0, 6.1),
    (None, -33_000.0, -35_000.0, -26_000.0, 6.0),
    (None, -48_000.0, -50_000.0, -36_000.0, 6.0),
]
_JOBY_REAL_QUARTERS: List[Row] = [
    (-35.0, -1_450.0, -1_980.0, -1_120.0, 5.9),
    (-30.0, -1_380.0, -1_900.0, -1_060.0, 5.9),
    (-28.0, -1_310.0, -1_850.0, -1_010.0, 5.8),
    (-26.0, -1_260.0, -1_790.0, -980.0, 5.8),
    (-24.0, -1_200.0, -1_700.0, -940.0, 5.8),
]


def _company_values(rows: Sequence[Row]) -> List[float]:
    return [float(v) for row in rows for v in row[:4] if v is not None]


def test_profit_power_axis_anchors_on_the_newest_period():
    view = _pp_view()
    assert _swift_number(view, "private static let newestAnchorFactor: Double") == 10
    axis = _block(view, "private var axisValues: [Double]")
    # The pooled fence stays (an outlier IN the newest period is still pinned) ...
    assert "ChartDomain.robust(" in axis and "allValues" in axis
    assert "abs($0) <= Self.extremeMarginPct || fence.contains($0)" in axis
    # ... and an extreme value must ALSO sit within reach of the newest period's scale.
    assert "let limit: Double = newestAnchorLimit" in axis
    assert ".filter { abs($0) <= limit }" in axis, "PP-IOS-1: the newest-period anchor is gone"

    limit = _block(view, "private var newestAnchorLimit: Double")
    assert "for point in dataPoints.reversed()" in limit, "the NEWEST period anchors the axis"
    assert ("[point.grossMargin, point.operatingMargin, point.fcfMargin, point.netMargin]"
            in _norm(limit))
    assert "sectorAverage" not in limit, "the peer line never anchors the company axis"
    assert ".filter { $0.isFinite }" in limit
    assert "return Self.newestAnchorFactor * Swift.max(Self.extremeMarginPct, reach)" in limit
    assert "return .infinity" in limit, "no company margin → no anchor"


def test_drill_down_axis_anchors_on_the_newest_value():
    view = _prof_view()
    assert _swift_number(view, "private static let newestAnchorFactor: Double") == 10
    axis = _block(view, "private var axisValues: [Double]")
    assert "abs($0) <= Self.extremeValuePct || fence.contains($0)" in axis
    assert "let limit: Double = newestAnchorLimit" in axis
    assert ".filter { abs($0) <= limit }" in axis, "PP-IOS-1: the drill-down lost its anchor"

    limit = _block(view, "private var newestAnchorLimit: Double")
    assert "points.last(where: { $0.company?.isFinite == true })?.company" in limit
    assert "sector" not in limit, "the benchmark line never anchors the axis"
    assert "return .infinity" in limit
    assert "return Self.newestAnchorFactor * Swift.max(Self.extremeValuePct, abs(newest))" in limit


def test_joby_annual_newest_year_fills_the_plot():
    # The defect: the pooled fence admitted 2023's −49,720% and set a −50k% axis.
    assert _pp_domain(_JOBY_ANNUAL, anchored=False) == (-49_720, 10)

    domain = _pp_domain(_JOBY_ANNUAL)
    assert domain == (-1_850, 10), domain
    old_years = _company_values(_JOBY_ANNUAL[:2])
    assert len(old_years) == 6 and all(_off_scale(v, domain) for v in old_years), \
        "every 2023/2024 margin is drawn pinned with its true value"
    newest = _company_values(_JOBY_ANNUAL[2:])
    assert len(newest) == 4 and not any(_off_scale(v, domain) for v in newest)
    assert not any(_off_scale(row[4], domain) for row in _JOBY_ANNUAL), "peer stays on scale"
    assert _depth(min(newest), domain) >= 0.75, "2025 is no longer a strip at 0%"


def test_joby_like_quarters_pin_every_tiny_revenue_quarter():
    rows = _JOBY_TINY_QUARTERS + _JOBY_REAL_QUARTERS
    real = _company_values(_JOBY_REAL_QUARTERS)
    # The defect: tiny quarters are over a quarter of the values, so the fence's q1 is one.
    unanchored = _pp_domain(rows, anchored=False)
    assert _depth(min(real), unanchored) < 0.05, unanchored

    domain = _pp_domain(rows)
    tiny = _company_values(_JOBY_TINY_QUARTERS)
    assert all(_off_scale(v, domain) for v in tiny), domain
    assert not any(_off_scale(v, domain) for v in real), domain
    assert _depth(min(real), domain) >= 0.75


@pytest.mark.parametrize("metric,company", [
    ("operating", [-48_900.0, -439_000.0, -1_331.0]),
    ("net", [-49_720.0, -447_000.0, -1_850.0]),
    ("fcf", [-33_285.0, -351_000.0, -1_044.0]),
])
def test_drill_down_newest_year_sits_deep_in_the_plot(metric, company):
    sector = [8.0, 8.5, 9.0]
    assert _depth(company[-1], _prof_domain(company, sector, anchored=False)) < 0.05, metric
    domain = _prof_domain(company, sector)
    assert _depth(company[-1], domain) >= 0.80, (metric, domain)
    assert [v for v in company if _off_scale(v, domain)] == company[:2], metric


def _rows(gross, op, net, fcf, peer) -> List[Row]:
    return [tuple(None if s[i] is None else float(s[i]) for s in (gross, op, net, fcf, peer))
            for i in range(len(gross))]


def _biotech_rows(outlier_quarter: Optional[int]) -> List[Row]:
    rows: List[Row] = []
    for i in range(20):
        wobble = (i % 5) - 2
        rows.append((60.0 + wobble, 12.0 + wobble, 20.0 + 2 * wobble, 10.0, 15.0 - wobble))
    if outlier_quarter is not None:
        g, op, _net, fcf, peer = rows[outlier_quarter]
        rows[outlier_quarter] = (g, op, -40_000.0, fcf, peer)
    return rows


# The round-2 fixtures (test_profit_power_round2_ios.py), as per-period rows.
_ORDINARY = [
    ("WMT", _rows(
        [24.1, 24.3, 24.7, 24.8, 24.6, 24.4, 23.5, 23.7, 24.1, 24.9],
        [4.5, 4.1, 3.3, 3.7, 3.4, 4.3, 3.8, 3.3, 4.2, 4.3],
        [2.8, 2.6, 2.0, 1.4, 2.8, 2.4, 2.3, 1.9, 2.4, 2.9],
        [4.6, 4.6, 2.6, 3.1, 4.6, 4.1, 2.0, 3.0, 3.5, 4.0],
        [2.5] * 10), (0, 30), []),
    ("AMZN", _rows(
        [33.0, 35.1, 37.1, 40.2, 40.2, 39.6, 42.0, 43.8, 47.0, 49.5],
        [3.1, 2.3, 2.3, 5.3, 5.2, 5.9, 5.3, -0.5, 6.4, 10.7],
        [0.6, 1.7, 1.7, 4.3, 4.1, 6.3, 7.1, -0.5, 5.3, 9.3],
        [7.0, 7.0, 4.6, 8.2, 7.7, 8.4, -2.1, -2.7, 6.9, 5.0],
        [3.0] * 10), (-10, 50), []),
    ("RIVN", _rows(
        [-846, -207, -46, -24, 2],
        [-8_540, -405, -181, -96, -60],
        [-9_000, -393, -177, -55, -40],
        [-8_524, -407, -188, -96, -60],
        [8, 9, 7, 8, 8]), (-850, 10), [-9_000.0, -8_540.0, -8_524.0]),
    ("above-scale", _rows(
        [62, 64, 66, 65, 67], [18, 20, 1_900, 21, 22], [14, 15, 2_400, 16, 17],
        [12, 13, -40, 15, 16], [11.0] * 5), None, [1_900.0, 2_400.0]),
    ("loss-maker below -100% for good", _rows(
        [40] * 10, [-150, -140, -160, -155, -145, -150, -158, -149, -152, -151],
        [-170, -160, -180, -175, -165, -170, -178, -169, -172, -171], [12] * 10, [8] * 10),
        None, []),
    ("biotech, old tiny quarter", _biotech_rows(0), (0, 70), [-40_000.0]),
    ("biotech, NEWEST quarter tiny", _biotech_rows(19), (0, 70), [-40_000.0]),
]


@pytest.mark.parametrize("name,rows,axis,pinned", _ORDINARY, ids=[c[0] for c in _ORDINARY])
def test_existing_histories_keep_their_axis(name, rows, axis, pinned):
    domain = _pp_domain(rows)
    assert domain == _pp_domain(rows, anchored=False), f"{name}: the anchor moved the axis"
    if axis is not None:
        assert domain == axis, (name, domain)
    values = _pp_all_values(rows)
    assert sorted(v for v in values if _off_scale(v, domain)) == sorted(pinned), name


@pytest.mark.parametrize("company,sector", [
    ([80.6, 79.1, 72.8, 71.4, 70.5, 65.2], [68.9, 68.1, 69.7, 71.3, 71.4, 74.1]),
    ([75.0, 76.0, 77.0, 75.0, 76.0, 77.0], [10.0, 11.0, 12.0, 10.0, 11.0, 12.0]),
    ([-150.0, -140.0, -160.0, -155.0, -145.0], [5.0, 6.0, 5.5, 6.0, 5.0]),
    ([73.0, 82.0, 88.0, 147.0, 175.0, 157.0, 164.0], [14.0, 15.0, 16.0, 15.0, 14.0, 15.0, 16.0]),
    ([18.0, 21.0, 5_000.0, 24.0, 19.0, 22.0], [14.0, 15.0, 15.5, 16.0, 15.0, 14.5]),
    ([None, None, None], [14.0, 15.0, 16.0]),
])
def test_drill_down_existing_fixtures_keep_their_axis(company, sector):
    assert _prof_domain(company, sector) == pytest.approx(
        _prof_domain(company, sector, anchored=False))


def test_no_company_margin_means_no_anchor():
    rows: List[Row] = [(None, None, None, None, 6.0), (None, None, None, None, 7.0)]
    assert _pp_anchor_limit(rows, 100, 10) == math.inf
    # A newest period with only the peer cell falls back to the newest one with a margin.
    rows = [(10.0, 5.0, 3.0, 2.0, 4.0), (None, None, None, None, 6.0)]
    assert _pp_anchor_limit(rows, 100, 10) == 1_000


# ═════════════════════════════════════════════════════════════════════════════════════════════
# PP-IOS-2 — Profit Power's gridlines and labels sit on the numbers they print
# ═════════════════════════════════════════════════════════════════════════════════════════════


def _label_step(magnitude: float) -> float:
    """Port of `ProfitPowerChartView.labelStep`."""
    if magnitude < 1_000:
        return 1.0
    unit = 1_000_000.0 if magnitude >= 1_000_000 else 1_000.0
    return unit if magnitude / unit >= 10 else unit / 10


def _pp_layout() -> Tuple[float, float, float]:
    view = _pp_view()
    return (_swift_number(view, "private let chartHeight: CGFloat"),
            _swift_number(view, "private let minLabelGap: CGFloat"),
            _swift_number(view, "private let labelHalfHeight: CGFloat"))


def _pp_grid(domain: Tuple[float, float]) -> List[float]:
    """Port of the snapped `gridValues`."""
    printed = [_snap_label(v, "nearest", _label_step) for v in _fifths(domain)]
    return _distinct(printed, domain)


def _with_zero_label(ticks: List[float], domain: Tuple[float, float]) -> List[float]:
    lo, hi = domain
    if not (lo < 0 < hi):
        return ticks
    height, gap, half = _pp_layout()

    def center(v: float) -> float:
        y = height * (1 - min(max((v - lo) / (hi - lo), 0.0), 1.0))
        return min(max(y, half), height - half)

    zero_y = center(0.0)
    return [t for t in ticks if abs(center(t) - zero_y) >= gap] + [0.0]


def _pp_labels(domain: Tuple[float, float]) -> List[float]:
    """Port of the snapped `yAxisLabelValues`."""
    floor_label = _snap_label(domain[0], "toward_zero", _label_step)
    ceiling_label = _snap_label(domain[1], "toward_zero", _label_step)
    return _with_zero_label(_distinct([floor_label] + _pp_grid(domain) + [ceiling_label], domain),
                            domain)


def _old_pp_labels(domain: Tuple[float, float]) -> List[float]:
    """The pre-fix labels: both bounds and the raw fifths."""
    return _with_zero_label([domain[0]] + _fifths(domain) + [domain[1]], domain)


def test_chart_domain_label_helpers():
    domain = _chart_domain()
    snap = _block(domain, "static func snappedLabelValue(")
    assert "guard value.isFinite else { return value }" in snap
    assert "let size: Double = step(abs(value))" in snap
    assert "guard size.isFinite, size > 0 else { return value }" in snap
    assert "let scaled: Double = value / size * (1 + 1e-12)" in snap, "the 0.3 / 0.1 nudge"
    assert "let snapped: Double = scaled.rounded(rule) * size" in snap
    assert "return snapped == 0 ? 0 : snapped" in snap, "never a -0 identity"

    distinct = _block(domain, "static func distinctTicks(_ values: [Double], in domain: ClosedRange<Double>) -> [Double]")
    assert "guard value.isFinite, domain.contains(value), !kept.contains(value) else { continue }" \
        in distinct
    assert "kept.append(value == 0 ? 0 : value)" in distinct


def test_profit_power_ticks_snap_to_their_printed_values():
    view = _pp_view()
    grid = _block(view, "private var gridValues: [Double]")
    assert "let fifths: [Double] = ChartDomain.gridValues(in: marginDomain, count: 4)" in grid
    assert ("ChartDomain.snappedLabelValue(value, .toNearestOrAwayFromZero, step: Self.labelStep)"
            in grid), "PP-IOS-2: the interior lines are raw fifths again"
    assert "return ChartDomain.distinctTicks(printed, in: marginDomain)" in grid

    # `nonisolated`: the snap takes `labelStep` as a plain function value; a main-actor static
    # there is a build warning (the app builds with 0 warnings), 2026-12-22.
    step = _block(view, "private nonisolated static func labelStep(_ magnitude: Double) -> Double")
    assert _norm(step) == (
        "guard magnitude >= 1_000 else { return 1 } "
        "let unit: Double = magnitude >= 1_000_000 ? 1_000_000 : 1_000 "
        "return magnitude / unit >= 10 ? unit : unit / 10"
    ), step

    labels = _block(view, "private var yAxisLabelValues: [Double]")
    assert ("let floorLabel: Double = ChartDomain.snappedLabelValue(minMargin, .towardZero, "
            "step: Self.labelStep)") in labels
    assert ("let ceilingLabel: Double = ChartDomain.snappedLabelValue(maxMargin, .towardZero, "
            "step: Self.labelStep)") in labels
    assert ("let ticks = ChartDomain.distinctTicks([floorLabel] + gridValues + [ceilingLabel], "
            "in: marginDomain)") in labels
    assert "[minMargin] + gridValues + [maxMargin]" not in labels, "raw bounds label again"
    # The zero rule's label and its collision gap stay.
    assert "minLabelGap" in labels and "+ [0]" in labels


def test_label_step_follows_percent_string_tiers():
    """`labelStep` is the precision `percentString` prints at; its tiers must move together."""
    fmt = _block(_code(_FORMAT), "static func percentString(_ value: Double) -> String")
    assert "if magnitude >= 1_000_000 {" in fmt and "if magnitude >= 1_000 {" in fmt
    assert 'return "\\(Int(value.rounded()))%"' in fmt
    scaled = _block(_code(_FORMAT), "private static func scaled(_ v: Double) -> String")
    assert "if v >= 10 {" in scaled
    # A value snapped onto its step prints exactly — across every tier boundary.
    magnitude = 0.3
    while magnitude < 5e7:
        for sign in (1.0, -1.0):
            tick = _snap_label(sign * magnitude, "nearest", _label_step)
            assert _same(_parse_percent(_percent_string(tick)), tick), (magnitude, tick)
        magnitude *= 1.0137


@pytest.mark.parametrize("domain,expected", [
    ((-49_720.0, 10.0), ["-49k%", "-40k%", "-30k%", "-20k%", "-9.9k%", "0%"]),
    ((-1_850.0, 10.0), ["-1.8k%", "-1.5k%", "-1.1k%", "-734%", "-362%", "0%"]),
    ((-1_300.0, 10.0), ["-1.3k%", "-1k%", "-776%", "-514%", "-252%", "0%"]),
    ((-12_345_670.0, 10.0), None),
    ((0.0, 4_560.0), None),
])
def test_wide_axis_labels_name_their_own_lines(domain, expected):
    labels = _pp_labels(domain)
    texts = [_percent_string(v) for v in labels]
    assert len(set(texts)) == len(texts), f"a label repeats: {texts}"
    for value, text in zip(labels, texts):
        assert _same(_parse_percent(text), value), f"{text!r} is not the line at {value}"
        assert domain[0] <= _parse_percent(text) <= domain[1], f"{text!r} is beyond the plot"
    # Every label is a gridline, the zero rule, or a plot end snapped toward zero.
    grid = set(_pp_grid(domain))
    ends = (_snap_label(domain[0], "toward_zero", _label_step),
            _snap_label(domain[1], "toward_zero", _label_step))
    assert all(v in grid or v == 0 or v in ends for v in labels), labels
    if expected is not None:
        assert sorted(texts, key=_parse_percent) == sorted(expected, key=_parse_percent), texts


@pytest.mark.parametrize("domain", [
    (-10.0, 80.0), (0.0, 30.0), (-850.0, 10.0), (-10.0, 50.0), (0.0, 70.0), (0.0, 20.0),
    (-40.0, 60.0), (-990.0, 10.0),
])
def test_ordinary_axes_keep_exactly_todays_lines_and_labels(domain):
    assert _pp_grid(domain) == _fifths(domain), domain
    assert _pp_labels(domain) == _old_pp_labels(domain), domain


def test_all_zero_axis_prints_each_label_once():
    domain = _make([0.0, 0.0], True, 0.0, (0.0, 50.0))
    assert domain == (-0.25, 1.0)
    texts = [_percent_string(v) for v in _pp_labels(domain)]
    assert len(set(texts)) == len(texts), texts
    old = [_percent_string(v) for v in _old_pp_labels(domain)]
    assert len(set(old)) < len(old), "the fixture exercises the old repeated labels"


# ═════════════════════════════════════════════════════════════════════════════════════════════
# PP-IOS-3 — the legend lists only the lines the chart draws
# ═════════════════════════════════════════════════════════════════════════════════════════════

_COMPANY_FLAGS = (
    ("showsGross", "grossMargin"),
    ("showsOperating", "operatingMargin"),
    ("showsFCF", "fcfMargin"),
    ("showsNet", "netMargin"),
)


def test_legend_entries_are_each_gated_by_their_line():
    legend = _legend_view()
    for flag, case in _COMPANY_FLAGS:
        assert re.search(rf"\bvar {flag}: Bool = true\b", legend), f"{flag} lost its default"
        assert re.search(
            rf"if {flag} \{{\s*ProfitPowerLegendItem\(marginType: \.{case}\)\s*\}}", legend
        ), f"PP-IOS-3: the {case} entry is drawn without its line"
        assert legend.count(f"ProfitPowerLegendItem(marginType: .{case})") == 1, case
    assert "if showsGross || showsOperating || showsFCF {" in legend, "an empty row leaves a gap"
    assert "if showsNet || showsPeerLine {" in legend
    assert re.search(r"if showsPeerLine \{\s*ProfitPowerLegendItem\(\s*marginType: \.sectorAverage",
                     legend)


def test_card_feeds_the_legend_what_the_chart_draws():
    card = _pp_card()
    draws = _block(card, "private func drawsCompanyLine(_ type: ProfitMarginType) -> Bool")
    assert _norm(draws) == "currentDataPoints.contains { $0.margin(for: type)?.isFinite == true }"

    body = _block(card, "var body: some View")
    assert body.count("ProfitPowerLegendView(") == 1
    gate = re.search(r"if hasCompanyMargins\(displayedPeriod\) \{\s*ProfitPowerLegendView\(", body)
    assert gate, "PP-IOS-3: the legend is drawn under the chart's empty state again"
    legend_call = body[gate.start():]
    legend_call = legend_call[:legend_call.index(".frame(maxWidth: .infinity)")]
    for flag, case in _COMPANY_FLAGS:
        assert f"{flag}: drawsCompanyLine(.{case})" in legend_call, flag
    assert "showsPeerLine: currentDataPoints.contains { $0.sectorAverageNetMargin != nil }" \
        in legend_call

    has_margins = _block(card, "private func hasCompanyMargins(_ period: ProfitPowerPeriodType) -> Bool")
    assert "[p.grossMargin, p.operatingMargin, p.fcfMargin, p.netMargin]" in _norm(has_margins)
    assert "$0?.isFinite == true" in has_margins


def _legend_port(rows: Sequence[Row]) -> Optional[dict]:
    """What the card's legend lists for `rows`; None = no legend (the chart's empty state)."""
    def finite(v):
        return v is not None and math.isfinite(v)

    if not any(finite(v) for row in rows for v in row[:4]):
        return None
    return {
        "gross": any(finite(r[0]) for r in rows),
        "operating": any(finite(r[1]) for r in rows),
        "net": any(finite(r[2]) for r in rows),
        "fcf": any(finite(r[3]) for r in rows),
        "peer": any(r[4] is not None for r in rows),
    }


@pytest.mark.parametrize("rows,expected", [
    # A bank (profit_power v10 nulls gross + FCF at every point): no Gross or FCF entry.
    ([(None, 38.0, 30.0, None, 25.0), (None, 40.0, 31.0, None, 26.0)],
     {"gross": False, "operating": True, "net": True, "fcf": False, "peer": True}),
    # An empty series and an all-gap pre-revenue history: no legend at all.
    ([], None),
    ([(None, None, None, None, 6.0), (None, None, None, None, 6.1)], None),
    ([(float("nan"), None, None, None, None)], None),
    # An ordinary company: all four, and the peer entry.
    ([(45.0, 20.0, 15.0, 12.0, 9.0)],
     {"gross": True, "operating": True, "net": True, "fcf": True, "peer": True}),
])
def test_legend_presence_port(rows, expected):
    assert _legend_port(rows) == expected


# ═════════════════════════════════════════════════════════════════════════════════════════════
# SOC-IOS-1 — Capital amounts carry the reporting currency, never converted
# ═════════════════════════════════════════════════════════════════════════════════════════════


def test_capital_amounts_carry_the_reporting_currency():
    chart = _soc_view()
    assert re.search(r"\bvar reportingCurrency: String\? = nil\n", chart)
    fmt = _block(chart, "private func formatLargeNumber(_ number: Double) -> String")
    # 2026-12-22: `mixed:` — amounts in two currencies print no symbol.
    assert _norm(fmt) == ("SignalOfConfidenceFormat.money(millions: number, currency: reportingCurrency,"
                          " mixed: currencyMixed)")
    assert '"$' not in chart, "a hard-coded dollar label is back in the chart"
    assert _norm(_block(chart, "private func formatLeftAxisValue(_ value: Double) -> String")) \
        .endswith("case .capital: return formatLargeNumber(value) }")


def test_dividend_cards_print_no_hard_coded_dollar():
    card = _code(_DIVIDEND_CARD)
    assert '"$' not in card, "per-share figures come from the labelled `formattedPerShare`"
    assert "formattedPerShare" in _block(card, "struct DividendInfoCard: View {")


# ═════════════════════════════════════════════════════════════════════════════════════════════
# SOC-IOS-2 — the note and the blank baseline follow the shared per-view rule
# ═════════════════════════════════════════════════════════════════════════════════════════════


def test_note_and_baseline_follow_the_per_view_rule():
    chart = _soc_view()
    gate = _block(chart, "private var showsNothingReturned: Bool")
    assert _norm(gate) == "SignalOfConfidenceScale.showsNothingReturned(dataPoints, viewType: viewType)"
    assert "returnedNothing" not in chart, "one gate for the note and the baseline, not two"
    note = _block(chart, "private var noCapitalReturnNote: some View")
    assert note.strip().startswith("if showsNothingReturned {"), "SOC-IOS-2: the note's gate"
    grid = _block(chart, "private var gridValues: [Double]")
    assert grid.strip().startswith(
        "guard hasCapitalReturn else { return showsNothingReturned ? [] : [0] }"
    ), "SOC-IOS-2: the baseline is blanked by the per-view rule"
    assert "static func showsNothingReturned(" in _code(_SOC_MODELS)


class _Q:
    """One quarter: yields (%), amounts (millions), reported flag, market cap."""

    def __init__(self, div_yield=0.0, bb_yield=0.0, div=0.0, bb=0.0, reported=True, cap=None):
        self.div_yield, self.bb_yield = div_yield, bb_yield
        self.div, self.bb = div, bb
        self.reported, self.cap = reported, cap


def _returned_nothing(points: Sequence[_Q]) -> bool:
    return bool(points) and all(p.reported and not (p.div + p.bb > 0) for p in points)


def _shows_nothing_returned(points: Sequence[_Q], view: str) -> bool:
    """Port of `SignalOfConfidenceScale.showsNothingReturned`."""
    if not _returned_nothing(points):
        return False
    return view == "capital" or not any(p.div_yield + p.bb_yield > 0 for p in points)


# INTC-shaped: the last dividend settled just before the window — every quarter's cash is $0,
# but the first three trailing-12-month yields still hold the last payments.
_STOPPED_BEFORE_WINDOW = [_Q(div_yield=y) for y in (1.5, 1.0, 0.5, 0, 0, 0, 0, 0)]
# Review 2026-10-07: real cash, 0.00% yields (rounded or unpriced).
_CASH_WITH_ZERO_YIELDS = [_Q(bb=2.6), _Q(), _Q(), _Q()]


@pytest.mark.parametrize("points,view,expected", [
    (_STOPPED_BEFORE_WINDOW, "yield", False),
    (_STOPPED_BEFORE_WINDOW, "capital", True),
    (_CASH_WITH_ZERO_YIELDS, "yield", False),
    (_CASH_WITH_ZERO_YIELDS, "capital", False),
    ([_Q(), _Q()], "yield", True),
    ([_Q(), _Q(reported=False)], "capital", False),
    ([], "capital", False),
])
def test_port_nothing_returned_per_view(points, view, expected):
    assert _shows_nothing_returned(points, view) is expected


# ═════════════════════════════════════════════════════════════════════════════════════════════
# SOC-IOS-4 — one snapped tick list for the gridlines and the left-axis labels
# ═════════════════════════════════════════════════════════════════════════════════════════════


def _soc_height() -> float:
    return _swift_number(_soc_view(), "private let chartHeight: CGFloat")


def _soc_yield_step() -> float:
    grid = _block(_soc_view(), "private var gridValues: [Double]")
    m = re.search(r"yieldView \? ([0-9.]+) : Self\.capitalLabelStep\(magnitude\)", grid)
    assert m, "the Yield view's step is not readable"
    return float(m.group(1))


def _soc_capital_step() -> Callable[[float], float]:
    """`capitalLabelStep`, read from the Swift (thresholds and steps)."""
    body = _block(_soc_view(), "private static func capitalLabelStep(_ magnitude: Double) -> Double")
    tiers = [(float(a.replace("_", "")), float(b.replace("_", "")))
             for a, b in re.findall(r"if magnitude >= ([0-9_.]+) \{ return ([0-9_.]+) \}", body)]
    last = re.search(r"\breturn ([0-9_.]+)$", body.strip())
    assert len(tiers) == 4 and last, body
    smallest = float(last.group(1).replace("_", ""))

    def step(magnitude: float) -> float:
        for threshold, size in tiers:
            if magnitude >= threshold:
                return size
        return smallest

    return step


def _soc_floor(points: Sequence[_Q], view: str) -> float:
    if view == "yield":
        return 1.0
    caps = sorted(p.cap for p in points if p.cap is not None and math.isfinite(p.cap) and p.cap > 0)
    if not caps:
        return 0.0
    mid = len(caps) // 2
    median = caps[mid] if len(caps) % 2 else (caps[mid - 1] + caps[mid]) / 2
    return median * (1.0 / 100) / 4


def _soc_domain(points: Sequence[_Q], view: str) -> Tuple[float, float]:
    """Port of `barDomain`."""
    totals = [p.div_yield + p.bb_yield if view == "yield" else p.div + p.bb for p in points]
    _lo, hi = _make(totals, True, 0.15, (0.0, 1.0))
    return (0.0, max(max(hi, _MIN_SPAN), _soc_floor(points, view)))


def _soc_grid(points: Sequence[_Q], view: str) -> List[float]:
    """Port of the chart's `gridValues` (the gridlines AND the left-axis labels)."""
    totals = [p.div_yield + p.bb_yield if view == "yield" else p.div + p.bb for p in points]
    if not any(t > 0 for t in totals):
        return [] if _shows_nothing_returned(points, view) else [0.0]
    yield_step = _soc_yield_step()
    step = (lambda _m: yield_step) if view == "yield" else _soc_capital_step()
    return _snapped_ticks(_soc_domain(points, view), _soc_height(), step)


def _soc_label(value: float, view: str, currency: Optional[str] = None) -> str:
    """Port of `formatLeftAxisValue`."""
    if view == "yield":
        return "0%" if value == 0 else "%.1f%%" % value
    return _in_currency(_money(value), currency)


def _parse_soc_label(text: str, view: str) -> float:
    if view == "yield":
        return float(text[:-1])
    return _parse_money(text)


def _label_center(value: float, domain: Tuple[float, float], height: float,
                  text_height: float = 14.0) -> float:
    """Port of `ChartTickLabels.centerY`."""
    raw = (domain[1] - value) / (domain[1] - domain[0]) * height
    half = text_height / 2
    return min(max(raw, half), height - half)


def test_left_axis_is_the_gridline_list():
    chart = _soc_view()
    axis = _block(chart, "private var leftYAxisLabels: some View")
    assert _norm(axis) == (
        "ChartTickLabels(ticks: gridValues, domain: barDomain, height: chartHeight, "
        "label: formatLeftAxisValue) .padding(.trailing, AppSpacing.xs)"
    ), "SOC-IOS-4: the left axis is hand-spread again"
    assert "maxBarValue * 0." not in chart, "the 0.9 / 0.6 / 0.3 × top labels are back"

    grid = _block(chart, "private var gridValues: [Double]")
    assert "let yieldView: Bool = viewType == .yield" in grid
    assert ("return ChartDomain.snappedTicks(in: barDomain, plotHeight: Double(chartHeight)) "
            "{ magnitude in") in _norm(grid)
    assert "ChartDomain.gridValues(" not in grid, "gridlines at ¼ ½ ¾ again"

    content = _block(chart, "private var chartContent: some View")
    assert re.search(r'ForEach\(gridValues, id: \\\.self\) \{ value in\s*RuleMark\(y: \.value\("Grid", value\)\)',
                     content), "the gridlines draw from the same list"

    left = _block(chart, "private func formatLeftAxisValue(_ value: Double) -> String")
    assert 'return value == 0 ? "0%" : String(format: "%.1f%%", value)' in left
    assert _soc_yield_step() == 0.1, "the Yield view prints one decimal, so it snaps to 0.1"

    body = _block(chart, "private var chartBody: some View")
    column = body[:body.index("GeometryReader")]
    assert ".fixedSize(horizontal: true, vertical: false)" in column, "a label must never be cut"
    assert ".frame(minWidth: yAxisWidth, alignment: .trailing)" in column
    assert ".frame(width: yAxisWidth)" not in column, "\"TWD 130B\" does not fit 30pt"


def test_capital_step_follows_money_tiers():
    """`capitalLabelStep` is the precision `money(millions:)` prints at; its tiers must move
    together, and a value snapped onto its step prints exactly."""
    money = _block(_code(_SOC_MODELS), "static func money(millions: Double) -> String")
    for tier in ("if m < 9.95 {", "if m >= 1_000_000 || (m / 1_000).rounded() >= 1_000 {",
                 "if m >= 10_000 {", "if m >= 1_000 || m.rounded() >= 1_000 {"):
        assert tier in money, f"money()'s tier {tier!r} moved — update capitalLabelStep with it"
    step = _soc_capital_step()
    magnitude = 0.1
    while magnitude < 5e6:
        tick = _snap_label(magnitude, "nearest", step)
        assert _same(_parse_money(_money(tick)), tick), (magnitude, tick, _money(tick))
        magnitude *= 1.0113


def test_yield_axis_for_a_2_3_percent_top():
    points = [_Q(div_yield=2.0)] + [_Q(div_yield=1.2, bb_yield=0.3)] * 3
    domain = _soc_domain(points, "yield")
    assert domain[1] == pytest.approx(2.3)
    ticks = _soc_grid(points, "yield")
    assert ticks == pytest.approx([2.3, 1.5, 0.8, 0.0])
    assert [_soc_label(t, "yield") for t in ticks] == ["2.3%", "1.5%", "0.8%", "0%"]
    height = _soc_height()
    for t in ticks:
        if 0 < t < domain[1]:
            assert abs(_label_center(t, domain, height) - (1 - t / domain[1]) * height) <= 0.5


def test_capital_axis_for_a_12_3b_top():
    points = [_Q(div=4_000.0, bb=12_300.0 / 1.15 - 4_000.0, cap=1_000_000.0)] + \
        [_Q(div=3_000.0, bb=2_000.0, cap=1_000_000.0)] * 3
    domain = _soc_domain(points, "capital")
    assert domain[1] == pytest.approx(12_300.0)
    ticks = _soc_grid(points, "capital")
    assert ticks == pytest.approx([12_000.0, 8_200.0, 4_100.0, 0.0])
    assert [_soc_label(t, "capital") for t in ticks] == ["$12B", "$8.2B", "$4.1B", "$0"]
    assert [_soc_label(t, "capital", "TWD") for t in ticks] == \
        ["TWD 12B", "TWD 8.2B", "TWD 4.1B", "TWD 0"]
    height = _soc_height()
    for t in ticks:
        if 0 < t < domain[1]:
            assert abs(_label_center(t, domain, height) - (1 - t / domain[1]) * height) <= 0.5


@pytest.mark.parametrize("points,view,expected", [
    # Nothing returned at all: no tick and no baseline (the note says why).
    ([_Q(), _Q(), _Q()], "capital", []),
    ([_Q(), _Q(), _Q()], "yield", []),
    # An unreported quarter withholds the "nothing" verdict: the baseline stays.
    ([_Q(), _Q(reported=False)], "capital", [0.0]),
    # Real cash, 0.00% yields: the Yield view keeps its "0%" baseline and no invented ticks.
    (_CASH_WITH_ZERO_YIELDS, "yield", [0.0]),
])
def test_blank_axis_cases(points, view, expected):
    assert _soc_grid(points, view) == expected


def test_stopped_payer_keeps_its_yield_ticks_and_baseline():
    ticks = _soc_grid(_STOPPED_BEFORE_WINDOW, "yield")
    assert ticks and ticks[-1] == 0.0, ticks
    assert "0%" in [_soc_label(t, "yield") for t in ticks]
    assert _soc_grid(_STOPPED_BEFORE_WINDOW, "capital") == []


@pytest.mark.parametrize("view", ["yield", "capital"])
def test_every_left_axis_label_names_its_own_gridline(view):
    tops = [0.4, 1.0, 1.7, 2.3, 4.9, 9.6, 13.0, 31.0] if view == "yield" else \
        [0.8, 2.6, 9.9, 47.0, 113.0, 999.0, 1_478.0, 9_960.0, 12_300.0, 129_650.0, 998_000.0,
         1_400_000.0]
    for top in tops:
        points = [_Q(div_yield=top) if view == "yield" else _Q(div=top), _Q()]
        ticks = _soc_grid(points, view)
        texts = [_soc_label(t, view) for t in ticks]
        assert len(set(texts)) == len(texts), (top, texts)
        assert ticks[-1] == 0.0 and len(ticks) >= 2, (top, ticks)
        domain = _soc_domain(points, view)
        for t, text in zip(ticks, texts):
            assert domain[0] <= t <= domain[1], (top, t)
            assert _same(_parse_soc_label(text, view), t), (top, t, text)
