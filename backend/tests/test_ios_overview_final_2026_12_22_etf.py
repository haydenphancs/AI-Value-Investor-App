"""Overview final review 2026-12-22, cluster ios-etf — finding ios-models-views-1.

The ETF Website row and its tap read TWO copies of the profile. `ETFProfileSection` draws
`displayProfile.website` — the live `GET /etfs/{s}/profile` copy whenever it knows at least as
many fields as the detail's own copy — and `CompanyProfileLinkRow` draws a blue link with an
arrow whenever `profileLinkURL(<drawn value>)` is non-nil. The tap was a bare `() -> Void` whose
handler, `ETFDetailViewModel.handleWebsiteTap()`, re-read `etfData?.etfProfile.website`: the
DETAIL's copy. A healthy, day-cached `/profile` beside a detail rebuilt from a degraded
fundamentals bundle (website "", Issuer "—") drew "ssga.com" as a working link whose tap logged a
warning and opened nothing.

Fix: ONE source. The section hands the tap the string the row draws (`websiteRow(_ shown:)`:
`value: shown` and `onWebsiteTap(shown)`, fed `displayProfile.website`), and the view model opens
`profileLinkURL(website)` of the string it is given, logging a warning with the symbol when that
is nil. A value `profileLinkURL` refuses stays a plain row (the row's own rule, unchanged).

Follow-up from the verifier's collateral notes (same day):
- `displayProfile` ranks WHOLE copies, so a live copy that knew as much but had lost its website
  hid the detail's working address behind a plain "—". The row is now fed `displayWebsite`: the
  displayed copy's address, unless `profileLinkURL` refuses it while the other loaded copy holds
  one it accepts. Still ONE string for the row and the tap.
- `fetchLiveProfile` reported a failed `/profile` only through `print`, which never reaches the
  device log. It now logs a `Logger` warning with the symbol, and skips a cancelled `.task`.

There is no XCTest target, so these are SOURCE SCANS (comments stripped with the string-aware
stripper shared from `test_ios_chat_web_sources`, each brace-bound to the declaration it checks;
testing.md §3) plus a Python MODEL of the row/tap pair run against outlier profiles, pinned to the
Swift text. Each scan was mutation-checked by hand, in memory: see
`test_the_scans_bite_on_the_reverted_wiring`.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

import pytest

from test_ios_chat_web_sources import _decl_block, _strip_comments

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_SECTION = _IOS / "Views/Organisms/ETFProfileSection.swift"
_OVERVIEW = _IOS / "Views/Organisms/ETFDetailOverviewContent.swift"
_SCREEN = _IOS / "Views/Screens/ETFDetailView.swift"
_VM = _IOS / "ViewModels/ETFDetailViewModel.swift"
_LINK_ROW = _IOS / "Views/Molecules/CompanyProfileRow.swift"

_HANDLER = "func handleWebsiteTap(_ website: String)"
_WEBSITE_ROW = "private func websiteRow(_ shown: String) -> some View"


# ── helpers ──────────────────────────────────────────────────────────────────


def _raw(path: Path) -> str:
    assert path.exists(), f"{path} moved — repoint this guard, never let it skip"
    return path.read_text(encoding="utf-8")


def _code(path: Path) -> str:
    return _strip_comments(_raw(path))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _section_struct(code: Optional[str] = None) -> str:
    return _decl_block(code if code is not None else _code(_SECTION), "struct ETFProfileSection")


def _section_body(code: Optional[str] = None) -> str:
    return _decl_block(_section_struct(code), "var body: some View")


def _website_row(code: Optional[str] = None) -> str:
    return _decl_block(_section_struct(code), _WEBSITE_ROW)


def _handler(code: Optional[str] = None) -> str:
    return _decl_block(code if code is not None else _code(_VM), _HANDLER)


def _ordered(text: str, tokens: list) -> None:
    at = -1
    for token in tokens:
        nxt = text.find(token, at + 1)
        assert nxt > at, f"{token!r} missing or out of order in:\n{text}"
        at = nxt


# ── 1. The section: the row draws and taps ONE string ────────────────────────


def check_section_tap_type(code: Optional[str] = None) -> None:
    struct = _flat(_section_struct(code))
    assert "var onWebsiteTap: ((String) -> Void)?" in struct, (
        "the section's tap no longer receives the address the row drew")
    assert "var onWebsiteTap: (() -> Void)?" not in struct, "the argument-less tap is back"


def check_body_feeds_the_row_from_the_displayed_profile(code: Optional[str] = None) -> None:
    body = _flat(_section_body(code))
    assert body.count("websiteRow(displayWebsite)") == 1, (
        "the Website row is no longer fed the displayed address (`displayWebsite`)")
    assert body.count("websiteRow(") == 1, "a second Website row"
    # The body draws no Website row of its own and never calls the tap directly.
    assert "CompanyProfileLinkRow(" not in body, "a Website row is drawn outside `websiteRow`"
    assert 'label: "Website"' not in body
    assert "onWebsiteTap" not in body, "the body wires the tap around `websiteRow`"


def check_website_row_is_one_string(code: Optional[str] = None) -> None:
    struct = _flat(_section_struct(code))
    row = _flat(_website_row(code))
    _ordered(row, [
        "let tap: (() -> Void)?",
        "if let onWebsiteTap {",
        "tap = { onWebsiteTap(shown) }",
        "} else {",
        "tap = nil",
        'return CompanyProfileLinkRow(label: "Website", value: shown, onTap: tap)',
    ])
    # `shown` is the only address in the helper: no second copy is read for either half.
    for stray in ("profile.", "displayProfile", "liveProfile", "etfData", "website"):
        assert stray not in row, f"`websiteRow` reads {stray!r} beside its one parameter"
    # The ONLY call of the tap in the whole section hands back `shown`, and there is one row.
    assert re.findall(r"onWebsiteTap\(([^)]*)\)", struct) == ["shown"], (
        "the tap is called with something other than the drawn address")
    assert struct.count("CompanyProfileLinkRow(") == 1
    assert struct.count('label: "Website"') == 1


_DISPLAY_WEBSITE = "private var displayWebsite: String"
_DISPLAY_WEBSITE_BODY = (
    "{ let shown = displayProfile.website "
    "if profileLinkURL(shown) != nil { return shown } "
    "let usable = [liveProfile?.website, profile.website] .compactMap { $0 } "
    ".first { profileLinkURL($0) != nil } "
    "return usable ?? shown }"
)


def check_display_website_rule(code: Optional[str] = None) -> None:
    """The row's address: the displayed copy's when usable, else the other loaded copy's usable
    one, else the displayed copy's as sent. Pinned verbatim: `_display_website` models it."""
    struct = _section_struct(code)
    assert _flat(struct).count(_DISPLAY_WEBSITE) == 1
    block = _flat(_decl_block(struct, _DISPLAY_WEBSITE))
    assert block == _DISPLAY_WEBSITE_BODY, f"`displayWebsite` changed — update the model too:\n{block}"


