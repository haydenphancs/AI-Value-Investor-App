"""The Detailed Analysis PDF says "two currencies" where the app does (2026-12-22).

A filer under four quarters past a change of reporting currency charts amounts in TWO
currencies. The report carries `currency_mixed` on its capital allocation block
(`insider_data.capital_allocation`) and on its frozen Growth chart (`growth_chart`, growth
payload v11). The app then:

* prints the capital amounts with NO symbol ("130B", "0") and the note "Amounts reported in two
  currencies" under the strip, over the chart (`SignalOfConfidenceFormat.inCurrency(mixed:)`,
  `ReportInsiderSection.capitalAllocationCard`);
* captions the Growth chart "Figures in two currencies, as reported, not converted", never with
  the report's Revenue Engine code (`GrowthSectionData.currencyCaption` checks `currencyMixed`
  first).

The PDF (`pdf_report_service.build_context` + `templates/pdf/report.html`) did neither: on both
charts it took the Revenue Engine's code, which is the OLDER currency for the newest bars. It
now ports the app's rule:

* capital: `ca_prefix` is "" (no symbol on the buyback cell or the chart's axis), and the note
  prints under the strip; never the engine's code;
* growth: no code (never the engine's), no symbol on the axis, the app's two-currency caption;
* the flag absent (every report stored before the field), False, or anything but a JSON
  `true`: exactly as before.

"No symbol" is defined as the app defines it: the US-dollar text with every "$" removed. So the
main checks compare a mixed report with the same report in US dollars.

No Swift is compiled. The parity guards strip comments, bind to their declaration's braces and
run against mutated copies of the source in the test itself; the Python and template mutants are
recompiled from source in memory, never written to a repo file (testing.md §3).
"""
from __future__ import annotations

import copy
import inspect
import json
import re
import textwrap
from pathlib import Path
from typing import Callable, List, Tuple

import pytest

from app.schemas.growth import GROWTH_CHAT_ONLY_SERIES, GrowthResponse
from app.schemas.ticker_report import CapitalAllocationResponse
from app.services import pdf_report_service as svc
from app.services import pdf_signals_format as signals_fmt
from app.services.agents import ticker_report_data_collector as tcoll
from app.services.pdf_report_service import build_context, render_html
from tests import test_report_statement_currency_2026_12_20 as rsc
from tests import test_soc_deepcheck as socd
from tests.test_ios_financials_profitsoc_2026_12_21 import (
    _IOS,
    _block,
    _norm,
    _strip_swift_comments,
)

_NOTE = "Amounts reported in two currencies"
_CAPTION = "Figures in two currencies, as reported, not converted"
_CODES = ("USD", "TWD", "JPY", "GBP", "EUR")
# A y-axis tick label in either chart (`axed_bars`, `growth_bars_line`).
_AXIS = re.compile(r'text-anchor="end" font-size="7"[^>]*>([^<]*)</text>')
_ABSENT = object()  # the key is not in the stored report at all

_SOC_MODELS = _IOS / "Models" / "SignalOfConfidenceModels.swift"
_GROWTH_MODELS = _IOS / "Models" / "GrowthModels.swift"
_INSIDER = _IOS / "Views" / "Organisms" / "ReportInsiderSection.swift"


# ── fixtures ────────────────────────────────────────────────────────────────────────────────

def _cap(**over) -> dict:
    """A stored report's capital block: three quarters in millions of the statements' currency,
    the newest buying back 130,000M. Yields unknown, as on every mixed build."""
    points = [{"period": p, "dividend_amount": 5_000.0, "buyback_amount": b,
               "shares_outstanding": 25_900.0, "cash_flow_reported": True}
              for p, b in (("Q2 2025", 0.0), ("Q3 2025", 20_000.0), ("Q4 2025", 130_000.0))]
    return {"data_points": points, "yields_known": False, "dividend_yield": None,
            "share_count_change": 0.1, **over}


def _series(*rows) -> list[dict]:
    return [{"period": p, "value": v, "yoy_change_percent": y, "sector_average_yoy": None}
            for p, v, y in rows]


