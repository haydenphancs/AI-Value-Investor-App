"""Signal of Confidence amounts reported in TWO currencies (2026-12-22).

A filer under four quarters past a change of reporting currency keeps both runs of its
cash-flow rows (`SignalOfConfidenceService._newest_currency_run` cuts only once four quarters
have passed), so no single code labels every bar. The response said `reporting_currency: None`
for that AND for "no code at all", so the Financials tab's Capital view printed "$" over both
runs, and the report's capital card took the revenue engine's code, the OLDER currency, for the
newest bars too.

The response and the report's capital block now carry `currency_mixed`:

* True: every surface prints the amounts with NO currency symbol, beside the note
  "Amounts reported in two currencies", and the Capital toggle reads "Capital";
* False: one code (labelled), or none ("$"), as before;
* absent (every payload and stored report built before the field): as before.

The Detailed Analysis PDF's half rides with the PDF branch, which holds its capital-allocation
prefix.

No Swift is compiled here. Each iOS guard strips comments (string-aware), is brace-bound to the
declaration it means, and runs against mutated copies of the source in the test itself, so a
guard that could not fail fails the build (testing.md §3).
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

import pytest

from app.schemas.signal_of_confidence import SignalOfConfidenceResponse
from app.schemas.ticker_report import CapitalAllocationResponse
from app.services import signal_of_confidence_service as sosmod
from app.services.agents import ticker_report_data_collector as tcoll
from app.services.signal_of_confidence_service import SignalOfConfidenceService as SoC
from tests import test_report_statement_currency_2026_12_20 as rsc
from tests import test_soc_deepcheck as socd
from tests.test_ios_financials_profitsoc_2026_12_21 import (
    _IOS,
    _block,
    _in_currency as _in_currency_port,
    _money as _money_port,
    _norm,
    _skip_string,
    _strip_swift_comments,
)
from tests.test_soc_p19_interior_cash_gap import _sb

_NOTE = "Amounts reported in two currencies"


async def _soc(rows=None, **kw) -> Tuple[SignalOfConfidenceResponse, list]:
    fmp = rsc._AdrFMP(rsc._GOOD_KM, rows=rows, **kw)
    resp, _next_earnings, degraded = await socd._wire(fmp)._build_signal_of_confidence("TSM")
    return resp, degraded


# ═════════════════════════════════════════════════════════════════════════════════════════════
# The service: the flag is set where the mixed run is kept
# ═════════════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_three_new_quarters_after_five_old_are_mixed_and_never_converted():
    """3 quarters in TWD after 9 in USD: the chart's 8 bars are 5 USD + 3 TWD. FAILS on the old
    code: the response had no way to tell this from "no code at all" (which keeps "$")."""
    resp, degraded = await _soc(rsc._changed(9))
    assert resp.currency_mixed is True
    assert resp.reporting_currency is None, "no one code fits both runs"
    assert len(resp.data_points) == 8
    assert all(p.cash_flow_reported for p in resp.data_points), "both runs are charted"
    assert [p.dividend_amount for p in resp.data_points] == pytest.approx([129_650.0] * 8)
    assert [p.buyback_amount for p in resp.data_points] == pytest.approx([30_000.0] * 8)
    rsc._assert_yields_unknown(resp)          # and no one rate fits two currencies
    assert degraded == []
    # The 24h tier stores `model_dump()`; the app reads the JSON.
    assert SignalOfConfidenceResponse.model_validate(resp.model_dump()).currency_mixed is True
    wire = json.loads(resp.model_dump_json())
    assert wire["currency_mixed"] is True and wire["reporting_currency"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rows, mixed, code", [
    (rsc._changed(0), False, "TWD"),                # one currency throughout
    (rsc._changed(4), False, "TWD"),                # eight quarters since the change: one run
    (rsc._changed(8), False, "TWD"),                # exactly four since: the run is cut there
    (rsc._changed(9), True, None),                  # three since: both runs charted
    (rsc._changed(11), True, None),                 # one since
    (rsc._changed(12), False, "USD"),               # never changed
    (rsc._changed(10, "GBP", "USD"), True, None),   # a filer moving TO dollars, two since
], ids=["twd-only", "8-since", "4-since", "3-since", "1-since", "usd-only", "gbp-to-usd"])
async def test_the_flag_follows_where_the_currency_run_is_cut(rows, mixed, code):
    resp, _ = await _soc(rows)
    assert (resp.currency_mixed, resp.reporting_currency) == (mixed, code)


@pytest.mark.asyncio
@pytest.mark.parametrize("cur, code", [("TWD", "TWD"), ("USD", "USD"), (None, None)])
async def test_one_currency_or_none_is_not_mixed(cur, code):
    """`None` with the flag False is "no code at all": the app keeps "$" (ported below)."""
    resp, _ = await _soc(cur=cur)
    assert resp.currency_mixed is False
    assert resp.reporting_currency == code


#: The chart's window is the newest `_BUYBACK_CHECK_WINDOW_ROWS` (14) rows, oldest first here.
_TWD14 = [{"date": f"{y}-{m:02d}-28", "reportedCurrency": "TWD"}
          for y in (2024, 2025) for m in range(1, 13)][-14:]
_OLD_USD = [{"date": f"2019-{m:02d}-28", "reportedCurrency": "USD"} for m in range(1, 13)]


@pytest.mark.parametrize("rows, mixed", [
    (_TWD14, False),
    (_TWD14 + _OLD_USD, False),                                        # past the window
    (_TWD14 + ["junk", None, 7], False),                               # not rows at all
    ([{**r, "reportedCurrency": c} for r, c in zip(_TWD14, [" twd ", "TWD", "twd"] * 5)], False),
    ([{**r, "reportedCurrency": c} for r, c in zip(_TWD14, ["TWD", 5, ["USD"], "N/A"] * 4)],
     False),                                                           # unreadable codes add none
    ([{**r, "reportedCurrency": "N/A"} for r in _TWD14], False),
    ([{"date": "2025-01-31"}], False),
    ([], False),
    (_TWD14[:-1] + [{"date": "2025-12-31", "reportedCurrency": "USD"}], True),
    (_TWD14[:-2] + [{"date": "2025-11-30", "reportedCurrency": "usd"},
                    {"date": "2025-12-31", "reportedCurrency": "JPY"}], True),   # three codes
])
def test_mixed_means_two_codes_in_the_rows_the_chart_reads(rows, mixed):
    assert sosmod._BUYBACK_CHECK_WINDOW_ROWS == 14
    assert SoC._currency_mixed(rows) is mixed
    # ONE reading for the label and the flag: mixed names no code; a named code is one code.
    label = SoC._reporting_currency("X", rows)
    if mixed:
        assert label is None
    else:
        assert label is None or re.fullmatch(r"[A-Z]{3}", label), label


def test_a_stale_payload_is_rebuilt_and_a_current_one_keeps_the_flag():
    """A v20 row cannot tell "mixed" from "no code": refused, recomputed. A current row
    round-trips the flag through the 24h tier."""
    assert sosmod._PAYLOAD_VERSION >= 21, "currency_mixed ships in the v21 payload"
    body = {"symbol": "TSM", "data_points": [], "summary": {"total_yield": 0.0},
            "dividend_info": None, "reporting_currency": None, "currency_mixed": True,
            "payload_version": sosmod._PAYLOAD_VERSION}
    svc = socd._svc()
    svc.supabase = _sb(body)
    hit = svc._check_supabase_cache("TSM")
    assert isinstance(hit, SignalOfConfidenceResponse) and hit.currency_mixed is True
    v20 = {k: v for k, v in body.items() if k != "currency_mixed"}
    svc.supabase = _sb({**v20, "payload_version": 20})
    assert svc._check_supabase_cache("TSM") is None


# ═════════════════════════════════════════════════════════════════════════════════════════════
# The report's capital block forwards it; old payloads and stored reports read as before
# ═════════════════════════════════════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_the_report_block_forwards_the_flag_and_names_no_code():
    resp, _ = await _soc(rsc._changed(9))
    block = tcoll._build_capital_allocation_block(resp)
    assert block["currency_mixed"] is True and block["reporting_currency"] is None
    assert [p["dividend_amount"] for p in block["data_points"]] == pytest.approx([129_650.0] * 8)
    model = CapitalAllocationResponse.model_validate(block)
    assert model.currency_mixed is True
    # Round trip through JSON (the stored-report path).
    again = CapitalAllocationResponse.model_validate_json(model.model_dump_json())
    assert again.currency_mixed is True and again.reporting_currency is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cur, code", [("TWD", "TWD"), (None, None)])
async def test_the_report_block_of_one_currency_or_none_is_not_mixed(cur, code):
    resp, _ = await _soc(cur=cur)
    block = tcoll._build_capital_allocation_block(resp)
    assert (block["currency_mixed"], block["reporting_currency"]) == (False, code)
    assert CapitalAllocationResponse.model_validate(block).currency_mixed is False


def test_an_older_payload_and_a_stored_report_read_as_before():
    """Every SoC payload and stored report built before the field: None, which the app reads
    as today's rule (the code, else the revenue engine's, else "$")."""
    soc = SignalOfConfidenceResponse.model_validate({
        "symbol": "AAPL", "data_points": [{"period": "Q1 '25", "shares_outstanding": 100.0}],
        "summary": {"share_count_change": 1.0, "buyback_status": "Low"}})
    assert soc.currency_mixed is None
    block = tcoll._build_capital_allocation_block(soc)
    assert block["currency_mixed"] is None
    stored = {k: v for k, v in block.items() if k != "currency_mixed"}
    assert CapitalAllocationResponse.model_validate(stored).currency_mixed is None


# ═════════════════════════════════════════════════════════════════════════════════════════════
# iOS — ports: what the Financials card and the report print, for the real builds above
# ═════════════════════════════════════════════════════════════════════════════════════════════


def _code_or_none(raw: Optional[str]) -> Optional[str]:
    """Port of `ReportRevenueEngineData.currencyCode`: exactly three ASCII letters, upper-cased."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().upper()
    return s if re.fullmatch(r"[A-Z]{3}", s) else None


