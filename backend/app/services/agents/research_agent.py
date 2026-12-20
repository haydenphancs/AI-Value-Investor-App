"""
ResearchAgent — Deep-research pipeline for the `/research/generate`
("Generate Analysis") flow.

Phases:
  1. **Collect** — `TickerReportDataCollector` fetches FMP +
     AnalystService + HoldersService in parallel, computes metrics,
     and pre-builds deterministic real-data report sections.
  2. **Agentic deep research** — Gemini with FMP tool declarations
     runs up to MAX_AGENTIC_ROUNDS rounds of autonomous data
     gathering through the persona's investment lens. Returns a
     free-text research synthesis fed into Stage A.
  3. **Stage A (structural shell)** — single Gemini JSON call for
     scoring + categorization fields only. Narrative slots come back
     as empty strings.
  4. **Assemble** — `collector.assemble_report` merges deterministic
     sections with the Stage-A shell. Real-data wins for numerics.
  5. **Stage B (parallel narratives)** — N parallel
     `gemini.generate_text` calls write the persona-styled prose.
     Each job is independent; one failure falls back to an honest
     sentinel without breaking the others.

Compared to `TickerReportService` (direct path), only Phase 2 is
extra here — the agentic loop is exactly the depth premium that
Generate Analysis credits buy.
"""

from __future__ import annotations

import asyncio
import json
import logging

from app.config import settings
from typing import Any, Awaitable, Callable, Dict, List, Optional

from google.genai import types

from app.integrations.fmp import FMPClient
from app.integrations.gemini import GeminiClient
from app.integrations.gemini import (
    _log_gemini_usage,
    _response_finish,
    _response_usage,
    is_transient_gemini_error,
    send_chat_message,
    truncate_tool_result,
)
from app.services.agents.fmp_tools import (
    SCORE_EXCLUDED_FIELDS,
    _scrub,
    build_fmp_tool_declarations,
    build_tool_handlers,
    tool_error_message,
)
from app.services.report_degradation import (
    REPORT_DEGRADED_KEY,
    _degraded_reason,
)
from app.services.agents.narrative_prompts import (
    build_narrative_jobs,
    build_stage_a_prompt,
    STAGE_B_PARTIAL_SECTION,
    generate_stage_a_shell,
    run_narrative_jobs,
    agentic_thinking_budget,
    stage_b_is_partial,
    stage_b_outage_reason,
    synthesize_core_thesis,
    synthesize_critical_factors,
    thesis_empty_reason,
)
from app.services.agents.persona_config import PersonaConfig, get_persona_config
from app.services.agents.ticker_report_data_collector import (
    CollectedTickerData,
    TickerReportDataCollector,
    _score_excluded,
    build_financial_context,
    record_degraded_section,
)

logger = logging.getLogger(__name__)

# Max tool-calling rounds before forcing synthesis
MAX_AGENTIC_ROUNDS = 4


def _response_parts(response: Any) -> List[Any]:
    """Parts of the first candidate. The unified SDK has no top-level
    `response.parts`; parts live under `candidates[0].content.parts`."""
    try:
        cand = (response.candidates or [None])[0]
        if cand and cand.content and cand.content.parts:
            return list(cand.content.parts)
    except (AttributeError, TypeError, IndexError):
        pass
    return []


def _safe_response_text(response: Any) -> str:
    """Defensive accessor for Gemini's `response.text`.

    The SDK's `.text` property raises ValueError when the candidate has no text
    Part (e.g. only function calls, or `finish_reason=STOP` with empty content),
    so we wrap the access itself. Falls back to walking the candidate's parts and
    concatenating any text parts, then returns "" as a last resort.
    """
    try:
        return response.text or ""
    except (ValueError, AttributeError):
        pass
    try:
        chunks: List[str] = []
        for p in _response_parts(response):
            try:
                t = p.text
            except (ValueError, AttributeError):
                continue
            if t:
                chunks.append(t)
        return "\n".join(chunks)
    except (ValueError, AttributeError, TypeError):
        return ""


