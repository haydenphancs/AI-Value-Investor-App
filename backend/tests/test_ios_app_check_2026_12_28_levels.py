"""Support and resistance, the iOS half (whole-app check 2026-12-27).

The server's levels follow the last finished session, but its answer lives for hours while the
market is open: on 2026-12-28 the card said "Current Price $292.91" under a live $288.39, and a
level the price had passed since would still have been listed. The card uses the screen's price.
The server also leaves out a level ITS price had passed, so the card takes the levels from the pivot
points of the same answer: when the price comes back, the nearest one is there again.

Source scan: comments stripped, declarations brace-bounded.
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest

from app.services.technical_analysis_service import TechnicalAnalysisService

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_STRING_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/', re.S)


def _code(*parts: str) -> str:
    return _STRING_OR_COMMENT.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "",
                                  _IOS.joinpath(*parts).read_text(encoding="utf-8"))


def _block(source: str, header: str) -> str:
    assert source.count(header) == 1, f"{source.count(header)} x {header!r}"
    start = source.index("{", source.index(header))
    depth = 0
    for i in range(start, len(source)):
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        if depth == 0:
            return re.sub(r"\s+", " ", source[start:i + 1])
    raise AssertionError(f"unbalanced braces after {header!r}")


def test_the_live_price_picks_the_levels_from_all_the_pivot_points():
    assert _block(_code("Models", "TickerDetailModels.swift"),
                  "func at(livePrice: Double?, pivots: [PivotPointLevel]) -> SupportResistanceData") == (
        "{ guard let price = livePrice, price.isFinite, price > 0 else { return self } "
        "return SupportResistanceData( currentPrice: price, "
        "resistanceLevels: pivots .filter { $0.levelType == .resistance && $0.value >= price } "
        ".map { SupportResistanceLevel(pivot: $0) }, "
        "supportLevels: pivots .filter { $0.levelType == .support && $0.value <= price } "
        ".map { SupportResistanceLevel(pivot: $0) } ) }")


def test_a_level_keeps_its_row_when_the_price_moves():
    """The rows are made anew at every price: with a new id each time, VoiceOver loses its place."""
    level = _block(_code("Models", "TickerDetailModels.swift"), "struct SupportResistanceLevel: Identifiable")
    assert level == "{ var id: String { name } let name: String let value: Double let strength: LevelStrength }"


def test_the_app_rates_a_level_as_the_server_does():
    """The levels of the card were rated by the server; made from the pivots, by the app."""
    init = _block(_code("Models", "TickerDetailModels.swift"), "init(pivot: PivotPointLevel)")
    arms = {name: grade for names, grade in re.findall(r'case ((?:"\w+"(?:, )?)+): strength = \.(\w+)', init)
            for name in re.findall(r'"(\w+)"', names)}
    (default,) = re.findall(r"default: strength = \.(\w+)", init)
    days = pd.date_range("2026-11-02", periods=40, freq="B")
    frame = pd.DataFrame({"open": 100.0, "high": 104.0, "low": 97.0, "close": 100.0, "volume": 1e6},
                         index=days)
    served = TechnicalAnalysisService()._compute_support_resistance(frame, days[-1].date())
    levels = served.resistance_levels + served.support_levels
    assert {level.name for level in levels} == {"R1", "R2", "R3", "S1", "S2", "S3"}
    assert {level.name: arms.get(level.name, default) for level in levels} == {
        level.name: level.strength.value.lower() for level in levels}


def test_the_sheet_asks_for_the_price_and_hands_it_to_the_card():
    sheet = _block(_code("Views", "Screens", "TechnicalAnalysisDetailView.swift"),
                   "struct TechnicalAnalysisDetailView: View")
    # No default: a screen that forgets the price must not compile.
    assert "let livePrice: Double? @Environment" in sheet
    assert ("SupportResistanceSection( srData: detailData.supportResistance.at( "
            "livePrice: livePrice, pivots: detailData.pivotPoints.levels) )") in sheet
    assert sheet.count("SupportResistanceSection(") == 1


@pytest.mark.parametrize("screen, price", [
    ("Ticker", "viewModel.tickerData?.currentPrice ?? viewModel.coreData?.currentPrice"),
    ("Crypto", "viewModel.cryptoData?.currentPrice"),
    ("Commodity", "viewModel.commodityData?.currentPrice"),
    ("Index", "viewModel.indexData?.currentPrice"),
])
def test_every_screen_hands_over_its_own_price(screen, price):
    src = re.sub(r"\s+", " ", _code("Views", "Screens", f"{screen}DetailView.swift"))
    assert src.count("TechnicalAnalysisDetailView(") == 1
    assert (f"TechnicalAnalysisDetailView( detailData: detailData, livePrice: {price} )") in src
