"""The detail chart's indicator maths, EXECUTED against independent references (2026-12-21).

`frontend/ios/ios/Core/TechnicalIndicatorCalculator.swift` computes every line the asset-detail
chart draws: MA(20/50/200), Bollinger Bands (20, 2σ, population σ), RSI(14) with Wilder
smoothing, MACD(12, 26, 9) with SMA-seeded EMAs, and the SLOW stochastic (14, 3, 3). The app has
no XCTest target; `IndicatorSelfCheck` re-derives them at DEBUG launch, but only when someone
launches a DEBUG build. This test runs the SAME Swift file under `xcrun swift -` and compares
every value, bar by bar, with the textbook definitions written out below in plain Python.

The vectors hunt the outliers, not the happy path: empty and one-bar series, the exact first
bar of every indicator (13..18 bars for the stochastic, 19..21 for the 20-bar lines, 25..34 for
MACD, 199..201 for MA(200)), a flat series (0/0 everywhere), monotonic up and down series
(RSI 100 / 0), a spike, a BRK.A-sized price (~$700k), a sub-penny coin, a missing high/low
(NaN → the stochastic is nil across it, never a fabricated 50), and a 6,000-bar walk that
would expose drift in the running sums.

Every float crosses the boundary as its IEEE-754 bit pattern (hex), so no decimal parse can
blur a comparison; None/nil positions must match EXACTLY (a value one bar early or late is the
"line starts partway in" bug class).

⚠️ The EXECUTED tests compile Swift: on the owner's Mac they need a build slot (CLAUDE.md
"Machine safety"). Each has "executed" in its name, so a subagent runs `-k "not executed"`,
which still runs the Swift-free self-tests of the comparator. Skips when xcrun is missing.

Category 1 (pure) — no network, no Supabase.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import pytest

_REPO = Path(__file__).resolve().parents[2]
_CALC = _REPO / "frontend/ios/ios/Core/TechnicalIndicatorCalculator.swift"
_MODELS = _REPO / "frontend/ios/ios/Models/ChartModels.swift"

Series = List[Optional[float]]
_INDICATORS = (
    "sma20", "sma50", "sma200", "bbUpper", "bbMiddle", "bbLower", "rsi14",
    "macdLine", "macdSignal", "macdHist", "stochK", "stochD",
)
_REL_TOL = 1e-9


# ── floats as bit patterns ────────────────────────────────────────────────────────────


def _hex(x: float) -> str:
    return format(struct.unpack("<Q", struct.pack("<d", float(x)))[0], "x")


def _unhex(s: str) -> float:
    return struct.unpack("<d", struct.pack("<Q", int(s, 16)))[0]


# ── the textbook references (written the slow, obvious way) ───────────────────────────


def ref_sma(closes: Sequence[float], period: int) -> Series:
    out: Series = [None] * len(closes)
    for i in range(period - 1, len(closes)):
        window = closes[i - period + 1: i + 1]
        out[i] = sum(window) / period
    return out


def ref_ema(values: Sequence[float], period: int) -> Series:
    out: Series = [None] * len(values)
    if len(values) < period:
        return out
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    k = 2.0 / (period + 1)
    for i in range(period, len(values)):
        prev = (values[i] - prev) * k + prev
        out[i] = prev
    return out


def ref_bollinger(closes: Sequence[float], period: int = 20, mult: float = 2.0) -> Tuple[Series, Series, Series]:
    n = len(closes)
    up: Series = [None] * n
    mid: Series = [None] * n
    lo: Series = [None] * n
    for i in range(period - 1, n):
        window = closes[i - period + 1: i + 1]
        m = sum(window) / period
        sd = math.sqrt(sum((c - m) ** 2 for c in window) / period)   # population σ
        mid[i], up[i], lo[i] = m, m + mult * sd, m - mult * sd
    return up, mid, lo


def ref_rsi(closes: Sequence[float], period: int = 14) -> Series:
    n = len(closes)
    out: Series = [None] * n
    if n <= period:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, n)]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, n)]
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period

    def value(g: float, l: float) -> float:
        # The TradingView convention: no losses in the window → 100 (a flat window too).
        return 100.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l)

    out[period] = value(ag, al)
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        out[i + 1] = value(ag, al)
    return out


def ref_macd(closes: Sequence[float]) -> Tuple[Series, Series, Series]:
    n = len(closes)
    line: Series = [None] * n
    signal: Series = [None] * n
    hist: Series = [None] * n
    if n < 26:
        return line, signal, hist
    fast, slow = ref_ema(closes, 12), ref_ema(closes, 26)
    for i in range(n):
        if fast[i] is not None and slow[i] is not None:
            line[i] = fast[i] - slow[i]
    start = next(i for i, v in enumerate(line) if v is not None)      # 25
    sig = ref_ema([v for v in line[start:]], 9)                       # first at start + 8
    for j, v in enumerate(sig):
        signal[start + j] = v
    for i in range(n):
        if line[i] is not None and signal[i] is not None:
            hist[i] = line[i] - signal[i]
    return line, signal, hist


def ref_slow_stochastic(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float],
                        k: int = 14, smooth: int = 3, d: int = 3) -> Tuple[Series, Series]:
    n = len(closes)
    raw: Series = [None] * n
    for i in range(k - 1, n):
        hs, ls = highs[i - k + 1: i + 1], lows[i - k + 1: i + 1]
        if not math.isfinite(closes[i]) or not all(math.isfinite(x) for x in list(hs) + list(ls)):
            continue                                   # a window holding a missing range: nil
        hh, ll = max(hs), min(ls)
        raw[i] = 50.0 if hh - ll <= 0 else (closes[i] - ll) / (hh - ll) * 100.0

    def sma_of(xs: Series, p: int, first: int) -> Series:
        out: Series = [None] * n
        for i in range(max(first, p - 1), n):
            window = xs[i - p + 1: i + 1]
            if all(v is not None for v in window):
                out[i] = sum(window) / p
        return out

    slow_k = sma_of(raw, smooth, k - 1 + smooth - 1)                 # first at 15
    slow_d = sma_of(slow_k, d, k - 1 + smooth - 1 + d - 1)           # first at 17
    return slow_k, slow_d


def reference(closes: List[float], highs: List[float], lows: List[float]) -> Dict[str, Series]:
    up, mid, lo = ref_bollinger(closes)
    line, signal, hist = ref_macd(closes)
    k, d = ref_slow_stochastic(highs, lows, closes)
    return {
        "sma20": ref_sma(closes, 20), "sma50": ref_sma(closes, 50), "sma200": ref_sma(closes, 200),
        "bbUpper": up, "bbMiddle": mid, "bbLower": lo,
        "rsi14": ref_rsi(closes),
        "macdLine": line, "macdSignal": signal, "macdHist": hist,
        "stochK": k, "stochD": d,
    }


# ── the cases ─────────────────────────────────────────────────────────────────────────


def _walk(n: int, seed: int, start: float, vol: float = 0.02) -> Tuple[List[float], List[float], List[float]]:
    rng = random.Random(seed)
    closes, highs, lows = [], [], []
    price = start
    for _ in range(n):
        price = max(price * (1.0 + rng.gauss(0.0, vol)), start * 1e-3)
        spread = price * abs(rng.gauss(0.0, vol / 2))
        closes.append(price)
        highs.append(price + spread * rng.random())
        lows.append(price - spread * rng.random())
    return closes, highs, lows


def _cases() -> List[dict]:
    cases: List[Tuple[str, List[float], List[float], List[float]]] = []
    cases.append(("empty", [], [], []))
    cases.append(("one-bar", [10.0], [10.5], [9.5]))
    # Every indicator's first bar, from both sides.
    for n in (13, 14, 15, 16, 17, 18, 19, 20, 21, 25, 26, 27, 33, 34, 35, 199, 200, 201):
        c, h, l = _walk(n, seed=n, start=30.0)
        cases.append((f"boundary-{n}", c, h, l))
    flat = [25.0] * 260
    cases.append(("flat", flat, flat, flat))
    up = [10.0 + i * 0.5 for i in range(120)]
    cases.append(("monotonic-up", up, [x + 0.25 for x in up], [x - 0.25 for x in up]))
    down = [100.0 - i * 0.5 for i in range(120)]
    cases.append(("monotonic-down", down, [x + 0.25 for x in down], [x - 0.25 for x in down]))
    c, h, l = _walk(300, seed=11, start=40.0)
    c[150] *= 1000.0
    h[150] = c[150] * 1.01
    cases.append(("spike", c, h, l))
    cases.append(("brk-a", *_walk(1500, seed=12, start=700_000.0, vol=0.01)))
    cases.append(("sub-penny", *_walk(400, seed=13, start=0.0004, vol=0.05)))
    c, h, l = _walk(160, seed=14, start=12.0)
    h[70] = float("nan")
    l[70] = float("nan")
    cases.append(("missing-range", c, h, l))
    cases.append(("long-6000", *_walk(6000, seed=15, start=55.0)))
    return [
        {"name": name, "closes": [_hex(x) for x in c], "highs": [_hex(x) for x in h], "lows": [_hex(x) for x in l]}
        for name, c, h, l in cases
    ]


# ── Swift harness ─────────────────────────────────────────────────────────────────────

_HARNESS = r'''
struct HCase: Decodable { let name: String; let closes: [String]; let highs: [String]; let lows: [String] }

func dbl(_ s: String) -> Double {
    guard let bits = UInt64(s, radix: 16) else {
        print("FAIL|harness|bad float bits \(s)")
        return .nan
    }
    return Double(bitPattern: bits)
}
func hex(_ x: Double) -> String { String(x.bitPattern, radix: 16) }
func line(_ v: [Double?]) -> String { v.map { $0.map(hex) ?? "n" }.joined(separator: ",") }

do {
    let cases = try JSONDecoder().decode([HCase].self, from: Data(casesJSON.utf8))
    for (i, c) in cases.enumerated() {
        let closes = c.closes.map(dbl), highs = c.highs.map(dbl), lows = c.lows.map(dbl)
        let T = TechnicalIndicatorCalculator.self
        let bb = T.bollingerBands(closes: closes)
        let macd = T.macd(closes: closes)
        let stoch = T.slowStochastic(highs: highs, lows: lows, closes: closes)
        let rows: [(String, [Double?])] = [
            ("sma20", T.sma(closes: closes, period: 20)),
            ("sma50", T.sma(closes: closes, period: 50)),
            ("sma200", T.sma(closes: closes, period: 200)),
            ("bbUpper", bb.upper), ("bbMiddle", bb.middle), ("bbLower", bb.lower),
            ("rsi14", T.rsi(closes: closes, period: 14).values),
            ("macdLine", macd.macdLine), ("macdSignal", macd.signalLine), ("macdHist", macd.histogram),
            ("stochK", stoch.kValues), ("stochD", stoch.dValues),
        ]
        for (name, values) in rows { print("VEC|\(i)|\(name)|" + line(values)) }
    }
    print("DONE|\(cases.count)")
} catch {
    print("FAIL|harness|decode|\(error)")
}
'''

_STRUCTS = ("BollingerBandData", "RSIData", "MACDData", "StochasticData")


def _result_structs(models: str) -> str:
    """The four result structs, cut from ChartModels.swift (the app's own declarations)."""
    blocks = []
    for name in _STRUCTS:
        m = re.search(r"nonisolated struct " + name + r": Sendable \{[^}]*\}", models)
        assert m, f"{name} is no longer declared in ChartModels.swift as the harness expects"
        blocks.append(m.group(0))
    return "\n\n".join(blocks)


def _swift_source(cases: List[dict]) -> str:
    cases_json = json.dumps(cases)
    assert '"""#' not in cases_json
    return (
        "import Foundation\n\n"
        + _result_structs(_MODELS.read_text(encoding="utf-8")) + "\n\n"
        + _CALC.read_text(encoding="utf-8") + "\n"
        + 'let casesJSON = #"""\n' + cases_json + '\n"""#\n'
        + _HARNESS
    )


def _run_swift(cases: List[dict]) -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    assert _CALC.exists(), f"{_CALC} is missing — every executed case is vacuous"
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=_swift_source(cases), text=True, encoding="utf-8",
            capture_output=True, timeout=300, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually the calculator stopped "
            "compiling standalone (an app type or SwiftUI crept into it).\n"
            f"stdout:\n{proc.stdout[-4000:]}\nstderr:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout


# ── comparator ────────────────────────────────────────────────────────────────────────


def _parse(output: str) -> Dict[Tuple[int, str], Series]:
    got: Dict[Tuple[int, str], Series] = {}
    for raw in output.splitlines():
        if not raw.startswith("VEC|"):
            continue
        _, idx, name, values = raw.split("|", 3)
        got[(int(idx), name)] = [] if values == "" else [None if v == "n" else _unhex(v) for v in values.split(",")]
    return got


def _close(a: float, b: float, scale: float) -> bool:
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return abs(a - b) <= _REL_TOL * max(abs(a), abs(b), scale)


def _compare(cases: List[dict], output: str) -> List[str]:
    got = _parse(output)
    problems: List[str] = []
    for i, case in enumerate(cases):
        closes = [_unhex(x) for x in case["closes"]]
        highs = [_unhex(x) for x in case["highs"]]
        lows = [_unhex(x) for x in case["lows"]]
        ref = reference(closes, highs, lows)
        # A price-scaled floor for values that should be ~0 (MACD on a flat series).
        scale = max([abs(x) for x in closes if math.isfinite(x)] + [1.0])
        for name in _INDICATORS:
            series = got.get((i, name))
            if series is None:
                problems.append(f"{case['name']}: {name} missing from the harness output")
                continue
            want = ref[name]
            if len(series) != len(want):
                problems.append(f"{case['name']}: {name} has {len(series)} values, want {len(want)}")
                continue
            pscale = 100.0 if name in ("rsi14", "stochK", "stochD") else scale
            for j, (g, w) in enumerate(zip(series, want)):
                if (g is None) != (w is None):
                    problems.append(f"{case['name']}: {name}[{j}] is {g}, want {w}")
                    break
                if g is not None and not _close(g, w, pscale):
                    problems.append(f"{case['name']}: {name}[{j}] = {g!r}, want {w!r}")
                    break
    return problems


def _python_twin(cases: List[dict]) -> str:
    """What a correct harness prints, built from the references — feeds the comparator tests."""
    lines = []
    for i, case in enumerate(cases):
        ref = reference(
            [_unhex(x) for x in case["closes"]], [_unhex(x) for x in case["highs"]], [_unhex(x) for x in case["lows"]],
        )
        for name in _INDICATORS:
            lines.append(f"VEC|{i}|{name}|" + ",".join("n" if v is None else _hex(v) for v in ref[name]))
    lines.append(f"DONE|{len(cases)}")
    return "\n".join(lines)


# ── executed (needs a build slot) ─────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def cases() -> List[dict]:
    return _cases()


@pytest.fixture(scope="module")
def swift_output(cases: List[dict]) -> str:
    return _run_swift(cases)


def test_indicator_math_executed_matches_the_textbook_on_every_bar(cases, swift_output):
    problems = _compare(cases, swift_output)
    assert not problems, (
        f"{len(problems)} indicator series differ from the textbook definition:\n  " + "\n  ".join(problems)
    )


def test_indicator_math_executed_harness_ran_every_case(cases, swift_output):
    """Anti-vacuity: one line per case and indicator, and no FAIL line."""
    assert "FAIL|" not in swift_output, swift_output[-2000:]
    got = _parse(swift_output)
    assert len(got) == len(cases) * len(_INDICATORS)
    assert f"DONE|{len(cases)}" in swift_output


# ── Swift-free (any session may run these) ────────────────────────────────────────────


def test_the_comparator_accepts_the_python_twin(cases):
    assert _compare(cases, _python_twin(cases)) == []


def test_the_comparator_flags_an_early_value_a_late_value_and_a_wrong_number(cases):
    twin = _python_twin(cases).splitlines()
    names = [c["name"] for c in cases]
    i = names.index("boundary-35")

    def mutate(indicator: str, fn) -> List[str]:
        out = []
        for raw in twin:
            prefix = f"VEC|{i}|{indicator}|"
            if raw.startswith(prefix):
                vals = raw[len(prefix):].split(",")
                raw = prefix + ",".join(fn(vals))
            out.append(raw)
        return _compare(cases, "\n".join(out))

    # MACD signal one bar EARLY (index 32 gets a value) — the "starts partway" class.
    assert mutate("macdSignal", lambda v: v[:32] + [_hex(0.5)] + v[33:])
    # Slow %K one bar LATE (index 15 lost).
    assert mutate("stochK", lambda v: v[:15] + ["n"] + v[16:])
    # RSI off in the 7th significant digit.
    assert mutate("rsi14", lambda v: v[:20] + [_hex(_unhex(v[20]) * (1 + 1e-7))] + v[21:])


def test_the_references_pin_the_textbook_first_index_of_every_indicator():
    """The references themselves: one wrong first index here would make the whole test agree
    with a wrong calculator."""
    c, h, l = _walk(60, seed=99, start=20.0)
    ref = reference(c, h, l)

    def first(xs: Series) -> int:
        return next(i for i, v in enumerate(xs) if v is not None)

    assert first(ref["sma20"]) == 19
    assert first(ref["bbUpper"]) == 19
    assert first(ref["rsi14"]) == 14
    assert first(ref["macdLine"]) == 25
    assert first(ref["macdSignal"]) == 33
    assert first(ref["stochK"]) == 15
    assert first(ref["stochD"]) == 17


def test_the_cases_hold_the_outliers_they_claim(cases):
    names = {c["name"] for c in cases}
    for needed in ("empty", "one-bar", "flat", "monotonic-up", "monotonic-down", "spike", "brk-a",
                   "sub-penny", "missing-range", "long-6000", "boundary-16", "boundary-17", "boundary-200"):
        assert needed in names, needed
    flat_ref = reference([25.0] * 40, [25.0] * 40, [25.0] * 40)
    assert flat_ref["rsi14"][20] == 100.0 and flat_ref["stochK"][20] == 50.0
    missing = next(c for c in cases if c["name"] == "missing-range")
    ref = reference(*[[_unhex(x) for x in missing[k]] for k in ("closes", "highs", "lows")])
    assert ref["stochK"][75] is None and ref["stochK"][100] is not None
