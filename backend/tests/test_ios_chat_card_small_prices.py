"""The chat price card must not print $0.00 for a coin that costs $0.00001.

The server sends a coin's price unrounded and the card formatted everything with `%.2f`: the
headline, the day change, the day range and the VoiceOver summary all read zero beside an answer
quoting the real price, and the chart's y-axis printed "$0.0000" on every gridline.

Each rule is pinned in the Swift source and modelled here, so the numbers are checked as well as
the spelling.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_MODELS = _IOS / "Models/ChatConversationModels.swift"
_CARD = _IOS / "Views/Molecules/ChatStockWidgetView.swift"


def _code(path: Path) -> str:
    return "\n".join(
        "" if line.strip().startswith("//") else re.sub(r"\s//.*$", "", line)
        for line in path.read_text(encoding="utf-8").splitlines()
    )


def _block(src: str, header: str) -> str:
    assert src.count(header) == 1, f"{header!r} found {src.count(header)}x"
    at = src.index("{", src.index(header))
    depth = 0
    for i in range(at, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[at:i + 1]
    pytest.fail(f"unbalanced braces after {header!r}")


def _widget() -> str:
    return _block(_code(_MODELS), "struct StockChartWidgetData: nonisolated Codable")


# ── the source ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("header,price", [
    ("var formattedPrice: String", "currentPrice"),
    ("var formattedDayHigh: String", "dayHigh"),
    ("var formattedDayLow: String", "dayLow"),
])
def test_every_price_on_the_card_scales_its_decimals(header, price):
    body = _block(_widget(), header)
    assert f"Self.money({price}, prefix: currencyPrefix)" in body
    assert "%.2f" not in body
    money = _block(_widget(), "static func money(_ value: Double, prefix: String) -> String")
    assert 'value.isFinite ? prefix + value.asPriceLevel : "—"' in money


def test_the_day_range_keeps_its_unknown_dash():
    for header in ("var formattedDayHigh: String", "var formattedDayLow: String"):
        assert re.search(r'hasDayRange \? Self\.money\(\w+, prefix: currencyPrefix\) : "—"', _block(_widget(), header))


def test_the_change_takes_its_precision_from_the_price():
    body = _block(_widget(), "var formattedAbsChange: String")
    assert 'guard hasKnownChange else { return "—" }' in body
    assert re.search(
        r'abs\(currentPrice\) >= 1\s*\? String\(format: "%\.2f", change\)\s*: change\.asPriceLevel',
        body,
    )


def test_voiceover_reads_the_same_prices():
    summary = _block(_code(_CARD), "private static func accessibilitySummary(")
    assert "StockChartWidgetData.money(first, prefix: prefix)" in summary
    assert "StockChartWidgetData.money(last, prefix: prefix)" in summary


def test_the_wider_headline_shrinks_instead_of_wrapping():
    section = _block(_code(_CARD), "private var priceSection: some View")
    assert ".lineLimit(1)" in section and ".minimumScaleFactor(" in section


def test_the_axis_rule_is_the_one_modelled_below():
    card = _code(_CARD)
    assert "default:       digits = subCentDigits(span: span)" in _block(card, "private static func axisLabel(")
    body = _block(card, "private static func subCentDigits(span: Double) -> Int")
    assert "var digits = 4" in body and "var smallestSpan = 0.0005" in body
    assert "while span < smallestSpan && digits < 10 {" in body
    assert "digits += 1" in body and "smallestSpan /= 10" in body


# ── the numbers ──────────────────────────────────────────────────────────────


def _price_level(v: float) -> str:
    """`Double.asPriceLevel`, pinned by test_ios_technical_card_guards."""
    if not math.isfinite(v):
        return "—"
    v = 0.0 if v == 0 else v
    m = abs(v)
    decimals = 2 if m >= 1 else 6 if m >= 0.0001 else 10
    text = f"{v:.{decimals}f}"
    if decimals > 2:
        while text.endswith("0") and len(text) - text.index(".") > 3:
            text = text[:-1]
    return text


def _abs_change(price: float, change: float) -> str:
    sign = "+" if change >= 0 else ""
    return sign + (f"{change:.2f}" if abs(price) >= 1 else _price_level(change))


@pytest.mark.parametrize("price,shown", [
    (0.00001234, "0.00001234"), (0.00000812, "0.00000812"), (0.1234, "0.1234"), (0.5, "0.50"),
    (0.0, "0.00"), (1.0, "1.00"), (150.256, "150.26"), (812345.6, "812345.60"),
])
def test_price_text(price, shown):
    assert _price_level(price) == shown
    if price >= 1:
        assert shown == f"{price:.2f}", "a price from $1 up must look exactly as before"


@pytest.mark.parametrize("price,change,shown", [
    (150.0, 0.004, "+0.00"),
    (0.00001, 0.0000002, "+0.0000002"), (0.00001, -0.0000002, "-0.0000002"),
    (0.9, -0.3, "-0.30"), (0.00001, 0.0, "+0.00"),
])
def test_change_text(price, change, shown):
    assert _abs_change(price, change) == shown


def _axis_digits(span: float) -> int:
    if span >= 5:
        return 0
    if span >= 0.05:
        return 2
    if span >= 0.005:
        return 3
    digits, smallest = 4, 0.0005
    while span < smallest and digits < 10:
        digits += 1
        smallest /= 10
    return digits


def _nice_step(span: float) -> float:
    raw = span / 4
    k = 10 ** math.floor(math.log10(raw))
    return min((n * k for n in (1, 2, 2.5, 5, 10)), key=lambda s: abs(s - raw))


@pytest.mark.parametrize("low,span", [
    (0.00001, 0.0000024), (0.0000075, 0.0000009), (0.0031, 0.0004), (0.02, 0.0049), (1e-7, 4e-8),
])
def test_no_two_gridlines_of_a_sub_cent_chart_read_the_same(low, span):
    step = _nice_step(span)
    ticks = [math.ceil(low / step) * step + i * step for i in range(4)]
    labels = [f"${t:.{_axis_digits(span)}f}" for t in ticks]
    assert len(set(labels)) == len(labels), labels
    assert all(float(label[1:]) > 0 for label in labels), labels
    assert _axis_digits(span) <= 10


def test_the_axis_is_unchanged_above_half_a_cent_of_span():
    assert [_axis_digits(s) for s in (100, 5, 4.99, 0.05, 0.049, 0.005, 0.0049, 0.0005)] == [
        0, 0, 2, 2, 3, 3, 4, 4]
    assert _axis_digits(0.0) == 10, "a zero span must stop at the cap, not loop"
