"""Report display fixes of 2026-12-21 ("View Detailed Analysis": the PDF must match the app).

Three findings, one file:

* grounding redirect links — `app.utils.grounding_links.is_grounding_redirect`, the ONE test a
  reader uses to drop a Google Search grounding link (the PDF's citations, the news cards);
* XBRL member suffixes on segment names ("Wafer [member]") — `app.utils.segment_names`, cut at
  EMIT time only (`_build_revenue_engine`, `display_revenue_breakdown`) so the prior-year match
  on the RAW key still holds;
* critical-factor severity — normalised at the source (`_sanitize_stage_a_factors`) and mapped
  exactly as iOS maps it on read (`report_display_patches.apply_display_patches`).

Hermetic: no network, no Supabase; the iOS guard reads Swift source only (no compiler).
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from app.schemas.revenue_breakdown import RevenueBreakdownResponse, RevenueSourceSchema
from app.schemas.ticker_report import (
    CriticalFactorResponse,
    RevenueEngineResponse,
    RevenueSegmentResponse,
)
from app.services import report_display_patches as P
from app.services.agents import ticker_report_data_collector as C
from app.services import revenue_breakdown_service as RB
from app.utils.grounding_links import is_grounding_redirect
from app.utils.segment_names import display_segment_name, display_segment_names

_REPO = Path(__file__).resolve().parents[2]
_SWIFT_RESPONSE = _REPO / "frontend/ios/ios/Models/TickerReportResponse.swift"
_REDIRECT = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQExample"


# ── 1. Grounding redirect links ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("uri", [
    _REDIRECT,
    "http://vertexaisearch.cloud.google.com/grounding-api-redirect/x",
    "HTTPS://VertexAISearch.Cloud.Google.COM/grounding-api-redirect/x",   # case
    "https://eu.vertexaisearch.cloud.google.com/grounding-api-redirect/x",  # a true subdomain
    "https://user@vertexaisearch.cloud.google.com:443/grounding-api-redirect/x",  # userinfo + port
    "https://vertexaisearch.cloud.google.com./grounding-api-redirect/x",  # trailing root dot
    "vertexaisearch.cloud.google.com/grounding-api-redirect/x",  # stored with no scheme
    "vertexaisearch.cloud.google.com/grounding-api-redirect/x?u=https://a.com",  # no scheme, URL in query
    "  " + _REDIRECT + "\n",  # stray whitespace
])
def test_a_grounding_redirect_is_recognised_however_it_is_spelled(uri):
    assert is_grounding_redirect(uri) is True


@pytest.mark.parametrize("uri", [
    "https://www.reuters.com/markets/x",                         # a real publisher: KEPT
    "https://www.federalreserve.gov/newsevents/pressreleases.htm",
    "https://vertexaisearch.cloud.google.com.evil.example/x",    # look-alike: suffix host
    "https://evilvertexaisearch.cloud.google.com/x",             # look-alike: no dot boundary
    "https://cloud.google.com/vertex-ai/docs",                   # the parent domain is not it
    "https://example.com/?u=https://vertexaisearch.cloud.google.com/x",  # only in the query
    "http://[::1",                                               # urlparse ValueError
    "https://[vertexaisearch.cloud.google.com/x",                # urlparse ValueError
    "/relative/path",
    "",
    "   ",
    None,
    5,
    b"https://vertexaisearch.cloud.google.com/x",                # bytes are not a link here
    {"uri": _REDIRECT},
])
def test_anything_else_is_not_a_grounding_redirect(uri):
    assert is_grounding_redirect(uri) is False


def test_the_shared_helper_covers_every_link_the_news_cards_already_drop():
    """The news cards' `_is_grounding_redirect` IS the shared helper now (its own weaker copy
    is gone), so the two surfaces can never drift apart again; the cases below still hold."""
    from app.services.news_insight_service import _is_grounding_redirect as old

    assert old is is_grounding_redirect
    cases = [
        _REDIRECT, "https://eu.vertexaisearch.cloud.google.com/x", "HTTPS://VERTEXAISEARCH.CLOUD.GOOGLE.COM/x",
        "https://www.reuters.com/x", "https://vertexaisearch.cloud.google.com.evil.example/x",
        "https://evilvertexaisearch.cloud.google.com/x", "", "http://[::1",
    ]
    for uri in cases:
        if old(uri):
            assert is_grounding_redirect(uri), uri
        else:
            assert is_grounding_redirect(uri) is False, uri


# ── 2. Segment display names ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("raw, shown", [
    ("Wafer [member]", "Wafer"),                    # the owner's TSM PDF
    ("Other Products [member]", "Other Products"),
    ("Other [member]", "Other"),
    ("Wafer [Member]", "Wafer"),
    ("Wafer[MEMBER]", "Wafer"),
    ("Wafer [member] [member]", "Wafer"),
    ("  Wafer [member]  ", "Wafer"),
    ("WaferMember", "Wafer"),                       # XBRL CamelCase key
    ("IPhoneMember", "IPhone"),
    (" ProductsAndServicesMember ", "ProductsAndServices"),
    # Left exactly as given:
    ("iPhone", "iPhone"),
    ("  Spaced  Label ", "  Spaced  Label "),       # nothing cut → no other rewrite
    ("Member", "Member"),                           # empty stem → raw
    ("[member]", "[member]"),                       # empty after the cut → raw
    ("  [member] ", "  [member] "),
    ("Club Member", "Club Member"),                 # a spaced label, not an XBRL key
    ("Remember", "Remember"),                       # no capital M
    ("Members", "Members"),
    ("WaferMembers", "WaferMembers"),
    ("Wafer [member] Sales", "Wafer [member] Sales"),  # not TRAILING
    ("Fab-1Member", "Fab-1Member"),                 # punctuation: not a CamelCase key
    ("", ""),
])
def test_display_segment_name(raw, shown):
    assert display_segment_name(raw) == shown


@pytest.mark.parametrize("value", [None, 5, 2.5, ["Wafer [member]"], {"name": "Wafer [member]"}])
def test_a_non_string_name_comes_back_as_given(value):
    assert display_segment_name(value) is value


def test_names_are_cleaned_in_order_when_nothing_collides():
    assert display_segment_names(["Wafer [member]", "Other Products [member]", "Other"]) == [
        "Wafer", "Other Products", "Other",
    ]
    assert display_segment_names([]) == []
    assert display_segment_names((n for n in ["WaferMember"])) == ["Wafer"]  # any iterable


@pytest.mark.parametrize("raw, shown", [
    # A cleaned name never duplicates another row's name: it keeps its RAW name.
    (["Other [member]", "Other"], ["Other [member]", "Other"]),
    (["Other", "Other [member]"], ["Other", "Other [member]"]),
    (["Wafer [member]", "WaferMember"], ["Wafer [member]", "WaferMember"]),
    (["Wafer [member]", "wafer"], ["Wafer [member]", "wafer"]),          # case apart
    (["Wafer [member]", "Wafer  "], ["Wafer [member]", "Wafer  "]),      # spacing apart
    # Only the colliding rows keep their raw name; the others are still cleaned.
    (["Other [member]", "Other", "Wafer [member]"], ["Other [member]", "Other", "Wafer"]),
    # Names already duplicated in the input are not this rule's to fix.
    (["Wafer", "Wafer"], ["Wafer", "Wafer"]),
    # Non-strings keep their place and take no part.
    ([None, 5, "Wafer [member]"], [None, 5, "Wafer"]),
])
def test_display_segment_names_never_creates_a_duplicate(raw, shown):
    assert display_segment_names(raw) == shown


# ── 3. The collector cleans at EMIT, after the raw-key prior-year match ──────────────────


def _segment(name, cur, prev):
    return {"name": name, "current_revenue": cur, "previous_revenue": prev}


def test_the_revenue_engine_emits_clean_names_and_keeps_every_figure():
    engine = C._build_revenue_engine(
        [_segment("Wafer [member]", 84e9, 70e9), _segment("Other Products [member]", 16e9, 15e9)],
        fiscal_year="2025", total_revenue=100e9, reporting_currency="TWD",
    )
    assert [s["name"] for s in engine["segments"]] == ["Wafer", "Other Products"]
    assert [s["current_revenue"] for s in engine["segments"]] == [84000.0, 16000.0]
    assert [s["previous_revenue"] for s in engine["segments"]] == [70000.0, 15000.0]
    RevenueEngineResponse.model_validate(engine)


def test_the_revenue_engine_keeps_raw_names_where_cleaning_would_duplicate():
    engine = C._build_revenue_engine([
        _segment("Wafer [member]", 60e9, 50e9),
        _segment("Other [member]", 25e9, 20e9),
        _segment("Other", 15e9, 14e9),
    ])
    assert [s["name"] for s in engine["segments"]] == ["Wafer", "Other [member]", "Other"]
    RevenueEngineResponse.model_validate(engine)


def test_the_prior_year_still_matches_on_the_raw_key_end_to_end():
    """The breakdown hands the collector RAW keys; `_segment_rows` matches the prior year on
    them; only the emitted name is clean. Cleaning upstream would read every prior year as 0
    ("No prior-year figure") for a [member] filer."""
    raw = [
        {"symbol": "TSM", "fiscalYear": 2025, "date": "2025-12-31",
         "data": {"Wafer [member]": 84e9, "Other Products [member]": 16e9}},
        {"symbol": "TSM", "fiscalYear": 2024, "date": "2024-12-31",
         "data": {"Wafer [member]": 70e9, "Other Products [member]": 15e9}},
    ]
    sources = [("Wafer [member]", 84e9), ("Other Products [member]", 16e9)]
    inputs = C._engine_inputs_from_sources(sources, "2025", 100e9, None, raw, "TSM")
    engine = C._build_revenue_engine(
        inputs["segments"], fiscal_year=inputs["fiscal_year"], total_revenue=inputs["total_revenue"],
    )
    by_name = {s["name"]: s for s in engine["segments"]}
    assert set(by_name) == {"Wafer", "Other Products"}
    assert by_name["Wafer"]["previous_revenue"] == 70000.0
    assert by_name["Other Products"]["previous_revenue"] == 15000.0


def test_the_breakdown_service_itself_keeps_the_raw_key():
    """The shared response (cache, collector, chat, marketing) must keep the raw key: the
    collector's prior-year match reads it. Only `display_revenue_breakdown` cleans."""
    out = RB._extract_segments({"data": {"Wafer [member]": 84e9, "Other Products [member]": 16e9}})
    assert [s.name for s in out] == ["Wafer [member]", "Other Products [member]"]


