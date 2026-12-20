"""
Ticker Report cache-aside helper (24h TTL, Supabase-backed).

Used by both:
  - GET /stocks/{ticker}/report (direct path, TickerReportService)
  - POST /research/generate (deep-research path, ResearchService writes
    successful agent output here so direct-path users benefit from
    the agentic loop that the iOS Reports flow paid for)

Cache key: (ticker, persona) — same TickerReportResponse JSONB, same
shape Swift decodes. When the row is older than CACHE_TTL_HOURS, the
read returns None and the caller regenerates.

All Supabase calls run via asyncio.to_thread to avoid blocking the
event loop. Read/write failures NEVER raise — they log and return
None / no-op so a transient DB blip cannot break a report request.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from app.schemas.ticker_report import TickerReportResponse
from app.services.dcf_report_gate import report_dcf_source_matches, strip_caydex_if_disabled
from app.services.report_degradation import GROUNDING_FREE_KEY, report_is_grounding_free
from app.database import get_supabase

logger = logging.getLogger(__name__)


CACHE_TTL_HOURS = 24
TABLE_NAME = "ticker_report_cache"

# Schema-floor: any row cached strictly before this UTC timestamp is treated
# as stale regardless of its 24h TTL. Bump this whenever the report payload
# shape changes (new fields, semantic flips, filter rules) so users on the
# 24h cache don't see structurally outdated entries.
#
# 2026-05-02 — Deep Dive Modules backend hydration:
#   * `revenue_forecast.projections[*].is_forecast` now always True
#   * `wall_street_consensus.hedge_fund_price_data[-1].price` pinned to current_price
#     (`hedge_fund_*` = FMP 13F institutional data; UI label "Institutions")
#   * `current_price` / target prices retain cents (was rounded to whole dollars)
#   * `insider_data` filtered to Informative trades only (parity with Holders tab)
#   * `price_action.prices` no longer falls back to a synthetic flat line
# 2026-05-02 (Phase 2 PR 1) — Recent Price Movement catalyst grounding:
#   * `price_action.event` may now be a news catalyst (FDA Approval, M&A,
#     Buyback, etc.) when its absolute price move beats the earnings event
#   * Stage B price-action narrative now grounds in real headlines
# 2026-05-02 (Phase 2 PR 2) — Industry & Moat real-data hydration:
#   * `moat_competition.competitors` now real FMP peers (was AI-invented)
#   * `moat_competition.market_dynamics.concentration` from sector HHI / top-N
#   * `moat_competition.market_dynamics.cagr_5yr` from S&P 500 sector revenue
#   * `moat_competition.market_dynamics.lifecycle_phase` derived from CAGR
# 2026-05-02 (Phase 2 PR 3) — TAM extraction from earnings transcripts:
#   * `moat_competition.market_dynamics.current_tam` / `future_tam` now
#     populated from AI extraction of FMP earnings-call transcripts
#     (only when the transcript explicitly quotes a TAM figure;
#     otherwise stays 0 with no fabrication)
#   * New `moat_competition.market_dynamics.tam_source_quote` field for
#     verbatim attribution
# 2026-05-02 (Phase 2 PR 4) — Macro commodities/FX/VIX/rates from FMP:
#   * `macro_data.risk_factors` now merges deterministic numeric factors
#     (Oil/Gold/Copper/VIX/10Y/DXY) from FMP with AI's qualitative
#     geopolitical factors. Deterministic wins on category collision.
# 2026-05-02 (Phase 2 PR 5) — Macro FRED indicators (CPI/Fed/Treasury):
#   * `macro_data.risk_factors` now also pulls deterministic factors
#     from FRED (CPIAUCSL / FEDFUNDS / DGS10 / T10Y2Y). FRED-derived
#     factors win over FMP-derived AND AI-generated ones in the same
#     category (real BLS/Treasury data is the most authoritative).
# 2026-05-02 (Phase 2 PR 6) — Forecast guidance from earnings transcript:
#   * `revenue_forecast.management_guidance` only escalates to
#     "raised"/"lowered" when AI extracted a verbatim quote from the
#     transcript; otherwise coerces to "maintained" (anti-fabrication).
#   * New `revenue_forecast.guidance_speaker` ("CFO" / "CEO" / "IR")
#     and `revenue_forecast.guidance_period` ("Q4 2025" / "FY 2026")
#     for iOS attribution.
# 2026-05-27 — FMP /profile + /ratios + /ratios-ttm field renames and
# PatentsView → USPTO ODP migration:
#   * `moat_competition.competitors` was empty for every ticker because
#     FMP renamed `mktCap` → `marketCap`; aliased back in fmp.py.
#   * Each pillar now carries `source ∈ {deterministic, grounded, ai_legacy}`
#     (new field on MoatDimensionResponse).
#   * Peer competitor scoring restored: /ratios-ttm renamed
#     `operatingProfitMargin` → `operatingProfitMarginTTM` and moved
#     `returnOnEquity` to /key-metrics-ttm, `revenueGrowth` to
#     /financial-growth. All three now fanned out per peer.
#   * Focal ratios block now handles FMP renames of priceEarningsRatio,
#     enterpriseValueOverEBITDA, debtEquityRatio, interestCoverage, and
#     reads returnOnEquity/Assets from /key-metrics fallback.
#   * Intangible Assets pillar's `patents_per_employee` driver now
#     resolves via the USPTO Open Data Portal API (search.patentsview.org
#     was decommissioned). Alias map at data/uspto_assignee_aliases.json
#     covers known subsidiary mismatches (MRNA → ModernaTX, GOOG → Google,
#     plus 16 more from the top-500 bulk scan).
# 2026-05-27 — Industry moat peer-average overlay:
#   * `moat_competition.dimensions[*].peer_score` is now sourced from
#     the new industry_moat_benchmarks table (migration 057) — one
#     row per (industry, pillar). Previously every pillar carried a
#     hardcoded 5.0 sector-median anchor regardless of industry, so
#     the iOS Moat radar's gray "Peer Avg" pentagon was a flat shape
#     on every ticker. Industries without a benchmark row yet (new
#     ticker / pre-bootstrap state) still fall through to the 5.0
#     baseline via `_apply_peer_score_baseline`.
#
# 2026-06-07: bumped to today so reports cached after the moat change but
#     before the Hidden Market Signals 12-month short-interest `history`
#     series re-assemble and surface the new trend chart.
# 2026-06-10: bumped again so cached reports re-assemble with the recent
#     additions — the 12-month insider window + 3-topic Insider & Management
#     Insight, the Capital Allocation net-share-count verdict, fiscal-year
#     quarter labels, and the Future Forecast `annual_timeline` (Earnings
#     Timeline view).
# 2026-06-11: bumped so the Earnings Timeline rows carry per-year analyst
#     coverage (revenue_analyst_count / eps_analyst_count) for the new
#     tap-to-inspect popup.
# 2026-06-13: bumped so the Future Forecast price overlay re-assembles at WEEKLY
#     granularity (timeline_prices: monthly → last close per ISO week) for a
#     smoother, more detailed price line.
# 2026-06-20: bumped so reports re-assemble with COMPLETE Fundamentals & Growth
#     sector-average history. Two fixes shipped: earnings_yield is now a populated
#     (computed) benchmark, and sector_benchmark_lookup now paginates past the
#     ~1000-row Supabase cap (a 14-metric × ~84-quarter query was truncating, so
#     whole metrics' quarterly sector lines silently vanished). Existing reports
#     baked the truncated data — invalidate them so they re-collect cleanly.
# 2026-06-21: bumped so reports/collections re-collect and bake the new rich
#     `growth_chart` payload (the paid Growth card now matches the free
#     TickerDetailView chart: absolute bars + YoY% + sector overlay, 5 metrics).
#     A field added to CollectedTickerData isn't present in older cached
#     collections, so the floor invalidates them → fresh fetch populates it.
# 2026-06-23: bumped so reports/collections re-collect and bake the new rich
#     `profit_power` payload (margins + per-margin sector medians) — the paid
#     Profitability drill-down now matches the free TickerDetailView Profit Power
#     chart. Same rationale: a new CollectedTickerData field is absent from older
#     cached collections, so the floor forces a fresh fetch to populate it.
# 2026-06-25: bumped for the TTM industry-benchmark rollout. The "vs sector avg"
#     comparison is now INDUSTRY-relative (sector fallback) with the current
#     single-value benchmark computed on trailing-12-months (TTM), and the cards /
#     drill-downs carry level-aware "Industry/Sector Avg" labels. Older cached
#     collections lack the new CollectedTickerData fields (TTM benchmark cells +
#     peer-group level/name), so the floor invalidates them → a fresh collect bakes
#     the TTM values and correct peer-group labels.
# 2026-07-04: bumped for the Future Forecast window standardization. annual_timeline
#     now shows the last 5 reported years + up to 5 forward estimates (was up to 10
#     actuals + ALL forwards), and the frozen price overlay is fetched with an
#     explicit ~6y `from` so it spans every actual bar (was capped by FMP's default).
#     Both are baked into the report/collection payloads, so older cached rows carry
#     the old window + short price line — invalidate them so a fresh collect+assemble
#     bakes the new shape.
#     The literal MUST be <= the actual deploy/restart wall-clock: a FUTURE-dated floor
#     makes is_cache_fresh reject even rows written *now*, so the report cache goes cold
#     (every view re-collects → FMP/Gemini cost spike) until wall-clock passes it. Set
#     to a recent PAST instant (01:00 UTC) so the cache stays warm on restart while
#     still invalidating every pre-rollout cached report. (Guarded by
#     test_cache_freshness.test_schema_floor_not_in_future.)
# 2026-08-26: bumped for the TTM-current-multiples change. `CollectedTickerData` gained
#     `ratios_ttm`, and `computed`'s P/E / P/B / P/S / P/FCF / EV/EBITDA now resolve
#     TTM-first instead of from the ANNUAL ratios (which FMP prices at the FISCAL YEAR
#     CLOSE — MSFT read 20.72 against a real 27.58). An older cached collection has no
#     `ratios_ttm`, so it deserializes to the field DEFAULT and silently falls back to
#     the annual values — the "additive field laundered stale rows into a confident wrong
#     value" trap. The floor forces a fresh collect so the fix is not invisible on every
#     already-cached ticker. Kept a recent PAST instant, per the paragraph above.
# 2026-09-08: bumped for the macro-indicator re-source. Every report cached before this
#     baked a macro module with ZERO deterministic market factors — `stock-price-change`
#     was outside the licence and so were 9 of the 10 symbols, so oil / gold / volatility
#     / rates / dollar were all silently absent, and `macro_measured` (keyed only on the
#     FRED half) let the report print "Benign macro backdrop" over them. The sources are
#     now FRED + entitled ETFs and the flag reads both tiers, but a cached row keeps the
#     old baked `macro_data` — and an all-clear that was never measured is exactly what
#     must not survive a deploy. This is also a FORMULA change, not just new fields (two
#     severity band sets were re-derived), which a key-presence probe cannot see.
# 2026-09-30: bumped for the Financials deep check. Cached collections and reports bake
#     a Revenue Engine with a GROSS segment total, a "FY {generation year}" period and a
#     "Billions" unit on millions; an annual Earnings Timeline keyed on date[:4]; an EPS
#     Track Record that counts an exact "met" quarter as a miss; and earnings built before
#     the feed-vs-filed revenue reconciliation (the AVGO dropped-digit "-90% miss"). All
#     new fields are Optional, so an old row decodes — and keeps the wrong numbers. Set
#     to the commit time on deploy day (2026-10-01 UTC), a PAST instant just before the
#     deploy, per the paragraph above.
# 2026-10-01 (evening): bumped for the `ticker_data_cache` industry_tam fix. Every
#     collection for an equity with an FMP industry carried an `IndustryDossier` that the
#     reader rebuilt as `IndustryTAM` → TypeError → MISS, so none was ever read. Fixed,
#     every stored row becomes readable, and those rows hold the dossier as it was before
#     the industry-TAM fix: the July zero placeholder (TAM 0 → "—") for 138 of 158
#     industries. Reports cached from them carry the same "—". Set to the time the change
#     was made; if the deploy commit lands later, move it to the commit time (same as
#     3c315516) — a row the OLD code writes after this instant survives otherwise.
# 2026-10-02 (01:15 UTC): bumped for the competitor-selection fix (TestFlight #57,
#     AVGO). This ONE bump SUPERSEDES the 22:00 instant above (it also covers the
#     industry_tam fix, so both changes ship behind a single floor). `CollectedTickerData`
#     gained `peer_source` ("intel" | "heuristic"), `peer_details` (per-peer "competes in"
#     segment) and `focal_roic_ttm` (the focal's TTM ROIC, so it is compared with the
#     peers' TTM ROIC instead of an annual figure up to ~3 quarters old); the report's
#     `moat_competition` gained the order marker `competitor_order` ("direct" | "threat")
#     and `competitor_source`, and competitor rows gained `segment` / `score_basis`. An
#     older cached collection deserializes `peer_source` to its DEFAULT "heuristic" — the
#     "additive field laundering" trap: a research-ranked peer list would be rebuilt as a
#     market-cap/threat list — and `_lookup_shared_cache` would copy a pre-change
#     (threat-ordered, top-5-by-market-cap) report to new users. Set to a PAST instant
#     just before the deploy, per the 2026-07-04 paragraph; if the deploy commit lands
#     later, move it to the commit time. Deploy after the 18:00 ET close so the
#     invalidated day's reports regenerate on the next close cycle anyway.
# 2026-10-03 (01:30 UTC): bumped for the Google Search grounding retirement (owner
#     decision 2026-10-02). Cached collections carry grounded output — the price-move
#     catalyst in `price_action_partial`, `geopolitical_factors`, the research-ranked
#     `peer_source = "intel"` list with its `peer_details` segments, and
#     `moat_grounded_pillars` — and cached reports carry what was built from them. The
#     Grounding terms forbid serving that to anyone but the user who asked, and a
#     removed dataclass field only DROPS on read (`_deserialize`) — the baked
#     `price_action_partial` / report JSON would still be served for the rest of the
#     close cycle, and `_lookup_shared_cache` would copy it to new users. This ONE bump
#     supersedes the 01:15 instant above. Same rule: a PAST instant, moved to the
#     commit time if the deploy lands later; deploy after the 18:00 ET close (owner
#     agreed) so the regeneration costs nothing extra.
# 2026-10-03 (13:30 UTC): bumped for the insider-row fix (NYAX). Cached collections carry
#     the COMPUTED `insider_data_partial` / `insider_vital_partial` and the embedded
#     `holders_response` built under the old rules: every "Ordinary Shares" filer read
#     "Buys 0 / Neutral" (a "common stock" substring filter), Form 4/A amendments were
#     counted twice, other issuers' rows were counted (BRK-B "Net Buying $212.9M"), and a
#     failed insider fetch was stored as "no insider activity". A fixed collector never
#     recomputes a cached collection, so without this the report kept the zeros until the
#     next close. Ships with `_HOLDERS_PAYLOAD_VERSION` 2 and the ownership snapshot's
#     `_schema_v` 3 — bumping only this floor would rebuild the report from the stale 24h
#     holders row (a fixed table beside a zero chart). This ONE bump supersedes every
#     instant above. Set to a PAST instant just before the commit; deployed on a Saturday,
#     inside the Fri 18:00 → Mon 18:00 ET close cycle, so it only re-bills the weekend's
#     cached reports.
# 2026-10-08 (17:35 UTC): bumped for the 1.01 release deploy — ONE entry for three sessions' work
#     shipped as one commit (owner, 2026-10-08). This ONE bump supersedes every instant above.
#     (a) Signal of Confidence payload v14 (preferred-dividend split from the annual cash flow,
#     share-count artifacts refused only on their own signature, market_cap, a newest count
#     never shipped null where an EPS figure is sound) and Holders payload v5 (insider rows:
#     the Form 4/A class/series token, chained balances for the chat ownership tool; the
#     ownership snapshot moved to v4 with it) — cached collections carry the old SoC record and
#     the embedded holders_response, and `_lookup_shared_cache` would copy them to new users.
#     (b) 2026-10-07 peer-benchmark corrections: cached collections/reports hold the old peer
#     cells — drill-down sector/industry lines (each period now its own merged industry/sector
#     median, incomplete periods hidden, TTM point only at n>=20), competitor scoring on
#     get_current_benchmarks, moat pillars vs the same-year sector median, and snapshot cards
#     rebuilt (Price v6: P/FCF from priceToFreeCashFlowRatioTTM, decimal medians;
#     Profitability v3 TTM margins + negative-equity ROE N/M; Health v4). Reports also carry
#     per-line peer levels (sector_annual_level / sector_quarterly_level), unrated cards and the
#     "industry avg" wording in the model prompts.
#     Deployed MID-SESSION (owner's choice), before the 16:00 ET marketing window: today's
#     cached reports rebuild once now and again at the 18:00 ET close, and a row the OLD
#     process writes during Railway's overlap reads fresh until that close (hours, not a day)
#     unless purged (the cleanup SQL in the 1.01 OWNER_TASKS item). The full suite ran BEFORE
#     this literal was written, then commit and push followed at once (integration review
#     2026-10-08: keep the floor-to-push window minimal).
# 2026-10-08 (23:40 UTC = 19:40 ET): bumped for the peer-benchmark follow-ups (owner decisions
#     2026-10-08/09). This ONE bump supersedes every instant above. Cached collections and
#     reports carry:
#     (a) the curated non-lender members of "Financial - Credit Services" (V, MA, PYPL, WU, GPN,
#     TREE, PMTS) compared with a lenders' median on every card, drill-down line and verdict —
#     now peer-free (no ticker-wide peer level, peer-free verdicts, the Price card unrated
#     unless two multiples are judged), and WU's current ratio, quick ratio and interest
#     coverage (FMP's made-up figures) now withheld everywhere; payload versions Health Check 9,
#     health snapshot 8, profitability 4, valuation 7, growth 6, growth snapshot 4, profit
#     power 8;
#     (b) a lifecycle phase from the retired "fewer than 5 constituents = emerging" rule (moat
#     Network Effects 7.5) — now from the growth rate alone;
#     (c) competitor candidates read from the US-only industry universe uploaded the same
#     evening (it loads at this deploy's boot).
#     Pushed after the 18:00 ET close, so only tonight's handful of cached reports rebuild. The
#     full suite ran on the exported commit tree BEFORE this literal was written; commit and
#     push followed at once.
# 2026-10-09 (01:22 UTC = 2026-10-08 21:22 ET): bumped for the report's MODEL-context gate
#     (`_context_gated_rows` / `build_financial_context`, the same evening): a cached collection
#     still holds FMP's raw current ratio / interest coverage for a gated financial or WU, and
#     a cached report's text may quote it. Ships in the one commit of every session's finished
#     work (Texas Stock Exchange listings, the null-cap screener fix, Updates/Tracking instant
#     paint, the 1.01 leftovers, marketing tooling — none of those changes report content).
#     This ONE bump supersedes every instant above. After the 18:00 ET close: only the cached
#     reports since the 23:40 UTC floor rebuild. The full suite ran on the exported tree BEFORE
#     this literal was written; commit and push followed at once.
# 2026-10-10 (01:34 UTC = 2026-10-09 21:34 ET): bumped for the Cay AI release's report content —
#     3fcc4909 (pushed 2026-10-09 22:10 UTC WITHOUT a bump, owner's choice) changed Key Management
#     (the one insider roster), holders payload v6, `revenue_engine.reporting_currency` and the
#     report-chat figures lead; this follow-up commit changes the Valuation card's Earnings Yield
#     (Price card payload v8: 1 / its own P/E) and the report's Earnings Yield drill-down
#     (100 / the period P/E; peer line 100 / the P/E median). This ONE bump supersedes every
#     instant above. After the 18:00 ET close: only the cached reports since then rebuild. The full
#     suite ran on the exact commit tree BEFORE this literal was written; commit and push followed.
# 2026-10-11 (19:22 UTC = 15:22 ET, a Sunday, just before the push): bumped for a company with NO revenue, whose
#     margins FMP answers 0 (`app.utils.margins`). Cached collections and reports carry
#     "Gross / Operating / Net Margin: 0.0%" in the model's evidence, a 0.0% bar for every
#     no-revenue period in the Profitability drill-down (and "0.0%→0.0% (flat)" in the Stage B
#     trajectory), a Cathie Wood style-fit nudge halved by a fabricated flat margin trend, and a
#     deterministic Brand Power / Cost Advantage of 0.0/10 on the moat radar, the Stage B moat
#     prompt, the executive-summary digest and report chat. Markets are closed, so only the
#     reports cached since Friday's close rebuild. This ONE bump supersedes every instant above.
# 2026-10-21 (re-stamped 2026-10-22 01:35 UTC, the owner's go; after the production fiscal + moat recomputes; RE-STAMP to the push
#     moment before deploying — reports cached between this instant and the deploy come from the
#     old code): the history readers no longer serve a margin median of exactly 0 (the 10-04
#     fiscal rows drew "industry/sector 0.0%" lines and Stage B "above sector 0.0%" for ~446
#     companies), a zero-filled free cash flow is no reading (HSBC's quarters), and a Financial
#     Services company is compared with its own industry from 10 companies or with no peer —
#     never the FS sector median. Cached collections carry the old peer lines and verdicts. This
#     ONE bump supersedes every instant above.
# 2026-10-22 (22:01 UTC = 18:01 ET, after the close; the push that merges the feedback branch into
#     main, the owner's go): the re-stamp the entry above asked for. That deploy never ran, so these
#     fixes reach production only now. The bump also covers the SEC buyback check (migration 202:
#     a quarter the filing explains as tax withholding no longer charts as a buyback) and the Moat
#     card's measured-only market row (migration 203: no projected value, its real growth window).
#     Cached collections carry the old peer lines, buyback bars and projected market rows. The full
#     suite ran on the exact merge tree BEFORE this literal was written. This ONE bump supersedes
#     every instant above.
# 2026-10-25 (18:13 UTC = 14:13 ET, a Sunday; the owner's go: "Bump CACHE_SCHEMA_FLOOR now, commit
#     it with the scope-line change, and push."): the Moat card's worldwide market rows (edebfb8a,
#     deployed ~04:40 UTC today without a bump) reach a report only when it is rebuilt — the deep
#     door's shared cache had copied NVDA's analysis completed 2026-10-24 05:21 UTC, whose stored
#     market row is the US one. Markets are closed, so only the reports cached since Friday's close
#     rebuild, each on its next view. The A&D composite refresh (OWNER_TASKS §2.1 step 6) still needs
#     its own bump. The full suite ran on this tree BEFORE this literal was written (17 transient
#     failures, all test_report_progress_monotonic.py while another session was mid-edit in
#     research_service.py, a file this push does not carry; 54/54 on re-run). This ONE bump
#     supersedes every instant above.
# 2026-10-31 (22:07 UTC = 18:07 ET, a Saturday, after the close; the commit time, owner's
#     "Commit my files"): the Recent Price Movement section. Its partial is frozen at COLLECT
#     time, so cached collections and reports still carry the old tier (no absolute-size
#     floor: a 20%+ month on a volatile stock read "Typical"), no earnings / S&P context for
#     the insight, and the insight the old Typical prompt forced ("routine trading … not a
#     fundamental change", Intel after its Oct 29 report). Markets are closed, so only the
#     reports cached since Friday's close rebuild, each on its next view. The full backend suite
#     (minus the Swift-compiling files) ran on this change BEFORE this literal was written. This
#     ONE bump supersedes every instant above.
# 2026-11-05 (23:01 UTC = 18:01 ET, after the close; the push, owner's "Yes, push after 6pm"): the report score
#     inputs behind Berkshire's 39.6. Cached collections carry the old `computed` ROE and CAGRs,
#     the old insider partials ($0 for a Form 4 row with no price, Class A added 1:1 with Class
#     B, joint filers counted twice) and the embedded Holders v6 response, and the shared cache
#     would keep selling reports built on the removed moat dock. Ships with
#     `_HOLDERS_PAYLOAD_VERSION` 7 and the ownership snapshot's version 5. SCORER_VERSION stays:
#     the moat pillars did not change. Same rule: a PAST instant, moved to the push time if the
#     deploy lands later; pushed after the 18:00 ET close so the regeneration costs nothing
#     extra. The full backend suite ran on this change, on the exact commit, BEFORE this literal
#     was written. This ONE bump supersedes every instant above.
# 2026-11-06 (02:54 UTC = 21:54 ET on the 5th, after the close; the push, owner's "Yes,
#     push"): financial-company scoring (`score_excluded_rows`). Cached collections carry the
#     old cards, style signals and model evidence of banks, insurers and lenders, and the
#     shared cache would keep selling reports that counted P/FCF and EV/EBITDA for them.
#     Ships with Valuation 10, Profitability 6, Growth card 6, Growth 8 and Profit Power 10.
#     SCORER_VERSION stays: the moat pillars did not change. Same rule: a PAST instant, moved
#     to the push time if the deploy lands later. The full backend suite ran on this change,
#     on the exact commit, BEFORE this literal was written. This ONE bump supersedes every
#     instant above.
# 2026-11-13 (23:42 UTC = 18:42 ET, after the close; the push, owner's "Yes, push now"): the
#     drill-down's two-line legend (owner decision 2026-11-13). Cached collections carry the annual peer lines with the TTM median drawn
#     as the current calendar year's point (ORCL's closed FY2026 read "1.42× vs industry"
#     against today's median) and card rows without `current_value` / `current_peer_median`
#     / `current_score`, so a report frozen from them would keep the mispaired line and never
#     show the "Current (TTM)" line. Ships with Valuation 11 and Financial Health 10.
#     SCORER_VERSION stays: no score changes. Same rule: a PAST instant, moved to the push
#     time if the deploy lands later. The full backend suite ran on this change, on the exact
#     commit, BEFORE it was pushed. This ONE bump supersedes every instant above.
# 2026-11-14 (02:24 UTC = 21:24 ET on the 13th, after the close; the push, owner's "Yes, push
#     it"): the rest of the drill-down work, two sessions in one commit. Cached collections carry
#     Profitability snapshot rows without `numeric_value` / `peer_median` (the Profitability
#     sheet's "Current (TTM)" line), Growth rows without `numeric_value` / `peer_median` /
#     `period_label` (the Growth sheet's "FY2026 …" card line, owner: "Name the periods"), and
#     Price rows whose last-fiscal-year P/FCF or EV/EBITDA still carry numbers the sheet would
#     call TTM (owner: "Fallback TTM labels"). It also closes the 23:42-00:10 UTC window the
#     entry above left (its deploy landed after its instant). Ships with Profitability 7,
#     Growth 7 and Price 12. SCORER_VERSION stays: no score changes. Same rule: a PAST instant,
#     moved to the push time if the deploy lands later. The full backend suite ran on this
#     change, on the exact commit, BEFORE it was pushed. This ONE bump supersedes every
#     instant above.
# 2026-11-14 (20:49 UTC = 15:49 ET, a Saturday: no session since Friday's 18:00 ET close; the
#     commit, owner's "Commit them"): the numbers around the Future Forecast chart (owner
#     decisions 2026-11-14: "All 13", growth span "Last reported → last forecast", "Keep scores
#     unchanged", price cutoff "Caption"). Cached collections carry `revenue_forecast_partial`
#     without `cagr_span` / `eps_growth_span` and with the legacy-window CAGR as the printed
#     rate (PLUG's "22% annually"), 1-dp YoY chips (PLUG FY2024 "-30%" for -29.45%), "$" on
#     non-USD filers, a blank consensus drawn as 0.00 and frozen partial-session closes, so a
#     report built from them would keep all of it. SCORER_VERSION stays: the scored
#     c["revenue_cagr"] / c["eps_cagr"] did not change. Same rule: a PAST instant, moved to the
#     push time if the deploy lands later. Targeted suites ran on this change; run the full
#     suite on the exact commit before pushing. This ONE bump supersedes every instant above.
# 2026-11-14 (22:50 UTC = 17:50 ET, a Saturday; owner: "Switch to adjusted"): the Earnings
#     Timeline's reported years plot ADJUSTED EPS (the four quarterly feed actuals summed, the
#     consensus's basis) with `eps_basis` "adjusted" and `eps_gaap_label`, so the first forecast
#     year's EPS change and an EPS CAGR from the last reported year are measured. Cached
#     collections carry the GAAP timeline with that change blank. SCORER_VERSION stays. Same
#     rule: a PAST instant, moved to the push time if the deploy lands later. This ONE bump
#     supersedes every instant above.
# 2026-11-15 (00:59 UTC = 19:59 ET Saturday, after the close; the push, owner's "run the full
#     suite and push"): moved to the push moment for the five commits it ships (report-day
#     earnings dots, Future Forecast numbers, adjusted EPS + the price line on year-ends, and
#     the Health / drill-down work beside them), so a collection the old code writes before
#     the deploy is not served as fresh. The full suite ran on 3f2c5ee0 (79,879 passed); this
#     floor-only commit adds nothing else. This ONE bump supersedes every instant above.
# 2026-11-15 (03:57 UTC = 22:57 ET Saturday, after the close; the push, owner's "Push all
#     now", inside the Sunday 02:00-08:00 UTC window by the owner's choice): ships 11684f3b
#     (report chat beyond the report; capex and operating cash flow for Cay AI) and 53301589
#     (the FCF growth peer median), with 3ebf8074 (ETF dividends, no floor of its own).
#     Cached collections carry `growth_chart` with FMP's zero-filled free-cash-flow row as a
#     0.00 point and a -100% YoY, and `snap_growth` scoring that -100% (owner: "Fix it too"), so
#     a report frozen from them would keep both. Ships with Growth 9 and Growth snapshot 8 (their
#     own Supabase rows are versioned; the frozen copies here are not). The peer median changes
#     only when the owner recomputes. SCORER_VERSION stays. The full suite ran on 53301589
#     (80,118 + 715 + 99 passed, 0 failed); this floor-only commit adds nothing else. This ONE
#     bump supersedes every instant above.
CACHE_SCHEMA_FLOOR = datetime(2026, 11, 15, 3, 57, 0, tzinfo=timezone.utc)

# The internal report key carrying the Financials sections a report lost to a degraded
# upstream build. Equal to `ticker_report_data_collector.DEGRADED_SECTIONS_KEY`.
PARTIAL_REPORT_KEY = "_degraded_sections"

# The internal report key holding the UTC instant its data collection STARTED (ISO-8601), set by
# `assemble_report`. Absent on a report stored before 2026-12-20.
COLLECTED_AT_KEY = "_collected_at"


# ── Close-aligned cache freshness ───────────────────────────────────
# Reports pin to the LAST COMPLETED market close, so a cached entry is fresh
# only until the NEXT close has settled — not a rolling wall-clock TTL (which
# would freeze "the last close as of first generation" and miss a close that
# lands mid-window). We treat a close as "settled" at a weekday 6pm ET (4pm ET
# close + a buffer so FMP's EOD bar is reliably available). The first viewer
# after that boundary regenerates with the new close; everyone that session
# shares it. Used by ticker_report_cache, ticker_data_cache, and
# research_service._lookup_shared_cache so all three layers refresh together.
_CLOSE_REFRESH_HOUR_ET = 18

try:
    _ET: Optional[ZoneInfo] = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - slim image without the tz database
    logger.warning(
        "tzdata/America/New_York unavailable — close-cycle cache boundary will "
        "use a DST-aware fixed-offset approximation (exact except within the "
        "twice-a-year transition hour). Add `tzdata` for full correctness."
    )
    _ET = None


def _us_eastern_is_dst(dt_utc: datetime) -> bool:
    """Approximate whether `dt_utc` falls in US Eastern Daylight Time.

    Only used for the fixed-offset fallback when tzdata is unavailable. US
    DST (post-2007): 2nd Sunday of March 07:00 UTC (02:00 EST) → 1st Sunday
    of November 06:00 UTC (02:00 EDT). Correct except within the transition
    hour itself, where the cache boundary may be ≤1h off twice a year.
    """
    year = dt_utc.year
    march1 = datetime(year, 3, 1, tzinfo=timezone.utc)
    first_sun_mar = march1 + timedelta(days=(6 - march1.weekday()) % 7)
    dst_start = first_sun_mar + timedelta(days=7, hours=7)  # 2nd Sun, 07:00 UTC
    nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
    first_sun_nov = nov1 + timedelta(days=(6 - nov1.weekday()) % 7)
    dst_end = first_sun_nov + timedelta(hours=6)  # 1st Sun, 06:00 UTC
    return dst_start <= dt_utc < dst_end


def _eastern_fallback_tz(now_utc: datetime) -> timezone:
    """DST-aware fixed offset (EDT=-4 / EST=-5) for the no-tzdata fallback."""
    offset = -4 if _us_eastern_is_dst(now_utc) else -5
    return timezone(timedelta(hours=offset))


def current_close_cycle_start(now: Optional[datetime] = None) -> datetime:
    """The most recent weekday 6pm ET at or before `now`, as a UTC-aware
    datetime. A cache row written before this is stale (a newer close has
    settled since). `now` is injectable for tests."""
    now = now or datetime.now(timezone.utc)
    # Prefer the real tz database; fall back to a DST-aware fixed offset only
    # when tzdata is missing from the deploy image.
    tz = _ET or _eastern_fallback_tz(now)
    local = now.astimezone(tz)
    boundary = local.replace(
        hour=_CLOSE_REFRESH_HOUR_ET, minute=0, second=0, microsecond=0
    )
    if boundary > local:
        boundary -= timedelta(days=1)
    while boundary.weekday() >= 5:  # Sat(5)/Sun(6) → step back to Friday's close
        boundary -= timedelta(days=1)
    return boundary.astimezone(timezone.utc)


def is_cache_fresh(cached_at: datetime, now: Optional[datetime] = None) -> bool:
    """True if a row cached at `cached_at` is still fresh: on/after the schema
    floor AND within the current trading-close cycle (written after the most
    recent settled close). Replaces the old rolling-TTL check."""
    if cached_at < CACHE_SCHEMA_FLOOR:
        return False
    return cached_at >= current_close_cycle_start(now)


def _parse_collected_at(raw: Any) -> Optional[datetime]:
    """A collection stamp as an aware UTC datetime, or None when missing or unreadable."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        at = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return at.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def freshness_stamp(collected_at: Any, now: Optional[datetime] = None) -> str:
    """The `cached_at` to write for data whose collection started at ``collected_at``.

    Never the write time when the start is known: data collected at 17:59 ET holds the PREVIOUS
    close, and stamped 18:01 it read as fresh for the whole next session (a weekend, on a
    Friday). Missing, unreadable or in the future → now, as before 2026-12-20."""
    now = now or datetime.now(timezone.utc)
    at = _parse_collected_at(collected_at)
    return (at if at is not None and at <= now else now).isoformat()


