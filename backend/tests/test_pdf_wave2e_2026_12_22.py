"""The "View Detailed Analysis" PDF, wave 2e (2026-12-22, owner: the PDF must match the in-app
report; the iOS SwiftUI code is the reference).

1. task-1 compact tiers (GROWTH-I-7): `pdf_charts.compact_number` ports the app's
   `CompactNumberFormat.string` with its `roundsToNextTier`: a value that ROUNDS (Swift's
   `.rounded()`, half away from zero) to 1,000 of a unit moves up one tier — 999.6e6 → "1B",
   999.7e3 → "1M", 999.7e9 → "1T", 999.6 → "1K" — and T stays the top tier ("1000T"). Every
   caller inherits it: the growth chart's value row (`growth_value_label`, the app's
   `GrowthChartView.formatLargeNumber`) and the Revenue Engine's sub-$1M amounts
   (`_fmt_engine_millions`, the app's `formatMillions`), whose own guard keeps the "$1M" of the
   tier below (no double promotion).
2. task-2 growth notes (RPTFIN-3 / GROWTH-I-1 / GROWTH-I-4): the app's report Growth sheet
   (`GrowthChartSheet`) says what the frozen chart lost and what its figures are, in muted caption
   lines: a failed data leg over the chart; under the legend the non-USD currency caption (the
   growth payload's own code, else the report's Revenue Engine code), then the peer note when the
   peer lookup failed and no peer line is drawn. No six-month caption: the PDF draws the ANNUAL
   revenue series, which never carries a six-month point. The PDF draws no profitability chart.
3. Review fixes (2026-12-22): R1 — a frozen chart with NO revenue series but a lost data leg
   still prints the block's title and the lost-data note (the block used to vanish); R2 — the
   growth chart's y axis is the app's `yTicks` (×1.15 domain, ends snapped toward zero, thirds,
   24 pt of 220 between labels) labelled by `formatLargeNumber`, so "$1000.0B" can no longer
   print; R3 — the report-wiring guards are bound to the call that feeds the report sheet.

Swift guards strip comments and are brace-bound; each is mutation-checked IN MEMORY (the source
text is broken in a copy, never a repo file). Python mutants are recompiled from source the same way.
"""

from __future__ import annotations

import inspect
import math
import pathlib
import re
import textwrap
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Callable

import pytest

from app.services import pdf_charts as pc
from app.services import pdf_report_service as svc
from app.services.growth_service import _compute_growth_points
from app.services.pdf_report_service import build_context, render_html

# Module level, never inside a test (a test-time `from tests… import` of a WeasyPrint-probing
# module segfaulted a full run).
import test_pdf_report_render as _pdf_render  # noqa: E402

NAN, INF = float("nan"), float("inf")
_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_COMPACT = _IOS / "Core" / "Utilities" / "CompactNumberFormat.swift"
_SHEET = _IOS / "Views" / "Molecules" / "GrowthChartSheet.swift"
_DETAIL_MODELS = _IOS / "Models" / "TickerDetailModels.swift"
_GROWTH_MODELS = _IOS / "Models" / "GrowthModels.swift"
_REPORT_RESPONSE = _IOS / "Models" / "TickerReportResponse.swift"
_REPORT_VIEW = _IOS / "Views" / "Screens" / "TickerReportView.swift"
_ENGINE_MODELS = _IOS / "Models" / "RevenueEngineModels.swift"

_LOST = "Some of this chart's data couldn't be loaded for this report."
_PEER = "Peer comparison couldn't be loaded for this report."


def _weasyprint() -> bool:
    try:
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        import fitz  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 — a missing native lib means "skip", nothing else
        return False


_needs_render = pytest.mark.skipif(not _weasyprint(), reason="WeasyPrint / fitz unavailable")


# ── Swift source helpers (comments stripped, string literals intact, brace-bound) ────────────

def _strip_comments(src: str) -> str:
    out: list[str] = []
    i, n, in_str = 0, len(src), False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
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
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: pathlib.Path) -> str:
    """The Swift source with comments stripped and every run of whitespace one space, so a
    guard (and its in-memory mutation) reads a statement however it is wrapped."""
    return _ws(_strip_comments(path.read_text(encoding="utf-8")))


def _body(code: str, signature: str) -> str:
    """The brace-balanced body after the FIRST occurrence of ``signature``."""
    i = code.find(signature)
    assert i != -1, f"guard is stale — {signature!r} not found"
    start = code.find("{", i + len(signature))
    assert start != -1, f"no body for {signature!r}"
    depth = 0
    for j in range(start, len(code)):
        if code[j] == "{":
            depth += 1
        elif code[j] == "}":
            depth -= 1
            if depth == 0:
                return code[start + 1:j]
    raise AssertionError(f"unbalanced braces after {signature!r}")


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _mutation_fails(check: Callable[[str], None], code: str, old: str, new: str) -> None:
    """Non-vacuity: ``check`` passes on ``code`` and FAILS once ``old`` → ``new`` (in memory)."""
    check(code)
    assert code.count(old) >= 1, f"mutation target {old!r} not in the source"
    with pytest.raises(AssertionError):
        check(code.replace(old, new, 1))


def _py_mutant(module, fn_name: str, old: str, new: str) -> dict:
    """A copy of ``module``'s globals with ``fn_name`` recompiled with ``old`` → ``new``."""
    ns = dict(vars(module))
    src = textwrap.dedent(inspect.getsource(getattr(module, fn_name)))
    assert src.count(old) == 1, (fn_name, old)
    exec(compile(src.replace(old, new, 1), module.__file__, "exec"), ns)  # noqa: S102
    return ns


# ═══ task-1 compact tiers ═════════════════════════════════════════════════════════════════════

