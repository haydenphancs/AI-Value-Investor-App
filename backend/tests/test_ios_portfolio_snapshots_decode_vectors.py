"""The iOS portfolio Snapshots decoder replays the radar's server answers, EXECUTED (2026-12-11).

Package C of Portfolio Insights batch 3: the "Quality mix" bars became the stock screen's five-axis
Snapshots radar for the whole portfolio (owner 2026-12-11: "Keep all 5 axes", "Weighted by
value"). The card (`PortfolioSnapshotsCard`) draws `PortfolioQualityDTO.snapshotAxes`, and a
failed decode is a blank card with no log, so the DTOs read every radar field leniently: a
wrong-typed field is nil, a bad row is dropped — never the axis, never the answer.

This file cuts the Foundation-only quality block out of
`frontend/ios/ios/Models/TrackingModels.swift` (from its `// MARK: - Portfolio quality mix`
line to `// MARK: - End of the portfolio quality mix`), adds the two helpers it leans on
(`LenientElement` from the same file, `LenientInt` from `Core/Utilities/FiniteNumeric.swift`)
and a harness, and pipes it into `xcrun swift -`. The harness decodes every vector in
`tests/data/portfolio_snapshots_decode_vectors_v1.json` — plus one answer built at test time by
the REAL backend (`_radar_axes` → `PortfolioQualityResponse`) — and prints one JSON line per
case. Python compares each line with `_twin`, a Python mirror of the Swift mapping, and with the
structured `_WANT` table that pins the decisions:

  * an answer without `axes` (a server from before the radar), with `axes` null, not an array,
    empty or holding only unknown keys has NO radar: `snapshot` null and `is_incomplete` true —
    the card's failed state with Retry, re-asked on open and on pull-to-refresh;
  * an axis is rated only with a 1-5 `level` AND a finite `score`; anything else draws as
    "not rated" (level 0, score null), never a guessed level;
  * unknown axis keys are left out, a repeated key keeps its first, keys are trimmed and
    lower-cased, axes come out in `RADAR_AXES` order;
  * holding rows: a non-object row is dropped, a blank ticker is dropped, a ticker is
    upper-cased, a negative or non-numeric weight is nil ("—"), a rating outside 1-5 is 0, each
    row keeps its position as its id (a repeated ticker is two rows);
  * `pending` falls back to the rows that say so, and is never negative;
  * the required scalars stay strict (a missing `considered` fails the decode, as before).

⚠️ The EXECUTED tests compile Swift: on the owner's Mac they need a build slot (CLAUDE.md
"Machine safety"). Each has "executed" in its name, so a subagent runs `-k "not executed"`,
which still runs the Swift-free self-tests. Skips when xcrun is missing.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend/ios/ios"
_MODELS = _IOS / "Models/TrackingModels.swift"
_FINITE = _IOS / "Core/Utilities/FiniteNumeric.swift"
_VECTORS = Path(__file__).resolve().parent / "data/portfolio_snapshots_decode_vectors_v1.json"

_BEGIN = "// MARK: - Portfolio quality mix (GET /portfolios/{id}/insights/quality)"
_END = "// MARK: - End of the portfolio quality mix"
_ELEMENT_OPENER = "private struct LenientElement<Wrapped: Decodable>: Decodable {"

_AXIS_KEYS = ["profitability", "growth", "price", "health", "ownership"]
_TOL = 1e-9


# ── vectors ──────────────────────────────────────────────────────────────────────────────


def _backend_vector() -> Dict[str, Any]:
    """An answer the REAL backend builds: `_radar_axes` over four holdings (a fund among them,
    one rating still pending), validated through `PortfolioQualityResponse`."""
    from app.schemas.tracking import PortfolioQualityResponse
    from app.services.portfolio_insights_service import _QUALITY_PENDING, RADAR_AXES, _radar_axes

    holdings = [("NVDA", 0.45), ("INTC", 0.25), ("AAPL", 0.2), ("SPY", 0.1)]
    per_axis = {
        "profitability": {"NVDA": 5, "INTC": 2, "AAPL": 5},
        "growth": {"NVDA": 5, "INTC": 1, "AAPL": 3},
        "price": {"NVDA": 2, "INTC": 4, "AAPL": _QUALITY_PENDING},
        "health": {"NVDA": 5, "INTC": 3, "AAPL": 4},
        "ownership": {"NVDA": 3, "INTC": 3, "AAPL": 3},
    }
    ratings = {(key, t): r for key, _ in RADAR_AXES for t, r in per_axis[key].items()}
    axes, rated_pct = _radar_axes(holdings, ratings)
    answer = PortfolioQualityResponse(
        computed_at="2026-12-11T15:00:00+00:00", considered=4, scored=4,
        considered_value_pct=100.0, dimensions=[], axes=axes, radar_rated_value_pct=rated_pct,
    )
    return {"name": "backend_real", "json": json.loads(answer.model_dump_json())}


def _vectors() -> List[Dict[str, Any]]:
    return json.loads(_VECTORS.read_text(encoding="utf-8")) + [_backend_vector()]


# ── the Python twin of the Swift mapping ────────────────────────────────────────────────


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _string(v: Any) -> Optional[str]:
    return v if isinstance(v, str) else None


def _double(v: Any) -> Optional[float]:
    return float(v) if _is_number(v) else None


def _lenient_int(v: Any) -> Optional[int]:
    """`LenientInt`: an int, a finite number truncated, or a numeric string."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if math.isfinite(v) else None
    if isinstance(v, str):
        try:
            return int(v.replace(",", "").strip())
        except ValueError:
            return None
    return None