_ANNUAL = _series(("2023", 2.16e12, None), ("2024", 2.89e12, 33.9), ("2025", 3.81e12, 31.6))


def _engine(code) -> dict:
    return {} if code is _ABSENT else {"revenue_engine": {"reporting_currency": code,
                                                          "segments": []}}


def _doc(cap=None, growth=None, engine=_ABSENT) -> dict:
    doc: dict = dict(_engine(engine))
    if cap is not None:
        doc["insider_data"] = {"capital_allocation": cap}
    if growth is not None:
        doc["growth_chart"] = {"revenue_annual": _ANNUAL, **growth}
    return doc


def _mixed_doc(engine="TWD") -> dict:
    return _doc(_cap(currency_mixed=True), {"currency_mixed": True}, engine)


def _usd_doc() -> dict:
    return _doc(_cap(reporting_currency="USD"), {"reporting_currency": "USD"}, "USD")


def _cells(ctx: dict) -> List[Tuple[str, str, str]]:
    return [(c["label"], c["value"], c["color"]) for c in ctx["insider"]["ca_cells"]]


def _check_mixed_report(ctx: dict, usd: dict) -> None:
    """A mixed report prints the US-dollar report with every "$" removed (the app's
    `inCurrency(mixed: true)`), the capital note, and the growth chart's two-currency caption."""
    assert _cells(ctx) == [(k, v.replace("$", ""), c) for k, v, c in _cells(usd)]
    assert ctx["charts"]["capital_returned"] == usd["charts"]["capital_returned"].replace("$", "")
    assert ctx["insider"]["ca_currency_note"] == _NOTE
    assert ctx["growth_notes"]["after"] == [_CAPTION]
    assert ctx["charts"]["growth"] == usd["charts"]["growth"].replace("$", "")
    for svg in (ctx["charts"]["capital_returned"], ctx["charts"]["growth"]):
        assert svg and "$" not in svg and not any(code in svg for code in _CODES)


def _view(ctx: dict) -> tuple:
    return (tuple(_cells(ctx)), ctx["insider"]["ca_currency_note"],
            ctx["charts"]["capital_returned"], tuple(ctx["growth_notes"]["after"]),
            ctx["charts"]["growth"])


def _check_flag_ignored(build: Callable[[dict], dict]) -> None:
    """Only a JSON `true` means mixed (the app's `currencyMixed ?? false` on a `Bool?`): any
    other stored value prints exactly what a report without the key prints."""
    def doc(flag) -> dict:
        over = {} if flag is _ABSENT else {"currency_mixed": flag}
        return _doc(_cap(reporting_currency="TWD", **over),
                    {"reporting_currency": "TWD", **over}, "TWD")
    today = _view(build(doc(_ABSENT)))
    for flag in (None, False, "true", "True", 1, 1.0, [True], {"mixed": True}, 0):
        assert _view(build(doc(flag))) == today, flag


# ═══ the report as a whole ═══════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("engine", [_ABSENT, None, "TWD", "USD", " jpy "])
def test_a_mixed_report_is_the_dollar_report_without_its_symbol(engine):
    """Whatever the Revenue Engine names (its code is the OLDER currency for the newest bars)."""
    _check_mixed_report(build_context(_mixed_doc(engine)), build_context(_usd_doc()))


def test_the_dollar_report_being_compared_does_carry_the_symbol():
    """Non-vacuity of the comparison: the US-dollar side prints "$" where the mixed side drops it."""
    usd = build_context(_usd_doc())
    assert _cells(usd)[1][1] == "$130B"
    assert "$" in usd["charts"]["capital_returned"] and "$" in usd["charts"]["growth"]
    assert usd["insider"]["ca_currency_note"] == "" and usd["growth_notes"]["after"] == []
    mixed = build_context(_mixed_doc())
    assert _cells(mixed)[1][1] == "130B"
    # Axis top = the largest quarter (5,000M dividends + 130,000M buybacks) x 1.15.
    assert _AXIS.findall(mixed["charts"]["capital_returned"]) == ["0", "78B", "155B"]
    # The app's `yTicks` (x1.15, the top snapped toward zero; pinned in the wave-2e tests).
    assert _AXIS.findall(mixed["charts"]["growth"]) == ["4.3T", "2.9T", "1.5T", "0"]


