"""Categorical x-axes draw only their chosen ticks (2026-12-10).

The report's Insider Activity chart (`SmartMoneyFlowChart`, 13 "MM/YYYY" months) and
Capital Allocation chart (`CapitalAllocationMiniChart`, 8 quarters) each pick ~4 evenly
spaced ticks and pass them as `AxisMarks(values: <[String]>)`. On a categorical (String)
axis Swift Charts still ran the label closure for EVERY category, so all the labels drew
on top of each other ("12/2501/2602/26…", "Q4 '24Q1 '25…"; RKLB report). The fix gates
the label inside the closure on membership in the tick set; this guard pins that gate.

Comment-stripped, brace-bound, mutation-tested by hand (`.claude/rules/testing.md` §3).
"""
from __future__ import annotations

import pathlib
import re

import pytest

_MOLECULES = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios" / "Views" / "Molecules"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(re.sub(r"//.*$", "", line) for line in src.splitlines())


def _body_after(src: str, prefix: str) -> str:
    at = src.index(prefix)
    start = src.index("{", at)
    depth = 0
    for i in range(start, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[start: i + 1]
    raise AssertionError(f"unbalanced braces after {prefix!r}")


# (file, struct, tick list property, tick set property, label binding)
_CASES = [
    ("SmartMoneyFlowChart.swift", "struct SmartMoneyFlowChart", "xAxisLabels", "xAxisLabelSet", "stringValue"),
    ("CapitalAllocationMiniChart.swift", "struct CapitalAllocationMiniChart", "xTickPeriods", "xTickPeriodSet", "period"),
]


@pytest.mark.parametrize("filename,struct,ticks,tick_set,binding", _CASES)
def test_x_axis_label_is_gated_on_the_tick_set(filename, struct, ticks, tick_set, binding):
    path = _MOLECULES / filename
    assert path.exists(), f"guard is stale — {filename} moved"
    view = _body_after(_strip_comments(path.read_text(encoding="utf-8")), struct)

    axis = _body_after(view, ".chartXAxis {")
    assert f"AxisMarks(values: {ticks})" in axis, axis
    label = _body_after(axis, "AxisValueLabel {")
    gate = re.search(
        rf"if let {binding} = value\.as\(String\.self\),\s*{tick_set}\.contains\({binding}\)\s*\{{",
        label,
    )
    assert gate, f"{filename}: the x-axis label must draw only when it is in {tick_set}"

    set_decl = _body_after(view, f"private var {tick_set}: Set<String>")
    assert f"Set({ticks})" in set_decl, set_decl
