"""Signal of Confidence, round 2 — the iOS half of R48: the Yield view's caption must be
true for EVERY bar it sits under.

`_build_quarters` still builds a bar as that quarter x4 wherever four consecutive
cash-flow quarters are not on file (a recent listing's first bars, the three after a
missing quarter), and the wire does not mark which bars those are. The first pass's
caption promised "trailing 12 months" for every bar regardless — the KO-style swings it
said could not happen were still on screen beneath it. With no per-bar flag the caption
names both bases.

Source-scan guard (testing.md §3): comments stripped, brace-bound to the live card's
`body`, and mutation-tested in place below (and once by hand).
"""
from __future__ import annotations

import pathlib
import re
from typing import List

import pytest

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_SECTION = _IOS / "Views" / "Organisms" / "SignalOfConfidenceSectionCard.swift"
_MODEL = _IOS / "Models" / "SignalOfConfidenceModels.swift"

_OLD_CAPTION = (
    "Each bar: trailing 12 months of dividends or buybacks ÷ market cap at that quarter's end."
)
_HEDGE = "scaled up to a year, a lone quarter × 4, where four consecutive quarters aren't on file"
_HALF_HEDGE = "scaled up to a year, a lone half-year × 2, where two consecutive half-years aren't on file"


def _strip_comments(src: str) -> str:
    """Drop // line comments and /* */ blocks, leaving string literals intact."""
    out: List[str] = []
    i, n = 0, len(src)
    in_str = False
    while i < n:
        c = src[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _body(code: str, signature: str) -> str:
    """The brace-balanced body that follows the FIRST occurrence of ``signature``."""
    i = code.find(signature)
    assert i != -1, f"declaration not found: {signature!r}"
    j = code.index("{", i + len(signature) - (1 if signature.endswith("{") else 0))
    depth = 0
    for k in range(j, len(code)):
        if code[k] == "{":
            depth += 1
        elif code[k] == "}":
            depth -= 1
            if depth == 0:
                return code[j + 1:k]
    raise AssertionError(f"unbalanced braces after {signature!r}")


def _captions(model: str) -> List[str]:
    body = _body(_strip_comments(model), "var yieldBasisCaption: String")
    return re.findall(r'return "((?:[^"\\]|\\.)*)"', body)


def _assert_caption_names_both_bases(section: str, model: str) -> None:
    card = _body(_strip_comments(section), "struct SignalOfConfidenceSectionCard: View {")
    block = _body(_body(card, "var body: some View"),
                  "if selectedView == .yield && !signalData.dataPoints.isEmpty")
    assert re.findall(r"Text\(([^)]*)\)", block) == ["signalData.yieldBasisCaption"]
    assert "trailing 12 months" not in card, "a TTM claim beside the one caption"
    quarters, halves, mixed = _captions(model)
    for caption, end, hedge in (
        (quarters, "quarter's end", _HEDGE),
        (halves, "half-year's end", _HALF_HEDGE),
        (mixed, "report's end", "scaled up to a year where 12 months of reports aren't on file"),
    ):
        assert "trailing 12 months" in caption and f"market cap at that {end}" in caption
        assert hedge in caption, "promises a trailing year, but scaled-up bars are unmarked"
    assert "× 4" not in halves + mixed, "a six-month report is doubled, never x4"


def _sources():
    return _SECTION.read_text(encoding="utf-8"), _MODEL.read_text(encoding="utf-8")


def test_the_yield_caption_is_true_for_every_bar():
    _assert_caption_names_both_bases(*_sources())


def test_the_caption_is_picked_from_the_reports_length():
    """None six months, all six months, or both: counted over the bars that have cash figures."""
    body = " ".join(_body(_strip_comments(_sources()[1]), "var yieldBasisCaption: String").split())
    assert "dataPoints.filter { $0.cashFlowReported }" in body
    assert "measured.filter { $0.coversSixMonths }.count" in body
    assert body.index("if halfYears == 0") < body.index("if halfYears == measured.count")
    repo = _strip_comments((_IOS / "Core/Repositories/StockRepository.swift").read_text("utf-8"))
    dto = _body(repo, "struct SignalOfConfidenceDataPointDTO: nonisolated Codable")
    assert "let coversSixMonths: Bool?" in dto, "optional: older backends and stored reports lack it"
    assert 'case coversSixMonths = "covers_six_months"' in dto
    assert "coversSixMonths: coversSixMonths ?? false" in dto


@pytest.mark.parametrize("mutate", [
    lambda s, m: (s.replace("Text(signalData.yieldBasisCaption)", f'Text("{_OLD_CAPTION}")'), m),
    lambda s, m: (s, m.replace(f" ({_HEDGE})", "")),
    lambda s, m: (s, m.replace(f" ({_HALF_HEDGE})", f" ({_HEDGE})")),
    lambda s, m: (s, m.replace(f" ({_HEDGE})", "") + f"\n// {_HEDGE}\n"),
])
def test_the_caption_guard_rejects_each_mutation(mutate):
    mutated = mutate(*_sources())
    assert mutated != _sources(), "mutation anchor drifted"
    with pytest.raises(AssertionError):
        _assert_caption_names_both_bases(*mutated)
