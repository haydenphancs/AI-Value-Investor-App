"""Overview-tab deep check 2026-12-21, cluster I1b — source-scan guards (no Swift is executed here).

The five asset-detail Overview tabs (stock, ETF, crypto, index, commodity) drew cards that read as
broken or stated something untrue when their data was missing:

1. **Empty cards with titles.** `TickerDetailPerformanceSection` drew "Performance" over an empty
   grid (a stock in its first weeks after listing, the /overview-failed fallback), and
   `TickerDetailRelatedSection` drew "People Also Check" over blank space (failed peers / quotes
   leg: the backends OMIT every unpriceable row). Both now render NOTHING when empty.
2. **"Founded" was the IPO date.** The stock card printed FMP's `ipoDate` (the wire key is still
   `founded`) under "Founded" — Apple "Founded 1980-12-12". Relabelled "IPO Date".
3. **Three date styles.** Raw ISO on stocks and CoinGecko coins, "Jul 26, 2002" on ETFs,
   "January 22, 1993" on indexes. Every profile date row now goes through `ProfileDateFormat.display`.
4. **A stray divider.** "more" on the stock card expanded a placeholder block that drew a lone 1pt
   rule above the real one (`getAdditionalInfo()` always returned nil).
5. **Dead links.** "N/A" (stock) became `https://N/A` and "" (coin, index) a bare `https://`, both
   drawn as a blue tappable link. `profileLinkURL` decides; a value it rejects is plain text.
6. **ETF Holdings & Risk fabrications.** "Top 0 Weight: 0%" with a green "Well Diversified" badge
   for a fund with NO holdings; "The Ingredients" over an empty strip; "Others 100.0%" for a bond
   fund with no sector breakdown; an empty allocation bar; and a degraded `/profile` or
   `/holdings-risk` copy replacing the detail's correct one.

The behaviour of the two pure helpers is EXECUTED by
`test_ios_overview_deepcheck_2026_12_21_i1b_runtime.py` (it runs the Swift interpreter, so it
needs a build slot). This file executes no Swift; it only proves the views are wired to them.

Rules (testing.md §3): comments are stripped with the string-aware stripper shared from
`test_ios_chat_web_sources` (a naive `//` cut would eat `"https://"` literals), every scan is
brace-bounded to the declaration it checks, and each guard was mutation-checked by hand.
"""
import re
from pathlib import Path

import pytest

from test_ios_chat_web_sources import _decl_block, _strip_comments

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_ORG = _IOS / "Views/Organisms"

_PERFORMANCE = _ORG / "TickerDetailPerformanceSection.swift"
_RELATED = _ORG / "TickerDetailRelatedSection.swift"
_STOCK_PROFILE = _ORG / "TickerDetailCompanyProfileSection.swift"
_ETF_PROFILE = _ORG / "ETFProfileSection.swift"
_INDEX_PROFILE = _ORG / "IndexDetailProfileSection.swift"
_CRYPTO_PROFILE = _ORG / "CryptoProfileSection.swift"
_ETF_SNAPSHOTS = _ORG / "ETFDetailSnapshotsSection.swift"
_PROFILE_ROW = _IOS / "Views/Molecules/CompanyProfileRow.swift"
_BROWSER = _IOS / "Views/Modifiers/InAppBrowser.swift"
_DATE_FORMAT = _IOS / "Core/Utilities/ProfileDateFormat.swift"
_STOCK_SERVICE = _REPO / "backend/app/services/stock_overview_service.py"


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved — repoint this guard, never let it skip"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _struct(path: Path, name: str) -> str:
    """The brace-bound body of `struct <name>` (the `#Preview` after it is excluded)."""
    return _decl_block(_code(path), f"struct {name}")


def _body(path: Path, name: str) -> str:
    return _decl_block(_struct(path, name), "var body: some View")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _only_wrapped_by(body: str, condition: str) -> str:
    """Assert `body` is exactly `{ if <condition> { … } }` and return the `if` block.

    Stronger than "the guard appears before the title": anything drawn OUTSIDE the guard (a
    title, a card fill, a spacer) fails this.
    """
    assert condition in body, f"the guard `if {condition}` is gone"
    block = _decl_block(body, f"if {condition}")
    remainder = _flat(body.replace(block, "", 1))
    assert remainder == f"{{ if {condition} }}", (
        f"something is drawn outside `if {condition}`: {remainder!r}")
    return block