def _amount_port(millions: float, currency: Optional[str], mixed: bool) -> str:
    """Port of `SignalOfConfidenceFormat.money(millions:currency:mixed:)`."""
    dollars = _money_port(millions)
    if mixed:
        return dollars.replace("$", "")
    return _in_currency_port(dollars, _code_or_none(currency))


def _title_port(currency: Optional[str], mixed: bool) -> str:
    """Port of `SignalOfConfidenceViewType.capital.title(currency:mixed:)`."""
    if mixed:
        return "Capital"
    code = _code_or_none(currency)
    return "Capital ($)" if code in (None, "USD") else f"Capital ({code})"


def _report_code_port(block_code: Optional[str], block_mixed: Optional[bool],
                      engine_code: Optional[str]) -> Optional[str]:
    """Port of `toTickerReportData`'s amounts code: none when mixed, else the block's, else
    the revenue engine's."""
    if block_mixed is True:
        return None
    return _code_or_none(block_code) or _code_or_none(engine_code)


def _newest_buyback_port(points: Sequence, currency: Optional[str], mixed: bool) -> str:
    """Port of `ReportCapitalAllocation.newestBuybackText`."""
    last = points[-1]
    if last.cash_flow_reported is False:
        return "—"
    if mixed or _code_or_none(currency) not in (None, "USD"):
        raw = last.buyback_amount or 0.0
        return _amount_port(raw if math.isfinite(raw) and raw > 0 else 0.0, currency, mixed)
    amt = last.buyback_amount
    if amt is None or not math.isfinite(amt) or amt <= 0:
        return "$0"
    return _money_port(amt)


