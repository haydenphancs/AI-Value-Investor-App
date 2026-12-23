"""
PDF detailed-analysis report service.

Renders a finished report's frozen ``ticker_report_data`` JSONB into a
professional multi-page PDF and stores it in Supabase Storage. No new LLM/FMP
calls — it is a pure render of data that already exists, so it is cheap and
deterministic.

Pipeline:  build_context()  ->  render_html() (Jinja2)  ->  render_pdf_bytes()
           (WeasyPrint, lazy import)  ->  upload to the private ``research-pdfs``
           bucket.

WeasyPrint is imported lazily INSIDE ``render_pdf_bytes`` so a missing native lib
(cairo/pango) degrades to a caught failure (``pdf_status='failed'``) instead of
crashing app boot. Every render (build + HTML + PDF) runs in ONE bounded two-thread pool
(`_render_executor`), the sync Storage upload in ``asyncio.to_thread``, so the shared event
loop never stalls. A stored file's key carries `PDF_RENDER_VERSION` (`stored_pdf_path`).
"""

from __future__ import annotations

from app.config import settings
import asyncio
import contextvars
import functools
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services import pdf_charts
from app.services import pdf_signals_format as signals_fmt
from app.services.report_display_patches import apply_display_patches, ios_factor_severity
from app.utils.currency import currency_code, money_prefix
from app.utils.display_score import display_score
from app.utils.grounding_links import is_grounding_redirect
from app.utils.macro_threat import macro_level_unmeasured
from app.utils.peer_wording import peer_worded_metric_name
from app.utils.period_labels import (
    fiscal_year_months,
    fiscal_year_note,
    is_off_calendar_fiscal_year,
)
from app.services.dcf_report_gate import (
    strip_caydex_if_disabled,
    wall_street_insight_is_for_this_card,
)
from app.services.report_congress_gate import CONGRESS_LOCKED_LINE, is_congress_locked

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "pdf"
_BUCKET = "research-pdfs"

_jinja: Optional[Environment] = None