def _swift_round(x: float) -> int:
    """Swift `Double.rounded()` (toNearestOrAwayFromZero), exact on the binary value."""
    return int(Decimal(x).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _ref_scaled(v: float) -> str:
    if v >= 10:
        return "%.0f" % v
    one = _swift_round(v * 10) / 10
    return "%.0f" % one if one == _swift_round(one) else "%.1f" % one


def _ref_compact(value: float) -> str:
    """An independent port of `CompactNumberFormat.string` (Decimal rounding, not the
    module's `display_score`)."""
    if not math.isfinite(value):
        return "—"
    mag, sign = abs(value), "-" if value < 0 else ""
    if mag >= 1e12 or _swift_round(mag / 1e9) >= 1000:
        return sign + _ref_scaled(mag / 1e12) + "T"
    if mag >= 1e9 or _swift_round(mag / 1e6) >= 1000:
        return sign + _ref_scaled(mag / 1e9) + "B"
    if mag >= 1e6 or _swift_round(mag / 1e3) >= 1000:
        return sign + _ref_scaled(mag / 1e6) + "M"
    if mag >= 1e3 or _swift_round(mag) >= 1000:
        return sign + _ref_scaled(mag / 1e3) + "K"
    return sign + _ref_scaled(mag)


_TIERS = [(1.0, "", "K"), (1e3, "K", "M"), (1e6, "M", "B"), (1e9, "B", "T")]


@pytest.mark.parametrize("sign", [1, -1], ids=["pos", "neg"])
@pytest.mark.parametrize("unit, below, above", _TIERS, ids=["units", "K", "M", "B"])
@pytest.mark.parametrize("frac, promotes", [(999.4, False), (999.5, True), (999.6, True),
                                            (999.7, True), (999.49, False), (1000.0, True)])
def test_the_tier_boundary_table(unit, below, above, frac, promotes, sign):
    value = sign * frac * unit
    want = ("-" if sign < 0 else "") + ("1" + above if promotes else "999" + below)
    assert pc.compact_number(value) == want
    assert pc.compact_number(value) == _ref_compact(value)


@pytest.mark.parametrize("value, want", [
    (999.6e6, "1B"), (999.7e3, "1M"), (999.7e9, "1T"), (999.6, "1K"), (999.4e6, "999M"),
    (-999.6e6, "-1B"), (999.4e12, "999T"), (999.5e12, "1000T"), (999.6e12, "1000T"),
    (1e15, "1000T"), (5e15, "5000T"), (1.7e308, "%.0fT" % (1.7e308 / 1e12)),
    # One decimal below 10, half AWAY from zero (banker's rounding would print 1.2B / 0.2 / 0).
    (1.25e9, "1.3B"), (-1.25e9, "-1.3B"), (0.25, "0.3"), (-0.25, "-0.3"), (0.05, "0.1"),
    (2.5e6, "2.5M"), (9.96e9, "10B"), (9.94e9, "9.9B"), (2.0e9, "2B"),
    (0, "0"), (-0.0, "0"), (0.04, "0"), (5e-324, "0"), (12, "12"), (10 ** 15, "1000T"),
])
def test_compact_number_edges(value, want):
    assert pc.compact_number(value) == want


@pytest.mark.parametrize("bad", [NAN, INF, -INF, True, False, "1", "999.6", None, {}, [],
                                 10 ** 400, -(10 ** 400)])
def test_compact_number_is_a_dash_for_anything_but_a_finite_number(bad):
    assert pc.compact_number(bad) == "—"


def test_compact_number_agrees_with_an_independent_port_across_every_boundary():
    """A dense sweep around each 1,000-of-a-unit edge and the 10-scaled edge, both signs."""
    values: list[float] = []
    for unit in (1.0, 1e3, 1e6, 1e9, 1e12):
        for base in (999.0, 999.5, 1000.0, 9.95, 10.0):
            for k in range(-60, 61):
                values.append((base + k / 200.0) * unit)
                values.append(math.nextafter(base * unit, INF))
                values.append(math.nextafter(base * unit, -INF))
    for v in values:
        for s in (v, -v):
            assert pc.compact_number(s) == _ref_compact(s), s


@pytest.mark.parametrize("old, new", [
    ("(display_score(mag / below) or 0) >= 1000", "(display_score(mag / below) or 0) > 1000"),
    ("mag >= div or (display_score(mag / below) or 0) >= 1000", "mag >= div"),
    ("(1e9, 1e6, \"B\")", "(1e9, 1e9, \"B\")"),
])
def test_mutant_compact_number_without_the_promotion_breaks_the_table(old, new):
    ns = _py_mutant(pc, "compact_number", old, new)
    probes = [999.6e6, 999.7e3, 999.6, 999.5e6, 1000.0e6 - 0.4e6]
    assert any(ns["compact_number"](v) != pc.compact_number(v) for v in probes)


@pytest.mark.parametrize("number, want", [
    (999.6e6, "1B"), (-999.6e6, "-1B"), (999.7e3, "1M"), (999.7e9, "1T"), (999.4e6, "999M"),
    (999.6e12, "1000T"),
    # Sub-thousand is the app's per-share cents branch, BEFORE the compact formatter.
    (999.6, "999.60"), (999.999, "1000.00"), (-999.6, "-999.60"), (1000.0, "1K"),
    (999.5e3, "1M"),
])
def test_the_growth_value_row_inherits_the_promotion(number, want):
    assert pc.growth_value_label(number) == want


def test_the_growth_chart_draws_the_promoted_label():
    items = [{"label": "2024", "value": 999.6e6, "yoy": None, "sector": None},
             {"label": "2025", "value": 999.7e9, "yoy": 999.0, "sector": None}]
    svg = pc.growth_bars_line(items)
    labels = re.findall(r'font-weight="700" fill="#2563EB"[^>]*>([^<]*)</text>', svg)
    assert labels == ["1B", "1T"]
    assert "1000M" not in svg and "1000B" not in svg


@pytest.mark.parametrize("value, want", [
    # Sub-$1M through the compact formatter; one that ROUNDS to 1000K keeps "$1M" (the app's
    # guard), never "$1000K" — and never promoted twice ("$1B").
    (0.9994, "$999K"), (0.9995, "$1M"), (0.9996, "$1M"), (0.99996, "$1M"), (-0.9994, "$-999K"),
    (-0.9996, "$-1M"), (0.0009996, "$1K"), (0.0009994, "$999"), (0.4, "$400K"),
    # $1M and up is `formatMillions`' own "%.0fM" / "%.1fB" / "%.2fT", which the app does NOT
    # promote: 999.6 prints "$1000M" there too.
    (999.4, "$999M"), (999.6, "$1000M"), (1000.0, "$1.0B"), (999_999.0, "$1000.0B"),
    (1_000_000.0, "$1.00T"),
])
def test_engine_amounts_never_double_promote(value, want):
    assert svc._fmt_engine_millions(value, "$") == want


# ── Swift guards for task 1 ─────────────────────────────────────────────────────────────────

def _check_compact_string(code: str) -> None:
    body = _ws(_body(code, "static func string(_ value: Double) -> String"))
    arms = [
        "if magnitude >= 1_000_000_000_000 || roundsToNextTier(magnitude, unit: 1_000_000_000) "
        "{ return sign + scaled(magnitude / 1_000_000_000_000) + \"T\" }",
        "if magnitude >= 1_000_000_000 || roundsToNextTier(magnitude, unit: 1_000_000) "
        "{ return sign + scaled(magnitude / 1_000_000_000) + \"B\" }",
        "if magnitude >= 1_000_000 || roundsToNextTier(magnitude, unit: 1_000) "
        "{ return sign + scaled(magnitude / 1_000_000) + \"M\" }",
        "if magnitude >= 1_000 || roundsToNextTier(magnitude, unit: 1) "
        "{ return sign + scaled(magnitude / 1_000) + \"K\" }",
        "return sign + scaled(magnitude)",
    ]
    at = [body.find(a) for a in arms]
    assert -1 not in at, [a for a, i in zip(arms, at) if i == -1]
    assert at == sorted(at), "the tiers must be tried T, B, M, K, then the plain value"
    assert "guard value.isFinite else { return \"—\" }" in body
    assert "let sign = value < 0 ? \"-\" : \"\"" in body


def _check_rounds_to_next_tier(code: str) -> None:
    body = _ws(_body(code, "private static func roundsToNextTier("))
    assert body == "(magnitude / unit).rounded() >= 1_000", body


def _check_scaled(code: str) -> None:
    body = _ws(_body(code, "private static func scaled(_ v: Double) -> String"))
    assert "if v >= 10 { return String(format: \"%.0f\", v) }" in body
    assert "let oneDecimal = (v * 10).rounded() / 10" in body


def test_swift_compact_number_format_is_what_the_pdf_ports():
    code = _code(_COMPACT)
    _check_compact_string(code)
    _check_rounds_to_next_tier(code)
    _check_scaled(code)


@pytest.mark.parametrize("check, old, new", [
    (_check_compact_string, "roundsToNextTier(magnitude, unit: 1_000_000)",
     "roundsToNextTier(magnitude, unit: 1_000_000_000)"),
    (_check_compact_string, "|| roundsToNextTier(magnitude, unit: 1) {", "{"),
    (_check_rounds_to_next_tier, ".rounded() >= 1_000", ".rounded() > 1_000"),
    (_check_rounds_to_next_tier, "(magnitude / unit).rounded()", "floor(magnitude / unit)"),
    (_check_scaled, "(v * 10).rounded() / 10", "(v * 10) / 10"),
])
def test_mutant_swift_compact_guards_fail(check, old, new):
    _mutation_fails(check, _code(_COMPACT), old, new)


def _check_engine_guard(code: str) -> None:
    body = _ws(_body(code, "private func formatMillions(_ value: Double) -> String"))
    assert ("if abs(value) < 1, (abs(value) * 1_000).rounded() < 1_000 { return prefix + "
            "CompactNumberFormat.string(value * 1_000_000) }") in body


def test_swift_engine_sub_million_guard_is_what_the_pdf_ports():
    _mutation_fails(_check_engine_guard, _code(_ENGINE_MODELS),
                    "(abs(value) * 1_000).rounded() < 1_000", "abs(value) < 1")


# ═══ task-2 growth notes ══════════════════════════════════════════════════════════════════════

def _series(*rows) -> list[dict]:
    return [{"period": p, "value": v, "yoy_change_percent": y, "sector_average_yoy": s}
            for p, v, y, s in rows]


_NO_PEER = _series(("2023", 50e9, None, None), ("2024", 53e9, 6.0, None),
                   ("2025", 57e9, 7.5, None))
_WITH_PEER = _series(("2023", 50e9, None, 4.0), ("2024", 53e9, 6.0, 4.5),
                     ("2025", 57e9, 7.5, None))


def _ctx(series=None, engine_currency=None, **gc) -> dict:
    doc: dict = {"growth_chart": {"revenue_annual": _NO_PEER if series is None else series, **gc}}
    if engine_currency is not None:
        doc["revenue_engine"] = {"reporting_currency": engine_currency, "segments": []}
    return build_context(doc)


@pytest.mark.parametrize("raw, want", [
    (None, []), ("quarterly_income", []), ({"quarterly_income": 1}, []), (42, []), (True, []),
    ([], []), ([1, None, True, 2.5, {"a": 1}, ["benchmarks"]], []),
    (["benchmarks", 7, "quarterly_income"], ["benchmarks", "quarterly_income"]),
    ([" profile", "Benchmarks", ""], [" profile", "Benchmarks", ""]),
])
def test_degraded_reasons_are_the_string_entries_of_a_list(raw, want):
    assert svc._degraded_reasons(raw) == want


@pytest.mark.parametrize("degraded, lost", [
    ([], False), (None, False), ("annual_income", False), ({"annual_income": True}, False),
    (["profile"], False), (["benchmarks"], False),
    (["no_metrics", "cash_flow_row", "cash_flow_statement_missing", "profile", "benchmarks"],
     False),
    (["quarterly_income"], True), (["annual_income"], True), (["annual_cashflow"], True),
    (["profile", "quarterly_income"], True), (["some_new_leg"], True),
    # Compared exactly, as the app's `Set<String>.contains` does.
    (["Benchmarks"], True), ([" profile"], True), ([""], True),
    ([7, None, True], False), ([7, "quarterly_income"], True),
])
def test_the_lost_data_note(degraded, lost):
    ctx = _ctx(degraded=degraded)
    assert ctx["growth_notes"]["lost_data"] == (_LOST if lost else "")
    html = render_html(ctx)
    assert (_LOST.replace("'", "&#39;") in html) is lost


@pytest.mark.parametrize("series, degraded, note", [
    (_NO_PEER, ["benchmarks"], True),
    (_WITH_PEER, ["benchmarks"], False),            # a drawn peer line: no note under it
    (_NO_PEER, ["profile"], False),                  # the peer LOOKUP did not fail
    (_NO_PEER, [], False),
    (_NO_PEER, ["benchmarks", 3, None], True),
    (_NO_PEER, "benchmarks", False),                 # not a list: no reasons
    (_NO_PEER, ["Benchmarks"], False),               # exact match only
    # The only peer value sits on a row the chart skips (no value): no line is drawn, so the
    # legend names none and the note shows.
    (_series(("2023", None, None, 4.0), ("2024", 53e9, 6.0, None), ("2025", 57e9, 7.5, None)),
     ["benchmarks"], True),
    (_series(("2023", NAN, None, 4.0), ("2024", 53e9, 6.0, None), ("2025", 57e9, 7.5, None)),
     ["benchmarks"], True),
    (_series(("2024", 53e9, 6.0, INF), ("2025", 57e9, 7.5, NAN)), ["benchmarks"], True),
    (_series(("2024", 53e9, 6.0, 0.0), ("2025", 57e9, 7.5, None)), ["benchmarks"], False),
])
def test_the_peer_note(series, degraded, note):
    ctx = _ctx(series, degraded=degraded)
    assert (_PEER in ctx["growth_notes"]["after"]) is note
    html = render_html(ctx)
    assert (_PEER.replace("'", "&#39;") in html) is note
    # The legend's peer item and the note are never both shown, never both missing on a
    # failed lookup.
    assert ctx["growth_has_peer"] is not note or not ctx["growth_has_peer"]
    if "benchmarks" in svc._degraded_reasons(degraded):
        assert ctx["growth_has_peer"] is (not note)
    assert ("Sector Average" in html) is ctx["growth_has_peer"]


@pytest.mark.parametrize("growth_cur, engine_cur, want", [
    ("TWD", None, "TWD"), (" twd ", None, "TWD"), ("Twd", "JPY", "TWD"),
    ("USD", None, None), ("usd", "TWD", None),          # the payload's own code wins
    (None, "JPY", "JPY"), ("", "eur", "EUR"), ("   ", " gbp ", "GBP"),
    (42, "TWD", "TWD"), (True, "TWD", "TWD"), ({"c": "TWD"}, "CHF", "CHF"),
    ("US$", "TWD", "TWD"), ("USDT", "TWD", "TWD"), ("ÜSD", None, None), ("N/A", None, None),
    (None, None, None), (None, "usd", None), (None, 7, None), (None, "", None),
])
def test_the_currency_caption_and_its_fallback_chain(growth_cur, engine_cur, want):
    gc: dict = {} if growth_cur is None else {"reporting_currency": growth_cur}
    ctx = _ctx(engine_currency=engine_cur, **gc)
    caption = f"Figures in {want}, as reported, not converted" if want else None
    captions = [n for n in ctx["growth_notes"]["after"] if n.startswith("Figures in")]
    assert captions == ([caption] if caption else [])
    # The axis names the SAME currency as the caption: "TWD 57B" under "Figures in TWD".
    axis = re.findall(r'text-anchor="end" font-size="7"[^>]*>([^<]*)</text>', ctx["charts"]["growth"])
    assert axis and all(t.startswith(f"{want} " if want else "$") for t in axis if t != "0"), axis


def test_an_engine_that_is_not_a_dict_is_no_fallback():
    for engine in ("TWD", ["TWD"], 5, None):
        ctx = build_context({"growth_chart": {"revenue_annual": _NO_PEER},
                             "revenue_engine": engine})
        assert ctx["growth_notes"]["after"] == []


def test_the_notes_follow_the_apps_order():
    ctx = _ctx(degraded=["benchmarks", "quarterly_income"], reporting_currency="TWD")
    assert ctx["growth_notes"] == {
        "lost_data": _LOST,
        "after": ["Figures in TWD, as reported, not converted", _PEER],
    }
    html = render_html(ctx)
    block = html[html.index("Growth — Annual"):]
    block = block[:block.index("Future Forecast")]
    i_lost = block.index("couldn&#39;t be loaded for this report.")
    i_chart = block.index('<div class="chart-wrap">')
    i_legend = block.index('<div class="chart-legend">')
    i_cur = block.index("Figures in TWD, as reported, not converted")
    i_peer = block.index("Peer comparison couldn&#39;t be loaded")
    assert i_lost < i_chart < i_legend < i_cur < i_peer
    # The app's muted caption style, the PDF's `caption-note`.
    for text in ("Some of this chart&#39;s data", "Figures in TWD", "Peer comparison"):
        assert re.search(rf'<div class="caption-note">{text}', block), text


def test_a_complete_usd_report_shows_no_note():
    ctx = _ctx(_WITH_PEER, engine_currency="USD", degraded=[], reporting_currency="USD")
    assert ctx["growth_notes"] == {"lost_data": "", "after": []}
    html = render_html(ctx)
    for word in ("couldn&#39;t be loaded", "Figures in", "Six-month"):
        assert word not in html


def _growth_block(html: str) -> str:
    """The Fundamentals growth block: from its title to the Future Forecast bar ("" if none)."""
    if "Growth — Annual" not in html:
        return ""
    block = html[html.index("Growth — Annual"):]
    return block[:block.index("Future Forecast")]


def test_no_chart_and_nothing_lost_means_no_block():
    """Under two charted periods with a complete payload: no block, no note (as before)."""
    ctx = _ctx(_series(("2025", 57e9, 7.5, None)), degraded=["benchmarks"],
               reporting_currency="TWD")
    assert ctx["charts"]["growth"] == "" and ctx["growth_notes"]["lost_data"] == ""
    html = render_html(ctx)
    assert _growth_block(html) == ""
    assert "couldn&#39;t be loaded" not in html and "Figures in TWD" not in html


# WAVE2E-R1 (review 2026-12-22): a frozen chart that lost the annual income leg has NO revenue
# series (`_narrow_growth_chart` empties it), so the block vanished while the app's sheet still
# opens on another metric with the lost-data note. Now the title and that note print, alone.
@pytest.mark.parametrize("series, degraded", [
    ([], ["annual_income"]),
    ([], ["annual_income", "benchmarks"]),
    (_series(("2025", 57e9, 7.5, None)), ["quarterly_income", "benchmarks"]),
    (_series(("2024", None, 6.0, 4.0), ("2025", NAN, 7.5, 4.5)), ["annual_income"]),
    ("x", ["annual_income"]), (None, ["some_new_leg"]),
])
def test_a_lost_series_still_prints_the_title_and_the_lost_note(series, degraded):
    doc = {"growth_chart": {"revenue_annual": series, "degraded": degraded,
                            "reporting_currency": "TWD"}}
    ctx = build_context(doc)
    assert ctx["charts"]["growth"] == ""
    assert ctx["growth_notes"]["lost_data"] == _LOST
    block = _growth_block(render_html(ctx))
    assert block.startswith("Growth — Annual")
    assert block.count('<div class="caption-note">') == 1
    assert '<div class="caption-note">Some of this chart&#39;s data couldn&#39;t be loaded' in block
    # No figures, so nothing to name: no currency caption, no peer note, no chart, no legend.
    for absent in ("Figures in", "Peer comparison", "chart-wrap", "chart-legend", "<svg"):
        assert absent not in block, absent


@pytest.mark.parametrize("degraded", [[], ["benchmarks"], ["profile"], "annual_income", None,
                                      [7, None]])
def test_a_missing_series_with_nothing_lost_prints_nothing(degraded):
    ctx = build_context({"growth_chart": {"revenue_annual": [], "degraded": degraded}})
    assert _growth_block(render_html(ctx)) == ""


def test_a_template_without_growth_notes_and_no_chart_still_renders():
    ctx = build_context({"growth_chart": {"revenue_annual": [], "degraded": ["annual_income"]}})
    del ctx["growth_notes"]
    assert _growth_block(render_html(ctx)) == ""


def test_mutant_template_without_the_no_chart_branch_drops_the_note():
    src = svc._env().loader.get_source(svc._env(), "report.html")[0]
    old = "{% elif gn.lost_data %}"
    assert src.count(old) == 1
    ctx = build_context({"growth_chart": {"revenue_annual": [], "degraded": ["annual_income"]}})
    mutant = svc._env().from_string(src.replace(old, "{% elif False %}", 1)).render(**ctx)
    assert _growth_block(mutant) == "" and _growth_block(render_html(ctx)) != ""


@pytest.mark.parametrize("growth_chart", [None, "x", 5, [], {"revenue_annual": "x"},
                                          {"revenue_annual": [None, "x", 3]}])
def test_a_malformed_growth_chart_never_fails(growth_chart):
    ctx = build_context({"growth_chart": growth_chart})
    assert ctx["growth_notes"] == {"lost_data": "", "after": []}
    render_html(ctx)


def test_a_template_without_growth_notes_still_renders():
    ctx = _ctx(degraded=["quarterly_income"])
    del ctx["growth_notes"]
    html = render_html(ctx)
    assert "Growth — Annual" in html and "couldn&#39;t be loaded" not in html


# ── Six-month periods: never on the series the PDF draws ─────────────────────────────────────

def _half_year_rows() -> list[dict]:
    return [{"date": d, "period": p, "fiscalYear": y, "revenue": r, "reportedCurrency": "AUD"}
            for d, p, y, r in [("2023-06-30", "Q2", "2023", 10.0), ("2023-12-31", "Q4", "2023", 11.0),
                               ("2024-06-30", "Q2", "2024", 12.0), ("2024-12-31", "Q4", "2024", 13.0),
                               ("2025-06-30", "Q2", "2025", 14.0), ("2025-12-31", "Q4", "2025", 15.0)]]


def test_an_annual_growth_series_never_carries_a_six_month_point():
    # Positive control: the same half-year filer's QUARTERLY series is marked.
    assert any(p["covers_six_months"] is True
               for p in _compute_growth_points(_half_year_rows(), "revenue", True))
    annual = _compute_growth_points(_half_year_rows(), "revenue", False)
    assert annual and all(p["covers_six_months"] is None for p in annual)


def test_a_six_month_quarterly_series_adds_no_caption_to_the_annual_chart():
    ctx = _ctx(revenue_quarterly=[{"period": "Q2 '25", "value": 1e9, "covers_six_months": True}])
    assert "Six-month" not in render_html(ctx)


def test_the_pdf_draws_no_profitability_chart():
    """Nothing to mirror from ProfitabilityChartSheet's notes: the PDF reads no profit_power."""
    src = inspect.getsource(svc)
    tpl = svc._env().loader.get_source(svc._env(), "report.html")[0]
    assert "profit_power" not in src and "profit_power" not in tpl
    assert "profitab" not in tpl.lower()


# ── Python mutants: each note rule is load-bearing ──────────────────────────────────────────

@pytest.mark.parametrize("old, new, probe", [
    ("and not shows_peer_line", "", lambda f: f({"degraded": ["benchmarks"]}, None, True)),
    ("currency != \"USD\"", "True", lambda f: f({}, "USD", False)),
    ("r not in _GROWTH_NON_DATA_LEG_REASONS", "r not in ()",
     lambda f: f({"degraded": ["profile"]}, None, False)),
])
def test_mutant_growth_notes_rules(old, new, probe):
    ns = _py_mutant(svc, "_growth_chart_notes", old, new)
    assert probe(ns["_growth_chart_notes"]) != probe(svc._growth_chart_notes)


def test_mutant_degraded_reasons_iterating_a_bare_string():
    ns = _py_mutant(svc, "_degraded_reasons", "if isinstance(raw, list) else []",
                    "if isinstance(raw, (list, str)) else []")
    assert ns["_degraded_reasons"]("ab") != svc._degraded_reasons("ab")


def test_mutant_currency_chain_order():
    ns = _py_mutant(svc, "_growth_currency_code",
                    "(currency_code(growth_chart.get(\"reporting_currency\"))\n"
                    "            or currency_code(engine.get(\"reporting_currency\")))",
                    "(currency_code(engine.get(\"reporting_currency\"))\n"
                    "            or currency_code(growth_chart.get(\"reporting_currency\")))")
    args = ({"reporting_currency": "USD"}, {"reporting_currency": "TWD"})
    assert ns["_growth_currency_code"](*args) != svc._growth_currency_code(*args) == "USD"


def test_mutant_template_without_the_lost_note_fails_the_render_check():
    src = svc._env().loader.get_source(svc._env(), "report.html")[0]
    old = '{% if gn.lost_data %}<div class="caption-note">{{ gn.lost_data }}</div>{% endif %}'
    assert src.count(old) == 1
    ctx = _ctx(degraded=["quarterly_income"])
    html = svc._env().from_string(src.replace(old, "", 1)).render(**ctx)
    assert "couldn&#39;t be loaded" not in html and "couldn&#39;t be loaded" in render_html(ctx)


# ── Swift guards for task 2 ─────────────────────────────────────────────────────────────────

def _check_sheet_notes(code: str) -> None:
    assert f'static let lostDataNote: String = "{_LOST}"' in code
    assert f'static let peerLostNote: String = "{_PEER}"' in code
    body = _ws(_body(code, "var body: some View"))
    i_lost = body.find("if lostData { reportNote(Self.lostDataNote) }")
    i_chart = body.find("GrowthChartView(dataPoints: series, peerWord: peerWord)")
    i_legend = body.find("legendAndDelta")
    i_notes = body.find("chartNotes")
    assert -1 not in (i_lost, i_chart, i_legend, i_notes)
    assert i_lost < i_chart < i_legend < i_notes, "lost note over the chart, the rest under it"
    notes = _ws(_body(code, "private var chartNotes: some View"))
    assert "growthData.currencyCaption(fallbackCurrency: fallbackCurrency)" in notes
    assert "let peerNote: Bool = peerLost && !showsPeerLine" in notes
    order = [notes.find("if let currency { reportNote(currency) }"),
             notes.find("if sixMonths { reportNote(GrowthSectionData.sixMonthPeriodsCaption) }"),
             notes.find("if peerNote { reportNote(Self.peerLostNote) }")]
    assert -1 not in order and order == sorted(order), order
    assert "growthData.hasSixMonthPeriods(for: selectedMetric, period: selectedPeriod)" in notes
    peer_line = _ws(_body(code, "private var showsPeerLine: Bool"))
    assert peer_line == "series.contains { $0.sectorAverageYoY != nil }", peer_line
    note = _ws(_body(code, "private func reportNote(_ text: String) -> some View"))
    assert ".font(AppTypography.caption)" in note and ".foregroundColor(AppColors.textMuted)" in note


@pytest.mark.parametrize("old, new", [
    ("Peer comparison couldn't be loaded", "Peer comparison could not be loaded"),
    ("let peerNote: Bool = peerLost && !showsPeerLine", "let peerNote: Bool = peerLost"),
    ("if lostData { reportNote(Self.lostDataNote) }", ""),
    ("series.contains { $0.sectorAverageYoY != nil }", "series.contains { $0.yoyChangePercent != nil }"),
    ("currencyCaption(fallbackCurrency: fallbackCurrency)", "currencyCaption()"),
])
def test_swift_growth_sheet_notes_are_what_the_pdf_ports(old, new):
    _mutation_fails(_check_sheet_notes, _code(_SHEET), old, new)


def _check_sheet_note_order(code: str) -> None:
    _check_sheet_notes(code)


def test_mutant_swift_sheet_note_order():
    code = _code(_SHEET)
    a = "if sixMonths { reportNote(GrowthSectionData.sixMonthPeriodsCaption) }"
    b = "if peerNote { reportNote(Self.peerLostNote) }"
    swapped = code.replace(a, "@@A@@", 1).replace(b, a, 1).replace("@@A@@", b, 1)
    _check_sheet_note_order(code)
    with pytest.raises(AssertionError):
        _check_sheet_note_order(swapped)


def _check_degraded_reasons(code: str) -> None:
    body = _body(code, "nonisolated enum FinancialsDegradedReasons")
    m = re.search(r"static let nonDataLegReasons: Set<String> = \[(.*?)\]", body, re.S)
    assert m, "nonDataLegReasons not found"
    swift_set = set(re.findall(r'"([^"]*)"', m.group(1)))
    assert swift_set == set(svc._GROWTH_NON_DATA_LEG_REASONS), swift_set
    assert f'static let peerLookupReason: String = "{svc._GROWTH_PEER_LOOKUP_REASON}"' in body
    legs = _ws(_body(body, "static func failedDataLegs(_ degraded: [String]?) -> [String]"))
    assert legs == "(degraded ?? []).filter { !nonDataLegReasons.contains($0) }", legs
    peer = _ws(_body(body, "static func peerLookupFailed(_ degraded: [String]?) -> Bool"))
    assert peer == "(degraded ?? []).contains(peerLookupReason)", peer


@pytest.mark.parametrize("old, new", [
    ('"no_metrics", ', ""),
    ('static let peerLookupReason: String = "benchmarks"',
     'static let peerLookupReason: String = "profile"'),
    ("filter { !nonDataLegReasons.contains($0) }", "filter { nonDataLegReasons.contains($0) }"),
])
def test_swift_degraded_reasons_are_what_the_pdf_ports(old, new):
    _mutation_fails(_check_degraded_reasons, _code(_DETAIL_MODELS), old, new)


def _call_args(code: str, opener: str) -> str:
    """The balanced argument list of the FIRST ``opener`` call (``opener`` ends in "("), string
    literals skipped — brace-binding for a call (WAVE2E-R3)."""
    i = code.find(opener)
    assert i != -1, f"guard is stale — {opener!r} not found"
    start = i + len(opener) - 1
    depth, in_str, j = 0, False, start
    while j < len(code):
        c = code[j]
        if in_str:
            if c == "\\":
                j += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return code[start + 1:j]
        j += 1
    raise AssertionError(f"unbalanced parentheses after {opener!r}")


_RESPONSE_MAP = "func toTickerReportData() -> TickerReportData"
_VIEW_ROUTER = ("private func deepDiveContent(for type: DeepDiveModuleType, "
                "report: TickerReportData) -> some View")
_SECTION = _IOS / "Views" / "Organisms" / "ReportFundamentalsSection.swift"


def _check_response_wiring(response: str) -> None:
    """Bound to the `TickerReportData(...)` that `toTickerReportData()` returns (WAVE2E-R3)."""
    args = _call_args(_body(response, _RESPONSE_MAP), "return TickerReportData(")
    assert ("growthChartLostData: !FinancialsDegradedReasons.failedDataLegs(growthChart?.degraded)"
            ".isEmpty") in args, args
    assert "growthChartPeerLost: FinancialsDegradedReasons.peerLookupFailed(growthChart?.degraded)" \
        in args


def _check_view_wiring(view: str) -> None:
    """Bound to the `.fundamentalsGrowth` arm's `ReportFundamentalsSection(...)` in the report's
    deep-dive router — the one the report screen shows."""
    router = _body(view, _VIEW_ROUTER)
    arm = router[router.index("case .fundamentalsGrowth:"):]
    args = _call_args(arm, "ReportFundamentalsSection(")
    for wire in ("growthChartLostData: report.growthChartLostData",
                 "growthChartPeerLost: report.growthChartPeerLost",
                 "growthCurrencyFallback: report.revenueEngine.reportingCurrency"):
        assert wire in args, wire


def _check_section_wiring(section: str) -> None:
    """…and the section hands all three to the Growth card's sheet."""
    body = _body(section, "var body: some View")
    growth = body[body.index('if card.title == "Growth", let growthData {'):]
    args = _call_args(growth, "GrowthChartSheet(")
    for wire in ("fallbackCurrency: growthCurrencyFallback", "lostData: growthChartLostData",
                 "peerLost: growthChartPeerLost"):
        assert wire in args, wire


def _check_report_wiring(response: str, view: str) -> None:
    _check_response_wiring(response)
    _check_view_wiring(view)


def test_swift_report_wiring_is_what_the_pdf_ports():
    response, view = _code(_REPORT_RESPONSE), _code(_REPORT_VIEW)
    _check_report_wiring(response, view)
    for old, new in [("failedDataLegs(growthChart?.degraded)", "failedDataLegs(profitPower?.degraded)"),
                     ("peerLookupFailed(growthChart?.degraded)", "peerLookupFailed(nil)")]:
        assert old in response
        with pytest.raises(AssertionError):
            _check_report_wiring(response.replace(old, new, 1), view)
    old = "growthCurrencyFallback: report.revenueEngine.reportingCurrency"
    with pytest.raises(AssertionError):
        _check_report_wiring(response, view.replace(old, "growthCurrencyFallback: nil", 1))


_DECOY = ' struct Decoy { func f() { _ = TickerReportData( {}) } } '


@pytest.mark.parametrize("check, path, old, new", [
    (_check_response_wiring, _REPORT_RESPONSE,
     "growthChartLostData: !FinancialsDegradedReasons.failedDataLegs(growthChart?.degraded).isEmpty,",
     "growthChartLostData: false,"),
    (_check_response_wiring, _REPORT_RESPONSE,
     "growthChartPeerLost: FinancialsDegradedReasons.peerLookupFailed(growthChart?.degraded),",
     "growthChartPeerLost: false,"),
    (_check_view_wiring, _REPORT_VIEW, "growthChartLostData: report.growthChartLostData,", ""),
    (_check_view_wiring, _REPORT_VIEW,
     "growthCurrencyFallback: report.revenueEngine.reportingCurrency", "growthCurrencyFallback: nil"),
    (_check_section_wiring, _SECTION, "fallbackCurrency: growthCurrencyFallback,", ""),
    (_check_section_wiring, _SECTION, "peerLost: growthChartPeerLost", "peerLost: false"),
])
def test_the_wiring_guards_are_bound_to_their_declaration(check, path, old, new):
    """Each guard fails when its line leaves the bound call EVEN THOUGH the original text is
    still in the file (appended in a decoy type): a whole-file scan would have passed."""
    code = _code(path)
    check(code)
    assert code.count(old) >= 1, old
    mutated = code.replace(old, new, 1) + _DECOY.replace("{}", old)
    assert old in mutated
    with pytest.raises(AssertionError):
        check(mutated)


def _check_currency_caption(code: str) -> None:
    body = _ws(_body(code, "func currencyCaption(fallbackCurrency: String? = nil) -> String?"))
    assert ("let code: String? = ReportRevenueEngineData.currencyCode(reportingCurrency) ?? "
            "ReportRevenueEngineData.currencyCode(fallbackCurrency)") in body, body
    assert 'guard let code, code != "USD" else { return nil }' in body
    assert 'return "Figures in \\(code), as reported, not converted"' in body
    six = _ws(_body(code, "func hasSixMonthPeriods(for metric: GrowthMetricType"))
    assert six == "dataPoints(for: metric, period: period).contains { $0.coversSixMonths }", six


@pytest.mark.parametrize("old, new", [
    ("currencyCode(reportingCurrency) ?? ReportRevenueEngineData.currencyCode(fallbackCurrency)",
     "currencyCode(fallbackCurrency) ?? ReportRevenueEngineData.currencyCode(reportingCurrency)"),
    ('code != "USD"', 'code != "EUR"'),
    ("as reported, not converted", "converted"),
])
def test_swift_currency_caption_is_what_the_pdf_ports(old, new):
    _mutation_fails(_check_currency_caption, _code(_GROWTH_MODELS), old, new)


def _check_currency_code(code: str) -> None:
    body = _ws(_body(code, "static func currencyCode(_ raw: String?) -> String?"))
    assert "trimmingCharacters(in: .whitespacesAndNewlines)" in body
    assert "scalars.count == 3, scalars.allSatisfy({ asciiLetters.contains($0) })" in body
    assert body.endswith("return trimmed.uppercased()"), body


def test_swift_currency_code_rule_is_the_backend_rule():
    _mutation_fails(_check_currency_code, _code(_ENGINE_MODELS),
                    "scalars.count == 3", "scalars.count >= 3")


# ═══ WAVE2E-R2: the growth chart's y axis is the app's `yTicks`, labelled by formatLargeNumber ═══
# The axis printed `_fmt_compact` at the domain's top / zero / bottom with no tier promotion: a
# series topping 892.83e9 drew "$1000.0B". The app's axis (GrowthChartView) labels ITS tick list
# with `formatLargeNumber` (CompactNumberFormat, so the promotion), each tick snapped to the
# precision its label prints.

_GROWTH_VIEW = _IOS / "Views" / "Molecules" / "GrowthChartView.swift"


def _axis_labels(svg: str) -> list[str]:
    return re.findall(r'text-anchor="end" font-size="7"[^>]*>([^<]*)</text>', svg)


def _growth_svg(values, prefix: str = "$", height: int = 184) -> str:
    return pc.growth_bars_line([{"label": str(2020 + i), "value": v, "yoy": None, "sector": None}
                                for i, v in enumerate(values)], prefix=prefix, height=height)


@pytest.mark.parametrize("values, prefix, want", [
    # Hand-derived from the app's rules (domain ×1.15; ends toward zero; thirds to nearest;
    # 24 pt of 220 between labels).
    ((500e9, 892.83e9), "$", ["$1T", "$685B", "$342B", "$0"]),          # the review's probe
    ((2.16e12, 2.89e12, 3.809e12), "TWD ", ["TWD 4.3T", "TWD 2.9T", "TWD 1.5T", "TWD 0"]),
    # The app's own loss-maker example: the hi-side thirds would crowd 11B, so only the low side
    # keeps its thirds; every label sits on a gridline.
    ((-23.7e9, 5e9, 10e9), "$", ["$11B", "$0", "-$9.1B", "-$18B", "-$27B"]),
    # Near-break-even EPS (the app's 0.02 / 0.03 example): cents, on the gridlines.
    ((0.01, 0.02, 0.04), "$", ["$0.04", "$0.03", "$0.02", "$0"]),
    # -2e8 × 1.15 is -229999999.99999997 in binary, so the end snaps to -229M (the app too).
    ((-1e8, -2e8), "$", ["$0", "-$77M", "-$153M", "-$229M"]),
    ((0.0, 0.0), "$", ["$0"]),                       # all zero: the baseline only (GROWTH-I-5)
    ((0.0, -0.0), "$", ["$0"]),
    ((5e-324, 5e-324), "$", ["$0"]),                 # sub-normal: snaps to 0, dropped
    ((-0.0067, -0.001), "$", ["$0"]),                # a sub-cent side: 2·lo/3 rounds OUTSIDE
    ((1e308, -1e308), "$", ["$0"]),                  # a span past the float range: [0]
    ((999.6e6, 999.7e6), "$", ["$1.1B", "$766M", "$383M", "$0"]),
    # 100 × 1.15 is 114.99999999999999 in binary: the top snaps toward zero to 114.99 (the app's
    # `(value * 100).rounded(.towardZero) / 100` on the same double).
    ((100.0, 100.0), "$", ["$114.99", "$76.67", "$38.33", "$0"]),
])
def test_the_growth_axis_is_the_apps_tick_list(values, prefix, want):
    svg = _growth_svg(values, prefix)
    assert _axis_labels(svg) == want
    assert not re.search(r"1000(\.0)?[KMBT]|nan|inf", svg, re.I)


def _ref_round(x: float, toward_zero: bool) -> float:
    """Swift `.rounded(.towardZero)` / `.rounded(.toNearestOrAwayFromZero)`, exact (Decimal)."""
    return float(Decimal(x).to_integral_value(rounding=ROUND_DOWN if toward_zero else ROUND_HALF_UP))


def _ref_snap(v: float, toward_zero: bool) -> float:
    if not math.isfinite(v):
        return v
    m = abs(v)
    if m < 1000:
        return _ref_round(v * 100, toward_zero) / 100
    unit = 1e12 if m >= 1e12 else 1e9 if m >= 1e9 else 1e6 if m >= 1e6 else 1e3
    step = unit if m / unit >= 10 else unit / 10
    return _ref_round(v / step, toward_zero) * step


def _ref_domain(values) -> tuple[float, float]:
    lo, hi = min(min(values), 0.0), max(max(values), 0.0)
    hi = hi * 1.15 if hi > 0 else hi
    lo = lo * 1.15 if lo < 0 else lo
    return (lo, lo + 1.0) if lo == hi else (lo, hi)


def _ref_ticks(values) -> list[float]:
    lo, hi = _ref_domain(values)
    span = hi - lo
    if all(v == 0 for v in values) or not (span > 0 and math.isfinite(span)):
        return [0.0]
    kept, cands = [0.0], []
    if hi > 0:
        cands.append(min(_ref_snap(hi, True), hi))
    if lo < 0:
        cands.append(max(_ref_snap(lo, True), lo))
    if hi > 0:
        cands += [_ref_snap(2 * hi / 3, False), _ref_snap(hi / 3, False)]
    if lo < 0:
        cands += [_ref_snap(lo / 3, False), _ref_snap(2 * lo / 3, False)]
    for c in cands:
        if math.isfinite(c) and lo <= c <= hi and all(
                abs(k - c) / span * 220.0 >= 24.0 for k in kept):
            kept.append(c)
    return sorted(kept, reverse=True)


def _ref_label(t: float, prefix: str) -> str:
    text = "0" if t == 0 else (
        "%.2f" % (_ref_round(t * 100, False) / 100 or 0.0) if abs(t) < 1000 else _ref_compact(t))
    return "-" + prefix + text[1:] if text.startswith("-") else prefix + text


def _sweep_series() -> list[tuple[float, ...]]:
    out: list[tuple[float, ...]] = []
    for unit in (0.01, 1.0, 1e3, 1e6, 1e9, 1e12):
        for top in (0.87, 0.8695, 0.869565, 0.9, 1.0, 3.0, 8.69, 8.7, 8.71, 869.56, 869.6, 999.6):
            for low in (0.0, -0.3, -1.0, -top):
                out.append((top * unit, top * unit * 0.5, low * unit))
                out.append((-top * unit, low * unit))
    return out


def test_the_growth_axis_agrees_with_an_independent_port_across_a_sweep():
    """Tick values (each gridline exactly at its tick) and labels, against a port that rounds
    with Decimal, never the module's own helpers."""
    pad_t, h = 16, 184 - 16 - 50
    for values in _sweep_series():
        lo, hi = _ref_domain(values)
        ticks = _ref_ticks(values)
        assert pc._growth_y_ticks(list(values), lo, hi) == ticks, values
        svg = _growth_svg(values)
        assert _axis_labels(svg) == [_ref_label(t, "$") for t in ticks], values
        grid = re.findall(r'<line x1="[\d.]+" y1="([\d.-]+)" x2', svg)[:len(ticks)]
        want = ["%.1f" % (pad_t + h * (1 - (t / 2 - lo / 2) / (hi / 2 - lo / 2))) for t in ticks]
        assert grid == want, values


def test_the_growth_domain_has_the_apps_headroom():
    """The tallest bar tops out at 1/1.15 of the plot (it was 1/1.12)."""
    svg = _growth_svg((50e9, 100e9))
    pad_t, h = 16, 184 - 16 - 50
    tops = [float(y) for y in re.findall(r'<rect x="[\d.]+" y="([\d.]+)"', svg)]
    assert min(tops) == pytest.approx(pad_t + h * (1 - 1 / 1.15), abs=0.051)


def test_a_flat_zero_series_has_no_made_up_scale():
    svg = _growth_svg((0.0, 0.0))
    assert _axis_labels(svg) == ["$0"] and "1.00" not in svg and "0.67" not in svg


@pytest.mark.parametrize("fn, old, new, probe", [
    ("_growth_y_ticks", ">= _GROWTH_APP_MIN_TICK_SPACING", ">= 0",
     lambda f: f([-23.7e9, 5e9, 10e9], *_ref_domain((-23.7e9, 5e9, 10e9)))),
    ("_growth_y_ticks", "candidates.append(min(snap(hi, True), hi))",
     "candidates.append(min(snap(hi, False), hi))",
     lambda f: f([2.16e12, 3.809e12], *_ref_domain((2.16e12, 3.809e12)))),
    ("_growth_y_ticks", "    if all(v == 0 for v in values):\n        return [0.0]\n", "",
     lambda f: f([0.0, 0.0], 0.0, 1.0)),
    ("_growth_y_ticks", "if not (math.isfinite(c) and lo <= c <= hi):", "if not math.isfinite(c):",
     lambda f: f([-0.0067, -0.001], *_ref_domain((-0.0067, -0.001)))),
    ("_growth_snap_to_label", "if magnitude < 1000:", "if magnitude < 1:",
     lambda f: f(15.37, False)),
    ("_growth_snap_to_label", "step = unit if magnitude / unit >= 10 else unit / 10",
     "step = unit", lambda f: f(4.38e12, True)),
    ("_growth_axis_label", 'text = "0" if tick == 0 else growth_value_label(tick)',
     "text = _fmt_compact(tick)", lambda f: f(892.83e9 * 1.15, "money", "$")),
])
def test_mutant_growth_axis_rules(fn, old, new, probe):
    ns = _py_mutant(pc, fn, old, new)
    assert probe(ns[fn]) != probe(getattr(pc, fn))


def test_mutant_growth_headroom_moves_the_top_tick():
    ns = _py_mutant(pc, "growth_bars_line", "hi *= _GROWTH_HEADROOM", "hi *= 1.12")
    items = [{"label": str(i), "value": v} for i, v in enumerate((2.16e12, 3.809e12))]
    assert _axis_labels(ns["growth_bars_line"](items))[0] == "$4.2T"
    assert _axis_labels(pc.growth_bars_line(items))[0] == "$4.3T"


def _check_growth_axis(code: str) -> None:
    assert "private let chartHeight: CGFloat = 220" in code
    assert "private let minTickSpacing: CGFloat = 24" in code
    assert float(pc._GROWTH_APP_CHART_HEIGHT) == 220 and float(pc._GROWTH_APP_MIN_TICK_SPACING) == 24
    dom = _body(code, "private var yDomain: ClosedRange<Double>")
    steps = ["var lo = Swift.min(barValues.min() ?? 0, 0)", "var hi = Swift.max(barValues.max() ?? 1, 0)",
             "if hi > 0 { hi *= 1.15 }", "if lo < 0 { lo *= 1.15 }", "if lo == hi { hi = lo + 1 }",
             "return lo...hi"]
    at = [dom.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), (steps, at)
    assert pc._GROWTH_HEADROOM == 1.15
    ticks = _body(code, "private var yTicks: [Double]")
    rules = [
        "if barValues.allSatisfy({ $0 == 0 }) { return [0] }",
        "let hi = yDomain.upperBound, lo = yDomain.lowerBound",
        "let span = hi - lo",
        "guard span > 0, span.isFinite else { return [0] }",
        "let plotHeight = Double(chartHeight)",
        "let minGap = Double(minTickSpacing)",
        "var ticks: [Double] = [0]",
        "if hi > 0 { candidates.append(Swift.min(snapToLabel(hi, .towardZero), hi)) }",
        "if lo < 0 { candidates.append(Swift.max(snapToLabel(lo, .towardZero), lo)) }",
        "if hi > 0 { candidates += [ snapToLabel(2 * hi / 3, .toNearestOrAwayFromZero), "
        "snapToLabel(hi / 3, .toNearestOrAwayFromZero), ] }",
        "if lo < 0 { candidates += [ snapToLabel(lo / 3, .toNearestOrAwayFromZero), "
        "snapToLabel(2 * lo / 3, .toNearestOrAwayFromZero), ] }",
        "for candidate in candidates where candidate.isFinite && candidate >= lo && candidate <= hi {",
        "let clearsAll = ticks.allSatisfy { kept in abs(kept - candidate) / span * plotHeight >= minGap }",
        "if clearsAll { ticks.append(candidate) }",
        "return ticks.sorted(by: >)",
    ]
    at = [ticks.find(r) for r in rules]
    assert -1 not in at, [r for r, i in zip(rules, at) if i == -1]
    assert at == sorted(at), "the app's order"
    snap = _body(code, "private func snapToLabel(_ value: Double, _ rule: FloatingPointRoundingRule) -> Double")
    rules = [
        "guard value.isFinite else { return value }",
        "let magnitude = abs(value)",
        "if magnitude < 1_000 { return (value * 100).rounded(rule) / 100 }",
        "if magnitude >= 1_000_000_000_000 { unit = 1_000_000_000_000 } "
        "else if magnitude >= 1_000_000_000 { unit = 1_000_000_000 } "
        "else if magnitude >= 1_000_000 { unit = 1_000_000 } else { unit = 1_000 }",
        "let step: Double = magnitude / unit >= 10 ? unit : unit / 10",
        "return (value / step).rounded(rule) * step",
    ]
    at = [snap.find(r) for r in rules]
    assert -1 not in at and at == sorted(at), [r for r, i in zip(rules, at) if i == -1]
    labels = _body(code, "private var barYAxisLabels: some View")
    assert "let ticks: [Double] = yTicks" in labels
    assert 'Text(tick == 0 ? "0" : formatLargeNumber(tick))' in labels
    assert _ws(_body(code, "private var gridValues: [Double]")) == "yTicks"
    fmt = _body(code, "private func formatLargeNumber(_ number: Double) -> String")
    assert "return CompactNumberFormat.string(number)" in fmt


def test_swift_growth_axis_is_what_the_pdf_ports():
    _check_growth_axis(_code(_GROWTH_VIEW))


@pytest.mark.parametrize("old, new", [
    ("if hi > 0 { hi *= 1.15 }", "if hi > 0 { hi *= 1.12 }"),
    ("private let minTickSpacing: CGFloat = 24", "private let minTickSpacing: CGFloat = 20"),
    ("candidates.append(Swift.min(snapToLabel(hi, .towardZero), hi))",
     "candidates.append(snapToLabel(hi, .towardZero))"),
    ("snapToLabel(hi / 3, .toNearestOrAwayFromZero)", "snapToLabel(hi / 3, .towardZero)"),
    ("if barValues.allSatisfy({ $0 == 0 }) { return [0] }", ""),
    ("let step: Double = magnitude / unit >= 10 ? unit : unit / 10", "let step: Double = unit"),
    ('Text(tick == 0 ? "0" : formatLargeNumber(tick))', "Text(formatLargeNumber(tick))"),
    ("abs(kept - candidate) / span * plotHeight >= minGap", "abs(kept - candidate) >= minGap"),
])
def test_mutant_swift_growth_axis_guards_fail(old, new):
    _mutation_fails(_check_growth_axis, _code(_GROWTH_VIEW), old, new)


# ── A real WeasyPrint render: the notes are in the PDF, in the app's order ───────────────────

@_needs_render
def test_a_real_pdf_carries_the_growth_notes_in_order():
    import fitz

    doc = _pdf_render._sample()
    doc["growth_chart"] = {
        "revenue_annual": _series(("2023", 1.62e12, None, None), ("2024", 2.16e12, 33.9, None),
                                  ("2025", 2.89e12, 33.6, None)),
        "degraded": ["quarterly_income", "benchmarks"],
    }
    doc["revenue_engine"] = {"reporting_currency": "twd", "segments": []}
    pdf_bytes = svc.render_pdf_bytes(render_html(build_context(doc)))
    assert pdf_bytes[:5] == b"%PDF-"
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
        hits = {}
        for needle in ("Revenue Growth — Annual", _LOST,
                       "Figures in TWD, as reported, not converted", _PEER):
            boxes = [(n, page.search_for(needle)) for n, page in enumerate(pdf)]
            boxes = [(n, r) for n, rs in boxes for r in rs]
            assert len(boxes) == 1, (needle, boxes)
            hits[needle] = boxes[0]
    flat = re.sub(r"\s+", " ", text)
    at = [flat.find(s) for s in ("Revenue Growth — Annual", _LOST,
                                 "Figures in TWD, as reported, not converted", _PEER)]
    assert -1 not in at and at == sorted(at), at
    # Over the chart and under it: the lost note sits ABOVE the currency caption by the chart's
    # height, on the same page (the block never splits).
    (p_lost, r_lost), (p_cur, r_cur) = hits[_LOST], hits["Figures in TWD, as reported, not converted"]
    assert p_lost == p_cur and r_cur.y0 - r_lost.y1 > 100
    # The values in the row are the app's compact tiers; the axis names the caption's currency.
    assert "1.6T" in flat and "2.2T" in flat and "TWD" in flat
    assert not re.search(r"\b(nan|inf)\b", flat, re.I)


def _render_text(doc: dict) -> tuple[str, list]:
    import fitz

    pdf_bytes = svc.render_pdf_bytes(render_html(build_context(doc)))
    assert pdf_bytes[:5] == b"%PDF-"
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        text = re.sub(r"\s+", " ", "\n".join(page.get_text() for page in pdf))
        hits = [(n, r) for n, page in enumerate(pdf) for r in page.search_for(_LOST)]
    return text, hits


@_needs_render
def test_a_real_pdf_names_a_lost_revenue_series():
    """WAVE2E-R1: the frozen chart lost its annual income leg (no revenue series at all). The PDF
    keeps the block's title and the lost-data note, and names no currency or peer comparison."""
    doc = _pdf_render._sample()
    doc["growth_chart"] = {"revenue_annual": [], "degraded": ["annual_income", "benchmarks"],
                           "reporting_currency": "TWD"}
    text, hits = _render_text(doc)
    assert len(hits) == 1, hits
    i_title, i_note = text.find("Revenue Growth — Annual"), text.find(_LOST)
    assert -1 < i_title < i_note
    assert "Figures in TWD" not in text and "Peer comparison" not in text


@_needs_render
def test_a_real_pdf_axis_never_prints_1000_of_a_unit():
    """WAVE2E-R2: the review's probe (a top bar of 892.83e9) drew "$1000.0B" on the axis."""
    doc = _pdf_render._sample()
    doc["growth_chart"] = {"revenue_annual": _series(("2024", 500e9, None, None),
                                                     ("2025", 892.83e9, 78.6, None))}
    doc.pop("revenue_engine", None)
    text, hits = _render_text(doc)
    assert not hits
    assert not re.search(r"1000(\.0)?\s?[KMBT]\b", text), "a tier the app would promote"
    for label in ("$1T", "$685B", "$342B", "893B"):
        assert label in text, label