def test_only_a_json_true_means_mixed():
    _check_flag_ignored(build_context)


# ═══ capital allocation ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_a_real_mixed_build_prints_no_symbol_and_the_note():
    """TSM-like filer, three quarters past a change from USD to TWD: the real SoC build, the
    report's capital block, and the stored-report JSON round trip."""
    fmp = rsc._AdrFMP(rsc._GOOD_KM, rows=rsc._changed(9))
    resp, _next_earnings, _degraded = await socd._wire(fmp)._build_signal_of_confidence("TSM")
    block = tcoll._build_capital_allocation_block(resp)
    assert block["currency_mixed"] is True and block["reporting_currency"] is None
    stored = json.loads(CapitalAllocationResponse.model_validate(block).model_dump_json())
    assert stored["currency_mixed"] is True

    ctx = build_context(_doc(stored, engine="TWD"))
    values = [v for _k, v, _c in _cells(ctx)]
    assert values[0] == "—"                         # yields unknown on a mixed build
    assert ctx["insider"]["ca_currency_note"] == _NOTE
    for text in (values[1], *_AXIS.findall(ctx["charts"]["capital_returned"])):
        assert "$" not in text and not any(code in text for code in _CODES), text

    # The same block in one currency names it: the flag is what removed the code.
    one = build_context(_doc({**stored, "currency_mixed": False, "reporting_currency": "TWD"}))
    one_values = [v for _k, v, _c in _cells(one)]
    assert one_values[1] != values[1] and one_values[1].replace("TWD ", "") == values[1]
    assert one["insider"]["ca_currency_note"] == ""


@pytest.mark.parametrize("newest, reported, want", [
    (130_000.0, True, "130B"), (0.0, True, "0"), (-5.0, True, "0"), (0.03, True, "<0.1M"),
    (4.2, True, "4.2M"), (1_500_000.0, True, "1.5T"),
    (130_000.0, False, "—"),                         # an unfiled newest quarter stays a dash
])
def test_the_buyback_cell_follows_the_apps_mixed_text(newest, reported, want):
    """`newestBuybackText`: "—" for an unfiled quarter first, then the amount (0 for none or a
    negative) through `money(millions:currency:mixed:)`."""
    cap = _cap(currency_mixed=True)
    cap["data_points"][-1].update(buyback_amount=newest, cash_flow_reported=reported)
    assert _cells(build_context(_doc(cap, engine="TWD")))[1][1] == want


@pytest.mark.parametrize("code", ["TWD", "USD", "jpy", None])
def test_a_block_that_says_mixed_prints_no_code_even_beside_one(code):
    """Defensive: `inCurrency` reads `mixed` before any code."""
    ctx = build_context(_doc(_cap(currency_mixed=True, reporting_currency=code), engine="GBP"))
    assert _cells(ctx)[1][1] == "130B" and ctx["insider"]["ca_currency_note"] == _NOTE
    svg = ctx["charts"]["capital_returned"]
    assert "$" not in svg and not any(c in svg for c in _CODES)


@pytest.mark.parametrize("flag", [_ABSENT, None, False, "true", 1, [True]])
@pytest.mark.parametrize("code, engine, prefix", [
    ("TWD", _ABSENT, "TWD "), (None, "TWD", "TWD "), (None, _ABSENT, "$"), ("usd", "TWD", "$"),
])
def test_anything_but_a_json_true_keeps_todays_capital_label(flag, code, engine, prefix):
    over = {} if flag is _ABSENT else {"currency_mixed": flag}
    ctx = build_context(_doc(_cap(reporting_currency=code, **over), engine=engine))
    assert _cells(ctx)[1][1] == f"{prefix}130B" and ctx["insider"]["ca_currency_note"] == ""
    ticks = _AXIS.findall(ctx["charts"]["capital_returned"])
    assert ticks and all(t.startswith(prefix) for t in ticks), ticks