def _env() -> Environment:
    global _jinja
    if _jinja is None:
        _jinja = Environment(
            loader=FileSystemLoader(str(_TEMPLATE_DIR)),
            autoescape=select_autoescape(["html", "xml"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
    return _jinja


# No "Quantitative Scorecard" (2026-12-21): Key Vitals is deleted from the product and the app
# draws none, and the old section read `_scoring_inputs` as flat 0-100 numbers the collector
# never writes (each vital is a dict), so it never rendered on a real report. The stored
# `_scoring_inputs` stays the persona-rating input; the PDF does not read it.


# Persona lookup -> style agent label, DERIVED from persona_config so it can never drift.
#
# These labels were real surnames ("Buffett Agent", "Wood Agent", …) printed as the
# persona header of the downloadable PDF. Migration 103 renamed the personas to style
# names to remove right-of-publicity exposure, and this had to move with it or the
# exported document would keep naming real people.
#
# Keyed by BOTH `key` and `agent_tag`: the frozen `report_data.agent` carries the tag
# ("buffett"), so historical reports resolve through the same map.
def _build_persona_display() -> dict[str, str]:
    from app.services.agents.persona_config import (  # noqa: PLC0415 — avoid import cycle
        LEGACY_AGENT_TAGS,
        PERSONA_KEYS,
        get_persona_config,
    )

    out: dict[str, str] = {}
    for key in PERSONA_KEYS:
        cfg = get_persona_config(key)
        out[key] = cfg.agent_label
        out[cfg.agent_tag] = cfg.agent_label
        # The style display name itself, so a report carrying `agent.name` resolves.
        out[cfg.display_name.lower()] = cfg.agent_label
    # Retired tags a stored report can still carry ("dalio" → the Activist method), as the app
    # maps them (`ReportAgentPersona(agentTag:)`): never the generic "<tag> Agent" tail, which
    # would print a real investor's surname on the one artifact that leaves the app.
    for tag, key in LEGACY_AGENT_TAGS.items():
        out[tag] = get_persona_config(key).agent_label
    return out


_PERSONA_DISPLAY: dict[str, str] = _build_persona_display()

# Pre-rename surname fragments -> current label. A report frozen BEFORE the rename has
# `agent.name == "Warren Buffett"`, and without this it would fall through to the generic
# tail below and print the old surname.
_LEGACY_PERSONA_NAME_FRAGMENTS: dict[str, str] = {
    # Style names that have been renamed since. `_PERSONA_DISPLAY` is DERIVED from
    # `persona_config`, so a renamed label stops resolving there the moment it
    # changes, and a report frozen under the old name would fall through to the
    # generic tail and print "Hunter Agent".
    "everyday growth hunter": "GARP Agent",
    "buffett": "Quality Agent",
    "wood": "Disruption Agent",
    "lynch": "GARP Agent",
    "ackman": "Activist Agent",
    "dalio": "Activist Agent",      # the Activist method's pre-rename tag (LEGACY_AGENT_TAGS)
    "burry": "Contrarian Agent",
}


def _persona_display(agent: dict) -> str:
    """Map a persona to its style agent label (e.g. 'Quality Agent')."""
    # Text only: a stored True / NaN name printed "True Agent" / "nan Agent".
    key = _text(agent.get("key")).lower()
    if key in _PERSONA_DISPLAY:
        return _PERSONA_DISPLAY[key]
    name = _text(agent.get("name"))
    if not name:
        return "Cay AI Agent"
    low = name.lower()
    # Exact style-name / key / tag match.
    if low in _PERSONA_DISPLAY:
        return _PERSONA_DISPLAY[low]
    # Then pre-rename surnames ("Warren Buffett", "Buffett Agent").
    for fragment, label in _LEGACY_PERSONA_NAME_FRAGMENTS.items():
        if fragment in low:
            return label
    last = name.split()[-1]
    return name if last.lower() == "agent" else f"{last} Agent"


def _peer_worded_cards(cards: Any) -> list:
    """The Fundamentals cards with an industry median named as the industry's. The wire keeps
    "sector avg" whatever the group, for shipped iOS builds, and `peer_level` says whose median
    it is. Copies, because the stored report is frozen.

    Each metric also carries what the app's card draws (2026-12-21, parity): `display_label`
    (iOS `DeepDiveMetric.displayLabel` — the peer suffix and "(YoY)" stripped, ROE / ROA / FCF /
    "Op." abbreviated), `peer_note` (the stripped peer-worded median, "1.27x industry avg 22.2%",
    which the app shows in the row's drill-down) and `trend_mark` ("up" / "down" / "flat", or ""
    for a missing or unknown trend: the app draws no icon then)."""
    worded = []
    for card in cards if isinstance(cards, list) else []:
        if not isinstance(card, dict):
            continue
        metrics = []
        for m in _as_list(card.get("metrics")):
            if not isinstance(m, dict):
                metrics.append(m)
                continue
            # A text label only: a stored True / NaN label printed "True" / "nan" in the row.
            raw_label = m.get("label")
            label = peer_worded_metric_name(SimpleNamespace(
                name=raw_label if isinstance(raw_label, str) else None,
                peer_level=m.get("peer_level")))
            metrics.append({
                **m, "label": label,
                "display_label": _metric_display_label(label),
                "peer_note": _metric_peer_note(label),
                "trend_mark": _metric_trend_mark(m.get("trend")),
            })
        worded.append({**card, "metrics": metrics})
    return worded


# iOS `DeepDiveMetric.displayLabel` (TickerReportModels.swift): the same two patterns, the same
# abbreviations in the same order, then trimmed of spaces and tabs (`.whitespaces`).
_METRIC_PEER_SUFFIX = re.compile(r"\s*\([^)]*(?:sector|industry)[^)]*\)")
_METRIC_YOY_SUFFIX = re.compile(r"\s*\(YoY\)")
_METRIC_ABBREVIATIONS: tuple[tuple[str, str], ...] = (
    ("Return on Equity (ROE)", "ROE"),
    ("Return on Assets (ROA)", "ROA"),
    ("Return on Equity", "ROE"),
    ("Return on Assets", "ROA"),
    ("Free Cash Flow", "FCF"),
    ("Operating", "Op."),
)
_SWIFT_WHITESPACES = " \t\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008" \
    "\u2009\u200a\u202f\u205f\u3000"


def _metric_display_label(label: Any) -> str:
    """The card row's label exactly as the app draws it; "" for a missing label."""
    if not isinstance(label, str):
        return ""
    out = _METRIC_YOY_SUFFIX.sub("", _METRIC_PEER_SUFFIX.sub("", label))
    for long, short in _METRIC_ABBREVIATIONS:
        out = out.replace(long, short)
    return out.strip(_SWIFT_WHITESPACES)


def _metric_peer_note(label: Any) -> str:
    """The peer median the label carried, without its brackets ("1.27x industry avg 22.2%");
    "" when there is none. Several (never written today) are joined with " · "."""
    if not isinstance(label, str):
        return ""
    notes = [m.group(0).strip().strip("()").strip() for m in _METRIC_PEER_SUFFIX.finditer(label)]
    return " · ".join(n for n in notes if n)


def _metric_trend_mark(trend: Any) -> str:
    """iOS maps `trend.lowercased()` to up / down / flat and anything else to no icon."""
    t = trend.lower() if isinstance(trend, str) else ""
    return t if t in ("up", "down", "flat") else ""


def _guidance_for_pdf(value: Any) -> str:
    """iOS `mapGuidance` (lower-cased): the three read stances, as their lower-case key;
    "unknown", None or garbage → "" (the app draws no Company Guidance block then)."""
    key = value.lower() if isinstance(value, str) else ""
    return key if key in ("raised", "maintained", "lowered") else ""


# The app's guidance badge (`ManagementGuidance.color`): bullish / neutral (= caution) / bearish.
_GUIDANCE_INK = {"raised": "#0F7A3D", "maintained": "#9A6100", "lowered": "#CC1F1F"}


# ── The Revenue Engine, as the app's card draws it (RevenueEngineModels.swift) ──────────────

def _fmt_engine_millions(value: Optional[float], prefix: str) -> str:
    """iOS `ReportRevenueEngineData.formatMillions`: MILLIONS in, "$57M" / "$57.2B" / "$1.20T",
    with the filer's money prefix ("TWD 3.57T"). "—" for a value that is not a finite number
    (the app's decoder would have refused the report).

    Under $1M (RPT-FIN-5, a pre-revenue year) the amount goes through the Financials tab's
    `CompactNumberFormat` (`pdf_charts.compact_number`): "$120K", "$16K", "$0" — never "$0M"
    on every row. An amount that would round up to "1000K" keeps the "$1M" of the tier below."""
    # Not only None: NaN / ±inf, a bool, a string or a 400-digit int is "—" too (the app's
    # `formattedEliminations` guards `isFinite` the same way), never "$nan" or an OverflowError.
    value = _num(value)
    if value is None:
        return "—"
    if abs(value) < 1 and (display_score(abs(value) * 1_000) or 0) < 1_000:
        return prefix + pdf_charts.compact_number(value * 1_000_000)
    if value >= 1_000_000:
        return f"{prefix}{value / 1_000_000:.2f}T"
    if value >= 1000:
        return f"{prefix}{value / 1000:.1f}B"
    return f"{prefix}{value:.0f}M"


# ── The Growth chart's frozen-report notes (GrowthChartSheet, RPTFIN-3 / GROWTH-I-1) ──────────
# The app's words, verbatim (`GrowthChartSheet.lostDataNote` / `.peerLostNote`). The Swift named
# in this block came with the Financials tab change (on `main` 2026-12-22): until that iOS build
# reaches phones, the app prints none of these notes (documents/OWNER_TASKS.md, the report PDF entry).
_GROWTH_LOST_DATA_NOTE = "Some of this chart's data couldn't be loaded for this report."
_GROWTH_PEER_LOST_NOTE = "Peer comparison couldn't be loaded for this report."
# The app's `GrowthSectionData.mixedCurrencyCaption` (2026-12-22), word for word: the caption
# when the chart's figures are in two reporting currencies (`currency_mixed` True).
_GROWTH_MIXED_CURRENCY_NOTE = "Figures in two currencies, as reported, not converted"
# iOS `FinancialsDegradedReasons.nonDataLegReasons` / `.peerLookupReason`: "profile" and
# "benchmarks" leave the company's series intact, the other three describe what the company
# filed; every other reason is a failed data leg.
_GROWTH_NON_DATA_LEG_REASONS = frozenset({
    "profile", "benchmarks", "no_metrics", "cash_flow_row", "cash_flow_statement_missing",
})
_GROWTH_PEER_LOOKUP_REASON = "benchmarks"


def _degraded_reasons(raw: Any) -> list[str]:
    """A frozen chart's `degraded` as the app's `[String]?`: the string entries of a list,
    compared exactly as stored; anything that is not a list (None on a legacy report, a bare
    string, a dict) is no reason at all, and a non-string entry is skipped."""
    return [r for r in raw if isinstance(r, str)] if isinstance(raw, list) else []


def _growth_currency_mixed(growth_chart: dict) -> bool:
    """The app's `GrowthSectionData.currencyMixed` (2026-12-22): the frozen chart's figures are
    in TWO reporting currencies (a filer under four quarters past a change of currency). Only
    a stored JSON ``true`` counts, as the app's `currencyMixed ?? false`; absent (a report frozen
    before the field), False or anything else keeps the one-code rule."""
    return growth_chart.get("currency_mixed") is True


def _growth_currency_code(growth_chart: dict, engine: dict) -> Optional[str]:
    """The code `GrowthSectionData.currencyCaption(fallbackCurrency:)` names: the growth
    payload's own `reporting_currency`, else the report's Revenue Engine code (TickerReportView
    passes `growthCurrencyFallback: report.revenueEngine.reportingCurrency`). Each through the
    one `currency_code` rule (" twd " → "TWD"; "US$", "", a number → unknown). None = neither.
    Figures in two currencies name NO code, and never the engine's: it names one currency, the
    older one for the newest bars (`currencyCaption` checks `currencyMixed` first)."""
    if _growth_currency_mixed(growth_chart):
        return None
    return (currency_code(growth_chart.get("reporting_currency"))
            or currency_code(engine.get("reporting_currency")))


def _growth_chart_notes(growth_chart: dict, currency: Optional[str],
                        shows_peer_line: bool) -> dict:
    """The app's muted notes around its report Growth chart, in its order: ``lost_data`` (over
    the chart, after the header: a failed data leg, `growthChartLostData`) and ``after`` (under
    the legend, `chartNotes`): the currency caption — figures in two currencies say so
    (`_GROWTH_MIXED_CURRENCY_NOTE`), else a non-USD code is named — then the peer note
    when the peer lookup failed (`growthChartPeerLost`) and the chart draws no peer line. No
    six-month caption: the PDF draws the ANNUAL revenue series, and `_compute_growth_points`
    marks only a QUARTERLY point `covers_six_months`."""
    reasons = _degraded_reasons(growth_chart.get("degraded"))
    after: list[str] = []
    if _growth_currency_mixed(growth_chart):
        after.append(_GROWTH_MIXED_CURRENCY_NOTE)
    elif currency is not None and currency != "USD":
        after.append(f"Figures in {currency}, as reported, not converted")
    if _GROWTH_PEER_LOOKUP_REASON in reasons and not shows_peer_line:
        after.append(_GROWTH_PEER_LOST_NOTE)
    lost = any(r not in _GROWTH_NON_DATA_LEG_REASONS for r in reasons)
    return {"lost_data": _GROWTH_LOST_DATA_NOTE if lost else "", "after": after}


def _signed_one_decimal_percent(percent: float) -> str:
    """iOS `RevenueSegment.signedOneDecimalPercent` (and the template's `pct` macro): rounded to
    one decimal first, so -0.04 reads "+0.0%", never "-0.0%"."""
    shown = float(f"{percent:.1f}") + 0.0
    return f"{shown:+.1f}%"


def _segment_growth(cur: float, prev: Optional[float]) -> tuple[Optional[float], str, str]:
    """(growth as a fraction or None, the app's words, its tone). No prior-year figure
    (`hasPriorAnchor`: previous > 0) → (None, "No prior-year figure", "muted")."""
    if prev is None or prev <= 0:
        return None, "No prior-year figure", "muted"
    g = (cur - prev) / prev
    if not math.isfinite(g * 100.0):
        # A denormal prior year overflows the ratio: no rate to state, never "+inf%".
        return None, "—", "muted"
    text = _signed_one_decimal_percent(g * 100)
    if g >= 0.40:
        words = "Hyper-growth"
    elif g >= 0.15:
        words = "Strong growth"
    elif g >= 0.05:
        words = "Growing"
    elif g >= -0.05:
        words = "Stable"
    elif g >= -0.20:
        words = "Declining"
    else:
        words = "Sharp decline"
    tone = "up" if g >= 0.05 else ("flat" if g >= -0.05 else "down")
    return g, f"{words} ({text} YoY)", tone


def _is_catch_all_segment(name: Any) -> bool:
    """iOS `ReportRevenueEngineData.isCatchAllSegment` (RPTFIN-1): whitespace collapsed and
    lower-cased, the WHOLE name is "interest paid and other", "unallocated", an "Other" catch-all
    or a total-like member ("Reportable Segment", "Total …") — the backend's
    `revenue_breakdown_service.is_catch_all_segment`, which the app mirrors, plus the lender's
    interest gap. "Other Products" is a filer's own label and is not one."""
    from app.services.revenue_breakdown_service import is_catch_all_segment  # noqa: PLC0415

    if not isinstance(name, str):
        return False
    text = " ".join(name.split()).lower()
    return text in ("interest paid and other", "unallocated") or is_catch_all_segment(text)


def _segment_roles(rows: list[dict]) -> list[str]:
    """iOS `ReportRevenueEngineData.roleForSegment`, for every row in order: a catch-all row
    (`_is_catch_all_segment`) takes NO role ("") and never takes one from a real segment —
    every rule ranks the NAMED rows only (RPTFIN-1). The highest growth above 10% is the Rising
    Segment, the most negative below -5% the Headwind (both over named rows WITH a prior
    year), the largest revenue the Core Business, the rest Diversified."""
    # A row whose current amount is not a number (`revenue_known` False, printed "—") is ranked
    # by nothing and takes no role: its stand-in 0.0 must never read "Core Business".
    def _ranked(r: dict) -> bool:
        return not _is_catch_all_segment(r.get("name")) and r.get("revenue_known", True)

    named = [r for r in rows if _ranked(r)]
    anchored = [r["growth_rate"] for r in named if r["growth_rate"] is not None]
    max_growth = max(anchored) if anchored else 0.0
    min_growth = min(anchored) if anchored else 0.0
    max_revenue = max((r["current_revenue"] for r in named), default=0.0)
    roles = []
    for r in rows:
        if not _ranked(r):
            roles.append("")
            continue
        g = r["growth_rate"]
        if g is not None and g == max_growth and g > 0.10:
            roles.append("Rising Segment")
        elif g is not None and g == min_growth and g < -0.05:
            roles.append("Headwind")
        elif r["current_revenue"] == max_revenue:
            roles.append("Core Business")
        else:
            roles.append("Diversified")
    return roles


# ── Future Forecast, as the app's Earnings Timeline draws it ────────────────────────────────

def _yoy_chip(pct: Any) -> tuple[str, str]:
    """iOS `RevenueProjection.yoyChipText` / `yoyChipColor`: a WHOLE percent rounded half to
    even, the sign and the tone from the rounded value ("+23%", "-29%", "0%" muted). ("—",
    "muted") when there is no anchor — the app hides the chip then."""
    n = _num(pct)
    if n is None:
        return "—", "muted"
    r = round(n)
    if r == 0:
        return "0%", "muted"
    return (f"+{r}%", "up") if r > 0 else (f"{r}%", "down")


def _shows_adjusted_eps(rows: list[dict]) -> bool:
    """iOS `RevenueProjection.showsAdjustedEPS`: a REPORTED year on the adjusted basis whose GAAP
    figure is a real label (the two differ) — the EPS column is then "Adj. EPS"."""
    for p in rows:
        gaap = p.get("eps_gaap_label")
        if (not p.get("is_forecast") and p.get("eps_basis") == "adjusted"
                and isinstance(gaap, str) and gaap and gaap != "N/A"):
            return True
    return False


def _legacy_projection_yoy(rows: list[dict]) -> list[tuple[Optional[float], Optional[float]]]:
    """The (revenue, EPS) YoY of each curated projection as the app's mapping DERIVES it
    (`TickerReportAPIResponse.toTickerReportData`, the `projections` fallback): the stored
    figure, else — from the second row on — the change on the previous projection when that
    one is above zero; None when neither. ONE reading for the legacy chart and the table, so
    the chips over the bars and the table under them never disagree."""
    out: list[tuple[Optional[float], Optional[float]]] = []
    for idx, p in enumerate(rows):
        rev, eps = _num(p.get("revenue")), _num(p.get("eps"))
        rev_pct, eps_pct = _num(p.get("revenue_yoy_pct")), _num(p.get("eps_yoy_pct"))
        if idx > 0:
            prev = rows[idx - 1]
            prev_rev, prev_eps = _num(prev.get("revenue")), _num(prev.get("eps"))
            if rev_pct is None and rev is not None and prev_rev is not None and prev_rev > 0:
                rev_pct = _num((rev - prev_rev) / prev_rev * 100)
            if eps_pct is None and eps is not None and prev_eps is not None and prev_eps > 0:
                eps_pct = _num((eps - prev_eps) / prev_eps * 100)
        out.append((rev_pct, eps_pct))
    return out


def _forecast_display_row(p: dict, **extra: Any) -> dict:
    """A COPY of one timeline / projection row with what the app's popup shows: the YoY chips,
    and the revenue and EPS analysts behind a FORECAST year only, each its own count
    (`_analysts_label`; a reported year has none). An ``extra`` `revenue_yoy_pct` /
    `eps_yoy_pct` (the legacy projections' DERIVED YoY) is what the chips read, on the copy
    only."""
    merged = {**p, **extra}
    rev_text, rev_tone = _yoy_chip(merged.get("revenue_yoy_pct"))
    eps_text, eps_tone = _yoy_chip(merged.get("eps_yoy_pct"))
    forecast = bool(p.get("is_forecast"))
    return {**merged,
            # The app's popup (`EarningsTimelineChart.popupColumn`): the Revenue and EPS columns
            # each carry their OWN analyst count, never one standing in for the other.
            "revenue_analysts_label": _analysts_label(p.get("revenue_analyst_count"), forecast),
            "eps_analysts_label": _analysts_label(p.get("eps_analyst_count"), forecast),
            # The printed cells as text (the app decodes `String`): a stored None / bool / dict
            # period or label printed "None" / "True" / "{}". A whole-number period is a year.
            "period": _label(p.get("period")),
            "revenue_label": _text(p.get("revenue_label")),
            "eps_label": _text(p.get("eps_label")),
            "revenue_yoy_text": rev_text, "revenue_yoy_tone": rev_tone,
            "eps_yoy_text": eps_text, "eps_yoy_tone": eps_tone}


def _analysts_label(count: Any, is_forecast: bool) -> str:
    """One popup column's analyst line, as `EarningsTimelineChart.popupColumn` prints it: a
    REPORTED year has none (""); a forecast year "1 Analyst" / "31 Analysts" — a stored 0 is
    "0 Analysts", a measured count, never read as missing — and "n/a" when there is no count
    the app decodes as an `Int?` (None, a bool, 2.5, a string, NaN, a 400-digit JSONB number).
    A negative count (no feed reports one; the app would print "-3 Analysts") is "n/a" too:
    the one deliberate divergence, never a wrong number."""
    if not is_forecast:
        return ""
    n = _count(count)
    if n is None:
        return "n/a"
    return f"{n} Analyst{'' if n == 1 else 's'}"


def _num(v: Any) -> Optional[float]:
    """Coerce to float, or None. NaN/Inf are treated as ABSENT, not as numbers.

    A non-finite value that survives here renders as "$nan" in the PDF and, worse,
    silently defeats the margin-of-safety comparisons below (NaN is truthy, and
    ``nan >= 1`` and ``nan <= -1`` are both False, so it would fall through to
    "Fairly Valued"). Upstream FMP payloads do occasionally carry NaN. An int past the float
    range (JSONB numeric decodes to an unbounded Python int) is absent too, never an
    OverflowError that fails the whole PDF.
    """
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _price_gap(value: Optional[float], price: Optional[float], noun: str) -> tuple[Optional[float], str]:
    """(price-vs-value gap %, neutral words) — "Price 12% below the estimate" / "Price in line
    with the estimate" when the whole percent is 0. Never a verdict (hard rule 4,
    documents/research/dcf-methodology-v2.md §5). (None, "—") when either side is missing or
    not positive, or the gap is not a finite number.

    The whole percent is the app's (`CaydexFairValue.formattedGap`: ``Int(abs(gap).rounded())``),
    half AWAY from zero through `display_score`, never ``:.0f`` (half to even): a 12.5 % gap
    is "13%" in the app and must not read "12%" here, and exactly 0.5 is "1%", not "in line"."""
    if not (value and price and value > 0 and price > 0):
        return None, "—"
    gap = (price / value - 1) * 100.0
    magnitude = display_score(abs(gap))
    if magnitude is None:               # an overflowing ratio (a denormal value): no gap to state
        return None, "—"
    if magnitude == 0:
        return gap, f"Price in line with {noun}"
    return gap, f"Price {magnitude}% {'below' if gap < 0 else 'above'} {noun}"


def _gap_emphasis(gap: Optional[float], gap_word: str) -> tuple[str, Optional[str], str, str]:
    """iOS `CaydexFairValue.gapEmphasis` + `gapLine`: the gap line split around its "N% above" /
    "N% below" words — (head, words, ink, tail) — the words in loss red when the price is above
    the estimate, gain green when below (owner 2026-10-25), the rest neutral. ("", None, "",
    "") when there is no gap or it rounds to "in line", which stays uncoloured. The words
    themselves stay neutral (hard rule 4): never Undervalued / Overvalued."""
    if gap is None or not gap_word:
        return "", None, "", ""
    magnitude = display_score(abs(gap))
    if not magnitude:
        return "", None, "", ""
    words = f"{magnitude}% {'below' if gap < 0 else 'above'}"
    at = gap_word.find(words)
    if at < 0:
        return "", None, "", ""
    return (gap_word[:at], words, "#CC1F1F" if gap > 0 else "#0F7A3D",
            gap_word[at + len(words):])


# The app's estimate copy, verbatim (`CaydexFairValue` in iOS Models/FairValueModels.swift): the
# row's header and inline range label (owner, 2026-10-25), the refusal's fallback sentence, and
# the context the report's gap line carries (`ReportConsensusBar`: the price is the one frozen
# with the report, never live).
_EST_ROW_TITLE = "Caydex Fair Value Estimate – DCF Model"
# `CaydexFairValue.title`: the cover cell's key. The row title wraps there ("… – DCF / MODEL",
# measured 2026-12-22 at real size), so the cell takes the app's short title and names the
# model on its basis line: `CaydexFairValue.subtitle`, verbatim — the same words as section
# 11's caption (one disclosure, never two versions of it).
_EST_TITLE = "Caydex Fair Value Estimate"
_EST_SUBTITLE = "DCF model estimate · not a price target · not a recommendation"
# The cover's range line (the app's `lineLimit(1).minimumScaleFactor(0.7)` on a 14pt range).
# Sized for DejaVu Sans, the ONLY font the production image has (fonts-dejavu-core): the
# cell's ~186px of content minus the "Range:" label (~43px) leaves ~143px of real ink, and
# `pdf_charts._est_text_width` reads a range at least 1.13x its DejaVu Bold width, so a range
# of 152 estimator-px is ≤ ~134px real — ~9px of slack for a wide price column (a 6-digit
# price) narrowing the cell. Measured 2026-12-22 with DejaVu loaded through @font-face: every
# 2- to 5-digit range on one line. Below the 0.7 floor it wraps at its dash, never in a bound.
_EST_RANGE_PX, _EST_RANGE_MIN_PX, _EST_RANGE_BUDGET = 14.0, 9.8, 152.0
_EST_RANGE_LABEL = "Range:"
_EST_REFUSED_GENERIC = "Our model doesn't produce an estimate for this company."
_PRICE_CONTEXT = "at report time"


def _published_estimate(ws: dict, current_price: Optional[float], symbol: str = "") -> dict:
    """The Caydex Fair Value Estimate as PUBLISHED on the report (under the model version it was
    built with, dcf-v1 or dcf-v2), normalised for the PDF. One reading for the hero card and section 09, so the two can never disagree.

    state "ok"      — value AND range (a value is never shown without its range, §5), with
                      the neutral gap against the report's price;
    state "refused" — "Not modelled" + the model's one-sentence reason;
    state "none"    — no block: an analyst-era report, a report built with the switch off, or
                      a block the kill switch stripped (`build_context` applies
                      `strip_caydex_if_disabled` first). A malformed ok block degrades here too.
    """
    block = ws.get("caydex_fair_value") if isinstance(ws, dict) else None
    if not isinstance(block, dict):
        return {"state": "none"}
    status = block.get("status")
    if status == "refused":
        reason = block.get("refusal_reason")
        reason = reason.strip() if isinstance(reason, str) else ""
        # A blank reason reads as the app's `CaydexFairValue.refusedGeneric`, never a bare
        # "Not modelled" with nothing after it.
        return {"state": "refused", "refusal_reason": reason or _EST_REFUSED_GENERIC}
    if status != "ok":
        logger.warning("pdf: Caydex estimate for %s has unknown status %r — shown as unavailable",
                       symbol, status)
        return {"state": "none"}
    fv = _num(block.get("fair_value"))
    lo, hi = _num(block.get("range_low")), _num(block.get("range_high"))
    if not (fv and lo and hi and 0 < lo <= fv <= hi):
        logger.warning("pdf: Caydex estimate for %s is malformed (value=%r range=%r–%r) — "
                       "shown as unavailable", symbol, fv, lo, hi)
        return {"state": "none"}
    gap_pct, gap_word = _price_gap(fv, current_price, "the estimate")
    head, emphasis, emphasis_color, rest = _gap_emphasis(
        gap_pct, gap_word if gap_pct is not None else "")
    as_of = block.get("as_of")
    return {
        "state": "ok",
        "fair_value": fv,
        "range_low": lo,
        "range_high": hi,
        # The app's `formattedRangeBounds`: cents and a spaced en dash ("$3.20 – $5.80"), so a
        # low-priced name never reads "$3–$6" (or "$0–$0") on the cover.
        "range_text": f"${lo:,.2f} – ${hi:,.2f}",
        "price_gap_pct": gap_pct,
        "gap_word": gap_word if gap_pct is not None else "",
        # The gap line's coloured words (`CaydexFairValue.gapLine`): "13% above" in loss ink,
        # "12% below" in gain ink, the rest of the line (`gap_rest`) neutral. None "in line".
        "gap_head": head,
        "gap_emphasis": emphasis,
        "gap_emphasis_color": emphasis_color,
        "gap_rest": rest,
        "as_of": as_of[:10] if isinstance(as_of, str) else "",
    }


def _as_list(v: Any) -> list:
    """``v`` when it is a list, else an empty list (a stored scalar or dict is not a list)."""
    return v if isinstance(v, list) else []


def _factor_rows(raw: Any) -> list[dict]:
    """Critical factors as the app draws them: dict rows only, each a COPY (the stored row is
    never touched) whose severity is the app's (`report_display_patches.ios_factor_severity`,
    the `CriticalSeverity` mapping: "High" → high, "critical" → low); a severity that is not a
    string is the app's default, low."""
    rows: list[dict] = []
    for f in _as_list(raw):
        if not isinstance(f, dict):
            continue
        sev = f.get("severity")
        rows.append({
            **f,
            "severity": ios_factor_severity(sev) if isinstance(sev, str) else "low",
            # Text only (the app decodes `String`): a stored None / bool / dict printed its repr.
            "title": _text(f.get("title")),
            "description": _text(f.get("description")),
            "watch": _text(f.get("watch")),
        })
    return rows


def _price_action_for_display(raw: Any, symbol: str = "") -> dict:
    """The report's ``price_action`` as the app's report route serves it.

    The app reads a stored report through `ticker_report_cache.patch_legacy_price_action`
    (research.py), which derives change_pct / direction / window_label / tag / tier for a block
    stored before 2026-05-18 — the PDF printed such a report as "Close, 12M" with no move and no
    tier beside the app's "Last 30 Days +14.5% Unusual". The patch runs on a WRAPPER holding a
    shallow copy of the block: it adds keys with `setdefault` and pops `_scoring_inputs` from
    its payload, so the stored report is never touched. An empty or missing block is NOT patched
    (patching {} would invent "Last 30 Days" and "+0.0%"). A row the patch cannot read
    (non-numeric prices) is rendered as stored, with a warning."""
    if not isinstance(raw, dict) or not raw:
        return {}
    # Lazy: ticker_report_cache reaches Supabase and the report schema; the PDF only needs this.
    from app.services.ticker_report_cache import patch_legacy_price_action  # noqa: PLC0415

    try:
        patched = patch_legacy_price_action({"price_action": dict(raw)})
    except (TypeError, ValueError, ArithmeticError, LookupError, AttributeError) as e:
        logger.warning("pdf: legacy price_action patch failed for %s (%s: %s) — rendered as "
                       "stored", symbol or "?", type(e).__name__, e)
        return dict(raw)
    pa = patched.get("price_action") if isinstance(patched, dict) else None
    return pa if isinstance(pa, dict) else dict(raw)


_ISO_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _close_day(price_close_date: Any) -> str:
    """"Dec 18, 2026" for a valid "YYYY-MM-DD" `price_close_date`, else ""."""
    if isinstance(price_close_date, str):
        m = _ISO_DAY.fullmatch(price_close_date.strip())
        if m:
            from datetime import date  # noqa: PLC0415 — the one date check in this module

            try:
                day = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return ""
            return f"{_MONTH_ABBR[day.month]} {day.day}, {day.year}"
    return ""


def _close_date_note(price_close_date: Any, live_date: Any) -> str:
    """"Close · Dec 18, 2026" for the report's `price_close_date` (a "YYYY-MM-DD" New York
    trading day, the app header's "Previous Close · Dec 18"). The year is always printed: a PDF
    is read long after it was made. Anything else falls back to the report's `live_date`, as
    the app's header does, or ""."""
    day = _close_day(price_close_date)
    if day:
        return f"Close · {day}"
    return live_date.strip() if isinstance(live_date, str) else ""


def _previous_close_label(price_close_date: Any, live_date: Any) -> str:
    """The header line under the title, as the app's `TickerReportView.closeDateLabel`:
    "Previous Close · Dec 18, 2026" from `price_close_date` (the year always printed — a PDF is
    read long after it was made), else the report's `live_date` verbatim (legacy reports), else
    "". Never called the report's date: a report generated on Monday is built on Friday's
    close."""
    day = _close_day(price_close_date)
    if day:
        return f"Previous Close · {day}"
    return live_date.strip() if isinstance(live_date, str) else ""


def _price_catalyst(price_action: dict) -> str:
    """The catalyst the app's badge names (`PriceActionData.tag`), or "".

    The badge reads the block's `tag`, never `event.tag`: after the hourly-chart swap the event
    is gone while the tag still names the anchoring earnings beat, and a reaction under 3 % is
    demoted to the volatility tier while `event.tag` keeps "Earnings Reaction". A tag that IS a
    tier word (Typical / Notable / Unusual / Extreme) is the volatility, not a catalyst. A block
    with no `tag` key at all (the legacy patch failed) falls back to its event's tag, as the
    patch itself would."""
    from app.services.price_volatility import TIER_RANK  # noqa: PLC0415 — the tier words

    if "tag" in price_action:
        tag = price_action.get("tag")
    else:
        event = price_action.get("event")
        tag = event.get("tag") if isinstance(event, dict) else None
    if not isinstance(tag, str):
        return ""
    tag = tag.strip()
    return "" if not tag or tag in TIER_RANK else tag


def _price_badge_tier(price_action: dict) -> str:
    """The volatility tier the app's badge names, or "": the badge prints `tag` ONLY, so a tier
    shows only when the tag IS a tier word (Typical / Notable / Unusual / Extreme). A catalyst
    tag ("Earnings Beat") hides the tier the collector keeps beside it — the app's report never
    draws it (`ReportPriceMovementSection`: badge, %, window, volatility line). A block with no
    `tag` key at all (the legacy patch failed) keeps its stored tier word, as `_price_catalyst`
    falls back the same way."""
    from app.services.price_volatility import TIER_RANK  # noqa: PLC0415 — the tier words

    if "tag" in price_action:
        tag = price_action.get("tag")
    elif _price_catalyst(price_action):
        return ""                       # the badge names the event's catalyst instead
    else:
        tag = price_action.get("tier")
    tag = tag.strip() if isinstance(tag, str) else ""
    return tag if tag in TIER_RANK else ""


def _positive(v: Any) -> Optional[float]:
    """A finite number above zero, else None."""
    n = _num(v)
    return n if n is not None and n > 0 else None


def _track_record_cell(row: dict) -> dict:
    """One earnings-surprise cell as the app draws it (`EarningsTrackRecordPoint`, iOS
    TickerReportModels.swift): the outcome reads the wire `result`, else the old two-state
    `beat` flag, where a non-beat whose surprise rounds under 0.05 is in line; the text is
    "0.0%" in line, "0%" for a met quarter, "<0.1%" for a beat or miss that rounds to zero (the
    colour carries the direction), else the sign FROM THE OUTCOME and one decimal (a whole
    percent from 99.95). Never "+0.0%" on a miss."""
    s = _num(row.get("surprise_percent"))
    result = row.get("result")
    if result in ("beat", "miss", "met"):
        outcome = result
    elif row.get("beat") is True:
        outcome = "beat"
    elif s is not None and abs(s) < 0.05:
        outcome = "in_line"
    else:
        outcome = "miss"
    if outcome == "in_line":
        text = "0.0%"
    elif outcome == "met":
        text = "0%"
    elif s is None:
        text = "—"
    elif abs(s) < 0.05:
        text = "<0.1%"
    else:
        sign = "-" if outcome == "miss" else "+"
        text = f"{sign}{abs(s):.0f}%" if abs(s) >= 99.95 else f"{sign}{abs(s):.1f}%"
    period = row.get("period")
    return {
        "period": period if isinstance(period, str) else "",
        "surprise_text": text,
        # The template's classes: an in-line quarter takes the neutral "met" grey.
        "outcome_class": "met" if outcome == "in_line" else outcome,
    }


def _track_record_cells(rows: Any) -> list[dict]:
    """The stored `earnings_track_record` as display cells; a non-dict row is skipped."""
    return [_track_record_cell(r) for r in _as_list(rows) if isinstance(r, dict)]


_MONTH_ABBR = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _fmt_month_label(mk: Any) -> str:
    """Smart-money bucket key 'MM/YYYY' -> "Mon 'YY" (e.g. '06/2025' -> "Jun '25").
    Returns the raw value unchanged if it isn't in the expected format; "" for a value that is
    not a string (a stored None / bool / NaN printed "None" / "True" / "nan" under the bar)."""
    s = mk.strip() if isinstance(mk, str) else ""
    if "/" in s:
        mm, _, yyyy = s.partition("/")
        try:
            mi = int(mm)
        except ValueError:
            return s
        if 1 <= mi <= 12 and len(yyyy) >= 2:
            return f"{_MONTH_ABBR[mi]} '{yyyy[-2:]}"
    return s


def _fmt_owner_pct(v: Any) -> str:
    """Significant-figure ownership-% label: iOS `KeyManager.formattedPercentOwned`
    (e.g. 0.43 -> '0.43%', 0.0083 -> '0.0083%'). Zero or less is no figure (""), as in the
    app: a stake that rounds to 0.0 printed '<0.001%' beside its share count."""
    n = _num(v)
    if n is None or n <= 0:
        return ""
    if n >= 10:
        return f"{n:.1f}%"
    if n >= 0.1:
        return f"{n:.2f}%"
    if n >= 0.01:
        return f"{n:.3f}%"
    if n >= 0.001:
        return f"{n:.4f}%"
    return "<0.001%"


# The market-size strip (owner decision 2026-10-22, "Measured only"): a measured figure is shown
# at its own year and never projected; a company's earnings-call pair keeps only the years its
# stored quote states. A report stored before `tam_basis` existed is read from its label and scope.
_COMPANY_QUOTE_LABEL = "Earnings call quote"
_CONCENTRATION_BASIS_NOTE = {
    "revenue_share": "By revenue",
    "market_cap": "By market cap",
    # The report's live fallback: a peer list, never the whole industry (2026-10-22).
    "peer_revenue_share": "By peer revenue",
}
# %/yr. A stored rate beyond this is a corrupt value, not an industry's growth.
_GROWTH_PCT_MAX_ABS = 1000.0


def _year(v: Any) -> Optional[int]:
    """A calendar year (1900-2100) from an int, an integral float or a 4-digit ASCII string;
    None for anything else (a bool, NaN, 2024.5, "FY24", a Buddhist-calendar 2569)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float):
        if not math.isfinite(v) or not v.is_integer():
            return None
        v = int(v)
    elif isinstance(v, str):
        s = v.strip()
        if not (len(s) == 4 and s.isascii() and s.isdigit()):
            return None
        v = int(s)
    if not isinstance(v, int):
        return None
    return v if 1900 <= v <= 2100 else None


def _tam_basis(md: dict) -> str:
    """'measured' | 'company_quote' | 'unknown'. The stored `tam_basis` when it is one of the two.
    A report stored before the key: the earnings-call label is a company quote, a 'global' scope
    is a retired grounded (Phase B) figure whose basis cannot be stated, anything else was a
    Census/FRED measurement. An unrecognised stored value is unknown, never measured."""
    basis = md.get("tam_basis")
    if basis in ("measured", "company_quote"):
        return basis
    if basis is not None:
        return "unknown"
    if md.get("tam_source_label") == _COMPANY_QUOTE_LABEL:
        return "company_quote"
    if str(md.get("tam_scope") or "").strip().lower() == "global":
        return "unknown"
    return "measured"


def _stated_in(year: Optional[int], quote: str) -> Optional[int]:
    """`year` only when the stored quote states it verbatim (never inside a longer number)."""
    if year is None or not quote:
        return None
    return year if re.search(rf"(?<!\d){year}(?!\d)", quote) else None


def _growth_pct(v: Any) -> Optional[float]:
    """The stored rate to 1 dp, never -0.0 (a "-0.0%" reads as a decline); None when missing,
    non-finite or implausibly large.

    Rounded as iOS `MarketDynamics.formattedGrowth` does, `(cagr * 10).rounded() / 10`: a tie
    goes AWAY from zero on the same double (3.25 → 3.3, -3.25 → -3.3), where Python's
    `round(n, 1)` would give 3.2. `Decimal(float)` is exact, so ROUND_HALF_UP on it is Swift's
    `.rounded()` (`.toNearestOrAwayFromZero`) on `cagr * 10`."""
    from decimal import ROUND_HALF_UP, Decimal

    n = _num(v)
    if n is None or abs(n) > _GROWTH_PCT_MAX_ABS:
        return None
    r = float(Decimal(n * 10).to_integral_value(rounding=ROUND_HALF_UP)) / 10
    return 0.0 if r == 0 else r


def _growth_window(start: Any, end: Any) -> str:
    """'2017–24' ('1998–2003' across a century); '' unless both are valid years, start < end."""
    s, e = _year(start), _year(end)
    if s is None or e is None or s >= e:
        return ""
    return f"{s}–{e % 100:02d}" if s // 100 == e // 100 else f"{s}–{e}"


def _fmt_tam(billions: Any) -> str:
    """iOS `MarketDynamics.formatTAM`, byte for byte: billions in; "$1.2T" from 999.5 (the unit
    chosen AFTER rounding, so 999.6 is "$1.0T"), "$343B" from 9.95, "$2.5B" / "$0.3B" from
    0.05, else "<$0.1B"; "—" for anything not a positive finite number. Python's % and the
    app's printf both round an exact tie half to even, so the digits agree."""
    v = _num(billions)
    if v is None or v <= 0:
        return "—"
    if v >= 999.5:
        return "$%.1fT" % (v / 1000)
    if v >= 9.95:
        return "$%.0fB" % v
    if v >= 0.05:
        return "$%.1fB" % v
    return "<$0.1B"


def _fmt_industry_growth(pct: Optional[float]) -> str:
    """iOS `MarketDynamics.formattedGrowth` over the strip's already-rounded rate: "+0.9%",
    "0.0%" (a flat rate carries no sign), "-3.0%"; "—" with no rate."""
    if pct is None:
        return "—"
    return "0.0%" if pct == 0 else f"{pct:+.1f}%"


# iOS `MarketConcentration`: the four measured structures, case-insensitive; anything else —
# "unknown", a blank, an unrecognised word — is "—", never a guessed label.
_KNOWN_CONCENTRATIONS = ("monopoly", "duopoly", "oligopoly", "fragmented")


# ── The moat rating and pillars, as the app's card reads them ───────────────────────────────

def _moat_tag(d: dict, key: str) -> Optional[str]:
    """A provenance tag as iOS decodes it (`try? decodeIfPresent(String.self)`): a string, else
    None — a number or a list there is nil on the app too."""
    v = d.get(key)
    return v if isinstance(v, str) else None


def _moat_is_measured(d: dict) -> bool:
    """iOS `MoatDimension.isMeasured`: no tag (a report from before it) or "deterministic". Every
    other tag — "ai_legacy", the retired "grounded", an unknown value — is an estimate."""
    return _moat_tag(d, "source") in (None, "deterministic")


def _moat_rating(dims: list[dict]) -> dict:
    """iOS `MoatOverallRating.from(dimensions:)` + `primaryDriver` + the header's driver line,
    over the MEASURED pillars only, on their RAW scores (the app does not normalise a legacy
    0-100 score). The first top pillar wins a tie, as Swift's `max(by:)` does.

    Keys: `measured` (any measured pillar with a score), `rating` ("Wide Moat" / "Narrow Moat" /
    "No Moat" / "Moat Not Measured"), `tone`, `driver_prefix` ("Primary Driver:" /
    "Strongest pillar:" / ""), `driver_name`, `driver_score` ("8.6/10") and `driver_note`
    ("No pillar measured from filings yet" when nothing was measured)."""
    from app.services.moat_scoring_service import (  # noqa: PLC0415 — one source of the bars
        MOAT_RATING_NARROW,
        MOAT_RATING_WIDE,
    )

    measured = [
        (d, s) for d in dims if _moat_is_measured(d) and (s := _num(d.get("score"))) is not None
    ]
    out = {"measured": bool(measured), "driver_prefix": "", "driver_name": "",
           "driver_score": "", "driver_note": ""}
    if not measured:
        out.update(rating="Moat Not Measured", tone="muted",
                   driver_note="No pillar measured from filings yet")
        return out
    driver, top = max(measured, key=lambda pair: pair[1])
    if top >= MOAT_RATING_WIDE:
        out.update(rating="Wide Moat", tone="wide")
    elif top >= MOAT_RATING_NARROW:
        out.update(rating="Narrow Moat", tone="narrow")
    else:
        out.update(rating="No Moat", tone="muted")
    # Below the narrow bar the top pillar drives nothing: named plainly, and not at all at 0.
    if out["rating"] != "No Moat" or top > 0:
        name = driver.get("name")
        out.update(
            driver_prefix="Strongest pillar:" if out["rating"] == "No Moat" else "Primary Driver:",
            driver_name=name if isinstance(name, str) else "",
            driver_score="%.1f/10" % top,
        )
    return out


def _moat_rows(dims: list[dict], not_measured: bool) -> list[dict]:
    """The pillar table's rows as COPIES: the score to 1 dp ("—" when not a number) and the peer
    cell — "—" for the 5.0 placeholder (`peer_source` "baseline", which the app marks "Not
    measured" with a hollow point: never printed as a measured average) and for no number."""
    rows = []
    for d in dims:
        score = _num(d.get("score"))
        peer = _num(d.get("peer_score"))
        placeholder = _moat_tag(d, "peer_source") == "baseline"
        rows.append({
            **d,
            "score_label": "%.1f" % score if score is not None else "—",
            "peer_placeholder": placeholder,
            "peer_label": "" if not_measured
            else ("—" if placeholder or peer is None else "%.1f" % peer),
        })
    return rows


def _plain_text(v: Any, cap: int = 200) -> str:
    return v.strip()[:cap] if isinstance(v, str) else ""


def _year_label(label: Any, year: int) -> str:
    """The stored projected-year label ("2026e", owner 2026-10-22: marked as projected) when it is
    that year plus a short mark, else the plain year — never a label for another year."""
    if isinstance(label, str):
        text = label.strip()
        if text.startswith(str(year)) and len(text) <= 8 and text.isprintable():
            return text
    return str(year)


_GLOBAL_BASIS = "global_estimate"


def _projection_pair(out: dict, basis: str, measured_year: Optional[int]) -> Optional[dict]:
    """The stored projection (2026-10-22, owner: "data from today year to the next 5 year") as
    display keys, or None. Shown only on a row STORED as measured, all-or-nothing: two real
    positive numbers, years measured < start < target. Anything malformed falls back to the
    measured strip — never a half pair, never "$nan".

    A GLOBAL row (`projection_basis = "global_estimate"`, owner 2026-10-24) is the worldwide
    market, not the measured US figure moved forward, so the US measured year does not bound it
    (start < target only); its growth cell is the global rate over the pair's own years."""
    if basis != "measured" or out.get("tam_basis") != "measured":
        return None
    is_global = out.get("projection_basis") == _GLOBAL_BASIS

    def real(v: Any) -> Optional[float]:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
            return None
        return float(v)

    start, target = _year(out.get("projection_year")), _year(out.get("projection_target_year"))
    s_size, t_size = real(out.get("projection_tam")), real(out.get("projection_target_tam"))
    if None in (start, target, s_size, t_size) or not start < target:
        return None
    if not is_global and (measured_year is None or not measured_year < start):
        return None
    target_label = _year_label(out.get("projection_target_year_label"), target)
    pair = {
        "proj_year": _year_label(out.get("projection_year_label"), start), "proj_size": s_size,
        "proj_target_year": target_label,
        "proj_target_size": t_size,
        "proj_caption": _plain_text(out.get("projection_source_label"), 240),
        "is_global": False,
    }
    if is_global:
        # ONE all-or-nothing test, shared with chat and mirrored by iOS `showsGlobalRow`: a
        # damaged global row falls back on every surface together.
        from app.services.industry_global_market import is_complete_global_row

        rate = _growth_pct(out.get("projection_rate_pct"))
        if not is_complete_global_row(out) or rate is None or not pair["proj_caption"]:
            return None
        window = _growth_window(start, target)
        pair.update({
            "is_global": True,
            "growth_pct": rate,
            # "2026–31e": the target label's projected mark, on the window it closes.
            "growth_window": window + target_label[len(str(target)):] if window else "",
            "growth_source": "",
        })
    return pair


_TAM_HEADER = "Market Size (TAM)"


def _tam_header_label(out: dict, basis: str) -> str:
    """iOS `MarketDynamics.tamHeaderLabel`, the market-size cell's header:
      - "Market Size (TAM)" when neither TAM is above zero (`tamIsAvailable`: a pre-2026-10-01
        row with `tam_scope = "us"` and a zero TAM never puts "US" over "—");
      - a measured row that is not a broken global row: its own `market_size_label`, trimmed
        ("US industry revenue");
      - else the scope ("global" / "us", case-insensitive) as "Global - Market Size (TAM)" /
        "US - Market Size (TAM)", else "Market Size (TAM)".
    A broken global row (`isBrokenGlobalRow`: stored measured + "global_estimate" but not drawn
    whole) never takes the world's header over the US value. ``out`` carries `is_global` from
    `_projection_pair`, the PDF's `showsGlobalRow`."""
    def _positive_num(key: str) -> bool:
        v = _num(out.get(key))
        return v is not None and v > 0

    if not (_positive_num("current_tam") or _positive_num("future_tam")):
        return _TAM_HEADER
    broken_global = (out.get("tam_basis") == "measured"
                     and out.get("projection_basis") == _GLOBAL_BASIS
                     and not out.get("is_global"))
    label = out.get("market_size_label")
    label = label.strip() if isinstance(label, str) else ""
    if basis == "measured" and not broken_global and label:
        return _plain_text(label, 80) or _TAM_HEADER
    scope = out.get("tam_scope")
    scope = scope.lower() if isinstance(scope, str) else ""
    word = {"global": "Global", "us": "US"}.get(scope)
    return f"{word} - {_TAM_HEADER}" if word else _TAM_HEADER


def _measured_market_dynamics(md: Any) -> dict:
    """A COPY of the stored market_dynamics plus the strip's display keys. Nothing is projected
    (owner decision 2026-10-22, "Measured only"): this used to mirror the iOS today-aligned
    projection, which compounded a backward 2017→2024 Census rate forward, relabelled the 2024
    figure "2026" and printed "projected at … CAGR". current_tam, future_tam and the years are
    never changed.

      present         the STORED block is a non-empty dict: the strip renders (2026-12-21, as the
                      app's row: Avg/yr, market size and concentration always, "—" where unknown)
      industry_label  the industry name the app's row is headed with
      basis / is_company_quote  `_tam_basis`
      market_size     current_tam when positive and finite, else None (the size cell is "—")
      *_label         every TAM through `_fmt_tam` (iOS `formatTAM`), and `growth_label` through
                      `_fmt_industry_growth` — the template prints these, never a raw number
      measured_year   measured: tam_year, else current_year. A quote: its year only when the
                      stored quote states it. Unknown basis: None
      target_size / target_year  a company quote's stated target only, later than measured_year
                      (a measured row's future_tam is a projection and is never shown)
      growth_pct / growth_window  `_growth_pct(cagr_5yr)`, `_growth_window` of the stored window
      structure / structure_basis  the concentration label ('—' when missing or 'unknown') and
                      what it was measured on
      scope_label     'US' / 'GLOBAL' beside a measured source only (a quote inherited it falsely)
      growth_source   growth_source_label when it names another source than the TAM's
      show_source     False for an unknown basis: its label named retired grounded publishers
      market_label    `market_size_label` ("US industry revenue") or "Market size"
      scope_note      the row's one-line scope (a measured Census row, or a company quote)
      proj_*          the stored projection, measured rows only (`_projection_pair`); the PDF
                      is where its source line lives (the in-app card shows none, owner 10-22)
      is_global       a global row (owner 2026-10-24): the strip and growth cell are the
                      worldwide market's and the source line is its credit alone
    """
    out = dict(md) if isinstance(md, dict) else {}
    basis = _tam_basis(out)
    is_quote = basis == "company_quote"
    legacy = out.get("tam_basis") is None
    quote_raw = out.get("tam_source_quote")
    quote = quote_raw[:200] if isinstance(quote_raw, str) else ""

    if basis == "measured":
        measured_year = _year(out.get("tam_year"))
        if measured_year is None:
            measured_year = _year(out.get("current_year"))
    elif is_quote:
        measured_year = _stated_in(
            _year(out.get("current_year") if legacy else out.get("tam_year")), quote)
    else:
        measured_year = None

    target_year = target_size = None
    if is_quote:
        target_year = _stated_in(
            _year(out.get("future_year") if legacy else out.get("tam_target_year")), quote)
        if target_year is not None and measured_year is not None and target_year <= measured_year:
            target_year = None
        fut = _num(out.get("future_tam"))
        target_size = fut if target_year is not None and fut is not None and fut > 0 else None
        if target_size is None:
            target_year = None

    size = _num(out.get("current_tam"))
    conc = out.get("concentration")
    # iOS `mapConcentration`: `lowercased()`, no trimming, the four structures or "—".
    known_conc = isinstance(conc, str) and conc.lower() in _KNOWN_CONCENTRATIONS
    label = out.get("tam_source_label")
    label = label.strip() if isinstance(label, str) else ""
    growth_label = out.get("growth_source_label")
    growth_label = growth_label.strip() if isinstance(growth_label, str) else ""
    scope = out.get("tam_scope")
    lifecycle = out.get("lifecycle_phase")

    out.update({
        "present": isinstance(md, dict) and bool(md),
        "industry_label": _plain_text(out.get("industry"), 80),
        "basis": basis,
        "is_company_quote": is_quote,
        "market_size": size if size is not None and size > 0 else None,
        "measured_year": measured_year,
        "target_year": target_year,
        "target_size": target_size,
        "growth_pct": _growth_pct(out.get("cagr_5yr")),
        "growth_window": _growth_window(out.get("cagr_start_year"), out.get("cagr_end_year")),
        "structure": conc.lower().capitalize() if known_conc else "—",
        # A string key only: a stored dict or list there is unhashable and failed the whole PDF.
        "structure_basis": (
            _CONCENTRATION_BASIS_NOTE.get(out.get("concentration_basis"), "")
            if known_conc and isinstance(out.get("concentration_basis"), str) else ""
        ),
        "lifecycle": lifecycle.replace("_", " ") if isinstance(lifecycle, str) else "",
        "scope_label": (
            scope.strip().upper() if basis == "measured" and isinstance(scope, str) else ""
        ),
        "growth_source": growth_label if growth_label and growth_label != label else "",
        "show_source": basis != "unknown" and bool(label or (is_quote and quote)),
        # The source line's label as text (the stored `tam_source_label` stays as stored; a
        # True there printed "True" on a company-quote row).
        "source_label": label,
        "source_quote": quote if is_quote else "",
        "market_label": "",          # the app's header, set below (`_tam_header_label`)
        "scope_note": _plain_text(out.get("scope_note"), 160) if basis != "unknown" else "",
        "proj_year": None, "proj_size": None, "proj_target_year": None,
        "proj_target_size": None, "proj_caption": "", "is_global": False,
    })
    if out["scope_note"]:
        out["scope_label"] = ""   # the scope line says it in full
    pair = _projection_pair(out, basis, measured_year)
    if pair is not None:
        out.update(pair)
    elif basis == "measured" and out.get("projection_basis") == _GLOBAL_BASIS:
        # A damaged global row: the measured US value under the legacy header with its US
        # scope label and no scope line — never the world's header over a US figure (iOS does
        # the same: `isBrokenGlobalRow`).
        out["scope_note"] = ""
        out["scope_label"] = scope.strip().upper() if isinstance(scope, str) else ""
    out["market_label"] = _tam_header_label(out, basis)
    # Formatted LAST: a global pair replaces the sizes and the rate above.
    out.update({
        "market_size_label": _fmt_tam(out["market_size"]),
        "target_size_label": _fmt_tam(out["target_size"]),
        "proj_size_label": _fmt_tam(out["proj_size"]),
        "proj_target_size_label": _fmt_tam(out["proj_target_size"]),
        "growth_label": _fmt_industry_growth(out["growth_pct"]),
    })
    return out


def _key_management_lists(key_mgmt: dict) -> tuple[list[dict], list[dict]]:
    """(top holders, officers) as iOS `KeyManagementDTO.init(from:)` reads them: the two lists
    (dict rows only); when BOTH are empty, a pre-split report's single `managers` list, split
    the app's way — `percent_ownership` of 10 or more (a missing figure counts as 0) is a top
    holder, the rest are officers — so a legacy report's people are never dropped."""
    def _rows(value: Any) -> list[dict]:
        return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []

    holders, officers = _rows(key_mgmt.get("top_holders")), _rows(key_mgmt.get("officers"))
    if holders or officers:
        return holders, officers
    legacy = _rows(key_mgmt.get("managers"))
    holders = [m for m in legacy if (_num(m.get("percent_ownership")) or 0.0) >= 10]
    officers = [m for m in legacy if (_num(m.get("percent_ownership")) or 0.0) < 10]
    return holders, officers


def _capital_axis_top(points: list[dict]) -> float:
    """The capital chart's axis top in MILLIONS, as iOS `CapitalAllocationMiniChart.maxBarValue`
    (Capital view): the largest quarter's dividend + buyback × 1.15, never below 1 (million)
    and never below the materiality floor (`SignalOfConfidenceScale.materialityFloor`): a
    quarter's worth of a 1% yield on the MEDIAN finite, positive `market_cap` of the points
    (USD millions; an even count averages the middle two). No usable cap → no floor. So a
    lone $1.47M buyback on a ~$48B company draws the ~1% sliver it is, never a full bar."""
    totals = [(_num(p.get("dividend_amount")) or 0.0) + (_num(p.get("buyback_amount")) or 0.0)
              for p in points if isinstance(p, dict)]
    max_stacked = max(totals, default=0.0)
    caps = sorted(c for c in (_num(p.get("market_cap")) for p in points if isinstance(p, dict))
                  if c is not None and c > 0)
    floor = 0.0
    if caps:
        mid = len(caps) // 2
        median = caps[mid] if len(caps) % 2 else (caps[mid - 1] + caps[mid]) / 2
        floor = median * (1.0 / 100) / 4
        if not math.isfinite(floor):
            floor = 0.0
    top = max(max_stacked * 1.15, 1.0, floor)
    return top if math.isfinite(top) else 1.0


def _share_count_change_known(ca: Any) -> bool:
    """Whether a capital-allocation block's `share_count_change` was MEASURED: the block's
    own `share_count_change_known` when present, else (a report written before the key)
    the SoC summary's rule — at least two points report a share count. As iOS
    (`isShareCountChangeMeasured(points:)`): a PRESENT list, empty included, is counted (an
    empty one carried the 0.0 placeholder, "—"); only a block with no points at all (an older
    report, or a malformed non-list) keeps its figure."""
    if not isinstance(ca, dict) or not ca:
        return True
    flag = ca.get("share_count_change_known")
    if isinstance(flag, bool):
        return flag
    points = ca.get("data_points")
    if isinstance(points, list):
        reported = sum(
            1 for p in points
            if isinstance(p, dict) and (_num(p.get("shares_outstanding")) or 0.0) > 0
        )
        return reported >= 2
    return True


#: Bars drawn before the event that starts the measured move (iOS `PriceActionViewModel`).
_EVENT_LEAD_IN = 3


def _event_window(prices: list, event: Any) -> tuple[list, Optional[int]]:
    """The plotted prices and the event's position in them. The collector keeps at least 30
    days of prices and says where the measured move starts (`event.index`); the chart keeps
    `_EVENT_LEAD_IN` bars before it and marks it, as the app does. No usable index (none, a
    bool, out of range) plots everything, unmarked."""
    index = event.get("index") if isinstance(event, dict) else None
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(prices):
        return prices, None
    start = max(0, index - _EVENT_LEAD_IN)
    if len(prices) - start < 2:
        return prices, index
    return prices[start:], index - start


def _owner_chip_pct(holder: dict) -> Optional[float]:
    """The "N% owner" pill, only from 1%: below that it printed "0% owner" (2026-12-20; the
    same floor as iOS `percentOwnershipLabel`). Over 100 is a corrupt row."""
    pct = _num(holder.get("percent_ownership"))
    return pct if pct is not None and 1.0 <= pct <= 100.0 else None


def _manager_row(manager: dict) -> dict:
    """One Key Management row as the app draws it (`ReportKeyManagementTable.managerRow`), for
    top holders and officers alike: the "N% owner" chip, `KeyManager.ownershipPrimaryText`
    ("7.20% / 12.3M" when there is no chip) and the stored $ value under the shares."""
    chip = _owner_chip_pct(manager)
    pct_label = _fmt_owner_pct(manager.get("percent_owned"))
    value = manager.get("ownership_value")
    return {
        **manager,
        # Text only (the app decodes `String`): a stored None / bool / dict printed its repr.
        "name": _text(manager.get("name")),
        "title": _text(manager.get("title")),
        "chip_pct": chip,
        "pct_owned_label": pct_label,
        "primary_label": signals_fmt.ownership_primary_label(manager, chip, pct_label),
        "value_label": value.strip() if isinstance(value, str) else "",
    }


def _has_congress_rows(congress: Any) -> bool:
    if not isinstance(congress, dict):
        return False
    return bool(congress.get("trades")) or any(
        (_num(congress.get(k)) or 0) > 0 for k in ("num_buyers", "num_sellers")
    )


# ── Typed display values (2026-12-21 crash sweep) ───────────────────────────────────────────
# The app decodes every field it prints as a `String`, an `Int` or a `Double`, so a stored None,
# bool, dict, list or NaN never reaches its screen. The PDF printed their Python reprs ("True",
# "None", "{}", "nan") and crashed on a few (`"%.1f"|format('x')`). Every value the template
# prints is typed here; a value the app could not have decoded prints "" or "—".

# The app's light-mode inks (AppTheme.swift): gain / bullish, loss / bearish, caution (=
# neutral), alertOrange and textSecondary (#4B5563 — the unrated card footer and the Stable
# trend; the PDF's general caption grey #64748B is not the app's token).
_GAIN, _LOSS, _CAUTION, _ALERT_ORANGE, _MUTED_INK = (
    "#0F7A3D", "#CC1F1F", "#9A6100", "#C2410C", "#4B5563")

# Swift's `Int` on iOS is 64-bit: JSONDecoder refuses a number outside it, so the app never
# prints one. A JSONB numeric decodes to an unbounded Python int — "1000…0" (400 digits) printed
# as an analyst count or a fiscal year before this bound.
_INT64_MIN, _INT64_MAX = -(2 ** 63), 2 ** 63 - 1


def _text(v: Any) -> str:
    """A stored text field, stripped; "" for anything that is not a string."""
    return v.strip() if isinstance(v, str) else ""


def _label(v: Any) -> str:
    """A period or axis label: a string (stripped) or a whole number in `Int` range ("2025");
    "" for anything else (a bool, a fraction, NaN, a dict, a 400-digit int)."""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, int) and not isinstance(v, bool) and _INT64_MIN <= v <= _INT64_MAX:
        return str(v)
    return ""


def _whole(v: Any) -> Optional[int]:
    """An `Int` as Swift's JSONDecoder reads one: an int or an integral finite float, inside the
    64-bit range; None for anything else (a bool, 2.5, NaN, a string, 10**400, 1e300)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float):
        if not (math.isfinite(v) and v.is_integer()):
            return None
        v = int(v)
    if isinstance(v, int) and _INT64_MIN <= v <= _INT64_MAX:
        return v
    return None


def _count(v: Any) -> Optional[int]:
    """A count: `_whole` and not negative."""
    n = _whole(v)
    return n if n is not None and n >= 0 else None


def _swift_capitalized(s: str) -> str:
    """Swift `String.capitalized` on a plain word or phrase: each space-separated word's first
    letter upper-cased and the rest lower-cased ("buy" → "Buy", "BUY" → "Buy")."""
    return " ".join(w[:1].upper() + w[1:].lower() for w in s.split(" "))


def _card_label_color(card: dict) -> str:
    """The card footer's ink, iOS `ReportDeepDiveMetricCard.labelColor`: `qualitySentiment`
    (decoded `?? "neutral"`, lower-cased) "negative" → bearish, "positive" → bullish, anything
    else the star colour (`ratingColor`): 4-5 bullish, 3 neutral (caution), 0 or less — or no
    readable rating — textSecondary (no verdict, so no verdict colour), anything else bearish
    (1-2, and a corrupt 6+, as the app's `default:` arm)."""
    sentiment = card.get("quality_sentiment")
    sentiment = sentiment.lower() if isinstance(sentiment, str) else "neutral"
    if sentiment == "negative":
        return _LOSS
    if sentiment == "positive":
        return _GAIN
    stars = _whole(card.get("star_rating"))
    if stars is None or stars <= 0:
        return _MUTED_INK
    if 4 <= stars <= 5:
        return _GAIN
    if stars == 3:
        return _CAUTION
    return _LOSS


def _fundamental_cards(raw: Any) -> list[dict]:
    """`_peer_worded_cards` plus what each card prints, typed: the title, each DICT metric (a
    junk row draws nothing: the app could not decode it) with its value as text, and the
    quality label in the app's footer colour."""
    cards = []
    for card in _peer_worded_cards(raw):
        cards.append({
            **card,
            "title": _text(card.get("title")),
            "metrics": [{**m, "value": _text(m.get("value"))}
                        for m in card["metrics"] if isinstance(m, dict)],
            "quality_label": _text(card.get("quality_label")),
            "foot_color": _card_label_color(card),
        })
    return cards


def _overall_assessment(raw: Any) -> Optional[dict]:
    """The Fundamentals Insight paragraph (`ReportOverallAssessment.text`) and the PDF's
    rating pill, typed. None when there is no text (the app draws an empty paragraph; the PDF
    prints nothing rather than a bare "Overall:"). The pill only when the average is a finite
    number above 0 and both counts are whole numbers — never "nan★" or "None strong"."""
    block = raw if isinstance(raw, dict) else {}
    text = _text(block.get("text"))
    if not text:
        return None
    avg = _num(block.get("average_rating"))
    strong, weak = _count(block.get("strong_count")), _count(block.get("weak_count"))
    pill = ("Avg %.1f★ · %d strong / %d weak" % (avg, strong, weak)
            if avg is not None and avg > 0 and strong is not None and weak is not None else "")
    return {"text": text, "pill": pill}


# iOS `mapCompetitorThreat` (lower-cased, no trimming; anything else is LOW) and
# `CompetitorThreatLevel.rawValue` / `.color`.
_COMPETITOR_THREATS = {"high": ("High", _LOSS), "moderate": ("Moderate", _CAUTION)}


def _competitor_rows(raw: Any) -> list[dict]:
    """The Competitive Landscape rows as the app's `ReportPeerComparisonRow` prints them: dict
    rows only, each a COPY with its name, ticker and "competes in" segment as text, the score
    to one decimal (`String(format: "%.1f")`; "—" when not a finite number) and the app's threat
    word and colour."""
    rows = []
    for c in _as_list(raw):
        if not isinstance(c, dict):
            continue
        score = _num(c.get("competitive_score"))
        threat = c.get("threat_level")
        label, color = _COMPETITOR_THREATS.get(
            threat.lower() if isinstance(threat, str) else "", ("Low", _GAIN))
        rows.append({
            **c,
            "name": _text(c.get("name")),
            "ticker": _text(c.get("ticker")),
            "segment": _text(c.get("segment")),
            "score_label": "%.1f" % score if score is not None else "—",
            "threat_label": label,
            "threat_color": color,
        })
    return rows


def _congress_strip(congress: Any) -> dict:
    """The app's Congress strip (`ReportHiddenMarketSignalsSection`): Buyer(s) and Seller(s) as
    whole counts ("Buyer" for exactly one), Net as `netDirection.capitalized` (green buy, red
    sell, grey otherwise) and the period. A figure the app could not decode prints "—"."""
    c = congress if isinstance(congress, dict) else {}
    buyers, sellers = _count(c.get("num_buyers")), _count(c.get("num_sellers"))
    net = c.get("net_direction")
    net = net if isinstance(net, str) else ""
    return {
        "period": _text(c.get("period")),
        "buyers_word": "Buyer" if buyers == 1 else "Buyers",
        "buyers_label": str(buyers) if buyers is not None else "—",
        "sellers_word": "Seller" if sellers == 1 else "Sellers",
        "sellers_label": str(sellers) if sellers is not None else "—",
        "net_label": _swift_capitalized(net.strip()) or "—",
        "net_color": (signals_fmt.GREEN if net == "buy"
                      else signals_fmt.RED if net == "sell" else signals_fmt.GREY),
    }


# ── Macro risk factors, as the app's section orders and draws them ──────────────────────────
# iOS `mapThreatLevel` (lower-cased; anything else is LOW), `ThreatLevel.numericLevel` and
# `.color` (light hexes: low gain, elevated and high caution, severe alertOrange, critical loss).
_THREAT_RANK = {"low": 1, "elevated": 2, "high": 3, "severe": 4, "critical": 5}
_THREAT_INK = {"low": _GAIN, "elevated": _CAUTION, "high": _CAUTION,
               "severe": _ALERT_ORANGE, "critical": _LOSS}
# iOS `mapRiskTrend` (anything else is Stable) and `RiskTrend.color`.
_RISK_TRENDS = {"improving": ("Improving", _GAIN), "worsening": ("Worsening", _LOSS)}
# iOS `mapMacroCategory` → `MacroRiskCategory.rawValue`. The app draws the category as an ICON
# only; the PDF prints its name instead, for a KNOWN category only — the app's fallback icon
# (Regulation) for an unknown one would be a label nobody measured.
_MACRO_CATEGORY_NAMES = {
    "inflation": "Inflation", "interest_rates": "Interest Rates", "geopolitical": "Geopolitical",
    "currency": "Currency", "regulation": "Regulation", "supply_chain": "Supply Chain",
    "tariffs": "Trade & Tariffs", "energy": "Energy", "recession": "Recession",
    "credit": "Credit", "volatility": "Market Volatility", "market_regime": "Market Volatility",
}


def _threat_level(v: Any) -> str:
    """iOS `mapThreatLevel`, as the lower-case key: an unknown word is "low"."""
    s = v.lower() if isinstance(v, str) else ""
    return s if s in _THREAT_RANK else "low"


def _macro_rows(raw: Any) -> list[dict]:
    """The macro risk cards in the app's order (`ReportMacroGeopoliticalSection.sortedFactors`:
    highest severity first, then highest impact; ties keep the stored order, as the app's
    stable sort does), each a COPY of a dict row with what the app's `ReportRiskFactorCard`
    draws: the title, the trend word in its colour, the description, and the severity as a
    COLOUR only (the app prints no severity word). An impact that is not a number sorts after
    every real one of its severity (the app's decoder would have refused it)."""
    rows = []
    for rf in _as_list(raw):
        if not isinstance(rf, dict):
            continue
        level = _threat_level(rf.get("severity"))
        trend = rf.get("trend")
        trend_label, trend_color = _RISK_TRENDS.get(
            trend.lower() if isinstance(trend, str) else "", ("Stable", _MUTED_INK))
        category = rf.get("category")
        rows.append({
            **rf,
            "title": _text(rf.get("title")),
            "description": _text(rf.get("description")),
            "severity_level": level,
            "severity_color": _THREAT_INK[level],
            "trend_label": trend_label,
            "trend_color": trend_color,
            "category_label": _MACRO_CATEGORY_NAMES.get(
                category.lower() if isinstance(category, str) else "", ""),
        })

    def rank(row: dict) -> tuple[int, float]:
        impact = _num(row.get("impact"))
        return -_THREAT_RANK[row["severity_level"]], -impact if impact is not None else math.inf

    return sorted(rows, key=rank)


def _price_change_label(v: Optional[float]) -> tuple[str, str]:
    """The price card's move as the app prints it (`PriceActionViewModel.formatPercent`,
    `String(format: "%+.1f%%")` on the RAW value: -0.04 is "-0.0%", as in the app) and its ink
    (`changePct >= 0` bullish, else bearish). ("", "") with no move."""
    if v is None:
        return "", ""
    return f"{v:+.1f}%", _GAIN if v >= 0 else _LOSS


def _price_gap_label(gap: Optional[float]) -> str:
    """The hero's "Price vs the estimate" figure as the WHOLE percent the gap line words
    (`CaydexFairValue.formattedGap`: `Int(abs(gap).rounded())`, half away from zero): "+13%"
    beside "Price 13% above the estimate", "0%" beside "in line" — never a one-decimal "+12.5%"
    that disagrees with the words under it. "—" with no gap."""
    if gap is None:
        return "—"
    magnitude = display_score(abs(gap))
    if magnitude is None:
        return "—"
    if magnitude == 0:
        return "0%"
    return f"{'+' if gap > 0 else '-'}{magnitude}%"


def build_context(
    data: dict,
    fair_value_estimate: Optional[float] = None,
) -> dict:
    """Flatten the frozen report JSONB into a flat, template-friendly context and
    pre-render every chart to an SVG string. Tolerant of missing fields."""
    # Kill switch (settings.DCF_ENABLED off): drop a stored Caydex estimate, and on a report BUILT
    # with it the insight that quotes it, before anything below reads the block.
    # Then the read-time display patches (`report_display_patches.apply_display_patches`: the
    # cleaned segment names, the app's factor severity) — the SAME call the app's two stored-
    # report routes make (research.py, ticker_report.py), so the PDF prints what the app shows.
    data = apply_display_patches(strip_caydex_if_disabled(data or {}))
    if not isinstance(data, dict):
        logger.warning("pdf: report data is a %s, not a dict — rendered as an empty report",
                       type(data).__name__)
        data = {}
    # Text only: a stored True / NaN symbol printed "True" / "nan" on the cover and the charts.
    symbol = _text(data.get("symbol")) or _text(data.get("ticker"))

    # ── Headline score ────────────────────────────────────────────────────────
    # The app computes its label from the score and the agent's lens alone
    # (`ReportQualityRating(score:lens:)`); a label stored on the report is never shown there.
    quality = data.get("quality_score")
    if quality is None:
        qr = data.get("quality_rating") or {}
        quality = qr.get("score") if isinstance(qr, dict) else None
    quality = _num(quality) or 0.0
    # The persona, resolved ONCE as the app resolves it (`_app_persona_key`): the agent label
    # and the label's lens both come from it, so they can never name two methods.
    persona_key = _app_persona_key(data.get("agent"))
    quality_label = _quality_profile_label(quality, _LENS_BY_AGENT[persona_key])

    # ── Fair value (hero) ─────────────────────────────────────────────────────
    # The report's price block as the APP reads it: a report stored before change_pct /
    # direction / window_label / tag existed is patched on read (`patch_legacy_price_action`,
    # research.py), so the PDF must patch it too — on a copy, never the stored row.
    price_action = _price_action_for_display(data.get("price_action"), symbol)
    # The price frozen with the report. Shown only above zero, as the app's header does
    # (`ReportHeaderBar`: `currentPrice > 0`): a report whose price read failed stores 0.0,
    # which is "no price", never "$0.00".
    current_price = _num(price_action.get("current_price"))
    if current_price is not None and current_price <= 0:
        current_price = None
    # The hero shows the published Caydex Fair Value Estimate with its range, the refusal the
    # app shows ("Not modelled" + its reason), or nothing. Never an analyst price target
    # (unlicensed FMP data, removed 2026-09-26), and never a bare `fair_value_estimate` (the
    # research_reports column, or the FMP DCF an older report was built with): the app shows
    # neither anywhere in the report, so the cover may not either (`fair_value_estimate` is
    # accepted for the callers' signature and deliberately unused).
    ws_block = data.get("wall_street_consensus")
    ws_block = ws_block if isinstance(ws_block, dict) else {}
    estimate = _published_estimate(ws_block, current_price, symbol)
    # The cover cell is the app's `CaydexFairValueRow` framing (2026-12-22, owner: "match the
    # app"): keyed by the app's title, the RANGE as the headline ("Range: $L – $H") and
    # "Estimate $X" as its middle mark under it — never a bare figure labelled "Fair Value"
    # (a deliberate non-price-target framing). The basis line names the model and keeps the
    # PDF's own disclosure (it travels without the app's sheet): the app's subtitle, verbatim,
    # as section 11's caption says it.
    fair_value_range = ("", "")
    fair_value_estimate_text = ""
    fair_value_range_px = _EST_RANGE_PX
    if estimate["state"] == "ok":
        fair_value = estimate["fair_value"]
        fair_value_range = (f"${estimate['range_low']:,.2f}", f"${estimate['range_high']:,.2f}")
        fair_value_estimate_text = f"Estimate ${fair_value:,.2f}"
        # The app's `lineLimit(1).minimumScaleFactor(0.7)` on the range: 14px, shrunk down to
        # 9.8px so it stays on one line IN DEJAVU SANS (the production font; a Helvetica-sized
        # rule wrapped "$1,234.56 – / $2,345.67" there); past that floor it wraps at its dash.
        fair_value_range_px = round(max(_EST_RANGE_MIN_PX, min(
            _EST_RANGE_PX,
            _EST_RANGE_BUDGET / pdf_charts._est_text_width(estimate["range_text"], 1.0))), 1)
        fair_value_basis = _EST_SUBTITLE
        price_gap_pct = estimate["price_gap_pct"]
        valuation_word = estimate["gap_word"] or "—"
    elif estimate["state"] == "refused":
        fair_value = None
        fair_value_basis = estimate["refusal_reason"]
        price_gap_pct, valuation_word = None, "—"
    else:
        fair_value = None
        fair_value_basis = ""
        price_gap_pct, valuation_word = None, "—"
    # NEUTRAL wording only (hard rule 4, documents/research/dcf-methodology-v2.md §5): the
    # hero used to print Undervalued / Overvalued at a ±1 % gap, in green and red — a verdict
    # on a model number. It now states the gap, in a neutral colour.
    valuation_color = pdf_charts.MUTED
    mos_pct = (
        (fair_value - current_price) / current_price * 100.0
        if price_gap_pct is not None and fair_value and current_price else None
    )
    # The date of the close the price is ("Close · Dec 18, 2026"), as the app's header names it
    # ("Previous Close · Dec 18"); a report without `price_close_date` gets its `live_date`.
    price_close_note = _close_date_note(data.get("price_close_date"), data.get("live_date"))

    # ── Valuation & Institutions (section 09, formerly "Wall Street Consensus") ──
    # The analyst half (ratings, price targets, momentum) is unlicensed FMP data and is gone
    # from the section; it shows the published estimate, the 13F flow and the insight.
    wsc = ws_block
    ws_insight = wsc.get("wall_street_insight")
    ws_insight = ws_insight.strip() if isinstance(ws_insight, str) else ""
    # Only beside the estimate it was written with (same rule as the app and chat).
    if ws_insight and not wall_street_insight_is_for_this_card(wsc):
        ws_insight = ""
    # ... and only beside an estimate the app can SHOW: it draws the insight only when
    # `caydexFairValue` decoded (`ReportConsensusBar.insightSection`), which a malformed or
    # unknown-status block never does.
    if ws_insight and estimate["state"] == "none":
        ws_insight = ""

    # ── Bull / bear thesis ────────────────────────────────────────────────────
    thesis = data.get("core_thesis")
    thesis = thesis if isinstance(thesis, dict) else {}
    # Text points only (the app decodes `[String]`): a stray non-string row is dropped, never
    # printed as its Python repr.
    bull_case = [s for s in _as_list(thesis.get("bull_case")) if isinstance(s, str) and s.strip()]
    bear_case = [s for s in _as_list(thesis.get("bear_case")) if isinstance(s, str) and s.strip()]

    # ── Persona ───────────────────────────────────────────────────────────────
    agent = data.get("agent") or {}
    if isinstance(agent, str):
        agent = {"name": agent}
    elif not isinstance(agent, dict):
        agent = {}
    persona_name = _PERSONA_DISPLAY[persona_key]
    persona_lens = _text(agent.get("tagline")) or _text(agent.get("lens"))

    # ── Section data extraction ───────────────────────────────────────────────
    prices = _as_list(price_action.get("prices"))
    has_price_history = bool(prices)
    if prices and isinstance(prices[0], dict):
        prices = [
            (p.get("price") or p.get("close") or p.get("value")) if isinstance(p, dict) else p
            for p in prices
        ]
    # A point the app's `[Double]` could not hold — NaN, ±inf, an int past the float range
    # (JSONB numeric) — becomes None IN PLACE, so positions stay put: the sparkline skips it and,
    # with a point gone, draws no event marker. It drew "nan" into the line's path, and a huge
    # int failed the whole PDF (OverflowError). A string or bool point was already skipped.
    prices = [
        p if isinstance(p, (int, float)) and not isinstance(p, bool) and _num(p) is not None
        else None
        for p in prices
    ]
    prices, price_event_index = _event_window(prices, price_action.get("event"))
    # With no price history the app prints no window ("No data"), so neither does the PDF; and
    # never a window the report did not measure (the old "12M" default: no stored report ever
    # measured twelve months).
    window_label = price_action.get("window_label")
    window_label = window_label.strip() if isinstance(window_label, str) and has_price_history else ""
    price_change_pct = _num(price_action.get("change_pct")) if has_price_history else None
    # The app's volatility line ("Normal range: ±X% (Y% daily σ)") needs BOTH a band and a σ
    # above zero (`PriceActionViewModel.volatilitySubLabel`). A size-floored tier carries no band
    # (owner, "Hide it when floored"), so σ goes too; the z-score is never shown in the app.
    price_band = _positive(price_action.get("expected_band_pct"))
    price_sigma = _positive(price_action.get("sigma_daily_pct"))
    if price_band is None or price_sigma is None:
        price_band = price_sigma = None
    # The tier the app's BADGE names (its tag), never the tier kept beside a catalyst tag.
    price_tier = _price_badge_tier(price_action)
    price_narrative = price_action.get("narrative")
    price_narrative = price_narrative.strip() if isinstance(price_narrative, str) else ""

    moat = data.get("moat_competition")
    moat = moat if isinstance(moat, dict) else {}
    # COPIES with the pillar name as text (the radar's spoke label and the table's first cell):
    # a stored None / bool / dict name printed "None" / "True" / "{}".
    dims = [{**d, "name": _text(d.get("name"))}
            for d in _as_list(moat.get("dimensions")) if isinstance(d, dict)]
    dim_max = max(
        [_num(d.get("score")) or 0 for d in dims]
        + [_num(d.get("peer_score")) or 0 for d in dims]
        + [0]
    )
    radar_max = 10.0 if 0 < dim_max <= 10 else 100.0
    # No pillar measured (iOS `isMeasured`: no tag or "deterministic" — "ai_legacy", the retired
    # "grounded" and any unknown tag are estimates): the app reads "Moat Not Measured", so the
    # PDF prints no peer figure and no "Peer Avg" for what is the AI's guess or the 5.0
    # placeholder. A company with one measured pillar keeps both, estimates included, as every
    # report does for Switching Costs; there a placeholder peer prints "—" (`_moat_rows`). The
    # rating pill reads the SAME measured set, so the two never disagree.
    moat_rating = _moat_rating(dims)
    moat_not_measured = bool(dims) and not moat_rating["measured"]

    # Revenue engine — the app's card (ReportRevenueEngineSection, 2026-12-21 parity): a header
    # (total and period), and per segment its role, amount, % of total and growth words. Every
    # amount is MILLIONS in the filer's reporting currency ("TWD 3.00T", never "$").
    engine = data.get("revenue_engine")
    engine = engine if isinstance(engine, dict) else {}
    raw_segments = [s for s in _as_list(engine.get("segments")) if isinstance(s, dict)]
    seg_denom = _num(engine.get("total_revenue")) or sum(
        _num(s.get("current_revenue")) or 0.0 for s in raw_segments
    )
    engine_prefix = money_prefix(currency_code(engine.get("reporting_currency")))
    segments = []
    for s in raw_segments:
        # A current amount that is not a number (NaN, a string, a 400-digit int) is UNKNOWN:
        # its amount prints "—" with no share and no growth rate, and it takes no role — never
        # "$0" with a measured-looking "Sharp decline (-100.0% YoY)". The app's decoder refuses
        # such a report outright; every amount it does show that is not finite reads "—"
        # (`formattedEliminations`), and the PDF matches that.
        cur_known = _num(s.get("current_revenue"))
        cur = cur_known if cur_known is not None else 0.0
        prev = _num(s.get("previous_revenue"))
        # The app divides by the ROW's own total (always the engine's on a stored report), and a
        # row total of 0 or less is a 0% share there; only a row with no number at all (older or
        # hand-built data) falls back to the engine's.
        row_total = _num(s.get("total_revenue"))
        denom = row_total if row_total is not None else seg_denom
        rate, growth_text, growth_tone = (
            _segment_growth(cur, prev) if cur_known is not None else (None, "—", "muted"))
        # iOS `revenuePercentage`: 0 unless the total is above zero (a negative stored total
        # printed a sign-flipped share), printed "%.0f%%"; a share that overflows (a denormal
        # total) is "—", and the bar is clamped to 0-100 % (a negative width is no bar).
        pct = cur / denom * 100.0 if denom > 0 else 0.0
        pct_ok = math.isfinite(pct) and cur_known is not None
        segments.append({
            "name": _text(s.get("name")) or "—",
            "current_revenue": cur,
            "revenue_known": cur_known is not None,
            "amount_label": _fmt_engine_millions(cur_known, engine_prefix),
            "pct": pct if pct_ok else 0.0,
            "pct_label": "%.0f%%" % pct if pct_ok else "—",
            "bar_pct": min(max(pct, 0.0), 100.0) if pct_ok else 0.0,
            "growth": rate * 100.0 if rate is not None else None,
            "growth_rate": rate,
            "growth_text": growth_text,
            "growth_tone": growth_tone,
        })
    for seg, role in zip(segments, _segment_roles(segments)):
        seg["role"] = role
    engine_eliminations = _num(engine.get("intersegment_eliminations"))
    engine_total = _num(engine.get("total_revenue"))

    # Forecast timeline chart (gapless annual; fall back to curated projections).
    forecast = data.get("revenue_forecast")
    forecast = forecast if isinstance(forecast, dict) else {}
    # Only dict rows of a LIST count (a stored scalar or a row of junk is no year): the chart and
    # the table below then read the SAME rows, and a timeline of junk falls back to the curated
    # projections in both, never a crash or one empty half.
    annual_rows = [p for p in _as_list(forecast.get("annual_timeline")) if isinstance(p, dict)]
    projection_rows = [p for p in _as_list(forecast.get("projections")) if isinstance(p, dict)]
    timeline = annual_rows or projection_rows
    # Columns are FISCAL years: an off-calendar filer's are "FY2027" (+ months in the table
    # and a caption), as in the app, so Planet Labs' in-progress FY2027 (Feb 2026 – Jan 2027)
    # never reads as a calendar year. Needs `period_end` on every row, so the curated
    # projections and older reports keep bare years.
    fy_off = is_off_calendar_fiscal_year(p.get("period_end") for p in annual_rows)

    def _fy_label(period: Any) -> str:
        # Text or a whole year only (`_label`): a stored True / NaN period printed "True".
        bare = _label(period).replace("FY", "").strip()
        return f"FY{bare}" if fy_off and bare.isdigit() else bare

    # The chart is the app's (2026-12-21 parity, charts group): an annual timeline draws
    # `EarningsTimelineChart` — one column per row whose period is a whole year (`Int(period)`,
    # the rest are dropped), the stored YoY chip over each bar, the EPS line broken over an
    # "N/A" year — and the curated projections draw the legacy `ReportForecastChart`, every EPS
    # point joined and labelled, with the YoY it DERIVES from the previous projection when the
    # row stores none (`TickerReportResponse` mapping). No price line (licence).
    def _swift_int(v: Any) -> Optional[int]:
        """Swift `Int(String)`: an optional sign and ASCII digits, inside Int64; else None."""
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if not isinstance(v, str):
            return None
        digits = v[1:] if v[:1] in ("+", "-") else v
        if not digits or any(c not in "0123456789" for c in digits):
            return None
        n = int(v)
        return n if -(2 ** 63) <= n < 2 ** 63 else None

    def _chart_chip(pct: Any) -> tuple[str, str]:
        """The app's chip, or no chip at all when there is no anchor (never the table's "—")."""
        return ("", "muted") if _num(pct) is None else _yoy_chip(pct)

    timeline_eps_mode = "timeline" if annual_rows else "legacy"
    # The chart's FY prefix is decided over the columns it DRAWS (`isOffCalendarFiscalYear` reads
    # `points`, the whole-year rows), never over a dropped "TTM" row with no period end; the
    # table keeps `fy_off`, decided over every row it prints.
    chart_fy_off = is_off_calendar_fiscal_year(
        p.get("period_end") for p in annual_rows if _swift_int(p.get("period")) is not None)
    timeline_items = []
    # The legacy window's YoY, derived ONCE (`_legacy_projection_yoy`): the chart's chips here
    # and the table's columns below read the same figures (2026-12-21 parity).
    legacy_yoy = _legacy_projection_yoy(projection_rows)
    for idx, p in enumerate(timeline):
        rev = _num(p.get("revenue"))
        eps = _num(p.get("eps"))
        rev_pct = _num(p.get("revenue_yoy_pct"))
        eps_pct = _num(p.get("eps_yoy_pct"))
        eps_label = p.get("eps_label")
        if annual_rows:
            year = _swift_int(p.get("period"))
            if year is None:
                continue
            label = f"FY{year}" if chart_fy_off else str(year)
            eps_shown = isinstance(eps_label, str) and eps_label != "N/A"   # `hasEPS`
        else:
            label = _label(p.get("period"))     # the raw period, as the app's x category
            eps_shown = True
            rev_pct, eps_pct = legacy_yoy[idx]
        rev_text, rev_tone = _chart_chip(rev_pct)
        eps_text, eps_tone = _chart_chip(eps_pct)
        timeline_items.append({
            "label": label,
            "value": rev or 0.0,
            "value_label": p.get("revenue_label") if isinstance(p.get("revenue_label"), str) else "",
            "is_forecast": bool(p.get("is_forecast")),
            "eps": eps,
            "eps_shown": eps_shown,
            "yoy_text": rev_text,
            "yoy_tone": rev_tone,
            "eps_label": eps_label if isinstance(eps_label, str) else "",
            "eps_yoy_text": eps_text,
            "eps_yoy_tone": eps_tone,
        })

    # Growth chart — annual Revenue (absolute bars + YoY% line + sector line),
    # mirroring the app's Growth card. Revenue is the most universal growth series
    # and isn't otherwise charted in the PDF (EPS is covered by the earnings
    # timeline). Sign-aware + nil-safe in the chart helper; "" when <2 points.
    growth_chart = data.get("growth_chart")
    growth_chart = growth_chart if isinstance(growth_chart, dict) else {}
    growth_metric_label = "Revenue"
    growth_items = [{
        # A text or whole-year label only: a stored True / NaN period was drawn under its bar.
        "label": _label(p.get("period")),
        "value": _num(p.get("value")),
        "yoy": _num(p.get("yoy_change_percent")),
        "sector": _num(p.get("sector_average_yoy")),
    } for p in _as_list(growth_chart.get("revenue_annual")) if isinstance(p, dict)]
    # The dashed line is the INDUSTRY median whenever GrowthService found industry cells
    # for this series (`peer_group_levels`), so the legend says which — the app's tab
    # legend and the report sheet already do. No benchmark value on any point → no legend
    # entry at all (the chart draws no line to name). iOS `GrowthSectionData.peerWord`: the
    # per-series level when the payload carries ANY levels; a report frozen before them (no
    # key, None or {}) reads the Growth card's own `peer_group_level` (GrowthChartSheet's
    # `legacyLevel`), so a pre-2026-10-01 industry report says "Industry" there too.
    growth_peer_levels = growth_chart.get("peer_group_levels")
    growth_peer_level = None
    if isinstance(growth_peer_levels, dict) and growth_peer_levels:
        growth_peer_level = growth_peer_levels.get("revenue_annual")
    elif isinstance(data.get("fundamental_metrics"), list):
        for card in data["fundamental_metrics"]:
            if isinstance(card, dict) and card.get("title") == "Growth":
                growth_peer_level = card.get("peer_group_level")
                break
    growth_peer_word = "Industry" if growth_peer_level == "industry" else "Sector"
    # The app's `showsPeerLine`, on the rows the chart DRAWS (a row with no value is skipped by
    # `growth_bars_line`; the app has no such point): the legend item and the peer note read it.
    growth_has_peer = any(
        it["sector"] is not None for it in growth_items if it["value"] is not None)
    # One currency for the chart's axis prefix and its caption, so the two never disagree.
    growth_currency = _growth_currency_code(growth_chart, engine)
    growth_notes = _growth_chart_notes(growth_chart, growth_currency, growth_has_peer)
    # Forecast table: EVERY timeline year, as the app's Earnings Timeline shows them (2026-12-21
    # parity): reported years unmarked with their EPS, forecast years "(est)" with the analysts
    # behind them, YoY as the app's whole-percent chips. Falls back to the curated window when
    # no annual timeline exists. Rows are COPIES (`_forecast_display_row`); off-calendar rows
    # also carry a `period_label` ("FY2027") and their `months` — the frozen report dict is
    # never mutated.
    if annual_rows:
        projections_table = []
        for i, p in enumerate(annual_rows):
            fy_keys = {
                "period_label": _fy_label(p.get("period")),
                "months": fiscal_year_months(
                    p.get("period_end"),
                    annual_rows[i - 1].get("period_end") if i > 0 else None,
                ),
            } if fy_off else {}
            projections_table.append(_forecast_display_row(p, **fy_keys))
    else:
        # The app's legacy chart derives a missing YoY from the previous projection; so does
        # the table, on the copy (never the stored row), so the page never contradicts itself.
        projections_table = [
            _forecast_display_row(p, revenue_yoy_pct=rev_pct, eps_yoy_pct=eps_pct)
            for p, (rev_pct, eps_pct) in zip(projection_rows, legacy_yoy)
        ]
    # iOS (the timeline panel only; the legacy chart names neither): the EPS series is "Adj. EPS"
    # when a reported year is adjusted and differs from GAAP, and the basis note shows only when
    # GAAP years meet consensus years.
    forecast_eps_word = "Adj. EPS" if _shows_adjusted_eps(annual_rows) else "EPS"
    eps_bases = {p.get("eps_basis") for p in annual_rows if isinstance(p.get("eps_basis"), str)}
    forecast_eps_basis_note = (
        "EPS: reported years are GAAP; forecast years are the analyst consensus, usually adjusted."
        if {"gaap", "consensus"} <= eps_bases else ""
    )

    # Insider flow + dilution.
    insider = data.get("insider_data")
    insider = insider if isinstance(insider, dict) else {}
    flow_block = insider.get("insider_flow")
    flow = flow_block.get("flow_data") if isinstance(flow_block, dict) else None
    flow = flow if isinstance(flow, list) else []
    # Millions of shares, scaled to raw like the 13F items: unscaled, a company whose
    # busiest month is under 1M shares drew slivers on a "1 / 0 / 1" axis (2026-12-20).
    insider_flow_items = [{
        "label": _fmt_month_label(f.get("month")),
        "up": (_num(f.get("buy_volume")) or 0.0) * 1e6,
        "down": (_num(f.get("sell_volume")) or 0.0) * 1e6,
    } for f in flow if isinstance(f, dict)]
    cap = insider.get("capital_allocation")
    cap = cap if isinstance(cap, dict) else {}
    ca_points = [p for p in (cap.get("data_points") if isinstance(cap.get("data_points"), list)
                             else []) if isinstance(p, dict)]
    # Capital returned per quarter (dividend + buyback). Amounts are in $millions;
    # scale to raw dollars so the axis formatter renders $M/$B labels.
    ca_capital_items = [{
        "label": _label(p.get("period")),
        "values": [(_num(p.get("dividend_amount")) or 0.0) * 1e6,
                   (_num(p.get("buyback_amount")) or 0.0) * 1e6],
    } for p in ca_points]
    # Shares-outstanding trend (also $millions of shares -> raw count).
    ca_shares_items = [{
        "label": _label(p.get("period")),
        "value": (_num(p.get("shares_outstanding")) or 0.0) * 1e6,
    } for p in ca_points if _num(p.get("shares_outstanding"))]
    # The block's own money prefix (`capital_allocation.reporting_currency`, labelled, never
    # converted): the strip and the chart's axis print the SAME currency. A block without a
    # usable code falls back to the revenue engine's (the statements' currency, the label this
    # chart always had): a report stored before the block carried its code, or built by a
    # collector that never writes it, still labels a TWD filer "TWD", never "$" (review
    # 2026-12-22). Neither code → "$". Amounts in TWO currencies (`currency_mixed` True: a filer
    # under four quarters past a change of reporting currency) print NO symbol ("130B", "0"),
    # beside the app's note, and never the engine's code: it is the OLDER currency for the
    # newest bars (`SignalOfConfidenceFormat.inCurrency(mixed:)`). Only a stored JSON `true`
    # counts, as the app's `currencyMixed ?? false`.
    ca_mixed = cap.get("currency_mixed") is True
    ca_prefix = "" if ca_mixed else money_prefix(
        currency_code(cap.get("reporting_currency"))
        or currency_code(engine.get("reporting_currency")))
    # Recent insider transactions in the app's columns (`ReportInsiderActivityTable`): the
    # signed share change ("-1.23M shares", "+0.20 shares"), the type, the per-share price
    # ("~" when a close stands in for a price the filing did not show) and MM/dd/yyyy dates.
    recent_block = insider.get("recent_transactions")
    recent_tx = signals_fmt.recent_insider_rows(
        recent_block.get("activities") if isinstance(recent_block, dict) else None)
    # No informative trade, count or flow month → the app's one sentence, never a zero table
    # (`hasInsiderActivity`); the sentiment badge only beside real activity.
    insider_view = signals_fmt.insider_activity_view(insider, recent_tx)
    key_mgmt = data.get("key_management")
    key_mgmt = key_mgmt if isinstance(key_mgmt, dict) else {}
    mgmt_holders, mgmt_officers = _key_management_lists(key_mgmt)

    # Hidden signals.
    # A dict only: a truthy stored scalar ("x", 5, [1]) failed the whole PDF at
    # `hidden.get(...)`; it reads as no block, exactly as `present` below does.
    hidden = data.get("hidden_market_signals")
    hidden = hidden if isinstance(hidden, dict) else {}
    # The caller's plan does not include Congress (`report_congress_gate`, owner 2026-12-21):
    # the gate already withheld the block; the section prints the lock line in its place,
    # never a table and never "No congressional activity." (withheld is not absent).
    congress_locked = is_congress_locked(hidden)
    congress = hidden.get("congress") if hidden and not congress_locked else None
    short_int = hidden.get("short_interest") if hidden else None
    # A chamber's feed could not be read for this report. With no rows the section says so,
    # never "No congressional activity."; with rows it says they may be incomplete.
    congress_unavailable = (
        bool(hidden) and not congress_locked and hidden.get("congress_unavailable") is True
    )
    if congress_unavailable and not _has_congress_rows(congress):
        congress = None
    # Congress rows in the app's columns: the signed STOCK Act band, owner, price, MM/dd/yyyy.
    # `congress` is None whenever the plan is locked, so a locked PDF gets no row.
    congress_rows = signals_fmt.congress_trade_rows(
        congress.get("trades") if isinstance(congress, dict) else None)
    # The app draws the populated card only over TRADES (`!congress.trades.isEmpty`); a block
    # with counts and no trade rows gets the empty card ("No congressional trades in the last
    # 12 months.") — never a strip of buyers over nothing (2026-12-21 parity, G4).
    if not congress_rows:
        congress = None
    # Short selling: the app's cells (a whole-percent 3-month change, folded to "0%" inside
    # ±0.5) and its trend rule — a dated point with a share count, 0 kept; fewer than two
    # points is "12-month trend data unavailable", never a one-bar chart.
    si_view = signals_fmt.short_interest_view(short_int)
    # The app's dual-axis trend (`ShortInterestTrendChart`, 2026-12-21 parity, charts group):
    # EXACTLY the trend rule's points, each with its own days to cover (the line's scale), and
    # % of float per million shares (`pctPerM`) so the left axis reads in % ("Short float")
    # when the snapshot carries both figures. Matched to `si_view["trend"]` in order, so the
    # bars can never disagree with the rule; a mismatch drops the days line, never a bar.
    si_points: list[dict] = []
    si_pct_per_m: Optional[float] = None
    if si_view["trend_ok"] and isinstance(short_int, dict):
        si_trend = si_view["trend"]
        for h in _as_list(short_int.get("history")):
            if len(si_points) == len(si_trend):
                break
            want_date, want_shares = si_trend[len(si_points)]
            if (isinstance(h, dict) and h.get("settlement_date") == want_date
                    and _num(h.get("shares_short")) == want_shares):
                si_points.append({"date": want_date, "shares": want_shares,
                                  "dtc": _num(h.get("days_to_cover"))})
        if len(si_points) != len(si_trend):
            logger.warning("pdf: short-interest days line dropped for %s: %d of %d trend "
                           "points matched", symbol or "?", len(si_points), len(si_trend))
            si_points = [{"date": d, "shares": s, "dtc": None} for d, s in si_trend]
        si_pf, si_ss = _num(short_int.get("percent_of_float")), _num(short_int.get("shares_short"))
        if si_pf is not None and si_ss is not None and si_ss > 0 and si_ss / 1e6 > 0:
            per_m = si_pf / (si_ss / 1e6)
            si_pct_per_m = per_m if math.isfinite(per_m) else None

    # Institutions (13F) for section 09: the app's ONE predicate and its NET bars — every
    # quarter of `hedge_fund_smart_money` when any has activity, else the legacy months as
    # buy − sell, else "No recent institutional trading activity." (never the estimated gross
    # split, spread over months, that 13F does not file).
    institutions = signals_fmt.institution_flow(wsc)

    # Source citations → one deduped, numbered list for the end-of-report
    # references. Grounded citations (title/uri/publisher) appear on the Recent
    # Price Movement insight and on web-grounded macro risk factors. Each section
    # keeps the reference numbers of its own citations; numbering follows
    # document order (price section first).
    _src_index: dict[str, int] = {}
    sources_list: list[dict] = []

    def _ref_numbers(items: Any) -> list[int]:
        refs: list[int] = []
        # A list only: a stored scalar (5, True) crashed the whole PDF, and a str or dict was
        # walked character by character / key by key.
        for s in _as_list(items):
            if not isinstance(s, dict):
                continue
            # Text only: a stored True / NaN uri was listed (and linked) as "True" / "nan".
            uri = _text(s.get("uri"))
            if not uri:
                continue
            # A Google Search grounding redirect (reports from before 2026-10-02): the Gemini
            # terms bar redisplaying it, it names google.com (identity rule), and the app shows
            # no citation at all. It gets neither a list row nor an [n] marker.
            if is_grounding_redirect(uri):
                logger.info("pdf: dropped a grounding-redirect citation from %s", symbol or "?")
                continue
            if uri not in _src_index:
                _src_index[uri] = len(sources_list) + 1
                sources_list.append({
                    "n": _src_index[uri],
                    "title": _text(s.get("title")),
                    "uri": uri,
                    "publisher": _text(s.get("publisher")),
                })
            if _src_index[uri] not in refs:
                refs.append(_src_index[uri])
        return sorted(refs)

    # Recent Price Movement (section 01) cites first → low reference numbers.
    price_source_refs = _ref_numbers(price_action.get("sources"))
    macro_block = data.get("macro_data")
    macro_block = macro_block if isinstance(macro_block, dict) else {}
    # In the app's order (`_macro_rows`: severity, then impact) BEFORE the citations are
    # numbered, so the [n] markers still rise down the page.
    macro_risk_factors = [
        {**rf, "source_refs": _ref_numbers(rf.get("sources"))}
        for rf in _macro_rows(macro_block.get("risk_factors"))
    ]

    # ── Charts (pre-rendered SVG) ─────────────────────────────────────────────
    # Statement amounts are in the filer's reporting currency: "TWD 2.2T", never "$2.2T". The
    # growth chart's own code first, then the Revenue Engine's — the code its caption names.
    # Figures in two currencies print no symbol ("2.2T"): any one code, "$" included, would
    # mislabel some bars, and the caption says why.
    amount_prefix = "" if _growth_currency_mixed(growth_chart) else money_prefix(growth_currency)
    # A moat with no measured pillar draws no peer layer at all — neither the outline nor a
    # peer point (commit 1943256e, "the PDF prints no peer figure"). A DELIBERATE divergence
    # from the app, which still draws its dashed "Peer Avg" outline and hollow points there:
    # the PDF travels without the app's "Moat Not Measured" context, so it states no peer
    # figure for what is the AI's guess or the 5.0 placeholder (kept 2026-12-22).
    radar_dims = (
        [{**d, "peer_score": None, "peer_source": None} for d in dims]
        if moat_not_measured else dims
    )
    # What each chart's legend names, read off the SAME inputs the drawing uses, so a legend
    # item never names a mark the chart does not draw (charts group, 2026-12-21).
    chart_legends = {
        # The app's "Not measured" item names the HOLLOW peer point on the 5.0 placeholder.
        "radar_not_measured": pdf_charts.radar_draws_placeholder_peer(radar_dims),
        # "Short float" when the left axis reads in %, else "Short interest"; "Days to cover"
        # only beside a drawn line.
        "short_interest": pdf_charts.short_interest_legend(si_points, si_pct_per_m),
    }
    charts = {
        "gauge": pdf_charts.score_gauge(quality, size=140),
        "sparkline": pdf_charts.price_sparkline(
            prices, width=700, height=120, event_index=price_event_index,
            up=None if price_change_pct is None else price_change_pct >= 0),
        # Revenue bars + the app's EPS line (`timeline_eps_mode`: the annual timeline or the
        # legacy curated window); 174 tall: the two-line chip + value block over each bar and
        # the 20px year strip (`_TL_STRIP`) a loss bar's block needs to clear its year label.
        "earnings_timeline": pdf_charts.bars_actuals_forecast(
            timeline_items, width=700, height=174, eps_mode=timeline_eps_mode),
        "growth": pdf_charts.growth_bars_line(
            growth_items, width=700, height=208, prefix=amount_prefix),
        # Only when a flow month HAS activity (`flowHasActivity`): an explicit
        # `has_activity: false` draws no chart in the app either.
        "insider_flow": pdf_charts.diverging_bars(
            insider_flow_items, width=330, height=118, up_color="#16A34A")
        if insider_view["flow_has_activity"] else "",
        # The app draws the capital chart only with a TREND (`hasTrend`: two quarters or more),
        # its axis never below the materiality floor (`_capital_axis_top`, millions → raw).
        "capital_returned": pdf_charts.axed_bars(
            ca_capital_items, colors=["#93C5FD", "#16A34A"], width=300, height=104, fmt="money",
            prefix=ca_prefix, top=_capital_axis_top(ca_points) * 1e6,
            tick_label=lambda v: signals_fmt.soc_money(v / 1e6, ca_prefix),
        ) if len(ca_points) >= 2 else "",
        # Raw share counts, labelled as the app's CapitalAllocationMiniChart ("1.00B / 1.02B").
        "shares_trend": pdf_charts.axed_line(ca_shares_items, width=300, height=94, fmt="shares")
        if len(ca_points) >= 2 else "",
        # The app's dual-axis trend: shares bars (left axis in % of float when computable) +
        # a days-to-cover line on its own right axis. No price.
        "short_interest": pdf_charts.short_interest_trend(
            si_points, pct_per_m=si_pct_per_m, width=320, height=130)
        if si_view["trend_ok"] else "",
        "radar": pdf_charts.moat_radar(radar_dims, size=210, max_score=radar_max),
        # Net bars: green up for net buying, red down for net selling (`HoldersColors`), on the
        # app's own axis (`ReportConsensusBar`: a nice-number top, five signed ticks in shares).
        "institution_flow": pdf_charts.institution_net_bars(
            institutions["items"], width=330, height=118, up_color=signals_fmt.GREEN,
            down_color=signals_fmt.RED),
    }

    return {
        # ── Cover ──
        # Every cover string is text (`_text`): a stored True / NaN printed "True" / "nan".
        "symbol": symbol or "—",
        "company_name": _text(data.get("company_name")) or "—",
        "exchange": _text(data.get("exchange")),
        "sector": _text(data.get("sector")) or _text(moat.get("industry"))
        or _text(_measured_market_dynamics(moat.get("market_dynamics")).get("industry")),
        "live_date": _text(data.get("live_date")),
        # The topbar's date line, the app header's (`closeDateLabel`): never "Report Date".
        "close_label": _previous_close_label(data.get("price_close_date"), data.get("live_date")),
        "persona_name": persona_name,
        "persona_lens": persona_lens,
        "quality_score": display_score(quality),
        "quality_label": quality_label,
        "fair_value": fair_value,
        # "ok" | "refused" | "none": the hero's estimate cell ("Not modelled" when refused).
        "fair_value_state": estimate["state"],
        # The cell's key: the app's title (`CaydexFairValue.title`), in every state.
        "fair_value_title": _EST_TITLE,
        # Section 11's heading: the app row's full title.
        "fair_value_row_title": _EST_ROW_TITLE,
        # "ok" only: the app's `rowRangeLabel` and `formattedRangeBounds` (each bound kept whole
        # on the page), then `formattedEstimate` ("Estimate $150.00") under it.
        "fair_value_range_label": _EST_RANGE_LABEL if estimate["state"] == "ok" else "",
        "fair_value_range_low": fair_value_range[0],
        "fair_value_range_high": fair_value_range[1],
        "fair_value_range_text": estimate.get("range_text", ""),
        "fair_value_range_px": fair_value_range_px,
        "fair_value_estimate_text": fair_value_estimate_text,
        "fair_value_basis": fair_value_basis,
        # The app's `CaydexFairValue.subtitle`: the cover's basis line ("ok") AND section 11's
        # caption, one source so the PDF never carries two versions of the disclosure.
        "fair_value_subtitle": _EST_SUBTITLE,
        "current_price": current_price,
        "price_close_note": price_close_note,
        # The gap line's context, the app's (`priceContext`): the price is the report's.
        "price_context": _PRICE_CONTEXT,
        "margin_of_safety_pct": mos_pct,
        "price_gap_pct": price_gap_pct,
        # The hero figure as the whole percent its words state ("+13%" over "Price 13% above").
        "price_gap_label": _price_gap_label(price_gap_pct),
        "valuation_word": valuation_word,
        "valuation_color": valuation_color,
        "price_change_pct": price_change_pct,
        # The app's move label and ink (`PriceActionViewModel.formatPercent`): sign and colour
        # from the RAW value, "-0.0%" in red for a -0.04% window, as the app shows it.
        "price_change_label": _price_change_label(price_change_pct)[0],
        "price_change_color": _price_change_label(price_change_pct)[1],
        "window_label": window_label,
        "growth_metric_label": growth_metric_label,
        "growth_peer_word": growth_peer_word,
        "growth_has_peer": growth_has_peer,
        # {lost_data: str ("" = none), after: [str]} — the app's report Growth chart notes.
        "growth_notes": growth_notes,
        "bull_case": bull_case,
        "bear_case": bear_case,
        "exec_summary": _text(data.get("executive_summary_text")),
        # ── Deep-dive sections ──
        "price": {
            "narrative": price_narrative,
            "source_refs": price_source_refs,
            "tier": price_tier,
            # Both or neither (the app's volatility line); the z-score is not shown anywhere.
            "sigma_daily_pct": price_sigma,
            "expected_band_pct": price_band,
            # The app badge's tag when it names a catalyst, never `event.tag` (`_price_catalyst`).
            "catalyst": _price_catalyst(price_action),
            "direction": price_action.get("direction") or "flat",
        },
        "revenue_engine": {
            "segments": segments,
            "total_revenue": _num(engine.get("total_revenue")),
            # Set only for a GROSS segment stack (segments include sales between
            # segments): the shares above are of REPORTED revenue and add past 100%, so
            # the eliminations row is what reconciles them. Positive magnitude, same
            # unit as total_revenue.
            "eliminations_pct": (
                (_num(engine.get("intersegment_eliminations")) / seg_denom * 100.0)
                if seg_denom and _num(engine.get("intersegment_eliminations")) else None
            ),
            "revenue_unit": _text(engine.get("revenue_unit")),
            "period": _text(engine.get("period")),
            "analysis_note": _text(engine.get("analysis_note")),
            # The filer's reporting currency of the segment figures (None when unknown). Every
            # AMOUNT in the section is prefixed through
            # `app.utils.currency.money_prefix(reporting_currency)` — "TWD 2.2T", never "$2.2T"
            # for a non-USD filer (`tests/test_segment_money_currency.py`).
            "reporting_currency": currency_code(engine.get("reporting_currency")),
            # The app's header: a lender's total is its segments' ("Segment Revenue"), not its
            # reported revenue (`gross_reported_revenue` set, JPM).
            "total_label": (
                "Segment Revenue" if _num(engine.get("gross_reported_revenue")) is not None
                else "Total Revenue"
            ),
            "total_revenue_label": _fmt_engine_millions(engine_total, engine_prefix),
            # The app's eliminations line: "-$17.7B" and "-33% of total" (of the REPORTED total).
            "eliminations_label": (
                "-" + _fmt_engine_millions(engine_eliminations, engine_prefix)
                if engine_eliminations is not None and engine_eliminations > 0 else ""
            ),
            "eliminations_pct_label": (
                "-%.0f%%" % (engine_eliminations / engine_total * 100)
                if engine_eliminations is not None and engine_eliminations > 0
                and engine_total is not None and engine_total > 0
                # a denormal total overflows the share: "—", never "-inf%"
                and math.isfinite(engine_eliminations / engine_total * 100) else "—"
            ),
        },
        "fundamentals": {
            # `_peer_worded_cards` + typed title / values and the app's footer ink (`foot_color`).
            "cards": _fundamental_cards(data.get("fundamental_metrics")),
            # {text, pill} or None (`_overall_assessment`): never "Avg nan★" or a crash on a
            # string rating.
            "overall": _overall_assessment(data.get("overall_assessment")),
        },
        "forecast": {
            # 0.0 is the required float's "no rate": "—" here, never a measured flat outlook.
            # A stored span means the rate was MEASURED over those years, so 0.0 is a flat
            # outlook ("+0.0%"); without one (older reports) 0.0 is "no rate" ("—").
            "cagr": _num(forecast.get("cagr")) if _text(forecast.get("cagr_span"))
            else (_num(forecast.get("cagr")) or None),
            "eps_growth": _num(forecast.get("eps_growth")) if _text(forecast.get("eps_growth_span"))
            else (_num(forecast.get("eps_growth")) or None),
            # The fiscal years each rate spans ("FY2025–FY2030E"): a bare "Revenue CAGR" above
            # a table of every forecast year read as covering all of them (2026-11-14).
            "cagr_span": _text(forecast.get("cagr_span")),
            "eps_growth_span": _text(forecast.get("eps_growth_span")),
            # "unknown" = no transcript was read: the app draws no Company Guidance block then
            # (`mapGuidance` → nil), and neither does the PDF — nor the quote, which the app
            # shows only under a measured stance. The badge's ink is the stance's own.
            "management_guidance": _guidance_for_pdf(forecast.get("management_guidance")),
            "guidance_color": _GUIDANCE_INK.get(
                _guidance_for_pdf(forecast.get("management_guidance")), ""),
            "projections": projections_table,
            # Display cells, as the app's `EarningsTrackRecordPoint` writes them (never "+0.0%"
            # on a miss): {period, surprise_text, outcome_class}.
            "track_record": _track_record_cells(forecast.get("earnings_track_record")),
            "beat_summary": _text(forecast.get("beat_summary")),
            "guidance_quote": _text(forecast.get("guidance_quote")),
            "guidance_speaker": _text(forecast.get("guidance_speaker")),
            "guidance_period": _text(forecast.get("guidance_period")),
            # A whole count above zero only (the bar's "N analysts" hint); None hides it.
            "forecast_analyst_count": (
                _count(forecast.get("forecast_analyst_count"))
                if (_count(forecast.get("forecast_analyst_count")) or 0) > 0 else None
            ),
            "insight": _text(forecast.get("insight")),
            # "Fiscal years end in January: FY2027 runs Feb 2026 – Jan 2027." — off-calendar
            # filers only; "" for December filers and timelines without period ends.
            "fiscal_year_note": fiscal_year_note(annual_rows) or "",
            # The app's EPS series name ("Adj. EPS" / "EPS") and its mixed-basis note.
            "eps_word": forecast_eps_word,
            "eps_basis_note": forecast_eps_basis_note,
        },
        "insider": {
            "sentiment": _text(insider.get("sentiment")),
            "timeframe": _text(insider.get("timeframe")),
            "transactions": _as_list(insider.get("transactions")),
            "capital_allocation": cap or None,
            # The share count's measured-or-not rule and the yields' "—" now live in
            # `ca_cells` (`signals_fmt.capital_allocation_cells`), the strip's one reader.
            "recent": recent_tx,
            "ownership_note": _text(insider.get("ownership_note")),
            # The insider fetch FAILED for this report: say so, never a measured "no flow".
            "unavailable": insider.get("unavailable") is True,
            # The app's gate (`hasInsiderActivity`), the header's sentiment badge and the
            # Buys / Sells rows as the app prints them.
            "has_activity": insider_view["has_activity"],
            "sentiment_label": insider_view["sentiment_label"],
            "sentiment_color": insider_view["sentiment_color"],
            "summary_rows": signals_fmt.insider_summary_rows(insider.get("transactions")),
            # Dividend Yield · Buybacks <newest quarter> · Share Count, as the app's strip. ONE
            # measured-or-not rule for the share count: `_share_count_change_known`.
            "ca_cells": signals_fmt.capital_allocation_cells(
                cap, share_known=_share_count_change_known(cap), prefix=ca_prefix),
            # The app's note under the strip (`ReportInsiderSection`, 2026-12-22): why the
            # buyback cell and the chart print amounts with no symbol. "" = no note.
            "ca_currency_note": signals_fmt.MIXED_CURRENCY_NOTE if ca_mixed else "",
        },
        "management": {
            # Both lists as the app draws them (`_manager_row`): the chip, "0.43% / 1.0M" when
            # there is no chip, and the $ value under the shares.
            "top_holders": [_manager_row(h) for h in mgmt_holders],
            "officers": [_manager_row(o) for o in mgmt_officers],
            "ownership_insight": _text(key_mgmt.get("ownership_insight")),
        },
        "hidden": {
            "congress": congress,
            "congress_unavailable": congress_unavailable,
            "congress_locked": congress_locked,
            "congress_lock_line": CONGRESS_LOCKED_LINE if congress_locked else "",
            "short_interest": short_int,
            # The app's congress row columns and short-selling cells / trend rule.
            "congress_rows": congress_rows,
            # The strip above the rows, typed (`_congress_strip`): never "None" buyers.
            "congress_strip": _congress_strip(congress),
            "short_cells": si_view["cells"],
            "short_trend_ok": si_view["trend_ok"],
            "insight": _text(hidden.get("insight")),
            # The app drops the whole module when the report carries no block
            # (`TickerReportView`: `report.hiddenMarketSignals != nil`), so the PDF prints no
            # section either — never a bar over "No hidden-signal data available".
            "present": isinstance(data.get("hidden_market_signals"), dict),
        },
        "moat": {
            "market_dynamics": _measured_market_dynamics(moat.get("market_dynamics")),
            # COPIES with `score_label` / `peer_label` / `peer_placeholder` (`_moat_rows`).
            "dimensions": _moat_rows(dims, moat_not_measured),
            # Typed COPIES of the dict rows (`_competitor_rows`): a non-dict row or a string score
            # failed the whole PDF at `"%.1f"|format(...)`.
            "competitors": _competitor_rows(moat.get("competitors")),
            # "direct" | "threat" | None (reports stored before 2026-10-01, which
            # are threat-ordered) — the template's order note reads None as threat.
            "competitor_order": moat.get("competitor_order"),
            # The app's moat "Insight" (ReportMoatCompetitionSection.durabilityInsight). The
            # separate `competitive_insight` paragraph is never shown in the app, so the PDF
            # does not print it either (it stays here for the report chat's readers).
            "durability_note": _text(moat.get("durability_note")),
            "competitive_insight": _text(moat.get("competitive_insight")),
            "radar_max": radar_max,
            "not_measured": moat_not_measured,
            # The app's chip + driver line, drawn only over a radar (>= 3 pillars).
            "rating": moat_rating if len(dims) >= 3 else None,
            # A peer on the 5.0 placeholder (iOS `peerIsPlaceholder`): the pillar table's
            # "— = no peer figure (not measured)" note. The radar's "Not measured" LEGEND item
            # keys on `chart_legends.radar_not_measured` (the hollow point the radar draws).
            "has_placeholder_peer": (
                not moat_not_measured
                and any(_moat_tag(d, "peer_source") == "baseline" for d in dims)
            ),
        },
        "macro": {
            # "" hides the bar's "Threat: low": nobody measured that level (2026-12-20). Read
            # from the hardened `macro_block`, so a malformed stored block ('oops', a list)
            # degrades to no hint instead of failing the whole PDF. A stored word is the app's
            # (`mapThreatLevel`: lower-cased, an unknown word such as "moderate" is LOW).
            "overall_threat_level": (
                "" if macro_level_unmeasured(macro_block)
                else (
                    _threat_level(macro_block.get("overall_threat_level"))
                    if _text(macro_block.get("overall_threat_level")) else ""
                )
            ),
            # The app's "THREAT LEVEL · Not measured" row (ReportMacroData.levelMeasured is
            # this rule negated): the section bar prints "Threat: not measured" (2026-12-21).
            "level_unmeasured": macro_level_unmeasured(macro_block),
            # No headline, ever (2026-12-21): the app draws none ("the old AI headline was
            # redundant", ReportMacroGeopoliticalSection) — not even the "Macro data unavailable
            # …" disclosure of an unmeasured level, which the app states as "THREAT LEVEL · Not
            # measured" and the brief below ("unknown rather than benign"); the PDF's bar says
            # "Threat: not measured" and prints the same brief.
            "intelligence_brief": _text(macro_block.get("intelligence_brief")),
            "risk_factors": macro_risk_factors,
        },
        "sources": sources_list,
        "wall_street": {
            "estimate": estimate,
            "insight": ws_insight,
        },
        # Section 09's Institutions (13F): `has_data` is the app's predicate (`hasInstitutionalData`)
        # and `badge` its "Net Informative Flow" line (None without a smart-money total).
        "institutions": {"has_data": institutions["has_data"], "badge": institutions["badge"]},
        # Dict rows only (the app decodes objects), each a COPY with its severity mapped as iOS
        # maps it (`_factor_rows`).
        "factors": _factor_rows(data.get("critical_factors")),
        "charts": charts,
        "chart_legends": chart_legends,
        # The fallback must carry the AI-inaccuracy caveat, not just "not investment advice".
        # A PDF is the one surface that LEAVES the app — it gets shared, saved and read months
        # later with no UI around it — and this branch fires exactly when `disclaimer_text` is
        # missing from the report row, i.e. when the agent's own disclaimer never made it in.
        # Every other copy in the product says AI output may be wrong; this one silently did
        # not, which made the most portable artifact the least qualified one.
        "disclaimer": _text(data.get("disclaimer_text"))
        or "Generated by Cay AI for educational purposes only. Not investment advice. "
        "AI-generated content may be inaccurate — always do your own research and consult a "
        "qualified financial advisor. Data reflects a point-in-time snapshot.",
    }


def _app_persona_key(agent: Any) -> str:
    """The persona key of the report's `agent`, as the app reads it:
    `ReportAgentPersona(agentTag:) ?? .buffett` (iOS TickerReportResponse `toTickerReportData`).

    A STRING agent goes through the app's CLOSED tag table only — at most 64 code points, then
    trimmed and lower-cased, the five tags and the legacy "dalio" (`AGENT_TAG_TO_KEY` +
    `LEGACY_AGENT_TAGS`, which `test_ios_report_chat_agent_mode.py` pins equal to the iOS
    table). Anything else — an unknown tag, "", a persona key such as "cathie_wood", a
    pre-rename name such as "Warren Buffett" — is the app's display default, the Quality
    method. A non-string agent (a dict the app cannot even decode) is read through
    `_persona_display`'s label, and an unknown one takes the same default, so the agent label
    and the quality label's lens always name ONE method."""
    from app.services.agents.persona_config import (  # noqa: PLC0415 — avoid import cycle
        AGENT_TAG_TO_KEY,
        LEGACY_AGENT_TAGS,
    )

    if isinstance(agent, str):
        if len(agent) <= 64:
            tag = agent.strip().lower()
            key = AGENT_TAG_TO_KEY.get(tag) or LEGACY_AGENT_TAGS.get(tag)
            if key in _PERSONA_DISPLAY and key in _LENS_BY_AGENT:
                return key
        return _APP_DEFAULT_PERSONA
    if isinstance(agent, dict) and agent:
        label = _persona_display(agent)
        for key, key_label in _AGENT_LABEL_BY_KEY.items():
            if key_label == label:
                return key
    return _APP_DEFAULT_PERSONA


#: `toTickerReportData`'s `?? .buffett`: the method an unknown agent is displayed under.
_APP_DEFAULT_PERSONA = "warren_buffett"


def _agent_labels_by_key() -> dict[str, str]:
    from app.services.agents.persona_config import PERSONA_KEYS  # noqa: PLC0415

    return {key: _PERSONA_DISPLAY[key] for key in PERSONA_KEYS}


_AGENT_LABEL_BY_KEY: dict[str, str] = _agent_labels_by_key()


# agent tag / persona key → lens word, mirroring iOS QualityBand.profileLabel.
_LENS_BY_AGENT = {
    "buffett": "Value", "warren_buffett": "Value",
    "ackman": "Value", "bill_ackman": "Value", "dalio": "Value",  # legacy dalio → ackman
    "wood": "Growth", "cathie_wood": "Growth",
    "lynch": "GARP", "peter_lynch": "GARP",
    "burry": "Contrarian", "michael_burry": "Contrarian",
}


def _quality_profile_label(score: float, lens: str = "") -> str:
    """Persona-aware headline label matching the iOS QualityBand gauge cutoffs
    (80/65/48/33) and the "<adjective> <lens> Profile" wording, so the downloaded
    PDF and the in-app gauge never disagree (and the PDF doesn't reintroduce the
    "Quality Business" phrasing the iOS reframe dropped). Empty lens → legacy wording.

    The band is `pdf_charts.quality_band` — the app's `QualityBand.forScore` of the DISPLAYED
    score, the same reading the gauge's arc hue takes — so the label and the arc can never sit
    in different bands. A score that is not a finite number reads as the lowest band.
    """
    adj = _BAND_ADJECTIVE[pdf_charts.quality_band(score) or "distressed"]
    return f"{adj} {lens} Profile" if lens else f"{adj} Quality Business"


# `QualityBand.profileLabel`'s adjectives (iOS Models/TickerReportModels.swift).
_BAND_ADJECTIVE = {
    "excellent": "Excellent", "strong": "Strong", "fair": "Fair", "weak": "Weak",
    "distressed": "Poor",
}


def render_html(context: dict) -> str:
    """Render the Jinja2 template to an HTML string."""
    return _env().get_template("report.html").render(**context)


def render_pdf_bytes(html: str) -> bytes:
    """Render HTML -> PDF via WeasyPrint. Imported lazily so a missing native lib
    is a caught failure, not an import-time boot crash; through ``load_weasyprint`` so the
    import never leaves Pillow accepting truncated images process-wide."""
    from app.utils.weasyprint_loader import load_weasyprint  # noqa: PLC0415 — lazy, as above

    return load_weasyprint().HTML(string=html, base_url=str(_TEMPLATE_DIR)).write_pdf()


# ── Stored files, the render version and the ONE render pool ──────────────────────────────
#
# Storage plumbing and the executor, not output. The render fingerprint
# (tests/test_report_pdf_lifecycle_2026_12_21.py, `_FINGERPRINT_FILES`) hashes this module
# WITHOUT the storage names below (the render path `_render_report_pdf_sync` / `_render_in_pool`
# / `render_report_pdf` IS hashed), plus the template (comments stripped), `pdf_charts`,
# `pdf_signals_format`, `report_display_patches` and the modules `build_context` imports at the
# top (app.utils.*, `dcf_report_gate`, the two names from `report_congress_gate`). Its scope is
# that list: a function-level lazy import (persona_config, moat_scoring_service, …) is not
# hashed, so a change there that alters what a PDF prints needs a bump by hand.

#: The version of what a STORED PDF prints. Bump it with every change to a render's output
#: (the fingerprinted files above) — the fingerprint test fails until you do. A stored file at any
#: other version's key is re-rendered on its next open (`GET /research/reports/{id}/pdf`), so a
#: fix reaches PDFs rendered before it. Version 1 = the unversioned `reports/<user>/<report>.pdf`:
#: every file stored before the 2026-12-22 deploy of these keys, and a guest's file relocated at
#: a claim (`users._relocate_claimed_report_pdfs`, whose render version is unknown). No DCF state
#: in the key: a `DCF_ENABLED` flip alone re-renders nothing.
PDF_RENDER_VERSION = 3


def stored_pdf_path(user_id: str, report_id: str) -> str:
    """The Storage key of a report's stored PDF at the CURRENT render version. It stays under
    `reports/<user_id>/`, the one prefix account deletion purges (`users._purge_research_pdfs`)."""
    return f"reports/{user_id}/{report_id}.r{PDF_RENDER_VERSION}.pdf"


def is_current_pdf_path(path: Any, user_id: str, report_id: str) -> bool:
    """True only for the current version's key of THIS user's report. The unversioned v1 key,
    an older version, a guest-era key or a non-string are all stale."""
    return isinstance(path, str) and path == stored_pdf_path(user_id, report_id)


def is_report_pdf_object(path: Any, report_id: Any) -> bool:
    """A key that can only be THIS report's PDF, under whichever owner prefix it was stamped:
    exactly `reports/<owner>/<report_id>.<…>.pdf` — three segments, no `..`, no empty segment.
    Report ids are server-minted UUIDs, so the file name alone names the report. A guest-era
    key (`reports/<install bucket>/<id>.pdf`, kept by the guest claim when Storage refused both
    its move and its removal) is one; another report's key or a malformed one never is."""
    if not (isinstance(path, str) and isinstance(report_id, str)) or not report_id:
        return False
    parts = path.split("/")
    return (
        len(parts) == 3
        and ".." not in parts
        and "" not in parts
        and parts[0] == "reports"
        and parts[2].startswith(f"{report_id}.")
        and parts[2].endswith(".pdf")
    )


def is_removable_pdf_path(path: Any, user_id: Any, report_id: Any) -> bool:
    """A stored key the server may delete for this report: exactly
    `reports/<user_id>/<report_id>.<…>.pdf` — three segments, no `..`, no empty segment — so a
    cleanup never reaches another user's or another report's object."""
    if not (isinstance(user_id, str) and user_id) or not is_report_pdf_object(path, report_id):
        return False
    return path.split("/")[1] == user_id


class StoredPdf(NamedTuple):
    """What `generate_and_store_pdf` stored: the object key and the bytes it holds."""

    path: str
    content: bytes


# EVERY render — the stored file's and a locked plan's on-request copy — runs in these TWO
# threads: never on the event loop, never on the default executor that every sync Supabase call
# shares (`asyncio.to_thread`), and never more than two WeasyPrint renders at once (six
# concurrent renders crashed the process in the 2026-12-21 repro). Threads start on first use.
_RENDER_THREADS = 2
_render_executor = ThreadPoolExecutor(
    max_workers=_RENDER_THREADS, thread_name_prefix="pdf-render",
)


def _render_report_pdf_sync(ticker_report_data: dict, fair_value_estimate: Optional[float]) -> bytes:
    # The three steps by their module-level names, read at call time.
    return render_pdf_bytes(render_html(build_context(ticker_report_data, fair_value_estimate)))


async def _render_in_pool(ticker_report_data: dict, fair_value_estimate: Optional[float]) -> bytes:
    """build_context -> render_html -> render_pdf_bytes, all in ONE `_render_executor` thread,
    with the caller's context copied (as `asyncio.to_thread` does). A cancelled caller stops
    waiting; its thread still finishes the render (a thread cannot be interrupted), so the pool
    stays bounded at two either way."""
    ctx = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(
        _render_executor,
        functools.partial(ctx.run, _render_report_pdf_sync, ticker_report_data, fair_value_estimate),
    )


async def render_report_pdf(
    ticker_report_data: dict, fair_value_estimate: Optional[float],
) -> bytes:
    """Build -> render, NOT stored: the PDF bytes of ``ticker_report_data`` as given.

    For a PDF that must never be kept — a plan without Congress gets one rendered on request
    from its gated report (`report_congress_gate`), while the stored file stays the full render
    (`generate_and_store_pdf`). Runs in the shared two-thread `_render_executor`."""
    return await _render_in_pool(ticker_report_data, fair_value_estimate)


async def generate_and_store_pdf(
    report_id: str,
    ticker_report_data: dict,
    fair_value_estimate: Optional[float],
    user_id: str,
    *,
    supabase: Any = None,
) -> StoredPdf:
    """Build -> render -> upload to `stored_pdf_path` (the current render version). Returns
    the key and the bytes; the CALLER writes the row (`research._store_report_pdf`).

    The render runs in `_render_executor`, the sync upload in ``asyncio.to_thread``.
    ``supabase``: the client to upload with (default `get_supabase()`)."""
    pdf_bytes = await _render_in_pool(ticker_report_data, fair_value_estimate)
    path = stored_pdf_path(user_id, report_id)

    def _upload() -> None:
        from app.database import get_supabase

        client = supabase if supabase is not None else get_supabase()
        client.storage.from_(_BUCKET).upload(
            path,
            pdf_bytes,
            {"content-type": "application/pdf", "upsert": "true"},
        )

    await asyncio.to_thread(_upload)
    logger.info(
        "Stored detailed-analysis PDF at %s (%d bytes, render v%d) for report_id=%s user=%s",
        path, len(pdf_bytes), PDF_RENDER_VERSION, report_id, user_id,
    )
    return StoredPdf(path, pdf_bytes)


async def remove_stored_pdf(
    supabase: Any, path: Any, *, user_id: str, report_id: str, step: str,
    named_by_row: bool = False,
) -> bool:
    """Best-effort delete of ONE stored PDF of this report. Never raises: a refusal or a
    Storage failure is logged with its context and answers False.

    By default only `is_removable_pdf_path` (this report's object under `reports/<user_id>/`).
    ``named_by_row=True``: ``path`` is the report row's OWN `pdf_path` (the file a new render
    just replaced), so this report's object under ANY owner prefix (`is_report_pdf_object`) —
    the row is the proof it is this report's, and once the row names the new file it is the
    only handle left on a guest-era object outside the account's deletion prefix."""
    allowed = (is_report_pdf_object(path, report_id) if named_by_row
               else is_removable_pdf_path(path, user_id, report_id))
    if not allowed:
        logger.warning(
            "Report PDF cleanup refused: %r is not report_id=%s's object%s (step=%s) — left "
            "in place",
            path, report_id, "" if named_by_row else f" under reports/{user_id}/", step,
        )
        return False
    try:
        await asyncio.to_thread(supabase.storage.from_(_BUCKET).remove, [path])
    except Exception as e:  # noqa: BLE001 — best-effort, logged below
        logger.warning(
            "Report PDF cleanup failed: path=%s report_id=%s user=%s step=%s (%s: %s) — the "
            "object stays in place",
            path, report_id, user_id, step, type(e).__name__, e,
        )
        return False
    logger.info(
        "Report PDF cleanup: removed %s for report_id=%s user=%s (step=%s)",
        path, report_id, user_id, step,
    )
    return True