# ── 4. The Financials tab's display copy ──────────────────────────────────────────────────


def _breakdown(names_values):
    return RevenueBreakdownResponse(
        symbol="TSM", fiscal_year="2025",
        revenue_sources=[RevenueSourceSchema(name=n, value=v) for n, v in names_values],
        cost_of_sales=40e9, operating_expense=10e9, tax=5e9, net_income=45e9,
        reported_revenue=100e9, degraded=[],
    )


def test_display_revenue_breakdown_cleans_a_copy_and_never_the_cached_object():
    resp = _breakdown([("Wafer [member]", 84e9), ("Other Products [member]", 16e9)])
    before = copy.deepcopy(resp.model_dump())
    out = RB.display_revenue_breakdown(resp)
    assert [s.name for s in out.revenue_sources] == ["Wafer", "Other Products"]
    assert [s.value for s in out.revenue_sources] == [84e9, 16e9]
    assert resp.model_dump() == before  # a Tier-1 hit is a shared object: untouched
    assert out is not resp
    rest = {k: v for k, v in out.model_dump().items() if k != "revenue_sources"}
    assert rest == {k: v for k, v in before.items() if k != "revenue_sources"}
    RevenueBreakdownResponse.model_validate(out.model_dump())


def test_display_revenue_breakdown_returns_the_same_object_when_nothing_changes():
    resp = _breakdown([("iPhone", 200e9), ("Services", 100e9), ("Other", 50e9)])
    assert RB.display_revenue_breakdown(resp) is resp


