"""Whales, the iOS half of the app check of 2026-12-27 (T6).

The trade page drew "0.10% → 0.00%" under a politician's trade. What a member of Congress holds is
not disclosed, so the app draws the weight before and after a trade on a 13F only. The server sends
0.0 for a politician too (`test_app_check_2026_12_28_tracking.py`); this is the second lock.

Source scan: comments stripped, the declaration brace-bounded, and every mistake it must catch is
planted in the text in memory.
Run: cd backend && ./venv/bin/python -m pytest tests/test_ios_app_check_2026_12_28_tracking.py -q
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_PAGE = _IOS / "Views" / "Screens" / "TradeGroupDetailView.swift"

_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/', re.S)


def _code(source: str) -> str:
    """The Swift code without its comments; a `//` inside a string stays."""
    return _STRING_OR_COMMENT.sub(
        lambda m: m.group(0) if m.group(0).startswith('"') else "", source)


def _block(source: str, header: str) -> str:
    """`header`'s own braces and what is between them, on one line."""
    assert source.count(header) == 1, f"{source.count(header)} x {header!r}"
    start = source.index("{", source.index(header))
    depth = 0
    for i in range(start, len(source)):
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        if depth == 0:
            return re.sub(r"\s+", " ", source[start:i + 1])
    raise AssertionError(f"unbalanced braces after {header!r}")


def _problems(source: str) -> list[str]:
    """What is wrong with the way the trade page draws a trade's weights."""
    card = _block(_code(source), "struct TradeDetailCard: View")
    found = []
    if "private var showsWeights: Bool" not in card or "if showsWeights {" not in card:
        return ["the weights are drawn without asking whose trade it is"]
    if _block(card, "private var showsWeights: Bool") != (
        "{ if whaleIsCongressional || trade.isCongressional { return false } "
        "return trade.previousAllocation != 0 || trade.newAllocation != 0 }"
    ):
        found.append("a politician's trade may show weights, or a fund's may not")
    if card.count("AllocationChangeText(") != 1 or (
            "AllocationChangeText(" not in _block(card, "if showsWeights")):
        found.append("the weights are drawn outside the question")
    return found


def test_a_politicians_trade_never_shows_a_weight():
    assert _problems(_PAGE.read_text(encoding="utf-8")) == []


_GATE = "        if whaleIsCongressional || trade.isCongressional { return false }\n"


@pytest.mark.parametrize("was, mistake", [
    (_GATE, ""),
    (_GATE, "        // if whaleIsCongressional || trade.isCongressional { return false }\n"),
    (_GATE, "        if trade.isCongressional { return false }\n"),
    (_GATE, "        if whaleIsCongressional { return false }\n"),
    ("                    if showsWeights {\n",
     "                    if trade.previousAllocation != 0 || trade.newAllocation != 0 {\n"),
    ("                Spacer()\n\n                // Action badge",
     "                AllocationChangeText(allocationChange: trade.formattedAllocationChange)\n"
     "                Spacer()\n\n                // Action badge"),
])
def test_the_scan_sees_each_mistake(was, mistake):
    source = _PAGE.read_text(encoding="utf-8")
    assert source.count(was) == 1
    assert _problems(source.replace(was, mistake))


def test_the_page_tells_every_card_whose_filing_it_is_and_no_other_view_draws_a_weight():
    """A row alone cannot always say: a member's trade with no bucket and no date looks like a 13F."""
    drawn = {}
    for path in sorted(_IOS.rglob("*.swift")):
        source = _code(path.read_text(encoding="utf-8"))
        for name in ("TradeDetailCard(", "AllocationChangeText(", "formattedAllocationChange"):
            if name in source:
                drawn.setdefault(name, []).append((path.name, source.count(name)))
    assert drawn == {
        "TradeDetailCard(": [("TradeGroupDetailView.swift", 1)],
        "AllocationChangeText(": [("TradeGroupDetailView.swift", 1)],
        "formattedAllocationChange": [
            ("WhaleProfileModels.swift", 1), ("TradeGroupDetailView.swift", 1)],
    }
    call = _code(_PAGE.read_text(encoding="utf-8")).split("TradeDetailCard(")[1][:200]
    assert "whaleIsCongressional: viewModel.showsCongressionalTrades," in call


def test_a_politicians_page_offers_bought_and_sold_only():
    """"New" and "Closed" say a trade opened or ended a position; a disclosure never says that."""
    tab = _block(_code((_IOS / "Models" / "WhaleProfileModels.swift").read_text(encoding="utf-8")),
                 "enum TradeFilterTab: String")
    assert "static let disclosedTrades: [TradeFilterTab] = [.all, .bought, .sold]" in tab
    assert ("static let positionChanges: [TradeFilterTab] = "
            "[.all, .new, .increased, .decreased, .closed]") in tab
    includes = _block(tab, "func includes(_ trade: WhaleTrade) -> Bool")
    for kind in ("new", "increased", "decreased", "closed"):
        assert f"case .{kind}: return trade.tradeType == .{kind}" in includes
    for side in ("bought", "sold"):
        assert f"case .{side}: return trade.action == .{side}" in includes

    model = _code((_IOS / "ViewModels" / "TradeGroupDetailViewModel.swift").read_text(encoding="utf-8"))
    assert _block(model, "var filterTabs: [TradeFilterTab]") == (
        "{ showsCongressionalTrades ? TradeFilterTab.disclosedTrades : TradeFilterTab.positionChanges }")
    assert "selectedFilter.includes($0)" in _block(model, "var filteredTrades: [WhaleTrade]")
    counts = _block(model, "var filterCounts: [TradeFilterTab: Int]")
    assert "for tab in filterTabs" in counts and "tab.includes($0)" in counts

    page = _code(_PAGE.read_text(encoding="utf-8"))
    assert "tabs: viewModel.filterTabs," in _block(page, "struct TradeGroupDetailView: View")
    assert "ForEach(tabs, id: \\.self)" in _block(page, "struct TradeFilterTabBar: View")