def test_the_section_tap_receives_the_drawn_address():
    check_section_tap_type()


def test_the_row_is_fed_the_displayed_profiles_address():
    check_body_feeds_the_row_from_the_displayed_profile()


def test_the_row_draws_and_taps_one_string():
    check_website_row_is_one_string()


def test_the_website_falls_back_per_field_to_the_other_usable_copy():
    check_display_website_rule()


def test_the_displayed_profile_rule_is_the_modelled_one():
    """The model below picks the displayed copy exactly as the Swift does."""
    struct = _section_struct()
    display = _flat(_decl_block(struct, "private var displayProfile: ETFProfile"))
    assert display == ("{ guard let live = liveProfile else { return profile } return "
                       "Self.knownFieldCount(live) >= Self.knownFieldCount(profile) ? live : profile }")
    count = _flat(_decl_block(struct, "private static func knownFieldCount(_ p: ETFProfile) -> Int"))
    assert ("[p.description, p.etfCompany, p.assetClass, p.inceptionDate, p.domicile, "
            "p.indexTracked, p.website]") in count
    assert '!["—", "-", "N/A", "n/a"].contains(text)' in count
    # The link row decides link-or-plain on the value it is GIVEN, and its button only taps.
    link_row = _flat(_decl_block(_code(_LINK_ROW), "struct CompanyProfileLinkRow"))
    assert "var onTap: (() -> Void)?" in link_row
    assert "if profileLinkURL(value) != nil {" in link_row
    assert "Button(action: { onTap?() })" in link_row


# ── 2. The wiring: overview content and screen pass the String through ───────


