"""The iOS offline breadth score (v2) replays the backend's vectors, EXECUTED (2026-12-10).

Owner 2026-12-10: "Fixed-scale breadth (Recommended)", "20 holdings / 6 sectors, 60/40
(Recommended)". The server scores with `app/services/portfolio_breadth.py`; the app's offline
estimate is `DiversificationBreadth` in
frontend/ios/ios/Core/Utilities/DiversificationCalculator.swift, an exact mirror. The contract
is `tests/data/portfolio_breadth_vectors_v2.json` (48 vectors): integers and strings must match
exactly, `effective_*` to 1e-9 relative.

The Foundation-only block between the `BREADTH-V2-PURE-BEGIN` / `-END` markers is cut out of the
Swift file and piped into `xcrun swift -` with a harness that prints one `VEC|<i>|<json>` line per
case and `DONE|<n>` at the end. Python compares every line with a per-key diff. Beyond the 48
vectors the harness also replays: the Sector-donut rollup (`portfolio_lookthrough.rollup`,
including the direct-only donut of every row vector), the text helpers (`round(x, 1)`,
`pct_text`, `effective_text`), `quality_micro` near its band edges, and the sector-group mapping
(`_v2_group`: placeholders, FMP aliases, reserved labels). Every float crosses the boundary as
its IEEE-754 bit pattern (hex), so no decimal parse can blur a comparison.

⚠️ The EXECUTED tests compile Swift: on the owner's Mac they need a build slot (CLAUDE.md
"Machine safety"). Each has "executed" in its name, so a subagent runs
`-k "not executed"` — which still runs the Swift-free self-tests below (the comparator is fed a
Python twin of the harness's output, and must flag a mutated line). Skips when xcrun is missing.

Category 1 (pure) — no network, no Supabase.
"""

import json
import math
import os
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from app.services import portfolio_breadth as b
from app.services import portfolio_lookthrough as lt
from app.services._classification_common import PLACEHOLDER_TEXT, is_placeholder_text
from app.services.sector_benchmark_service import _normalize_sector

_REPO = Path(__file__).resolve().parents[2]
_CALC = _REPO / "frontend/ios/ios/Core/Utilities/DiversificationCalculator.swift"
_VECTORS = Path(__file__).resolve().parent / "data" / "portfolio_breadth_vectors_v2.json"

_BEGIN = "// ── BREADTH-V2-PURE-BEGIN"
_END = "// ── BREADTH-V2-PURE-END"

_INT_KEYS = ("position_quality_micro", "sector_quality_micro", "position_points", "position_max",
             "sector_points", "sector_max", "score", "sector_count")
_STR_KEYS = ("message", "zone", "position_zone", "sector_zone", "position_detail", "sector_detail")
_FLOAT_KEYS = ("effective_holdings", "effective_sectors")
_REL_TOL = 1e-9


# ── floats as bit patterns ────────────────────────────────────────────────────────────


def _hex(x: float) -> str:
    return format(struct.unpack("<Q", struct.pack("<d", float(x)))[0], "x")


def _unhex(s: str) -> float:
    return struct.unpack("<d", struct.pack("<Q", int(s, 16)))[0]


def _hex_map(m: Dict[str, float]) -> Dict[str, str]:
    return {k: _hex(v) for k, v in m.items()}


# ── the cases (built in Python; the Swift harness decodes them) ───────────────────────


def _vectors() -> List[dict]:
    data = json.loads(_VECTORS.read_text())
    assert data["scoring_version"] == b.SCORING_VERSION
    assert len(data["vectors"]) >= 48, "the vector file shrank"
    return data["vectors"]