@pytest.mark.parametrize("insider", [None, {}, {"capital_allocation": None},
                                     {"capital_allocation": [{"currency_mixed": True}]},
                                     {"capital_allocation": "currency_mixed"}])
def test_no_capital_block_no_note(insider):
    doc = {} if insider is None else {"insider_data": insider}
    ctx = build_context(doc)
    assert ctx["insider"]["ca_currency_note"] == ""
    assert _NOTE not in render_html(ctx)


@pytest.mark.parametrize("millions", [0, 0.03, 4.2, 130_000, -1_500, 1_500_000, 999.96, None])
def test_an_empty_prefix_is_the_apps_mixed_text(millions):
    """`soc_money(m, "")` = the "$" text with every "$" removed (`inCurrency(mixed: true)`)."""
    assert signals_fmt.soc_money(millions, "") == signals_fmt.soc_money(millions).replace("$", "")


def _capital_card(html: str) -> str:
    start = html.index('<div class="sub-h">Capital Allocation</div>')
    return html[start:html.index("Buybacks</div>", start)]


def _check_note_order(html: str) -> None:
    card = _capital_card(html)
    i_strip = card.index("</table>")                 # the strip is the card's first table
    i_note = card.find(f'<div class="caption-note">{_NOTE}</div>')
    i_chart = card.index('<div class="chart-wrap"')
    assert i_note != -1, "the note is missing"
    assert i_strip < i_note < i_chart, "the note sits under the strip, over the chart"
    assert html.count(_NOTE) == 1


def test_the_note_prints_under_the_strip_over_the_chart_once():
    _check_note_order(render_html(build_context(_mixed_doc())))


def _template() -> str:
    return svc._env().loader.get_source(svc._env(), "report.html")[0]


_NOTE_LINE = ('{% if insider.ca_currency_note %}<div class="caption-note">'
              '{{ insider.ca_currency_note }}</div>{% endif %}')


def test_mutant_templates_fail_the_note_check():
    src, ctx = _template(), build_context(_mixed_doc())
    assert src.count(_NOTE_LINE) == 1 and src.count("Buybacks</div>{% endif %}") == 1
    # Control: the same render path over the unchanged template passes, and matches the real one.
    unchanged = svc._env().from_string(src).render(**ctx)
    _check_note_order(unchanged)
    assert _capital_card(unchanged) == _capital_card(render_html(ctx))
    dropped = src.replace(_NOTE_LINE, "", 1)
    moved = dropped.replace("Buybacks</div>{% endif %}",
                            "Buybacks</div>{% endif %}" + _NOTE_LINE, 1)
    for mutant in (dropped, moved):
        with pytest.raises(AssertionError):
            _check_note_order(svc._env().from_string(mutant).render(**ctx))


# ═══ growth ══════════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("engine", [_ABSENT, None, "TWD", "USD", " jpy "])
@pytest.mark.parametrize("own", [_ABSENT, None, "TWD", "USD"])
def test_mixed_growth_names_no_code_never_the_engines(engine, own):
    growth = {"currency_mixed": True}
    if own is not _ABSENT:
        growth["reporting_currency"] = own
    ctx = build_context(_doc(growth=growth, engine=engine))
    usd = build_context(_doc(growth={"reporting_currency": "USD"}))
    assert ctx["growth_notes"] == {"lost_data": "", "after": [_CAPTION]}
    assert ctx["charts"]["growth"] == usd["charts"]["growth"].replace("$", "")
    engine_block = _engine(engine).get("revenue_engine", {})
    assert svc._growth_currency_code({"revenue_annual": _ANNUAL, **growth}, engine_block) is None


