"""MarketSubjectName.swift, EXECUTED: every index and commodity name it gives (2026-12-22).

The static half (names equal the backend's, the screens use it, the questions read right)
is test_ios_market_subject_name.py. This file only runs the helper: it pipes
MarketSubjectName.swift plus the harness below into `xcrun swift -`.

⚠️ That compiles Swift, so in a session on the owner's Mac it needs a build slot (CLAUDE.md
"Machine safety"), like every executed-Swift test, and it lives apart from the static checks so
a run that leaves the Swift-executing files out (`grep -l xcrun`) still runs those. It skips
when xcrun is missing.

Category 1 (pure): no network, no Supabase.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_HELPER = _REPO / "frontend" / "ios" / "ios" / "Core" / "Utilities" / "MarketSubjectName.swift"

_HARNESS = r"""
var failures = 0
func check(_ name: String, _ got: String?, _ want: String?) {
    if got == want { print("ok|\(name)") }
    else { failures += 1; print("FAIL|\(name)|got \(got ?? "<nil>")|want \(want ?? "<nil>")") }
}

// ── index: the three tracked indexes, any spelling of their code ────────────────────────────
check("index|gspc", MarketSubjectName.index("^GSPC"), "S&P 500")
check("index|ixic", MarketSubjectName.index("^IXIC"), "Nasdaq Composite")
check("index|dji", MarketSubjectName.index("^DJI"), "Dow Jones Industrial Average")
check("index|lowercase", MarketSubjectName.index("^gspc"), "S&P 500")
check("index|padded", MarketSubjectName.index("  ^DJI\n"), "Dow Jones Industrial Average")
// …and nothing else
check("index|untracked", MarketSubjectName.index("^RUT"), nil)
check("index|vix", MarketSubjectName.index("^VIX"), nil)
check("index|no_caret", MarketSubjectName.index("GSPC"), nil)
check("index|its_fund", MarketSubjectName.index("SPY"), nil)
check("index|commodity_code", MarketSubjectName.index("GCUSD"), nil)
check("index|empty", MarketSubjectName.index(""), nil)
check("index|blank", MarketSubjectName.index("   "), nil)

// ── commodity: pair or root, any case ───────────────────────────────────────────────────────
check("commodity|gold_pair", MarketSubjectName.commodity("GCUSD"), "gold")
check("commodity|gold_root", MarketSubjectName.commodity("GC"), "gold")
check("commodity|lowercase", MarketSubjectName.commodity("gcusd"), "gold")
check("commodity|padded", MarketSubjectName.commodity(" GCUSD "), "gold")
check("commodity|silver", MarketSubjectName.commodity("SIUSD"), "silver")
check("commodity|crude", MarketSubjectName.commodity("CLUSD"), "crude oil")
check("commodity|gas", MarketSubjectName.commodity("NGUSD"), "natural gas")
check("commodity|platinum", MarketSubjectName.commodity("PLUSD"), "platinum")
check("commodity|palladium", MarketSubjectName.commodity("PAUSD"), "palladium")
check("commodity|copper", MarketSubjectName.commodity("HGUSD"), "copper")
// …and nothing else. Only a TRAILING "USD" is stripped, once.
check("commodity|bare_usd", MarketSubjectName.commodity("USD"), nil)
check("commodity|unknown_root", MarketSubjectName.commodity("ZUSD"), nil)
check("commodity|withdrawn_root", MarketSubjectName.commodity("KCUSD"), nil)
check("commodity|double_suffix", MarketSubjectName.commodity("GCUSDUSD"), nil)
check("commodity|usd_inside", MarketSubjectName.commodity("GUSDC"), nil)
check("commodity|crypto_pair", MarketSubjectName.commodity("BTCUSD"), nil)
check("commodity|index_code", MarketSubjectName.commodity("^GSPC"), nil)
check("commodity|empty", MarketSubjectName.commodity(""), nil)