_ROLLUP_DISPLAYS: List[Dict[str, float]] = [
    {"Technology": 0.5, "Healthcare": 0.3, "Energy": 0.2},                       # nothing rolls
    {"Technology": 0.40, "Healthcare": 0.20, "Energy": 0.10, "Utilities": 0.08,
     "Industrials": 0.07, "Real Estate": 0.06, "Basic Materials": 0.05,
     "Consumer Defensive": 0.04},                                                 # 7th + 8th roll
    {"Technology": 0.6, "Healthcare": 0.38, "Energy": 0.02},                     # one small: no roll
    {"Technology": 0.6, "Healthcare": 0.36, "Energy": 0.02, "Utilities": 0.02},  # two small roll
    {"Technology": 0.5, "Other": 0.01, "Crypto": 0.01, "Funds": 0.01, "Bonds": 0.01,
     "Energy": 0.02, "Utilities": 0.02, "Healthcare": 0.42},                      # fixed never roll
    {"B": 0.25, "A": 0.25, "D": 0.01, "C": 0.01, "E": 0.48},                     # ties by name
    {"Technology": 0.97, "Energy": 0.015, "Utilities": 0.015},                   # rolled = a tie
    {},                                                                          # empty
    {"Technology": 1.0},                                                         # one slice
    {"S%02d" % i: 1.0 / 11 for i in range(11)},                                  # 11 equal
]

_TEXT_NUMBERS: List[float] = [
    0.0, 1e-10, 0.0004, 0.0005, 0.00049, 0.004949, 0.00495, 0.0015, 0.0025, 0.0035, 0.15,
    0.25, 0.35, 0.45, 0.405, 0.4046, 0.4049, 0.995, 0.9949, 0.99499, 0.9951, 0.999, 1.0,
    2.675, 9.95, 9.949, 9.96, 10.0, 10.5, 11.5, 12.25, 99.45, 99.5, 0.05, 0.049999,
    1.0 / 3.0, 2.0 / 3.0, 0.1 + 0.2, 4.9603174603174605, 2.911055606984205, 19.99,
]

_QUALITY_NUMBERS: List[float] = [
    0.0, 0.5, 1.0, 1.0000001, 1.5, 2.0, 2.9999999, 3.0, 4.2, 5.556, 6.0, 6.0000001, 7.5,
    19.99, 20.0, 20.0001, 40.0, 1e9,
]

_GROUP_INPUTS: List[tuple] = [
    ("Technology", False), ("Information Technology", False), ("  Health Care  ", False),
    ("Financials", False), ("Consumer Staples", False), ("Materials", False),
    ("Telecommunication Services", False), ("N/A", False), ("  n/a ", False), ("", False),
    (None, False), ("none", False), ("—", False), ("Other", False), ("funds", False),
    ("Smaller sectors", False), ("BONDS", False), ("Commodities", False), ("Currencies", False),
    ("Unknown", False), ("Cannabis", False), ("Technology", True), (None, True),
]


def _cases() -> List[dict]:
    """Every case the harness runs, in order; the index is the `VEC|<i>|` number."""
    cases: List[dict] = []
    for v in _vectors():
        inp = v["input"]
        if "rows" in inp:
            cases.append({
                "kind": "rows",
                "rows": [{"ticker": r["ticker"], "value": _hex(r["value"]),
                          "group": r.get("group"), "excluded": r.get("excluded")}
                         for r in inp["rows"]],
            })
        else:
            x, lg = inp["exposures"], inp["largest"]
            cases.append({
                "kind": "exposures",
                "exposures": {"positions": _hex_map(x["positions"]),
                              "knownGroups": _hex_map(x["known_groups"]),
                              "unknown": _hex(x["unknown"]),
                              "excluded": _hex_map(x["excluded"])},
                "largest": {"ticker": lg["ticker"], "weight": _hex(lg["weight"]),
                            "enteredPositions": lg["entered_positions"],
                            "countingFundHoldings": lg["counting_fund_holdings"]},
            })
    for display in _ROLLUP_DISPLAYS:
        cases.append({"kind": "rollup", "display": _hex_map(display)})
    cases.append({"kind": "text", "numbers": [_hex(x) for x in _TEXT_NUMBERS]})
    cases.append({"kind": "quality", "numbers": [_hex(x) for x in _QUALITY_NUMBERS]})
    for sector, is_crypto in _GROUP_INPUTS:
        cases.append({"kind": "group", "sector": sector, "isCrypto": is_crypto,
                      "placeholders": sorted(PLACEHOLDER_TEXT)})
    return cases


# ── what Python expects for each case ─────────────────────────────────────────────────