# ── 1. Empty Performance / Related render nothing ───────────────────────────────────────────────

def test_performance_card_renders_nothing_without_periods_or_summary():
    block = _only_wrapped_by(
        _body(_PERFORMANCE, "TickerDetailPerformanceSection"),
        "!periods.isEmpty || benchmarkSummary != nil",
    )
    # The whole card — title, grid, summary AND its fill — lives inside the guard.
    for token in ('Text("Performance")', "LazyVGrid(columns: columns", ".cardFill()",
                  "PerformanceBenchmarkRow(summary: summary"):
        assert token in block, f"{token} moved outside the empty-card guard"


def test_performance_grid_and_divider_need_tiles():
    """A summary with no tiles draws no empty grid and no divider under the title."""
    body = _body(_PERFORMANCE, "TickerDetailPerformanceSection")
    grid_guard = _decl_block(body, "if !periods.isEmpty {")
    assert "LazyVGrid(columns: columns" in grid_guard
    summary = _decl_block(body, "if let summary = benchmarkSummary")
    divider_guard = _decl_block(summary, "if !periods.isEmpty")
    assert ".frame(height: 1)" in divider_guard
    assert summary.count(".frame(height: 1)") == 1, "a second, unguarded divider"


def test_related_strip_renders_nothing_when_empty():
    block = _only_wrapped_by(_body(_RELATED, "TickerDetailRelatedSection"),
                             "!relatedTickers.isEmpty")
    assert 'Text("People Also Check")' in block
    assert "ForEach(relatedTickers)" in block


# ── 2-4. The stock Company Profile card ─────────────────────────────────────────────────────────

def test_stock_profile_labels_the_ipo_date_as_ipo_date():
    struct = _struct(_STOCK_PROFILE, "TickerDetailCompanyProfileSection")
    assert 'label: "Founded"' not in struct, (
        "`profile.founded` is FMP's ipoDate — Apple read 'Founded 1980-12-12'")
    rows = re.findall(r'CompanyProfileRow\(label:\s*"([^"]+)",\s*value:\s*([^\n]*?profile\.founded[^\n]*)\)',
                      struct)
    assert len(rows) == 1, f"expected exactly one row fed profile.founded, got {rows}"
    label, value = rows[0]
    assert label == "IPO Date"
    assert value.replace(" ", "") == "ProfileDateFormat.display(profile.founded)", value


def test_backend_still_fills_founded_from_ipo_date():
    """The label and its source move together: if the backend ever sends a real founding year
    under `founded`, the "IPO Date" label becomes the lie and this fails first."""
    src = _STOCK_SERVICE.read_text(encoding="utf-8")
    assert re.search(r'founded\s*=\s*profile\.get\("ipoDate"\)', src), (
        "_build_company_profile no longer fills `founded` from ipoDate — re-check the iOS label")


def test_stock_profile_has_no_placeholder_expansion_or_stray_divider():
    struct = _struct(_STOCK_PROFILE, "TickerDetailCompanyProfileSection")
    assert "getAdditionalInfo" not in struct
    assert "if isExpanded" not in struct, "the expanded block that drew a lone divider is back"
    # One rule under the description, one above Website — never two stacked.
    assert struct.count(".frame(height: 1)") == 2
    # test_ios_tap_target_guards._more_link_label greps this exact token.
    assert 'Text(isExpanded ? "Show less" : "more")' in struct


_DESCRIPTION_PLACEHOLDER = "No description available."


