"""Source-scan guards for the stock-detail Financials tab's STATE fixes (review of 2026-12-21).

There is no XCTest target, so the Swift is pinned from Python (testing.md §3): comments are
stripped first (the WHY comment beside each fix names every token asserted here), each
assertion is brace-bound to the declaration it is about, and every guard was mutation-checked
(each fix reverted in memory turns this file red; an unchanged file keeps it green).

Pinned:
- FIN-X-1 / FIN-STATE-3 / RB-IOS-4: a failed SEGMENT feed is an outage (Try Again, a snapshot
  card kept, never landed), never "Total Revenue 100%" as the company's mix (card + Cay AI).
- FIN-STATE-1 / HC-IOS-1 / HC-IOS-2 / HC-IOS-5: a Health Check build that lost a data leg or
  its profile rates only the rows drawn; the card and Cay AI say the rating is partial, and a
  snapshot card never keeps a live outage's flags.
- HC-IOS-4: Cay AI gets the N/M row's own reason, never "negative equity" for zero equity.
- FIN-STATE-2: an unchecked buyback figure withholds what is built from it (the chart's buyback
  bars and cells, the buyback / total yield, a yield-graded status) on the card and in Cay AI's
  context — never the dividend rows — with no new retry (the pinned no-retry rule).
- SOC-IOS-6: the share-count window is the server's, never one ending on an EPS estimate.
- FIN-STATE-4: no Try Again that does nothing while a run is in flight.
- EARN-IOS-2: Cay AI's Next Earnings day is Gregorian and English on every phone.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_IOS = _ROOT / "frontend" / "ios" / "ios"
_VM = _IOS / "ViewModels" / "TickerDetailViewModel.swift"
_CONTENT = _IOS / "Views" / "Organisms" / "TickerFinancialsContent.swift"
_SCREEN = _IOS / "Views" / "Screens" / "TickerDetailView.swift"
_HC_CARD = _IOS / "Views" / "Organisms" / "HealthCheckSectionCard.swift"
_RB_CARD = _IOS / "Views" / "Organisms" / "RevenueBreakdownSectionCard.swift"
_SOC_CARD = _IOS / "Views" / "Organisms" / "SignalOfConfidenceSectionCard.swift"
_SERVICES = _ROOT / "backend" / "app" / "services"


# ── helpers ──────────────────────────────────────────────────────────────────


def _strip(src: str) -> str:
    """Drop `//` and nested `/* */` comments; string literals stay as they are."""
    out, i, depth, in_str = [], 0, 0, False
    while i < len(src):
        two = src[i:i + 2]
        if depth:
            if two == "/*":
                depth, i = depth + 1, i + 2
            elif two == "*/":
                depth, i = depth - 1, i + 2
            else:
                i += 1
            continue
        c = src[i]
        if in_str:
            if c == "\\":
                out.append(src[i:i + 2])
                i += 2
                continue
            in_str = c not in '"\n'
            out.append(c)
            i += 1
            continue
        if two == "//":
            while i < len(src) and src[i] != "\n":
                i += 1
            continue
        if two == "/*":
            depth, i = 1, i + 2
            continue
        in_str = c == '"'
        out.append(c)
        i += 1
    return "".join(out)


def _code(path: Path) -> str:
    return _strip(path.read_text(encoding="utf-8"))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _brace_body(src: str, start: int) -> str:
    """The text between the first `{` at or after `start` and its matching `}`."""
    open_at = src.index("{", start)
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_at + 1:i]
    raise AssertionError("unbalanced braces")


def _decl(src: str, pattern: str) -> str:
    """The brace-bounded body of the ONE declaration whose header matches `pattern`."""
    found = list(re.finditer(pattern, src))
    assert len(found) == 1, f"{pattern!r} matched {len(found)} times"
    return _brace_body(src, found[0].end())


def _if_block(src: str, condition: str) -> str:
    """The body of the first `if <condition> {` (a regex for the condition)."""
    m = re.search(rf"\bif\s+{condition}\s*\{{", src)
    assert m, f"no `if {condition} {{ … }}` block"
    return _brace_body(src, m.end() - 1)


def _after_block(src: str, condition: str) -> str:
    """What follows the closing `}` of the first `if <condition> {` block."""
    m = re.search(rf"\bif\s+{condition}\s*\{{", src)
    assert m, f"no `if {condition} {{ … }}` block"
    body = _brace_body(src, m.end() - 1)
    return src[m.end() + len(body) + 1:]


def _vm() -> str:
    return _code(_VM)


def _fetcher(name: str) -> str:
    return _decl(_vm(), rf"\bprivate\s+func\s+{name}\(")


def _do_arm(body: str) -> str:
    m = re.search(r"\}\s*catch\s*\{", body)
    assert m, "the fetcher lost its catch arm"
    return body[: m.start()]


def _catch_arm(body: str) -> str:
    m = re.search(r"\}\s*catch\s*\{", body)
    assert m, "the fetcher lost its catch arm"
    return _brace_body(body, m.end() - 1)


def _financials_context() -> str:
    return _decl(_vm(), r"\bprivate\s+var\s+financialsContext\s*:\s*String\?\s*")


def _soc_context() -> str:
    return _decl(_vm(), r"\bvar\s+signalOfConfidenceContext\s*:\s*String\?\s*")


def _content_body() -> str:
    content = _decl(_code(_CONTENT), r"\bstruct\s+TickerFinancialsContent\s*:\s*View\s*")
    return _decl(content, r"\bvar\s+body\s*:\s*some\s+View\s*")


def test_the_helpers_are_not_vacuous():
    src = 'let a = "// kept" // gone\n/* x /* y */ z */func f() { if t { u() } else { v() } }'
    code = _strip(src)
    assert '"// kept"' in code and "gone" not in code and "z" not in code
    assert _flat(_decl(code, r"\bfunc\s+f\(")) == "if t { u() } else { v() }"
    assert _if_block(code, "t").strip() == "u()"
    assert _after_block(code, "t").startswith(" else { v() }")
    with pytest.raises(AssertionError):
        _decl(code, r"\bfunc\s+g\(")
    with pytest.raises(AssertionError):
        _if_block(code, "w")
    for path in (_VM, _CONTENT, _SCREEN, _HC_CARD, _RB_CARD, _SOC_CARD):
        assert len(_code(path)) > 2000, path.name


# ── FIN-X-1 / FIN-STATE-3 / RB-IOS-4: a failed segment feed ─────────────────────


def test_a_failed_segment_feed_is_an_outage_never_a_landed_answer():
    """The server says "segmentation_unavailable" and sends one Total Revenue bar. The tab
    names the section with Try Again, a snapshot card (the real split) stays, and the part is
    never marked landed — exactly as for a failed fetch."""
    do = _do_arm(_fetcher("fetchRevenueBreakdown"))
    fence = do.index("guard isCurrentFinancialsRun(generation")
    m = re.search(r"\bif\s+dto\.segmentsUnavailable\s*\{", do)
    assert m and m.start() > fence, "the segment outage is not checked (after the run fence)"
    outage = _brace_body(do, m.end() - 1)
    assert re.search(
        r'return\s+FinancialsFailure\(section:\s*"Revenue Breakdown",\s*message:\s*nil\)', outage
    ), "a failed segment feed offers no Try Again"
    kept = _if_block(outage, r"snapshotPaintedParts\[\.revenueBreakdown\]\s*==\s*nil")
    assert _flat(kept) == "self.revenueBreakdownData = dto.toDisplayModel()"
    assert outage.count("self.revenueBreakdownData") == 1, "the partial card replaces a snapshot card"
    for landed in ("markLiveLanded", "keepSnapshot"):
        assert landed not in outage, f"a failed segment feed calls {landed}"
    # The healthy answer still lands, after the outage branch.
    assert do.index("markLiveLanded(.revenueBreakdown)") > m.start()


def test_cay_ai_is_never_told_a_failed_segment_feed_as_the_mix():
    ctx = _financials_context()
    cond = r"let\s+rb\s*=\s*revenueBreakdownData\s*,\s*rb\.segmentsUnavailable"
    assert _flat(_if_block(ctx, cond)) == "parts.append(RevenueBreakdownData.segmentsUnavailableContextLine)"
    assert re.match(
        r"\s*else\s+if\s+let\s+rb\s*=\s*revenueBreakdownData\s*,\s*rb\.revenueBasis\s*>\s*0\s*\{",
        _after_block(ctx, cond),
    ), "the 'Revenue mix' line is not the else branch of the outage"


def test_the_revenue_card_says_the_segments_did_not_load():
    src = _code(_RB_CARD)
    card = _decl(src, r"\bstruct\s+RevenueBreakdownSectionCard\s*:\s*View\s*")
    body = _decl(card, r"\bvar\s+body\s*:\s*some\s+View\s*")
    assert _flat(_if_block(body, r"data\.segmentsUnavailable")) == "segmentsUnavailableNote"
    assert body.index("segmentsUnavailableNote") < body.index("RevenueBreakdownChartView(data: data)")
    note = _decl(card, r"\bprivate\s+var\s+segmentsUnavailableNote\s*:\s*some\s+View\s*")
    assert "Text(RevenueBreakdownData.segmentsUnavailableNote)" in note
    assert "AppColors.textSecondary" in note and ".accessibilityElement(children: .combine)" in note
    assert "segmentsUnavailable: true" in src[src.index("#Preview"):], "no preview of the outage card"


# ── FIN-STATE-1 / HC-IOS-1 / HC-IOS-2 / HC-IOS-5: a partial Health Check ───────


def test_a_partial_health_check_build_is_flagged_and_counts_the_profile():
    assert re.search(
        r"@Published\s+private\(set\)\s+var\s+healthCheckIsDegraded\s*:\s*Bool\s*=\s*false", _vm())
    do = _do_arm(_fetcher("fetchHealthCheck"))
    write = _flat(_if_block(
        do, r"!\(healthCheckOutage\s*&&\s*snapshotPaintedParts\[\.healthCheck\]\s*!=\s*nil\)"))
    assert 'self.healthCheckIsDegraded = !failedLegs.isEmpty || (dto.degraded ?? []).contains("profile")' in write
    # HC-IOS-2: a failed profile read loses every "vs industry" median too.
    assert ('self.healthCheckPeerUnavailable = Self.peerLookupFailed(dto.degraded) '
            '|| (dto.degraded ?? []).contains("profile")') in write
    assert do.count("healthCheckIsDegraded") == 1, "the flag is written outside the write block"


def test_the_partial_flag_never_outlives_its_card():
    """Cleared with the card on a failed fetch and on a missing symbol; a snapshot paint is a
    complete card by construction (the store refuses a degraded body), so it clears both the
    partial and the peer flag a live outage left behind (HC-IOS-5)."""
    catch = _catch_arm(_fetcher("fetchHealthCheck"))
    cleared = _if_block(catch, r"snapshotPaintedParts\[\.healthCheck\]\s*==\s*nil")
    assert re.search(r"self\.healthCheckIsDegraded\s*=\s*false", cleared)
    close = _decl(_vm(), r"\bprivate\s+func\s+closeSnapshotForMissingSymbol\(")
    case = close[close.index("case .healthCheck:"): close.index("case .signalOfConfidence:")]
    assert re.search(r"\bhealthCheckIsDegraded\s*=\s*false", case)
    paint = _decl(_vm(), r"\bprivate\s+func\s+paintSnapshot\(")
    branch = _brace_body(paint, paint.index("if let p = snapshot.healthCheck"))
    kept = _if_block(branch, r"model\.totalCount\s*>\s*0")
    for flag in ("healthCheckPeerUnavailable", "healthCheckIsDegraded"):
        assert re.search(rf"\b{flag}\s*=\s*false", kept), f"a snapshot card keeps the outage's {flag}"


def test_cay_ai_is_told_a_partial_rating_is_partial():
    hc = _if_block(_financials_context(), r"let\s+hc\s*=\s*healthCheckData")
    partial = _if_block(hc, "healthCheckIsDegraded")
    assert "hc.ratingBadgeText" in partial and "(partial:" in partial and "not the full score" in partial
    assert re.match(r"\s*else\s*\{", _after_block(hc, "healthCheckIsDegraded")), \
        "the plain badge line is not the else branch of the partial one"


def test_the_health_card_draws_the_partial_note_when_told():
    card = _decl(_code(_HC_CARD), r"\bstruct\s+HealthCheckSectionCard\s*:\s*View\s*")
    assert re.search(r"(?<![\w.])var\s+isDegraded\s*:\s*Bool\s*=\s*false", card)
    body = _decl(card, r"\bvar\s+body\s*:\s*some\s+View\s*")
    assert _flat(_if_block(body, "isDegraded")).startswith("partialDataNote")
    note = _decl(card, r"\bprivate\s+var\s+partialDataNote\s*:\s*some\s+View\s*")
    assert "temporarily unavailable" in note and "rating" in note
    assert "AppColors.textSecondary" in note and ".accessibilityElement(children: .combine)" in note


def test_the_new_flags_are_wired_from_the_view_model_to_the_cards():
    content = _decl(_code(_CONTENT), r"\bstruct\s+TickerFinancialsContent\s*:\s*View\s*")
    for flag in ("healthCheckIsDegraded", "signalOfConfidenceBuybacksUnchecked"):
        assert re.search(rf"\bvar\s+{flag}\s*:\s*Bool\s*=\s*false", content), flag
    body = _content_body()
    hc = body[body.index("HealthCheckSectionCard("): body.index("} else if pendingSections.contains(.healthCheck)")]
    assert re.search(r"\bisDegraded:\s*healthCheckIsDegraded\b", hc)
    soc = body[body.index("SignalOfConfidenceSectionCard("):
               body.index("} else if pendingSections.contains(.signalOfConfidence)")]
    assert re.search(r"\bbuybacksUnchecked:\s*signalOfConfidenceBuybacksUnchecked\b", soc)
    view = _code(_SCREEN)
    financials = view[view.index("case .financials:"): view.index("case .holders:")]
    for flag in ("healthCheckIsDegraded", "signalOfConfidenceBuybacksUnchecked"):
        assert re.search(rf"\b{flag}:\s*viewModel\.{flag}\b", financials), flag


# ── HC-IOS-4: the not-meaningful row's own reason ───────────────────────────────


def _port_not_meaningful_line(type_name: str, insight: str) -> str:
    """`TickerDetailViewModel.notMeaningfulContextLine`, step for step."""
    reason = insight.strip()
    prefix = "Not meaningful:"
    if reason.startswith(prefix):
        reason = reason[len(prefix):]
    reason = reason.strip(". \t\r\n")
    if not reason:
        return f"{type_name}: not meaningful; not scored"
    return f"{type_name}: not meaningful ({reason}); not scored"


def test_the_not_meaningful_reason_is_the_rows_own():
    hc = _if_block(_financials_context(), r"let\s+hc\s*=\s*healthCheckData")
    assert _flat(_if_block(hc, r"m\.isNotMeaningful")) == "return Self.notMeaningfulContextLine(m)"
    assert "negative equity)" not in _vm(), "every N/M row is told 'negative equity' again"
    line = _flat(_decl(_vm(), r"\bprivate\s+static\s+func\s+notMeaningfulContextLine\("))
    for token in ("var reason = m.insightText.trimmingCharacters(in: .whitespacesAndNewlines)",
                  'let prefix = "Not meaningful:"',
                  "if reason.hasPrefix(prefix) { reason = String(reason.dropFirst(prefix.count)) }",
                  'CharacterSet(charactersIn: ".").union(.whitespacesAndNewlines)',
                  '"\\(m.type.rawValue): not meaningful; not scored"',
                  '"\\(m.type.rawValue): not meaningful (\\(reason)); not scored"'):
        assert token in line, token


def test_the_ported_reason_reads_the_backends_two_equity_states():
    """Cross-contract: the iOS strips the backend's own "Not meaningful: " prefix, so both
    equity states (and an outlier row with no reason) read truthfully."""
    service = (_SERVICES / "health_check_service.py").read_text(encoding="utf-8")
    assert 'insight_text=f"Not meaningful: shareholder equity is {equity_state}."' in service
    states = re.search(r'equity_state\s*=\s*"([^"]+)"\s+if\s+.+?\s+else\s+"([^"]+)"', service)
    assert states and set(states.groups()) == {"negative", "reported as zero"}
    for state in states.groups():
        assert _port_not_meaningful_line("Return on Equity", f"Not meaningful: shareholder equity is {state}.") \
            == f"Return on Equity: not meaningful (shareholder equity is {state}); not scored"
    assert _port_not_meaningful_line("Return on Equity", "Not meaningful: .") \
        == "Return on Equity: not meaningful; not scored"
    assert _port_not_meaningful_line("Return on Equity", "  ") == "Return on Equity: not meaningful; not scored"
    assert _port_not_meaningful_line("Return on Equity", "Equity below zero") \
        == "Return on Equity: not meaningful (Equity below zero); not scored"


# ── FIN-STATE-2: an unchecked buyback figure ────────────────────────────────────


def test_an_unchecked_buyback_figure_is_flagged_without_a_new_retry():
    assert re.search(
        r"@Published\s+private\(set\)\s+var\s+signalOfConfidenceBuybacksUnchecked\s*:\s*Bool\s*=\s*false", _vm())
    body = _fetcher("fetchSignalOfConfidence")
    do = _do_arm(body)
    write = _flat(_if_block(
        do, r"!\(signalOutage\s*&&\s*snapshotPaintedParts\[\.signalOfConfidence\]\s*!=\s*nil\)"))
    assert 'self.signalOfConfidenceBuybacksUnchecked = (dto.degraded ?? []).contains("buyback_check")' in write
    # The pinned no-retry rule: still the two outage returns, and "buyback_check" only labels.
    assert len(re.findall(r'return\s+FinancialsFailure\(section:\s*"Signal of Confidence"', do)) == 2
    assert do.count('"buyback_check"') == 1
    cleared = _if_block(_catch_arm(body), r"snapshotPaintedParts\[\.signalOfConfidence\]\s*==\s*nil")
    assert re.search(r"self\.signalOfConfidenceBuybacksUnchecked\s*=\s*false", cleared)
    close = _decl(_vm(), r"\bprivate\s+func\s+closeSnapshotForMissingSymbol\(")
    case = close[close.index("case .signalOfConfidence:"): close.index("case .holders:")]
    assert re.search(r"\bsignalOfConfidenceBuybacksUnchecked\s*=\s*false", case)
    paint = _decl(_vm(), r"\bprivate\s+func\s+paintSnapshot\(")
    branch = _brace_body(paint, paint.index("if let p = snapshot.signalOfConfidence"))
    assert re.search(r"\bsignalOfConfidenceBuybacksUnchecked\s*=\s*false", branch)


def test_the_server_still_names_the_unchecked_buyback_figure():
    """Cross-contract: rename the server's reason and the flag never fires again."""
    service = (_SERVICES / "signal_of_confidence_service.py").read_text(encoding="utf-8")
    assert 'degraded.append("buyback_check")' in service
    tool = (_SERVICES / "chat_financials_tool.py").read_text(encoding="utf-8")
    assert "could not be checked against the company's filing" in tool