def _slices(pairs) -> List[list]:
    return [[name, share] for name, share in pairs]


def _py_rollup(display: Dict[str, float]) -> Dict[str, Any]:
    """`portfolio_lookthrough.rollup` as (name, share) pairs, plus its 1-decimal percents."""
    slices, rolled = lt.rollup(display)
    ranked = sorted(((k, w) for k, w in display.items() if w > 0), key=lambda kv: (-kv[1], kv[0]))
    if rolled is None:
        pairs = ranked
        rolled_pairs = None
    else:
        gone = {a.name for a in rolled}
        rolled_pairs = [(k, w) for k, w in ranked if k in gone]
        kept = [(k, w) for k, w in ranked if k not in gone]
        kept.append((lt.SMALLER_SECTORS, b.sorted_sum(w for _, w in rolled_pairs)))
        kept.sort(key=lambda kv: (-kv[1], kv[0]))
        pairs = kept
    # Self-check: the pairs above ARE what the server sends, percent for percent.
    assert [a.name for a in slices] == [k for k, _ in pairs]
    assert [a.percentage for a in slices] == [round(w * 100.0, 1) for _, w in pairs]
    if rolled is not None:
        assert [a.name for a in rolled] == [k for k, _ in rolled_pairs]
    return {"slices": _slices(pairs), "rolled": _slices(rolled_pairs) if rolled_pairs is not None else None}


def _direct_display(e: b.BreadthExposures) -> Dict[str, float]:
    """The Sector map of a direct-only book (`build_book`'s `display` with no fund)."""
    display = {k: w for k, w in e.known_groups.items() if w > 0 and math.isfinite(w)}
    if e.unknown > 0:
        display[lt.OTHER_LABEL] = e.unknown
    display.update({k: w for k, w in e.excluded.items() if w > 0 and math.isfinite(w)})
    return display


def _py_group(sector: Optional[str], is_crypto: bool) -> Optional[str]:
    if is_crypto:
        return b.CRYPTO_GROUP
    if is_placeholder_text(sector):
        return None
    name = _normalize_sector(str(sector).strip())
    if not name or name.lower() in lt.RESERVED_LABELS:
        return None
    return name


def _expected(index: int, case: dict) -> Dict[str, Any]:
    vectors = _vectors()
    if index < len(vectors):
        out = dict(vectors[index]["expected"])
        if case["kind"] == "rows":
            rows = [b.BreadthRow(ticker=r["ticker"], value=_unhex(r["value"]), group=r["group"],
                                 excluded=r["excluded"]) for r in case["rows"]]
            out["rollup"] = _py_rollup(_direct_display(b.exposures_from_rows(rows).exposures))
        return out
    kind = case["kind"]
    if kind == "rollup":
        return _py_rollup({k: _unhex(v) for k, v in case["display"].items()})
    if kind == "text":
        rows = []
        for h in case["numbers"]:
            x = _unhex(h)
            rows.append([round(x, 1), b.pct_text(x, is_whole=False), b.pct_text(x, is_whole=True),
                         b.effective_text(x)])
        return {"rows": rows}
    if kind == "quality":
        return {"rows": [[b.quality_micro(_unhex(h), b.TARGET_EFFECTIVE_HOLDINGS),
                          b.quality_micro(_unhex(h), b.TARGET_EFFECTIVE_SECTORS)]
                         for h in case["numbers"]]}
    if kind == "group":
        return {"group": _py_group(case["sector"], case["isCrypto"])}
    raise AssertionError(f"unknown case kind {kind!r}")


# ── the comparator ────────────────────────────────────────────────────────────────────


def _close(got: float, want: float) -> bool:
    if got == want:
        return True
    return abs(got - want) <= _REL_TOL * max(abs(got), abs(want))