def check_overview_forwards_the_string_tap(code: Optional[str] = None) -> None:
    struct = _decl_block(code if code is not None else _code(_OVERVIEW), "struct ETFDetailOverviewContent")
    flat = _flat(struct)
    assert "var onWebsiteTap: ((String) -> Void)?" in flat
    call = _flat(_decl_block_paren(struct, "ETFProfileSection("))
    assert call == "( profile: etfData.etfProfile, symbol: etfData.symbol, onWebsiteTap: onWebsiteTap )", (
        f"the section is no longer handed the view model's tap unchanged: {call}")


def _decl_block_paren(src: str, prefix: str) -> str:
    at = src.find(prefix)
    assert at != -1, f"{prefix!r} not found — this scan has drifted"
    start = src.index("(", at)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                return src[start: i + 1]
    pytest.fail("unbalanced parentheses")


def test_the_overview_forwards_the_string_tap():
    check_overview_forwards_the_string_tap()


def test_the_screen_wires_the_view_models_handler():
    screen = _code(_SCREEN)
    call = _flat(_decl_block_paren(screen, "ETFDetailOverviewContent("))
    assert "onWebsiteTap: viewModel.handleWebsiteTap," in call


# ── 3. The view model opens the string it is given ───────────────────────────


def check_handler_opens_the_given_address(code: Optional[str] = None) -> None:
    vm = code if code is not None else _code(_VM)
    body = _flat(_handler(vm))
    _ordered(body, [
        "guard let url = profileLinkURL(website) else {",
        "log.warning(",
        "self.etfSymbol",
        "\\(website, privacy: .public)",
        "return",
        "openExternal(url, into: &browserLink)",
    ])
    assert "etfData" not in body and "etfProfile" not in body, (
        "the handler reads the detail's copy again instead of the drawn address")
    assert "URL(string:" not in body and "https://" not in body, "a hand-built URL is back"
    # One handler, taking the String: the argument-less overload (which re-read the detail) is gone,
    # and nothing else in the view model reads the detail's website for a tap.
    assert len(re.findall(r"\bfunc handleWebsiteTap\(", vm)) == 1
    assert "func handleWebsiteTap()" not in vm
    assert "etfProfile.website" not in vm


def test_the_handler_opens_the_address_it_is_given():
    check_handler_opens_the_given_address()


# ── 4. Model: the drawn link and the opened address agree on outlier profiles ─


_PLACEHOLDERS = {"—", "–", "-", "--", "n/a", "na", "null", "nil", "none"}


def _link_url(raw: Optional[str]) -> Optional[str]:
    """Python mirror of `profileLinkURL` (InAppBrowser.swift), enough for the row/tap pair."""
    if raw is None:
        return None
    text = raw.strip()
    if not text or text.lower() in _PLACEHOLDERS or re.search(r"\s", text):
        return None
    lower = text.lower()
    if lower.startswith(("https://", "http://")):
        candidate = text
    elif "://" in lower:
        return None
    elif text.startswith("//"):
        candidate = "https:" + text
    else:
        candidate = "https://" + text
    parts = urlsplit(candidate)
    host = parts.hostname or ""
    if parts.scheme.lower() not in ("http", "https") or parts.username or parts.password:
        return None
    if "." not in host or any(label == "" for label in host.split(".")):
        return None
    return candidate


_FIELDS = ("description", "etf_company", "asset_class", "inception_date", "domicile",
           "index_tracked", "website")


def _profile(website: str, known: int) -> dict:
    """A profile with `known` real text fields besides the website, the rest "—"."""
    p = {f: "—" for f in _FIELDS}
    for f in _FIELDS[:known]:
        if f != "website":
            p[f] = f"real {f}"
    p["website"] = website
    return p


def _known(p: dict) -> int:
    return sum(1 for f in _FIELDS
               if p[f].strip() and p[f].strip() not in ("—", "-", "N/A", "n/a"))


def _displayed(detail: dict, live: Optional[dict]) -> dict:
    if live is None:
        return detail
    return live if _known(live) >= _known(detail) else detail


def _display_website(detail: dict, live: Optional[dict]) -> str:
    """Python mirror of `displayWebsite` (pinned verbatim by `check_display_website_rule`)."""
    shown = _displayed(detail, live)["website"]
    if _link_url(shown) is not None:
        return shown
    usable = next((w for w in (live["website"] if live else None, detail["website"])
                   if w is not None and _link_url(w) is not None), None)
    return usable if usable is not None else shown