def _strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _dimension_ok(row: Any) -> bool:
    """`QualityDimensionDTO`'s synthesized (strict) decode, row by row."""
    if not isinstance(row, dict):
        return False
    if not isinstance(row.get("key"), str) or not isinstance(row.get("label"), str):
        return False
    buckets = row.get("buckets")
    if not isinstance(buckets, list):
        return False
    for b in buckets:
        if not (isinstance(b, dict) and isinstance(b.get("key"), str) and isinstance(b.get("label"), str)
                and _strict_int(b.get("count")) and _is_number(b.get("weight_pct"))):
            return False
        tickers = b.get("tickers")
        if tickers is not None and not (isinstance(tickers, list) and all(isinstance(t, str) for t in tickers)):
            return False
    pending = row.get("pending")
    return pending is None or _strict_int(pending)


def _twin_axis(raw: Dict[str, Any], key: str) -> Dict[str, Any]:
    holdings: List[list] = []
    rows = [r for r in raw.get("holdings", []) if isinstance(r, dict)] if isinstance(raw.get("holdings"), list) else []
    for position, row in enumerate(rows):
        ticker = (_string(row.get("ticker")) or "").strip().upper()
        if not ticker:
            continue
        rating = _lenient_int(row.get("rating")) or 0
        weight = _double(row.get("weight_pct"))
        holdings.append([
            position, ticker,
            weight if weight is not None and math.isfinite(weight) and weight >= 0 else None,
            rating if 1 <= rating <= 5 else 0,
            row.get("pending") is True,
        ])
    level = _lenient_int(raw.get("level")) or 0
    score = _double(raw.get("score"))
    rated = 1 <= level <= 5 and score is not None and math.isfinite(score)
    share = _double(raw.get("rated_value_pct"))
    pending = _lenient_int(raw.get("pending"))
    if pending is None:
        pending = sum(1 for h in holdings if h[4])
    return {
        "key": key, "level": level if rated else 0, "score": score if rated else None,
        "rated": share if share is not None and math.isfinite(share) and share >= 0 else None,
        "pending": max(0, pending), "holdings": holdings,
    }


def _twin(answer: Any) -> Dict[str, Any]:
    """What the Swift harness must print for `answer` (one decoded JSON value)."""
    if answer is None:
        return {"decoded": True, "is_nil": True}
    if not isinstance(answer, dict):
        return {"decoded": False}
    if not (isinstance(answer.get("computed_at"), str) and _strict_int(answer.get("considered"))
            and _strict_int(answer.get("scored")) and _is_number(answer.get("considered_value_pct"))):
        return {"decoded": False}
    dims_raw = answer.get("dimensions")
    dims = [d for d in dims_raw if _dimension_ok(d)] if isinstance(dims_raw, list) else []
    axes_raw = answer.get("axes")
    axes = [a for a in axes_raw if isinstance(a, dict)] if isinstance(axes_raw, list) else None
    snapshot: Optional[List[Dict[str, Any]]] = None
    if axes is not None:
        by_key: Dict[str, Dict[str, Any]] = {}
        for a in axes:
            key = (_string(a.get("key")) or "").strip().lower()
            if key in _AXIS_KEYS and key not in by_key:
                by_key[key] = _twin_axis(a, key)
        snapshot = [by_key[k] for k in _AXIS_KEYS if k in by_key] or None
    if snapshot is not None:
        pending_count = sum(a["pending"] for a in snapshot)
    else:
        pending_count = sum(max(0, d.get("pending") or 0) for d in dims)
    listed = {h[1] for a in snapshot or [] for h in a["holdings"]}
    rated = {h[1] for a in snapshot or [] for h in a["holdings"] if h[3] > 0}
    return {
        "decoded": True, "is_nil": False,
        "dimensions_count": len(dims),
        "raw_axes_count": None if axes is None else len(axes),
        "radar_rated": _double(answer.get("radar_rated_value_pct")),
        "snapshot": snapshot,
        "pending_count": pending_count,
        "is_incomplete": pending_count > 0 or snapshot is None,
        "has_any": bool(rated),
        "covers_every": bool(listed) and listed <= rated,
    }