def _diff_slices(label: str, got: Optional[list], want: Optional[list]) -> List[str]:
    """Swift sends [name, hex(share), hex(roundTenth(share * 100))] per slice."""
    if want is None or got is None:
        return [] if want is None and got is None else [f"{label}: got {got!r}, want {want!r}"]
    if len(got) != len(want):
        return [f"{label}: {len(got)} slices, want {len(want)} ({[g[0] for g in got]} vs {[w[0] for w in want]})"]
    out = []
    for i, (g, w) in enumerate(zip(got, want)):
        name, share_hex, pct_hex = g
        share = _unhex(share_hex)
        if name != w[0]:
            out.append(f"{label}[{i}].name: got {name!r}, want {w[0]!r}")
        if not _close(share, w[1]):
            out.append(f"{label}[{i}].share: got {share!r}, want {w[1]!r}")
        # The percent the app would show, against Python's round() OF THE APP'S OWN share:
        # isolates `roundTenth` from any ulp difference in the share itself.
        if _unhex(pct_hex) != round(share * 100.0, 1):
            out.append(f"{label}[{i}].percent: got {_unhex(pct_hex)!r}, want {round(share * 100.0, 1)!r}")
        if round(share * 100.0, 1) != round(w[1] * 100.0, 1):
            out.append(f"{label}[{i}].wire percent: {round(share * 100.0, 1)!r} vs server {round(w[1] * 100.0, 1)!r}")
    return out


def _diff(index: int, case: dict, got: Dict[str, Any]) -> List[str]:
    want = _expected(index, case)
    out: List[str] = []
    kind = case["kind"]
    if kind in ("rows", "exposures"):
        for key in _INT_KEYS + _STR_KEYS:
            if got.get(key) != want[key]:
                out.append(f"{key}: got {got.get(key)!r}, want {want[key]!r}")
        for key in _FLOAT_KEYS:
            g = got.get(key)
            gv = _unhex(g) if isinstance(g, str) else None
            if (gv is None) != (want[key] is None) or (gv is not None and not _close(gv, want[key])):
                out.append(f"{key}: got {gv!r}, want {want[key]!r}")
        if kind == "rows":
            rollup = got.get("rollup") or {}
            out += _diff_slices("rollup.slices", rollup.get("slices"), want["rollup"]["slices"])
            out += _diff_slices("rollup.rolled", rollup.get("rolled"), want["rollup"]["rolled"])
    elif kind == "rollup":
        out += _diff_slices("slices", got.get("slices"), want["slices"])
        out += _diff_slices("rolled", got.get("rolled"), want["rolled"])
    elif kind == "text":
        rows = got.get("rows") or []
        if len(rows) != len(want["rows"]):
            return [f"text: {len(rows)} rows, want {len(want['rows'])}"]
        for x, g, w in zip(_TEXT_NUMBERS, rows, want["rows"]):
            g = [_unhex(g[0])] + list(g[1:])
            if g != w:
                out.append(f"text({x!r}): got {g!r}, want {w!r}  [round1, pct, pct whole, effective]")
    elif kind == "quality":
        if got.get("rows") != want["rows"]:
            out.append(f"quality: got {got.get('rows')!r}, want {want['rows']!r}  (inputs {_QUALITY_NUMBERS})")
    elif kind == "group":
        if got.get("group") != want["group"]:
            out.append(f"group({case['sector']!r}, crypto={case['isCrypto']}): got {got.get('group')!r}, "
                       f"want {want['group']!r}")
    return out


def _compare(stdout: str) -> List[str]:
    """Every mismatch, one line each, naming the case. Empty = the mirror is exact."""
    cases = _cases()
    names = [v["name"] for v in _vectors()]
    seen: Dict[int, dict] = {}
    problems: List[str] = []
    for line in stdout.splitlines():
        if line.startswith("FAIL|"):
            problems.append(f"harness: {line}")
        if not line.startswith("VEC|"):
            continue
        _, idx, payload = line.split("|", 2)
        seen[int(idx)] = json.loads(payload)
    for i, case in enumerate(cases):
        label = names[i] if i < len(names) else f"{case['kind']} case {i}"
        if i not in seen:
            problems.append(f"[{i}] {label}: no output line")
            continue
        problems += [f"[{i}] {label}: {d}" for d in _diff(i, case, seen[i])]
    done = [line for line in stdout.splitlines() if line.startswith("DONE|")]
    if done != [f"DONE|{len(cases)}"]:
        problems.append(f"expected DONE|{len(cases)}, got {done}")
    return problems


