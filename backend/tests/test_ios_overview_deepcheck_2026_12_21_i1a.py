"""Detail Overview deep check, 2026-12-21 (cluster I1a): the numbers the five asset headers,
the performance tiles, the benchmark table, the related rails and the index sector chips print.

Every rule here was a wrong number or a wrong sign on screen:

* the header money was ungrouped printf ("$5123.40") above an after-hours line that followed
  the phone's locale ("5.130,00 $"), and a sub-$1 stock printed its $0.0045 move as "+0.00";
* a known flat day wore a green up-arrow and flashed green;
* a day where only ONE of the change and the percent rounded to zero printed opposite signs
  under one arrow ("-20.00 (+0.00%)" under a red down-arrow for BRK-A down $20; "+0.00 (-0.01%)"
  for a $40 stock down $0.004): both are now signed from their raw values, and a line where both
  print zero is drawn "+0.00 (+0.00%)";
* the crypto header gave a $0.00000851 coin one significant digit and printed its change as
  "-0.000000";
* IEEE -0.0 (the backend's `round(x, 2)` of a tiny loss) printed "+-0.00%" in green on a tile,
  "-0.0%" in the CAGR table and a red "-0.0%" on a related card;
* the related rails printed SHIB, PEPE, BONK and FLOKI at "$0.00";
* an unknown head count read "Employees 0";
* the index sector chips printed one place while the counts beside them counted two;
* the metal screens never said which close their price is from.

No XCTest target exists, so each rule is pinned in the Swift source (comments stripped, each
declaration brace-bounded) and the arithmetic is modelled here. Every source guard is mutation-
checked by `test_each_mutation_is_killed`: the source is broken IN MEMORY, the guard must fail.
Nothing here compiles Swift.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Callable, Dict, Optional

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_DETAIL = _IOS / "Models/TickerDetailModels.swift"
_OVERVIEW = _IOS / "Models/StockOverviewResponseModels.swift"
_EXTENDED = _IOS / "Models/ExtendedHoursModels.swift"
_CRYPTO = _IOS / "Models/CryptoDetailModels.swift"
_CRYPTO_API = _IOS / "Models/CryptoAPIModels.swift"
_ETF = _IOS / "Models/ETFDetailModels.swift"
_INDEX = _IOS / "Models/IndexDetailModels.swift"
_COMMODITY = _IOS / "Models/CommodityDetailModels.swift"
_COMMODITY_DTO = _IOS / "Models/CommodityDetailResponseModels.swift"
_TICKER_HEADER = _IOS / "Views/Molecules/TickerPriceHeader.swift"
_CRYPTO_HEADER = _IOS / "Views/Molecules/CryptoPriceHeader.swift"
_COMMODITY_HEADER = _IOS / "Views/Molecules/CommodityPriceHeader.swift"
_BENCHMARK = _IOS / "Views/Molecules/BenchmarkComparisonTable.swift"
_SECTORS = _IOS / "Views/Organisms/IndexDetailSnapshotsSection.swift"

# A mutation swaps a file's text here; every guard reads through `_raw`.
_OVERRIDES: Dict[Path, str] = {}


def _raw(path: Path) -> str:
    return _OVERRIDES.get(path) or path.read_text(encoding="utf-8")


def _strip(src: str) -> str:
    """Drop `//` and `/* */` comments, leaving string literals (which hold "//" in URLs) whole."""
    out, i, n, in_str = [], 0, len(src), False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c in '"\n':
                in_str = False
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if src.startswith('"""', i):
            j = src.find('"""', i + 3)
            j = n if j == -1 else j + 3
            out.append(src[i:j])
            i = j
            continue
        if c == '"':
            in_str = True
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: Path) -> str:
    """The file without comments and without its previews (sample views, never shipped)."""
    src = _strip(_raw(path))
    cut = src.find("#Preview")
    return src if cut == -1 else src[:cut]