def test_display_revenue_breakdown_keeps_raw_names_where_cleaning_would_duplicate():
    resp = _breakdown([("Wafer [member]", 60e9), ("Other [member]", 25e9), ("Other", 15e9)])
    out = RB.display_revenue_breakdown(resp)
    assert [s.name for s in out.revenue_sources] == ["Wafer", "Other [member]", "Other"]
    # The untouched rows are the same objects; the renamed one is a copy.
    assert out.revenue_sources[1] is resp.revenue_sources[1]
    assert resp.revenue_sources[0].name == "Wafer [member]"


# ── 5. Critical-factor severity at the source ─────────────────────────────────────────────


@pytest.mark.parametrize("raw, stored", [
    ("high", "high"), ("High", "high"), (" LOW ", "low"), ("MEDIUM", "medium"),
    ("critical", "medium"), ("severe", "medium"), ("", "medium"), ("   ", "medium"),
    (None, "medium"), (5, "medium"), (["high"], "medium"), (True, "medium"),
])
def test_stage_a_factor_severity_is_one_of_the_three_levels(raw, stored):
    factors = C._sanitize_stage_a_factors([{"title": "Debt", "severity": raw, "description": "d"}])
    assert factors[0]["severity"] == stored
    CriticalFactorResponse(**factors[0])


