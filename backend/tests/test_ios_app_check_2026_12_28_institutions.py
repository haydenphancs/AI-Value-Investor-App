"""Whole-app check 2026-12-27: what the app says about institutions' buying and selling.

13F filings give holdings at the end of a quarter, so the app may name a net change and count the
institutions on each side. It called two estimated amounts "Shares Bought" and "Shares Sold", and
"In Flow" and "Out Flow". Source scans: comments stripped, declarations brace-bounded.
"""

from __future__ import annotations

import pathlib
import re

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_VIEWS = _IOS / "Views"


def _code(*parts: str) -> str:
    path = _IOS.joinpath(*parts)
    src = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(re.sub(r"(?<!:)//.*$", "", line) for line in src.splitlines())


def _body(src: str, declaration: str) -> str:
    assert src.count(declaration) == 1, (declaration, src.count(declaration))
    start = src.index("{", src.index(declaration))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after {declaration}")


def _flat(src: str) -> str:
    return re.sub(r"\s+", " ", src)


def test_only_the_insider_chart_says_shares_bought_and_sold():
    src = _code("Views", "Organisms", "SmartMoneySection.swift")
    labels = _flat(_body(src, "private var barLabels: (buy: String, sell: String)"))
    assert 'case .insider: return ("Shares Bought", "Shares Sold")' in labels
    assert 'case .hedgeFunds: return ("Net Buying", "Net Selling")' in labels
    assert 'case .congress: return ("Buy Volume", "Sell Volume")' in labels
    assert src.count("Shares Bought") == 1
    assert "SmartMoneyFlowLegend(buyLabel: barLabels.buy, sellLabel: barLabels.sell)" in src


def test_the_activity_card_draws_counts_and_only_when_it_has_both():
    card = _flat(_body(_code("Views", "Organisms", "RecentActivitiesSection.swift"),
                       "private var institutionsContent: some View"))
    gate = card.index("if let added = flow.institutionsAdded, let trimmed = flow.institutionsTrimmed, "
                      "added + trimmed > 0 {")
    bar = card.index("RecentActivitiesFlowBar(added: added, trimmed: trimmed)")
    legend = card.index("RecentActivitiesFlowLegend()")
    badge = card.index("RecentActivitiesNetFlowBadge(summary: flow)")
    assert gate < bar < legend < card.index("}", gate) < badge


def test_no_screen_names_an_in_flow_or_an_out_flow():
    seen = 0
    for path in sorted(_VIEWS.rglob("*.swift")):
        src = _code(*path.relative_to(_IOS).parts)
        seen += "RecentActivitiesFlowBar(" in src
        assert not re.search(r'"[^"]*\b(In|Out) Flow\b', src), path.name
    assert seen, "the scan is stale"
    legend = _code("Views", "Molecules", "RecentActivitiesFlowLegend.swift")
    assert '"Institutions that added"' in legend and '"Institutions that trimmed"' in legend


def test_nothing_known_prints_nothing_instead_of_zero_dollars():
    model = _body(_code("Models", "HoldersModels.swift"), "struct RecentActivitiesFlowSummary {")
    assert "guard let net = netFlowInBillions, net.isFinite else { return nil }" in model
    assert "if let net = summary.formattedNetFlow {" in _code(
        "Views", "Molecules", "RecentActivitiesNetFlowBadge.swift")


def test_a_net_of_the_listed_holders_alone_is_called_that():
    model = _flat(_body(_code("Models", "HoldersModels.swift"), "struct RecentActivitiesFlowSummary {"))
    assert ('listedHoldersOnly ? "\\(quarterDescription) Net Flow of the holders below:" '
            ': "\\(quarterDescription) Net Flow:"') in model
    assert "Text(summary.netFlowLabel)" in _code("Views", "Molecules", "RecentActivitiesNetFlowBadge.swift")


def test_the_new_figures_are_optional_and_an_older_payload_still_gives_its_net():
    dto = _flat(_body(_code("Core", "Repositories", "StockRepository.swift"),
                      "struct RecentActivitiesFlowSummaryDTO: nonisolated Codable"))
    for name, kind, key in (("netFlowInBillions", "Double", "net_flow_in_billions"),
                            ("institutionsAdded", "Int", "institutions_added"),
                            ("institutionsTrimmed", "Int", "institutions_trimmed"),
                            ("listedHoldersOnly", "Bool", "listed_holders_only")):
        assert f"let {name}: {kind}?" in dto and f'case {name} = "{key}"' in dto
    assert "inFlowInBillions - outFlowInBillions" in dto
    assert "netFlowInBillions: netFlowInBillions ?? oldNet" in dto


def test_the_names_the_app_reads_are_the_names_the_server_sends():
    from app.schemas.holders import RecentActivitiesFlowSummarySchema
    dto = _body(_code("Core", "Repositories", "StockRepository.swift"),
                "struct RecentActivitiesFlowSummaryDTO: nonisolated Codable")
    keys = set(re.findall(r'= "([a-z_]+)"', dto))
    assert keys == set(RecentActivitiesFlowSummarySchema.model_fields)


def test_a_notification_opens_both_cards_on_its_subject():
    src = _code("Views", "Organisms", "TickerHoldersContent.swift")
    mapping = _flat(_body(src, "private func smartMoneyTab(for tab: RecentActivitiesTab?) -> SmartMoneyTab?"))
    for line in ("case .insiders: return .insider", "case .institutions: return .hedgeFunds",
                 "case .congress: return .congress", "case nil: return nil"):
        assert line in mapping
    assert re.search(r"SmartMoneySection\(\s*holdersData: holdersData,\s*"
                     r"initialTab: smartMoneyTab\(for: initialActivitiesTab\)", src)
    init = _flat(_body(_code("Views", "Organisms", "SmartMoneySection.swift"),
                       "init(holdersData: HoldersData, initialTab: SmartMoneyTab? = nil)"))
    assert "self._selectedTab = State(initialValue: initialTab ?? .insider)" in init


def test_the_insider_sheet_gives_no_reason_for_a_trade():
    """The rows we read carry no reason and no plan flag. The sheet said trades were classified by
    "their likely motivation", and that an Informative Sell is "not related to scheduled plans"."""
    sheet = _flat(_body(_code("Views", "Molecules", "RecentActivitiesInfoSheet.swift"),
                        "private var informativeVsUninformativeSection: some View"))
    for claim in ("motivation", "10b5-1", "plans", "concerns", "diversification", "sentiment"):
        assert claim not in sheet, claim
    assert ("The data does not say why, or whether the sale was planned in advance." in sheet)