def report_predates_close_cycle(report: Any, now: Optional[datetime] = None) -> bool:
    """True when a report's data was collected before the current close cycle began, whatever
    its completion time says. For the readers that judge `research_reports.completed_at`.

    The INSTANT is compared, never the close's date: on a holiday, or when FMP posts a bar
    late, the close is legitimately older and a date test would regenerate on every open. A
    report without a readable stamp is not judged (False)."""
    at = _parse_collected_at(report.get(COLLECTED_AT_KEY)) if isinstance(report, dict) else None
    return at is not None and at < current_close_cycle_start(now)


def _short_interest_payload_stale(report: Any) -> bool:
    """A cached report whose short-interest signal has a 3-month change but an
    EMPTY `history` is a pre-feature artifact: current code always builds the
    12-month settlement series whenever `change_3m` exists (it needs >=2 FINRA
    rows ~90 days apart → >=2 history points). Treat such a report as stale so
    it regenerates and the trend chart fills — robust to entries cached AFTER
    the date floor by not-yet-redeployed code. Nasdaq-only tickers have
    change_3m=None and are never flagged, so this cannot loop once the backend
    runs the history-building code. Mirrors
    `finra_short_interest._is_stale_finra_snapshot` at the report layer."""
    try:
        si = ((report or {}).get("hidden_market_signals") or {}).get("short_interest") or {}
        return si.get("change_3m") is not None and not (si.get("history") or [])
    except Exception:
        return False