def test_stock_profile_more_is_hidden_under_a_missing_description():
    """A company FMP has no text for shows the one-line placeholder; a "more" under it expanded
    nothing. The toggle is drawn only when `hasExpandableDescription` holds."""
    struct = _struct(_STOCK_PROFILE, "TickerDetailCompanyProfileSection")
    body = _decl_block(struct, "var body: some View")
    gate = _decl_block(body, "if hasExpandableDescription {")  # exact: no `|| true` widening
    assert 'Text(isExpanded ? "Show less" : "more")' in gate and "isExpanded.toggle()" in gate
    assert body.count("isExpanded.toggle()") == 1, "a second, ungated toggle"
    assert body.count("Button(") == 1 and "Button(" in gate, "the toggle Button is outside the gate"

    predicate = _flat(_decl_block(struct, "private var hasExpandableDescription: Bool"))
    assert "profile.description.trimmingCharacters(in: .whitespacesAndNewlines)" in predicate
    assert "!text.isEmpty" in predicate, "a blank description gets a dead 'more' again"
    assert f'text.caseInsensitiveCompare("{_DESCRIPTION_PLACEHOLDER}") != .orderedSame' in predicate
    # Both conditions must hold (an `||` would show "more" under the placeholder).
    assert "&&" in predicate and "||" not in predicate


@pytest.mark.parametrize("path,pattern", [
    (_STOCK_SERVICE, r'description\s*=\s*profile\.get\("description"\)\s*or\s*"([^"]+)"'),
    (_IOS / "ViewModels/TickerDetailViewModel.swift",
     r'description:\s*stockDetail\?\.description\s*\?\?\s*"([^"]+)"'),
], ids=["backend", "ios_fallback"])
def test_the_hidden_more_matches_the_placeholder_actually_sent(path, pattern):
    """The gate compares against a literal: if either writer rewords its placeholder, the
    dead "more" comes back silently — this fails first instead."""
    src = path.read_text(encoding="utf-8")
    found = re.findall(pattern, src)
    assert found, f"{path.name}: the description placeholder moved — re-point this guard"
    assert set(found) == {_DESCRIPTION_PLACEHOLDER}, found


def test_profile_date_format_header_names_real_tests():
    """Its header names the tests that keep it Foundation-only; a renamed test left it pointing
    at a file that did not exist."""
    raw = _DATE_FORMAT.read_text(encoding="utf-8")
    named = set(re.findall(r"(test_[A-Za-z0-9_]+\.py)", raw))
    assert "test_ios_overview_deepcheck_2026_12_21_i1b_runtime.py" in named
    for name in named:
        assert (_REPO / "backend/tests" / name).exists(), f"ProfileDateFormat.swift names {name}"


# ── 3. Every profile date row goes through the one formatter ────────────────────────────────────

@pytest.mark.parametrize("path,struct_name,label,value", [
    (_STOCK_PROFILE, "TickerDetailCompanyProfileSection", "IPO Date", "profile.founded"),
    (_ETF_PROFILE, "ETFProfileSection", "Inception Date", "displayProfile.inceptionDate"),
    (_INDEX_PROFILE, "IndexDetailProfileSection", "Fund Inception", "profile.inceptionDate"),
    (_CRYPTO_PROFILE, "CryptoProfileSection", "Launch Date", "profile.formattedLaunchDate"),
], ids=["stock", "etf", "index", "crypto"])
def test_profile_date_rows_use_the_shared_formatter(path, struct_name, label, value):
    flat = _flat(_struct(path, struct_name))
    want = f'CompanyProfileRow( label: "{label}", value: ProfileDateFormat.display({value}) )'
    want_tight = f'CompanyProfileRow(label: "{label}", value: ProfileDateFormat.display({value}))'
    assert want in flat or want_tight in flat, (
        f"{struct_name}: the {label!r} row does not print through ProfileDateFormat.display")
    assert flat.count(f'label: "{label}"') == 1


def test_profile_date_format_keeps_its_contract():
    """Other clusters call this exact signature; the runtime test needs it Foundation-only."""
    code = _code(_DATE_FORMAT)
    enum = _decl_block(code, "enum ProfileDateFormat")
    assert "nonisolated static func display(_ raw: String) -> String" in enum
    assert "import SwiftUI" not in code and "import UIKit" not in code
    assert "import Foundation" in code


# ── 5. A website that is not an address is plain text ──────────────────────────────────────────

def test_profile_link_helper_keeps_its_contract():
    code = _code(_BROWSER)
    assert code.count("nonisolated func profileLinkURL(_ raw: String?) -> URL?") == 1
    fn = _decl_block(code, "nonisolated func profileLinkURL(_ raw: String?) -> URL?")
    for token in ('"n/a"', '"null"', '"—"', '"-"', 'hasPrefix("https://")', 'host.contains(".")',
                  "url.user == nil"):
        assert token in fn, f"profileLinkURL lost {token}"