def _block(src: str, header: str) -> str:
    """The brace-bounded body that `header` opens (its own last `{`, else the next one)."""
    assert src.count(header) == 1, f"guard is stale: {header!r} found {src.count(header)}x"
    start = src.index(header)
    own = header.rfind("{")
    at = start + own if own != -1 else src.index("{", start + len(header))
    depth = 0
    for i in range(at, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[at:i + 1]
    pytest.fail(f"unbalanced braces after {header!r}")


def _flat(src: str) -> str:
    return " ".join(src.split())


# ── Python models of the Swift arithmetic ────────────────────────────────────


def _swift_rounded(x: float) -> float:
    """`Double.rounded()`: to nearest, ties away from zero."""
    return math.copysign(math.floor(abs(x) + 0.5), x)


def _hm_rounded(value: float, places: int) -> float:
    scale = 1.0
    for _ in range(max(places, 0)):
        scale *= 10
    scaled = _swift_rounded(value * scale)
    if not math.isfinite(scaled):
        return value
    shown = scaled / scale
    return 0.0 if shown == 0 else shown


def _hm_digits(magnitude: float, places: int) -> str:
    integer, _, frac = f"{magnitude:.{max(places, 0)}f}".partition(".")
    grouped = f"{int(integer):,}"
    return grouped + ("." + frac if frac else "")


def _hm_places(price: float) -> int:
    return 4 if math.isfinite(price) and abs(price) < 1 else 2


def _hm_price(value: float, places: int) -> str:
    if not math.isfinite(value):
        return "—"
    shown = _hm_rounded(value, places)
    return ("-$" if shown < 0 else "$") + _hm_digits(abs(shown), places)


def _hm_signed(value: float, places: int) -> str:
    if not math.isfinite(value):
        return "—"
    shown = _hm_rounded(value, places)
    # The RAW value's sign; IEEE -0.0 is not below zero (Swift's `<` agrees with Python's).
    return ("-" if value < 0 else "+") + _hm_digits(abs(shown), places)


def _hm_percent(value: float) -> str:
    return f"({_hm_signed(value, 2)}%)"


def _reads_flat(change: str, percent: str) -> bool:
    text = change + percent
    return any(c in "0123456789" for c in text) and not any(c in "123456789" for c in text)


def _change_line(change: str, percent: str) -> str:
    """`HeaderMoney.changeLine`: what the three header views draw."""
    line = f"{change} {percent}"
    return line.replace("-", "+") if _reads_flat(change, percent) else line


def _price_level(v: float) -> str:
    """`Double.asPriceLevel` (pinned by test_ios_technical_card_guards)."""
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


def _crypto_price(value: float) -> str:
    if not math.isfinite(value):
        return "—"
    return _hm_price(value, 2) if abs(value) >= 1 else "$" + _price_level(value)


def _crypto_change(value: float) -> str:
    if not math.isfinite(value):
        return "—"
    if abs(value) >= 1:
        return _hm_signed(value, 2)
    return ("-" if value < 0 else "+") + _price_level(abs(value))


def _at(value: float, scale: float) -> float:
    shown = _swift_rounded(value * scale) / scale + 0.0
    return 0.0 if shown == 0 else shown


# ── 1. the shared header money ───────────────────────────────────────────────


def _check_header_money() -> None:
    src = _code(_DETAIL)
    assert "nonisolated enum HeaderMoney {" in src, "HeaderMoney lost its nonisolated marker"
    money = _block(src, "enum HeaderMoney {")
    assert "NumberFormatter" not in money and "Locale" not in money, (
        "HeaderMoney follows the phone's locale again")
    places = _flat(_block(money, "static func places(forPrice price: Double) -> Int {"))
    assert "price.isFinite && Swift.abs(price) < 1 ? 4 : 2" in places, places
    price = _flat(_block(money, "static func price(_ value: Double, places: Int) -> String {"))
    assert 'guard value.isFinite else { return "—" }' in price
    assert 'let shown = rounded(value, places: places)' in price
    assert '(shown < 0 ? "-$" : "$") + digits(Swift.abs(shown), places: places)' in price
    signed = _flat(_block(money, "static func signed(_ value: Double, places: Int) -> String {"))
    assert '(value < 0 ? "-" : "+") + digits(Swift.abs(shown), places: places)' in signed, (
        "HeaderMoney.signed signs from the rounded value: the change and percent disagree again")
    line = _flat(_block(money, "static func changeLine(change: String, percent: String) -> String {"))
    assert 'let line = "\\(change) \\(percent)"' in line
    assert "guard readsFlat(change: change, percent: percent) else { return line }" in line
    assert 'return line.replacingOccurrences(of: "-", with: "+")' in line, (
        "a flat line is drawn with a minus: '-0.00 (-0.00%)'")
    rounded = _flat(_block(money, "static func rounded(_ value: Double, places: Int) -> Double {"))
    assert "return shown == 0 ? 0 : shown" in rounded, "HeaderMoney.rounded keeps IEEE -0.0"
    digits = _block(money, "private static func digits(_ magnitude: Double, places: Int) -> String {")
    assert 'grouped.append(",")' in digits and "(integer.count - i) % 3 == 0" in digits, (
        "HeaderMoney lost its en-US grouping")
    flat = _flat(_block(money, "static func readsFlat(change: String, percent: String) -> Bool {"))
    assert '!text.contains { "123456789".contains($0) }' in flat, "readsFlat no longer needs every digit zero"
    assert 'text.contains { "0123456789".contains($0) }' in flat, "readsFlat calls a digit-less '—' flat"


def test_the_header_money_is_one_pure_en_us_rule():
    _check_header_money()


@pytest.mark.parametrize("value,places,shown", [
    (5123.4, 2, "$5,123.40"), (95123.45, 2, "$95,123.45"), (183.38, 2, "$183.38"),
    (1234567.891, 2, "$1,234,567.89"), (0.30, 4, "$0.3000"), (0.30625, 4, "$0.3063"),
    (-37.63, 2, "-$37.63"), (0.0, 2, "$0.00"), (-0.0, 2, "$0.00"), (-0.00001, 4, "$0.0000"),
    (float("nan"), 2, "—"), (float("inf"), 2, "—"),
])
def test_header_price_text(value, places, shown):
    assert _hm_price(value, places) == shown


@pytest.mark.parametrize("value,places,shown", [
    (0.0045, 4, "+0.0045"), (-0.0045, 4, "-0.0045"), (3.17, 2, "+3.17"), (-1.18, 2, "-1.18"),
    # A loss under half a cent keeps its minus (its percent may not be zero); IEEE -0.0 does not.
    (-0.004, 2, "-0.00"), (-0.0, 2, "+0.00"), (0.0, 2, "+0.00"), (1832.456, 2, "+1,832.46"),
    (-12345.678, 2, "-12,345.68"), (float("nan"), 2, "—"), (float("-inf"), 2, "—"),
])
def test_header_signed_text(value, places, shown):
    assert _hm_signed(value, places) == shown


@pytest.mark.parametrize("change,percent,line", [
    ("-0.00", "(-0.00%)", "+0.00 (+0.00%)"), ("+0.00", "(-0.00%)", "+0.00 (+0.00%)"),
    ("-0.0000", "(-0.00%)", "+0.0000 (+0.00%)"), ("-0.00", "(-0.01%)", "-0.00 (-0.01%)"),
    ("-20.00", "(-0.00%)", "-20.00 (-0.00%)"), ("—", "", "— "),
])
def test_only_a_flat_line_loses_its_minus(change, percent, line):
    assert _change_line(change, percent) == line


# Each (price, change) as the header model formats it; the percent is the day's real one.
# BRK-A down $20, BKNG down 20 cents, SPY down 2 cents, a $40 stock down $0.004 (-0.01%), a $150
# stock's half-cent wobble, a sub-dollar listing, IEEE -0.0, and their gains.
_STOCK_DAYS = [
    (700000.0, -20.0, -0.00286, "-20.00 (-0.00%)"),
    (5000.0, -0.20, -0.004, "-0.20 (-0.00%)"),
    (600.0, -0.02, -0.0033, "-0.02 (-0.00%)"),
    (40.0, -0.004, -0.01, "-0.00 (-0.01%)"),
    (40.0, 0.004, 0.01, "+0.00 (+0.01%)"),
    (150.0, -0.004, -0.0027, "+0.00 (+0.00%)"),
    (150.0, 0.004, 0.0027, "+0.00 (+0.00%)"),
    (150.0, -0.0, -0.0, "+0.00 (+0.00%)"),
    (0.30, 0.0045, 1.52, "+0.0045 (+1.52%)"),
    (0.30, -0.00004, -0.0133, "-0.0000 (-0.01%)"),
    (700000.0, 20.0, 0.00286, "+20.00 (+0.00%)"),
]


@pytest.mark.parametrize("price,change,percent,line", _STOCK_DAYS)
def test_the_header_line_signs_the_change_and_percent_together(price, change, percent, line):
    c, p = _hm_signed(change, _hm_places(price)), _hm_percent(percent)
    assert _change_line(c, p) == line


def test_bitcoin_down_three_dollars_reads_down_twice():
    # BTC at $95,000 down $3 (-0.00316%): "-3.00 (+0.00%)" under a red arrow before.
    c, p = _crypto_change(-3.0), _hm_percent(-3.0 / 95003.0 * 100)
    assert _change_line(c, p) == "-3.00 (-0.00%)"


_SWEEP_PRICES = (0.00000851, 0.0234, 0.30, 0.45, 1.5, 40.0, 150.0, 600.0, 5000.0, 95000.0, 700000.0)
_SWEEP_CHANGES = (-20.0, -3.0, -1.004, -0.2, -0.02, -0.006, -0.005, -0.0045, -0.004, -0.00005,
                  -0.00004, -3e-07, -1e-12, -0.0, 0.0, 1e-12, 3e-07, 0.00004, 0.004, 0.0045,
                  0.006, 0.02, 0.2, 3.0, 20.0)


def _sweep():
    for price in _SWEEP_PRICES:
        for change in _SWEEP_CHANGES:
            previous = price - change
            if previous > 0:
                yield price, change, change / previous * 100


@pytest.mark.parametrize("header", ["stock", "crypto"])
def test_no_header_line_ever_shows_two_directions(header):
    """Every non-flat line carries ONE sign, the arrow's (`isPositive` = `priceChange >= 0`);
    a flat line carries no minus at all. The outliers: BRK-A sizes, micro-coins, IEEE -0.0,
    a change under half a unit, a percent under half a basis point."""
    for price, change, percent in _sweep():
        c = _hm_signed(change, _hm_places(price)) if header == "stock" else _crypto_change(change)
        p = _hm_percent(percent)
        line = _change_line(c, p)
        if _reads_flat(c, p):
            assert "-" not in line, (header, price, change, line)
            continue
        sign = "+" if change >= 0 else "-"
        assert c[0] == sign and p[1] == sign, (header, price, change, line)


@pytest.mark.parametrize("price,places", [(0.30, 4), (0.9999, 4), (1.0, 2), (150.0, 2), (-37.63, 2),
                                          (-0.5, 4), (float("nan"), 2)])
def test_header_places_follow_the_price(price, places):
    assert _hm_places(price) == places


@pytest.mark.parametrize("change,percent,flat", [
    ("+0.00", "(+0.00%)", True), ("+0.0000", "(+0.00%)", True),
    ("+0.00", "(+0.01%)", False), ("+0.01", "(+0.00%)", False),
    ("+0.0000003", "(+0.00%)", False), ("—", "", False), ("", "", False),
    ("+1,234.00", "(+0.00%)", False),
])
def test_a_flat_day_is_read_at_the_precision_shown(change, percent, flat):
    assert _reads_flat(change, percent) is flat


def test_a_sub_dollar_stocks_move_is_never_a_false_zero():
    # $0.30 NASDAQ listing up $0.0045: "+0.00 (+1.52%)" before.
    assert _hm_signed(0.0045, _hm_places(0.30)) == "+0.0045"
    assert _hm_price(0.30, _hm_places(0.30)) == "$0.3000"
    # A $150 stock's half-cent wobble stays at 2 places, reads flat and is drawn with no minus.
    change, percent = _hm_signed(-0.004, _hm_places(150.0)), _hm_percent(-0.004 / 150 * 100)
    assert (change, percent) == ("-0.00", "(-0.00%)") and _reads_flat(change, percent)
    assert _change_line(change, percent) == "+0.00 (+0.00%)"


# ── 2. every header model formats through it ────────────────────────────────


def _check_stock_header_models() -> None:
    for path, struct in ((_DETAIL, "struct TickerDetailData: Identifiable {"),
                         (_OVERVIEW, "struct TickerCoreData {")):
        body = _block(_code(path), struct)
        price = _flat(_block(body, "var formattedPrice: String {"))
        assert "HeaderMoney.price(currentPrice, places: HeaderMoney.places(forPrice: currentPrice))" in price, (
            f"{struct} price is not the shared header money")
        change = _flat(_block(body, "var formattedChange: String {"))
        assert 'guard changeKnown else { return "—" }' in change
        assert "HeaderMoney.signed(priceChange, places: HeaderMoney.places(forPrice: currentPrice))" in change, (
            f"{struct} change no longer takes its places from the price")
        pct = _flat(_block(body, "var formattedChangePercent: String {"))
        assert 'guard changeKnown else { return "" }' in pct
        assert "HeaderMoney.changePercent(priceChangePercent)" in pct
        assert "%.2f" not in price + change + pct, f"{struct} still prints raw printf"


def test_the_stock_header_and_its_fast_core_share_the_money_rule():
    _check_stock_header_models()


def _check_fund_header_formats() -> None:
    for path, enum in ((_ETF, "enum ETFHeaderFormat {"), (_INDEX, "enum IndexHeaderFormat {"),
                       (_COMMODITY, "enum CommodityHeaderFormat {")):
        body = _block(_code(path), enum)
        assert "String(format:" not in body, f"{enum} prints raw printf again"
        price = _flat(_block(body, "static func price(_ value: Double) -> String {"))
        assert "HeaderMoney.price(value, places: HeaderMoney.places(forPrice: value))" in price, (
            f"{enum}.price is not the shared header money")
        # Round 2 (2026-12-21): the change takes the price's places, as the stock header does.
        change = _flat(_block(body, "static func change(_ value: Double, price: Double) -> String {"))
        assert "HeaderMoney.signed(value, places: HeaderMoney.places(forPrice: price))" in change, (
            f"{enum}.change is not the shared header money: its sign can leave the percent's")
        pct = _flat(_block(body, "static func changePercent(_ value: Double) -> String {"))
        assert "HeaderMoney.changePercent(value)" in pct, f"{enum}.changePercent can print +-0.00%"


def test_the_etf_index_and_commodity_headers_share_it_too():
    _check_fund_header_formats()


def _check_extended_line() -> None:
    move = _block(_code(_EXTENDED), "struct ExtendedHoursMove: Equatable {")
    price = _flat(_block(move, "var formattedPrice: String {"))
    assert "HeaderMoney.price(price, places: HeaderMoney.places(forPrice: price))" in price, (
        "the after-hours line follows the phone's locale again")
    assert "NumberFormatter" not in move
    change = _flat(_block(move, "var formattedChange: String {"))
    assert "HeaderMoney.signed(direction == .flat ? 0 : change, places: places)" in change
    assert "let places = HeaderMoney.places(forPrice: price)" in change


def test_the_after_hours_line_reads_like_the_header_above_it():
    _check_extended_line()


# ── 3. the crypto header ─────────────────────────────────────────────────────


def _check_crypto_header() -> None:
    fmt = _block(_code(_CRYPTO), "enum CryptoHeaderFormat {")
    assert "%.6f" not in fmt, "the crypto header is back on a fixed 6 places"
    price = _flat(_block(fmt, "static func price(_ value: Double) -> String {"))
    assert 'guard value.isFinite else { return "—" }' in price
    assert ("Swift.abs(value) >= 1 ? HeaderMoney.price(value, places: 2) : value.asPriceLevelCurrency"
            in price), "the crypto price no longer follows the price-level ladder"
    change = _flat(_block(fmt, "static func change(_ value: Double) -> String {"))
    assert "if Swift.abs(value) >= 1 { return HeaderMoney.signed(value, places: 2) }" in change
    assert 'return (value < 0 ? "-" : "+") + Swift.abs(value).asPriceLevel' in change, (
        "the crypto change is not signed from its raw value: it can leave the percent's sign")
    pct = _flat(_block(fmt, "static func changePercent(_ value: Double) -> String {"))
    assert "HeaderMoney.changePercent(value)" in pct
    # Both header models keep delegating (the full one and the fast core).
    for path, struct in ((_CRYPTO, "struct CryptoDetailData: Identifiable {"),
                         (_CRYPTO_API, "struct CryptoCoreData {")):
        body = _block(_code(path), struct)
        assert "CryptoHeaderFormat.price(currentPrice)" in body, struct


def test_the_crypto_header_keeps_a_micro_coins_digits():
    _check_crypto_header()


@pytest.mark.parametrize("price,shown", [
    (9.8765e-06, "$0.0000098765"), (0.00000851, "$0.00000851"),
    (0.00000919, "$0.00000919"), (0.0234, "$0.0234"), (0.5, "$0.50"), (1.0, "$1.00"),
    (119332.11, "$119,332.11"), (float("nan"), "—"),
])
def test_crypto_price_text(price, shown):
    assert _crypto_price(price) == shown


def test_an_eight_percent_pepe_move_changes_the_big_number():
    before, after = _crypto_price(0.00000851), _crypto_price(0.00000919)
    assert before != after, "the header showed '$0.000009' before and after an 8% move"


@pytest.mark.parametrize("change,shown", [
    (2.03e-07, "+0.000000203"), (-1.85e-07, "-0.000000185"), (-3e-07, "-0.0000003"),
    (-1e-12, "-0.00"), (-0.0, "+0.00"), (0.0, "+0.00"), (-0.5, "-0.50"),
    (1832.45, "+1,832.45"), (-1.004, "-1.00"), (float("inf"), "—"),
])
def test_crypto_change_text(change, shown):
    assert _crypto_change(change) == shown


# ── 4. a flat day asserts no direction ───────────────────────────────────────


def _header_struct(path: Path, header: str) -> str:
    return _block(_code(path), header)


def _check_flat_day(path: Path, header: str, has_flash: bool) -> None:
    body = _header_struct(path, header)
    flat = _flat(_block(body, "private var readsFlat: Bool {"))
    assert "HeaderMoney.readsFlat(change: priceChange, percent: priceChangePercent)" in flat
    color = _block(body, "private var changeColor: Color {")
    assert "guard changeKnown else { return AppColors.textSecondary }" in color
    assert "guard !readsFlat else { return AppColors.textSecondary }" in color, (
        f"{path.name}: a flat day wears a gain colour again")
    assert body.count("Image(systemName: arrowIcon)") == 1, f"{path.name}: a second arrow is drawn"
    assert body.count("if !readsFlat {") == 1, f"{path.name}: the arrow is drawn on a flat day"
    gate = _block(body, "if !readsFlat {")
    assert "Image(systemName: arrowIcon)" in gate, f"{path.name}: the arrow is drawn on a flat day"
    assert "Text(HeaderMoney.changeLine(change: priceChange, percent: priceChangePercent))" in body, (
        f"{path.name}: the change line is drawn raw: a flat line can print a minus")
    assert '"\\(priceChange) \\(priceChangePercent)"' not in body, (
        f"{path.name}: the change line is drawn raw: a flat line can print a minus")
    if has_flash:
        flash = _block(body, ".onChange(of: price) { _, _ in")
        assert "guard !readsFlat else { return }" in flash, f"{path.name}: a flat day flashes green"


@pytest.mark.parametrize("path,header,has_flash", [
    (_TICKER_HEADER, "struct TickerPriceHeader: View {", True),
    (_CRYPTO_HEADER, "struct CryptoPriceHeader: View {", False),
    (_COMMODITY_HEADER, "struct CommodityPriceHeader: View {", False),
])
def test_a_flat_day_has_no_arrow_no_gain_colour_and_no_flash(path, header, has_flash):
    _check_flat_day(path, header, has_flash)


# ── 5. signed zero on the tiles and in the benchmark table ───────────────────


def _check_performance_period() -> None:
    period = _block(_code(_DETAIL), "struct PerformancePeriod: Identifiable {")
    helper = _flat(_block(period, "private static func atDisplayPrecision(_ value: Double, scale: Double) -> Double {"))
    assert "(value * scale).rounded() / scale + 0.0" in helper, "the tile keeps IEEE -0.0"
    shown = _flat(_block(period, "private var shownChange: Double {"))
    assert "Self.atDisplayPrecision(changePercent, scale: 100)" in shown
    positive = _flat(_block(period, "var isPositive: Bool {"))
    assert "shownChange >= 0" in positive and "changePercent" not in positive, (
        "the tile's colour reads the raw value: -0.0 paints green beside a minus")
    change = _flat(_block(period, "var formattedChange: String {"))
    assert 'guard !valueWithheld else { return "—" }' in change
    assert "changePercent" not in change, "the tile formats the raw value: '+-0.00%'"
    assert 'let sign = shownChange >= 0 ? "+" : ""' in change
    vs = _flat(_block(period, "var formattedVsMarket: String? {"))
    assert "let spReturn = Self.atDisplayPrecision(raw, scale: 10)" in vs, "the S&P line can read -0.0%"
    assert "let vs = Self.atDisplayPrecision(raw, scale: 10)" in vs


def test_a_performance_tile_never_prints_a_negative_zero():
    _check_performance_period()


def _tile(change_percent: float) -> tuple[str, bool]:
    shown = _at(change_percent, 100)
    sign = "+" if shown >= 0 else ""
    return f"{sign}{shown:.2f}%", shown >= 0


@pytest.mark.parametrize("value,text,positive", [
    (-0.0, "+0.00%", True), (-0.004, "+0.00%", True), (-0.006, "-0.01%", False),
    (0.0, "+0.00%", True), (8.42, "+8.42%", True), (-1.5, "-1.50%", False),
])
def test_tile_text(value, text, positive):
    assert _tile(value) == (text, positive)


def _sp_line(value: float) -> str:
    shown = _at(value, 10)
    return f"S&P: {'+' if shown >= 0 else ''}{shown:.1f}%"


@pytest.mark.parametrize("value,text", [(-0.0, "S&P: +0.0%"), (-0.04, "S&P: +0.0%"),
                                        (-0.06, "S&P: -0.1%"), (6.3, "S&P: +6.3%")])
def test_sp_line_text(value, text):
    assert _sp_line(value) == text


def _check_benchmark_table() -> None:
    table = _code(_BENCHMARK)
    one = _flat(_block(table, "static func oneDecimal(_ v: Double) -> Double {"))
    assert "(v * 10).rounded() / 10 + 0.0" in one
    pct = _flat(_block(table, "static func percent(_ v: Double) -> String {"))
    assert 'String(format: "%.1f%%", oneDecimal(v))' in pct, "a -0.0 CAGR prints '-0.0%' again"
    points = _flat(_block(table, "static func signedPoints(_ v: Double) -> String {"))
    assert "let shown = oneDecimal(v)" in points and '(shown < 0 ? "\\u{2212}" : "+")' in points, (
        "the delta is signed from the raw value: '−0.0'")
    delta = _flat(_block(table, "private func deltaText(_ delta: Double) -> some View {"))
    assert "Self.oneDecimal(delta) >= 0 ? AppColors.gain : AppColors.loss" in delta


def test_the_benchmark_table_never_prints_a_negative_zero():
    _check_benchmark_table()


@pytest.mark.parametrize("value,percent,points", [
    (-0.0, "0.0%", "+0.0"), (-0.04, "0.0%", "+0.0"), (-0.06, "-0.1%", "\u22120.1"),
    (8.7, "8.7%", "+8.7"), (-2.4, "-2.4%", "\u22122.4"),
])
def test_benchmark_cell_text(value, percent, points):
    shown = _at(value, 10)
    assert f"{shown:.1f}%" == percent
    assert ("\u2212" if shown < 0 else "+") + f"{abs(shown):.1f}" == points


# ── 6. the related rails ─────────────────────────────────────────────────────


def _check_related_ticker() -> None:
    related = _block(_code(_DETAIL), "struct RelatedTicker: Identifiable {")
    price = _flat(_block(related, "var formattedPrice: String {"))
    assert 'guard !quoteWithheld else { return "—" }' in price
    assert "return price.asPriceLevelCurrency" in price and "%.2f" not in price, (
        "the related card prints a sub-cent coin as $0.00 again")
    rounded = _flat(_block(related, "private var roundedChange: Double {"))
    assert "(changePercent * 10).rounded() / 10 + 0.0" in rounded
    positive = _flat(_block(related, "var isPositive: Bool {"))
    assert "roundedChange >= 0" in positive and "changePercent" not in positive, (
        "the related card's colour reads the raw value: a red '-0.0%'")
    change = _flat(_block(related, "var formattedChange: String {"))
    assert 'guard !quoteWithheld else { return "—" }' in change
    assert 'String(format: "%.1f", roundedChange)' in change and "changePercent" not in change


def test_the_related_card_prices_and_signs_what_it_prints():
    _check_related_ticker()


@pytest.mark.parametrize("price,shown", [
    (1.234e-05, "$0.00001234"), (0.00000812, "$0.00000812"), (0.0234, "$0.0234"),
    (0.17, "$0.17"), (0.45, "$0.45"), (421.32, "$421.32"), (119332.11, "$119332.11"),
])
def test_related_price_text(price, shown):
    assert "$" + _price_level(price) == shown
    if price >= 1:
        assert shown == f"${price:.2f}", "a rail price from $1 up must look exactly as before"


@pytest.mark.parametrize("value,text,positive", [
    (-0.04, "+0.0%", True), (0.04, "+0.0%", True), (-0.06, "-0.1%", False), (-0.0, "+0.0%", True),
    (1.8, "+1.8%", True),
])
def test_related_change_text(value, text, positive):
    shown = _at(value, 10)
    assert (f"{'+' if shown >= 0 else ''}{shown:.1f}%", shown >= 0) == (text, positive)


# ── 7. the company profile ───────────────────────────────────────────────────


def _check_employees() -> None:
    profile = _block(_code(_DETAIL), "struct CompanyProfile {")
    body = _flat(_block(profile, "var formattedEmployees: String {"))
    assert 'guard employees > 0 else { return "—" }' in body, "an unknown head count reads 'Employees 0'"


def test_an_unknown_head_count_is_a_dash():
    _check_employees()


def _check_profile_dates() -> None:
    crypto = _block(_code(_CRYPTO), "struct CryptoProfile {")
    assert "ProfileDateFormat.display(launchDate)" in _block(crypto, "var formattedLaunchDate: String {"), (
        "the crypto launch date bypasses the shared profile date style")
    detail = _code(_DETAIL)
    assert detail.count("static let sampleApple = TickerDetailData(") == 1, "guard is stale: sampleApple moved"
    start = detail.index("static let sampleApple = TickerDetailData(")
    sample = detail[start:detail.index("relatedTickers: RelatedTicker.sampleData", start)]
    founded = re.search(r'founded: "([^"]*)"', sample)
    assert founded and re.fullmatch(r"\d{4}-\d{2}-\d{2}", founded.group(1)), (
        "the preview shows a founding date where the wire sends an IPO date")


def test_profile_dates_share_one_style_and_the_sample_is_an_ipo_date():
    _check_profile_dates()


# ── 8. the index sector chips ────────────────────────────────────────────────


def _check_sector_chip() -> None:
    entry = _block(_code(_INDEX), "struct SectorPerformanceEntry: Identifiable {")
    shown = _flat(_block(entry, "var shownChange: Double {"))
    assert "(changePercent * 100).rounded() / 100 + 0.0" in shown
    fmt = _flat(_block(entry, "var formattedChange: String {"))
    assert 'String(format: "%.2f", shownChange)' in fmt and "%.1f" not in fmt, (
        "the chip prints one place while the counts count two")
    assert 'let sign = shownChange > 0 ? "+" : ""' in fmt, "a flat sector reads '+0.00%'"
    ink = _flat(_block(_code(_SECTORS), "private var ink: Color {"))
    assert "if sector.shownChange > 0 { return AppColors.gain }" in ink
    assert "if sector.shownChange < 0 { return AppColors.loss }" in ink
    assert ink.rstrip(" }").endswith("return AppColors.textSecondary"), (
        "a flat sector is painted in loss red")


def test_the_sector_chip_prints_the_precision_the_counts_use():
    _check_sector_chip()


@pytest.mark.parametrize("value,text,ink", [
    (0.03, "+0.03%", "gain"), (-0.03, "-0.03%", "loss"), (-0.004, "0.00%", "flat"),
    (-0.0, "0.00%", "flat"), (0.0, "0.00%", "flat"), (2.1, "+2.10%", "gain"),
])
def test_sector_chip_text(value, text, ink):
    shown = _at(value, 100)
    got_ink = "gain" if shown > 0 else "loss" if shown < 0 else "flat"
    assert (f"{'+' if shown > 0 else ''}{shown:.2f}%", got_ink) == (text, ink)
    # The counts beside the chips (`advancingSectors` / `decliningSectors`) on the same value.
    assert (_swift_rounded(value * 100) > 0) == (got_ink == "gain")


# ── 9. the metal screens name their last close ───────────────────────────────

_CLOSE_KEYS = ("market_closed_date", "market_closed_time", "market_closed_timezone")


def _check_commodity_close() -> None:
    dto = _code(_COMMODITY_DTO)
    ext = _block(dto, "extension CommodityMarketStatus {")
    init = _flat(_block(ext, "init(backend: String, closedDate: String?, closedTime: String?, closedTimezone: String?) {"))
    assert "self.init(backend: backend)" in init and "guard case .closed = self, let raw = closedDate else { return }" in init
    assert "parser.formatOptions = [.withInternetDateTime]" in init
    assert "self = .closed(date: close, time: time, timezone: zone)" in init, (
        "no initializer can build a dated closed state: the close line is unreachable")
    for struct in ("struct CommodityQuoteResponseDTO: nonisolated Decodable {",
                   "struct CommodityDetailResponseDTO: nonisolated Decodable {",
                   "struct CommodityCoreResponseDTO: nonisolated Decodable {"):
        body = _block(dto, struct)
        for prop, key in (("marketClosedDate", "market_closed_date"), ("marketClosedTime", "market_closed_time"),
                          ("marketClosedTimezone", "market_closed_timezone")):
            assert f"let {prop}: String?" in body, f"{struct} lost {prop} (or made it required)"
            assert f'case {prop} = "{key}"' in body, f"{struct} decodes {prop} from another key"
    mapped = "backend: marketStatus, closedDate: marketClosedDate, closedTime: marketClosedTime, closedTimezone: marketClosedTimezone"
    for header in ("func toDisplayModel() -> CommodityDetailData {", "func toCoreData() -> CommodityCoreData {",
                   "var resolvedMarketStatus: CommodityMarketStatus {"):
        assert mapped in _flat(_block(dto, header)), f"{header} drops the server's close"
    badge = _block(_code(_COMMODITY_HEADER), "struct CommodityMarketStatusBadge: View {")
    line = _flat(_block(badge, "private var closeLine: String? {"))
    assert "guard case .closed(let date?, let time, let timezone) = status" in line
    assert "MarketStatus.closeLine(date: date, time: time, timezone: timezone)" in line, (
        "the metal badge never prints its close line")
    assert 'isOvernight ? "Closed " + line : line' in line
    assert "if let closeLine {" in _block(badge, "var body: some View {")
    color = _flat(_block(badge, "private var statusColor: Color {"))
    assert "case .closed: return AppColors.textMuted" in color, "a closed metal market wears the loss red"
    # Round 2: the 30 s quote refresh merges the status WITH its close. A bare
    # `CommodityMarketStatus(backend:)` there stripped the close line 30 s after first paint.
    refresh = _flat(_block(_code(_COMMODITY_VM),
                           "private func refreshLiveSlice(includeChart: Bool, userInitiated: Bool) async {"))
    assert "data.marketStatus = light.resolvedMarketStatus" in refresh, (
        "the 30 s refresh strips the metal close line")
    assert "CommodityMarketStatus(backend: light.marketStatus)" not in refresh, (
        "the 30 s refresh strips the metal close line")


_COMMODITY_VM = _IOS / "ViewModels/CommodityDetailViewModel.swift"


def test_a_closed_metal_screen_names_its_last_close():
    _check_commodity_close()


def test_the_close_keys_are_the_backends():
    """The full detail and the 30 s quote refresh send the close; the first-paint core slice
    does not (yet), which the app's Optional keys read as a dateless closed state — the
    badge says "Market Closed" until the detail lands, never a wrong close."""
    from app.schemas import commodity as schema

    for model in (schema.CommodityQuoteResponse, schema.CommodityDetailResponse):
        for key in _CLOSE_KEYS:
            field = model.model_fields.get(key)
            assert field is not None and not field.is_required(), (model.__name__, key)
            assert field.annotation == Optional[str], (model.__name__, key, field.annotation)
    payload = schema.CommodityQuoteResponse.model_fields
    assert set(_CLOSE_KEYS) <= set(payload), "the quote refresh dropped the close"


# ── mutation check: each guard must fail on the bug it names ─────────────────

_MUTATIONS = (
    ("money-locale", _DETAIL, ("    static func places(forPrice", "    static let f = NumberFormatter()\n    static func places(forPrice"),
     _check_header_money, "phone's locale"),
    ("money-rounded-sign", _DETAIL, ('(value < 0 ? "-" : "+") + digits', '(shown < 0 ? "-" : "+") + digits'),
     _check_header_money, "disagree again"),
    ("money-flat-minus", _DETAIL, ('return line.replacingOccurrences(of: "-", with: "+")', "return line"),
     _check_header_money, "with a minus"),
    ("money-negative-zero", _DETAIL, ("return shown == 0 ? 0 : shown", "return shown"),
     _check_header_money, "IEEE -0.0"),
    ("flat-any-digit", _DETAIL, ('&& !text.contains { "123456789".contains($0) }', "&& true"),
     _check_header_money, "every digit zero"),
    ("stock-change-2dp", _DETAIL,
     ("return HeaderMoney.signed(priceChange, places: HeaderMoney.places(forPrice: currentPrice))",
      'return String(format: "%.2f", priceChange)'),
     _check_stock_header_models, "places from the price"),
    ("core-price-printf", _OVERVIEW,
     ("HeaderMoney.price(currentPrice, places: HeaderMoney.places(forPrice: currentPrice))",
      'String(format: "$%.2f", currentPrice)'),
     _check_stock_header_models, "not the shared header money"),
    ("etf-price-printf", _ETF, ("HeaderMoney.price(value, places: HeaderMoney.places(forPrice: value))",
                                'String(format: "$%.2f", value)'),
     _check_fund_header_formats, "prints raw printf"),
    ("commodity-change-raw", _COMMODITY, ("HeaderMoney.signed(value, places: HeaderMoney.places(forPrice: price))",
                                          "HeaderMoney.price(value, places: 2)"),
     _check_fund_header_formats, "not the shared header money"),
    ("extended-locale", _EXTENDED, ("HeaderMoney.price(price, places: HeaderMoney.places(forPrice: price))",
                                    "NumberFormatter().string(from: NSNumber(value: price)) ?? \"\""),
     _check_extended_line, "phone's locale"),
    ("crypto-six-places", _CRYPTO, ("value.asPriceLevelCurrency", 'String(format: "$%.6f", value)'),
     _check_crypto_header, "fixed 6 places"),
    ("crypto-unsigned", _CRYPTO, ('return (value < 0 ? "-" : "+") + Swift.abs(value).asPriceLevel',
                                  'return "+" + Swift.abs(value).asPriceLevel'),
     _check_crypto_header, "raw value"),
    ("ticker-flat-green", _TICKER_HEADER, ("        guard !readsFlat else { return AppColors.textSecondary }\n", ""),
     lambda: _check_flat_day(_TICKER_HEADER, "struct TickerPriceHeader: View {", True), "gain colour"),
    ("ticker-flat-arrow", _TICKER_HEADER, ("if !readsFlat {", "if true {"),
     lambda: _check_flat_day(_TICKER_HEADER, "struct TickerPriceHeader: View {", True), "drawn on a flat day"),
    ("ticker-raw-line", _TICKER_HEADER, ("Text(HeaderMoney.changeLine(change: priceChange, percent: priceChangePercent))",
                                         'Text("\\(priceChange) \\(priceChangePercent)")'),
     lambda: _check_flat_day(_TICKER_HEADER, "struct TickerPriceHeader: View {", True), "drawn raw"),
    ("crypto-raw-line", _CRYPTO_HEADER, ("Text(HeaderMoney.changeLine(change: priceChange, percent: priceChangePercent))",
                                         'Text("\\(priceChange) \\(priceChangePercent)")'),
     lambda: _check_flat_day(_CRYPTO_HEADER, "struct CryptoPriceHeader: View {", False), "drawn raw"),
    ("commodity-raw-line", _COMMODITY_HEADER, ("Text(HeaderMoney.changeLine(change: priceChange, percent: priceChangePercent))",
                                               'Text("\\(priceChange) \\(priceChangePercent)")'),
     lambda: _check_flat_day(_COMMODITY_HEADER, "struct CommodityPriceHeader: View {", False), "drawn raw"),
    ("ticker-flat-flash", _TICKER_HEADER, ("            guard !readsFlat else { return }\n", ""),
     lambda: _check_flat_day(_TICKER_HEADER, "struct TickerPriceHeader: View {", True), "flashes green"),
    ("crypto-flat-green", _CRYPTO_HEADER, ("        guard !readsFlat else { return AppColors.textSecondary }\n", ""),
     lambda: _check_flat_day(_CRYPTO_HEADER, "struct CryptoPriceHeader: View {", False), "gain colour"),
    ("commodity-flat-arrow", _COMMODITY_HEADER, ("if !readsFlat {", "if true {"),
     lambda: _check_flat_day(_COMMODITY_HEADER, "struct CommodityPriceHeader: View {", False), "drawn on a flat day"),
    ("tile-raw-colour", _DETAIL, ("    var isPositive: Bool {\n        shownChange >= 0\n",
                                  "    var isPositive: Bool {\n        changePercent >= 0\n"),
     _check_performance_period, "-0.0 paints green"),
    ("sp-raw", _DETAIL, ("let spReturn = Self.atDisplayPrecision(raw, scale: 10)", "let spReturn = raw"),
     _check_performance_period, "S&P line"),
    ("cagr-raw", _BENCHMARK, ('String(format: "%.1f%%", oneDecimal(v))', 'String(format: "%.1f%%", v)'),
     _check_benchmark_table, "-0.0%"),
    ("related-two-places", _DETAIL, ("return price.asPriceLevelCurrency", 'return String(format: "$%.2f", price)'),
     _check_related_ticker, "$0.00"),
    ("related-raw-colour", _DETAIL, ("        roundedChange >= 0\n", "        changePercent >= 0\n"),
     _check_related_ticker, "red '-0.0%'"),
    ("employees-zero", _DETAIL, ('        guard employees > 0 else { return "—" }\n', ""),
     _check_employees, "Employees 0"),
    ("launch-raw", _CRYPTO, ("ProfileDateFormat.display(launchDate)", "launchDate"),
     _check_profile_dates, "profile date style"),
    ("sample-founding", _DETAIL, ('            founded: "1980-12-12",', '            founded: "April 1, 1976",'),
     _check_profile_dates, "founding date"),
    ("chip-one-place", _INDEX, ('String(format: "%.2f", shownChange)', 'String(format: "%.1f", shownChange)'),
     _check_sector_chip, "counts count two"),
    ("chip-flat-red", _SECTORS, ("        return AppColors.textSecondary\n    }", "        return AppColors.loss\n    }"),
     _check_sector_chip, "loss red"),
    ("commodity-dateless", _COMMODITY_DTO, ("self = .closed(date: close, time: time, timezone: zone)", "return"),
     _check_commodity_close, "unreachable"),
    ("commodity-detail-drops-close", _COMMODITY_DTO,
     ("        let resolvedMarketStatus = CommodityMarketStatus(\n            backend: marketStatus, closedDate: marketClosedDate,\n"
      "            closedTime: marketClosedTime, closedTimezone: marketClosedTimezone)",
      "        let resolvedMarketStatus = CommodityMarketStatus(backend: marketStatus)"),
     _check_commodity_close, "drops the server's close"),
    ("commodity-no-line", _COMMODITY_HEADER,
     ("MarketStatus.closeLine(date: date, time: time, timezone: timezone)", 'MarketStatus.closeDay(date) + time'),
     _check_commodity_close, "never prints its close line"),
    ("commodity-red-dot", _COMMODITY_HEADER, ("            return AppColors.textMuted\n", "            return AppColors.bearish\n"),
     _check_commodity_close, "loss red"),
    ("commodity-refresh-strips-close", _COMMODITY_VM,
     ("data.marketStatus = light.resolvedMarketStatus", "data.marketStatus = CommodityMarketStatus(backend: light.marketStatus)"),
     _check_commodity_close, "strips the metal close line"),
)


@pytest.mark.parametrize("name,path,edit,guard,message", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(name: str, path: Path, edit: tuple, guard: Callable[[], None], message: str):
    old, new = edit
    src = path.read_text(encoding="utf-8")
    assert src.count(old) == 1, f"mutation `{name}`: anchor found {src.count(old)}x — re-derive it"
    guard()  # green on the real source first
    _OVERRIDES[path] = src.replace(old, new, 1)
    try:
        with pytest.raises(AssertionError) as err:
            guard()
        assert message in str(err.value), f"mutation `{name}` failed for another reason: {err.value}"
    finally:
        _OVERRIDES.pop(path, None)