# ── a Python twin of the harness output (for the Swift-free self-tests) ────────────────


def _twin_line(index: int, case: dict) -> str:
    want = _expected(index, case)
    kind = case["kind"]

    def slices(pairs):
        return None if pairs is None else [[n, _hex(w), _hex(round(w * 100.0, 1))] for n, w in pairs]

    if kind in ("rows", "exposures"):
        got = {k: want[k] for k in _INT_KEYS + _STR_KEYS}
        for k in _FLOAT_KEYS:
            got[k] = None if want[k] is None else _hex(want[k])
        if kind == "rows":
            got["rollup"] = {"slices": slices(want["rollup"]["slices"]),
                             "rolled": slices(want["rollup"]["rolled"])}
    elif kind == "rollup":
        got = {"slices": slices(want["slices"]), "rolled": slices(want["rolled"])}
    elif kind == "text":
        got = {"rows": [[_hex(r[0])] + r[1:] for r in want["rows"]]}
    else:
        got = want
    return f"VEC|{index}|" + json.dumps(got, sort_keys=True, ensure_ascii=False)


def _twin_stdout() -> str:
    cases = _cases()
    return "\n".join([_twin_line(i, c) for i, c in enumerate(cases)] + [f"DONE|{len(cases)}"])


# ── the Swift harness ─────────────────────────────────────────────────────────────────