def _render(detail: dict, live: Optional[dict],
            tap_value: Callable[[dict, dict], str]) -> tuple:
    """(row draws a link?, URL the tap opens or None) for one render of the section."""
    shown = _display_website(detail, live)
    draws_link = _link_url(shown) is not None
    opened = _link_url(tap_value(detail, shown)) if draws_link else None
    return draws_link, opened


def _fixed(detail: dict, shown: str) -> str:
    return shown                       # websiteRow(displayWebsite) → onWebsiteTap(shown)


def _old(detail: dict, shown: str) -> str:
    return detail["website"]           # handleWebsiteTap() re-read etfData.etfProfile.website


_CASES = [
    # (id, detail, live) — the detail copy, then the section's own /profile copy (None = failed)
    ("degraded_detail_healthy_live", _profile("", 3), _profile("ssga.com", 7)),
    ("detail_placeholder_live_healthy", _profile("N/A", 2), _profile("https://www.ssga.com", 7)),
    ("tie_goes_to_live", _profile("vanguard.com", 6), _profile("ishares.com", 6)),
    ("live_wins_with_blank_site", _profile("ssga.com", 2), _profile("", 7)),
    ("live_failed", _profile("ssga.com", 7), None),
    ("live_failed_detail_blank", _profile("", 7), None),
    ("live_degraded_detail_wins", _profile("ssga.com", 7), _profile("", 1)),
    ("whitespace_padded", _profile("  ssga.com  ", 2), _profile(" invesco.com ", 7)),
    ("placeholder_dash", _profile("ssga.com", 1), _profile("—", 7)),
    ("double_scheme", _profile("ssga.com", 1), _profile("https://https://ssga.com", 7)),
    ("host_without_dot", _profile("ssga.com", 1), _profile("localhost", 7)),
    ("inner_space", _profile("ssga.com", 1), _profile("ss ga.com", 7)),
    ("other_scheme", _profile("ssga.com", 1), _profile("javascript://x.com", 7)),
    ("both_blank", _profile("", 2), _profile("", 7)),
    ("both_placeholder", _profile("N/A", 2), _profile("—", 7)),
    ("detail_wins_blank_live_usable", _profile("", 7), _profile("ishares.com", 1)),
    ("live_n_a_detail_padded", _profile("  ssga.com ", 1), _profile("N/A", 7)),
]


@pytest.mark.parametrize("detail,live", [(d, l) for _, d, l in _CASES], ids=[c[0] for c in _CASES])
def test_a_drawn_link_always_opens_the_drawn_address(detail, live):
    draws_link, opened = _render(detail, live, _fixed)
    shown = _display_website(detail, live)
    if draws_link:
        assert opened is not None, "a link is drawn whose tap opens nothing"
        assert opened == _link_url(shown), "the tap opens a different address than the row shows"
    else:
        # A refused value is a plain row: no button, nothing to open (degraded, never a dead link).
        assert opened is None


def test_the_model_reproduces_the_reported_dead_link_under_the_old_wiring():
    """Control: the old detail-only handler fails the finding's own scenario, so the model bites."""
    detail, live = _profile("", 3), _profile("ssga.com", 7)
    assert _render(detail, live, _old) == (True, None)
    assert _render(detail, live, _fixed) == (True, "https://ssga.com")
    # …and opened the detail's address under a live copy showing another site.
    detail, live = _profile("vanguard.com", 6), _profile("ishares.com", 6)
    assert _render(detail, live, _old) == (True, "https://vanguard.com")
    assert _render(detail, live, _fixed) == (True, "https://ishares.com")


@pytest.mark.parametrize("detail,live,expected", [
    # The displayed (live) copy lost its address; the detail holds one → the detail's is linked.
    (_profile("ssga.com", 2), _profile("", 7), (True, "https://ssga.com")),
    (_profile("ssga.com", 2), _profile("N/A", 7), (True, "https://ssga.com")),
    (_profile("ssga.com", 1), _profile("https://https://ssga.com", 7), (True, "https://ssga.com")),
    (_profile("  ssga.com ", 1), _profile("localhost", 7), (True, "https://ssga.com")),
    # The displayed (detail) copy lost its address; the live copy holds one → the live one.
    (_profile("", 7), _profile("ishares.com", 1), (True, "https://ishares.com")),
    # The displayed copy's usable address always wins over the other copy's.
    (_profile("vanguard.com", 6), _profile("ishares.com", 6), (True, "https://ishares.com")),
    (_profile("vanguard.com", 7), _profile("ishares.com", 1), (True, "https://vanguard.com")),
    # Neither usable → a plain row, nothing to open (never a dead link, never a made-up one).
    (_profile("", 2), _profile("", 7), (False, None)),
    (_profile("N/A", 2), _profile("ftp://ssga.com", 7), (False, None)),
    (_profile("", 7), None, (False, None)),
])
def test_a_usable_address_is_never_hidden_behind_a_blank_one(detail, live, expected):
    assert _render(detail, live, _fixed) == expected