def _research_complete_text(response: Any, fc: Any) -> str:
    """The synthesis carried by a `research_complete` turn: the model's prose if it wrote
    any, else the call's `summary`. "" when it carried neither — the caller falls back
    rather than shipping a placeholder as the 20-credit deep-research premium (the old
    `"Research complete."` default was exactly that)."""
    text = _safe_response_text(response)
    if text.strip():
        return text
    args = dict(fc.args) if getattr(fc, "args", None) else {}
    summary = args.get("summary")
    return summary if isinstance(summary, str) and summary.strip() else ""


def _function_calls(response: Any) -> List[Any]:
    """Named function calls in the first candidate, in order."""
    calls: List[Any] = []
    for part in _response_parts(response):
        fc = getattr(part, "function_call", None)
        if fc and getattr(fc, "name", None):
            calls.append(fc)
    return calls


class ResearchAgent:
    """Autonomous research agent for the Generate Analysis flow.

    Produces the complete `TickerReportResponse` JSON for the iOS
    frontend, with real FMP-grounded numbers and AI narrative scored
    through the chosen persona's investment philosophy.
    """

    def __init__(
        self,
        persona_key: str,
        fmp: FMPClient,
        gemini: GeminiClient,
    ):
        self.persona: PersonaConfig = get_persona_config(persona_key)
        self.fmp = fmp
        self.gemini = gemini
        self.collector = TickerReportDataCollector(fmp=fmp)
        # Free-text agent findings from phase 2; surfaced to research_service
        # as the legacy `full_report` column.
        self.research_findings: str = ""

    # ── Main pipeline ─────────────────────────────────────────────────

    async def run(
        self,
        ticker: str,
        progress_cb: Optional[Callable[..., Any]] = None,
    ) -> Dict[str, Any]:
        """Execute the full research pipeline.

        Returns a `TickerReportResponse`-shaped dict ready to store in
        `research_reports.ticker_report_data`.
        """
        ticker = ticker.upper().strip()

        # ── Phase 1: collect ─────────────────────────────────────────
        if progress_cb:
            await progress_cb(5, "Gathering market data...")

        out = await self.collector.collect(ticker, self.persona.key)
        evidence = build_financial_context(out)

        if progress_cb:
            await progress_cb(20, f"{self.persona.agent_label} analyzing data...")

        # ── Phase 2: agentic deep research ───────────────────────────
        research_text = await self._agentic_research(out, evidence)
        self.research_findings = research_text

        if progress_cb:
            await progress_cb(55, "Deep research complete, synthesizing...")

        # ── Phase 3: Stage A (structural shell) ──────────────────────
        shell = await self._generate_stage_a(out, evidence, research_text)

        # A degraded Stage A can never be delivered, so stop here. Carrying on used to cost
        # 30 s, ~15 Gemini calls and an agent slot for a report that was certain to be
        # refunded. An untagged degraded report is charged 20 credits, marked completed (the
        # `except`-only refund never fires) and written to the SHARED cache, so the marker
        # goes back under REPORT_DEGRADED_KEY, the key `generate_report`'s gate reads.
        stage_a_degradation = _degraded_reason(shell)
        if stage_a_degradation:
            return {REPORT_DEGRADED_KEY: stage_a_degradation}

        if progress_cb:
            await progress_cb(75, "Building report...")

        # ── Phase 4: assemble (real-data + Stage A merge) ────────────
        # On a worker thread, exactly as the direct path (`TickerReportService`) does:
        # assemble_report is sync and makes blocking Supabase reads (sector benchmarks for
        # the competitor set, moat sector medians, peer moats) that would otherwise stall
        # every other request on the single-worker loop. `out` is this run's own deep copy
        # (`collector.collect`), and nothing else touches it while the thread runs.
        report = await asyncio.to_thread(self.collector.assemble_report, out, shell)

        # ── Phase 5: Stage B narratives + cross-module thesis synthesis ──
        # Both mutate `report` in place on disjoint keys (Stage B fills
        # per-field prose; synthesize_core_thesis rewrites core_thesis from
        # every FINAL module verdict), so they run concurrently.
        if progress_cb:
            await progress_cb(85, "Writing narrative insights...")

        jobs = build_narrative_jobs(self.persona, evidence, report)
        narrative_outcome, _ = await asyncio.gather(
            # Pass `evidence` so Stage B can hoist it into a single Gemini
            # context cache shared across all N parallel narrative calls.
            run_narrative_jobs(jobs, self.gemini, self.persona, evidence),
            synthesize_core_thesis(report, self.persona, self.gemini, evidence),
        )

        # A report that is mostly fallbacks, or has no thesis, is a non-delivery too, and the
        # only signal of it is here: every failed job already landed on its sentinel and
        # validates. Below the refund line a run can still have lost too much to share.
        stage_b_degradation = stage_b_outage_reason(
            narrative_outcome, ticker=ticker, persona=self.persona.key,
        ) or thesis_empty_reason(report, ticker=ticker, persona=self.persona.key)
        if stage_b_degradation:
            return {REPORT_DEGRADED_KEY: stage_b_degradation}
        if stage_b_is_partial(narrative_outcome):
            record_degraded_section(report, STAGE_B_PARTIAL_SECTION)

        # Critical Factors — after the thesis so it reads the FINAL bear case;
        # distinct Deep Dive areas + broad watch triggers (Fed / war / earnings
        # / analyst / market). Stage A/B factors stay as the fallback.
        await synthesize_critical_factors(
            report, self.persona, self.gemini, evidence,
        )

        if progress_cb:
            await progress_cb(95, "Validating and finalizing...")

        return report

    # ── Phase 2: agentic deep research ────────────────────────────────

    async def _agentic_research(
        self, out: CollectedTickerData, evidence: str,
    ) -> str:
        """Multi-round agentic loop. Gemini autonomously requests
        additional FMP data through function calling, returning a
        free-text research synthesis.

        On failure, falls back to a single-pass plain-text analysis
        that still yields useful narrative context for Stage A.
        """
        ticker = out.ticker
        company_name = out.profile.get("companyName", ticker)
        tools = build_fmp_tool_declarations()
        # Dividends and buybacks reach the model only as this report's own checked Signal of
        # Confidence figures, never FMP's raw cash-flow lines (INTC's "buybacks" were RSU
        # tax withholding) — fmp_tools, "never the raw cash-flow lines".
        handlers = build_tool_handlers(
            self.fmp, subject_ticker=ticker, signal_of_confidence=out.signal_of_confidence,
            left_out_fields=SCORE_EXCLUDED_FIELDS if _score_excluded(out) else frozenset(),
        )

        persona_instruction = (
            f"{self.persona.system_prompt}\n\n"
            f"You are conducting deep research on {ticker}. You have access "
            f"to tools that can fetch additional financial data. Review the "
            f"provided data, identify gaps in your analysis, and use the "
            f"tools to fetch any additional data you need. When you have "
            f"enough data, call the 'research_complete' tool with a summary "
            f"of your key findings.\n\n"
            f"IMPORTANT: Focus your research on what matters most for your "
            f"investment philosophy. You don't need to call every tool — "
            f"only fetch data that will materially improve your analysis."
        )

        research_prompt = (
            f"Analyze {company_name} ({ticker}) for potential investment.\n\n"
            f"FINANCIAL DATA AVAILABLE:\n{evidence}\n\n"
            f"Review this data through your investment lens. If you need "
            f"additional data (quarterly trends, dividends, sector context, "
            f"more news, extended history), use the available tools. When "
            f"done, call research_complete."
        )

        try:
            chat = self.gemini.create_tool_chat(
                system_instruction=persona_instruction,
                tools=[tools],
                temperature=0.7,
                max_output_tokens=settings.GEMINI_MAX_TOKENS,
                # Its OWN setting (SYSTEM_DESIGN_GUIDELINES 9b.7). This loop is up to
                # five calls per deep report and had no thinking knob at all, so it
                # billed thought tokens at the output rate while every other stage
                # was capped — and eval_report_thinking.py never measured it.
                thinking_budget=agentic_thinking_budget(),
            )

            final_text = ""
            response = None
            for round_num in range(MAX_AGENTIC_ROUNDS):
                logger.info(
                    f"Agent {self.persona.key} round {round_num + 1}/"
                    f"{MAX_AGENTIC_ROUNDS}"
                )

                if round_num == 0:
                    response = await send_chat_message(
                        chat, research_prompt,
                        what=f"Stage-A agentic round 1 ({self.persona.key})",
                    )
                    _log_gemini_usage(
                        _response_usage(response), call_site="research_agentic",
                        model=self.gemini.model_name, tag=f"{ticker}:{self.persona.key}:r1",
                        finish=_response_finish(response),
                    )

                # Walk parts: handle function calls; collect tool responses
                has_function_call = False
                response_parts: List[types.Part] = []
                for part in _response_parts(response):
                    fc = part.function_call
                    if not (fc and fc.name):
                        continue
                    has_function_call = True

                    if fc.name == "research_complete":
                        final_text = _research_complete_text(response, fc)
                        if final_text:
                            return final_text
                        logger.warning(
                            "Agent %s round %d: research_complete carried no summary or "
                            "text (ticker=%s) — falling back to single-pass analysis",
                            self.persona.key, round_num + 1, ticker,
                        )
                        return await self._fallback_text_analysis(out, evidence)

                    handler = handlers.get(fc.name)
                    args = dict(fc.args) if fc.args else {}
                    logger.info(f"Agent calling tool: {fc.name}({args})")

                    if handler is None:
                        result = {"error": f"Unknown tool: {fc.name}"}
                    else:
                        try:
                            result = await handler(args)
                        except Exception as e:
                            # The fmp_tools handlers catch their own FMP errors; this arm
                            # sees whatever escapes them, and it goes to Gemini too — so
                            # the same redaction applies (never an `apikey=` URL).
                            logger.warning(
                                "Tool %s failed (ticker=%s): %s", fc.name, ticker,
                                _scrub(f"{type(e).__name__}: {e}", self.fmp),
                            )
                            result = {"error": tool_error_message(e, self.fmp)}

                    response_parts.append(
                        types.Part.from_function_response(
                            name=fc.name,
                            # One structural budget for every tool result (was a hard
                            # `[:5000]` cut that handed the model broken JSON).
                            response={
                                "result": json.dumps(truncate_tool_result(result), default=str)
                            },
                        )
                    )

                if has_function_call and response_parts:
                    response = await send_chat_message(
                        chat, response_parts,
                        what=f"Stage-A tool follow-up ({self.persona.key})",
                    )
                    _log_gemini_usage(
                        _response_usage(response), call_site="research_agentic",
                        model=self.gemini.model_name,
                        tag=f"{ticker}:{self.persona.key}:r{round_num + 2}",
                        finish=_response_finish(response),
                    )
                    continue

                # No function call this round — extract whatever text the
                # model emitted and break the loop. If Gemini returned an
                # empty candidate (finish_reason=STOP with no parts), this
                # yields "" and we fall through to the fallback path below.
                final_text = _safe_response_text(response)
                if not final_text:
                    logger.warning(
                        f"Agent {self.persona.key} round {round_num + 1}: "
                        f"Gemini returned empty response — falling back to "
                        f"single-pass analysis."
                    )
                    return await self._fallback_text_analysis(out, evidence)
                break

            if final_text:
                return final_text

            # The loop ran every round, and each one ended in a tool call. The LAST of those
            # rounds still sent its tool results and received a reply — `response` — which no
            # round ever read. It is the one turn that holds every fetched datum, and the most
            # likely place for the model to finish: it used to be thrown away and replaced by
            # a single-pass fallback that sees none of the tool data the user's 20 credits
            # paid for, under a false AGENTIC_ROUNDS_EXHAUSTED (C11). Read it first, with the
            # same rules as a round.
            last_calls = _function_calls(response)
            done = next((c for c in last_calls if c.name == "research_complete"), None)
            if done is not None:
                final_text = _research_complete_text(response, done)
                if final_text:
                    return final_text
                logger.warning(
                    "Agent %s final reply: research_complete carried no summary or text "
                    "(ticker=%s) — falling back to single-pass analysis",
                    self.persona.key, ticker,
                )
                return await self._fallback_text_analysis(out, evidence)
            if not last_calls:
                final_text = _safe_response_text(response)
                if final_text.strip():
                    return final_text
                logger.warning(
                    "Agent %s final reply after %d tool rounds was EMPTY (ticker=%s) — "
                    "falling back to single-pass analysis",
                    self.persona.key, MAX_AGENTIC_ROUNDS, ticker,
                )
                return await self._fallback_text_analysis(out, evidence)
            # Still asking for tools: the budget really is exhausted. Any prose alongside a
            # pending call is a preamble ("let me check the cash flow…"), not a synthesis —
            # a round would ignore it too — so it is not shipped as the findings.

            # Every round ended in a tool call and the budget ran out before the model
            # ever called `research_complete` — so there IS no synthesis. This used to
            # return the literal string "Research analysis complete.", which is not a
            # sentinel anything checks: it flows into `build_stage_a_prompt` as
            # `deep_findings` and becomes the entire deep-research premium the user paid
            # 20 credits for, on a report that is otherwise indistinguishable from a
            # good one (not degraded, delivered, cached, and re-sold to the next buyer
            # through the shared cross-user lookup). The agentic loop is the ONLY thing
            # this path has over the free direct path, so silently shipping nothing from
            # it is the most expensive no-op in the product.
            #
            # Do the synthesis the loop never got to instead. The single-pass fallback
            # already exists for the "loop blew up" case and sees the same evidence.
            # AGENTIC_ROUNDS_EXHAUSTED is the marker to grep: this is the deep door's silent
            # degradation, and the rate matters most while REPORT_AGENTIC_THINKING_BUDGET=0
            # is unmeasured on this path (thinking OFF is exactly the setting that could
            # make the model keep calling tools rather than judge it has enough).
            logger.warning(
                "AGENTIC_ROUNDS_EXHAUSTED ticker=%s persona=%s rounds=%d pending=%s — no "
                "research_complete; running the single-pass synthesis so Stage A gets real "
                "findings instead of a placeholder",
                ticker, self.persona.key, MAX_AGENTIC_ROUNDS,
                ",".join(c.name for c in last_calls),
            )
            return await self._fallback_text_analysis(out, evidence)

        except Exception as e:
            # An upstream capacity condition (quota, overload, timeout) that outlived its
            # retries is handled below and logs WARNING, never a Sentry page with a stack.
            transient = is_transient_gemini_error(e)
            logger.log(
                logging.WARNING if transient else logging.ERROR,
                "Agentic research failed for %s (persona=%s): %s: %s — running the "
                "single-pass analysis without the tool research",
                ticker, self.persona.key, type(e).__name__, e,
                exc_info=not transient,
            )
            return await self._fallback_text_analysis(out, evidence)

    async def _fallback_text_analysis(
        self, out: CollectedTickerData, evidence: str,
    ) -> str:
        """Single-pass narrative when the agentic loop blows up."""
        prompt = (
            f"Produce a comprehensive investment research analysis for "
            f"{out.profile.get('companyName', out.ticker)} ({out.ticker}).\n\n"
            f"FINANCIAL DATA:\n{evidence}\n\n"
            f"Cover: business quality, competitive moat, financial health, "
            f"growth prospects, valuation, risks, and your investment thesis."
        )
        try:
            result = await self.gemini.generate_text(
                prompt=prompt,
                system_instruction=self.persona.system_prompt,
            )
            text = result.get("text") or ""
            if not text.strip():
                logger.warning(
                    "[agentic-no-findings] ticker=%s persona=%s finish=%s: the fallback "
                    "analysis came back blank; Stage A runs without findings",
                    out.ticker, self.persona.key, result.get("finish_reason") or "-",
                )
            return text
        except Exception as e:
            # Empty, never a sentence: whatever this returns reaches Stage A as "DEEP RESEARCH
            # FINDINGS" and `full_report`. An empty string leaves the block out.
            logger.error(
                "[agentic-no-findings] ticker=%s persona=%s: %s: %s",
                out.ticker, self.persona.key, type(e).__name__, e,
            )
            return ""

    # ── Phase 3: Stage A (structural shell) ──────────────────────────

    async def _generate_stage_a(
        self,
        out: CollectedTickerData,
        evidence: str,
        deep_findings: str,
    ) -> Dict[str, Any]:
        """One Gemini JSON call for scoring + categorization. Uses the
        agentic-loop's research synthesis as additional context."""
        ticker = out.ticker
        company_name = out.profile.get("companyName", ticker)
        prompt = build_stage_a_prompt(
            self.persona,
            company_name,
            ticker,
            evidence,
            deep_findings=deep_findings,
        )

        return await generate_stage_a_shell(self.gemini, self.persona, ticker, prompt)