def test_cay_ai_is_told_an_unchecked_buyback_figure_could_not_be_checked():
    ctx = _soc_context()
    assert "let buybacksUnchecked = signalOfConfidenceBuybacksUnchecked" in ctx
    dividend_only = _if_block(ctx, r"buybacksUnchecked\s*,\s*data\.summary\.yieldsKnown")
    assert "data.summary.dividendYield" in dividend_only
    for leak in ("formattedSummary", "totalYield", "buybackYield"):
        assert leak not in dividend_only, f"an unchecked build still tells Cay AI {leak}"
    assert _flat(_if_block(ctx, "buybacksUnchecked")) == "parts.append(Self.buybacksUncheckedContextLine)"
    status = _if_block(ctx, r"!buybacksUnchecked\s*\|\|\s*data\.summary\.buybackStatus\.isDiluting")
    assert '"Buyback Status:' in status
    unknown = _brace_body(ctx, ctx.index("guard data.summary.yieldsKnown else"))
    assert '"Buyback Status:' not in ctx.replace(unknown, "").replace(status, ""), \
        "a status graded from an unchecked buyback figure is told unconditionally"
    line = re.search(r'static\s+let\s+buybacksUncheckedContextLine\s*=\s*"([^"]+)"', _vm())
    assert line, "the unchecked line is not a static constant"
    assert "could not be checked against the company's filing" in line.group(1)
    assert "never treat buybacks as zero" in line.group(1)