def test_the_growth_code_chain_is_unchanged_without_the_flag():
    assert svc._growth_currency_code({}, {"reporting_currency": "twd"}) == "TWD"
    assert svc._growth_currency_code({"reporting_currency": "JPY"}, {"reporting_currency": "TWD"}) == "JPY"
    assert svc._growth_currency_code({"currency_mixed": False}, {"reporting_currency": "TWD"}) == "TWD"
    assert svc._growth_currency_code({"currency_mixed": True}, {"reporting_currency": "TWD"}) is None


@pytest.mark.parametrize("flag", [_ABSENT, None, False, "true", 1, [True]])
@pytest.mark.parametrize("own, engine, want", [
    ("TWD", _ABSENT, "TWD"), (None, "JPY", "JPY"), ("USD", "TWD", None), (None, _ABSENT, None),
])
def test_anything_but_a_json_true_keeps_todays_growth_caption(flag, own, engine, want):
    growth = {} if own is None else {"reporting_currency": own}
    if flag is not _ABSENT:
        growth["currency_mixed"] = flag
    ctx = build_context(_doc(growth=growth, engine=engine))
    assert ctx["growth_notes"]["after"] == (
        [f"Figures in {want}, as reported, not converted"] if want else [])
    axis = _AXIS.findall(ctx["charts"]["growth"])
    assert axis and all(t == "0" or t.startswith(f"{want} " if want else "$") for t in axis), axis


def test_the_mixed_caption_keeps_the_apps_note_order():
    ctx = build_context(_doc(growth={"currency_mixed": True,
                                     "degraded": ["benchmarks", "quarterly_income"]},
                             engine="TWD"))
    assert ctx["growth_notes"] == {"lost_data": svc._GROWTH_LOST_DATA_NOTE,
                                   "after": [_CAPTION, svc._GROWTH_PEER_LOST_NOTE]}
    html = render_html(ctx)
    block = html[html.index("Growth — Annual"):]
    block = block[:block.index("Future Forecast")]
    i_legend = block.index('<div class="chart-legend">')
    i_caption = block.index(f'<div class="caption-note">{_CAPTION}</div>')
    i_peer = block.index("Peer comparison")
    assert i_legend < i_caption < i_peer
    assert "Figures in TWD" not in html


def test_the_frozen_growth_chart_keeps_the_flag():
    """The collector freezes the chart with `model_dump(mode="json", exclude=chat-only series |
    {"as_of"})`: the flag is not chat-only, so it reaches the stored report and the PDF."""
    assert "currency_mixed" not in GROWTH_CHAT_ONLY_SERIES
    points = [{"period": p["period"], "value": p["value"]} for p in _ANNUAL]
    resp = GrowthResponse.model_validate({
        "symbol": "TSM", "currency_mixed": True, "revenue_annual": points,
        "eps_annual": [], "eps_quarterly": [], "revenue_quarterly": []})
    frozen = json.loads(json.dumps(resp.model_dump(
        mode="json", exclude=set(GROWTH_CHAT_ONLY_SERIES) | {"as_of"})))
    assert frozen["currency_mixed"] is True and frozen["reporting_currency"] is None
    ctx = build_context({"growth_chart": frozen,
                         "revenue_engine": {"reporting_currency": "TWD", "segments": []}})
    assert ctx["growth_notes"]["after"] == [_CAPTION]
    assert "TWD" not in ctx["charts"]["growth"] and "$" not in ctx["charts"]["growth"]


# ═══ Python mutants, recompiled in memory ════════════════════════════════════════════════════

# Functions that read a mutated helper are recompiled into the same namespace, so the mutant is
# the one they call.
_CALLERS = ("_growth_currency_mixed", "_growth_currency_code", "_growth_chart_notes",
            "build_context")


def _mutant_build_context(fn_name, old: str = "", new: str = "") -> Callable[[dict], dict]:
    """`build_context` recompiled with ``fn_name``'s ``old`` → ``new`` (None: no change, the
    control that proves the recompiled copy itself passes every check)."""
    ns = dict(vars(svc))
    for name in _CALLERS:
        src = textwrap.dedent(inspect.getsource(getattr(svc, name)))
        if name == fn_name:
            assert src.count(old) == 1, (fn_name, old)
            src = src.replace(old, new, 1)
        exec(compile(src, svc.__file__, "exec"), ns)  # noqa: S102
    return ns["build_context"]