def test_link_row_draws_a_button_only_for_a_real_address():
    body = _body(_PROFILE_ROW, "CompanyProfileLinkRow")
    head = "if profileLinkURL(value) != nil"
    assert _flat(body).startswith("{ " + head), "the link/plain decision is not the whole body"
    link = _decl_block(body, head)
    rest = body[body.index(link) + len(link):]
    assert rest.lstrip().startswith("else"), "no plain-text branch"
    plain = _decl_block(rest, "else")
    assert "Button(" in link and 'Image(systemName: "arrow.up.right")' in link
    assert "Button(" not in plain and "arrow.up.right" not in plain
    assert "CompanyProfileRow(label: label, value: displayValue" in plain
    assert body.count("Button(") == 1


@pytest.mark.parametrize("path,struct_name,value,on_tap,entry", [
    (_STOCK_PROFILE, "TickerDetailCompanyProfileSection", "profile.website", "onWebsiteTap", None),
    # ETF (final review 2026-12-22, ios-models-views-1): the row draws and taps ONE string,
    # `shown`, which the body feeds from `displayWebsite` (the displayed copy's address, else the
    # other loaded copy's usable one) — pinned in full by test_ios_overview_final_2026_12_22_etf.py.
    (_ETF_PROFILE, "ETFProfileSection", "shown", "tap", "websiteRow(displayWebsite)"),
    (_INDEX_PROFILE, "IndexDetailProfileSection", "profile.website", "onWebsiteTap", None),
    (_CRYPTO_PROFILE, "CryptoProfileSection", "profile.website", "onWebsiteTap", None),
], ids=["stock", "etf", "index", "crypto"])
def test_profile_sections_route_website_through_the_link_row(path, struct_name, value, on_tap, entry):
    struct = _struct(path, struct_name)
    flat = _flat(struct)
    assert (f'CompanyProfileLinkRow(label: "Website", value: {value}, onTap: {on_tap})' in flat
            or f'CompanyProfileLinkRow( label: "Website", value: {value}, onTap: {on_tap} )'
            in flat), f"{struct_name}: Website is not a CompanyProfileLinkRow"
    if entry is not None:
        assert entry in _flat(_body(path, struct_name)), f"{struct_name}: the body no longer draws {entry}"
    # The only Button left in a section is its "more" toggle; no hand-drawn link arrow.
    assert struct.count("Button(") == 1, f"{struct_name}: a hand-rolled link Button is back"
    assert "arrow.up.right" not in struct


def test_crypto_whitepaper_row_is_hidden_unless_it_is_an_address():
    struct = _struct(_CRYPTO_PROFILE, "CryptoProfileSection")
    guard = "if let whitepaper = profile.whitepaper, profileLinkURL(whitepaper) != nil"
    assert guard in struct
    assert 'CompanyProfileLinkRow(label: "Whitepaper"' in _decl_block(struct, guard)
    assert struct.count('label: "Whitepaper"') == 1


# ── 6. ETF Holdings & Risk ──────────────────────────────────────────────────────────────────────

def test_concentration_meter_never_badges_an_unmeasured_fund():
    struct = _struct(_ETF_SNAPSHOTS, "ETFConcentrationMeter")
    measured = _decl_block(struct, "private var hasMeasuredWeight: Bool")
    for token in ("concentration.topN > 0", "concentration.weight > 0",
                  "concentration.weight.isFinite"):
        assert token in measured, f"hasMeasuredWeight lost {token}"
    body = _decl_block(struct, "var body: some View")
    gated = _decl_block(body, "if hasMeasuredWeight {")
    assert "labelRow" in gated and "meterBar" in gated
    outside = body.replace(gated, "", 1)
    assert "labelRow" not in outside and "meterBar" not in outside, (
        "the badge / meter is drawn outside the measured-weight guard")
    # The badge text and colour live ONLY in the gated pieces.
    rest = struct
    for piece in ("private var labelRow: some View", "private var meterBar: some View"):
        rest = rest.replace(_decl_block(struct, piece), "", 1)
    assert "level.label" not in rest and "level.color" not in rest