@pytest.mark.parametrize("detail,live,kept", [
    (_profile("N/A", 2), _profile("—", 7), "—"),          # live displayed: its own value, as sent
    (_profile("N/A", 7), _profile("—", 1), "N/A"),        # detail displayed: its own value, as sent
    (_profile("N/A", 7), None, "N/A"),
])
def test_when_neither_copy_is_usable_the_displayed_value_is_kept_as_sent(detail, live, kept):
    assert _display_website(detail, live) == kept


def test_the_whole_copy_rule_alone_hid_the_working_address():
    """Control: feeding the row `displayProfile.website` (the pre-follow-up wiring) hides it."""
    detail, live = _profile("ssga.com", 2), _profile("", 7)
    assert _displayed(detail, live)["website"] == ""
    assert _link_url(_displayed(detail, live)["website"]) is None
    assert _render(detail, live, _fixed) == (True, "https://ssga.com")


@pytest.mark.parametrize("raw,url", [
    ("ssga.com", "https://ssga.com"),
    ("  ssga.com\n", "https://ssga.com"),
    ("HTTP://ssga.com", "HTTP://ssga.com"),
    ("//ssga.com", "https://ssga.com"),
    ("", None), ("   ", None), ("—", None), ("N/A", None), ("null", None),
    ("https://", None), ("https://https://ssga.com", None), ("apple.", None), ("localhost", None),
    ("ftp://ssga.com", None), ("ss ga.com", None), ("https://u:p@ssga.com", None), (None, None),
])
def test_the_link_mirror_refuses_what_the_swift_refuses(raw, url):
    assert _link_url(raw) == url


def test_the_link_mirror_follows_the_swift_rules():
    """The mirror's placeholder set and scheme rules are the Swift helper's."""
    helper = _flat(_decl_block(_code(_IOS / "Views/Modifiers/InAppBrowser.swift"),
                               "nonisolated func profileLinkURL(_ raw: String?) -> URL?"))
    assert 'let placeholders: Set<String> = ["—", "–", "-", "--", "n/a", "na", "null", "nil", "none"]' in helper
    _ordered(helper, ['lower.hasPrefix("https://") || lower.hasPrefix("http://")',
                      'lower.contains("://")', 'text.hasPrefix("//")', '"https://" + text',
                      "url.user == nil, url.password == nil", 'host.contains(".")'])


# ── 5. The live /profile fetch fails loudly, in the device log ───────────────


_FETCH = "private func fetchLiveProfile() async"


def check_live_fetch_logs_its_failure(code: Optional[str] = None) -> None:
    c = code if code is not None else _code(_SECTION)
    assert "import OSLog" in c[: c.find("struct ETFProfileSection")], "Logger is not imported"
    struct = _section_struct(c)
    assert ('private static let log = Logger(subsystem: "com.phan.caydex", category: "etf-profile")'
            in _flat(struct))
    assert "print(" not in struct, "a `print` is back: it never reaches the device log"
    fetch = _decl_block(struct, _FETCH)
    caught = _flat(_decl_block(fetch, "catch"))
    _ordered(caught, [
        "guard !Task.isCancelled else { return }",
        'Self.log.warning("[ETFProfile] live /profile failed for \\(symbol, privacy: .public)',
        "\\(String(describing: error), privacy: .public)",
    ])
    assert caught.count("Self.log.warning(") == 1
    # The success path stays a lifecycle line, and only after the copy is stored.
    tried = _flat(fetch[: fetch.find("catch")])
    _ordered(tried, ["self.liveProfile = dto.toDisplayModel()",
                     'Self.log.info("[ETFProfile] live /profile loaded for \\(symbol, privacy: .public)")'])