def test_the_recompiled_copy_passes_every_check_unchanged():
    """Control for the mutants below: a raise they cause is the mutation's, not the recompile's."""
    control = _mutant_build_context(None)
    _check_mixed_report(control(_mixed_doc()), build_context(_usd_doc()))
    _check_flag_ignored(control)
    assert _view(control(_mixed_doc())) == _view(build_context(_mixed_doc()))


_MIXED_MUTANTS = [
    ("build_context", 'ca_mixed = cap.get("currency_mixed") is True', "ca_mixed = False"),
    ("build_context", 'ca_prefix = "" if ca_mixed else money_prefix(', "ca_prefix = money_prefix("),
    ("build_context", '"ca_currency_note": signals_fmt.MIXED_CURRENCY_NOTE if ca_mixed else ""',
     '"ca_currency_note": ""'),
    ("build_context",
     'amount_prefix = "" if _growth_currency_mixed(growth_chart) else money_prefix(growth_currency)',
     "amount_prefix = money_prefix(growth_currency)"),
    ("_growth_chart_notes",
     "    if _growth_currency_mixed(growth_chart):\n"
     "        after.append(_GROWTH_MIXED_CURRENCY_NOTE)\n"
     "    elif currency",
     "    if currency"),
    ("_growth_currency_mixed", 'return growth_chart.get("currency_mixed") is True', "return False"),
]


@pytest.mark.parametrize("fn_name, old, new", _MIXED_MUTANTS, ids=lambda v: str(v)[:40])
def test_mutants_fail_the_mixed_report_check(fn_name, old, new):
    mutant = _mutant_build_context(fn_name, old, new)
    usd = build_context(_usd_doc())
    _check_mixed_report(build_context(_mixed_doc()), usd)   # control: the real code passes
    with pytest.raises(AssertionError):
        _check_mixed_report(mutant(_mixed_doc()), usd)


_LOOSE_FLAG_MUTANTS = [
    ("build_context", 'ca_mixed = cap.get("currency_mixed") is True',
     'ca_mixed = bool(cap.get("currency_mixed"))'),
    ("_growth_currency_mixed", 'return growth_chart.get("currency_mixed") is True',
     'return growth_chart.get("currency_mixed") == True'),
    ("_growth_currency_mixed", 'return growth_chart.get("currency_mixed") is True',
     'return bool(growth_chart.get("currency_mixed"))'),
]


@pytest.mark.parametrize("fn_name, old, new", _LOOSE_FLAG_MUTANTS, ids=lambda v: str(v)[:40])
def test_mutants_reading_the_flag_loosely_fail_the_strict_check(fn_name, old, new):
    with pytest.raises(AssertionError):
        _check_flag_ignored(_mutant_build_context(fn_name, old, new))


def test_mutant_growth_code_without_the_mixed_check_names_the_engines():
    """The caption and the axis check the flag themselves, so only the function's own answer
    shows this mutant: the code it names for a mixed chart."""
    ns = dict(vars(svc))
    src = textwrap.dedent(inspect.getsource(svc._growth_currency_code))
    old = "    if _growth_currency_mixed(growth_chart):\n        return None\n"
    assert src.count(old) == 1
    exec(compile(src.replace(old, "", 1), svc.__file__, "exec"), ns)  # noqa: S102
    args = ({"currency_mixed": True}, {"reporting_currency": "TWD"})
    assert ns["_growth_currency_code"](*args) == "TWD" and svc._growth_currency_code(*args) is None


# ═══ the app's words and order (Swift source, comments stripped, brace-bound) ═════════════════