def test_stage_a_severity_matches_the_synthesis_cleaner():
    """The same rule as `_clean_critical_factors` (the synthesis path), so a factor's severity
    does not depend on which of the two paths stored it."""
    from app.services.agents.narrative_prompts import _clean_critical_factors

    for raw in ["High", " low", "MEDIUM ", "critical", "", None, 5, "Ｈigh"]:
        a = C._sanitize_stage_a_factors([{"title": "T", "severity": raw, "description": "d"}])
        b = _clean_critical_factors([{"title": "T", "severity": raw, "description": "d"}])
        assert a[0]["severity"] == b[0]["severity"], raw


# ── 6. Read-time patches for STORED reports ──────────────────────────────────────────────


@pytest.mark.parametrize("stored, ios", [
    ("high", "high"), ("High", "high"), ("HIGH", "high"),
    ("medium", "medium"), ("Medium", "medium"),
    ("low", "low"), ("critical", "low"), ("severe", "low"), ("", "low"),
    (" high", "low"), ("high ", "low"),   # Swift `lowercased()` does not trim
    ("İgh", "low"),
])
def test_ios_factor_severity_is_the_swift_mapping(stored, ios):
    assert P.ios_factor_severity(stored) == ios


def _stored_report():
    return {
        "symbol": "TSM",
        "revenue_engine": {
            "segments": [
                {"name": "Wafer [member]", "current_revenue": 84000.0,
                 "previous_revenue": 70000.0, "total_revenue": 100000.0},
                {"name": "Other Products [member]", "current_revenue": 16000.0,
                 "previous_revenue": 15000.0, "total_revenue": 100000.0},
                "junk row",
                {"current_revenue": 1.0},          # no name at all
                None,
            ],
            "total_revenue": 100000.0,
            "analysis_note": "Wafer [member] leads.",   # prose is never rewritten
        },
        "critical_factors": [
            {"title": "A", "description": "d", "severity": "High", "watch": None},
            {"title": "B", "description": "d", "severity": "critical", "watch": None},
            {"title": "C", "description": "d", "severity": " high", "watch": None},
            {"title": "D", "description": "d", "severity": "medium", "watch": None},
            {"title": "E", "description": "d", "severity": 5, "watch": None},
            {"title": "F", "description": "d"},     # no severity key
            "not a factor",
            None,
        ],
        "core_thesis": {"bull_case": ["x"], "bear_case": ["y"]},
    }