# ── the decisions, pinned by hand ────────────────────────────────────────────────────────

_FULL_LEVELS = [4, 4, 3, 4, 3]  # NVDA 50 / INTC 30 means: 3.875, 3.625, 2.75, 4.25, 3.0

_WANT: Dict[str, Dict[str, Any]] = {
    "full": {"keys": _AXIS_KEYS, "levels": _FULL_LEVELS, "is_incomplete": False,
             "has_any": True, "covers_every": False, "pending_count": 0},
    "null_answer": {"is_nil": True},
    "no_axes_older_server": {"snapshot": None, "raw_axes_count": None, "is_incomplete": True,
                             "dimensions_count": 1},
    "axes_null": {"snapshot": None, "is_incomplete": True},
    "axes_not_an_array": {"snapshot": None, "raw_axes_count": None, "is_incomplete": True},
    "axes_empty": {"snapshot": None, "raw_axes_count": 0, "is_incomplete": True},
    "unknown_axis_key_ignored": {"keys": _AXIS_KEYS, "raw_axes_count": 6},
    "only_unknown_keys": {"snapshot": None, "is_incomplete": True},
    "duplicate_key_first_wins": {"keys": _AXIS_KEYS, "levels": _FULL_LEVELS},
    "key_case_and_space": {"keys": _AXIS_KEYS, "levels": _FULL_LEVELS},
    "bad_axis_row_dropped": {"keys": ["profitability", "growth", "health", "ownership"],
                             "raw_axes_count": 4, "is_incomplete": False},
    "axis_key_wrong_type": {"keys": ["growth", "price", "health", "ownership"]},
    "axis_fields_wrong_type": {"levels": [0, 4, 3, 4, 3], "first_axis_pending": 2,
                               "first_axis_rated": None, "pending_count": 2},
    "level_without_score_not_rated": {"levels": [4, 4, 3, 0, 3]},
    "score_without_level_not_rated": {"levels": [4, 4, 3, 0, 3]},
    "level_out_of_range_not_rated": {"levels": [4, 4, 3, 0, 3]},
    "level_as_whole_float": {"levels": _FULL_LEVELS},
    "score_past_five_kept_for_the_atom_to_clamp": {"levels": [5, 4, 3, 4, 3], "first_axis_score": 9.5},
    "holding_rows_lenient": {"first_axis_holdings": [
        [0, "NVDA", 50.0, 5, False], [3, "INTC", None, 0, False], [4, "AMD", None, 4, False],
        [5, "NVDA", 5.0, 2, False], [6, "SMCI", 2.0, 3, True],
    ]},
    "pending_count_fallbacks": {"levels": [4, 0, 3, 4, 3], "pending_count": 2},
    "all_unrated": {"levels": [0, 0, 0, 0, 0], "has_any": False, "covers_every": False,
                    "is_incomplete": False, "radar_rated": 0.0},
    "all_pending": {"levels": [0, 0, 0, 0, 0], "has_any": False, "pending_count": 10,
                    "is_incomplete": True},
    "radar_misses_a_sliver": {"has_any": True, "covers_every": False, "radar_rated": 99.6},
    "every_holding_rated_somewhere": {"has_any": True, "covers_every": True},
    "dimension_bad_row_dropped": {"dimensions_count": 2, "pending_count": 0, "is_incomplete": False},
    "dimensions_not_an_array": {"dimensions_count": 0, "keys": _AXIS_KEYS},
    "missing_required_field_throws": {"decoded": False},
    "radar_share_wrong_type": {"radar_rated": None, "keys": _AXIS_KEYS},
    "capped_answer_with_a_future_field": {"keys": _AXIS_KEYS, "is_incomplete": False},
    # The real backend: price has one pending (AAPL), SPY (a fund) is listed and never rated.
    "backend_real": {"keys": _AXIS_KEYS, "pending_count": 1, "is_incomplete": True,
                     "has_any": True, "covers_every": False},
}