@pytest.mark.asyncio
@pytest.mark.parametrize("rows, cur, title, cell, buyback", [
    # 3 TWD quarters after 5 USD: no symbol anywhere, even though the revenue engine says USD.
    (rsc._changed(9), "TWD", "Capital", "130B", "30B"),
    # One currency: its code (unchanged).
    (None, "TWD", "Capital (TWD)", "TWD 130B", "TWD 30B"),
    # No code at all: "$" (unchanged).
    (None, None, "Capital ($)", "$130B", "$30B"),
], ids=["mixed", "twd", "no-code"])
async def test_what_the_two_ios_surfaces_print(rows, cur, title, cell, buyback):
    resp, _ = await _soc(rows, cur=cur)
    # Financials tab: `toDisplayModel()` → `currencyMixed ?? false`.
    fin_mixed = resp.currency_mixed or False
    fin = [_title_port(resp.reporting_currency, fin_mixed)]
    fin += [_amount_port(p.dividend_amount, resp.reporting_currency, fin_mixed)
            for p in resp.data_points]
    # Report: the block, through `toTickerReportData()`, beside a revenue engine reading the
    # OLDER statements (USD).
    block = CapitalAllocationResponse.model_validate(tcoll._build_capital_allocation_block(resp))
    rep_mixed = block.currency_mixed is True
    code = _report_code_port(block.reporting_currency, block.currency_mixed, "USD")
    rep = [_title_port(code, rep_mixed),
           _newest_buyback_port(block.data_points, code, rep_mixed)]
    rep += [_amount_port(p.buyback_amount, code, rep_mixed) for p in block.data_points]

    assert fin[0] == title and fin[1] == cell
    assert rep[0] == title and rep[1] == buyback
    if resp.currency_mixed:
        for text in fin + rep:
            assert "$" not in text and not re.search(r"\b[A-Z]{3}\b", text), text