def test_the_capital_return_card_withholds_the_unchecked_figure():
    card = _decl(_code(_SOC_CARD), r"\bstruct\s+SignalOfConfidenceSectionCard\s*:\s*View\s*")
    assert re.search(r"(?<![\w.])var\s+buybacksUnchecked\s*:\s*Bool\s*=\s*false", card)
    body = _decl(card, r"\bvar\s+body\s*:\s*some\s+View\s*")
    assert _flat(_if_block(body, "buybacksUnchecked")) == "buybacksUncheckedNote"
    for call in ("DividendInfoCard(", "BuybackOnlyInfoCard("):
        at = body.index(call)
        args = body[at: body.index(".padding", at)]
        # The reviewer's fix (2026-12-21): only the BUYBACK figures read the flag; the dividend
        # rows keep the plain yield flag (they were dashed for a dividend payer before).
        assert re.search(r"yieldsKnown:\s*signalData\.summary\.yieldsKnown\s*,", args), call
        assert "!buybacksUnchecked" not in args.replace("buybacksChecked: !buybacksUnchecked", ""), call
        assert re.search(r"buybacksChecked:\s*!buybacksUnchecked\b", args), call
    chart = body[body.index("SignalOfConfidenceChartView("):]
    chart = chart[: chart.index(".padding")]
    assert re.search(r"buybacksUnchecked:\s*buybacksUnchecked\b", chart), "the chart draws the unchecked bars"
    note = _decl(card, r"\bprivate\s+var\s+buybacksUncheckedNote\s*:\s*some\s+View\s*")
    assert "couldn't be checked against the company's filing" in note
    assert "AppColors.textSecondary" in note and ".accessibilityElement(children: .combine)" in note