_HARNESS = r'''
struct HRow: Decodable { let ticker: String; let value: String; let group: String?; let excluded: String? }
struct HExposures: Decodable {
    let positions: [String: String]
    let knownGroups: [String: String]
    let unknown: String
    let excluded: [String: String]
}
struct HLargest: Decodable {
    let ticker: String
    let weight: String
    let enteredPositions: Int
    let countingFundHoldings: Bool
}
struct HCase: Decodable {
    let kind: String
    let rows: [HRow]?
    let exposures: HExposures?
    let largest: HLargest?
    let display: [String: String]?
    let numbers: [String]?
    let sector: String?
    let isCrypto: Bool?
    let placeholders: [String]?
}

func dbl(_ s: String) -> Double {
    guard let bits = UInt64(s, radix: 16) else {
        print("FAIL|harness|bad float bits \(s)")
        return .nan
    }
    return Double(bitPattern: bits)
}
func hex(_ x: Double) -> String { String(x.bitPattern, radix: 16) }
func dmap(_ m: [String: String]) -> [String: Double] { m.mapValues { dbl($0) } }
func opt(_ x: Any?) -> Any { x ?? NSNull() }

func emit(_ i: Int, _ fields: [String: Any]) {
    do {
        let data = try JSONSerialization.data(withJSONObject: fields, options: [.sortedKeys])
        print("VEC|\(i)|" + (String(data: data, encoding: .utf8) ?? "{}"))
    } catch {
        print("FAIL|\(i)|serialise|\(error)")
    }
}

func sliceList(_ s: [DiversificationBreadthSlice]) -> [Any] {
    s.map { slice -> Any in
        [slice.name, hex(slice.share), hex(DiversificationBreadth.roundTenth(slice.share * 100.0))] as [Any]
    }
}

func rollupFields(_ r: DiversificationBreadthRollup) -> [String: Any] {
    let rolled: Any = r.rolled.map { sliceList($0) as Any } ?? NSNull()
    return ["slices": sliceList(r.slices), "rolled": rolled]
}

func scoreFields(_ e: DiversificationBreadthExposures, largestTicker: String?, largestWeight: Double,
                 entered: Int, counting: Bool) -> [String: Any] {
    let r = DiversificationBreadth.score(e)
    var positionDetail: String? = nil
    if let ticker = largestTicker, !ticker.isEmpty {
        positionDetail = DiversificationBreadth.positionDetail(
            largestTicker: ticker, largestWeight: largestWeight, enteredPositions: entered,
            effectiveHoldings: r.effectiveHoldings, countingFundHoldings: counting
        )
    }
    let sectorCount = e.knownGroups.values.filter { $0.isFinite && $0 > 0 }.count
    let sectorDetail = DiversificationBreadth.sectorDetail(known: e.knownGroups, unknown: e.unknown, excluded: e.excluded)
    var out: [String: Any] = [:]
    out["effective_holdings"] = hex(r.effectiveHoldings)
    out["effective_sectors"] = opt(r.effectiveSectors.map { hex($0) })
    out["position_quality_micro"] = r.positionQualityMicro
    out["sector_quality_micro"] = opt(r.sectorQualityMicro)
    out["position_points"] = r.positionPoints
    out["position_max"] = r.positionMax
    out["sector_points"] = opt(r.sectorPoints)
    out["sector_max"] = opt(r.sectorMax)
    out["score"] = r.score
    out["message"] = r.message
    out["zone"] = r.zone
    out["position_zone"] = r.positionZone
    out["sector_zone"] = opt(r.sectorZone)
    out["sector_count"] = sectorCount
    out["position_detail"] = opt(positionDetail)
    out["sector_detail"] = opt(sectorDetail)
    return out
}

func run(_ i: Int, _ c: HCase) {
    switch c.kind {
    case "rows":
        let rows: [DiversificationBreadthRow] = (c.rows ?? []).map {
            DiversificationBreadthRow(ticker: $0.ticker, value: dbl($0.value), group: $0.group, excluded: $0.excluded)
        }
        let book = DiversificationBreadth.exposures(fromRows: rows)
        var fields = scoreFields(book.exposures, largestTicker: book.largestTicker,
                                 largestWeight: book.largestWeight, entered: book.enteredPositions, counting: false)
        fields["rollup"] = rollupFields(DiversificationBreadth.rollup(display: DiversificationBreadth.display(of: book.exposures)))
        emit(i, fields)
    case "exposures":
        guard let x = c.exposures, let lg = c.largest else { print("FAIL|\(i)|missing exposures"); return }
        let e = DiversificationBreadthExposures(positions: dmap(x.positions), knownGroups: dmap(x.knownGroups),
                                                unknown: dbl(x.unknown), excluded: dmap(x.excluded))
        emit(i, scoreFields(e, largestTicker: lg.ticker, largestWeight: dbl(lg.weight),
                            entered: lg.enteredPositions, counting: lg.countingFundHoldings))
    case "rollup":
        emit(i, rollupFields(DiversificationBreadth.rollup(display: dmap(c.display ?? [:]))))
    case "text":
        let rows: [Any] = (c.numbers ?? []).map { h -> Any in
            let x = dbl(h)
            return [hex(DiversificationBreadth.roundTenth(x)),
                    DiversificationBreadth.pctText(x, isWhole: false),
                    DiversificationBreadth.pctText(x, isWhole: true),
                    DiversificationBreadth.effectiveText(x)] as [Any]
        }
        emit(i, ["rows": rows])
    case "quality":
        let rows: [Any] = (c.numbers ?? []).map { h -> Any in
            let n = dbl(h)
            return [DiversificationBreadth.qualityMicro(n, target: DiversificationBreadth.targetEffectiveHoldings),
                    DiversificationBreadth.qualityMicro(n, target: DiversificationBreadth.targetEffectiveSectors)] as [Any]
        }
        emit(i, ["rows": rows])
    case "group":
        let g = DiversificationBreadth.group(sector: c.sector, isCrypto: c.isCrypto ?? false,
                                             placeholders: Set(c.placeholders ?? []))
        emit(i, ["group": opt(g)])
    default:
        print("FAIL|\(i)|unknown kind \(c.kind)")
    }
}

do {
    let cases = try JSONDecoder().decode([HCase].self, from: Data(casesJSON.utf8))
    for (i, c) in cases.enumerated() { run(i, c) }
    print("DONE|\(cases.count)")
} catch {
    print("FAIL|harness|decode|\(error)")
}
'''


def _pure_block(src: str) -> str:
    assert src.count(_BEGIN) == 1 and src.count(_END) == 1, "the BREADTH-V2-PURE markers moved"
    start = src.index(_BEGIN)
    end = src.index(_END)
    assert start < end
    return src[start:end]