def _view(row: Dict[str, Any], key: str) -> Any:
    snap = row.get("snapshot")
    if key == "keys":
        return None if snap is None else [a["key"] for a in snap]
    if key == "levels":
        return None if snap is None else [a["level"] for a in snap]
    if key.startswith("first_axis_"):
        return None if not snap else snap[0][key[len("first_axis_"):]]
    return row.get(key, "<absent>")


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if _is_number(a) and _is_number(b):
        return math.isclose(float(a), float(b), rel_tol=_TOL, abs_tol=_TOL)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def _problems(got: Dict[str, Dict[str, Any]], vectors: List[Dict[str, Any]]) -> List[str]:
    """Every case against the twin (whole line) and against `_WANT` (the decisions)."""
    problems: List[str] = []
    for case in vectors:
        name = case["name"]
        row = got.get(name)
        if row is None:
            problems.append(f"{name}: no output line")
            continue
        twin = _twin(case["json"])
        if twin["decoded"] is False:
            if row.get("decoded") is not False:
                problems.append(f"{name}: decoded, but the twin says the decode must throw")
            continue
        if row.get("decoded") is not True:
            problems.append(f"{name}: the decode THREW ({row.get('error')}) — a blank card")
            continue
        for key, value in twin.items():
            if not _same(row.get(key, "<absent>"), value):
                problems.append(f"{name}.{key}: {row.get(key, '<absent>')!r} != {value!r}")
        for key, value in _WANT.get(name, {}).items():
            if not _same(_view(row, key), value):
                problems.append(f"{name} [want] {key}: {_view(row, key)!r} != {value!r}")
    return problems


# ── the harness ──────────────────────────────────────────────────────────────────────────


def _cut(src: str, begin: str, end: str) -> str:
    at = src.index(begin)
    stop = src.index(end, at)
    return src[at:stop]


