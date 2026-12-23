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

// ── the grounding pill: "Grounded on Market · S&P 500", never "· ^GSPC" ────────────────────
check("label|index_gspc", MarketSubjectName.indexLabel("^GSPC"), "S&P 500")
check("label|index_ixic", MarketSubjectName.indexLabel("^IXIC"), "Nasdaq Composite")
// The Dow is "Dow Jones" on the pill, the name its questions use.
check("label|index_dji", MarketSubjectName.indexLabel("^dji"), "Dow Jones")
check("label|index_padded", MarketSubjectName.indexLabel(" ^GSPC\n"), "S&P 500")
check("label|index_unknown", MarketSubjectName.indexLabel("^RUT"), nil)
check("label|index_fund", MarketSubjectName.indexLabel("SPY"), nil)
check("label|index_empty", MarketSubjectName.indexLabel(""), nil)
check("label|commodity_pair", MarketSubjectName.commodityLabel("GCUSD"), "Gold")
check("label|commodity_root", MarketSubjectName.commodityLabel("gc"), "Gold")
check("label|commodity_two_words", MarketSubjectName.commodityLabel("CLUSD"), "Crude Oil")
check("label|commodity_gas_root", MarketSubjectName.commodityLabel("NG"), "Natural Gas")
check("label|commodity_unknown", MarketSubjectName.commodityLabel("KCUSD"), nil)
check("label|commodity_coin", MarketSubjectName.commodityLabel("BTCUSD"), nil)
check("label|commodity_empty", MarketSubjectName.commodityLabel(""), nil)
// An Updates feed: an index by its code, a commodity by its PAIR only. A bare root is a listed
// stock as often as not: "CL" is Colgate-Palmolive, "PL" Planet Labs.
check("feed|index", MarketSubjectName.feedLabel("^IXIC"), "Nasdaq Composite")
check("feed|index_dji", MarketSubjectName.feedLabel("^DJI"), "Dow Jones")
check("feed|commodity_pair", MarketSubjectName.feedLabel("GCUSD"), "Gold")
check("feed|commodity_pair_padded", MarketSubjectName.feedLabel(" hgusd "), "Copper")
check("feed|colgate", MarketSubjectName.feedLabel("CL"), nil)
check("feed|planet_labs", MarketSubjectName.feedLabel("PL"), nil)
check("feed|stock", MarketSubjectName.feedLabel("AAPL"), nil)
check("feed|coin_pair", MarketSubjectName.feedLabel("BTCUSD"), nil)
check("feed|bare_usd", MarketSubjectName.feedLabel("USD"), nil)
check("feed|market_key", MarketSubjectName.feedLabel("__MARKET__"), nil)
check("feed|unknown_index", MarketSubjectName.feedLabel("^RUT"), nil)
check("feed|empty", MarketSubjectName.feedLabel(""), nil)
// No label ever carries a code, whatever arrives.
for code in ["^GSPC", "^IXIC", "^DJI", "^RUT", "GCUSD", "SIUSD", "CLUSD", "NGUSD", "PLUSD", "PAUSD", "HGUSD",
             "KCUSD", "BTCUSD"] {
    let labels = [MarketSubjectName.indexLabel(code), MarketSubjectName.commodityLabel(code),
                  MarketSubjectName.feedLabel(code)].compactMap { $0?.uppercased() }
    let bare = code.hasPrefix("^") ? String(code.dropFirst()) : code
    let leaked = labels.first { $0.contains("^") || $0.contains("USD") || $0.contains(bare) }
    check("nocode|label|\(code)", leaked.map { "LEAK: \($0)" } ?? "clean", "clean")
}

print("DONE|\(failures)")
"""

#: Every check the harness above runs: 12 index + 18 commodity + 10 subject + 7 + 11 no-code, then
#: the pill's 14 label + 12 feed + 13 no-code. Exact, not a floor: a harness that stopped early, or
#: a case deleted, must fail here.
_CHECKS = 97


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
                     "nocode|commodity|GCUSD", "label|index_dji", "label|commodity_two_words",
                     "feed|colgate", "nocode|label|^GSPC"):
        assert required in oks, f"the {required} case did not run"