def _src(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _holds(check: Callable[[str], None], src: str) -> bool:
    try:
        check(src)
    except (AssertionError, ValueError):
        return False
    return True


Mutation = Tuple[str, str]


def _guard(check: Callable[[str], None], path: Path, mutations: List[Mutation]) -> None:
    """`check` holds on the real file and FAILS on each mutated copy — it can fail."""
    src = _src(path)
    check(src)
    for old, new in mutations:
        assert src.count(old) == 1, f"mutation anchor {old!r} is not unique in {path.name}"
        assert not _holds(check, src.replace(old, new, 1)), f"guard survived {old!r} -> {new!r}"


def _bodies(code: str, signature: str) -> List[str]:
    """Every brace-balanced body of a declaration starting with `signature` (a type can have
    several extensions)."""
    out, start = [], 0
    while (i := code.find(signature, start)) != -1:
        rest = code[i:]
        out.append(_block(rest, signature) if rest.count(signature) == 1
                   else _block(rest[:rest.find(signature, len(signature))], signature))
        start = i + len(signature)
    return out


def _check_soc_note(src: str) -> None:
    fmt = _block(_strip_swift_comments(src), "enum SignalOfConfidenceFormat {")
    found = re.findall(r'\bstatic let mixedCurrencyNote: String = "([^"\n]*)"', fmt)
    assert found == [signals_fmt.MIXED_CURRENCY_NOTE], found


def test_the_pdf_note_is_the_apps_word_for_word():
    assert signals_fmt.MIXED_CURRENCY_NOTE == _NOTE
    _guard(_check_soc_note, _SOC_MODELS, [
        (f'mixedCurrencyNote: String = "{_NOTE}"', 'mixedCurrencyNote: String = "Two currencies"'),
        ("static let mixedCurrencyNote: String", "// static let mixedCurrencyNote: String"),
    ])


_CAPTION_SIGNATURE = "func currencyCaption(fallbackCurrency: String? = nil) -> String? {"


def _check_growth_caption(src: str) -> None:
    code = _strip_swift_comments(src)
    homes = [b for b in _bodies(code, "extension GrowthSectionData {") if _CAPTION_SIGNATURE in b]
    assert len(homes) == 1, "one extension holds the caption"
    found = re.findall(r'\bstatic let mixedCurrencyCaption: String = "([^"\n]*)"', homes[0])
    assert found == [svc._GROWTH_MIXED_CURRENCY_NOTE], found


def test_the_pdf_growth_caption_is_the_apps_word_for_word():
    assert svc._GROWTH_MIXED_CURRENCY_NOTE == _CAPTION
    _guard(_check_growth_caption, _GROWTH_MODELS, [
        (f'mixedCurrencyCaption: String = "{_CAPTION}"',
         'mixedCurrencyCaption: String = "Figures in two currencies"'),
        ("static let mixedCurrencyCaption: String", "// static let mixedCurrencyCaption: String"),
    ])


_CARD_SIGNATURE = "private func capitalAllocationCard(_ ca: ReportCapitalAllocation) -> some View {"
_APP_NOTE = "if ca.currencyMixed { Text(SignalOfConfidenceFormat.mixedCurrencyNote)"


def _check_app_note_order(src: str) -> None:
    """The order the PDF ports: the strip, then the note, then the chart."""
    card = _norm(_block(_strip_swift_comments(src), _CARD_SIGNATURE))
    i_strip = card.find("ReportMetricsStrip(metrics:")
    i_note = card.find(_APP_NOTE)
    i_chart = card.find("CapitalAllocationMiniChart(")
    assert -1 not in (i_strip, i_note, i_chart), (i_strip, i_note, i_chart)
    assert i_strip < i_note < i_chart, "the app's note sits under the strip, over the chart"


def test_the_app_prints_the_note_where_the_pdf_does():
    _guard(_check_app_note_order, _INSIDER, [
        ("if ca.currencyMixed {", "if false {"),
        # A chart drawn BEFORE the note: the order check, not just a missing token.
        ("if ca.currencyMixed {", "let _ = CapitalAllocationMiniChart(\nif ca.currencyMixed {"),
        ("ReportMetricsStrip(metrics: [", "SomeOtherStrip(metrics: ["),
    ])
