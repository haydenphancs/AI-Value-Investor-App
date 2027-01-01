"""
ChatContextResolver — turns {context_type, reference_id} into a compact,
token-budgeted grounding block for the Cay AI chat prompt.

The iOS client sends only the screen type + a reference id (a ticker,
"TICKER|persona", an article slug, a book curriculum order, ...). This resolver
fetches the ALREADY-CACHED data for that screen from the existing service layer
and returns a text block that ``chat_service`` injects into the Gemini system
instruction, so iOS stops shipping big raw context strings.

Grounding strategy — "prune-then-dump" (one generic serializer, not per-field
curation): a short curated LEAD guarantees the highest-value facts survive the
cap, then ``_flatten_for_grounding`` dumps the WHOLE payload the resolver already
holds (a cached report dict / a Pydantic ``model_dump`` / a bundled article dict)
as compact ``key: value`` text — MINUS the heavy non-semantic keys a text model
can't use (price/chart float series, audio read-along timing arrays, gradients,
urls, embeddings). This grounds the chat on ~all of the screen's data, auto-picks
up new fields, and stays cheap because ``_DUMP_CAP`` bounds every block.

Contract:
  * Never recomputes — only reads existing caches / bundled content.
  * Never raises — any miss / failure degrades to the client-provided context
    (or ``None``) with a ``logger.warning``, so a chat can always proceed.

STOCK is intentionally a no-op here: ``chat_service`` already enriches stock
chats from ``stock_id`` (profit / snapshot / company-profile summaries) + the
iOS current-tab context, so the resolver defers to that path.
"""

import asyncio
import logging
import math
import re
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional, Tuple

# A leaf module (stdlib only): the one rule for naming a metric's peer group to a model.
from app.utils.peer_wording import peer_worded_metric_name
from app.utils.currency import currency_code
from app.utils.display_score import display_score
# Also a leaf module: a stored card's yield reaches the model only beside the P/E it inverts.
from app.utils.earnings_yield import without_unpaired_yield
from app.utils.macro_threat import macro_level_unmeasured
# A leaf too (entitlements only): the report's Congress block as the caller's plan may see it.
from app.services.pdf_signals_format import flow_row_has_activity
from app.services.report_congress_gate import (
    CONGRESS_LOCKED_LINE,
    LOCK_KEYS as _CONGRESS_LOCK_KEYS,
    gate_report_congress,
    is_congress_locked,
)

logger = logging.getLogger(__name__)


def _log_ref(value: Any, cap: int) -> str:
    """A client-chosen field as it may appear in a log line: bounded and rendered with
    `%r` by the caller, so a newline or a 1 MB string cannot forge a second record or
    flood the log (S03-7). The schema caps these at 64 / 256 chars too; this is the
    belt for any path that reaches the resolver without going through it."""
    text = "" if value is None else str(value)
    return text if len(text) <= cap else text[:cap] + "…"

# Hard bound on how long a single context resolve may take. Cache-only reads
# (report / money-moves) finish well under this; the ETF/CRYPTO/INDEX services
# fall through to a cold recompute — this ceiling stops that from stalling the
# FIRST streamed token; on timeout the chat proceeds ungrounded (never blocked).
_RESOLVE_TIMEOUT_SECONDS = 4.0

# ── Grounding caps ──────────────────────────────────────────────────
_MAX_REPORT_SUMMARY = 800   # executive-summary portion of the report lead
_MAX_REPORT_MODULE = 280    # the price-move narrative / commodity blurb in a lead
_MAX_REPORT_THESIS = 600    # each of the bull / bear case lines in the report lead
_DUMP_CAP = 2800            # the flattened-payload portion (per screen). Lead adds ~0.2–1.2k on top.
# The TICKER_REPORT dump, flattened in FAIR mode (every section gets a share). It carries the
# NARRATIVES only since 2026-10-08: the figures it used to hold (moat pillars, segments,
# fundamentals cards, officers, the forecast, the fair value) moved to the figures lead
# (`_report_figures_lead`, `_REPORT_FIGURES_LEAD_CAP`), so 3000 (down from 3600) still gives each
# narrative section its line. The report lead (summary, thesis, competitors) adds ~2k on top and
# the figures lead up to 3.2k more (`_REPORT_FIGURES_LEAD_CAP`).
_REPORT_DUMP_CAP = 3000
_STR_CAP = 400              # any single string field is trimmed to this in the dump
# The COMMODITY screen's own figures, read only when the app sent none. Inside the resolve
# ceiling, so a cold build costs the figures, never the bundled profile.
_COMMODITY_DETAIL_TIMEOUT_SECONDS = 3.0
# What the app said about the open News / Analysis tab (headlines, the technical signal). It is
# taken OUT of `_DUMP_CAP`, never added on top of it.
_TAB_EXCERPT_CAP = 900
_TAB_HEADLINES_MAX = 5
_TAB_HEADLINE_CAP = 160
# Fair mode never cuts a string to fewer than this many characters: a 12-char stub of a
# narrative is noise, so the line is dropped instead.
_MIN_CUT_CHARS = 40

# ── Competitor lead (TICKER_REPORT) ──
# Duplicated on purpose — importing the collector here would pull the whole report
# pipeline (and its FMP client) into every chat turn. Pinned equal to the collector's
# `_THREAT_HIGH_THRESHOLD` / `_THREAT_LOW_THRESHOLD` by tests/test_chat_context_resolver.py.
# The segment cap is the one the collector wrote "competes in" segments under (48) until
# the grounded research list was retired (2026-10-02); only stored reports carry one now.
_COMPETITOR_SEGMENT_CAP = 48
_COMPETITOR_NAME_CAP = 80
_COMPETITOR_LEAD_MAX_ROWS = 7
_THREAT_HIGH_AT = 7.0
_THREAT_LOW_AT = 3.0
_REPORT_DATE_CAP = 40

# Keys dropped ANYWHERE in the payload during the dump — heavy, non-semantic data
# a text model can't use (measured: 48–84% of a raw payload). Compared case-
# insensitively, so both snake_case (`chart_data`) and camelCase (`readAlong`,
# `heroGradientColors`, `audioUrl`) forms match.
_DROP_KEYS = frozenset({
    # numeric / chart / price series (raw coordinates)
    "chart_data", "prices", "recent_prices", "recent_price_dates", "timeline_prices",
    "hedge_fund_price_data", "hedge_fund_flow_data", "data_points", "history",
    "dividend_history", "dividends", "growth_chart", "profit_power", "earnings_track_record",
    "news_articles", "news",
    # report per-metric frozen history + forecast/insider series (chart data that would otherwise
    # eat the dump budget EARLY — fundamental_metrics sits before the narrative modules — and starve
    # the moat/revenue/Wall-Street/macro insights out of the block). The metric name+value survive.
    "annual_history", "quarterly_history", "sector_annual_history", "sector_quarterly_history",
    "annual_timeline", "projections", "insider_flow",
    # audio read-along timing arrays + UI cosmetics
    "readalong", "readalongwords", "itemsreadalong", "herogradientcolors",
    "audiourl", "imageurl", "videourl", "logo_url", "logourl", "icon", "heroimage",
    "website", "whitepaper", "url", "uri", "source_url", "sourceurl",
    # embeddings / bulky source lists
    "embedding", "query_embedding", "sources",
})

# Keys dropped ONLY as direct children of one top-level section — never globally, because the
# same flattener serves every screen and these names are generic (`rating`, `target_price` may be
# real, licensed data elsewhere). The report's "Wall Street Consensus" section became
# "Valuation & Institutions" (2026-09-26): its analyst half — rating, price targets, rating
# distribution, momentum — is unlicensed FMP data the user no longer sees, and
# `valuation_status` / `discount_percent` / `dcf_measured` are the verdict-shaped FMP-DCF
# leftovers. The dump is presented to the model as "data the user can see", so none of it may
# reach it. Direct children only: the published estimate below it carries `analyst_years` (an
# assumption, kept). Compared case-insensitively: exact names, then name prefixes.
_SECTION_DROP_KEYS: Dict[str, Tuple[frozenset, Tuple[str, ...]]] = {
    "wall_street_consensus": (
        frozenset({"rating", "target_price", "low_target", "high_target",
                   "valuation_status", "discount_percent", "dcf_measured",
                   # the vendor stamp (the model must not name a data vendor), and the
                   # analyst-card insight's pre-rename key
                   "dcf_source", "hedge_fund_note"}),
        ("analyst_", "momentum_"),
    ),
    # The competitor rows reach the model through the report lead (`_competitor_lead`),
    # which states what their ORDER means. Dumped again here they carried
    # `market_share_percent: 0` (a back-compat placeholder iOS does not render) and no
    # order semantics at all.
    "moat_competition": (frozenset({"competitors"}), ()),
}
_NO_SECTION_DROP: Tuple[frozenset, Tuple[str, ...]] = (frozenset(), ())

# Keys dropped at ANY depth inside one top-level section (the direct-children list above
# cannot reach them). The TAM card's source label / quote name a data vendor, and the
# model must not name one. A moat pillar's `drivers` (per-metric focal values, sector
# medians, sub-scores) and `confidence` are on no screen — iOS `MoatDimensionDTO` decodes
# name / score / peer_score / source only, and the PDF renders neither — yet `drivers` was
# most of the moat's lines (~6 per metric, ~3 metrics a pillar): with the pillars ahead of
# `competitive_insight`, it would wall off every later pillar, the insight and the market.
_SECTION_DEEP_DROP_KEYS: Dict[str, frozenset] = {
    "moat_competition": frozenset({"tam_source_label", "tam_source_quote",
                                   # the growth rate's source label names the same vendors
                                   # (2026-10-22) — dropped for the same reason
                                   "growth_source_label",
                                   # the projection's source label and basis name the
                                   # agencies too (2026-10-22); its figures stay
                                   "projection_source_label", "projection_basis",
                                   "drivers", "confidence"}),
}
_NO_DEEP_DROP: frozenset = frozenset()

# Line kinds the fair flattener budgets differently: a TEXT value may be shortened on a
# word boundary (`_cap`); a NUM value is never cut — a cut "180.25" reads "18" — so it is
# dropped when it does not fit; a LIST value is cut only between elements.
_LINE_TEXT, _LINE_NUM, _LINE_LIST = "text", "num", "list"

# A reference_id built from EITHER form ("AAPL|buffett" or "AAPL|warren_buffett") resolves to
# the same cache row through the SHARED `persona_config.AGENT_TAG_TO_KEY` (imported where it is
# used: `app.services.agents` imports the research agent). This module kept a private copy of
# that map until 2026-10-02. The shared map holds CURRENT tags only: a legacy `dalio` reference
# must miss the cache rather than ground an old chat on today's Activist report.
_DEFAULT_PERSONA = "warren_buffett"

# Top-level report keys the TICKER_REPORT dump never walks: the lead's own keys, the disclaimer,
# and the internal scoring inputs.
_REPORT_SKIP_TOP: Tuple[str, ...] = (
    "symbol", "company_name", "exchange", "agent", "quality_score",
    "live_date", "price_close_date", "price_action", "executive_summary_text",
    "disclaimer_text", "core_thesis",   # core_thesis: in the lead
    "fundamental_metrics",              # the cards: in the figures lead (2026-10-08)
    # Internal scoring inputs, never sent to iOS: they carry the analyst rating/target (or the
    # estimate re-labelled "price_target") and a "deep_undervalued" valuation status.
    "_scoring_inputs", "key_vitals",
)

# TICKER_REPORT dump order (fair mode — every present section gets a share). The moat sits
# early: it is what "who are the competitors / how wide is the moat" questions need.
_REPORT_PRIORITY: Tuple[str, ...] = (
    "overall_assessment", "moat_competition", "revenue_engine",
    "revenue_forecast", "wall_street_consensus", "critical_factors", "key_management",
    "insider_data", "hidden_market_signals", "macro_data",
)
# Inside a dict, these children lead (then scalars before containers): the narrative or the
# headline figure a question is usually about, before the bulky per-metric arrays. Keyed by
# DOTTED PATH at any depth, a list item written `[*]` ("a.b[*]" = every item of a.b). A report
# read from JSONB stores keys shortest-first, and pass 2 hands a section only 2-3 lines — so
# without an entry, `caydex_fair_value.beta` and `.as_of` led and the estimate itself
# (`fair_value`) never reached the model, and ten `market_dynamics` scalars kept every moat
# pillar score out. Unlisted children keep payload order after the listed ones.
# The moat's pillar scores lead its one-sentence `competitive_insight`: on a full report the
# section gets the durability note plus ~2 lines, the insight's subject (the rivals) is in
# the lead's competitor list, and the durability note already says which rival threatens most.
# Since 2026-10-08 the TICKER_REPORT resolver takes the pillars and the estimate out of the dump
# (`_without_lead_figures`: they ride in the figures lead, labelled); their entries stay so a
# direct flatten of a report still leads with the headline figure, as the tests pin.
_REPORT_CHILD_PRIORITY: Dict[str, Tuple[str, ...]] = {
    "moat_competition": ("durability_note", "dimensions", "competitive_insight", "market_dynamics"),
    "moat_competition.dimensions[*]": ("name", "score", "peer_score", "source"),
    "wall_street_consensus": ("wall_street_insight", "caydex_fair_value", "current_price",
                              "hedge_fund_smart_money"),
    # A refusal has no fair_value / range (None is skipped), so its reason leads instead.
    "wall_street_consensus.caydex_fair_value": (
        "fair_value", "range_low", "range_high", "refusal_reason", "method", "as_of", "currency",
        "alternative_value", "discount_rate_pct", "terminal_growth_pct",
    ),
    "macro_data": ("headline", "overall_threat_level", "intelligence_brief", "risk_factors",
                   "last_updated"),
    # The narrative leads what is left of these sections once the lead took their figures.
    "key_management": ("ownership_insight",),
    # A failed congress read leads: without it the insight's silence reads as "no trades".
    "hidden_market_signals": ("congress_note", "insight"),
}
# `[0]`, `[12]` … in a walked path → `[*]`, the form `_REPORT_CHILD_PRIORITY` is keyed by.
_LIST_INDEX = re.compile(r"\[\d+\]")


def _path_key(path: str) -> str:
    """A walked key path in the form a child-priority map is keyed by: list indices → `[*]`,
    lower-cased (keys are matched case-insensitively, like every other key list here)."""
    return _LIST_INDEX.sub("[*]", path).lower()


# Treated as "no grounding needed" — fall through to any client context.
_NO_CONTEXT = {"", "NONE", "GENERAL", "NORMAL"}
#: Context types whose client string is a CONTROL token for the resolver (Updates sends
#: `window=90`, the chart's window), never text to ground on: when the resolver builds
#: nothing, times out or fails, the chat is ungrounded — the token is not passed through.
#: PORTFOLIO is one too, for a different reason: its block is SERVER-BUILT or absent, never
#: the phone's text (the privacy copy promises no name, share count or dollar amount reaches
#: the AI, and a client string could carry any of them).
_CONTROL_CONTEXT = {"UPDATES_SCOPE", "PORTFOLIO"}
# Screens whose server block replaces the app's string, and may end with its open-tab excerpt.
_TAB_EXCERPT_CONTEXT = {"ETF", "CRYPTO", "INDEX"}
_UPDATES_WINDOW_RE = re.compile(r"window=(\d{1,3})")


def updates_trend_window(client_context: Optional[str]) -> int:
    """The chart window an Updates chat was opened from (`window=7|30|90`), else 30. Strict:
    anything else — absent, malformed, a window the chart does not offer — is 30."""
    from app.services.news_sentiment_trend_service import TREND_DAYS

    m = _UPDATES_WINDOW_RE.fullmatch((client_context or "").strip())
    days = int(m.group(1)) if m else 30
    return days if days in TREND_DAYS else 30


def _cap(text: str, limit: int) -> str:
    """Trim to `limit` chars on a word boundary, adding an ellipsis if cut."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut + "…"


def _num(v: Any) -> Optional[str]:
    """Format a number plainly (comma-grouped, no scientific notation, no trailing zeros).
    Returns None for a non-finite float (NaN / ±inf) so it never leaks a bogus token into the
    grounding. Sub-cent values (|v| < 1e-4, e.g. meme-coin prices) keep significant figures so they
    don't collapse to "0" under 4-decimal formatting."""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        if not math.isfinite(v):   # NaN or ±inf
            return None
        if v.is_integer():
            return f"{int(v):,}"
        if 0 < abs(v) < 1e-4:      # sub-cent — 4 decimals would round it to "0"
            return f"{v:.8f}".rstrip("0").rstrip(".")
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    return None


def _price(v: Any) -> Optional[str]:
    """Format a USD price for a LEAD line: 2 decimals normally, but keep significant figures for a
    sub-cent-but-nonzero value (meme coins) so it never reads "$0.00"/"$0.0000". Returns None for a
    non-finite / non-numeric value so the caller can omit the price rather than assert a false one."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    # A zero price is not a price. `0 < abs(v) < 0.01` is False for 0.0, so it fell
    # through and returned the TRUTHY string "0.00" — and the caller's
    # `if px and ...` then happily stated "Price $0.00" in the grounding lead, telling
    # Cay AI the asset is worthless. The degraded gates in etf/index/commodity all treat
    # `price <= 0` as absent; this now matches them.
    if v <= 0:
        return None
    # One rule with the chat card and its LIVE QUOTE line, so a prompt never holds two prices.
    from app.services.chat_service import _price_level
    return _price_level(float(v))


def _as_of_et() -> str:
    """"as of 9:36 AM ET, Sep 14" — so a brief written from this block dates itself.

    `_DEEP_DIVE_STYLE` tells the model to give its as-of date; without a stamp in the data
    it had nothing to quote, and a cached brief replayed hours later read as current.
    """
    from datetime import datetime
    from app.utils.market_hours import ET
    now = datetime.now(ET)
    return f"as of {now.strftime('%-I:%M %p')} ET, {now.strftime('%b %-d')}"


# ── Market screens (ETF / CRYPTO / INDEX / COMMODITY) ───────────────
#
# These payloads used to go through the raw dump, where each key statistic costs three lines
# ("…statistics[3].label", ".value", ".is_highlighted") and the ETF sends its statistics twice:
# the 2,800 characters were gone before the P/E, sectors, holdings, yields and returns
# (2026-12-20). Each section is now one compact line, the statistics last, and the flags that
# say "this 0 is a placeholder" are read here rather than dumped beside the zero.

# The index an index screen's fund tracks. The screen's own name is the FUND's.
_TRACKED_INDEX = {
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq Composite",
    "^DJI": "Dow Jones Industrial Average",
}
_STAT_ROWS_MAX = 12
_STAT_GROUPS_MAX = 6
_SCREEN_ROWS_MAX = 12


def _screen_text(value: Any, cap: int) -> Optional[str]:
    """A displayed value as one clean token; None for a placeholder glyph ("—", "N/A")."""
    text = _clean_label(value, cap)
    return None if text is None or text.lower() in _FIG_EMPTY_VALUES else text


def _node(payload: Any, key: str) -> Dict[str, Any]:
    value = payload.get(key) if isinstance(payload, dict) else None
    return value if isinstance(value, dict) else {}


def _pct2(value: Any, signed: bool = True) -> Optional[str]:
    """A percentage as the screen prints it (two decimals, never "-0.00%"), or None."""
    f = _fig_float(value)
    if f is None:
        return None
    f = round(f, 2) + 0.0
    return f"{f:+,.2f}%" if signed else f"{f:,.2f}%"


_EXTENDED_PHASES = {"pre_market": "it is pre-market now", "after_hours": "it is after-hours now"}


def _close_stamp(what: str, at_et: Any) -> str:
    return f"at the last {what}, {at_et.strftime('%-I:%M %p')} ET, {at_et.strftime('%a %b %-d')}"


def _closed_at(market_status: Any) -> Optional[str]:
    """"at the last close, 4:00 PM ET, Fri Dec 18" for a CLOSED status that names its close, the
    same with the phase said for pre-market / after-hours, else None. Never raises: a stamp must
    not cost the block."""
    get = (market_status.get if isinstance(market_status, dict)
           else lambda k: getattr(market_status, k, None))
    status, raw = get("status"), get("date")
    phase = _EXTENDED_PHASES.get(status.lower()) if isinstance(status, str) else None
    if phase:
        # These screens show the regular-session price in every phase, so before the bell a clock
        # stamp dates Friday's move Monday morning. The payload names no close in these phases.
        from app.utils.market_hours import ET, last_completed_close
        return f"{_close_stamp('regular close', last_completed_close().astimezone(ET))} ({phase})"
    if not isinstance(status, str) or status.lower() != "closed" or not isinstance(raw, str):
        return None
    from datetime import datetime
    from app.utils.market_hours import ET
    try:
        at = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if at.tzinfo is None:   # a bare date / wall clock does not name an instant
        return None
    return _close_stamp("close", at.astimezone(ET))


def _quote_tail(detail: Any, *, window: str = "", stamp: Optional[str] = None) -> str:
    """" (+0.45%) as of …" — or "(day change unknown)" when the quote carried no change: the
    payload's 0.0 is then a placeholder, not a flat day."""
    chg = _pct2(getattr(detail, "price_change_percent", None))
    if getattr(detail, "change_known", True) is False or chg is None:
        move = "(day change unknown)"
    else:
        move = f"({chg}{window})"
    return f" {move} {stamp or _as_of_et()}."