def _swift_source() -> str:
    cases_json = json.dumps(_cases(), ensure_ascii=False, sort_keys=True)
    assert '"""#' not in cases_json
    return (
        "import Foundation\n\n"
        + _pure_block(_CALC.read_text(encoding="utf-8")) + "\n"
        + 'let casesJSON = #"""\n' + cases_json + '\n"""#\n'
        + _HARNESS
    )


def _run_swift() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    assert _CALC.exists(), f"{_CALC} is missing — every executed case is vacuous"
    source = _swift_source()
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=source, text=True, encoding="utf-8",
            capture_output=True, timeout=300, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually the pure block stopped "
            "compiling standalone (an app type, a logger or SwiftUI inside the markers).\n"
            f"stdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout


@pytest.fixture(scope="module")
def swift_output() -> str:
    return _run_swift()


# ── executed (needs a build slot) ─────────────────────────────────────────────────────


def test_breadth_v2_executed_swift_matches_every_vector(swift_output: str):
    problems = _compare(swift_output)
    assert not problems, (
        f"{len(problems)} mismatch(es) between the iOS offline score and the backend:\n  "
        + "\n  ".join(problems)
    )


def test_breadth_v2_executed_harness_ran_every_case(swift_output: str):
    """Anti-vacuity: one line per case, and the 48 contract vectors among them."""
    lines = [line for line in swift_output.splitlines() if line.startswith("VEC|")]
    assert len(lines) == len(_cases()), f"{len(lines)} case lines for {len(_cases())} cases"
    assert len(_vectors()) >= 48


# ── Swift-free self-tests of the comparator (run everywhere) ──────────────────────────


def test_the_pure_block_is_foundation_only_and_complete():
    block = _pure_block(_CALC.read_text(encoding="utf-8"))
    for banned in ("import SwiftUI", "Logger(", "PortfolioHolding", "DiversificationScore(",
                   "AppColors", "@MainActor", "insightsDecodeLog"):
        assert banned not in block, f"`{banned}` inside the pure block — it no longer runs standalone"
    for needed in ("nonisolated enum DiversificationBreadth", "static func score(",
                   "static func exposures(fromRows", "static func rollup(display:",
                   "static func group(sector", "static func pctText(", "static func effectiveText(",
                   "static func roundTenth(", "static func qualityMicro("):
        assert needed in block, f"`{needed}` left the pure block — the harness cannot reach it"


def test_the_comparator_accepts_the_python_twin():
    assert _compare(_twin_stdout()) == []


def test_the_comparator_flags_every_kind_of_mismatch():
    good = _twin_stdout().splitlines()
    cases = _cases()
    # 1. A score one point off in the first vector.
    first = json.loads(good[0].split("|", 2)[2])
    first["score"] += 1
    bad = [f"VEC|0|{json.dumps(first)}"] + good[1:]
    assert any("score: got" in p for p in _compare("\n".join(bad)))
    # 2. A detail line with a different percent.
    first = json.loads(good[0].split("|", 2)[2])
    first["position_detail"] = (first["position_detail"] or "").replace("50%", "51%")
    bad = [f"VEC|0|{json.dumps(first)}"] + good[1:]
    assert any("position_detail" in p for p in _compare("\n".join(bad)))
    # 3. An effective count off by more than 1e-9 relative.
    first = json.loads(good[0].split("|", 2)[2])
    first["effective_holdings"] = _hex(_unhex(first["effective_holdings"]) * (1 + 1e-6))
    bad = [f"VEC|0|{json.dumps(first)}"] + good[1:]
    assert any("effective_holdings" in p for p in _compare("\n".join(bad)))
    # 4. A missing case line, and a wrong DONE count.
    assert any("no output line" in p for p in _compare("\n".join(good[1:])))
    assert any("expected DONE" in p for p in _compare("\n".join(good[:-1] + ["DONE|1"])))
    # 5. A rollup slice renamed, and a text helper off by one.
    roll_at = next(i for i, c in enumerate(cases) if c["kind"] == "rollup" and len(c["display"]) == 8
                   and "Consumer Defensive" in c["display"])
    roll = json.loads(good[roll_at].split("|", 2)[2])
    roll["slices"][-1][0] = "Other"
    bad = good[:roll_at] + [f"VEC|{roll_at}|{json.dumps(roll)}"] + good[roll_at + 1:]
    assert any("slices[" in p and ".name" in p for p in _compare("\n".join(bad)))
    text_at = next(i for i, c in enumerate(cases) if c["kind"] == "text")
    text = json.loads(good[text_at].split("|", 2)[2])
    text["rows"][7][1] = "1%"   # 0.0015 must read "<1%"
    bad = good[:text_at] + [f"VEC|{text_at}|{json.dumps(text)}"] + good[text_at + 1:]
    assert any("text(0.0015)" in p for p in _compare("\n".join(bad)))
    # 6. A group mapped wrongly, and a harness FAIL line.
    group_at = next(i for i, c in enumerate(cases) if c["kind"] == "group" and c["sector"] == "Other")
    bad = good[:group_at] + [f'VEC|{group_at}|{{"group": "Other"}}'] + good[group_at + 1:]
    assert any("group('Other'" in p for p in _compare("\n".join(bad)))
    assert any("harness:" in p for p in _compare("\n".join(good + ["FAIL|harness|decode|x"])))