def test_a_failed_live_profile_is_logged_with_its_symbol():
    check_live_fetch_logs_its_failure()


# ── 6. Vacuity: the stripper strips, and every scan bites on a revert ────────


def test_the_comments_that_quote_the_old_wiring_are_stripped():
    raw = _raw(_SECTION)
    assert "etfData.etfProfile.website" in raw, "the explanatory comment moved — re-point this control"
    assert "etfData.etfProfile.website" not in _code(_SECTION)
    assert len(_section_struct()) > 1500 and len(_handler()) > 150


def _mutate(path: Path, old: str, new: str) -> str:
    code = _code(path)
    assert old in code, f"mutation anchor {old!r} drifted"
    return code.replace(old, new, 1)


_MUTANTS = [
    ("row_fed_detail_copy", check_body_feeds_the_row_from_the_displayed_profile, _SECTION,
     "websiteRow(displayWebsite)", "websiteRow(profile.website)"),
    ("row_fed_whole_copy_only", check_body_feeds_the_row_from_the_displayed_profile, _SECTION,
     "websiteRow(displayWebsite)", "websiteRow(displayProfile.website)"),
    ("website_fallback_dropped", check_display_website_rule, _SECTION,
     "return usable ?? shown", "return shown"),
    ("website_fallback_detail_only", check_display_website_rule, _SECTION,
     "[liveProfile?.website, profile.website]", "[profile.website]"),
    ("website_fallback_unchecked", check_display_website_rule, _SECTION,
     ".first { profileLinkURL($0) != nil }", ".first { !$0.isEmpty }"),
    ("fetch_failure_printed", check_live_fetch_logs_its_failure, _SECTION,
     'Self.log.warning("[ETFProfile] live /profile failed', 'print("[ETFProfile] live /profile failed'),
    ("fetch_cancel_logged_as_failure", check_live_fetch_logs_its_failure, _SECTION,
     "guard !Task.isCancelled else { return }", ""),
    ("fetch_failure_without_symbol", check_live_fetch_logs_its_failure, _SECTION,
     "live /profile failed for \\(symbol, privacy: .public)", "live /profile failed"),
    ("fetch_success_printed", check_live_fetch_logs_its_failure, _SECTION,
     'Self.log.info("[ETFProfile] live /profile loaded', 'print("[ETFProfile] live /profile loaded'),
    ("tap_reads_detail_copy", check_website_row_is_one_string, _SECTION,
     "tap = { onWebsiteTap(shown) }", "tap = { onWebsiteTap(profile.website) }"),
    ("row_draws_second_read", check_website_row_is_one_string, _SECTION,
     'value: shown, onTap: tap', 'value: displayProfile.website, onTap: tap'),
    ("argless_tap_type", check_section_tap_type, _SECTION,
     "var onWebsiteTap: ((String) -> Void)?", "var onWebsiteTap: (() -> Void)?"),
    ("body_extra_row", check_body_feeds_the_row_from_the_displayed_profile, _SECTION,
     "websiteRow(displayWebsite)",
     'websiteRow(displayWebsite)\nCompanyProfileLinkRow(label: "Website", value: profile.website)'),
    ("overview_drops_tap", check_overview_forwards_the_string_tap, _OVERVIEW,
     "onWebsiteTap: onWebsiteTap", "onWebsiteTap: nil"),
    ("handler_rereads_detail", check_handler_opens_the_given_address, _VM,
     "guard let url = profileLinkURL(website) else {",
     "guard let url = profileLinkURL(etfData?.etfProfile.website) else {"),
    ("handler_silent", check_handler_opens_the_given_address, _VM,
     "log.warning(\"ETF \\(self.etfSymbol", "print(\"ETF \\(self.etfSymbol"),
    ("handler_argless", check_handler_opens_the_given_address, _VM,
     _HANDLER, "func handleWebsiteTap()"),
]


@pytest.mark.parametrize("check,path,old,new", [m[1:] for m in _MUTANTS], ids=[m[0] for m in _MUTANTS])
def test_the_scans_bite_on_the_reverted_wiring(check, path, old, new):
    """Each mutant is built in memory from the live source; the live file is never touched."""
    check(_code(path))  # the unmutated source passes
    mutant = _mutate(path, old, new)  # outside `raises`: a drifted anchor must FAIL, not pass
    with pytest.raises(AssertionError):
        check(mutant)