# ═════════════════════════════════════════════════════════════════════════════════════════════
# iOS — source guards (comments stripped, brace-bound, each run against mutated copies)
# ═════════════════════════════════════════════════════════════════════════════════════════════

_MODELS = _IOS / "Models" / "SignalOfConfidenceModels.swift"
_TOGGLE = _IOS / "Views" / "Atoms" / "SignalOfConfidenceViewToggle.swift"
_CHART = _IOS / "Views" / "Molecules" / "SignalOfConfidenceChartView.swift"
_CARD = _IOS / "Views" / "Organisms" / "SignalOfConfidenceSectionCard.swift"
_REPO = _IOS / "Core" / "Repositories" / "StockRepository.swift"
_REPORT_DTOS = _IOS / "Models" / "TickerReportResponse.swift"
_REPORT_MODELS = _IOS / "Models" / "TickerReportModels.swift"
_MINI = _IOS / "Views" / "Molecules" / "CapitalAllocationMiniChart.swift"
_INSIDER = _IOS / "Views" / "Organisms" / "ReportInsiderSection.swift"

Mutation = Tuple[str, str]


def _src(path: Path) -> str:
    assert path.exists(), f"guard is stale — {path.name} moved"
    return path.read_text(encoding="utf-8")


def _holds(check: Callable[[str], None], src: str) -> bool:
    try:
        check(src)
    except (AssertionError, ValueError):
        return False
    return True


def _guard(check: Callable[[str], None], path: Path, mutations: List[Mutation]) -> None:
    """`check` holds on the real file and FAILS on each mutated copy — it can fail."""
    src = _src(path)
    check(src)
    for old, new in mutations:
        assert src.count(old) == 1, f"mutation anchor {old!r} is not unique in {path.name}"
        assert not _holds(check, src.replace(old, new, 1)), f"guard survived {old!r} -> {new!r}"


def _dto_fields(body: str) -> dict:
    """`{wire key: (swift name, optional?)}` from a DTO body's stored lets + CodingKeys."""
    lets = {m.group(1): m.group(2).rstrip().endswith("?")
            for m in re.finditer(r"\blet\s+(\w+)\s*:\s*([^\n=]+)", body)}
    keys = _block(body, "enum CodingKeys: String, CodingKey {")
    out = {}
    for m in re.finditer(r"case\s+(\w+)(?:\s*=\s*\"([^\"]+)\")?", keys):
        out[m.group(2) or m.group(1)] = (m.group(1), lets.get(m.group(1)))
    return out


_MIXED_FIRST = 'if mixed { return dollars.replacingOccurrences(of: "$", with: "") }'


def _check_formatter(src: str) -> None:
    fmt = _block(_strip_swift_comments(src), "enum SignalOfConfidenceFormat {")
    in_currency = _norm(_block(
        fmt, "static func inCurrency(_ dollars: String, currency: String?, mixed: Bool = false)"
             " -> String {"))
    assert in_currency.startswith(_MIXED_FIRST), "mixed must drop the symbol before any code"
    money = _block(fmt, "static func money(millions: Double, currency: String?, mixed: Bool = false)"
                        " -> String {")
    assert _norm(money) == "inCurrency(money(millions: millions), currency: currency, mixed: mixed)"
    note = re.search(r'static let mixedCurrencyNote: String = "([^"\n]*)"', fmt)
    assert note and note.group(1) == _NOTE


def test_the_formatter_drops_the_symbol_when_mixed():
    _guard(_check_formatter, _MODELS, [
        (_MIXED_FIRST, ""),
        (_MIXED_FIRST, "// " + _MIXED_FIRST),               # a comment never satisfies it
        ("currency: currency, mixed: mixed)", "currency: currency)"),
        (f'"{_NOTE}"', '"Amounts in two currencies"'),
    ])


def _check_title(src: str) -> None:
    code = _strip_swift_comments(src)
    vt = _block(code, "enum SignalOfConfidenceViewType: String, CaseIterable, Identifiable {")
    assert 'case capital = "Capital ($)"' in vt, "the stored preference token never moves"
    title = _norm(_block(vt, "func title(currency: String?, mixed: Bool = false) -> String {"))
    assert title.startswith(
        'guard self == .capital else { return rawValue } if mixed { return "Capital" }'), title


