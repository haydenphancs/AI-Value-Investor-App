"""The app's Macro card never draws an unmeasured threat level as a confident LOW (2026-12-21).

`overall_threat_level` is a required string with no "unknown" value. A report built while the
economic indicators could not be read carries "low", no risk factor, and the collector's
"Macro data unavailable — …" headline. The PDF and the chat leave the level out on that shape
(`app.utils.macro_threat.macro_level_unmeasured`). The app drew `ReportThreatLevelBar` with LOW
highlighted in green, and never showed the headline that was meant to disclose it.

The fix lives on iOS: `ReportMacroData.levelMeasured` applies the backend's rule, and
`ReportMacroGeopoliticalSection` draws a muted "THREAT LEVEL · Not measured" row in place of
the bar. There is no XCTest target, so these source scans pin it. Each strips comments and is
brace-bounded to the declaration it means (testing.md); each was mutation-checked by hand.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.utils.macro_threat import MACRO_UNAVAILABLE_PREFIX, macro_level_unmeasured

_REPO = Path(__file__).resolve().parents[2]
_MODELS = _REPO / "frontend/ios/ios/Models/TickerReportModels.swift"
_SECTION = _REPO / "frontend/ios/ios/Views/Organisms/ReportMacroGeopoliticalSection.swift"

_STRING = r'"(?:[^"\\]|\\.)*"'


def _src(path: Path) -> str:
    if not path.exists():
        pytest.skip(f"{path} not present")
    return path.read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    """Drop `//` comments (whole-line and trailing) outside string literals, and `/* */` blocks."""
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        kept, i, in_str = [], 0, False
        while i < len(line):
            ch = line[i]
            if in_str:
                kept.append(ch)
                if ch == "\\" and i + 1 < len(line):
                    kept.append(line[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
                kept.append(ch)
            elif line.startswith("//", i):
                break
            else:
                kept.append(ch)
            i += 1
        out.append("".join(kept))
    return "\n".join(out)


def _decl_body(src: str, header: str) -> str:
    start = src.index(header)
    depth, i = 0, src.index("{", start)
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _macro_data(src: str | None = None) -> str:
    code = _strip_comments(src if src is not None else _src(_MODELS))
    return _decl_body(code, "struct ReportMacroData {")


def _section(src: str | None = None) -> str:
    code = _strip_comments(src if src is not None else _src(_SECTION))
    return _decl_body(code, "struct ReportMacroGeopoliticalSection: View {")


# --- (a) the Swift prefix is the backend's prefix -----------------------------------------------

_PREFIX_DECL = re.compile(r"static\s+let\s+unavailableHeadlinePrefix\s*(?::\s*String\s*)?=\s*(" + _STRING + ")")


def _swift_prefix(body: str) -> str | None:
    m = _PREFIX_DECL.search(body)
    return m.group(1)[1:-1] if m else None


def _prefix_problem(body: str) -> str | None:
    literal = _swift_prefix(body)
    if literal is None:
        return "ReportMacroData lost `static let unavailableHeadlinePrefix = \"…\"`"
    if literal != MACRO_UNAVAILABLE_PREFIX:
        return (f"the Swift prefix {literal!r} drifted from the backend's "
                f"MACRO_UNAVAILABLE_PREFIX {MACRO_UNAVAILABLE_PREFIX!r}: an unmeasured level "
                "would be drawn as a measured LOW again")
    return None


def test_the_swift_prefix_equals_the_backend_prefix():
    assert _prefix_problem(_macro_data()) is None, _prefix_problem(_macro_data())


def test_the_backend_rule_the_swift_mirrors_still_reads_this_way():
    """The Swift copies `macro_level_unmeasured`; pin the backend half so a change there
    shows up here as well (outlier inputs, not just the happy path)."""
    headline = f"{MACRO_UNAVAILABLE_PREFIX} — economic indicators could not be read."
    assert macro_level_unmeasured({"risk_factors": [], "headline": headline}) is True
    assert macro_level_unmeasured({"headline": headline}) is True                 # key missing
    assert macro_level_unmeasured({"risk_factors": None, "headline": headline}) is True
    # A factor present → measured, whatever the headline says.
    assert macro_level_unmeasured({"risk_factors": [{"title": "x"}], "headline": headline}) is False
    # Any other headline → measured (a genuinely calm tape stays "low").
    assert macro_level_unmeasured({"risk_factors": [], "headline": "Benign macro backdrop"}) is False
    assert macro_level_unmeasured({"risk_factors": [], "headline": ""}) is False
    assert macro_level_unmeasured({"risk_factors": [], "headline": None}) is False
    assert macro_level_unmeasured({"risk_factors": [], "headline": 7}) is False
    # Prefix must OPEN the headline, as Swift's hasPrefix requires.
    assert macro_level_unmeasured({"risk_factors": [], "headline": f" {headline}"}) is False
    assert macro_level_unmeasured(None) is False
    assert macro_level_unmeasured([]) is False


# --- (b) levelMeasured = NOT (no risk factor AND the prefix) ------------------------------------

_FACTORS = r"riskFactors\.isEmpty"
_PREFIX = r"headline\.hasPrefix\(\s*(?:Self|ReportMacroData)\.unavailableHeadlinePrefix\s*\)"
_UNMEASURED = re.compile(
    r"!\s*\(\s*(?:" + _FACTORS + r"\s*&&\s*" + _PREFIX + r"|" + _PREFIX + r"\s*&&\s*" + _FACTORS + r")\s*\)"
)


def _level_measured_problem(body: str) -> str | None:
    if not re.search(r"var\s+levelMeasured\s*:\s*Bool\s*\{", body):
        return "ReportMacroData lost its computed `var levelMeasured: Bool`"
    getter = _decl_body(body, "var levelMeasured")
    flat = re.sub(r"\s+", " ", getter)
    if not _UNMEASURED.search(flat):
        return ("levelMeasured must be exactly !(riskFactors.isEmpty && "
                "headline.hasPrefix(Self.unavailableHeadlinePrefix)) — the backend's "
                f"macro_level_unmeasured rule, negated; got: {flat}")
    if "||" in flat:
        return f"levelMeasured must AND the two conditions, never OR them: {flat}"
    return None


def test_level_measured_requires_no_factor_and_the_prefix():
    body = _macro_data()
    assert _level_measured_problem(body) is None, _level_measured_problem(body)


# --- (c) the section branches on levelMeasured before drawing the bar ---------------------------

def _branch_problem(section: str) -> str | None:
    if "private var threatLevelSection" not in section:
        return "ReportMacroGeopoliticalSection lost `threatLevelSection` — this guard drifted"
    threat = _decl_body(section, "private var threatLevelSection")
    branch = re.search(r"if\s+data\.levelMeasured\s*\{", threat)
    bar = threat.find("ReportThreatLevelBar(")
    if branch is None:
        return "threatLevelSection no longer branches on `if data.levelMeasured {`"
    if bar == -1:
        return "threatLevelSection no longer draws ReportThreatLevelBar for a measured level"
    if bar < branch.end():
        return "ReportThreatLevelBar is drawn before (outside) the levelMeasured branch"
    then_arm = _decl_body(threat[branch.start():], "if")
    if "ReportThreatLevelBar(" not in then_arm:
        return "ReportThreatLevelBar is not inside the `if data.levelMeasured` arm"
    rest = threat[branch.start() + len(then_arm):]
    if not re.match(r"\s*else\s*\{", rest):
        return "the levelMeasured branch lost its `else` arm (the unmeasured row)"
    else_arm = _decl_body(rest, "else")
    if "ReportThreatLevelBar(" in else_arm:
        return "the unmeasured arm still draws ReportThreatLevelBar"
    if "unmeasuredLevelRow" not in else_arm:
        return "the unmeasured arm no longer draws `unmeasuredLevelRow`"
    # Exactly one bar in the whole view: no second, unconditional copy elsewhere.
    if section.count("ReportThreatLevelBar(") != 1:
        return "ReportThreatLevelBar is drawn more than once in the section"
    return None


def _row_problem(section: str) -> str | None:
    if "private var unmeasuredLevelRow" not in section:
        return "ReportMacroGeopoliticalSection lost `unmeasuredLevelRow`"
    row = _decl_body(section, "private var unmeasuredLevelRow")
    if '"THREAT LEVEL"' not in row or "Not measured" not in row:
        return "the unmeasured row must read 'THREAT LEVEL · Not measured'"
    if "ThreatLevel." in row or "overallThreatLevel" in row:
        return "the unmeasured row must not draw or colour by the unmeasured level"
    # EVERY ink in the row is the muted text token: one green `.foregroundColor(AppColors.gain)`
    # on either Text would hint LOW again, even with textMuted left on the other.
    inks = re.findall(r"\.foreground(?:Color|Style)\(([^)]*)\)", row)
    if {ink.strip() for ink in inks} != {"AppColors.textMuted"}:
        return f"every ink in the unmeasured row must be AppColors.textMuted; got: {inks}"
    if len(inks) < row.count("Text("):
        return "every Text in the unmeasured row must carry its own AppColors.textMuted ink"
    if re.search(r"\.(?:tint|background|overlay|border)\(", row):
        return "the unmeasured row must carry no tint, background, overlay or border of its own"
    return None


def _edge_problem(section: str) -> str | None:
    if "private var threatLevelEdge" not in section:
        return "ReportMacroGeopoliticalSection lost `threatLevelEdge`"
    edge = re.sub(r"\s+", " ", _decl_body(section, "private var threatLevelEdge"))
    # The unmeasured arm is exactly the neutral adaptive border: any hue token there (gain,
    # bullish, caution, …) would colour the card as a level nobody measured.
    if not re.search(r"data\.levelMeasured \? data\.overallThreatLevel\.color\.opacity\([\d.]+\) : AppColors\.border\b(?!\.)", edge):
        return (f"the card edge must take the level's hue only when the level was measured, "
                f"and AppColors.border otherwise: {edge}")
    return None


def test_the_section_branches_on_level_measured_before_drawing_the_bar():
    section = _section()
    assert _branch_problem(section) is None, _branch_problem(section)


def test_the_unmeasured_row_is_muted_and_says_not_measured():
    section = _section()
    assert _row_problem(section) is None, _row_problem(section)
    assert _edge_problem(section) is None, _edge_problem(section)


# --- mutation checks: each guard fails on the regression it exists for -------------------------

def test_the_prefix_guard_fires_on_a_drifted_literal():
    body = _macro_data()
    literal = _swift_prefix(body)
    assert literal == MACRO_UNAVAILABLE_PREFIX
    assert _prefix_problem(body.replace(f'"{literal}"', '"Macro data not available"')) is not None
    assert _prefix_problem(body.replace("unavailableHeadlinePrefix =", "otherPrefix =")) is not None


def test_the_prefix_guard_ignores_a_literal_in_a_comment():
    src = _src(_MODELS)
    commented = src.replace(
        "static let unavailableHeadlinePrefix",
        '// static let unavailableHeadlinePrefix = "Macro data unavailable"\n    static let otherPrefix',
    )
    assert _prefix_problem(_macro_data(commented)) is not None


@pytest.mark.parametrize("mutant", [
    ("riskFactors.isEmpty && headline", "riskFactors.isEmpty || headline"),          # OR
    ("!(riskFactors.isEmpty && ", "("),                                                # prefix only, not negated
    ("riskFactors.isEmpty && ", ""),                                                   # prefix alone
    ("&& headline.hasPrefix(Self.unavailableHeadlinePrefix)", ""),                    # factors alone
    ("!(riskFactors", "(riskFactors"),                                                 # not negated
    ("riskFactors.isEmpty", "!riskFactors.isEmpty"),                                   # inverted factors
])
def test_the_level_measured_guard_fires_on_each_mutant(mutant):
    old, new = mutant
    src = _src(_MODELS)
    assert old in src, f"mutation anchor {old!r} drifted"
    assert _level_measured_problem(_macro_data(src.replace(old, new, 1))) is not None


@pytest.mark.parametrize("mutant", [
    # Back to the unconditional bar (the shipped bug).
    ("if data.levelMeasured {", "if true {"),
    # Bar drawn in BOTH arms.
    ("unmeasuredLevelRow\n            }", "ReportThreatLevelBar(level: data.overallThreatLevel)\n            }"),
    # Branch removed: the bar alone.
    ("""            if data.levelMeasured {
                ReportThreatLevelBar(level: data.overallThreatLevel)
            } else {
                unmeasuredLevelRow
            }""", "            ReportThreatLevelBar(level: data.overallThreatLevel)"),
])
def test_the_branch_guard_fires_on_each_mutant(mutant):
    old, new = mutant
    src = _src(_SECTION)
    assert old in src, f"mutation anchor {old!r} drifted"
    assert _branch_problem(_section(src.replace(old, new, 1))) is not None


def test_the_branch_guard_ignores_a_branch_in_a_comment():
    src = _src(_SECTION)
    old = "            if data.levelMeasured {"
    assert old in src
    mutant = src.replace(old, "            // if data.levelMeasured {\n            if true {", 1)
    assert _branch_problem(_section(mutant)) is not None


_ROW_NOT_MEASURED_INK = """            Text("· Not measured")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)"""
_ROW_LABEL_INK = """            Text("THREAT LEVEL")
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textMuted)"""


@pytest.mark.parametrize("mutant", [
    ('Text("· Not measured")', 'Text("· LOW")'),
    (".foregroundColor(AppColors.textMuted)\n        }", ".foregroundColor(data.overallThreatLevel.color)\n        }"),
    # A green hint on the "Not measured" Text, with textMuted left on the label (review 2026-12-21).
    (_ROW_NOT_MEASURED_INK, _ROW_NOT_MEASURED_INK.replace("AppColors.textMuted", "AppColors.gain")),
    # … or on the label, with textMuted left on the other Text.
    (_ROW_LABEL_INK, _ROW_LABEL_INK.replace("AppColors.textMuted", "AppColors.bullish")),
    # Same hue through foregroundStyle, and through an extra tint on the row.
    (_ROW_NOT_MEASURED_INK, _ROW_NOT_MEASURED_INK.replace(
        ".foregroundColor(AppColors.textMuted)", ".foregroundStyle(AppColors.gain)")),
    (_ROW_NOT_MEASURED_INK, _ROW_NOT_MEASURED_INK + "\n                .background(AppColors.gainFill)"),
    # No ink at all (falls back to the default primary text colour).
    (_ROW_NOT_MEASURED_INK, _ROW_NOT_MEASURED_INK.replace(
        "\n                .foregroundColor(AppColors.textMuted)", "")),
])
def test_the_row_guard_fires_on_each_mutant(mutant):
    old, new = mutant
    src = _src(_SECTION)
    assert old in src, f"mutation anchor {old!r} drifted"
    assert _row_problem(_section(src.replace(old, new, 1))) is not None


_EDGE = "data.levelMeasured ? data.overallThreatLevel.color.opacity(0.2) : AppColors.border"


@pytest.mark.parametrize("replacement", [
    "data.overallThreatLevel.color.opacity(0.2)",                                     # ignores the flag
    "data.levelMeasured ? data.overallThreatLevel.color.opacity(0.2) : AppColors.gain",  # green edge
    "data.levelMeasured ? data.overallThreatLevel.color.opacity(0.2) : AppColors.bullish",
    "data.levelMeasured ? data.overallThreatLevel.color.opacity(0.2) : AppColors.borderAccent",
    "data.levelMeasured ? data.overallThreatLevel.color.opacity(0.2) : AppColors.border.opacity(0.1)",
    "data.levelMeasured ? AppColors.border : data.overallThreatLevel.color.opacity(0.2)",  # inverted
])
def test_the_edge_guard_fires_when_the_edge_ignores_level_measured(replacement):
    src = _src(_SECTION)
    assert _EDGE in src, "mutation anchor drifted"
    mutant = src.replace(_EDGE, replacement, 1)
    assert _edge_problem(_section(mutant)) is not None


# --- the PDF prints the app's "Not measured" label in its section bar ---------------------------
#
# The app draws "THREAT LEVEL · Not measured" (above); the PDF's section-08 bar printed nothing
# at all for that state. build_context now carries `level_unmeasured` and the bar prints
# "Threat: not measured". It also reads the level from the hardened `macro_block`, so a
# malformed stored `macro_data` degrades to no hint instead of failing the whole PDF.

from app.services.pdf_report_service import build_context, render_html  # noqa: E402

_UNAVAILABLE = f"{MACRO_UNAVAILABLE_PREFIX} — economic indicators could not be read."
# The bar's number is counted (it is "07" when the report carries no Hidden Market Signals).
_MACRO_BAR = re.compile(r'<div class="section-bar"><span class="n">\d\d</span>Macro-Economic[^\n]*?</div>')


def _macro_bar(html: str) -> str:
    m = _MACRO_BAR.search(html)
    assert m is not None, "the PDF lost its section-08 Macro bar"
    return m.group(0)


def _unmeasured(**extra) -> dict:
    return {"overall_threat_level": "low", "risk_factors": [], "headline": _UNAVAILABLE,
            "intelligence_brief": "The macro backdrop is unknown rather than benign.", **extra}


@pytest.mark.parametrize("macro", [
    _unmeasured(),
    _unmeasured(risk_factors=None),
    {k: v for k, v in _unmeasured().items() if k != "risk_factors"},   # key missing
    _unmeasured(overall_threat_level="critical"),                        # level ignored when unmeasured
    _unmeasured(overall_threat_level=None),
    _unmeasured(overall_threat_level=7),
])
def test_the_pdf_bar_says_not_measured_for_an_unmeasured_level(macro):
    before = {**macro}
    ctx = build_context({"macro_data": macro})
    assert ctx["macro"]["overall_threat_level"] == ""
    assert ctx["macro"]["level_unmeasured"] is True
    bar = _macro_bar(render_html(ctx))
    assert '<span class="hint">Threat: not measured</span>' in bar
    assert "Threat: low" not in bar and "critical" not in bar
    assert macro == before                                  # build_context never mutates the report


@pytest.mark.parametrize("macro, hint", [
    (_unmeasured(headline="Benign macro backdrop"), "Threat: low"),          # measured and calm
    (_unmeasured(risk_factors=[{"title": "CPI", "severity": "low", "category": "inflation",
                                "trend": "stable", "description": "d"}]), "Threat: low"),
    (_unmeasured(headline="Benign", overall_threat_level="elevated"), "Threat: elevated"),
    (_unmeasured(headline=f" {_UNAVAILABLE}"), "Threat: low"),             # prefix must OPEN it
])
def test_a_measured_level_keeps_its_hint_and_never_says_not_measured(macro, hint):
    ctx = build_context({"macro_data": macro})
    assert ctx["macro"]["level_unmeasured"] is False
    bar = _macro_bar(render_html(ctx))
    assert f'<span class="hint">{hint}</span>' in bar
    assert "not measured" not in bar


@pytest.mark.parametrize("bad", [
    ["x"], "oops", 5, 0, None, True, float("nan"), {},
    {"overall_threat_level": 5}, {"overall_threat_level": None}, {"overall_threat_level": ["low"]},
    {"overall_threat_level": {"v": "low"}}, {"overall_threat_level": ""},
    {"headline": 5, "risk_factors": []}, {"headline": None, "risk_factors": "x"},
])
def test_a_malformed_macro_block_never_costs_the_pdf_and_prints_no_level(bad):
    """Pydantic requires a dict, so only a malformed STORED report reaches this. The level line
    read the raw value (`(data.get("macro_data") or {}).get(...)`), so a list or a string
    raised AttributeError and failed the whole PDF."""
    ctx = build_context({"macro_data": bad})
    assert ctx["macro"]["overall_threat_level"] == ""
    assert ctx["macro"]["level_unmeasured"] is False
    bar = _macro_bar(render_html(ctx))
    assert "Threat:" not in bar                             # neither a level nor "not measured"


def test_a_report_without_macro_data_prints_no_hint():
    bar = _macro_bar(render_html(build_context({})))
    assert "Threat:" not in bar


def test_the_template_hint_mutant_is_caught():
    """Mutation check of the template branch: drop the `elif` and the unmeasured bar goes blank."""
    from app.services import pdf_report_service as pdf

    tpl_path = Path(pdf.__file__).resolve().parents[1] / "templates/pdf/report.html"
    src = tpl_path.read_text(encoding="utf-8")
    branch = '{% elif macro.level_unmeasured %}<span class="hint">Threat: not measured</span>'
    assert branch in src, "template anchor drifted"
    mutant = pdf._env().from_string(src.replace(branch, "", 1))
    bar = _macro_bar(mutant.render(**build_context({"macro_data": _unmeasured()})))
    assert "Threat: not measured" not in bar                 # the guard above would fail


def _weasyprint_available() -> bool:
    try:
        import fitz  # noqa: F401
        from app.utils.weasyprint_loader import load_weasyprint
        load_weasyprint()  # never a bare import: it flips Pillow's truncated-image flag
        return True
    except Exception:  # noqa: BLE001 — a missing native lib only skips the rendered check
        return False


@pytest.mark.skipif(not _weasyprint_available(), reason="WeasyPrint / PyMuPDF not available")
def test_the_rendered_pdf_prints_not_measured_and_no_low():
    import fitz

    from app.services.pdf_report_service import render_pdf_bytes

    pdf_bytes = render_pdf_bytes(render_html(build_context({"macro_data": _unmeasured()})))
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        text = " ".join(page.get_text() for page in doc)
    # The section bar is `text-transform: uppercase`, so the drawn hint is upper case.
    flat = re.sub(r"\s+", " ", text).upper()
    assert "THREAT: NOT MEASURED" in flat
    assert "THREAT: LOW" not in flat