// ── the words a question uses ───────────────────────────────────────────────────────────────
check("subject|index_known", MarketSubjectName.indexQuestionSubject("^GSPC"), "the S&P 500")
check("subject|index_ixic", MarketSubjectName.indexQuestionSubject("^IXIC"), "the Nasdaq Composite")
// The Dow's questions say "the Dow Jones": its full name overflowed the chip row.
check("subject|index_dji", MarketSubjectName.indexQuestionSubject("^dji"), "the Dow Jones")
check("subject|index_dji_padded", MarketSubjectName.indexQuestionSubject(" ^DJI "), "the Dow Jones")
check("subject|index_unknown", MarketSubjectName.indexQuestionSubject("^RUT"), "this index")
check("subject|index_empty", MarketSubjectName.indexQuestionSubject(""), "this index")
check("subject|commodity_known", MarketSubjectName.commodityQuestionSubject("CLUSD"), "crude oil")
check("subject|commodity_root", MarketSubjectName.commodityQuestionSubject("NG"), "natural gas")
check("subject|commodity_unknown", MarketSubjectName.commodityQuestionSubject("ZUSD"), "this commodity")
check("subject|commodity_empty", MarketSubjectName.commodityQuestionSubject(""), "this commodity")

// ── a question never carries the code, whatever arrives ─────────────────────────────────────
for code in ["^GSPC", "^IXIC", "^DJI", "^RUT", "^VIX", "^XYZ1", "^gspc"] {
    let words = MarketSubjectName.indexQuestionSubject(code).uppercased()
    let leaked = words.contains("^") || words.contains(String(code.dropFirst()).uppercased())
    check("nocode|index|\(code)", leaked ? "LEAK: \(words)" : "clean", "clean")
}
for code in ["GCUSD", "SIUSD", "CLUSD", "NGUSD", "PLUSD", "PAUSD", "HGUSD", "ZUSD", "KCUSD", "BTCUSD", "GC"] {
    let words = MarketSubjectName.commodityQuestionSubject(code).uppercased()
    let leaked = words.contains("USD") || words.contains(code.uppercased())
    check("nocode|commodity|\(code)", leaked ? "LEAK: \(words)" : "clean", "clean")
}

print("DONE|\(failures)")
"""

#: Every check the harness above runs: 12 index + 18 commodity + 10 subject + 7 + 11 no-code.
#: Exact, not a floor: a harness that stopped early, or a case deleted, must fail here.
_CHECKS = 58


def _run_swift() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    assert _HELPER.exists(), f"{_HELPER} is missing — every executed case is vacuous"
    source = _HELPER.read_text(encoding="utf-8") + "\n" + _HARNESS
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=source,
            text=True, capture_output=True, timeout=240, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually MarketSubjectName.swift "
            "stopped compiling standalone (it must stay Foundation-only).\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout


@pytest.fixture(scope="module")
def swift_output() -> str:
    return _run_swift()


def test_every_name_case(swift_output: str):
    failures = [line for line in swift_output.splitlines() if line.startswith("FAIL|")]
    assert not failures, "mismatches:\n  " + "\n  ".join(line.replace("|", "  ") for line in failures)
    assert "DONE|0" in swift_output.splitlines()


def test_the_harness_actually_asserted_something(swift_output: str):
    """Anti-vacuity: a harness that compiled but ran few checks would pass the test above."""
    oks = [line.split("|", 1)[1] for line in swift_output.splitlines() if line.startswith("ok|")]
    assert len(oks) == _CHECKS, f"{len(oks)} checks ran, {_CHECKS} expected"
    assert len(set(oks)) == _CHECKS, "two checks share a name: one of them proves nothing"
    for required in ("index|gspc", "index|untracked", "commodity|gold_pair", "commodity|usd_inside",
                     "subject|index_dji", "subject|index_unknown", "nocode|index|^GSPC",
                     "nocode|commodity|GCUSD"):
        assert required in oks, f"the {required} case did not run"