def test_holdings_strip_renders_nothing_when_empty():
    block = _only_wrapped_by(_body(_ETF_SNAPSHOTS, "ETFTopHoldingsRow"), "!holdings.isEmpty")
    assert 'Text("The Ingredients")' in block


def test_sectors_never_invent_an_others_row_for_an_empty_list():
    struct = _struct(_ETF_SNAPSHOTS, "ETFSectorsView")
    rows = _decl_block(struct, "private var allRows")
    assert "if !sectors.isEmpty && othersWeight > 0.1" in rows
    body = _decl_block(struct, "var body: some View")
    empty = _decl_block(body, "if sectors.isEmpty")
    assert 'Text("Sector data not available")' in empty
    rest = body[body.index(empty) + len(empty):]
    assert rest.lstrip().startswith("else")
    assert "ForEach(Array(allRows.enumerated())" in _decl_block(rest, "else")


def test_allocation_bar_says_not_available_instead_of_an_empty_bar():
    struct = _struct(_ETF_SNAPSHOTS, "ETFAssetAllocationBar")
    body = _decl_block(struct, "var body: some View")
    empty = _decl_block(body, "if segments.isEmpty")
    assert 'Text("Allocation not available")' in empty and "GeometryReader" not in empty
    rest = body[body.index(empty) + len(empty):]
    assert "allocationBar" in _decl_block(rest, "else")
    assert "GeometryReader" not in body, "the bar is drawn outside the not-available branch"
    # A "0.00" total (a fund with no measured AUM) is not printed as a size.
    assert "Text(allocation.totalAssets)" not in struct
    assert '"0.00"' in _decl_block(struct, "private var totalAssetsText: String?")


@pytest.mark.parametrize("path,struct_name,fallback,ranked", [
    (_ETF_SNAPSHOTS, "ETFHoldingsRiskCard", "liveData ?? holdingsRisk",
     "Self.knownPartCount(live) >= Self.knownPartCount(holdingsRisk) ? live : holdingsRisk"),
    (_ETF_PROFILE, "ETFProfileSection", "liveProfile ?? profile",
     "Self.knownFieldCount(live) >= Self.knownFieldCount(profile) ? live : profile"),
], ids=["holdings_risk", "profile"])
def test_a_degraded_live_copy_never_replaces_a_fuller_detail_copy(path, struct_name, fallback, ranked):
    struct = _struct(path, struct_name)
    assert fallback not in struct, f"{struct_name}: the live copy wins blindly again"
    assert ranked in _flat(struct)


# ── vacuity controls ────────────────────────────────────────────────────────────────────────────

def test_the_scans_are_not_vacuous():
    # The stripper really strips: the stock card's own comment quotes the old wrong label.
    raw = _STOCK_PROFILE.read_text(encoding="utf-8")
    assert "Founded 1980-12-12" in raw, "the explanatory comment moved — re-point this control"
    assert "Founded 1980-12-12" not in _code(_STOCK_PROFILE)
    # ...and keeps string literals that contain `//`.
    assert '"https://"' in _code(_BROWSER)
    # Every bounded declaration is real code, not a stub.
    for path, name, minimum in [
        (_PERFORMANCE, "TickerDetailPerformanceSection", 900),
        (_RELATED, "TickerDetailRelatedSection", 500),
        (_STOCK_PROFILE, "TickerDetailCompanyProfileSection", 1500),
        (_ETF_PROFILE, "ETFProfileSection", 1500),
        (_INDEX_PROFILE, "IndexDetailProfileSection", 1200),
        (_CRYPTO_PROFILE, "CryptoProfileSection", 1200),
        (_PROFILE_ROW, "CompanyProfileLinkRow", 700),
        (_ETF_SNAPSHOTS, "ETFConcentrationMeter", 1500),
        (_ETF_SNAPSHOTS, "ETFSectorsView", 1200),
        (_ETF_SNAPSHOTS, "ETFAssetAllocationBar", 1200),
        (_ETF_SNAPSHOTS, "ETFTopHoldingsRow", 400),
    ]:
        assert len(_struct(path, name)) > minimum, f"{name} is suspiciously small"
    # The wrapper check bites: a body with a title outside its guard is rejected.
    with pytest.raises(AssertionError):
        _only_wrapped_by('{ Text("T") if !x.isEmpty { Text("y") } }', "!x.isEmpty")
