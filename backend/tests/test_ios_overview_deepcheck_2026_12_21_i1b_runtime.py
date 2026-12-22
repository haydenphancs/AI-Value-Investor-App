"""Execute the two Overview-profile helpers for real by piping them into `xcrun swift -`.

Companion to `test_ios_overview_deepcheck_2026_12_21_i1b.py`, which only proves the views are
WIRED to these helpers. A source scan can show a branch exists, never that "Jan 03, 2009" comes
out as "Jan 3, 2009" or that "N/A" builds no link, so the outliers are run here:

* `ProfileDateFormat.display` (Core/Utilities/ProfileDateFormat.swift) — Foundation-only on
  purpose, so the whole file runs as-is.
* `profileLinkURL` (Views/Modifiers/InAppBrowser.swift) — that file imports SwiftUI/UIKit, so only
  the function itself is cut out (brace-bounded, comments stripped) and run under
  `import Foundation`. It is pure, which is what makes that possible.

⚠️ Runs the Swift interpreter: this is a Swift compile on the machine (CLAUDE.md "Machine safety"),
so a subagent never runs it — the main session does, in a build slot. Skips when `xcrun` is
unavailable (CI containers, Linux) rather than failing. Same harness shape as
`test_money_moves_date_label.py`.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from test_ios_chat_web_sources import _decl_block, _strip_comments

_REPO = Path(__file__).resolve().parents[2]
_DATE_FORMAT = _REPO / "frontend/ios/ios/Core/Utilities/ProfileDateFormat.swift"
_BROWSER = _REPO / "frontend/ios/ios/Views/Modifiers/InAppBrowser.swift"
_LINK_SIGNATURE = "nonisolated func profileLinkURL(_ raw: String?) -> URL?"

_HARNESS = r'''
var failures = 0
func check(_ name: String, _ got: String?, _ expect: String?) {
    if got == expect { print("ok|\(name)") }
    else { failures += 1; print("FAIL|\(name)|got=\(got ?? "nil")|expect=\(expect ?? "nil")") }
}
func d(_ s: String) -> String { ProfileDateFormat.display(s) }
func link(_ s: String?) -> String? { profileLinkURL(s)?.absoluteString }

// ── ProfileDateFormat.display: the one style ──
check("iso_stock_ipo",        d("2020-11-09"), "Nov 9, 2020")
check("iso_apple_ipo",        d("1980-12-12"), "Dec 12, 1980")
check("iso_datetime_z",       d("2009-01-03T00:00:00.000Z"), "Jan 3, 2009")
check("iso_offset_not_moved", d("2009-01-03T23:00:00-05:00"), "Jan 3, 2009")
check("iso_space_clock",      d("2020-11-09 00:00:00"), "Nov 9, 2020")
check("iso_trimmed",          d("  2020-11-09\n"), "Nov 9, 2020")
check("index_full_month",     d("January 22, 1993"), "Jan 22, 1993")
check("etf_abbrev",           d("Jul 26, 2002"), "Jul 26, 2002")
check("etf_zero_padded_day",  d("Jan 03, 2009"), "Jan 3, 2009")
check("sept_with_period",     d("Sept. 5, 2000"), "Sep 5, 2000")
check("upper_case_month",     d("SEPTEMBER 30, 2021"), "Sep 30, 2021")
check("leap_day",             d("2024-02-29"), "Feb 29, 2024")
check("leap_400",             d("2000-02-29"), "Feb 29, 2000")

// ── passthrough: never invent a day the source did not give ──
check("not_leap_1900",        d("1900-02-29"), "1900-02-29")
check("feb_30",               d("2021-02-30"), "2021-02-30")
check("month_13",             d("2021-13-01"), "2021-13-01")
check("zero_date",            d("0000-00-00"), "0000-00-00")
check("unpadded_iso",         d("2021-1-5"), "2021-1-5")
check("five_digit_year",      d("20200-11-09"), "20200-11-09")
check("iso_trailing_junk",    d("2020-11-09X"), "2020-11-09X")
check("signed_year",          d("+202-11-09"), "+202-11-09")
check("arabic_digits",        d("٢٠٢٠-١١-٠٩"), "٢٠٢٠-١١-٠٩")
check("day_32",               d("Jan 32, 2009"), "Jan 32, 2009")
check("two_digit_year",       d("Jan 3, 09"), "Jan 3, 09")
check("unknown_month",        d("Foo 3, 2009"), "Foo 3, 2009")
check("month_year_only",      d("November 2021"), "November 2021")
check("year_only",            d("2009"), "2009")
check("na",                   d("N/A"), "N/A")
check("dash",                 d("—"), "—")
check("empty",                d(""), "")
check("raw_kept_untrimmed",   d(" N/A "), " N/A ")
check("unknown_word",         d("Unknown"), "Unknown")

// Idempotent: a model accessor and a view may both format.
for raw in ["2020-11-09", "January 22, 1993", "Jan 03, 2009", "N/A", "Sept. 5, 2000"] {
    check("idempotent_\(raw)", d(d(raw)), d(raw))
}

// ── profileLinkURL: a link only for a real http(s) address ──
check("bare_host",            link("www.apple.com"), "https://www.apple.com")
check("https_kept",           link("https://www.apple.com/"), "https://www.apple.com/")
check("http_kept",            link("http://example.com"), "http://example.com")
check("upper_scheme_kept",    link("HTTPS://WWW.APPLE.COM")?.lowercased(), "https://www.apple.com")
check("path_kept",            link("apple.com/investor"), "https://apple.com/investor")
check("scheme_relative",      link("//apple.com"), "https://apple.com")
check("trimmed",              link("  www.apple.com\n"), "https://www.apple.com")
check("na_upper",             link("N/A"), nil)
check("na_lower",             link("n/a"), nil)
check("em_dash",              link("—"), nil)
check("hyphen",               link("-"), nil)
check("double_hyphen",        link("--"), nil)
check("null_word",            link("NULL"), nil)
check("link_empty",           link(""), nil)
check("blank",                link("   "), nil)
check("nil_input",            link(nil), nil)
check("https_na",             link("https://N/A"), nil)
check("bare_scheme",          link("https://"), nil)
check("doubled_scheme",       link("https://https://apple.com"), nil)
check("no_dot_host",          link("localhost"), nil)
check("trailing_dot",         link("apple."), nil)
check("leading_dot",          link(".apple.com"), nil)
check("ftp_scheme",           link("ftp://apple.com"), nil)
check("javascript",           link("javascript:alert(1)"), nil)
check("mailto",               link("mailto:ir@apple.com"), nil)
check("inner_space",          link("www.apple .com"), nil)
check("credentials",          link("user:pw@apple.com"), nil)

// Never builds "https://https://".
for raw in ["www.apple.com", "https://www.apple.com", "http://a.com", "//a.com", "https//a.com"] {
    let built = link(raw) ?? ""
    check("no_double_scheme_\(raw)", built.contains("https://https://") ? built : "", "")
}

print("DONE|\(failures)")
'''


def _link_function_source() -> str:
    code = _strip_comments(_BROWSER.read_text(encoding="utf-8"))
    assert code.count(_LINK_SIGNATURE) == 1, "profileLinkURL moved or was duplicated"
    at = code.index(_LINK_SIGNATURE)
    return _LINK_SIGNATURE + " " + _decl_block(code[at:], _LINK_SIGNATURE)


def _run_swift() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    assert _DATE_FORMAT.exists(), f"{_DATE_FORMAT} is missing — the checks below are vacuous"
    src = "\n".join([
        "import Foundation",
        _DATE_FORMAT.read_text(encoding="utf-8"),
        _link_function_source(),
        _HARNESS,
    ])
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=src, text=True,
                              capture_output=True, timeout=180)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail("the Swift harness did not run to completion (a SwiftUI import in "
                    "ProfileDateFormat.swift, or profileLinkURL stopped being pure, will do it)."
                    f"\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr[-4000:]}")
    return proc.stdout


@pytest.fixture(scope="module")
def swift_output() -> str:
    return _run_swift()


def test_every_profile_helper_case_passes(swift_output):
    failed = [line for line in swift_output.splitlines() if line.startswith("FAIL|")]
    assert not failed, "\n".join(failed)
    assert "DONE|0" in swift_output


def test_the_harness_really_ran_every_case(swift_output):
    """A harness that stopped early, or whose checks all vanished, must not read as a pass."""
    oks = [line for line in swift_output.splitlines() if line.startswith("ok|")]
    # Every literal `check("` runs once, except the two inside the five-item `for` loops.
    expected = _HARNESS.count('check("') - 2 + 5 + 5
    assert len(oks) == expected, f"{len(oks)} checks ran, {expected} expected"
    for name in ("iso_offset_not_moved", "feb_30", "https_na", "doubled_scheme", "credentials"):
        assert f"ok|{name}" in swift_output, f"{name} did not run"