def _screen_stats(payload: Dict[str, Any]) -> List[str]:
    """One "label: value | label: value" line per statistics group. The flat `key_statistics`
    list repeats the groups, so it is read only when no group has a row."""
    groups = [_dicts(g.get("statistics")) for g in _dicts(payload.get("key_statistics_groups"))]
    if not any(groups):
        groups = [_dicts(payload.get("key_statistics"))]
    out: List[str] = []
    for rows in groups[:_STAT_GROUPS_MAX]:
        pairs: List[str] = []
        for row in rows[:_STAT_ROWS_MAX]:
            label, value = _clean_label(row.get("label"), 60), _screen_text(row.get("value"), 60)
            if label and value:
                pairs.append(f"{label}: {value}")
        if pairs:
            out.append("Key statistics: " + " | ".join(pairs))
    return out


def _screen_performance(payload: Dict[str, Any], head: str = "Performance",
                        bench: str = "S&P 500") -> Optional[str]:
    """"Performance: 1 Month +1.20% (S&P 500 +0.90%); YTD …"."""
    items: List[str] = []
    for row in _dicts(payload.get("performance_periods"))[:_SCREEN_ROWS_MAX]:
        label, move = _clean_label(row.get("label"), 40), _pct2(row.get("change_percent"))
        if not label or move is None:
            continue
        other = _pct2(row.get("sp_return_percent"))
        name = _clean_label(row.get("benchmark_label"), 40) or bench
        items.append(f"{label} {move}" + (f" ({name} {other})" if other else ""))
    return f"{head}: " + "; ".join(items) if items else None


def _screen_benchmark(payload: Dict[str, Any]) -> Optional[str]:
    """The annualised-return row. `benchmark_available` False means the benchmark's 0.0 is a
    placeholder: said, never printed.

    Its name follows the figures' basis (contract D1, 2026-12-21): `return_basis` "price" means
    closes only, so the row is a PRICE change, never a "return" the card no longer claims; with a
    `basis_note` (stocks, funds, indexes: things that pay dividends) it says the dividends are
    left out, and without one (a coin, a commodity) it names no dividends at all. Any other or
    missing basis (an older server, a row persisted before D1) keeps the old name."""
    b = _node(payload, "benchmark_summary")
    own = _pct2(b.get("avg_annual_return"))
    if own is None:
        return None
    since = _clean_label(b.get("since_date"), 40)
    window = ", ".join(x for x in (_clean_label(b.get("window_label"), 30),
                                   f"since {since}" if since else None) if x)
    name = _clean_label(b.get("benchmark_name"), 40) or "S&P 500"
    basis = b.get("return_basis")
    if isinstance(basis, str) and basis.strip().lower() == "price":
        note = b.get("basis_note")
        label = ("Average annual price change excluding dividends"
                 if isinstance(note, str) and note.strip() else "Average annual price change")
    else:
        label = "Average annual return"
    line = f"{label}{f' ({window})' if window else ''}: {own}"
    other = _pct2(b.get("sp_benchmark"))
    if b.get("benchmark_available") is False or other is None:
        line += f"; the {name} comparison is not available"
    else:
        line += f"; {name} over the same window {other}"
    all_own, all_other = _pct2(b.get("alltime_annual_return")), _pct2(b.get("alltime_benchmark"))
    if all_own is not None:
        all_since = _clean_label(b.get("alltime_since_date"), 40)
        line += f". All-time{f' (since {all_since})' if all_since else ''}: {all_own}"
        if all_other is not None and b.get("benchmark_available") is not False:
            line += f" vs {name} {all_other}"
    return line


def _etf_yield_line(payload: Dict[str, Any]) -> Optional[str]:
    ny = _node(payload, "net_yield")
    if not ny:
        return None
    bits: List[str] = []
    fee = _fig_float(ny.get("expense_ratio"))
    if fee is not None and fee > 0 and ny.get("expense_ratio_known") is not False:
        bits.append(f"Expense ratio {_num(fee)}%")
    else:
        bits.append("Expense ratio not available")
    dy = _fig_float(ny.get("dividend_yield"))
    if dy is None or ny.get("dividend_yield_known") is False:
        bits.append("dividend yield not available")
    else:
        bits.append(f"dividend yield {_num(dy)}%")
        freq = _screen_text(ny.get("pay_frequency"), 30)
        if freq and dy > 0:
            bits.append(f"paid {freq}")
    last = _node(ny, "last_dividend_payment")
    amount = _screen_text(last.get("dividend_per_share"), 30)
    if amount:
        ex, pay = (_screen_text(last.get(k), 30) for k in ("ex_dividend_date", "pay_date"))
        bits.append(f"last dividend {amount} per share" + (f", ex-date {ex}" if ex else "")
                    + (f", paid {pay}" if pay else ""))
    verdict = _clean_label(ny.get("verdict"), 200)
    return "Cost and yield: " + "; ".join(bits) + (f". {verdict}" if verdict else "")


def _etf_holdings_lines(payload: Dict[str, Any]) -> List[Optional[str]]:
    risk = _node(payload, "holdings_risk")

    def _weighted(rows: Any, with_symbol: bool) -> List[str]:
        items: List[str] = []
        for row in _dicts(rows)[:_SCREEN_ROWS_MAX]:
            weight = _fig_float(row.get("weight"))
            name = _screen_text(row.get("name"), 40)
            symbol = _screen_text(row.get("symbol"), 15) if with_symbol else None
            label = f"{name} ({symbol})" if name and symbol else name or symbol
            if label and weight is not None and weight > 0:
                items.append(f"{label} {_num(weight)}%")
        return items

    top, sectors = _weighted(risk.get("top_holdings"), True), _weighted(risk.get("top_sectors"), False)
    conc = _node(risk, "concentration")
    conc_line = None
    n, weight = _fig_float(conc.get("top_n")), _fig_float(conc.get("weight"))
    if n and weight and n > 0 and weight > 0:
        insight = _clean_label(conc.get("insight"), 200)
        conc_line = (f"Concentration: the top {_num(n)} holdings are {_num(weight)}% of the fund"
                     + (f". {insight}" if insight else ""))
    alloc = _node(risk, "asset_allocation")
    mix = [f"{k} {_num(v)}%" for k in ("equities", "bonds", "crypto", "commodities", "cash")
           for v in (_fig_float(alloc.get(k)),) if v is not None and v > 0]
    return [
        "Top holdings: " + ", ".join(top) if top else None,
        conc_line,
        "Sector weights: " + ", ".join(sectors) if sectors else None,
        "Asset mix: " + ", ".join(mix) if mix else None,
    ]


def _etf_rating_line(payload: Dict[str, Any]) -> Optional[str]:
    r = _node(payload, "identity_rating")
    score, top = _fig_float(r.get("score")), _fig_float(r.get("max_score"))
    if score is None or top is None or score <= 0:
        return None
    vol = _clean_label(r.get("volatility_label"), 40)
    return f"Identity rating: {_num(score)}/{_num(top)}" + (f", {vol}" if vol else "")


def _index_valuation_line(payload: Dict[str, Any]) -> Optional[str]:
    """The valuation card. Its P/E is ONE US-market composite, the same on every index screen.
    `forward_pe` is a 0 sentinel (no forward estimates are licensed), and a 0 is never printed."""
    v = _node(_node(payload, "snapshots_data"), "valuation")
    if not v:
        return None
    pe = _fig_float(v.get("pe_ratio"))
    what = ("US-market composite P/E (the average of the sector median P/Es, the same on every "
            "index screen, not this index's or this fund's own P/E)")
    if pe is None or pe <= 0 or v.get("pe_known") is False:
        return f"Valuation: the {what} is not available right now"
    bits = [f"{what} {_num(pe)}x"]
    avg = _fig_float(v.get("historical_avg_pe"))
    if avg is not None and avg > 0 and v.get("historical_avg_pe_known") is True:
        period = _clean_label(v.get("historical_period"), 30)
        bits.append(f"its own {period + ' ' if period else ''}average {_num(avg)}x")
    ey, fwd = _fig_float(v.get("earnings_yield")), _fig_float(v.get("forward_pe"))
    if ey is not None and ey > 0:
        bits.append(f"earnings yield {_num(ey)}%")
    if fwd is not None and fwd > 0:
        bits.append(f"forward P/E {_num(fwd)}x")
    return "Valuation: " + "; ".join(bits)


def _index_sector_line(payload: Dict[str, Any]) -> Optional[str]:
    rows = _dicts(_node(_node(payload, "snapshots_data"), "sector_performance").get("sectors"))
    items = [f"{name} {move}" for r in rows[:_SCREEN_ROWS_MAX]
             for name, move in ((_clean_label(r.get("sector"), 40), _pct2(r.get("change_percent"))),)
             if name and move]
    return "US sector day moves: " + ", ".join(items) if items else None


def _index_macro_line(payload: Dict[str, Any]) -> Optional[str]:
    rows = _dicts(_node(_node(payload, "snapshots_data"), "macro_forecast").get("indicators"))
    items: List[str] = []
    for r in rows[:8]:
        title = _clean_label(r.get("title"), 60)
        if not title:
            continue
        signal, text = _clean_label(r.get("signal"), 20), _clean_label(r.get("description"), 280)
        items.append(title + (f" [{signal}]" if signal else "") + (f": {text}" if text else ""))
    return ("Economic outlook card (dated official readings; the signal is Cay AI's view): " + " | ".join(items)
            if items else None)


def _crypto_snapshot_lines(payload: Dict[str, Any], room: int) -> List[str]:
    """Every snapshot category, each cut to an equal share: first-come spent the room on the
    first two and "Risks", the last one, never reached the model."""
    cats: List[Tuple[str, str]] = []
    for row in _dicts(payload.get("snapshots"))[:8]:
        name = _clean_label(row.get("category"), 60)
        paragraphs = row.get("paragraphs")
        text = _clean_label(" ".join(p for p in paragraphs if isinstance(p, str)), 2000) if (
            isinstance(paragraphs, list)) else None
        if name and text:
            cats.append((name, text))
    if not cats:
        return []
    share = room // len(cats)
    out: List[str] = []
    for name, text in cats:
        cap = share - len(name) - 4   # ": ", the "…" `_cap` may add, and the newline
        if cap >= _MIN_CUT_CHARS:
            out.append(f"{name}: {_cap(text, cap)}")
    return out


def _fit_screen_line(line: str, room: int) -> Optional[str]:
    """The line, or as many of its WHOLE items as fit `room` (its newline included). A cut only
    ever falls on a separator, so no figure is shortened."""
    if len(line) + 1 <= room:
        return line
    cut = line[:max(room - 3, 0)]
    at = max(cut.rfind(sep) for sep in (" | ", "; ", ", "))
    # ", " also splits "1,234" never (no space) but may split a holding's name: harmless text.
    return cut[:at] + " …" if at >= _MIN_CUT_CHARS else None


def _screen_block(lines: List[Optional[str]], payload: Dict[str, Any], cap: int,
                  handled: Tuple[str, ...]) -> str:
    """`lines` in order inside `cap`, then whatever the screen carries that no line handled (a
    new field grounds itself), in the old `key: value` shape."""
    out: List[str] = []
    room = cap
    for line in lines:
        fitted = _fit_screen_line(line, room) if line else None
        if fitted:
            out.append(fitted)
            room -= len(fitted) + 1
    # Its last line may overshoot by one string, so it only runs with that much to spare.
    if room > _STR_CAP + 100:
        rest = _flatten_for_grounding(payload, room - _STR_CAP - 100, skip_top=handled)
        if rest:
            out.append(rest)
    return "\n".join(out)


# Top-level keys a lead or a compact line already speaks for. The related-asset rows are left
# out on purpose: an unread quote in them is a 0.0 price with no flag.
_SCREEN_HANDLED = (
    "symbol", "name", "index_name", "current_price", "price_change", "price_change_percent",
    "change_known", "market_status", "key_statistics", "key_statistics_groups",
    "performance_periods", "benchmark_summary", "snapshots", "snapshots_data", "net_yield",
    "holdings_risk", "identity_rating", "related_etfs", "related_cryptos", "related_commodities",
    "etf_profile", "strategy", "crypto_profile", "index_profile", "commodity_profile",
)


def _profile_text(payload: Dict[str, Any], *keys: str) -> List[str]:
    """What the asset IS (profile, strategy): the descriptive nodes, one `key: value` a line."""
    nodes = {k: payload.get(k) for k in keys if payload.get(k)}
    return _flatten_for_grounding(nodes, 1000, priority_top=keys).split("\n") if nodes else []


def _status_line(payload: Dict[str, Any]) -> Optional[str]:
    status = payload.get("market_status")
    status = status.get("status") if isinstance(status, dict) else status
    text = _clean_label(status, 40)
    return f"Market status: {text.replace('_', ' ')}" if text else None


_TAB_LINE = re.compile(r"User is viewing the (News|Analysis) tab\b")
_TAB_NEWS_HEAD = re.compile(r"^\s*recent (?:news|headlines):\s*$", re.IGNORECASE)


def _client_tab_excerpt(client_context: Optional[str]) -> str:
    """The app's News headlines or technical signal, when that tab is the open one; else "".

    An ETF / CRYPTO / INDEX block is built by the server and REPLACES the app's string, so a
    question about the headlines or the signal on screen had nothing to read. Only those lines
    are taken: the app's prices are older than the block's. Nothing on the Overview tab, so its
    canned brief stays free of caller-written text (the shared 24 h deep-dive cache)."""
    if not isinstance(client_context, str) or not client_context:
        return ""
    tabs = _TAB_LINE.findall(client_context)
    if not tabs:
        return ""
    tab, lines = tabs[-1], client_context.split("\n")
    found: List[str] = []
    if tab == "News":
        start = next((i for i, l in enumerate(lines) if _TAB_NEWS_HEAD.match(l)), None)
        for line in lines[start + 1:] if start is not None else []:
            text = _clean_label(line, _TAB_HEADLINE_CAP)
            if not text or not text.startswith("- "):
                break
            found.append(text)
            if len(found) >= _TAB_HEADLINES_MAX:
                break
    else:
        tech = next((_clean_label(l, _STR_CAP) for l in lines if l.startswith("TECHNICAL:")), None)
        if tech:
            found.append(tech)
    if not found:
        return ""
    head = (f"On the user's {tab} tab (as the app sent it, possibly when this chat was first "
            "opened; the figures above are newer and take precedence):")
    return _cap_lines([head] + found, _TAB_EXCERPT_CAP)


# What the app's own commodity string carries ("PERFORMANCE: 1M: …", "Price: $…").
_COMMODITY_PERFORMANCE_SENT = re.compile(r"^PERFORMANCE:\s*\S", re.MULTILINE)
_COMMODITY_PRICE_SENT = re.compile(r"\bPrice\b[^\n]{0,10}\d")
_COMMODITY_FIGURES_CAP = 1100


def _cap_lines(lines: List[str], cap: int) -> str:
    """As many whole lines as fit in `cap`."""
    out: List[str] = []
    for line in lines:
        if len("\n".join(out + [line])) > cap:
            break
        out.append(line)
    return "\n".join(out)


# ── UPDATES_SCOPE helpers ───────────────────────────────────────────
# Same shape the Updates endpoints accept (`endpoints/updates._valid_scope`): the reserved
# market key, or an FMP-style symbol. Checked here too because the reference id is
# client-chosen and reaches a Supabase filter.
_UPDATES_SCOPE_MAX_LEN = 32
_UPDATES_MAX_HEADLINES = 8
_UPDATES_HEADLINE_CAP = 200
_UPDATES_BULLET_CAP = 240


def updates_scope_class_hint(reference_id: Optional[str]) -> Optional[str]:
    """The asset class an Updates reference declares after `|`, or None.

    `"SPY|ETF"`: the watchlist row says the scope is a fund, which no symbol-shape rule can
    tell (`detect_asset_class` has no ETF branch). Only ETF is honoured — every other class
    is recognisable from the symbol itself. Client-chosen, but it only picks the chat's
    voice and tools for the user's own conversation, the same trust the ETF screen's
    context type already has.
    """
    parts = (reference_id or "").split("|")
    if len(parts) < 2:
        return None
    hint = parts[1].strip().upper()
    return hint if hint == "ETF" else None


def _updates_scope(reference_id: Optional[str]) -> Optional[str]:
    from app.services.news_cache_service import MARKET_SCOPE

    raw = (reference_id or "").split("|")[0].strip()
    if raw == MARKET_SCOPE:
        return MARKET_SCOPE
    scope = raw.upper()
    if not scope or len(scope) > _UPDATES_SCOPE_MAX_LEN:
        return None
    if not all(c.isalnum() or c in ".-^=" for c in scope):
        return None
    return scope