def test_the_capital_toggle_reads_capital_with_no_symbol_when_mixed():
    _guard(_check_title, _MODELS, [
        ('if mixed { return "Capital" }', ""),
        ('if mixed { return "Capital" }', "if mixed { return rawValue }"),
    ])


def _check_toggle(src: str) -> None:
    t = _block(_strip_swift_comments(src), "struct SignalOfConfidenceViewToggle: View {")
    assert re.search(r"\bvar currencyMixed: Bool = false\n", t)
    assert "Text(viewType.title(currency: currency, mixed: currencyMixed))" in t


def test_the_toggle_passes_the_flag_to_its_title():
    _guard(_check_toggle, _TOGGLE, [
        ("Text(viewType.title(currency: currency, mixed: currencyMixed))",
         "Text(viewType.title(currency: currency))"),
        ("var currencyMixed: Bool = false", "let currencyMixed = false"),
    ])


def _check_chart(src: str) -> None:
    c = _block(_strip_swift_comments(src), "struct SignalOfConfidenceChartView: View {")
    assert re.search(r"\bvar currencyMixed: Bool = false\n", c)
    fmt = _block(c, "private func formatLargeNumber(_ number: Double) -> String")
    assert _norm(fmt) == ("SignalOfConfidenceFormat.money(millions: number, "
                          "currency: reportingCurrency, mixed: currencyMixed)")
    # Every amount the chart prints (cells, axis) goes through that one call.
    assert c.count("SignalOfConfidenceFormat.") == 1 and "inCurrency(" not in c


def test_the_financials_chart_formats_every_amount_with_the_flag():
    _guard(_check_chart, _CHART, [
        ("mixed: currencyMixed)", "mixed: false)"),
        ("var currencyMixed: Bool = false", "let currencyMixed = false"),
    ])


def _check_card(src: str) -> None:
    card = _norm(_block(_strip_swift_comments(src), "struct SignalOfConfidenceSectionCard: View {"))
    assert "currency: signalData.reportingCurrency, currencyMixed: signalData.currencyMixed)" in card
    assert ("reportingCurrency: signalData.reportingCurrency, "
            "currencyMixed: signalData.currencyMixed,") in card
    assert ("if signalData.currencyMixed && selectedView == .capital { "
            "Text(SignalOfConfidenceFormat.mixedCurrencyNote)") in card


def test_the_financials_card_passes_the_flag_and_shows_the_note_in_the_capital_view():
    _guard(_check_card, _CARD, [
        (", currencyMixed: signalData.currencyMixed)", ")"),
        ("currencyMixed: signalData.currencyMixed,\n", ""),
        ("if signalData.currencyMixed && selectedView == .capital {",
         "if selectedView == .capital {"),
    ])


def _check_soc_dto(src: str) -> None:
    code = _strip_swift_comments(src)
    dto = _block(code, "struct SignalOfConfidenceResponseDTO: nonisolated Codable, FinancialsCacheable {")
    # Optional: an older payload, and every snapshot the device cached, lack the key.
    assert _dto_fields(dto).get("currency_mixed") == ("currencyMixed", True)
    model = _norm(_block(dto, "func toDisplayModel() -> SignalOfConfidenceSectionData {"))
    assert "section.currencyMixed = currencyMixed ?? false" in model


def test_the_financials_dto_decodes_the_flag_optionally():
    _guard(_check_soc_dto, _REPO, [
        # Anchors carry SoC-only context: the Growth DTO decodes the same key (2026-12-22).
        ("and false keep the rule above.\n    let currencyMixed: Bool?",
         "and false keep the rule above.\n    let currencyMixed: Bool"),
        ('case asOf = "as_of"\n        case reportingCurrency = "reporting_currency"\n'
         '        case currencyMixed = "currency_mixed"',
         'case asOf = "as_of"\n        case reportingCurrency = "reporting_currency"\n'
         '        case currencyMixed = "currencyMixed"'),
        ("(older payload) = false.\n        section.currencyMixed = currencyMixed ?? false",
         "(older payload) = false.\n        section.currencyMixed = false"),
    ])


def _check_report_mapping(src: str) -> None:
    conv = _norm(_block(_strip_swift_comments(src), "func toTickerReportData() -> TickerReportData {"))
    assert "let mixed: Bool = c.currencyMixed == true" in conv
    # Mixed takes NO code — never the revenue engine's, which is the older currency.
    assert ("let amountsCode: String? = mixed ? nil : "
            "ReportRevenueEngineData.currencyCode(c.amountsCurrency) ?? "
            "ReportRevenueEngineData.currencyCode(revenueEngine.reportingCurrency)") in conv
    assert "reportingCurrency: amountsCode, currencyMixed: mixed," in conv