def _cut_braced(src: str, opener: str) -> str:
    at = src.index(opener)
    brace = src.index("{", at)
    depth = 0
    for i in range(brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[at:i + 1]
    raise AssertionError(f"unbalanced braces after {opener!r}")


_HARNESS = r'''
func opt(_ x: Any?) -> Any { x ?? NSNull() }

func axisLine(_ a: PortfolioSnapshotAxis) -> [String: Any] {
    let holdings: [[Any]] = a.holdings.map { h in [h.id, h.ticker, opt(h.weightPct), h.rating, h.isPending] }
    return ["key": a.key, "level": a.level, "score": opt(a.score), "rated": opt(a.ratedValuePct),
            "pending": a.pending, "holdings": holdings]
}

let raw = #"""
__VECTORS__
"""#
let cases = try! JSONSerialization.jsonObject(with: Data(raw.utf8)) as! [[String: Any]]
for c in cases {
    let name = c["name"] as! String
    let body = try! JSONSerialization.data(withJSONObject: c["json"]!, options: [.fragmentsAllowed])
    var out: [String: Any] = ["name": name]
    do {
        let decoded = try JSONDecoder().decode(PortfolioQualityDTO?.self, from: body)
        out["decoded"] = true
        if let q = decoded {
            out["is_nil"] = false
            out["dimensions_count"] = q.dimensions.count
            out["raw_axes_count"] = opt(q.axes?.count)
            out["radar_rated"] = opt(q.radarRatedValuePct)
            out["pending_count"] = q.pendingCount
            out["is_incomplete"] = q.isIncomplete
            out["has_any"] = q.radarHasAnyRating
            out["covers_every"] = q.radarCoversEveryHolding
            if let axes = q.snapshotAxes {
                out["snapshot"] = axes.map(axisLine)
            } else {
                out["snapshot"] = NSNull()
            }
        } else {
            out["is_nil"] = true
        }
    } catch {
        out["decoded"] = false
        out["error"] = "\(type(of: error)): \(error)"
    }
    let line = try! JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
    print("VEC|" + String(data: line, encoding: .utf8)!)
}
print("DONE|\(cases.count)")
'''


def _harness_source() -> str:
    models = _MODELS.read_text(encoding="utf-8")
    section = _cut(models, _BEGIN, _END)
    element = _cut_braced(models, _ELEMENT_OPENER)
    finite = _FINITE.read_text(encoding="utf-8")
    vectors = json.dumps(_vectors(), ensure_ascii=False)
    assert '"""#' not in vectors
    prelude = (
        "import Foundation\nimport OSLog\n\n"
        'nonisolated let insightsDecodeLog = Logger(subsystem: "com.phan.caydex", category: "portfolio-insights")\n\n'
    )
    return "\n".join([prelude, finite, element, section, _HARNESS.replace("__VECTORS__", vectors)])


def _parse(stdout: str, vectors: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    got: Dict[str, Dict[str, Any]] = {}
    done = None
    for line in stdout.splitlines():
        if line.startswith("VEC|"):
            row = json.loads(line[4:])
            got[row["name"]] = row
        elif line.startswith("DONE|"):
            done = int(line[5:])
    assert done == len(vectors), f"harness did not finish every case (DONE={done})"
    return got


# ── Swift-free self-tests (any agent may run these) ──────────────────────────────────────


def test_every_vector_has_a_structured_expectation():
    names = [v["name"] for v in _vectors()]
    assert len(names) == len(set(names)) == 30
    assert set(names) == set(_WANT), sorted(set(names) ^ set(_WANT))


def test_the_twin_meets_every_pinned_decision():
    """The twin is the comparator for the whole line, so it must itself agree with the
    hand-pinned decisions; a twin that drifted would wave a wrong decoder through."""
    vectors = _vectors()
    twin_lines = {v["name"]: {"name": v["name"], **_twin(v["json"])} for v in vectors}
    assert _problems(twin_lines, vectors) == []


def test_the_axis_keys_are_the_backends():
    from app.services.portfolio_insights_service import RADAR_AXES

    assert _AXIS_KEYS == [k for k, _ in RADAR_AXES]
    models = _MODELS.read_text(encoding="utf-8")
    keys = 'static let snapshotAxisKeys = ["profitability", "growth", "price", "health", "ownership"]'
    assert keys in _cut(models, _BEGIN, _END), "the Swift axis keys drifted from RADAR_AXES"


def test_the_comparator_flags_a_wrong_line():
    vectors = _vectors()
    good = {v["name"]: {"name": v["name"], **_twin(v["json"])} for v in vectors}
    bad = json.loads(json.dumps(good))
    bad["full"]["snapshot"][2]["level"] = 2                    # a level the server did not send
    bad["no_axes_older_server"]["is_incomplete"] = False       # an old answer read as complete
    bad["holding_rows_lenient"]["snapshot"][0]["holdings"][1][0] = 1   # ids renumbered
    bad["missing_required_field_throws"] = {"name": "missing_required_field_throws", "decoded": True}
    del bad["axes_empty"]
    found = _problems(bad, vectors)
    assert any(p.startswith("full.snapshot") for p in found)
    assert any(p.startswith("no_axes_older_server.is_incomplete") for p in found)
    assert any(p.startswith("holding_rows_lenient.snapshot") for p in found)
    assert any(p.startswith("missing_required_field_throws: decoded") for p in found)
    assert "axes_empty: no output line" in found


def test_the_cut_block_is_foundation_only_and_self_contained():
    models = _MODELS.read_text(encoding="utf-8")
    section = _cut(models, _BEGIN, _END)
    for token in ("struct PortfolioQualityDTO", "struct QualityAxisDTO", "struct QualityAxisHoldingDTO",
                  "struct PortfolioSnapshotAxis", "struct PortfolioSnapshotHolding",
                  "func lenientQualityField", "var snapshotAxes"):
        assert token in section, f"{token} left the cut block — the harness would not compile"
    code = re.sub(r"//[^\n]*", "", section)  # the doc comments may name the card and its views
    for banned in ("SwiftUI", "Color", "AppColors", "SnapshotRatingLevel", "SnapshotCategory", "View"):
        assert banned not in code, f"the cut block now needs {banned!r}: the harness cannot run it"
    assert _cut_braced(models, _ELEMENT_OPENER).rstrip().endswith("}")
    finite = _FINITE.read_text(encoding="utf-8")
    assert "struct LenientInt" in finite
    assert [ln for ln in finite.splitlines() if ln.startswith("import ")] == ["import Foundation"]
    assert "__VECTORS__" not in _harness_source()


# ── executed (needs a build slot) ─────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def swift_output() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=_harness_source(), text=True, encoding="utf-8",
            capture_output=True, timeout=300, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    assert proc.returncode == 0, f"swift failed:\nSTDOUT:\n{proc.stdout[-4000:]}\nSTDERR:\n{proc.stderr[-6000:]}"
    return proc.stdout


def test_snapshots_decode_executed_every_vector_matches(swift_output: str):
    vectors = _vectors()
    assert _problems(_parse(swift_output, vectors), vectors) == []


def test_snapshots_decode_executed_only_the_strict_case_throws(swift_output: str):
    vectors = _vectors()
    got = _parse(swift_output, vectors)
    threw = sorted(n for n, r in got.items() if r.get("decoded") is not True)
    assert threw == ["missing_required_field_throws"], [(n, got[n].get("error")) for n in threw]