def _et_stamp(value: Any, now: Any) -> Optional[str]:
    """"Thu Sep 24 17:02 ET, 2 days ago" for an ISO timestamp, or None."""
    from app.utils.market_hours import ET, to_utc_instant

    instant = to_utc_instant(value) if isinstance(value, str) else None
    if instant is None:
        return None
    local = instant.astimezone(ET)
    stamp = f"{local:%a %b} {local.day} {local:%H:%M} ET"
    minutes = int((now - instant).total_seconds() // 60)
    if minutes < 0:
        return stamp
    if minutes < 60:
        ago = f"{minutes} min ago"
    elif minutes < 48 * 60:
        ago = f"{minutes // 60} h ago"
    else:
        ago = f"{minutes // (24 * 60)} days ago"
    return f"{stamp}, {ago}"


def _move_marker_kind(card: Any) -> Optional[str]:
    """The kind of a card's server-only ``move`` marker (`NewsInsightService._row_to_card`,
    2026-11-27), whatever day it was written: "company" / "market" / "none", or None for a
    general card or a marker outside the closed vocabularies. Never raises."""
    from app.services.insight_move import MOVE_DIRECTIONS, MOVE_KINDS

    raw = card.get("move") if isinstance(card, dict) else None
    if not isinstance(raw, dict):
        return None
    kind, direction = raw.get("kind"), raw.get("direction")
    if kind not in MOVE_KINDS or direction not in MOVE_DIRECTIONS:
        return None
    return kind


def _current_move_card(card: Any, scope: str, now: Any) -> Any:
    """The feed's rule for "is this move card's move the current one": the ONE shared
    `news_insight_service.move_card_current` (an equity's move card on the ET day it was written,
    a coin's for 24 h across ET midnight). A `MoveTag` or None. Never raises: an error reads as
    "not current" (logged)."""
    from app.services.news_insight_service import move_card_current

    try:
        return move_card_current(card, scope, now)
    except Exception as e:  # noqa: BLE001 — a card line must never fail the chat
        logger.warning(
            "move-card currency check failed for %s (%s: %s)", scope, type(e).__name__, e,
        )
        return None


def _move_card_note(tag: Any) -> str:
    """What a CURRENT move card is, appended to its card line (" (…)"), or "".

    ``tag`` is `_current_move_card` (a `MoveTag` for a move card written on today's ET date —
    a coin's, in the last 24 h — else None). Owner decisions 2026-11-27: a company card names the cause; a
    market card's story is one the code confirmed (the S&P 500 or many watched stocks moved the
    same way); a no-cause card is the honest "no news explains it yet", so the model answers from
    its own tools instead of restating it as a cause. Never a figure, a model or a vendor."""
    from app.services.insight_move import (
        KIND_COMPANY,
        KIND_MARKET,
        KIND_NONE,
        MOVE_DIRECTIONS,
    )

    kind = getattr(tag, "kind", None)
    direction = getattr(tag, "direction", None)
    if direction not in MOVE_DIRECTIONS:
        return ""
    if kind == KIND_COMPANY:
        return f" (it names what drove today's move {direction})"
    if kind == KIND_MARKET:
        return (" (it attributes today's move to the wider market story, which Caydex "
                "confirmed)")
    if kind == KIND_NONE:
        return (" (when written, it found no news explaining today's move; answer from your "
                "own tools)")
    return ""


_GUIDANCE_READS = ("raised", "maintained", "lowered")


def _without_unmeasured_guidance(report: Any) -> Any:
    """The report dump is labelled "data the user can see". `management_guidance`
    is "unknown" on every report while earnings-call transcripts are unlicensed,
    and the card HIDES the block on that value — so the four guidance keys must not
    reach Cay AI as visible data ("the report lists guidance as unknown"). Returns
    the report untouched when a stance was actually read."""
    if not isinstance(report, dict):
        return report
    rf = report.get("revenue_forecast")
    if not isinstance(rf, dict) or rf.get("management_guidance") in _GUIDANCE_READS:
        return report
    trimmed = dict(rf)
    for key in ("management_guidance", "guidance_quote", "guidance_speaker", "guidance_period"):
        trimmed.pop(key, None)
    out = dict(report)
    out["revenue_forecast"] = trimmed
    return out


# ── TICKER_REPORT lead helpers ──────────────────────────────────────
_WS_RUN = re.compile(r"\s+")
# C0/C1 controls plus the Unicode line/paragraph separators: a report field must not be able
# to start a new grounding line of its own.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_COMPETITOR_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.\-^=]{0,14}")
_AS_OF_PREFIX = re.compile(r"^as of(\s+|$)", re.IGNORECASE)

# What the score means, per `score_basis` (the collector's two scoring paths). The relative
# path blends a DIRECTNESS rank, which is Cay's research order on the research list and the
# industry peer list's own order otherwise — the sentence says which, so it is true of both.
_SCORE_BASIS_TEXT = {
    ("relative", "filing_map"): (
        "blends how directly the rival competes (its place in the list, most direct first) "
        "with its return on invested capital vs the company's; 5 is a neutral midpoint"
    ),
    ("relative", "knowledge_map"): (
        "blends how directly the rival competes (its place in the list, most direct first) "
        "with its return on invested capital vs the company's; 5 is a neutral midpoint"
    ),
    # Since 2026-10-02 no report scales by moat (every rival takes the neutral 1.0 factor).
    ("relative", "industry_peers"): (
        "blends the rival's place in the industry peer list with its return on invested "
        "capital vs the company's; 5 is a neutral midpoint"
    ),
    ("relative", "research"): (
        "blends how directly the rival competes (Cay's research order) with its return on "
        "invested capital vs the company's, scaled by moat; 5 is a neutral midpoint"
    ),
    ("relative", None): (
        "blends the rival's place in the industry peer list with its return on invested "
        "capital vs the company's, scaled by moat; 5 is a neutral midpoint"
    ),
    ("absolute", None): (
        "operating margin, ROE and revenue growth vs the rival's own sector median (5 = median)"
    ),
}
_COMPETITOR_SOURCE_TEXT = {
    "filing_map": (
        "the competitors the company names in its own latest annual report (10-K, 20-F or "
        "40-F), with Cay's own knowledge filling in when that report names fewer than three "
        "listed rivals; each checked as a separately listed company"
    ),
    # True of every path to this label: no report or competition passage on file, the rivals
    # the report names are not separately listed, or none of them could be shown today.
    "knowledge_map": (
        "Cay's own knowledge of the company's most direct listed rivals, each checked as a "
        "separately listed company; none of the rivals shown is one the company's latest "
        "annual report was found to name"
    ),
    "research": "Cay's web research into filings and public coverage",
    "industry_peers": "same-industry peers",
}
# A report stored before the rows carried `score_basis` / the list carried
# `competitor_source` (everything before 2026-10-01, e.g. the AVGO report of TestFlight
# #57) still needs an answer to "how did we get these competitors?". These either/or
# sentences are true of BOTH scoring paths and BOTH sources, so they can be said without
# knowing which one built the row. No badge legend: the 7.0 / 3.0 thresholds date from
# 2026-05-28, and an older report may have used others.
# The score sentence never claims directness: on these reports the relative path's rank
# input is the row's place in its source list (an industry peer list, or a research list
# whose prompt never asked for an order), not a measured directness — and it says only
# what is true whatever the row order (the head line says whether the scores descend).
# Said only when a row carries a real 0-10 `competitive_score`: rows stored before
# 2026-05-27 carry `moat_score` instead, scored by neither path (`_competitor_lead`).
_SCORE_UNKNOWN_BASIS_TEXT = (
    "Threat score (0-10): a threat measure comparing each rival with the company — depending "
    "on the data available, either the rival's place in the list it came from plus its return "
    "on invested capital vs the company's, scaled by moat strength, or its operating margin, "
    "ROE and revenue growth vs its own sector median. A higher score means a bigger threat, "
    "not necessarily a closer rival."
)
_COMPETITOR_SOURCE_UNKNOWN_TEXT = (
    "How the list was built: listed companies with overlapping products and customers, from "
    "Cay's research into filings and public coverage, or same-industry peers when that "
    "research is unavailable."
)


def _clean_label(value: Any, cap: int) -> Optional[str]:
    """A report string as one bounded grounding token: str only, controls → spaces, whitespace
    collapsed, word-boundary capped. None when nothing is left."""
    if not isinstance(value, str):
        return None
    text = _WS_RUN.sub(" ", _CONTROL_CHARS.sub(" ", value)).strip()
    return _cap(text, cap) if text else None


# The longest catalogue article renders to about 7,400 chars; a weekly Deep Dive runs longer.
_MONEY_MOVE_CAP = 14_000


def _article_text(value: Any) -> Optional[str]:
    """One article string (or a bare number) as a single clean line; None when there is none."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _num(value)
    return _clean_label(value, _MONEY_MOVE_CAP)


def _dicts(value: Any) -> List[Dict[str, Any]]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _render_money_move(article: Dict[str, Any], max_chars: int = _MONEY_MOVE_CAP) -> str:
    """A Money Moves article as readable text: highlights, statistics, then every section.

    Its own renderer, not `_flatten_for_grounding`: that one spends its budget in payload order
    and on block styling, so the model got about the first half of an article and told the reader
    the rest did not exist. Over ``max_chars`` the longest sections are shortened evenly, every
    section keeps its title, and a closing line names the shortened ones so the model does not
    read a cut as the end of the article. Never raises on malformed content."""
    head: List[str] = []
    for item in _dicts(article.get("keyHighlights")):
        line = ": ".join(filter(None, (_article_text(item.get("title")),
                                       _article_text(item.get("description")))))
        if line:
            head.append(f"- {line}")
    if head:
        head.insert(0, "Key highlights:")
    stats: List[str] = []
    for item in _dicts(article.get("statistics")):
        line = ": ".join(filter(None, (_article_text(item.get("label")),
                                       _article_text(item.get("value")))))
        change = _article_text(item.get("trendValue"))   # the screen draws it with the arrow
        if line and change:
            line += f" ({_article_text(item.get('trend')) or 'change'} {change})"
        if line:
            stats.append(f"- {line}")
    if stats:
        head += ["Statistics:"] + stats

    sections: List[Tuple[str, str]] = []
    for section in _dicts(article.get("sections")):
        body: List[str] = []
        for block in _dicts(section.get("content")):
            text = _article_text(block.get("text"))
            if text:
                by = _article_text(block.get("attribution"))
                body.append(f'"{text}" ({by})' if by else text)
            items = block.get("items")
            for item in items if isinstance(items, list) else []:
                bullet = _article_text(item)
                if bullet:
                    body.append(f"- {bullet}")
        title = _clean_label(section.get("title"), 200) or ""
        if title or body:
            sections.append((title, "\n".join(body)))

    top = _cap("\n".join(head), max_chars // 3)
    room = max_chars - len(top) - sum(len(title) + len("## \n\n") for title, _ in sections)
    if sum(len(body) for _, body in sections) > room:
        room -= 100 + sum(len(title) + 4 for title, _ in sections)   # the closing note
    # Short sections stay whole; what they leave over goes to the longer ones.
    share, left = max(room, 0), len(sections)
    limits = [0] * left
    for i in sorted(range(left), key=lambda n: len(sections[n][1])):
        limits[i] = min(len(sections[i][1]), share // left)
        share -= limits[i]
        left -= 1

    parts = [top] if top else []
    shortened: List[str] = []
    for (title, body), limit in zip(sections, limits):
        if limit < len(body):
            shortened.append(title or "an untitled section")
            body = _cap(body, max(limit - 1, 0))
        parts.append("\n".join(filter(None, (f"## {title}" if title else "", body))))
    if shortened:
        parts.append("(Shortened here, the article itself says more: " + "; ".join(shortened) + ".)")
    return "\n".join(parts)


def _threat_label(value: Any) -> str:
    """The badge iOS draws (`mapCompetitorThreat`): high / moderate, anything else Low."""
    s = value.lower() if isinstance(value, str) else ""
    return {"high": "High", "moderate": "Moderate"}.get(s, "Low")


def _finite_float(value: Any) -> Optional[float]:
    """A real number as a float, or None (bool, non-numeric, NaN, ±inf, an int too big for a float)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        f = float(value)
    except (OverflowError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _threat_score(value: Any) -> Optional[float]:
    """The 0-10 competitive score, or None when it is not one (bool, NaN, ±inf, out of range)."""
    f = _finite_float(value)
    return f if f is not None and 0.0 <= f <= 10.0 else None


def _report_date(report: Dict[str, Any]) -> Optional[str]:
    """The close the report's figures are as of: `price_close_date`, else `live_date`
    ("As of Sep 22, 2026 close" → "Sep 22, 2026 close")."""
    for key in ("price_close_date", "live_date"):
        text = _clean_label(report.get(key), _REPORT_DATE_CAP)
        if text:
            text = _AS_OF_PREFIX.sub("", text).strip()
            if text:
                return text
    return None


def _thesis_lead(report: Dict[str, Any]) -> List[str]:
    """The report's bull and bear case, each one bounded line ("; "-joined points)."""
    thesis = report.get("core_thesis")
    if not isinstance(thesis, dict):
        return []
    out: List[str] = []
    for key, label in (("bull_case", "Bull case"), ("bear_case", "Bear case")):
        items = thesis.get(key)
        if isinstance(items, str):
            items = [items]
        if not isinstance(items, list):
            continue
        points = [p for p in (_clean_label(x, _STR_CAP) for x in items[:8]) if p]
        if points:
            out.append(f"{label}: " + _cap("; ".join(points), _MAX_REPORT_THESIS))
    return out


def _competitor_lead(report: Dict[str, Any]) -> List[str]:
    """The report's competitor list as the user sees it, with what its ORDER means.

    The rows were reachable only through the dump, where JSONB key order and the budget kept
    them out of every real report — so "Is NVIDIA the main competitor?" was answered from
    memory, and the answer contradicted the screen. The opening depends on the order marker
    the collector stores: only `competitor_order == "direct"` (the research list, rank order)
    may be called "most direct first". Every report stored before the marker existed is
    score-ordered, and says so — "highest threat score first" only when the scores on the
    rows really descend. Model-authored text (segment labels) stays inside the caller's fence.
    """
    mc = report.get("moat_competition")
    if not isinstance(mc, dict):
        return []
    rows = mc.get("competitors")
    if not isinstance(rows, list):
        return []

    entries: List[Tuple[str, str, Optional[float], Optional[str]]] = []
    for row in rows[:_COMPETITOR_LEAD_MAX_ROWS * 3]:
        if len(entries) >= _COMPETITOR_LEAD_MAX_ROWS:
            break
        if not isinstance(row, dict):
            continue
        ticker = row.get("ticker")
        ticker = ticker.strip().upper() if isinstance(ticker, str) else ""
        if not _COMPETITOR_TICKER.fullmatch(ticker):
            continue   # iOS draws a ticker on every row; a row without one is not on screen
        name = _clean_label(row.get("name"), _COMPETITOR_NAME_CAP)
        segment = _clean_label(row.get("segment"), _COMPETITOR_SEGMENT_CAP)
        score = _threat_score(row.get("competitive_score"))
        basis = row.get("score_basis") if row.get("score_basis") in ("relative", "absolute") else None
        line = f"{name} ({ticker})" if name and name.upper() != ticker else ticker
        if segment:
            line += f" — competes in: {segment}"
        if row.get("basis") == "filing":
            line += " — named as a competitor in the company's annual report"
        line += f" — threat {_threat_label(row.get('threat_level'))}"
        if score is not None:
            line += f", {score:.1f}"
        entries.append((ticker, line, score, basis))
    if not entries:
        return []

    if mc.get("competitor_order") == "direct":
        head = "Competitors on the report, most direct first:"
    else:
        scores = [e[2] for e in entries]
        descending = all(s is not None for s in scores) and all(
            a >= b for a, b in zip(scores, scores[1:])
        )
        head = ("Competitors on the report, in the order shown, highest threat score first:"
                if descending else "Competitors on the report, in the order shown:")
    out = [head] + [f"{i}. {e[1]}" for i, e in enumerate(entries, 1)]

    source = mc.get("competitor_source")
    source = source if isinstance(source, str) else None
    explained = False
    for basis in ("relative", "absolute"):
        tickers = [e[0] for e in entries if e[3] == basis]
        if not tickers:
            continue
        text = (_SCORE_BASIS_TEXT.get((basis, source))
                or _SCORE_BASIS_TEXT.get((basis, None)))
        scope = "" if len(tickers) == len(entries) else f" for {', '.join(tickers)}"
        out.append(f"Threat score{scope} (0-10): {text}.")
        explained = True
    if explained:
        out.append(
            f"Threat badge: High at {_THREAT_HIGH_AT:.1f} or above, Low at "
            f"{_THREAT_LOW_AT:.1f} or below, Moderate in between."
        )
    elif mc.get("competitor_order") != "direct" and any(e[2] is not None for e in entries):
        # A pre-marker report: no row says which path scored it. Rows with no real 0-10
        # score (pre-2026-05-27 `moat_score` rows, or garbage) show no score to explain.
        out.append(_SCORE_UNKNOWN_BASIS_TEXT)
    found = _COMPETITOR_SOURCE_TEXT.get(source or "")
    if found:
        out.append(f"How the list was built: {found}.")
    elif source is None:
        out.append(_COMPETITOR_SOURCE_UNKNOWN_TEXT)
    return out


# ── Report figures lead (TICKER_REPORT, 2026-10-08) ─────────────────
# The report's headline FIGURES rode in the fair dump, where a full report's section share held
# about two lines: report chat saw 1 of 5 moat pillars, 1 of 6 segments and no fundamentals line,
# and `revenue_forecast.cagr` reached it as "0" whenever the collector had no CAGR (it writes 0.0
# for "unknown"). They now lead, one labelled fixed-format line per group, and leave the dump
# (`_LEAD_OWNED_SECTION_KEYS`), so a figure is stated once and always with its label.
#
# Groups in PRIORITY order: when the lead runs out of room the later groups shrink first (a line
# keeps only whole items — a number is never cut, and every cut is logged at WARNING). The caps
# are sized on the REAL wire shapes (the snapshot services' metric labels, FMP officer titles,
# the collector's 5 officers / 3 holders): a full report uses ~2.9-3.0k and every group fits
# whole, with room to spare for longer segment names, verdicts and filing titles. The per-group caps add up
# to more than the lead cap on purpose, so only an oversized report squeezes the tail — officers
# and holders, which the fundamentals cards now precede.
_REPORT_FIGURES_LEAD_CAP = 3540
_FIG_FAIR_VALUE_CAP = 300
_FIG_MOAT_CAP = 320
_FIG_MARKET_CAP = 340        # the market row: projected pair, measured value, growth, scope
_FIG_SEGMENTS_CAP = 480
_FIG_FORECAST_CAP = 340
_FIG_TRACK_CAP = 240
_FIG_OFFICERS_CAP = 600      # five officers with 48-char filing titles
_FIG_TOP_HOLDERS_CAP = 360     # a title can name the fund the shares are held through
_FIG_CARD_CAP = 340          # one fundamentals card (five metrics with their peer medians)
_FIG_CARDS_CAP = 1150        # every fundamentals card together
_FIG_INSTITUTIONS_CAP = 200    # one line: the 13F net and its unit
_FIG_SCAN_ROWS = 50          # the most list rows any group reads (a corrupt list is bounded)
_FIG_PILLARS_MAX = 8
_FIG_SEGMENTS_MAX = 6
_FIG_TRACK_ROWS = 4
_FIG_OFFICERS_MAX = 5        # the collector stores at most 5 (`officers[:5]`); more says "N of M"
_FIG_TOP_HOLDERS_MAX = 3
_FIG_CARDS_MAX = 6
_FIG_METRICS_MAX = 12
_FIG_NAME_CAP = 60
_FIG_METRIC_LABEL_CAP = 96   # a metric's wire label, peer suffix included (~50 on real cards)
# A larger magnitude is a corrupt row, never a figure (a segment of 1e15 millions is 1e21 dollars).
_FIG_MAX_ABS = 1e15
# Projections are stored rounded to 2 decimals of their unit (±0.005). A growth rate recomputed
# from them is stated only when that rounding moves it by less than this many percentage points
# end to end: 0.12 → 0.30 over three years can be anything from 33% to 38% a year, and "35.7%"
# would be a guess.
_PROJECTION_ROUNDING = 0.005
_CAGR_MAX_ERROR_PP = 0.2
# A compound rate at or beyond this (1,000x a year) is a corrupt row, stored or recomputed.
_CAGR_MAX_ABS = 1e5
_FIG_MORE = "; …"
_FAIR_VALUE_LABEL = "Caydex model estimate, not a price target"
_FISCAL_YEAR = re.compile(r"(?:FY\s?)?((?:19|20)\d{2})")
# What a fundamentals card prints for "no value" — never a figure.
_FIG_EMPTY_VALUES = frozenset({"—", "–", "-", "n/a", "na", "none", "null", "nan", "inf", "-inf",
                               "data unavailable"})
# The titles the collector gives a 13D/G holder: the line's head names the filing and each row
# prints its own percent. A report
# from before 2026-12-20 carries "10% Owner" on every one of them, a 5% filer included.
_REDUNDANT_HOLDER_TITLES = frozenset({"10% owner", "10 percent owner", "5%+ owner"})
# A holder whose known stakes are all below this is not an owner worth the line: an exit or
# token 13G (a 36K-share, 0.003% filer was listed under "10%+ owners").
_MIN_HOLDER_PCT = 1.0
# A pillar's provenance, said only when it is not the default measured-from-financials tier.
_PILLAR_SOURCE_TAG = {"grounded": "researched", "ai_legacy": "qualitative"}
# A snapshot metric's wire label ends in its peer median — "(1.20x sector avg 64.3%)",
# "(sector avg 22.4)", "(vs sector 0.95)" (the profitability / valuation / health snapshot
# services), after `peer_worded_metric_name` possibly "industry". The lead restates it as
# "Gross Margin 77.30% (industry avg 64.3%)": the multiple is value ÷ median, so dropping it
# loses nothing. Run on a label already bounded to `_FIG_METRIC_LABEL_CAP`; `[^()]` cannot
# backtrack across a parenthesis, so the scan stays linear.
_METRIC_PEER_SUFFIX = re.compile(
    r"\s\((?:-?\d+(?:\.\d+)?x )?((?:sector|industry) (?:avg|average)|vs (?:sector|industry))"
    r" ([^()]+)\)$"
)

# Keys the figures lead renders, dropped from the dump (`_without_lead_figures`): said once, with
# their label. A fair value is never dumped unlabelled, and `cagr` / `eps_growth` never at all
# (0.0 when unknown — the lead states the real rate with its window, `_projection_growth`). Dropped
# whether or not the lead could render them: a malformed block degrades by omission, never into an
# unlabelled dump line. `fundamental_metrics` (a top-level list) is skipped by the dump call itself.
_LEAD_OWNED_SECTION_KEYS: Dict[str, frozenset] = {
    "moat_competition": frozenset({"dimensions"}),
    "revenue_engine": frozenset({"segments", "period", "revenue_unit", "total_revenue",
                                 "intersegment_eliminations", "gross_reported_revenue",
                                 "reporting_currency", "currency"}),
    "revenue_forecast": frozenset({"cagr", "eps_growth", "cagr_span", "eps_growth_span",
                                   "beat_summary", "forecast_analyst_count"}),
    "key_management": frozenset({"officers", "top_holders"}),
    "wall_street_consensus": frozenset({"caydex_fair_value", "hedge_fund_smart_money"}),
}
# A measured market size is shown at its own year and never projected (owner decision 2026-10-22,
# "Measured only"). `future_tam` / `future_year` on a measured row are a backward industry rate
# compounded forward (kept only for old iOS builds), so the model never sees them: a "$244B by
# 2031" in chat was a projection the card no longer shows. A company's earnings-call quote keeps
# its pair — that target is what the company said.
_PROJECTED_TAM_KEYS = frozenset({"future_tam", "future_year"})
# On a company quote stored with `tam_basis`, `current_year` is the report's generation year,
# not a year the company stated; the dump keeps `tam_year` instead.
_QUOTE_UNSTATED_YEAR_KEYS = frozenset({"current_year"})
_COMPANY_TAM_QUOTE_LABEL = "Earnings call quote"
# `cagr_5yr` is a nominal rate over its stored window (2017-2024 for Census: seven years, not
# five); dumped under its own name, the model said "5-year CAGR". Renamed in the dump only.
_GROWTH_RATE_DUMP_KEY = "avg_growth_pct_per_year"
# The card's projected pair (2026-10-22, owner: "data from today year to the next 5 year"): a
# measured Census value scaled along a public-domain path. The figures lead states it as ONE
# labelled line (`_market_row_figures`): on a full report the moat section's dump budget runs out
# before `market_dynamics`, so a dumped key never reached the model. Lead-owned, so dropped from
# the dump (the source label and basis name the agencies, which the model must not name anyway).
_PROJECTION_KEYS = frozenset({
    "projection_basis", "projection_year", "projection_tam", "projection_target_year",
    "projection_target_tam", "projection_rate_pct", "projection_source_label",
    "projection_year_label", "projection_target_year_label",
})
_MARKET_ROW_LEAD_KEYS = frozenset({"market_size_label", "scope_note"})
# On a complete GLOBAL row (2026-10-24) the card shows the world market and its rate, not the US
# Census figure or its growth history: those leave the dump too, or the model answers "how big
# is the chip market?" with the unlabelled US $116B the card no longer shows.
_US_MEASURED_KEYS_ON_GLOBAL_ROW = frozenset({
    "current_tam", "future_tam", "current_year", "future_year", "tam_year", "tam_target_year",
    "cagr_5yr", "cagr_start_year", "cagr_end_year", "tam_scope", "tam_source_label",
    "growth_source_label", "source_grain",
})

_FigSpec = Tuple[str, List[str], int]   # (head, whole items, cap): one lead line


def _is_complete_global_row(md: Any) -> bool:
    """`industry_global_market.is_complete_global_row` — the PDF's and iOS's test (imported
    lazily: it reads a pinned table module this resolver otherwise never loads)."""
    try:
        from app.services.industry_global_market import is_complete_global_row
    except Exception as e:  # noqa: BLE001 — a broken import means no global lead, loudly
        logger.error("chat: global market row check unavailable (%s: %s) — no global lead",
                     type(e).__name__, e)
        return False
    return is_complete_global_row(md)


def _fig_float(value: Any) -> Optional[float]:
    """A report figure as a float, or None (bool, non-numeric, NaN, ±inf, implausibly large)."""
    f = _finite_float(value)
    return f if f is not None and abs(f) < _FIG_MAX_ABS else None


def _fig_amount(value: float) -> str:
    """An amount as text: comma-grouped, one decimal, no trailing ".0", never "-0"."""
    text = f"{value:,.1f}"
    if text.endswith(".0"):
        text = text[:-2]
    return "0" if text == "-0" else text


def _fig_pct(value: float, signed: bool = False) -> str:
    """A percentage with one decimal; a value that rounds to zero is "0.0", never "-0.0"."""
    v = round(value, 1) + 0.0
    return f"{v:+.1f}%" if signed else f"{v:.1f}%"


def _fig_label(value: Any, cap: int) -> Optional[str]:
    """A figure-bearing string (a value, a period, a date) as one grounding token, WHOLE or
    None: `_clean_label` would cut a long one on a word boundary, and a cut "1,234,567" or
    "Q1 '26" is a wrong figure, not a shorter one."""
    text = _clean_label(value, 10 * cap)
    return text if text and len(text) <= cap else None


def _currency_code(value: Any) -> Optional[str]:
    """The ONE shared currency rule (`app.utils.currency.currency_code`): " twd " → "TWD",
    garbage → None. Report values are already normalised by the collector; this keeps an older
    stored report, or a hand-built payload, from reading differently here."""
    return currency_code(value)


def _fit_items_counted(head: str, items: List[str], cap: int,
                       sep: str = "; ") -> Tuple[Optional[str], int]:
    """`_fit_items` plus how many items it kept (the lead logs a cut)."""
    if cap <= 0:
        return None, 0
    if not items:
        return (head if head and len(head) <= cap else None), 0
    kept: List[str] = []
    for i, item in enumerate(items):
        room_for_more = 0 if i == len(items) - 1 else len(_FIG_MORE)
        if len(head) + len(sep.join(kept + [item])) + room_for_more > cap:
            break
        kept.append(item)
    if not kept:
        return None, 0
    line = head + sep.join(kept)
    return (line + _FIG_MORE if len(kept) < len(items) else line), len(kept)


def _fit_items(head: str, items: List[str], cap: int, sep: str = "; ") -> Optional[str]:
    """`head` plus as many WHOLE items as fit in `cap` characters, "; …" marking a cut list.
    An item is never cut (a cut "4,502.5" reads "4,50"). With no items the head is the whole
    line. None when nothing honest fits."""
    return _fit_items_counted(head, items, cap, sep)[0]


def _fair_value_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """Cay's published estimate, read from the payload AFTER the kill switch
    (`strip_caydex_if_disabled` leaves no block while DCF is off), always labelled."""
    ws = report.get("wall_street_consensus")
    dcf = ws.get("caydex_fair_value") if isinstance(ws, dict) else None
    if not isinstance(dcf, dict):
        return []
    status = dcf.get("status")
    if status == "refused":
        reason = _clean_label(dcf.get("refusal_reason"), 160)
        line = "Caydex fair value: none published for this report" + (f" — {reason}" if reason else ".")
        return [(line, [], _FIG_FAIR_VALUE_CAP)]
    value = _fig_float(dcf.get("fair_value"))
    if status != "ok" or value is None or value <= 0:
        return []
    code = _currency_code(dcf.get("currency"))
    head = f"Caydex fair value: {_num(value)}{' ' + code if code else ''} per share ({_FAIR_VALUE_LABEL})"
    items: List[str] = []
    low, high = _fig_float(dcf.get("range_low")), _fig_float(dcf.get("range_high"))
    if low is not None and high is not None and 0 < low <= high:
        items.append(f"range {_num(low)}–{_num(high)}")
    as_of = _fig_label(dcf.get("as_of"), 24)
    if as_of:
        items.append(f"as of {as_of}")
    method = _clean_label(dcf.get("method"), 48)
    if method:
        items.append(f"method: {method}")
    for key, label in (("discount_rate_pct", "discount rate"), ("terminal_growth_pct", "terminal growth")):
        pct = _fig_float(dcf.get(key))
        if pct is not None:
            items.append(f"{label} {_num(pct)}%")
    alt = _fig_float(dcf.get("alternative_value"))
    if alt is not None and alt > 0:
        items.append(f"revenue-based cross-check {_num(alt)}")
    return [(head + "; ", items, _FIG_FAIR_VALUE_CAP) if items else (head + ".", [], _FIG_FAIR_VALUE_CAP)]


def _moat_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """Every moat pillar (iOS decodes name / score / peer_score / source): score of 10, the peer
    score beside it, and the provenance when it is not the measured tier."""
    mc = report.get("moat_competition")
    dims = mc.get("dimensions") if isinstance(mc, dict) else None
    if not isinstance(dims, list):
        return []
    rows: List[Tuple[str, float, Optional[float], Any]] = []
    seen = set()
    for d in dims[:_FIG_SCAN_ROWS]:
        if len(rows) >= _FIG_PILLARS_MAX:
            break
        if not isinstance(d, dict):
            continue
        name = _clean_label(d.get("name"), _FIG_NAME_CAP)
        score = _threat_score(d.get("score"))   # any 0-10 score: bool / NaN / out of range → None
        if not name or score is None or name.lower() in seen:
            continue
        seen.add(name.lower())
        # A report built from 2026-10-28 says where its peer point came from: only the
        # industry's own average is a peer figure. The AI's guess and the 5.0 placeholder
        # are never quoted as "vs peers" (the Insight follows the same rule). An older
        # report carries no tag and keeps its old reading.
        peer_source = d.get("peer_source")
        peer = (
            _threat_score(d.get("peer_score"))
            if peer_source is None or peer_source == "industry" else None
        )
        rows.append((name, score, peer, d.get("source")))
    if not rows:
        return []
    # The PDF's rule (`pdf_charts`): a pillar set whose peer scores are all 0 draws no peer line.
    has_peer = any(peer for _n, _s, peer, _src in rows)
    items: List[str] = []
    for name, score, peer, source in rows:
        text = f"{name} {_num(score)}"
        if has_peer and peer is not None:
            text += f" vs peers {_num(peer)}"
        tag = _PILLAR_SOURCE_TAG.get(source) if isinstance(source, str) else None
        if tag:
            text += f" ({tag})"
        items.append(text)
    # Every pillar an AI estimate: the card reads "Moat Not Measured", so chat must not grade the
    # moat from them. A report from before the tags, or with a retired tier, reads as it did.
    unmeasured = all(src == "ai_legacy" for *_rest, src in rows)
    head = (
        "Moat not measured, never grade it. Moat pillars (score out of 10): "
        if unmeasured else "Moat pillars (score out of 10): "
    )
    return [(head, items, _FIG_MOAT_CAP)]


def _fig_year(value: Any) -> Optional[int]:
    """A plain 1990..2100 year (int, or a 4-digit string), else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and len(value.strip()) == 4 and value.strip().isdigit():
        value = int(value.strip())
    return value if isinstance(value, int) and 1990 <= value <= 2100 else None


def _fig_billions(value: Any) -> Optional[str]:
    f = _fig_float(value)
    return f"${_fig_amount(f)}B" if f is not None and f > 0 else None


def _market_row_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """The Moat card's market row as the card shows it (2026-10-22): a MEASURED row only (a
    company quote stays in the dump with its own words) — the projected pair when the report
    carries a complete one, else the measured value at its year; the measured growth window; the
    scope line. Names no agency (the source labels are vendors to the model, like the TAM's)."""
    mc = report.get("moat_competition")
    md = mc.get("market_dynamics") if isinstance(mc, dict) else None
    if not isinstance(md, dict) or md.get("tam_basis") != "measured":
        return []
    label = _clean_label(md.get("market_size_label"), 40) or "industry market size"
    items: List[str] = []
    start, target = _fig_year(md.get("projection_year")), _fig_year(md.get("projection_target_year"))
    s_val, t_val = _fig_billions(md.get("projection_tam")), _fig_billions(md.get("projection_target_tam"))
    rate = _fig_float(md.get("projection_rate_pct"))
    global_basis = md.get("projection_basis") == "global_estimate"
    if global_basis and _is_complete_global_row(md):
        # A GLOBAL row (owner 2026-10-24): the card shows the worldwide market and its rate in
        # place of the US figure and the US growth history, so neither is stated here (and both
        # leave the dump, `_without_lead_figures`). "Estimated from" holds for all four rows: the
        # 2031 values extend a stated rate, and the digital row is derived from a stated share.
        items.append(f"{s_val} ({start}) → {t_val} ({target}), worldwide, estimated from published "
                     f"government figures, {rate:+.1f}%/yr (current dollars)")
        scope = _clean_label(md.get("scope_note"), 140)
        if scope:
            items.append(f"scope: {scope}")
        return [(f"Market row on the card ({label}): ", items, _FIG_MARKET_CAP)]
    measured = _fig_billions(md.get("current_tam"))
    year = _fig_year(md.get("tam_year"))
    if measured is None or year is None:
        return []
    if global_basis:
        # A damaged global row: the card draws the measured US value under its legacy header
        # with no scope line (iOS `isBrokenGlobalRow`, the PDF alike) — state exactly that.
        return [("Market row on the card (industry market size): ",
                 [f"{measured} ({year}), measured — no projection for this industry"], _FIG_MARKET_CAP)]
    if (None not in (start, target, s_val, t_val, rate) and year < start < target):
        items.append(f"{s_val} ({start}) → {t_val} ({target}), projected at {rate:+.1f}%/yr "
                     f"(current dollars, from public US government projections)")
        items.append(f"measured {measured} ({year})")
    else:
        items.append(f"{measured} ({year}), measured — no projection for this industry")
    growth = _fig_float(md.get("cagr_5yr"))
    g0, g1 = _fig_year(md.get("cagr_start_year")), _fig_year(md.get("cagr_end_year"))
    if growth is not None and g0 is not None and g1 is not None and g0 < g1:
        items.append(f"avg growth {growth + 0.0:+.1f}%/yr {g0}–{g1}")
    scope = _clean_label(md.get("scope_note"), 140)
    if scope:
        items.append(f"scope: {scope}")
    return [(f"Market row on the card ({label}): ", items, _FIG_MARKET_CAP)]


def _segment_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """Up to six revenue segments, largest first: amount, share of total revenue, prior year —
    with the breakdown's period, unit and currency (the report's own currency code when it
    carries one, else "reporting currency": nothing is converted)."""
    eng = report.get("revenue_engine")
    if not isinstance(eng, dict):
        return []
    segs = eng.get("segments")
    rows: List[Tuple[str, float, Optional[float]]] = []
    seen = set()
    if isinstance(segs, list):
        # A report stored before 2026-12-21 carries the raw XBRL keys ("Wafer [member]"); the
        # report screen and its PDF read it through `apply_display_patches`. Report chat names a
        # segment the same way (2026-12-24, OTHER-3), through the SAME function, for the names
        # only: that patch's factor-severity mapping is not applied to the chat's grounding.
        from app.services.report_display_patches import _patched_segments

        segs = _patched_segments(segs) or segs
        for s in segs[:_FIG_SCAN_ROWS]:
            if not isinstance(s, dict):
                continue
            name = _clean_label(s.get("name"), _FIG_NAME_CAP)
            current = _fig_float(s.get("current_revenue"))
            if not name or current is None or name.lower() in seen:
                continue
            seen.add(name.lower())
            rows.append((name, current, _fig_float(s.get("previous_revenue"))))
    if not rows:
        return []
    rows.sort(key=lambda r: r[1], reverse=True)   # stable: equal amounts keep payload order
    total = _fig_float(eng.get("total_revenue"))
    total = total if total is not None and total > 0 else None
    items: List[str] = []
    for name, current, previous in rows[:_FIG_SEGMENTS_MAX]:
        bits: List[str] = []
        # A share only of a positive total, and never one above 100% (a corrupt row).
        if total is not None and 0 <= current <= total:
            bits.append(_fig_pct(current / total * 100))
        # 0.0 is the collector's "no prior-year figure" (no FY-1 record; always for
        # "Unallocated"), and iOS shows a prior only when it is > 0 (`hasPriorAnchor`).
        if previous is not None and previous > 0:
            bits.append(f"prior yr {_fig_amount(previous)}")
        items.append(f"{name} {_fig_amount(current)}" + (f" ({', '.join(bits)})" if bits else ""))
    head_bits: List[str] = []
    period = _fig_label(eng.get("period"), 20)
    if period:
        head_bits.append(period)
    money = (_currency_code(eng.get("reporting_currency")) or _currency_code(eng.get("currency"))
             or "reporting currency")
    # Every stored segment figure is in MILLIONS, whatever the report's own `revenue_unit` says:
    # reports built before 2026-10-01 label the same values "Billions" (2026-12-20).
    head_bits.append(f"Millions of {money}")
    gross = _fig_float(eng.get("gross_reported_revenue"))
    gross = gross if gross is not None and gross > 0 else None
    if total is not None and gross is not None:
        head_bits.append(f"% = share of segment revenue {_fig_amount(total)}, after interest paid out")
        head_bits.append(f"reported revenue of {_fig_amount(gross)} includes that interest")
    elif total is not None:
        head_bits.append(f"% = share of total revenue {_fig_amount(total)}")
    elim = _fig_float(eng.get("intersegment_eliminations"))
    if elim is not None and elim > 0:
        head_bits.append(f"intersegment sales of {_fig_amount(elim)} removed in consolidation")
    return [(f"Revenue segments ({'; '.join(head_bits)}), largest first: ", items, _FIG_SEGMENTS_CAP)]


_ProjRow = Tuple[int, str, Dict[str, Any]]   # (payload index, period label, projection row)
# The collector's stored growth rate per projected field (0.0 = "unknown").
_STORED_GROWTH_KEY = {"revenue": "cagr", "eps": "eps_growth"}
# The fiscal years a stored rate spans ("FY2025–FY2030E"); present on reports from 2026-11-14.
_STORED_SPAN_KEY = {"revenue": "cagr_span", "eps": "eps_growth_span"}


def _stored_growth(value: Any) -> Optional[float]:
    """A stored `cagr` / `eps_growth` as a rate, or None for the collector's 0.0 "unknown" (and for
    NaN, ±inf, a bool, a string or an implausible magnitude)."""
    f = _fig_float(value)
    return f if f is not None and f != 0 and abs(f) < _CAGR_MAX_ABS else None


def _chained_ratio(rows: List[_ProjRow], field: str, k0: int, k1: int) -> Optional[float]:
    """rows[k1] / rows[k0] for `field`, chained from the per-row YoY changes (`<field>_yoy_pct`,
    which the collector computed from the UNROUNDED estimates). None when a link is missing —
    each row must be the next payload row (a dropped row breaks the chain), every base positive
    (a YoY off a non-positive base is not a ratio), every YoY finite — or when the chain disagrees
    with the rounded projections themselves (a corrupt YoY is never compounded into a rate)."""
    ratio = 1.0
    for k in range(k0 + 1, k1 + 1):
        prev_src, _prev_period, prev = rows[k - 1]
        src, _period, row = rows[k]
        base, value = _fig_float(prev.get(field)), _fig_float(row.get(field))
        yoy = _fig_float(row.get(f"{field}_yoy_pct"))
        if (src != prev_src + 1 or base is None or base <= 0 or value is None or value <= 0
                or yoy is None or yoy <= -100):
            return None
        ratio *= 1.0 + yoy / 100.0
    v0, v1 = _fig_float(rows[k0][2].get(field)), _fig_float(rows[k1][2].get(field))
    if v0 is None or v1 is None or not math.isfinite(ratio):
        return None
    # The rounded endpoints bound the true ratio; each YoY carries its own 0.05pp rounding.
    slack = 1.001 ** (k1 - k0)
    low = max(v1 - _PROJECTION_ROUNDING, 0.0) / (v0 + _PROJECTION_ROUNDING)
    high = (v1 + _PROJECTION_ROUNDING) / (v0 - _PROJECTION_ROUNDING) if v0 > _PROJECTION_ROUNDING \
        else math.inf
    return ratio if low / slack <= ratio <= high * slack else None


def _projection_growth(rows: List[_ProjRow], field: str, stored: Optional[float],
                       complete: bool) -> Optional[Tuple[float, str, str]]:
    """(rate %/yr, first period, last period) for `field` across the projections, or None.

    Used for reports WITHOUT a stored span (before 2026-11-14), whose STORED rate (`cagr` /
    `eps_growth`) the collector computed from the unrounded estimates over this same visible
    window — so it is stated whenever it is a real number and the window is intact (every
    payload row kept, both endpoints positive), labelled with the window's first and last
    period. A newer report's rate spans the Future Forecast chart's own bars and carries that
    span (`cagr_span`); `_forecast_figures` states it with that label instead. Its 0.0 means
    "unknown" (an endpoint without a positive estimate) and is never stated: the rate is then
    recomputed over the positive points — chained from the per-row YoY when every link is there,
    else from the rounded projections only when their rounding cannot move it by more than
    `_CAGR_MAX_ERROR_PP`. The span is the fiscal-year difference when both labels are years (a
    non-increasing pair → None: unsorted rows), else the row distance."""
    if len(rows) < 2:
        return None
    if complete and stored is not None:
        v0, v1 = _fig_float(rows[0][2].get(field)), _fig_float(rows[-1][2].get(field))
        if v0 is not None and v0 > 0 and v1 is not None and v1 > 0:
            return stored, rows[0][1], rows[-1][1]
    points: List[Tuple[int, str, float]] = []
    for k, (_src, period, p) in enumerate(rows):
        v = _fig_float(p.get(field))
        if v is not None and v > 0:
            points.append((k, period, v))
    if len(points) < 2:
        return None
    (k0, p0, v0), (k1, p1, v1) = points[0], points[-1]
    y0, y1 = _FISCAL_YEAR.fullmatch(p0), _FISCAL_YEAR.fullmatch(p1)
    years = int(y1.group(1)) - int(y0.group(1)) if y0 and y1 else k1 - k0
    if years <= 0:
        return None
    try:
        ratio = _chained_ratio(rows, field, k0, k1)
        if ratio is None:
            low = (v1 - _PROJECTION_ROUNDING) / (v0 + _PROJECTION_ROUNDING)
            if v0 <= _PROJECTION_ROUNDING or low <= 0:
                return None
            high = (v1 + _PROJECTION_ROUNDING) / (v0 - _PROJECTION_ROUNDING)
            if (high ** (1.0 / years) - low ** (1.0 / years)) * 100.0 > _CAGR_MAX_ERROR_PP:
                return None
            ratio = v1 / v0
        rate = (ratio ** (1.0 / years) - 1.0) * 100.0
    except (OverflowError, ZeroDivisionError, ValueError):
        return None
    return (rate, p0, p1) if math.isfinite(rate) and abs(rate) < _CAGR_MAX_ABS else None


def _timeline_eps_adjusted(rf: Dict[str, Any]) -> bool:
    """True when the report's Earnings Timeline plots a reported year on ADJUSTED EPS that
    differs from its GAAP figure (the collector sets `eps_gaap_label` only then)."""
    rows = rf.get("annual_timeline")
    return isinstance(rows, list) and any(
        isinstance(r, dict) and not r.get("is_forecast") and r.get("eps_basis") == "adjusted"
        and isinstance(r.get("eps_gaap_label"), str) and r["eps_gaap_label"] not in ("", "N/A")
        for r in rows
    )


def _forecast_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """The forward analyst forecast, labelled as the analysts' estimate, with its growth rate:
    the stored one the card shows, or one recomputed from the projections when the collector
    stored 0.0 for "unknown" (`_projection_growth`)."""
    rf = report.get("revenue_forecast")
    if not isinstance(rf, dict):
        return []
    projections = rf.get("projections")
    rows: List[_ProjRow] = []
    seen = set()
    if isinstance(projections, list):
        for src, p in enumerate(projections[:_FIG_SCAN_ROWS]):
            if not isinstance(p, dict) or p.get("is_forecast") is False:
                continue
            period = _fig_label(p.get("period"), 12)
            if not period or period in seen:   # a repeated period is a corrupt row
                continue
            seen.add(period)
            rows.append((src, period, p))
    # The stored rate describes the WHOLE window: usable only when no row was dropped.
    complete = isinstance(projections, list) and len(rows) == len(projections)
    years: List[str] = []
    for _src, period, p in rows:
        bits: List[str] = []
        rev = _fig_float(p.get("revenue"))
        rev_label = _fig_label(p.get("revenue_label"), 16) if rev is not None and rev > 0 else None
        if rev_label:
            bits.append(f"revenue {rev_label}")
        eps = _fig_float(p.get("eps"))   # 0.0 is the collector's "no estimate"; a loss keeps its sign
        eps_label = _fig_label(p.get("eps_label"), 16) if eps is not None and eps != 0 else None
        if eps_label:
            bits.append(f"EPS {eps_label}")
        if bits:
            years.append(f"{period} {', '.join(bits)}")
    growth: List[str] = []
    # Since 2026-11-14 the EPS rate can start at a reported year plotted on ADJUSTED EPS, while
    # this chat's financials tool gives GAAP EPS: named, so the two are never mixed.
    eps_word = "adjusted EPS" if _timeline_eps_adjusted(rf) else "EPS"
    for field, label in (("revenue", "revenue"), ("eps", eps_word)):
        stored = _stored_growth(rf.get(_STORED_GROWTH_KEY[field]))
        span = _fig_label(rf.get(_STORED_SPAN_KEY[field]), 24)
        measured = _fig_float(rf.get(_STORED_GROWTH_KEY[field])) if span else None
        if measured is not None and abs(measured) < _CAGR_MAX_ABS:
            # The rate the report prints, over the chart's own fiscal years (2026-11-14). A
            # span means MEASURED, so 0.0 is a flat outlook, stated as such. The projections
            # window below is a different span: labelling this rate with its first and last
            # period would put it on years it was not measured over.
            growth.append(f"{label} CAGR {span} {_fig_pct(measured)}/yr")
            continue
        cagr = _projection_growth(rows, field, None if span else stored, complete)
        if cagr is not None:
            rate, first, last = cagr
            growth.append(f"{label} CAGR {first}–{last} {_fig_pct(rate)}/yr")
    if not years and not growth:
        return []
    items = growth[:]
    count = rf.get("forecast_analyst_count")
    if isinstance(count, int) and not isinstance(count, bool) and 0 < count < 10_000:
        items.append(f"{count:,} analysts on the nearest year")
    items.extend(years)
    return [("Forward forecasts (analyst estimate): ", items, _FIG_FORECAST_CAP)]


def _track_record_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """The beat/miss summary plus the last four reported quarters (EPS surprise vs estimate),
    oldest first — the order the collector stores them in."""
    rf = report.get("revenue_forecast")
    if not isinstance(rf, dict):
        return []
    rows = rf.get("earnings_track_record")
    items: List[str] = []
    if isinstance(rows, list):
        for r in rows[-_FIG_SCAN_ROWS:]:
            if not isinstance(r, dict):
                continue
            period = _fig_label(r.get("period"), 16)
            surprise = _fig_float(r.get("surprise_percent"))
            if not period or surprise is None:
                continue
            result = r.get("result") if r.get("result") in ("beat", "miss", "met") else None
            # A report stored before `result` existed has `beat` alone, which is False for a
            # met quarter too: only a surprise that SHOWS negative may be called a miss (a
            # -0.04% prints "+0.0%", and "miss +0.0%" contradicts itself).
            if result is None and r.get("beat") is True:
                result = "beat"
            elif result is None and r.get("beat") is False and round(surprise, 1) < 0:
                result = "miss"
            items.append(f"{period} {result + ' ' if result else ''}{_fig_pct(surprise, signed=True)}")
        items = items[-_FIG_TRACK_ROWS:]
    summary = _fig_label(rf.get("beat_summary"), 40)
    if items:
        head = ("Earnings vs analyst EPS estimates ("
                + (f"{summary}; " if summary else "") + "last reported quarters, oldest first): ")
        return [(head, items, _FIG_TRACK_CAP)]
    if summary:
        return [(f"Earnings vs analyst EPS estimates: {summary}.", [], _FIG_TRACK_CAP)]
    return []


def _ownership_text(value: Any) -> Optional[str]:
    """A holding as the report shows it ("1.0M", or a number), or None for "—" / zero."""
    if isinstance(value, str):
        text = _fig_label(value, 16)
        return text if text and any(c in "123456789" for c in text) else None
    f = _fig_float(value)
    return _fig_amount(f) if f is not None and f > 0 else None


def _manager_item(row: Any, top_holder: bool) -> Optional[Tuple[str, str]]:
    """(dedupe key, item) for one officer / holder: "Name (Title): 1.0M shares, 0.43%"."""
    if not isinstance(row, dict):
        return None
    name = _clean_label(row.get("name"), _FIG_NAME_CAP)
    if not name or name.lower() == "data unavailable":   # the collector's placeholder row
        return None
    title = _clean_label(row.get("title"), 64 if top_holder else 48)
    if top_holder and title and title.lower() in _REDUNDANT_HOLDER_TITLES:
        title = None   # each row's own percent says it
    holding: List[str] = []
    shares = _ownership_text(row.get("ownership"))
    if shares:
        every_class = row.get("every_class") is True
        holding.append(f"{shares} shares" + (
            " (every class, direct or not, by Form 4)" if every_class else ""))
    direct = _fig_float(row.get("percent_owned"))
    beneficial = _fig_float(row.get("percent_ownership")) if top_holder else None
    if top_holder:
        known = [p for p in (beneficial, direct) if p is not None and p > 0]
        if known and max(known) < _MIN_HOLDER_PCT:
            return None
    # A filed percent under 1 beside a real direct stake is a unit slip (0.1 for a 4.86%
    # holder): the direct percent speaks instead.
    if beneficial is not None and _MIN_HOLDER_PCT <= beneficial <= 100:
        holding.append(f"{_num(beneficial)}% beneficial")
    elif direct is not None and 0 < direct <= 100:
        # An officer line's head says what the bare % is; a holder's says it in words.
        holding.append(f"{_num(direct)}% of shares" if top_holder else f"{_num(direct)}%")
    item = name + (f" ({title})" if title else "") + (f": {', '.join(holding)}" if holding else "")
    return name.lower(), item


def _institution_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """The net change over all 13F filers, with its unit: all the page shows and all that is known.

    The stored block also holds `total_buy` and `total_sell`. In a report from before 2026-12-28
    they are estimates (Apple: 3,555 and 3,422 for a net of +133 million shares), in a newer one
    the net-buying quarters alone, and the dump gave them to the model with no unit."""
    street = report.get("wall_street_consensus")
    flow = street.get("hedge_fund_smart_money") if isinstance(street, dict) else None
    summary = flow.get("summary") if isinstance(flow, dict) else None
    net = _fig_float(summary.get("total_net_flow")) if isinstance(summary, dict) else None
    quarters = flow.get("flow_data") if isinstance(flow, dict) else None
    if net is None or (not net and isinstance(quarters, list) and quarters
                       and not any(flow_row_has_activity(q) for q in quarters)):
        return []   # no quarter with a number: the page says there is no data, the 0 is a placeholder
    period = _clean_label(summary.get("period_description"), 24) or "recent quarters"
    side = "net buying" if net > 0 else "net selling" if net < 0 else "no net change"
    amount = f" of {_num(round(abs(net), 2) or abs(net))} million shares" if net else ""
    return [(f"Institutions (13F filings, {period}): {side}{amount} (a net only; what they bought "
             "and sold is not known).", [], _FIG_INSTITUTIONS_CAP)]


def _management_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """Officers in the stored order (the collector's role rank: CEO, CFO, COO, …) and the 13D/G
    holders (some under 5%: a tagged 10% owner is listed at any filed stake). Each line names its REAL basis (final review 2026-10-09 — it used to say "as of the
    report date"): an officer's figure is the direct balance right after that person's latest
    Form 4 (`roster_from_holdings`, which can be a year before the report), and a holder's is
    from its latest 13D/G filing (which can be years old). Where somebody holds two share classes
    and both are counted, their own item says so. A list longer than the line's limit
    says how many it shows ("first 5 of 9"), so a missing officer reads as not shown, never as
    absent."""
    km = report.get("key_management")
    if not isinstance(km, dict):
        return []
    specs: List[_FigSpec] = []
    for key, top, limit, label, note, cap in (
        ("officers", False, _FIG_OFFICERS_MAX, "Officers, in role order",
         "direct holdings after each one's latest Form 4, not as of the report date; % of "
         "shares outstanding", _FIG_OFFICERS_CAP),
        ("top_holders", True, _FIG_TOP_HOLDERS_MAX, "Top holders, 13D/G filers",
         "each one's latest 13D/G filing, may predate the report", _FIG_TOP_HOLDERS_CAP),
    ):
        rows = km.get(key)
        if not isinstance(rows, list):
            continue
        items: List[str] = []
        seen = set()
        for row in rows[:_FIG_SCAN_ROWS]:
            built = _manager_item(row, top)
            if built is None or built[0] in seen:
                continue
            seen.add(built[0])
            items.append(built[1])
        if items:
            shown = f"first {limit} of {len(items)}; " if len(items) > limit else ""
            specs.append((f"{label} ({shown}{note}): ", items[:limit], cap))
    return specs


def _metric_value(value: Any) -> Optional[str]:
    if isinstance(value, str):
        text = _fig_label(value, 24)
        return text if text and text.lower() not in _FIG_EMPTY_VALUES else None
    f = _fig_float(value)
    return _num(f) if f is not None else None


def _metric_item(m: Dict[str, Any]) -> Optional[str]:
    """One card metric as "Gross Margin 77.30% (industry avg 64.3%)", or None.

    The wire label is peer-worded first (`peer_worded_metric_name`: an INDUSTRY median is the
    industry's, as on the 1.1 card — the wire keeps "sector" for shipped iOS builds), then its
    peer suffix is restated compactly (`_METRIC_PEER_SUFFIX`). A label too long to state whole is
    dropped, never cut: its suffix carries a figure. A label with no recognised suffix is kept
    as it is."""
    label = (_fig_label(m.get("label"), _FIG_METRIC_LABEL_CAP)
             or _fig_label(m.get("name"), _FIG_METRIC_LABEL_CAP))
    value = _metric_value(m.get("value"))
    if not label or not value:
        return None
    label = peer_worded_metric_name(SimpleNamespace(name=label, peer_level=m.get("peer_level")))
    peer = _METRIC_PEER_SUFFIX.search(label)
    if peer is None:
        return f"{label} {value}"
    name = label[:peer.start()].strip()
    if not name:
        return None
    median = _fig_label(peer.group(2), 24)
    return f"{name} {value}" + (f" ({peer.group(1)} {median})" if median else "")


def _fundamentals_figures(report: Dict[str, Any]) -> List[_FigSpec]:
    """The fundamentals cards as the report shows them: title, stars of 5, the verdict, and each
    metric's value with its peer median (the card's display strings; history arrays never)."""
    cards = report.get("fundamental_metrics")
    if not isinstance(cards, list):
        return []
    specs: List[_FigSpec] = []
    for card in cards[:_FIG_SCAN_ROWS]:
        if len(specs) >= _FIG_CARDS_MAX:
            break
        if not isinstance(card, dict):
            continue
        title = _clean_label(card.get("title"), 32)
        if not title:
            continue
        items: List[str] = []
        metrics = card.get("metrics")
        if isinstance(metrics, list):
            # A stored Valuation card from before Price-card payload v8 (2026-10-09) can hold a
            # yield that is not 1 / its P/E (C: 13.75 beside 8.09%). Left out, never re-derived:
            # the report on screen shows the stored figure (`without_unpaired_yield`).
            metrics = without_unpaired_yield(metrics, report.get("symbol"))
            for m in metrics[:_FIG_METRICS_MAX]:
                item = _metric_item(m) if isinstance(m, dict) else None
                if item:
                    items.append(item)
        bits: List[str] = []
        stars = _fig_float(card.get("star_rating"))
        if stars is not None and stars.is_integer() and 1 <= stars <= 5:
            bits.append(f"{int(stars)}/5 stars")
        verdict = _clean_label(card.get("quality_label"), 80)
        if verdict and verdict.lower() not in _FIG_EMPTY_VALUES:
            bits.append(verdict)
        if not items and not bits:
            continue
        head = f"{title} card" + (f" ({'; '.join(bits)})" if bits else "")
        specs.append((head + ": ", items, _FIG_CARD_CAP) if items else (head + ".", [], _FIG_CARD_CAP))
    return specs


# (builder, group cap) in priority order — see the block comment above. The cards precede the
# officers: "what is the ROE / debt-to-equity?" is asked far more than the fifth officer's stake.
_FIGURE_GROUPS = (
    (_fair_value_figures, _FIG_FAIR_VALUE_CAP),
    (_moat_figures, _FIG_MOAT_CAP),
    (_market_row_figures, _FIG_MARKET_CAP),
    (_segment_figures, _FIG_SEGMENTS_CAP),
    (_forecast_figures, _FIG_FORECAST_CAP),
    (_track_record_figures, _FIG_TRACK_CAP),
    (_fundamentals_figures, _FIG_CARDS_CAP),
    (_institution_figures, _FIG_INSTITUTIONS_CAP),
    (_management_figures, _FIG_OFFICERS_CAP + _FIG_TOP_HOLDERS_CAP),
)


def _fig_line_name(head: str) -> str:
    """A lead line's name for a log message ("Health card", "Officers, in role order")."""
    return _cap(re.split(r" \(|: ", head, maxsplit=1)[0], 40)


def _report_figures_lead(report: Any) -> List[str]:
    """The report's figures as labelled lines, ≤ `_REPORT_FIGURES_LEAD_CAP` characters joined.

    A group with nothing usable — a legacy report without the section, a malformed row, a NaN —
    is left out (never a "0", never "None"), and a group that raises costs only itself. A line
    the room forced to drop items, or to leave out, is logged at WARNING (one record per lead):
    the figure it lost is then "not included here" to the model, so the cut must be visible."""
    if not isinstance(report, dict):
        return []
    out: List[str] = []
    used = 0
    cuts: List[str] = []
    for build, group_cap in _FIGURE_GROUPS:
        try:
            specs = build(report)
        except Exception as e:   # one malformed group must never cost the block
            logger.warning(
                "chat_context: report figures group %s skipped for %r (%s: %r)",
                build.__name__, _log_ref(report.get("symbol"), 32), type(e).__name__,
                _log_ref(e, 200), exc_info=True,
            )
            continue
        group_used = 0
        for head, items, cap in specs:
            newline = 1 if out else 0
            room = min(cap, group_cap - group_used, _REPORT_FIGURES_LEAD_CAP - used - newline)
            line, kept = _fit_items_counted(head, items, room)
            if line is None:
                cuts.append(f"{_fig_line_name(head)} left out")
                continue
            if kept < len(items):
                cuts.append(f"{_fig_line_name(head)} {kept}/{len(items)} items")
            out.append(line)
            used += len(line) + newline
            group_used += len(line) + 1
    if cuts:
        logger.warning(
            "chat_context: report figures lead for %r cut for space (%d chars): %r",
            _log_ref(report.get("symbol"), 32), used, _log_ref("; ".join(cuts), 400),
        )
    return out


_CONGRESS_UNAVAILABLE_NOTE = "Congressional trading data couldn't be loaded for this report."
_CONGRESS_PARTIAL_NOTE = "Congressional trading data may be incomplete."
# The caller's plan does not include Congress (`report_congress_gate`, owner 2026-12-21): the
# ownership tool's mechanism (a note where the block was) and its guard clause.
_CONGRESS_LOCKED_NOTE = (
    f"{CONGRESS_LOCKED_LINE} If asked about them, say they are included with Pro and Max; never "
    "say there were none, and never name a member of Congress or describe any of their trades."
)
_YIELDS_UNKNOWN_NOTE = "Dividend and buyback yields are not available for this report."
# With `yields_known` False the yields are 0.0 placeholders and both verdicts were read off them.
_UNKNOWN_YIELD_KEYS = frozenset({
    "dividend_yield", "buyback_yield", "total_yield", "dividend_status", "buyback_status",
})


def _has_congress_rows(congress: Any) -> bool:
    if not isinstance(congress, dict):
        return False
    return bool(congress.get("trades")) or any(
        (_fig_float(congress.get(k)) or 0) > 0 for k in ("num_buyers", "num_sellers")
    )


def _with_unread_data_said(report: Any) -> Any:
    """The dump's report with its "could not be read" flags turned into words (2026-12-20).

    `hidden_market_signals.congress_unavailable` becomes the sentence the app and the PDF print,
    so a failed feed never reaches the model as "no congressional trades" (an empty block goes
    with it). `capital_allocation.yields_known` False takes the 0.0 yields and the verdicts
    read off them out and says they are not available (the per-quarter series is never dumped).
    A macro threat level nobody measured is left out: the block's headline says so.
    A Congress block the caller's plan does not include (`congress_locked`, set by
    `report_congress_gate`) becomes the lock note, so the model answers "included with Pro and
    Max" and never "there were none"; the gate already withheld the block itself.
    The bare flags never reach the dump. Never mutates its input."""
    if not isinstance(report, dict):
        return report
    out = dict(report)
    hidden = out.get("hidden_market_signals")
    if is_congress_locked(hidden):
        node = {k: v for k, v in hidden.items()
                if k not in ("congress", "congress_unavailable", *_CONGRESS_LOCK_KEYS)}
        node["congress_note"] = _CONGRESS_LOCKED_NOTE
        out["hidden_market_signals"] = node
    elif isinstance(hidden, dict) and (
            "congress_unavailable" in hidden or any(k in hidden for k in _CONGRESS_LOCK_KEYS)):
        # A lock pair that does not lock (None / False) is a bare flag too, dropped like it.
        node = {k: v for k, v in hidden.items()
                if k != "congress_unavailable" and k not in _CONGRESS_LOCK_KEYS}
        if hidden.get("congress_unavailable") is True:
            if _has_congress_rows(node.get("congress")):
                node["congress_note"] = _CONGRESS_PARTIAL_NOTE
            else:
                node.pop("congress", None)
                node["congress_note"] = _CONGRESS_UNAVAILABLE_NOTE
        out["hidden_market_signals"] = node
    insider = out.get("insider_data")
    cap = insider.get("capital_allocation") if isinstance(insider, dict) else None
    if isinstance(cap, dict) and "yields_known" in cap:
        block = {k: v for k, v in cap.items() if k != "yields_known"}
        if cap["yields_known"] is False:
            block = {k: v for k, v in block.items() if k not in _UNKNOWN_YIELD_KEYS}
            block["yields_note"] = _YIELDS_UNKNOWN_NOTE
        out["insider_data"] = {**insider, "capital_allocation": block}
    macro = out.get("macro_data")
    if macro_level_unmeasured(macro):
        out["macro_data"] = {k: v for k, v in macro.items() if k != "overall_threat_level"}
    return out


def _is_company_tam_quote(md: Dict[str, Any]) -> bool:
    """Whether a market_dynamics block's TAM pair is a company's own earnings-call quote: the stored
    `tam_basis`, or (a report stored before that key) the earnings-call source label."""
    basis = md.get("tam_basis")
    if basis is not None:
        return basis == "company_quote"
    return md.get("tam_source_label") == _COMPANY_TAM_QUOTE_LABEL


def _without_lead_figures(report: Any) -> Any:
    """The report minus `_LEAD_OWNED_SECTION_KEYS`, for the dump: a section is found by the exact
    name the lead reads it under; its child keys match case-insensitively, like every key list
    here. Also drops a projected market size (`_PROJECTED_TAM_KEYS`) unless the pair is a
    company's stated quote. Never mutates its input."""
    if not isinstance(report, dict):
        return report
    out = dict(report)
    for section, keys in _LEAD_OWNED_SECTION_KEYS.items():
        node = out.get(section)
        if isinstance(node, dict):
            out[section] = {k: v for k, v in node.items()
                            if not (isinstance(k, str) and k.lower() in keys)}
    moat = out.get("moat_competition")
    md = moat.get("market_dynamics") if isinstance(moat, dict) else None
    if isinstance(md, dict):
        drop = frozenset() if _is_company_tam_quote(md) else _PROJECTED_TAM_KEYS
        if md.get("tam_basis") == "company_quote":
            # A quote's years are only those it STATES (tam_year / tam_target_year):
            # current_year is the generation year, and a future pair without a stated
            # target year is not something the company said.
            drop = drop | _QUOTE_UNSTATED_YEAR_KEYS
            if md.get("tam_target_year") is None:
                drop = drop | _PROJECTED_TAM_KEYS
        drop = drop | _PROJECTION_KEYS
        if md.get("tam_basis") == "measured":
            drop = drop | _MARKET_ROW_LEAD_KEYS
            if _is_complete_global_row(md):
                drop = drop | _US_MEASURED_KEYS_ON_GLOBAL_ROW
        out["moat_competition"] = {**moat, "market_dynamics": {
            _dump_key(k): _dump_year(k, v)
            for k, v in md.items() if not (isinstance(k, str) and k.lower() in drop)
        }}
    return out


def _dump_key(key: Any) -> Any:
    """A market_dynamics key under its dump name (`cagr_5yr` held a 7-year window)."""
    return _GROWTH_RATE_DUMP_KEY if key == "cagr_5yr" else key


def _dump_year(key: Any, value: Any) -> Any:
    """A market_dynamics `*_year` number as plain digits: the flattener comma-groups every int,
    and `tam_year: 2,024` is not a year. Anything else is returned unchanged."""
    if not (isinstance(key, str) and key.lower().endswith("_year")) or isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        value = int(value)
    return str(value) if isinstance(value, int) else value


def _rank_of(rank: Dict[str, int], k: Any) -> int:
    """Sort key for an ORDERED priority list: listed keys in list order, then every other
    string key (stable, payload order), then non-string keys (skipped by the walker)."""
    if not isinstance(k, str):
        return len(rank) + 1
    return rank.get(k.lower(), len(rank))


def _render_line(key: str, value: str) -> str:
    return f"{key}: {value}" if key else value


def _flatten_for_grounding(
    payload: Any, max_chars: int, str_cap: int = _STR_CAP, skip_top: Tuple[str, ...] = (),
    priority_top: Tuple[str, ...] = (), *, fair: bool = False,
    child_priority: Optional[Dict[str, Tuple[str, ...]]] = None,
) -> str:
    """Render a JSON-ish payload (a cached dict / a ``model_dump`` / an article dict) to compact
    ``key: value`` grounding lines. Drops ``_DROP_KEYS`` anywhere in the tree + ``skip_top`` at the top
    level + ``_SECTION_DROP_KEYS`` among one top-level section's direct children +
    ``_SECTION_DEEP_DROP_KEYS`` anywhere inside one section (all case-insensitive), truncates long
    strings to ``str_cap``, caps total output at ``max_chars``, and NEVER raises (a bad node is
    skipped). Lists are inlined (scalars) or walked per-item (dicts), both capped at 12 elements so one
    long array can't blow the budget.

    ``priority_top`` is an ORDERED list: its top-level keys are emitted first, in that order, then
    every other key in payload order. It used to be a yes/no split that kept the PAYLOAD's order, and
    a report read back from JSONB stores keys shortest-first — so `macro_data` led every report dump
    and spent the whole budget before the moat, revenue and Wall Street sections were reached.

    ``fair=True`` (opt-in; TICKER_REPORT) budgets per SECTION instead of first-come:
      * inside a section, children are ordered narrative-first, at every depth: the keys
        ``child_priority`` lists for that dict's DOTTED PATH (``"section"``, ``"section.child"``,
        ``"section.items[*]"`` — see ``_path_key``) in that order, then scalars before dicts/lists;
      * a first pass gives each present priority section up to ``max_chars // sections``; the
        text or list line the share runs out on is shortened into what is left of it, so every
        section's narrative shows (a number waits for the next pass);
      * a key starting with "_" is internal (a provenance stamp, a collection instant) and is
        dropped at every depth;
      * the rest is handed out ONE line per section per round, in priority order, with every
        non-priority key last;
      * a numeric value is never cut (a cut "180.25" reads "18") — it is dropped instead; text is cut
        only on a word boundary (``_cap``), a list only between elements; output ≤ ``max_chars``.
    Off by default, so every other screen's output is unchanged."""
    if max_chars <= 0:
        return ""
    skip_top_l = {s.lower() for s in skip_top}
    rank = {s.lower(): i for i, s in enumerate(priority_top)}
    child_rank_by_path = {
        _path_key(str(path)): {c.lower(): i for i, c in enumerate(children)}
        for path, children in (child_priority or {}).items()
    }

    def _scalar(v: Any) -> Optional[Tuple[str, str]]:
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return None
            if fair:
                return _cap(s, str_cap), _LINE_TEXT
            return ((s[:str_cap] + "…") if len(s) > str_cap else s), _LINE_TEXT
        n = _num(v)
        return (n, _LINE_NUM) if n is not None else None

    def _lines(o: Any, prefix: str, top: bool = False,
               section_drop: Tuple[frozenset, Tuple[str, ...]] = _NO_SECTION_DROP,
               deep_drop: frozenset = _NO_DEEP_DROP) -> Iterator[Tuple[str, str, str, Tuple[str, ...]]]:
        """Yield ``(key, value, kind, list_parts)`` per grounding line, depth-first."""
        if isinstance(o, dict):
            drop_names, drop_prefixes = section_drop
            items = list(o.items())
            if top:
                if rank:   # emit high-value narratives before a bulky early section
                    items.sort(key=lambda kv: _rank_of(rank, kv[0]))
            elif fair:     # narrative-first: listed children, then scalars before containers
                cr = child_rank_by_path.get(_path_key(prefix)) if child_rank_by_path else None
                items.sort(key=lambda kv: (
                    _rank_of(cr, kv[0]) if cr else 0,
                    1 if isinstance(kv[1], (dict, list)) else 0,
                ))
            for k, v in items:
                if not isinstance(k, str):
                    continue
                kl = k.lower()
                if kl in _DROP_KEYS or (top and kl in skip_top_l):
                    continue
                if fair and kl.startswith("_"):
                    continue
                if kl in drop_names or (drop_prefixes and kl.startswith(drop_prefixes)):
                    continue
                if kl in deep_drop:
                    continue
                if v is None or v == "" or v == [] or v == {}:
                    continue
                key = f"{prefix}.{k}" if prefix else k
                if isinstance(v, (dict, list)):
                    # A section's drop list applies to ITS direct children only (never deeper);
                    # its deep-drop set, and nothing else, follows the walk all the way down.
                    if top:
                        child_drop = _SECTION_DROP_KEYS.get(kl, _NO_SECTION_DROP)
                        child_deep = _SECTION_DEEP_DROP_KEYS.get(kl, _NO_DEEP_DROP)
                        yield from _lines(v, key, section_drop=child_drop, deep_drop=child_deep)
                    else:
                        yield from _lines(v, key, deep_drop=deep_drop)
                else:
                    sv = _scalar(v)
                    if sv is not None:
                        yield key, sv[0], sv[1], ()
        elif isinstance(o, list):
            if all(not isinstance(x, (dict, list)) for x in o):   # pure-scalar list → inline
                vals = [s[0] for s in (_scalar(x) for x in o[:12]) if s is not None]
                if vals:
                    joined = ", ".join(vals)
                    if len(joined) > 600:   # one list line must not dominate / overshoot the cap
                        joined = joined[:600].rsplit(", ", 1)[0] + ", …"
                    yield prefix, joined, _LINE_LIST, tuple(vals)
            else:                                                 # mixed / dict list → per item
                for i, item in enumerate(o[:12]):
                    yield from _lines(item, f"{prefix}[{i}]", deep_drop=deep_drop)
        else:                                                     # a scalar reached via a list item
            sv = _scalar(o)
            if sv is not None:
                yield prefix, sv[0], sv[1], ()

    if not fair:
        lines: List[str] = []
        remaining = max_chars
        try:
            for key, value, _kind, _parts in _lines(payload, "", top=True):
                line = _render_line(key, value)
                lines.append(line)
                remaining -= len(line) + 1
                if remaining <= 0:
                    break
        except Exception as e:   # a malformed node must never drop the whole grounding block
            logger.debug("chat_context: flatten stopped early (%s: %s)", type(e).__name__, e)
        return "\n".join(lines)
    return _fair_flatten(payload, max_chars, rank, _lines)


def _shrink_line(key: str, value: str, kind: str, parts: Tuple[str, ...], room: int) -> Optional[str]:
    """The longest honest version of a line that costs ≤ ``room`` (its newline included), or None.
    A number is never shortened; text is cut on a word boundary; a list only between elements."""
    head = len(key) + 2 if key else 0
    avail = room - 1 - head                      # chars left for the value itself
    if kind == _LINE_NUM or avail < _MIN_CUT_CHARS:
        return None
    if kind == _LINE_LIST:
        kept: List[str] = []
        for part in parts:
            if len(", ".join(kept + [part])) + 3 > avail:   # + ", …"
                break
            kept.append(part)
        return _render_line(key, ", ".join(kept) + ", …") if kept else None
    cut = _cap(value, avail - 1)                 # `_cap` may append one "…"
    if not cut or cut == "…" or len(cut) > avail:
        return None
    return _render_line(key, cut)


def _fair_flatten(payload: Any, max_chars: int, rank: Dict[str, int], lines_of) -> str:
    """The ``fair=True`` budget of `_flatten_for_grounding` — see its docstring."""
    capacity = max_chars + 1                     # every line costs len + 1 (its newline)
    collect_limit = 2 * capacity                 # no section can use more than the whole budget

    def _collect(gen, label: str, limit: int) -> Tuple[List[Tuple[str, str, str, Tuple[str, ...]]], int]:
        out: List[Tuple[str, str, str, Tuple[str, ...]]] = []
        size = 0
        try:
            for line in gen:
                out.append(line)
                size += len(_render_line(line[0], line[1])) + 1
                if size > limit:
                    break
        except Exception as e:   # a malformed node costs its section's tail, never the block
            logger.warning(
                "chat_context: fair flatten stopped section %r early (%s: %s)",
                _log_ref(label, 64), type(e).__name__, e,
            )
        return out, size

    sections: List[List[Tuple[str, str, str, Tuple[str, ...]]]] = []
    rest_gens = []
    if isinstance(payload, dict):
        items = sorted(payload.items(), key=lambda kv: _rank_of(rank, kv[0]))
        for k, v in items:
            if not isinstance(k, str):
                continue
            # Each top-level key is walked as a one-key payload, so the walker applies its
            # top-level rules (skip_top, drop keys, the section drops) exactly as it does
            # for the whole dict.
            gen = lines_of({k: v}, "", top=True)
            if k.lower() in rank:
                section, _size = _collect(gen, k, collect_limit)
                if section:
                    sections.append(section)
            else:
                rest_gens.append((k, gen))
    else:
        rest_gens.append(("", lines_of(payload, "", top=True)))
    n_priority = len(sections)

    # Every non-priority key shares ONE trailing section, in payload order.
    rest: List[Tuple[str, str, str, Tuple[str, ...]]] = []
    rest_size = 0
    for label, gen in rest_gens:
        if rest_size > collect_limit:
            break
        chunk, size = _collect(gen, label, collect_limit - rest_size)
        rest.extend(chunk)
        rest_size += size
    if rest:
        sections.append(rest)

    taken: List[List[str]] = [[] for _ in sections]
    pos = [0] * len(sections)
    used = 0

    # Pass 1 — each priority section's fair share.
    if n_priority:
        share = capacity // n_priority
        for si in range(n_priority):
            s_used = 0
            lines = sections[si]
            while pos[si] < len(lines):
                key, value, kind, parts = lines[pos[si]]
                line = _render_line(key, value)
                cost = len(line) + 1
                if s_used + cost <= share and used + cost <= capacity:
                    taken[si].append(line)
                    pos[si] += 1
                    s_used += cost
                    used += cost
                    continue
                # The share runs out mid-line: a text / list line is shortened into what is
                # left of it (so every section's narrative shows, even if cut); a number is
                # never cut and waits for pass 2.
                short = _shrink_line(key, value, kind, parts, min(share - s_used, capacity - used))
                if short is not None:
                    taken[si].append(short)
                    used += len(short) + 1
                    pos[si] += 1
                break

    # Pass 2 — round-robin, one line per section per round, priority order, the rest last.
    progressed = True
    while progressed and used < capacity:
        progressed = False
        for si, lines in enumerate(sections):
            if pos[si] >= len(lines):
                continue
            progressed = True
            key, value, kind, parts = lines[pos[si]]
            pos[si] += 1
            line = _render_line(key, value)
            cost = len(line) + 1
            if used + cost <= capacity:
                taken[si].append(line)
                used += cost
                continue
            short = _shrink_line(key, value, kind, parts, capacity - used)
            if short is not None:
                taken[si].append(short)
                used += len(short) + 1
            # else: dropped — a number is never cut, and a stub is noise

    return "\n".join(line for section in taken for line in section)


class ChatContextResolver:
    """Dispatches {context_type, reference_id} → compact grounding text."""

    async def resolve(
        self,
        context_type: Optional[str],
        reference_id: Optional[str],
        client_context: Optional[str] = None,
        user_id: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        user_tier: Optional[str] = None,
    ) -> Optional[str]:
        """`user_tier` is the caller's plan (`user["tier"]`). Only TICKER_REPORT reads it, to
        gate the report's Congress block (`report_congress_gate`): None — the default — "free"
        and anything unrecognised stay LOCKED, like the ownership tool's gate.

        `meta` (optional out-param): facts about WHAT was grounded, beside the block itself.
        Two keys, both TICKER_REPORT only: `report_persona_key` — the persona of the row the block
        was built from (its stored `agent` tag), which decides the report chat's mode voice — and
        `report_as_of` — the report's own as-of date (`_report_date`), which the web-results
        caveat names. PORTFOLIO writes its `portfolio_*` keys (`portfolio_chat_context`).
        COMMODITY writes `grounding_incomplete` True when the screen's figures did not load.
        `client_text_appended` is different: the CALLER must put the key there first (False).
        Its presence says the caller knows an ETF / CRYPTO / INDEX block may END with text the
        app wrote and keeps such a turn out of the shared deep-dive cache; without the key
        nothing is appended. Written
        only when the handler finished inside the ceiling: a timed-out or failed resolve leaves
        it untouched, so a late-finishing shielded task can never change a turn already built."""
        if not context_type:
            return client_context
        ctype = context_type.strip().upper()
        if ctype in _NO_CONTEXT:
            return client_context
        # BOOK has no backend text (book content is bundled in the iOS app), so
        # the client sends a context string (title/author + the passage) we pass through.
        if ctype == "BOOK":
            return client_context

        handler = self._dispatch().get(ctype)
        if handler is None:
            logger.warning(
                "chat_context: unknown context_type=%r (ref=%r) — using client context",
                _log_ref(context_type, 64), _log_ref(reference_id, 128),
            )
            return client_context

        # TICKER_REPORT and PORTFOLIO are the screens whose grounding is OWNER-SCOPED (the
        # caller's own frozen report row; the caller's own portfolio), so they are the only
        # handlers that take an identity. Special-cased here rather than widening every
        # signature with a parameter the others would ignore.
        handler_meta: Dict[str, Any] = {}
        if ctype == "TICKER_REPORT":
            coro = self._resolve_ticker_report(
                reference_id, client_context, user_id=user_id, meta=handler_meta,
                user_tier=user_tier,
            )
        elif ctype == "PORTFOLIO":
            # Never the client's string (a CONTROL context): the handler builds the block from
            # the caller's own rows, or the turn is ungrounded.
            coro = self._resolve_portfolio(
                reference_id, client_context, user_id=user_id, meta=handler_meta,
            )
        elif ctype == "UPDATES_SCOPE":
            # Its stored Insights card may be web-sourced (the jump search, 2026-10-28): the
            # handler says so in `meta`, and the turn is then kept out of the grounding audit
            # and the refund judge (Brave §3(b)(xiii): never evaluate an AI answer built on web
            # results).
            coro = self._resolve_updates_scope(reference_id, client_context, meta=handler_meta)
        elif ctype == "COMMODITY":
            coro = self._resolve_commodity(reference_id, client_context, meta=handler_meta)
        elif ctype in _TAB_EXCERPT_CONTEXT:
            excerpt = (_client_tab_excerpt(client_context)
                       if meta is not None and "client_text_appended" in meta else "")
            if excerpt:
                handler_meta["client_text_appended"] = True
            coro = handler(self, reference_id, client_context, excerpt=excerpt)
        else:
            coro = handler(self, reference_id, client_context)

        try:
            # SHIELDED, like `_run_tool_handler` and `_deterministic_widget`: the ceiling
            # abandons THIS caller's wait, it must not cancel the work. The handler is
            # usually the LEADER of a shared detail build (`get_index_detail` / `get_etf_detail`
            # / `get_crypto_detail` `_inflight`), and a cancelled leader handed every
            # joiner — the screen itself, the widget batch — "fetch was cancelled".
            block = await asyncio.wait_for(
                asyncio.shield(coro),
                timeout=_RESOLVE_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "chat_context: resolve TIMED OUT (>%.1fs) for %r/%r — likely a cold "
                "detail-cache recompute; proceeding ungrounded",
                _RESOLVE_TIMEOUT_SECONDS, _log_ref(context_type, 64), _log_ref(reference_id, 128),
            )
            return None if ctype in _CONTROL_CONTEXT else client_context
        except Exception as e:
            logger.warning(
                "chat_context: resolve failed for %r/%r: %s: %s — degrading to client context",
                _log_ref(context_type, 64), _log_ref(reference_id, 128), type(e).__name__, e,
            )
            return None if ctype in _CONTROL_CONTEXT else client_context
        # Copied only HERE, after the handler returned inside the ceiling (see the docstring).
        if meta is not None and handler_meta:
            if not block:
                handler_meta.pop("client_text_appended", None)   # there was no block to end
            meta.update(handler_meta)
        if ctype in _CONTROL_CONTEXT:
            return block
        return block or client_context

    # ── Dispatch table ──────────────────────────────────────────────
    @classmethod
    def _dispatch(cls):
        return {
            "TICKER_REPORT": cls._resolve_ticker_report,
            "STOCK": cls._resolve_stock,
            "ETF": cls._resolve_etf,
            "CRYPTO": cls._resolve_crypto,
            "INDEX": cls._resolve_index,
            "COMMODITY": cls._resolve_commodity,
            "MONEY_MOVES_ARTICLE": cls._resolve_money_move,
            "JOURNEY_LESSON": cls._resolve_journey_lesson,
            "UPDATES_SCOPE": cls._resolve_updates_scope,
            "PORTFOLIO": cls._resolve_portfolio,
        }

    async def _resolve_portfolio(
        self,
        reference_id: Optional[str],
        client_context: Optional[str] = None,
        *,
        user_id: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """One portfolio the CALLER owns → the PORTFOLIO DATA block, else None.

        `client_context` is ignored on purpose (a CONTROL context). Without an identity — the
        generic dispatch call shape — it grounds nothing. Every gate (the switch, the
        endpoint/service hooks, the consent, ownership) lives in `portfolio_chat_context`;
        imported lazily, like the other handlers' services."""
        if not user_id:
            return None
        from app.services.portfolio_chat_context import resolve_portfolio_grounding

        return await resolve_portfolio_grounding(reference_id, user_id=user_id, meta=meta)

    @staticmethod
    def _as_dict(obj: Any) -> Dict[str, Any]:
        """Best-effort dict view for the dump (a Pydantic model → model_dump; a dict → itself)."""
        if isinstance(obj, dict):
            return obj
        dump = getattr(obj, "model_dump", None)
        if callable(dump):
            try:
                return dump()
            except Exception:
                return {}
        return {}

    # ── TICKER_REPORT ────────────────────────────────────────────────
    async def _resolve_ticker_report(
        self,
        reference_id: Optional[str],
        client_context: Optional[str],
        user_id: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        user_tier: Optional[str] = None,
    ) -> Optional[str]:
        """Ground the chat in the report the user is ACTUALLY LOOKING AT.

        `user_tier` (see `resolve`) gates the report's Congress block on the caller's plan
        (owner 2026-12-21, "Gate it like Holders"): a plan without it grounds on the gated copy,
        whose lock `_with_unread_data_said` turns into a note — never a member, a figure or the
        Congress-derived insight. Applied to the loaded report only, never to a cache.

        `meta` (see `resolve`) receives `report_persona_key`: the persona of the row the block
        is built from, read from its stored `agent` tag — the report chat's mode voice follows
        the report actually grounded, not the reference segment (an installed build opening a
        report from a notification sends `warren_buffett` whatever the report is). Set only
        when a report resolved and its tag is a known persona (legacy `dalio` included).

        `reference_id` is `"TICKER|persona"` or `"TICKER|persona|<report_id>"`.

        The report id half matters because reports are FROZEN point-in-time
        snapshots while `ticker_report_cache` is CLOSE-ALIGNED: `get_cached_report`
        returns None for any row written before the most recent weekday 18:00 ET.
        Grounding on that cache alone therefore had two failure modes, both silent:

          * After the next close, a saved report from the Reports tab resolved to
            None, and `chat_service` fell through to LIVE stock enrichment — so
            "Chat with the report…" answered about today's quote while the user read
            a three-week-old analysis.
          * Before it, the cache could hold a NEWER regeneration of the same
            (ticker, persona), so the answer cited numbers that are not on screen.

        The user's own `research_reports` row is immutable history and is exactly
        what Path A rendered, so it is preferred. The lookup is filtered by
        `user_id` as well as `id`: a report id is a bare UUID with no other access
        control, and an unscoped read here would turn the chat into an oracle for
        anyone else's report.
        """
        if not reference_id:
            return None
        from app.services.agents.persona_config import AGENT_TAG_TO_KEY, persona_key_from_tag

        parts = [p.strip() for p in reference_id.split("|")]
        ticker = (parts[0] if parts else "").upper()
        segment = parts[1] if len(parts) > 1 else ""
        persona = segment.lower()
        # CURRENT tags only (no legacy `dalio`): this key looks up TODAY's shared cache row.
        # An unknown string passes through and simply misses, never grounding on another persona.
        persona = AGENT_TAG_TO_KEY.get(persona, persona) or _DEFAULT_PERSONA
        report_id = parts[2] if len(parts) > 2 and parts[2] else None
        if not ticker:
            return None

        from app.services import ticker_report_cache

        report = None
        if report_id and user_id:
            report = await self._stored_report_for_user(report_id, user_id)
        if not report:
            report = await ticker_report_cache.get_cached_report(ticker, persona)
        # Kill switch: never ground the chat on a published estimate the switch has withdrawn.
        from app.services.dcf_report_gate import (
            strip_caydex_if_disabled, wall_street_insight_is_for_this_card,
        )
        report = strip_caydex_if_disabled(report)
        # The section's insight reaches the model only when the user can see it: beside the
        # estimate it was written with (the rule the app card and the PDF use). Checked on the
        # RAW section, before the flattener drops the analyst fields the rule reads.
        ws = report.get("wall_street_consensus") if isinstance(report, dict) else None
        if isinstance(ws, dict) and ws.get("wall_street_insight") \
                and not wall_street_insight_is_for_this_card(ws):
            report = {**report, "wall_street_consensus": {**ws, "wall_street_insight": None}}
        if not report or not isinstance(report, dict):
            logger.info(
                "chat_context: no report for %s/%s (report_id=%s) — chat proceeds ungrounded",
                ticker, persona, report_id,
            )
            return None
        # A COPY when the plan is locked (the loaded row or cache entry is never changed).
        report = gate_report_congress(report, user_tier, user_id=user_id)

        # The grounded report's OWN persona (its stored tag; legacy tags are a method, fine
        # for a voice). Logged when it disagrees with the reference — the visible trace of an
        # old build's notification route, where the voice now follows the report.
        stored_agent = report.get("agent")
        grounded_persona = persona_key_from_tag(stored_agent, include_legacy=True)
        ref_persona = persona_key_from_tag(segment, include_legacy=True)
        if grounded_persona is None:
            logger.warning(
                "chat_context: report for %r (report_id=%r) carries no known persona tag "
                "agent=%r — report chat voice falls back to the reference segment (ref=%r)",
                _log_ref(ticker, 32), _log_ref(report_id, 64), _log_ref(stored_agent, 32),
                _log_ref(reference_id, 128),
            )
        else:
            if meta is not None:
                meta["report_persona_key"] = grounded_persona
            # A reference that names no known persona (empty → the default lookup) claims
            # nothing, so it cannot disagree.
            if ref_persona is not None and ref_persona != grounded_persona:
                logger.warning(
                    "chat_context: report persona mismatch for %r (report_id=%r) — the "
                    "grounded report is %s, the reference says %s (ref=%r); the chat voice "
                    "follows the grounded report",
                    _log_ref(ticker, 32), _log_ref(report_id, 64), grounded_persona, ref_persona,
                    _log_ref(reference_id, 128),
                )

        # LEAD — guarantee the highest-value, most-asked facts survive the cap.
        lead: List[str] = [
            f"The user is viewing the in-depth Cay research report for "
            f"{_clean_label(report.get('company_name'), _COMPETITOR_NAME_CAP) or ticker} ({ticker})."
        ]
        # The report is a frozen snapshot: its figures are as of this close, not today.
        dated = _report_date(report)
        if dated:
            lead.append(f"Report dated {dated}.")
            # The same as-of date for the code-authored web-results caveat ("Your report reflects
            # data as of …", `chat_security.finalize_answer_notes`). Copied to the caller's meta
            # only when this handler finished inside the ceiling (see `resolve`).
            if meta is not None:
                meta["report_as_of"] = dated
        score = _finite_float(report.get("quality_score"))
        # 0-100 scale (iOS renders /100). A /10 label told Gemini "72/10", poisoning grounding.
        # A bool / NaN / ±inf is not a score ("nan/100" would reach the model).
        if score is not None:
            lead.append(f"Overall quality score: {display_score(score)}/100.")
        pa = report.get("price_action")
        if isinstance(pa, dict):
            narrative = pa.get("narrative")
            narrative = narrative.strip() if isinstance(narrative, str) else ""
            if narrative:
                bits: List[str] = []
                change = _finite_float(pa.get("change_pct"))
                if change is not None:   # NaN / ±inf never become "+inf%"
                    window = _clean_label(pa.get("window_label"), 60)
                    bits.append(f"{change:+.1f}%" + (f" over {window}" if window else ""))
                tag = _clean_label(pa.get("tag"), 60)
                if tag:
                    bits.append(tag)
                head = f"Recent price movement ({'; '.join(bits)}): " if bits else "Recent price movement: "
                lead.append(head + _cap(narrative, _MAX_REPORT_MODULE))
        summary = report.get("executive_summary_text")
        summary = summary.strip() if isinstance(summary, str) else ""
        if summary:
            lead.append("Executive summary: " + _cap(summary, _MAX_REPORT_SUMMARY))
        # The thesis rides in the lead, not the fair dump: its two lists are ~750 chars on a
        # real report, and an equal section share (~330) kept only the bear case — "what is
        # the bull case?" then read as missing from the report.
        lead.extend(_thesis_lead(report))
        lead.extend(_competitor_lead(report))
        # The figures (pillars, segments, cards, earnings, forecast, officers, fair value), read
        # from `report` AFTER the kill switch above, so a withdrawn estimate never leads.
        lead.extend(_report_figures_lead(report))

        # DUMP — every other section the user can see (assessment, revenue, moat, ownership,
        # Wall Street, macro, critical factors) minus the lead keys, the figures the lead
        # carries, and the heavy chart/price arrays.
        dump = _flatten_for_grounding(
            _with_unread_data_said(_without_lead_figures(_without_unmeasured_guidance(report))),
            _REPORT_DUMP_CAP,
            skip_top=_REPORT_SKIP_TOP,
            # ORDERED, and budgeted FAIRLY: a report read back from JSONB stores its keys
            # shortest-first, so `macro_data` came first and spent the whole budget before
            # the moat, revenue and Wall Street sections were reached. Each section now gets
            # a share, narrative children first; macro is last because its brief is the
            # most generic. Unlisted top-level keys share what is left.
            priority_top=_REPORT_PRIORITY,
            fair=True,
            child_priority=_REPORT_CHILD_PRIORITY,
        )
        parts = list(lead)
        if dump:
            parts.append("Report data the user can see (an excerpt; long sections are shortened):\n" + dump)
        # Scoped to the REPORT (owner 2026-11-14: report chat answers questions beyond the report
        # too — the trusted report rule says how). The "\nAnswer grounded in THIS report" prefix
        # is the split marker tests read.
        parts.append(
            "Answer grounded in THIS report for questions about it, and never invent figures. If "
            "part of the report is not in this excerpt, say it was not included here, never that "
            "the report lacks it."
        )
        return "\n".join(parts)

    @staticmethod
    async def _stored_report_for_user(
        report_id: str, user_id: str
    ) -> Optional[Dict[str, Any]]:
        """The caller's OWN frozen `ticker_report_data`, or None.

        Owner-scoped by `user_id` — see `_resolve_ticker_report`. Never raises: a
        Supabase blip must degrade to the shared cache, not break the chat turn.
        Runs the sync client in a thread so it cannot block the event loop.
        """
        def _query() -> Optional[Dict[str, Any]]:
            try:
                from app.database import get_supabase

                row = (
                    get_supabase()
                    .table("research_reports")
                    .select("ticker_report_data")
                    .eq("id", report_id)
                    .eq("user_id", user_id)
                    .eq("status", "completed")
                    .limit(1)
                    .execute()
                )
                data = (row.data or [{}])[0].get("ticker_report_data")
                return data if isinstance(data, dict) else None
            except Exception as e:
                logger.warning(
                    "chat_context: stored report lookup failed for %s: %s: %s",
                    report_id, type(e).__name__, e,
                )
                return None

        return await asyncio.to_thread(_query)

    # ── UPDATES_SCOPE (the Updates tab: Insights card, headlines, news-tone trend) ──
    async def _resolve_updates_scope(
        self,
        reference_id: Optional[str],
        client_context: Optional[str],
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """Ground an "Ask Cay AI" opened from the Updates tab on what that tab shows.

        `reference_id` is the scope — a ticker, a coin pair or `__MARKET__` — optionally
        followed by `|ETF` (see `updates_scope_class_hint`). Three cache reads, run together
        and each allowed to fail on its own: the stored Insights card, the feed's in-window
        headlines (with Cay AI's label where one exists) and the News Tone card — ONE 90-day
        trend read, cut into the card's 7D / 30D / 90D windows (counts, net score, tone word,
        and how far back the scored headlines on file go — `since_phrase`, never a "first
        scored" date the 120-day log cannot vouch for), plus the day-level detail of the window the chart
        showed (`window=7|30|90` in the client context; else 30). The tone card has no "Ask"
        button of its own since 2026-10-05 (TestFlight 1.0 (11)): a question about tone is
        asked from the Insights card, so every window has to be here. Nothing is generated:
        the card is only ever written by the sweeper, and the trend is a GROUP BY over stored
        labels.

        It mirrors `GET /updates/feed` so the model is told what the user actually sees: the
        headline window is the feed's (no subject filter; holdings filings and law-firm
        solicitations left out, as the endpoint's card gate leaves them out), the stored
        card is "on screen" only when the feed has in-window news (the endpoint hides it
        otherwise), and a scope with
        no stored card is described as showing the plain "Latest headlines" list. Returns
        None when nothing at all was read, so the "Updates feed" source pill is not claimed
        for an answer grounded on nothing.

        A card written with the jump search's web pages (2026-10-28) is read like any other —
        the owner chose that Ask Cay sees what the card shows — but labelled as drawing on web
        search results, and ``meta["web_assisted_card"]`` is set so the turn is never audited
        or judged (Brave §3(b)(xiii)).

        A card written from those pages ALONE (``web_only``, 2026-11-12) follows the feed's
        own same-day rule through the SAME helper (`web_only_card_visible`): on screen only
        on the ET day it was written — over an empty window too, and never on a later day,
        even when the window has news (the feed then shows the headline list instead). It is
        labelled as coming from web search results, not "partly". On a later day the model
        gets ONE line saying such a card exists and is not on screen — never its headline,
        sentiment or bullets, so chat cannot restate an earlier day's web-derived cause the
        app no longer shows.

        A MOVE card (2026-11-27, `insight_move`) written today says what it is on its card
        line: a company card names what drove today's move, a market card's story is one
        Caydex confirmed, and a no-cause card says no news explained the move when it was
        written, so the model answers from its own tools. A no-cause card from an EARLIER ET
        day (a coin's: over 24 h old — its move is a rolling 24 h) is hidden by the feed (the
        headline list shows instead), so it is "not on screen" here too; a company or market
        card from an earlier day reads as an ordinary card.
        """
        scope = _updates_scope(reference_id)
        if scope is None:
            logger.warning("chat_context: invalid UPDATES_SCOPE ref=%r", _log_ref(reference_id, 64))
            return None

        from datetime import datetime, timezone

        from app.services.news_cache_service import (
            MARKET_SCOPE,
            get_news_cache_service,
            is_crypto_scope,
        )
        from app.services.insight_move import KIND_NONE
        from app.services.news_insight_service import (
            PRIMARY_WINDOW_HOURS,
            get_news_insight_service,
            select_recent_corpus,
            web_only_card_visible,
        )
        from app.services.news_sentiment_trend_service import (
            TREND_DAYS,
            get_news_sentiment_trend_service,
            open_since,
            summarize_tone,
        )
        from app.utils.market_hours import ET

        is_market = scope == MARKET_SCOPE
        now = datetime.now(timezone.utc)

        async def _card():
            cards = await get_news_insight_service().get_cards([scope])
            return cards.get(scope)

        async def _feed_window():
            rows = (await asyncio.to_thread(
                get_news_cache_service().get_cached_bulk, [scope], 25,
            )).get(scope) or []
            # No subject filter: this is the window the feed endpoint shows and builds its
            # fallback card from. The subject-filtered corpus only feeds the AI card, and a
            # ticker whose coverage is all peer wraps would otherwise read as "no news" under
            # a timeline full of it. Holdings filings and law-firm solicitations ARE left
            # out (by the selector, as on the card and the endpoint's show/hide gate), so
            # "on screen" below agrees with the endpoint and the model is never handed
            # them to restate as news; the label says so.
            recent, _hours = select_recent_corpus(rows, now)
            return recent

        # The window the chart was SHOWING when the chat was opened (iOS sends `window=N`):
        # it gets the day-level detail. Every window's totals are grounded regardless.
        window = updates_trend_window(client_context)

        async def _trend():
            # The WIDEST window, once: the 7D and 30D answers are exact cuts of it (same day
            # rule, same tracking start, same partial days, same history status), and the app
            # reads the same 90-day entry, so this is usually a memory hit.
            data = await get_news_sentiment_trend_service().get_trend(
                scope, max(TREND_DAYS), now=now,
            )
            return summarize_tone(
                data, focus_days=window, today=now.astimezone(ET).date(),
                partial_from=open_since(now),
            )

        card, feed_recent, trend_text = await asyncio.gather(
            _card(), _feed_window(), _trend(), return_exceptions=True,
        )
        for label, result in (("card", card), ("headlines", feed_recent), ("trend", trend_text)):
            if isinstance(result, Exception):
                logger.warning(
                    "chat_context: UPDATES_SCOPE %s read failed for %s: %s: %s",
                    label, scope, type(result).__name__, result,
                )
        card = card if isinstance(card, dict) else None
        feed_recent = feed_recent if isinstance(feed_recent, list) else []
        trend_text = trend_text if isinstance(trend_text, str) else None

        headline_lines: List[str] = []
        for row in feed_recent[:_UPDATES_MAX_HEADLINES]:
            title = _cap(str(row.get("headline") or ""), _UPDATES_HEADLINE_CAP)
            if not title:
                continue
            stamp = _et_stamp(row.get("published_at"), now)
            label = row.get("sentiment") if row.get("ai_processed") else None
            headline_lines.append(
                "- " + (f"[{stamp}] " if stamp else "") + title
                + (f" ({str(label).lower()})" if label else "")
            )

        if card is None and not headline_lines and not trend_text:
            logger.info("chat_context: UPDATES_SCOPE %s — nothing to ground on", scope)
            return None

        subject = "the overall market" if is_market else scope
        lines: List[str] = [
            f"The user is on the Updates tab, looking at the news feed for {subject}"
            + (" (general market news)." if is_market else ".")
        ]
        web_only_hidden = False
        # A no-cause move card ("no news explains the move yet", 2026-11-27) whose move is
        # over — an equity's from an EARLIER ET day, a coin's 24 h old: the feed hides it (its
        # "yet" and its move belong to that day), so it is not on screen — the feed's rule
        # (`_current_move_card`, pinned equal to the endpoint's).
        stale_no_cause = False
        move_note = ""
        if card:
            written = _et_stamp(card.get("generated_at"), now)
            web_only = card.get("web_only") is True
            # The feed's rule, through the same helper: a web-only card is on screen on its
            # ET day only, whatever the window holds.
            web_only_hidden = web_only and not web_only_card_visible(card, now)
            move_today = _current_move_card(card, scope, now)
            stale_no_cause = _move_marker_kind(card) == KIND_NONE and move_today is None
            # Only a card whose move is current (written TODAY; a coin's, in the last 24 h)
            # says what kind of move card it is: later, its "today's move" is another day's.
            move_note = _move_card_note(move_today)
            web_card = web_only or bool(card.get("web_assisted"))
            if web_card and meta is not None:
                # Kept even when the card's text is withheld below: the turn still knows a
                # web-derived card exists, and the audits stay skipped (fail closed).
                meta["web_assisted_card"] = True
        if card and web_only_hidden:
            # Owner rule (2026-11-12): a web-only card is visible the same ET day only. The
            # model gets its existence and age — never its headline, sentiment or bullets.
            lines.append(
                "A Cay AI Insights card for this feed"
                + (f", written {written}," if written else "")
                + " came from web search results and is not on screen: such cards show "
                "only on the day they are written. Its content is not available here; do "
                "not describe or restate it."
            )
        elif card:
            on_screen = (web_only or bool(feed_recent)) and not stale_no_cause
            hidden_why = (
                "the feed has no news in its window right now" if not stale_no_cause
                else "it said no news explained the coin's move when it was written, and such "
                f"a card shows only for {PRIMARY_WINDOW_HOURS} hours" if is_crypto_scope(scope)
                else "it said no news explained a stock move on the day it was written, and "
                "such a card shows only on that day"
            )
            lines.append(
                ("Cay AI Insights card on screen" if on_screen
                 else f"The most recent Cay AI Insights card (not on screen: {hidden_why})")
                + (f", written {written}" if written else "")
                + (" from web search results (third-party pages, not Caydex data)"
                   if web_only
                   else " partly from web search results (third-party pages, not Caydex data)"
                   if web_card else "")
                + f" — sentiment {card.get('sentiment') or 'Neutral'}: "
                + _cap(str(card.get("headline") or ""), _UPDATES_HEADLINE_CAP)
                + move_note
            )
            for bullet in card.get("bullets") or []:
                lines.append("• " + _cap(str(bullet), _UPDATES_BULLET_CAP))
        if (not card or web_only_hidden or stale_no_cause) and headline_lines:
            # No card, or a card from an earlier day the feed hides (web-only, or no-cause):
            # either way the feed shows its plain headline list.
            lines.append(
                ("No Cay AI summary is on screen today" if (web_only_hidden or stale_no_cause)
                 else "There is no Cay AI summary for this feed yet")
                + ": the card on screen is the plain "
                "\"Latest headlines\" list, i.e. the newest headlines below, verbatim."
            )

        if headline_lines:
            lines.append(
                "Headlines in the feed (newest first; routine fund-holdings filings and "
                "law-firm solicitations left out, as on the card; label = Cay AI's read, "
                "where scored):"
            )
            lines.extend(headline_lines)

        if trend_text:
            lines.append(trend_text)

        lines.append(
            "Explain from these items and your tools. They are point-in-time: say how old the "
            "card or a headline is when it matters, and never invent figures, dates or events "
            "that are not here or in a tool result."
        )
        return "\n".join(lines)

    # ── STOCK (no-op — chat_service enriches via stock_id + iOS tab context) ──
    async def _resolve_stock(
        self, reference_id: Optional[str], client_context: Optional[str]
    ) -> Optional[str]:
        return None

    # ── ETF ──────────────────────────────────────────────────────────
    async def _resolve_etf(
        self, reference_id: Optional[str], client_context: Optional[str], *, excerpt: str = "",
    ) -> Optional[str]:
        symbol = (reference_id or "").strip().upper()
        if not symbol:
            return None
        from app.services.etf_service import get_etf_service

        detail = await get_etf_service().get_etf_detail(symbol)
        if not detail:
            return None
        px = _price(detail.current_price)
        if px is None:
            # A DEGRADED build (the quote failed; the service refuses to cache it and
            # the screen shows $0.00). Grounding on it hands the model a zeroed payload
            # and — with the deep-dive cache keyed without the block — would pin that
            # brief for every user for 24 h. No grounding beats wrong grounding.
            logger.warning("chat grounding: ETF %r build has no usable price — not grounding", _log_ref(symbol, 64))
            return None
        lead = (f"The user is viewing the ETF detail screen for {detail.name} ({detail.symbol})."
                f" Price ${px}"
                + _quote_tail(detail, stamp=_closed_at(getattr(detail, "market_status", None))))
        payload = self._as_dict(detail)
        # What the fund IS, then the cards, then the statistics: those repeat some of the cards.
        dump = _screen_block(
            [*_profile_text(payload, "etf_profile", "strategy"),
             _status_line(payload),
             _screen_performance(payload),
             _screen_benchmark(payload),
             _etf_yield_line(payload),
             *_etf_holdings_lines(payload),
             *_screen_stats(payload),
             _etf_rating_line(payload)],
            payload, _DUMP_CAP - len(excerpt), _SCREEN_HANDLED,
        )
        return self._market_block(lead, dump, excerpt)

    @staticmethod
    def _market_block(lead: str, dump: str, excerpt: str = "") -> str:
        block = lead + ("\nScreen data the user can see:\n" + dump if dump else "")
        return f"{block}\n\n{excerpt}" if excerpt else block

    # ── CRYPTO ────────────────────────────────────────────────────────
    async def _resolve_crypto(
        self, reference_id: Optional[str], client_context: Optional[str], *, excerpt: str = "",
    ) -> Optional[str]:
        symbol = (reference_id or "").strip().upper()
        if not symbol:
            return None
        from app.services.crypto_service import get_crypto_service

        detail = await get_crypto_service().get_crypto_detail(symbol)
        if not detail:
            return None
        px = _price(detail.current_price)
        if px is None:
            logger.warning("chat grounding: crypto %r build has no usable price — not grounding", _log_ref(symbol, 64))
            return None
        # It trades around the clock: the stamp is always now, and the move is 24 hours'.
        lead = (f"The user is viewing the crypto detail screen for {detail.name} ({detail.symbol})."
                f" Price ${px}" + _quote_tail(detail, window=" in 24 h"))
        payload = self._as_dict(detail)
        # `crypto_profile` first: the one node that answers "who maintains / how does it work"
        # (TestFlight 2026-09-16, E5). The written snapshots share what the figures leave.
        lines = [*_profile_text(payload, "crypto_profile"),
                 _screen_performance(payload, bench="BTC"),
                 _screen_benchmark(payload),
                 *_screen_stats(payload)]
        cap = _DUMP_CAP - len(excerpt)
        used = sum(len(line) + 1 for line in lines if line)
        lines += _crypto_snapshot_lines(payload, cap - used)
        dump = _screen_block(lines, payload, cap, _SCREEN_HANDLED)
        return self._market_block(lead, dump, excerpt)

    # ── INDEX ────────────────────────────────────────────────────────
    async def _resolve_index(
        self, reference_id: Optional[str], client_context: Optional[str], *, excerpt: str = "",
    ) -> Optional[str]:
        symbol = (reference_id or "").strip().upper()
        if not symbol:
            return None
        from app.services.index_service import get_index_service, profiled_proxy_symbol

        detail = await get_index_service().get_index_detail(symbol)
        if not detail:
            return None
        name = (getattr(detail, "index_name", "") or "").strip()
        px = _price(getattr(detail, "current_price", None))
        if px is None:
            logger.warning("chat grounding: index %r build has no usable level — not grounding", _log_ref(symbol, 64))
            return None
        tail = _quote_tail(detail, stamp=_closed_at(getattr(detail, "market_status", None)))
        payload = self._as_dict(detail)
        proxy = profiled_proxy_symbol(symbol)
        if proxy:
            # The screen is a FUND's: its $727 was answered as "the index trades at 727.39".
            tracked = _TRACKED_INDEX.get(symbol)
            lead = (f"The user is viewing the {tracked or symbol} screen. Its figures are those of "
                    f"a fund that tracks the index: {name or proxy} (ticker {proxy}). Fund share "
                    f"price ${px}{tail} The price, averages, highs, lows, volume and returns below "
                    f"are the FUND's. The {tracked or 'index'}'s own level in points is not shown "
                    "and is a different number.")
            profile = payload.get("index_profile")
            if isinstance(profile, dict):   # the fund's sponsor and launch, not the index's
                renamed = {"index_provider": "fund_sponsor", "inception_date": "fund_launch_date"}
                payload = {**payload, "index_profile": {
                    renamed.get(k, k): v for k, v in profile.items()}}
        else:
            lead = (f"The user is viewing the market/index detail screen for {name or symbol}. "
                    f"Level {px}{tail}")
        dump = _screen_block(
            [*_profile_text(payload, "index_profile"),
             _status_line(payload),
             _screen_performance(payload, head=f"Returns of the fund ({proxy})" if proxy
                                 else "Performance"),
             _index_valuation_line(payload),
             _index_sector_line(payload),
             *_screen_stats(payload),
             # Last: it is cut at whole items, so a long news excerpt shortens it, not the figures.
             _index_macro_line(payload)],
            payload, _DUMP_CAP - len(excerpt), _SCREEN_HANDLED,
        )
        return self._market_block(lead, dump, excerpt)

    # ── COMMODITY ────────────────────────────────────────────────────
    async def _resolve_commodity(
        self, reference_id: Optional[str], client_context: Optional[str], *,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        # iOS passes a rich commodity context (price / stats / performance / news) once the screen
        # has loaded. It is never replaced; the curated PROFILE (what it is + who produces /
        # consumes it) is added from the BUNDLED static registry (`_get_meta`, no fetch).
        symbol = (reference_id or "").strip().upper()
        if not symbol:
            return client_context
        try:
            from app.services.commodity_service import _get_meta
            profile = _get_meta(symbol)
        except Exception as e:
            logger.warning("chat_context: commodity profile lookup failed for %r: %s", _log_ref(symbol, 64), e)
            return client_context
        if not isinstance(profile, dict) or not profile:
            return client_context
        # A chat opened before the screen loaded, or reopened from history, carries no figure,
        # and the model then invented a "robust upward trend" for gold (2026-12-20).
        figures = self._commodity_price_basis(symbol) if client_context else ""
        if not _COMMODITY_PERFORMANCE_SENT.search(client_context or ""):
            figures = await self._commodity_figures(symbol, profile, client_context, meta)
        dump = _flatten_for_grounding(
            profile, _DUMP_CAP - len(figures),
            skip_top=("fmp_symbol", "related", "tick_size", "unit"))
        parts = [client_context, figures,
                 "Commodity profile (what the user is viewing):\n" + dump if dump else ""]
        return "\n\n".join(p for p in parts if p) or None

    @staticmethod
    def _commodity_price_basis(symbol: str) -> str:
        """What the app's own "Price: … Change: …" lines are, and of which day: they carry neither."""
        from app.services.commodity_service import etf_ref_for
        from app.utils.market_hours import market_status_fields

        fund = etf_ref_for(symbol)
        if not fund:
            return ("About the price above: it is the latest published daily spot price, dated by "
                    "the As Of row, not a live quote.")
        stamp = _closed_at(market_status_fields())
        return (f"About the price and change above: they are the share price of the fund {fund}, "
                "not the commodity's own price" + (f", {stamp}." if stamp else "."))

    @staticmethod
    async def _commodity_figures(
        symbol: str, profile: Dict[str, Any], client_context: Optional[str],
        meta: Optional[Dict[str, Any]],
    ) -> str:
        """The screen's price, returns and statistics from its own cached service; when they do
        not load in time, a line that says so. Never raises."""
        from app.services.commodity_service import etf_ref_for, get_commodity_service

        name = _clean_label(profile.get("name"), 60) or symbol
        try:
            task = asyncio.ensure_future(get_commodity_service().get_commodity_detail(symbol))
            # An abandoned build may still fail later: read its error so asyncio does not log it.
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            # Shielded like the ceiling in `resolve`: this may be the screen's own shared build.
            detail = await asyncio.wait_for(
                asyncio.shield(task), timeout=_COMMODITY_DETAIL_TIMEOUT_SECONDS)
            px = _price(getattr(detail, "current_price", None))
            if px is None:
                raise ValueError("no usable price")
            payload = ChatContextResolver._as_dict(detail)
            fund = etf_ref_for(symbol)
            if fund:
                from app.utils.market_hours import market_status_fields
                tail = _quote_tail(detail, stamp=_closed_at(market_status_fields()))
                lead = f"{name}: fund share price (ticker {fund}) ${px}{tail}"
            else:
                # A government daily spot print, days behind: its own date is the "As Of" row.
                chg = _pct2(getattr(detail, "price_change_percent", None))
                known = getattr(detail, "change_known", True) is not False and chg is not None
                lead = (f"{name}: latest published daily spot price ${px} ("
                        + (f"{chg} from the previous print" if known else "day change unknown")
                        + "), not a live quote.")
            lines = [lead,
                     _screen_performance(payload) or "Performance: not available",
                     _screen_benchmark(payload), *_screen_stats(payload)]
            return _screen_block(
                ["Figures of the commodity screen, loaded by the server for this answer:", *lines],
                {}, _COMMODITY_FIGURES_CAP, ())
        except Exception as e:   # includes the timeout
            logger.warning(
                "chat_context: commodity %r figures not loaded (%s: %s) — saying so in the block",
                _log_ref(symbol, 64), type(e).__name__, e,
            )
        if meta is not None:
            meta["grounding_incomplete"] = True
        missing = ("recent performance" if _COMMODITY_PRICE_SENT.search(client_context or "")
                   else "price, day change and performance")
        return (f"NOT LOADED: the {missing} of {name}. This data holds no such figure, so any "
                "statement about its recent trend, gains or losses, or what drove them, would "
                "be a guess.")

    # ── MONEY_MOVES_ARTICLE ──────────────────────────────────────────
    async def _resolve_money_move(
        self, reference_id: Optional[str], client_context: Optional[str]
    ) -> Optional[str]:
        slug = (reference_id or "").strip()
        if not slug:
            return None
        from app.services.money_moves_content_service import get_money_moves_content_service

        resp = await get_money_moves_content_service().get_money_moves()
        article = next(
            (a for a in (resp.articles or []) if isinstance(a, dict) and a.get("slug") == slug),
            None,
        )
        if not article:
            logger.info("chat_context: money move slug=%r not found", _log_ref(slug, 64))
            return None
        author = article.get("author") or {}
        author_name = author.get("name") if isinstance(author, dict) else str(author or "")
        lead = [
            f'The user is reading the Money Moves article "{article.get("title", "")}"'
            + (f" by {author_name}" if author_name else "") + "."
        ]
        subtitle = (article.get("subtitle") or "").strip()
        if subtitle:
            lead.append(subtitle)
        dump = _render_money_move(article)
        parts = list(lead)
        if dump:
            parts.append("Article content the user can see:\n" + dump)
        parts.append("Answer in the context of this article's ideas.")
        return "\n".join(parts)

    # ── JOURNEY_LESSON ───────────────────────────────────────────────
    async def _resolve_journey_lesson(
        self, reference_id: Optional[str], client_context: Optional[str]
    ) -> Optional[str]:
        ref = (reference_id or "").strip()
        if not ref:
            return None
        from app.services.journey_content_service import get_journey_content_service

        resp = await get_journey_content_service().get_journey()
        lessons = getattr(resp, "lessons", None) or []

        def _match(lesson: Any) -> bool:
            get = lesson.get if isinstance(lesson, dict) else lambda k, d=None: getattr(lesson, k, d)
            return str(get("id", "")) == ref or str(get("title", "")) == ref

        lesson = next((l for l in lessons if _match(l)), None)
        if not lesson:
            return None
        get = lesson.get if isinstance(lesson, dict) else lambda k, d=None: getattr(lesson, k, d)
        title = get("title", "") or ""
        lead = [f'The user is on the Investor Journey lesson "{title}".']
        desc = (get("description", "") or "").strip()
        if desc:
            lead.append(desc)
        # Dump the lesson body (story_content.cards[].text) + metadata; the drop set strips the
        # per-word read-along timing arrays.
        dump = _flatten_for_grounding(
            self._as_dict(lesson), _DUMP_CAP,
            skip_top=("id", "title", "description", "sort_order", "level", "category", "duration_minutes"),
        )
        parts = list(lead)
        if dump:
            parts.append("Lesson content the user can see:\n" + dump)
        parts.append("Answer in the context of this lesson.")
        return "\n".join(parts)


# ── Module-level singleton (matches every other service) ────────────
_resolver: Optional[ChatContextResolver] = None


def get_chat_context_resolver() -> ChatContextResolver:
    global _resolver
    if _resolver is None:
        _resolver = ChatContextResolver()
    return _resolver