# ── SOC-IOS-6: the share-count window ───────────────────────────────────────────


def test_the_share_count_window_is_the_servers_then_reported_counts_only():
    ctx = _soc_context()
    assert re.search(r"let\s+window\s*=\s*Self\.shareCountChangeWindow\(data\)", ctx)
    assert "measured from \\(window.from) to \\(window.to)" in ctx
    assert "first.period" not in ctx, "the old derivation counts the newest EPS estimate"
    win = _decl(_vm(), r"\bprivate\s+static\s+func\s+shareCountChangeWindow\(")
    fallback = win.index("data.dataPoints.filter")
    served = re.search(r"if\s+!from\.isEmpty\s*,\s*!to\.isEmpty\s*\{\s*return\s*\(from,\s*to\)\s*\}", win)
    assert served and served.start() < fallback, "the server's window is not preferred"
    head = _flat(win[:served.start()])
    for side in ("From", "To"):
        assert f"data.summary.shareCountChange{side}?.trimmingCharacters(in: .whitespacesAndNewlines)" in head
    assert re.search(r"\(\$0\.sharesOutstanding \?\? 0\) > 0 && !\$0\.sharesEstimated", win[fallback:])


# ── FIN-STATE-4: no Try Again that does nothing ──────────────────────────────────


def test_a_new_load_clears_the_last_runs_refresh_failures():
    load = _decl(_vm(), r"\bfunc\s+loadTickerData\(\)")
    bump = load.index("financialsGeneration &+= 1")
    clear = load.index("liveFailedParts.subtract(TickerDetailSnapshotPart.financialSections)")
    assert bump < clear < load.index("loadTask = Task"), "a reload keeps 'Couldn't refresh' over a dead Try Again"