def test_apply_display_patches_on_a_stored_report():
    report = _stored_report()
    snapshot = copy.deepcopy(report)
    out = P.apply_display_patches(report)

    assert report == snapshot, "the stored report must never be mutated"
    assert out is not report
    segs = out["revenue_engine"]["segments"]
    assert [s.get("name") if isinstance(s, dict) else s for s in segs] == [
        "Wafer", "Other Products", "junk row", None, None,
    ]
    assert segs[2] == "junk row" and segs[4] is None and segs[3] is report["revenue_engine"]["segments"][3]
    assert out["revenue_engine"]["analysis_note"] == "Wafer [member] leads."
    assert out["revenue_engine"]["total_revenue"] == 100000.0
    for seg in segs[:2]:
        RevenueSegmentResponse.model_validate(seg)

    sevs = [f.get("severity") if isinstance(f, dict) else f for f in out["critical_factors"]]
    assert sevs == ["high", "low", "low", "medium", 5, None, "not a factor", None]
    assert "severity" not in out["critical_factors"][5]
    for f in out["critical_factors"][:4]:
        CriticalFactorResponse(**f)
    # Untouched branches are shared, not copied.
    assert out["core_thesis"] is report["core_thesis"]


def test_apply_display_patches_copies_only_what_it_changes():
    report = {
        "revenue_engine": {"segments": [{"name": "iPhone", "current_revenue": 1.0}]},
        "critical_factors": [{"title": "T", "description": "d", "severity": "high"}],
    }
    snapshot = copy.deepcopy(report)
    out = P.apply_display_patches(report)
    # Nothing to patch: the input ITSELF (a paid plan's read path serves the stored object, as
    # `gate_report_congress` does — tests/test_report_congress_gate.py pins `resp is stored`).
    assert out == report and out is report
    assert out["revenue_engine"] is report["revenue_engine"]
    assert out["critical_factors"] is report["critical_factors"]
    assert report == snapshot


def test_apply_display_patches_keeps_raw_names_where_cleaning_would_duplicate():
    report = {"revenue_engine": {"segments": [
        {"name": "Other [member]", "current_revenue": 2.0},
        {"name": "Other", "current_revenue": 1.0},
        {"name": "Wafer [member]", "current_revenue": 3.0},
    ]}}
    out = P.apply_display_patches(report)
    assert [s["name"] for s in out["revenue_engine"]["segments"]] == ["Other [member]", "Other", "Wafer"]


@pytest.mark.parametrize("report", [None, 5, "report", ["x"], b"x"])
def test_a_non_dict_report_is_returned_as_given(report):
    assert P.apply_display_patches(report) is report


@pytest.mark.parametrize("engine, factors", [
    (None, None), ("x", "x"), ({"segments": "x"}, {"a": 1}), ({"segments": None}, 5),
    ({}, []), ({"segments": []}, []),
])
def test_malformed_sections_are_left_exactly_as_stored(engine, factors):
    report = {"revenue_engine": engine, "critical_factors": factors}
    snapshot = copy.deepcopy(report)
    out = P.apply_display_patches(report)
    assert out == snapshot and report == snapshot
    assert out["revenue_engine"] is engine and out["critical_factors"] is factors


def test_a_report_without_the_sections_passes_through():
    report = {"symbol": "AAPL"}
    out = P.apply_display_patches(report)
    assert out == {"symbol": "AAPL"} and out is report


# ── 7. iOS parity guard: the Python port follows the Swift mapping ─────────────────────────


def _strip_swift_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        m = re.search(r"\s//", line)
        if m and line[: m.start()].count('"') % 2 == 0:
            line = line[: m.start()]
        out.append(line)
    return "\n".join(out)


def _braced(src: str, anchor: str) -> str:
    m = re.search(anchor, src)
    assert m, f"`{anchor}` not found"
    open_at = src.index("{", m.start())
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_at: i + 1]
    raise AssertionError(f"unbalanced braces after `{anchor}`")