def test_the_report_mapping_takes_no_code_when_mixed():
    _guard(_check_report_mapping, _REPORT_DTOS, [
        ("let mixed: Bool = c.currencyMixed == true", "let mixed: Bool = false"),
        ("String? = mixed ? nil", 'String? = mixed ? "USD"'),
        ("currencyMixed: mixed,", ""),
    ])


def _check_report_model(src: str) -> None:
    m = _block(_strip_swift_comments(src), "struct ReportCapitalAllocation {")
    assert re.search(r"\bvar currencyMixed: Bool = false\n", m)
    text = _norm(_block(m, "var newestBuybackText: String {"))
    assert 'if currencyMixed || ReportRevenueEngineData.moneyPrefix(reportingCurrency) != "$" {' in text
    assert ("SignalOfConfidenceFormat.money(millions: shown, currency: reportingCurrency, "
            "mixed: currencyMixed)") in text


def test_the_reports_buyback_cell_prints_no_symbol_when_mixed():
    _guard(_check_report_model, _REPORT_MODELS, [
        ("if currencyMixed || ReportRevenueEngineData", "if ReportRevenueEngineData"),
        ("mixed: currencyMixed)", "mixed: false)"),
        ("var currencyMixed: Bool = false", "let currencyMixed = false"),
    ])


def _check_mini(src: str) -> None:
    mc = _block(_strip_swift_comments(src), "struct CapitalAllocationMiniChart: View {")
    assert re.search(r"\bvar currencyMixed: Bool = false\n", mc)
    assert "currency: reportingCurrency, currencyMixed: currencyMixed )" in _norm(mc)
    fmt = _block(mc, "private func formatMoney(_ millions: Double) -> String")
    assert _norm(fmt) == ("SignalOfConfidenceFormat.money(millions: millions, "
                          "currency: reportingCurrency, mixed: currencyMixed)")
    # Every amount the mini chart prints (axis, popup) goes through that one call.
    assert mc.count("SignalOfConfidenceFormat.") == 1 and "inCurrency(" not in mc


def test_the_reports_mini_chart_formats_every_amount_with_the_flag():
    _guard(_check_mini, _MINI, [
        ("currencyMixed: currencyMixed\n", "\n"),
        ("mixed: currencyMixed)", "mixed: false)"),
    ])


def _check_insider(src: str) -> None:
    sec = _norm(_block(_strip_swift_comments(src), "struct ReportInsiderSection: View {"))
    assert "if ca.currencyMixed { Text(SignalOfConfidenceFormat.mixedCurrencyNote)" in sec
    assert "reportingCurrency: ca.reportingCurrency, currencyMixed: ca.currencyMixed )" in sec


def test_the_report_section_passes_the_flag_and_shows_the_note():
    _guard(_check_insider, _INSIDER, [
        ("if ca.currencyMixed {", "if false {"),
        ("currencyMixed: ca.currencyMixed\n", "\n"),
    ])


def _string_literals(code: str) -> List[str]:
    out, i = [], 0
    while i < len(code):
        if code[i] == '"' or (code[i] == "#" and re.match(r'#+"', code[i:i + 8])):
            j = _skip_string(code, i)
            out.append(code[i:j])
            i = j
            continue
        i += 1
    return out


def _check_no_hard_coded_dollar(src: str) -> None:
    dollars = [s for s in _string_literals(_strip_swift_comments(src)) if "$" in s]
    assert not dollars, f"a hard-coded dollar label: {dollars}"


@pytest.mark.parametrize("path", [_TOGGLE, _CHART, _CARD, _MINI, _INSIDER], ids=lambda p: p.stem)
def test_no_view_that_prints_these_amounts_hard_codes_a_dollar(path):
    _check_no_hard_coded_dollar(_src(path))


def test_the_dollar_sweep_can_fail():
    src = _src(_CARD)
    anchor = "Text(SignalOfConfidenceFormat.mixedCurrencyNote)"
    assert src.count(anchor) == 1
    assert not _holds(_check_no_hard_coded_dollar, src.replace(anchor, 'Text("$0")', 1))
    assert _holds(_check_no_hard_coded_dollar, src.replace(anchor, anchor + ' // "$0"', 1))