def test_the_extra_cases_cover_the_rules_they_claim():
    """Anti-vacuity for the non-vector cases: each rule must actually fire somewhere."""
    rollups = [_py_rollup(d) for d in _ROLLUP_DISPLAYS]
    assert any(r["rolled"] is not None for r in rollups), "no rollup case rolls anything"
    assert any(r["rolled"] is None and len(r["slices"]) > 1 for r in rollups)
    fixed = next(r for r, d in zip(rollups, _ROLLUP_DISPLAYS) if "Funds" in d)
    assert {"Other", "Crypto", "Funds", "Bonds"} <= {n for n, _ in fixed["slices"]}
    texts = [b.pct_text(x, is_whole=False) for x in _TEXT_NUMBERS]
    assert "<1%" in texts and ">99%" in texts and "100%" in [b.pct_text(1.0, is_whole=True)]
    # round(x, 1) differs from the naive (x * 10).rounded() / 10 for at least one input.
    naive = [math.floor(x * 10 + 0.5) / 10 for x in _TEXT_NUMBERS]
    assert any(round(x, 1) != n for x, n in zip(_TEXT_NUMBERS, naive)), "no tie-sensitive text input"
    groups = {(s, c): _py_group(s, c) for s, c in _GROUP_INPUTS}
    assert groups[("Information Technology", False)] == "Technology"
    assert groups[("Other", False)] is None and groups[("N/A", False)] is None
    assert groups[("Cannabis", False)] == "Cannabis" and groups[(None, True)] == "Crypto"
    qualities = [b.quality_micro(n, b.TARGET_EFFECTIVE_HOLDINGS) for n in _QUALITY_NUMBERS]
    assert 0 in qualities and b.QUALITY_SCALE in qualities


def test_the_direct_only_donut_is_the_servers():
    """Swift-free: the display map the app builds for a direct-only book (known groups +
    "Other" for unknown + the excluded slices) equals the server's `build_book(...).display`
    for every row vector without an excluded slice (the server only meets those inside funds)."""
    checked = 0
    for v in _vectors():
        rows = v["input"].get("rows")
        if not rows or any(r.get("excluded") for r in rows):
            continue
        total = b.sorted_sum(r["value"] for r in rows)
        direct = lt.merge_direct(
            lt.DirectHolding(ticker=r["ticker"], weight=r["value"] / total,
                             kind="crypto" if r.get("group") == b.CRYPTO_GROUP else "stock",
                             group=r.get("group"))
            for r in rows
        )
        server = lt.build_book(direct, {}).display
        mine = _direct_display(b.exposures_from_rows(
            [b.BreadthRow(ticker=r["ticker"], value=r["value"], group=r.get("group")) for r in rows]
        ).exposures)
        assert set(server) == set(mine), (v["name"], server, mine)
        for k in server:
            assert math.isclose(server[k], mine[k], rel_tol=1e-12), (v["name"], k, server[k], mine[k])
            assert round(server[k] * 100, 1) == round(mine[k] * 100, 1), (v["name"], k)
        checked += 1
    assert checked >= 30, f"only {checked} row vectors checked"
