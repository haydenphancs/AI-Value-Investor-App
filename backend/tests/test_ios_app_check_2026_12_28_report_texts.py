"""Whole-app check 2026-12-27, points R5 and R6 on the iOS side: the report's price range and its
insider rows.

The server decides both (`test_app_check_2026_12_28_report_texts.py`). The app must print the range
it is sent, keep decoding a report stored without the new `people` field, and count a month's sales
from the rows it is sent. Source scans: comments stripped, declarations bounded. Each scan takes the
source as an argument, so the original mistake is planted in memory and must be found.
"""

from __future__ import annotations

import pathlib
import re

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"


def _strip_comments(src: str) -> str:
    """Swift without its comments; a "//" inside a string literal stays."""
    token = re.compile(r'"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|/\*.*?\*/|//[^\n]*', re.S)
    return token.sub(lambda m: m.group() if m.group()[0] == '"' else " ", src)


def _code(*parts: str) -> str:
    return _strip_comments(_IOS.joinpath(*parts).read_text(encoding="utf-8"))


def _bounded(src: str, declaration: str, opener: str = "{", closer: str = "}") -> str:
    """The text of the one ``declaration`` up to the closing brace (or bracket) of its body."""
    assert src.count(declaration) == 1, (declaration, src.count(declaration))
    start = src.index(opener, src.index(declaration) + len(declaration) - len(opener))
    depth = 0
    for i in range(start, len(src)):
        depth += {opener: 1, closer: -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced after {declaration}")


def _flat(src: str) -> str:
    return " ".join(src.split())


def _planted(src: str, good: str, bad: str) -> str:
    assert src.count(good) == 1, (good, src.count(good))
    return src.replace(good, bad)


# ── R5: the range is one sigma, and the app adds nothing to it ───────

def _preview_card_problem(src: str) -> str:
    """"" when the previews' price card could have come from the server: its range is one sigma of
    the move it shows, and its size word is the one that z-score earns."""
    card = _bounded(src, "priceAction: PriceActionData(", "(", ")")
    figure = {name: float(re.search(rf"\b{name}: (-?[\d.]+)", card).group(1))
              for name in ("changePct", "zScore", "expectedBandPct")}
    one_sigma = abs(figure["changePct"]) / figure["zScore"]
    if abs(figure["expectedBandPct"] - one_sigma) > 0.1:
        return f"range {figure['expectedBandPct']} is not one sigma ({one_sigma:.1f})"
    tier = re.search(r'\btier: "(\w+)"', card).group(1)
    floor = {"Typical": 0, "Notable": 1, "Unusual": 2, "Extreme": 3}[tier]
    if int(min(figure["zScore"], 3)) != floor:
        return f"{tier} at {figure['zScore']} sigma"
    return ""


def test_the_previews_price_card_shows_one_sigma_like_the_servers():
    src = _code("Models", "TickerReportModels.swift")
    assert _preview_card_problem(src) == ""
    assert "one sigma" in _preview_card_problem(_planted(src, "expectedBandPct: 4.5", "expectedBandPct: 10.2"))


def _label_problem(src: str) -> str:
    body = _flat(_bounded(src, "private static func volatilitySubLabel(band: Double?, sigma: Double?) -> String? {"))
    if body != (
        "{ guard let band = band, let sigma = sigma, band > 0, sigma > 0 else { return nil } return "
        'String(format: "Normal range: \\u{00B1}%.1f%% (%.1f%% daily \\u{03C3})", band, sigma) }'
    ):
        return body
    if "volatilitySubLabel( band: data.expectedBandPct, sigma: data.sigmaDailyPct" not in _flat(src):
        return "the label is given something else"
    return ""


def test_the_app_prints_the_range_it_is_sent():
    """1.0-1.05 print the number as it comes, so the server's correction reaches them; a factor
    here would be wrong in every version that has it."""
    src = _code("ViewModels", "PriceActionViewModel.swift")
    assert _label_problem(src) == ""
    assert _label_problem(_planted(src, 'daily \\u{03C3})", band, sigma)', 'daily \\u{03C3})", band * 2, sigma)'))
    assert _label_problem(_planted(src, "band: data.expectedBandPct", "band: data.expectedBandPct.map { $0 / 2 }"))


# ── R6: one sale is one row ──────────────────────────────────────────

def _insider_row_problem(src: str) -> str:
    """"" when a Buys / Sells row decodes with or without `people`."""
    row = _bounded(src, "struct InsiderTransactionDTO: nonisolated Codable {")
    fields = dict(re.findall(r"\blet (\w+): ([\w?]+)", row))
    if {k: fields.get(k) for k in ("type", "count", "shares", "value")} != {
            "type": "String", "count": "Int", "shares": "String", "value": "String"}:
        return f"the four stored fields changed: {fields}"
    required = {k for k, kind in fields.items() if not kind.endswith("?")} - {"type", "count", "shares", "value"}
    return f"reports stored before 2026-12-28 have no {sorted(required)}" if required else ""


def test_an_insider_row_decodes_without_the_number_of_people():
    src = _code("Models", "TickerReportResponse.swift")
    assert _insider_row_problem(src) == ""
    row = "struct InsiderTransactionDTO: nonisolated Codable {"
    assert "people" in _insider_row_problem(_planted(src, row, f"{row} let people: Int"))
    assert _insider_row_problem(_planted(src, row, f"{row} let people: Int?")) == ""


def test_the_month_popup_counts_the_rows_it_is_sent():
    """The server joins the price lines of one sale into one row; the popup adds up rows, so the
    table's count and the popups agree in every installed version."""
    popup = _flat(_bounded(_code("Views", "Molecules", "ReportInsiderActivityTable.swift"),
                           "private var monthlyInsiderCounts: [String: (buy: Int, sell: Int)] {"))
    assert "for tx in insiderData.recentTransactions {" in popup
    assert "if tx.changeInMillions >= 0 { entry.buy += 1 } else { entry.sell += 1 }" in popup