def _swift_factor_mapping(src: str):
    block = _braced(_strip_swift_comments(src), r"let\s+factors\s*=\s*criticalFactors\.map\s*\{")
    switch = re.search(r"switch\s+f\.severity(\.[A-Za-z]+\(\))?\s*\{", block)
    assert switch, "the factor severity switch is gone"
    body = _braced(block, r"switch\s+f\.severity")
    named = dict(re.findall(r'case\s+"([^"]+)"\s*:\s*return\s+\.(\w+)', body))
    default = re.search(r"default\s*:\s*return\s+\.(\w+)", body)
    return switch.group(1), named, default.group(1) if default else None


def test_the_python_severity_port_matches_the_swift_switch():
    assert _SWIFT_RESPONSE.exists(), f"{_SWIFT_RESPONSE} is missing — the guard would be vacuous"
    transform, named, default = _swift_factor_mapping(_SWIFT_RESPONSE.read_text())
    # Lower-cased and NOT trimmed — the port uses `str.lower()` with no strip.
    assert transform == ".lowercased()"
    assert named == {k: k for k in P._IOS_NAMED_SEVERITIES}
    assert default == P._IOS_DEFAULT_SEVERITY


def test_the_swift_guard_is_not_vacuous():
    """The parser must SEE a drifted mapping: a trimmed or re-mapped Swift switch fails."""
    src = _SWIFT_RESPONSE.read_text()
    drifted = src.replace(
        "switch f.severity.lowercased() {",
        "switch f.severity.trimmingCharacters(in: .whitespaces).lowercased() {", 1,
    )
    assert drifted != src
    with pytest.raises(AssertionError):
        _assert_mapping(drifted)
    remapped = src.replace('case "medium": return .medium', 'case "medium": return .low', 1)
    assert remapped != src
    with pytest.raises(AssertionError):
        _assert_mapping(remapped)
    commented = src.replace('case "high": return .high', '// case "high": return .high', 1)
    with pytest.raises(AssertionError):
        _assert_mapping(commented)


def _assert_mapping(src: str) -> None:
    transform, named, default = _swift_factor_mapping(src)
    assert transform == ".lowercased()"
    assert named == {k: k for k in P._IOS_NAMED_SEVERITIES}
    assert default == P._IOS_DEFAULT_SEVERITY


@pytest.mark.asyncio
async def test_the_financials_route_serves_clean_names_and_keeps_the_cached_object_raw(monkeypatch):
    """GET /stocks/{t}/revenue-breakdown (the Financials tab) names segments as the report does,
    from a COPY: the object the service returns (a Tier-1 hit is shared) keeps its raw keys."""
    from app.api.v1.endpoints import stocks as S

    cached = _breakdown([("Wafer [member]", 84e9), ("Other Products [member]", 16e9)])

    class _Svc:
        async def get_revenue_breakdown(self, ticker, allow_stale=False):
            return cached

    monkeypatch.setattr(S, "get_revenue_breakdown_service", lambda: _Svc())
    monkeypatch.setattr(S, "_detail_allow_stale", lambda: False)
    out = await S.get_revenue_breakdown("TSM", None, None)
    assert [s.name for s in out.revenue_sources] == ["Wafer", "Other Products"]
    assert [s.name for s in cached.revenue_sources] == ["Wafer [member]", "Other Products [member]"]


def test_the_financials_route_wraps_the_service_answer():
    """Source pin: the route returns display_revenue_breakdown(<the service's answer>)."""
    import ast
    import inspect
    from app.api.v1.endpoints import stocks as S

    fn = ast.parse(inspect.getsource(S.get_revenue_breakdown).lstrip())
    returns = [n for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value is not None]
    wrapped = [r for r in returns if isinstance(r.value, ast.Call)
               and getattr(r.value.func, "id", None) == "display_revenue_breakdown"]
    assert wrapped, "the revenue-breakdown route no longer cleans segment names for the reader"