def _legacy_tier_from_change(pct: float) -> str:
    """Map |%| change to the 4-tier vocabulary for legacy entries that
    pre-date the σ-based classifier. No σ is stored on these payloads, so
    we approximate from magnitude alone. Bands chosen to mirror the live
    breakpoints for an average-volatility stock (~1.5% daily σ over a
    30-day window → 2σ ≈ ±8%)."""
    a = abs(pct)
    if a >= 15.0:
        return "Extreme"
    if a >= 7.0:
        return "Unusual"
    if a >= 2.0:
        return "Notable"
    return "Typical"


def patch_legacy_price_action(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Backfill the ground-truth fields onto a `price_action` block stored
    before change_pct / direction / window_label / tag were added.

    Reports stored in `research_reports.ticker_report_data` are not
    invalidated by CACHE_SCHEMA_FLOOR — they're the user's history. We
    patch them on read so iOS's strict decoder doesn't crash. The math
    mirrors `_build_price_action` in the data collector exactly.
    """
    if not isinstance(payload, dict):
        return payload

    # Key Vitals is deleted from the product: strip the internal scoring field
    # so it never reaches iOS. It's retained in stored JSONB as the persona-
    # rating input (see compute_quality_score / _scoring_inputs) but is NOT part
    # of the client contract. This read chokepoint covers the two raw-return
    # endpoints; the schema-validated return path drops it via model_dump.
    # Pop both names: new reports use "_scoring_inputs"; older stored reports
    # still carry the legacy "key_vitals".
    payload.pop("_scoring_inputs", None)
    payload.pop("key_vitals", None)

    pa = payload.get("price_action")
    if not isinstance(pa, dict):
        return payload
    if all(k in pa for k in ("change_pct", "direction", "window_label", "tag")):
        return payload

    prices = pa.get("prices") or []
    current_price = pa.get("current_price") or 0.0
    event = pa.get("event") or {}

    change_pct = 0.0
    if prices:
        idx = event.get("index", -1) if isinstance(event, dict) else -1
        if event and isinstance(idx, int) and 0 <= idx < len(prices):
            ref = prices[idx]
        else:
            ref = prices[0]
        if ref:
            change_pct = (current_price - ref) / ref * 100
    change_pct = round(change_pct, 1)

    if abs(change_pct) < 1.0:
        direction = "flat"
    elif change_pct > 0:
        direction = "up"
    else:
        direction = "down"

    legacy_tier = _legacy_tier_from_change(change_pct)
    if event:
        window_label = f"Since {event.get('date', '')}".strip()
        tag = event.get("tag") or legacy_tier
    else:
        window_label = "Last 30 Days"
        tag = legacy_tier

    pa.setdefault("change_pct", change_pct)
    pa.setdefault("direction", direction)
    pa.setdefault("window_label", window_label)
    pa.setdefault("tag", tag)
    pa.setdefault("tier", legacy_tier)
    payload["price_action"] = pa
    return payload


def _normalize_key(ticker: str, persona: str) -> tuple[str, str]:
    return ticker.upper().strip(), persona.lower().strip()


async def get_cached_report(
    ticker: str, persona: str
) -> Optional[Dict[str, Any]]:
    """Return the cached ticker_report_data JSONB if fresh (< 24h), else None.

    On any DB error, logs the underlying type+message and returns None so the
    caller falls through to regeneration. The error is intentionally swallowed
    here because cache misses are recoverable; cache lookups must never break
    the request path.
    """
    ticker, persona = _normalize_key(ticker, persona)

    def _query() -> Optional[Dict[str, Any]]:
        try:
            supabase = get_supabase()
            row = (
                supabase.table(TABLE_NAME)
                .select("ticker_report_data, cached_at")
                .eq("ticker", ticker)
                .eq("persona", persona)
                .limit(1)
                .execute()
            )
            if not row.data:
                return None

            entry = row.data[0]
            cached_at_str = entry.get("cached_at")
            if not cached_at_str:
                return None

            cached_at = datetime.fromisoformat(
                cached_at_str.replace("Z", "+00:00")
            )
            # Close-aligned freshness (not a rolling TTL): stale once a newer
            # market close has settled, so the first post-close viewer regenerates.
            if not is_cache_fresh(cached_at):
                logger.info(
                    f"ticker_report_cache STALE/PRE-FLOOR for {ticker}/{persona} "
                    f"(cached_at={cached_at.isoformat()}, "
                    f"cycle_start={current_close_cycle_start().isoformat()})"
                )
                return None

            data = entry.get("ticker_report_data")
            if not isinstance(data, dict):
                return None
            # Provenance stamp (report_degradation.GROUNDING_FREE_KEY): a row without it was
            # written by the pre-retirement code, possibly from Google Search grounded
            # research, and that code wrote rows AFTER CACHE_SCHEMA_FLOOR — so the clock
            # above cannot catch it. Served free to every user, so a miss (regenerate).
            if not report_is_grounding_free(data):
                logger.warning(
                    "ticker_report_cache row for %s/%s is a pre-retirement report (no %s "
                    "stamp — possibly Google Search grounded) — treated as a miss",
                    ticker, persona, GROUNDING_FREE_KEY,
                )
                return None
            # Defence in depth: neither door writes a report that lost a Financials section
            # to a degraded upstream build (it is delivered to its buyer, never shared), but
            # if one ever lands here it must read as a miss. The key literal mirrors
            # `ticker_report_data_collector.DEGRADED_SECTIONS_KEY` (importing the collector
            # here would be circular; a test pins the two equal).
            if data.get(PARTIAL_REPORT_KEY):
                logger.warning(
                    "[report-partial-not-shared] ticker_report_cache row for %s/%s lost "
                    "sections %s — treated as a miss", ticker, persona,
                    data.get(PARTIAL_REPORT_KEY),
                )
                return None
            if not report_dcf_source_matches(data):
                logger.info(
                    f"ticker_report_cache DCF-SOURCE MISMATCH for {ticker}/{persona} "
                    f"(built under the other DCF_ENABLED setting) — regenerating"
                )
                return None
            if _short_interest_payload_stale(data):
                logger.info(
                    f"ticker_report_cache SHORT-INTEREST-STALE for "
                    f"{ticker}/{persona} (change_3m present, history empty) — "
                    f"regenerating so the 12-month chart fills"
                )
                return None
            return data
        except Exception as e:
            logger.warning(
                f"ticker_report_cache read failed for {ticker}/{persona}: "
                f"{type(e).__name__}: {e}"
            )
            return None

    return await asyncio.to_thread(_query)


def report_schema_problem(report: Any) -> Optional[str]:
    """Why a report does not satisfy `TickerReportResponse`, or None when it does.

    SYNC and CPU-bound on a ~200 KB report: call it off the loop. iOS decodes this shape
    all-or-nothing, so one bad field fails the whole screen, and neither door checked before
    a report reached a shared cache. Judges the payload a client is served, so the published
    estimate is dropped first while DCF is off. The message holds field names and types only,
    never the report's text.
    """
    try:
        TickerReportResponse(**strip_caydex_if_disabled(report))
    except ValidationError as e:
        first = e.errors(include_url=False, include_input=False)[:3]
        return (
            f"{e.error_count()} field(s): "
            + "; ".join(
                f"{'.'.join(str(part) for part in err.get('loc', ()))} ({err.get('type')})"
                for err in first
            )
        )
    except TypeError as e:
        return f"{type(e).__name__}: {e}"
    return None


async def upsert_cached_report(
    ticker: str, persona: str, ticker_report_data: Dict[str, Any]
) -> None:
    """Write or refresh the cache row for (ticker, persona).

    Fire-and-forget: failures are logged but never raised. Callers can
    `await` this for sequencing but it should never block the response.

    REFUSES (ERROR, no write) a report without the provenance stamp
    (report_degradation.GROUNDING_FREE_KEY): `get_cached_report` would read it as a miss,
    so writing it buys nothing and only hides the bug. Every report `assemble_report`
    builds from a `_collect_fresh` collection carries it; an unstamped one here means a
    collection from some other producer reached a shared cache.

    REFUSES (ERROR, no write) a report that fails `TickerReportResponse`: one choke point for
    both doors. The direct door used to validate only AFTER this write, so an invalid report
    was refunded to its buyer and then answered DATA_INCOMPLETE to everyone until the close.

    SKIPS (INFO, no write) a report collected before the current close cycle (2026-12-20):
    every read would miss it, and the two doors run apart, so a slow run that started before
    18:00 ET could replace the valid report another run collected after it.
    """
    ticker, persona = _normalize_key(ticker, persona)

    if not report_is_grounding_free(ticker_report_data):
        logger.error(
            "ticker_report_cache write REFUSED for %s/%s — the report has no %s stamp "
            "(value %r), so every read would miss it. Its collection was not built by "
            "TickerReportDataCollector._collect_fresh.",
            ticker, persona, GROUNDING_FREE_KEY,
            ticker_report_data.get(GROUNDING_FREE_KEY)
            if isinstance(ticker_report_data, dict) else type(ticker_report_data).__name__,
        )
        return

    if report_predates_close_cycle(ticker_report_data):
        logger.info(
            "ticker_report_cache write SKIPPED for %s/%s: collected at %s, before the current "
            "close cycle — no read would serve it",
            ticker, persona, ticker_report_data.get(COLLECTED_AT_KEY),
        )
        return

    schema_problem = await asyncio.to_thread(report_schema_problem, ticker_report_data)
    if schema_problem:
        logger.error(
            "[report-schema-invalid] ticker_report_cache write REFUSED for %s/%s: %s",
            ticker, persona, schema_problem,
        )
        return

    def _upsert() -> None:
        try:
            supabase = get_supabase()
            supabase.table(TABLE_NAME).upsert(
                {
                    "ticker": ticker,
                    "persona": persona,
                    "ticker_report_data": ticker_report_data,
                    # When its data was collected, not when it was written: see
                    # `freshness_stamp`.
                    "cached_at": freshness_stamp(ticker_report_data.get(COLLECTED_AT_KEY)),
                },
                on_conflict="ticker,persona",
                # postgrest-py defaults every write to returning=representation, so this
                # echoed the whole `ticker_report_data` blob (~235 KB avg) straight back.
                # Nothing reads the result.
                returning="minimal",
            ).execute()
            logger.info(
                f"ticker_report_cache UPSERTED for {ticker}/{persona}"
            )
        except Exception as e:
            logger.warning(
                f"ticker_report_cache upsert failed for {ticker}/{persona}: "
                f"{type(e).__name__}: {e}"
            )

    await asyncio.to_thread(_upsert)