def test_the_earnings_retry_is_hidden_while_a_run_is_in_flight():
    body = _content_body()
    at = body.index("EarningsSectionCard(")
    call = body[at: body.index("} else if pendingSections.contains(.earnings)", at)]
    assert re.search(r"onRetry:\s*\(isLoaded\s*&&\s*!isRetrying\)\s*\?\s*onRetry\s*:\s*nil", call)
    assert not re.search(r"onRetry:\s*onRetry\b", call), "the card's Try Again is live mid-run"


# ── EARN-IOS-2: the Next Earnings day for Cay AI ─────────────────────────────────


def test_the_next_earnings_day_is_gregorian_for_cay_ai():
    ctx = _financials_context()
    earnings = _if_block(ctx, r"let\s+ed\s*=\s*earningsData")
    nxt = _if_block(earnings, r"let\s+next\s*=\s*ed\.nextEarningsDate")
    assert "Self.nextEarningsContextDay(next.date)" in nxt
    assert "dateStyle" not in ctx and "DateFormatter()" not in ctx
    day = _decl(_vm(), r"\bprivate\s+static\s+func\s+nextEarningsContextDay\(")
    for token in ('f.locale = Locale(identifier: "en_US_POSIX")', "f.calendar = Calendar(identifier: .gregorian)",
                  'f.dateFormat = "MMM d, yyyy"'):
        assert token in day, token
