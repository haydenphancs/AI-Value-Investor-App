"""Backend ↔ iOS contract and source guards for the Updates news-tone chart and its
"Ask Cay AI" entries (2026-09-27).

Two kinds of test:
  * wire parity — the JSON keys the backend sends equal the CodingKeys the Swift DTOs
    declare (parsed from the source, brace-bound, comments stripped), and the toggle's
    windows equal the backend's TREND_DAYS;
  * source guards — the invariants a green build cannot see: every Updates chat entry OPENS
    a grounded chat (no credit) instead of seeding one (1 credit), the chart stays a plain
    child of the feed's single LazyVStack, and the chat is torn down on an identity change.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.schemas.updates import SentimentTrendDayResponse, SentimentTrendResponse
from app.services.news_sentiment_trend_service import RETENTION_DAYS, TREND_DAYS

IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
MODELS = IOS / "Models" / "UpdatesModels.swift"
VIEW = IOS / "Views" / "Screens" / "UpdatesView.swift"
VM = IOS / "ViewModels" / "UpdatesViewModel.swift"
CARD = IOS / "Views" / "Organisms" / "InsightsSummaryCard.swift"
DETAIL = IOS / "Views" / "Screens" / "InsightsDetailView.swift"
CHART = IOS / "Views" / "Molecules" / "NewsSentimentTrendChart.swift"
CHAT_VM = IOS / "ViewModels" / "ChatViewModel.swift"
CHAT_SCREEN = IOS / "Views" / "Screens" / "AIChatScreen.swift"
CONV_MODELS = IOS / "Models" / "ChatConversationModels.swift"


def _read(path: Path) -> str:
    if not path.exists():
        pytest.fail(f"expected file is missing: {path}")
    return path.read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    out = []
    for line in src.splitlines():
        if line.strip().startswith("//") or line.strip().startswith("///"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _decl_block(src: str, header: str) -> str:
    """The brace-balanced body of a declaration, comments stripped."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    open_brace = src.index("{", start)
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return _strip_comments(src[open_brace:i + 1])
    pytest.fail(f"unbalanced braces after {header!r}")


def _coding_keys(struct_header: str) -> set[str]:
    """The wire keys a Swift DTO decodes: `case a, b` → a, b; `case x = "y"` → y."""
    block = _decl_block(_read(MODELS), struct_header)
    keys_block = _decl_block(block, "enum CodingKeys")
    keys: set[str] = set()
    for line in keys_block.splitlines():
        line = line.strip()
        if not line.startswith("case "):
            continue
        for part in line[len("case "):].split(","):
            part = part.strip()
            if not part:
                continue
            if "=" in part:
                keys.add(part.split("=", 1)[1].strip().strip('"'))
            else:
                keys.add(part)
    assert keys, f"{struct_header}: no CodingKeys parsed — this scan would pass vacuously"
    return keys


# ── wire parity ─────────────────────────────────────────────────────────────


def test_trend_envelope_keys_match_the_swift_dto():
    payload = SentimentTrendResponse(scope="ORCL", days=30).model_dump()
    assert set(payload) == _coding_keys("struct SentimentTrendResponse")


def test_trend_day_keys_match_the_swift_dto():
    payload = SentimentTrendDayResponse(date="2026-09-27").model_dump()
    assert set(payload) == _coding_keys("struct SentimentTrendDayDTO")


def test_the_toggle_windows_equal_the_backend_windows():
    block = _decl_block(_read(MODELS), "enum SentimentTrendWindow")
    days_block = _decl_block(block, "var days: Int")
    swift_days = sorted(int(n) for n in re.findall(r"return (\d+)", days_block))
    assert swift_days == sorted(TREND_DAYS)
    labels = re.findall(r'case \w+ = "(\d+)D"', block)
    assert sorted(int(n) for n in labels) == sorted(TREND_DAYS)


def test_a_worst_case_trend_serializes_without_nan():
    body = SentimentTrendResponse(
        scope="__MARKET__", days=90, tracking_since=None,
        series=[SentimentTrendDayResponse(date="2026-09-27", is_partial=True)],
    ).model_dump()
    json.dumps(body, allow_nan=False)


# ── every Updates entry OPENS a chat; none spends a credit on the tap ────────


def test_the_updates_chat_is_opened_grounded_never_seeded():
    fn = _decl_block(_read(VIEW), "private func openUpdatesChat(")
    assert "prepareGroundedConversation(" in fn
    assert "contextType: .updatesScope" in fn
    assert "referenceId: tab.chatReferenceId" in fn
    assert "startNewConversation" not in fn


@pytest.mark.parametrize("path", [VIEW, CARD, DETAIL, CHART], ids=lambda p: p.name)
def test_no_updates_surface_seeds_a_paid_turn(path):
    assert "startNewConversation" not in _strip_comments(_read(path)), (
        f"{path.name} seeds a chat turn — tapping would spend a credit the user never typed"
    )


def test_both_entries_route_through_the_one_opener():
    body = _decl_block(_read(VIEW), "var body: some View")
    assert "openUpdatesChat(focus: .card)" in body, "the Insights card's pill"
    assert "onAskCay: { pendingChatFocus = .card }" in body, "the detail sheet's button"
    assert ".sheet(item: $insightSources, onDismiss: presentPendingChat)" in body
    pending = _decl_block(_read(VIEW), "private func presentPendingChat(")
    assert "openUpdatesChat(focus: focus)" in pending
    assert "pendingChatFocus = nil" in pending
    # Owner, TestFlight 1.0 (11): the news-tone chart has no Ask button of its own any more —
    # a tone question is asked from the Insights card, whose chat is grounded on every window.
    assert "openUpdatesChat(focus: .trend)" not in body
    assert "case trend" not in _decl_block(_read(IOS / "Models" / "ChatModels.swift"),
                                           "enum UpdatesChatFocus")


def test_a_presentation_reset_cannot_reopen_the_chat():
    body = _decl_block(_read(VIEW), "var body: some View")
    reset = _decl_block(body, ".onPresentationReset")
    assert "showUpdatesChat = false" in reset
    assert reset.index("pendingChatFocus = nil") < reset.index("insightSources = nil"), (
        "clearing the sheet fires its onDismiss; a pending chat must already be gone"
    )


def test_the_detail_button_records_then_dismisses():
    body = _decl_block(_read(DETAIL), "var body: some View")
    ask = _decl_block(body, "AskCayAIPill(")
    assert ask.index("onAskCay()") < ask.index("dismiss()")


def test_the_card_pill_is_its_own_button_not_the_card_tap():
    body = _decl_block(_read(CARD), "var body: some View")
    assert "AskCayAIPill(" in body and "action: onAskCay" in body
    assert "onTapGesture { if hasSources { onOpenSources?() } }" in body


def test_the_chat_is_reset_on_an_identity_change():
    body = _decl_block(_read(VIEW), "var body: some View")
    reload = _decl_block(body, ".reloadOnIdentityChange")
    assert "updatesChat.resetForIdentityChange()" in reload


def test_host_chips_win_in_the_chat_screen_and_die_with_the_conversation():
    suggestions = _decl_block(_read(CHAT_SCREEN), "private var suggestions: [SuggestionChip]")
    assert suggestions.index("viewModel.starterChips") < suggestions.index("startersStore.globalStarters")
    vm = _read(CHAT_VM)
    reset = _decl_block(vm, "func resetConversation()")
    assert "starterChips = []" in reset
    seed = _decl_block(vm, "func startNewConversation(")
    assert "starterChips = []" in seed


# ── the chart stays a plain child of the ONE LazyVStack ─────────────────────


def test_the_chart_is_a_direct_child_of_the_feed_stack():
    body = _decl_block(_read(VIEW), "var body: some View")
    stack = _decl_block(body, "LazyVStack(spacing: 0, pinnedViews: [.sectionHeaders])")
    assert "NewsSentimentTrendChart(" in stack, "the chart left the feed's LazyVStack"
    chart_at = stack.index("NewsSentimentTrendChart(")
    assert chart_at < stack.index("newsSections()"), "the chart must sit above the timeline"
    assert "Section" not in stack[:chart_at].split("InsightsSummaryCard(")[-1], (
        "the chart must not be wrapped in a Section"
    )
    sections = _decl_block(_read(VIEW), "private func newsSections()")
    assert "NewsSentimentTrendChart" not in sections


def test_the_chart_gate_lives_outside_body():
    # `test_ios_account_gate_state` reads the feed gate's branch order from the FIRST mention
    # of each flag in `body`; a chart condition there would silently take that place.
    gate = _decl_block(_read(VIEW), "private var visibleTrend: SentimentTrend?")
    for flag in ("viewModel.isReconnecting", "viewModel.requiresSignIn",
                 "trend.scope == viewModel.selectedTab?.scope", "trend.hasEnoughHistory()"):
        assert flag in gate
    assert "if let trend = visibleTrend" in _decl_block(_read(VIEW), "var body: some View")


# ── the view model: never another scope's or another account's chart ─────────


def test_identity_change_clears_the_trend_before_the_active_tab_gate():
    fn = _decl_block(_read(VM), "func handleIdentityChange(")
    gate = fn.index("guard isActiveTab")
    for token in ("trendCache.removeAll()", "trendSource = nil", "sentimentTrend = nil",
                  "trendTask?.cancel()"):
        assert fn.index(token) < gate, f"{token} must run even for a hidden tab"


def test_a_late_trend_response_for_another_scope_is_dropped_but_never_for_a_window():
    """The answer is the 90-day series every window is cut from: checking the WINDOW too threw
    away a load a toggle tap overlapped and re-fetched it (TestFlight 1.0 (11))."""
    fn = _decl_block(_read(VM), "private func loadTrend(")
    assert fn.count("guard !Task.isCancelled, selectedTab?.scope == scope else { return }") == 2, (
        "both the success and the failure path must check they still own the chart"
    )
    assert "trendWindow == window" not in fn


def test_the_trend_load_never_blocks_the_feed():
    fn = _decl_block(_read(VM), "private func loadFeed(")
    assert "startTrendLoad(scope: scope, force: force)" in fn
    start = _decl_block(_read(VM), "private func startTrendLoad(")
    assert "trendTask = Task" in start
    # Another scope's chart is cleared before the request goes out; the SAME scope's is
    # redrawn from the answer it already holds.
    same = start[start.index("if let source = trendSource, source.scope == scope {"):]
    assert same.index("show(source)") < same.index("} else {") < same.index("sentimentTrend = nil")
    assert same.index("trendSource = nil") < same.index("trendTask = Task")



# ── review 2026-09-27 ────────────────────────────────────────────────────────


def test_an_empty_window_keeps_the_chart_and_its_toggle():
    """Gated on the SCOPE's tracking start, never on the window having bars — otherwise
    choosing an empty 7D removed the card together with the only toggle back to 30D."""
    fn = _decl_block(_read(MODELS), "func hasEnoughHistory(")
    assert "!days.isEmpty" not in fn
    assert "trackedDays(today: today, calendar: calendar) >= Self.minimumTrackedDays" in fn
    tracked = _decl_block(_read(MODELS), "func trackedDays(")
    assert "trackingSince ?? days.first?.date" in tracked
    assert "!days.isEmpty" not in tracked
    assert "SentimentTrendDayParser.etToday()" in _read(MODELS).split("func hasEnoughHistory(")[1][:200]


def test_a_failed_window_switch_keeps_the_scope_chart_and_snaps_the_toggle_back():
    fn = _decl_block(_read(VM), "private func loadTrend(")
    catch = fn[fn.index("} catch {"):]
    assert "if let shown = sentimentTrend, shown.scope == scope" in catch
    assert "trendWindow = shown.window" in catch
    assert catch.index("trendWindow = shown.window") < catch.index("sentimentTrend = nil")


def test_the_chart_axis_ends_on_the_et_day():
    """The ET day the window was CUT on (`trend.asOf`, stamped by `trimmed` from etToday()),
    never a live etToday() (review 2026-10-10: after ET midnight that drew an 8th / 31st / 91st
    slot with an empty "today") and never the device's own date."""
    chart = _read(CHART)
    domain = _decl_block(chart, "private var xDomain: ClosedRange<Date>")
    assert "let today = trend.asOf" in domain
    assert "etToday(" not in domain
    assert "Calendar.current.startOfDay(for: Date())" not in domain
    assert "max(today, lastDay)" in domain
    axis = _decl_block(chart, "private var axisDatesUnsorted: [Date]")
    assert "let today = trend.asOf" in axis and "etToday(" not in axis
    trimmed = _decl_block(_read(MODELS), "func trimmed(")
    assert "asOfDayKey: SentimentTrendDayParser.dayKey(for: today, in: calendar.timeZone)" in trimmed
    parser = _decl_block(_read(MODELS), "enum SentimentTrendDayParser")
    assert 'TimeZone(identifier: "America/New_York")' in parser


def test_a_fund_is_declared_to_the_chat():
    tab = _decl_block(_read(MODELS), "struct NewsFilterTab")
    ref = _decl_block(tab, "var chatReferenceId: String")
    assert '"etf" ? "\\(scope)|ETF" : scope' in ref
    assert "case assetType = \"asset_type\"" in _decl_block(_read(MODELS), "struct UpdatesTabDTO")
    # The "|ETF" is a hint for the server, never part of the name on the chip or in the history.
    chip = _decl_block(_read(CHAT_SCREEN), "private var groundingReferenceLabel: String?")
    assert "subjectLabel(referenceId: viewModel.currentReferenceId)" in chip
    label = _decl_block(_read(CONV_MODELS), "func subjectLabel(referenceId: String?)")
    head, arms = label.split("switch self {")
    assert 'let symbol = ref.split(separator: "|", omittingEmptySubsequences: false)' in head
    assert "return Self.symbolSubject(symbol)" in arms.split("case .updatesScope:")[1].split("case .")[0]



# ── 2026-09-27: adaptive window, clipped label, building state ────────────────


def test_a_short_history_opens_on_7d_and_every_window_is_cut_from_the_90d_answer():
    vm = _read(VM)
    start = _decl_block(vm, "private func startTrendLoad(")
    assert "if !userPickedWindow && isNewScope { trendWindow = .month }" in start
    show = _decl_block(vm, "private func show(")
    assert "source.trackedDays() < SentimentTrend.shortHistoryDays ? .week : .month" in show
    assert "sentimentTrend = source.trimmed(to: trendWindow)" in show
    assert "trendSource = source" in show
    assert "show(source)" in _decl_block(vm, "private func present(")
    # Only the user's tap marks the window as chosen.
    assert vm.count("userPickedWindow = true") == 1
    assert "userPickedWindow = true" in _decl_block(vm, "func setTrendWindow(")


def _flat(text: str) -> str:
    return " ".join(_strip_comments(text).split())


def test_the_7d_and_30d_dates_are_drawn_by_the_app_centred_under_their_bars():
    """2026-12-31, iOS 27.2: Charts started every label AT its tick whatever its `anchor` said, so
    "Dec 2" stood under December 4 and today's date was gone. The app draws these dates itself now,
    centred on the tick of the chart's own scale; Charts' label is invisible there and only keeps
    the row's height. 90D's month names start at the first of the month, Charts' own place."""
    chart = _read(CHART)
    axis = _flat(_decl_block(chart, "private var xAxis: some AxisContent"))
    assert axis == (
        "{ AxisMarks(values: axisDates) { _ in AxisValueLabel(format: axisFormat) "
        ".font(AppTypography.caption) "
        ".foregroundStyle(trend.window == .quarter ? AppColors.textMuted : Color.clear) } }"), axis
    assert "anchor" not in axis and "centered" not in axis, "a place Charts ignores or gets wrong"
    row = _flat(_decl_block(chart, "private func dateRow("))
    assert "let dates: [Date] = axisDates" in row
    assert ("return ForEach(dates, id: \\.self) { date in if let x = proxy.position(forX: date) { "
            "Text(date, format: axisFormat)") in row, "not the place the chart gives this very date"
    # `.position` puts the CENTRE of the framed text there.
    assert ".frame(width: slot) .position(x: plot.minX + x, y: (plot.maxY + height) / 2) }" in row
    # Every label is drawn: too wide, it shrinks. Charts dropped one on a collision.
    assert ".lineLimit(1) .minimumScaleFactor(0.7)" in row
    view = _flat(_decl_block(chart, "private var chart: some View"))
    overlay = view[view.index(".chartOverlay { proxy in"):]
    assert ("if trend.window != .quarter, let plot = proxy.plotFrame { dateRow(proxy: proxy, plot: geo[plot], "
            "height: geo.size.height) }") in overlay, overlay[:600]
    assert overlay.index("dateRow(") < overlay.index("Rectangle()"), "the dates would take the bars' taps"


def test_the_last_30d_label_is_centred_under_todays_bar():
    """Review 2026-10-10: today's 30D tick sat at MIDNIGHT, so "Oct 10" ended at the left edge of
    today's bar (read as Oct 7-9). Every 30D tick sits at its day's noon, the middle of its bar, and
    30D gets end padding so the rest of today's label clears the y-axis column."""
    chart = _read(CHART)
    assert ".topTrailing" not in _strip_comments(chart)
    dates = _decl_block(chart, "private var axisDates: [Date]")
    assert "axisDatesUnsorted.sorted()" in dates, "oldest first: the width of a label is read from the first two"
    unsorted = _decl_block(chart, "private var axisDatesUnsorted: [Date]")
    month = unsorted[unsorted.index("case .month:"):unsorted.index("case .quarter:")]
    assert "bySettingHour: 12, minute: 0, second: 0" in month, "30D ticks at each tick day's noon"
    assert "$0 >= lower && $0 <= latest" in unsorted, "90D drops a month tick near the axis end"
    view = _decl_block(chart, "private var chart: some View")
    assert ".plotDimension(startPadding: 0, endPadding: xEndPadding)" in view


def test_building_history_shows_a_placeholder_never_invented_bars():
    chart = _read(CHART)
    gate = _decl_block(chart, "private var showsBuildingPlaceholder: Bool")
    assert "trend.days.isEmpty && trend.isBuildingHistory" in gate
    body = _decl_block(chart, "var body: some View")
    assert "if showsBuildingPlaceholder {" in body and "buildingPlaceholder" in body
    visible = _decl_block(_read(VIEW), "private var visibleTrend: SentimentTrend?")
    assert "trend.hasEnoughHistory() || trend.isBuildingHistory" in visible


def test_the_building_poll_is_bounded_and_cancelled():
    vm = _read(VM)
    poll = _decl_block(vm, "private func scheduleTrendPollIfBuilding(")
    assert "sentimentTrend?.isBuildingHistory == true" in poll
    assert "trendPollAttempt < trendPollDelays.count" in poll
    assert "self.selectedTab?.scope == scope" in poll
    load = _decl_block(vm, "private func loadTrend(")
    assert "if !trend.isBuildingHistory { trendCache[scope] = (Date(), trend) }" in load
    identity = _decl_block(vm, "func handleIdentityChange(")
    gate = identity.index("guard isActiveTab")
    # 2026-10-01: the window pick is a saved DEVICE preference now, so an identity change
    # re-adopts it (or auto mode when none is saved) instead of forcing auto mode;
    # `test_ios_sticky_list_preferences.py` pins what the restore does.
    for token in ("trendPollTask?.cancel()", "restoreTrendWindowPreference()"):
        assert identity.index(token) < gate
    assert "trendPollTask?.cancel()" in _decl_block(vm, "    deinit {")
    start = _decl_block(vm, "private func startTrendLoad(")
    assert "trendPollTask?.cancel()" in start


def test_history_status_is_decoded_tolerantly():
    dto = _decl_block(_read(MODELS), "struct SentimentTrendResponse")
    assert "let historyStatus: String?" in dto
    ext = _read(MODELS).split("extension SentimentTrend {")[1]
    assert "SentimentHistoryStatus(rawValue: $0.lowercased())" in ext


# ── review fixes (2026-09-27 deep-check) ─────────────────────────────────────────


def test_a_failed_building_recheck_schedules_the_next_one():
    """Only `present()` scheduled a re-check, and only after a success: one 503 during a
    building poll left the spinner up with nothing scheduled."""
    load = _decl_block(_read(VM), "private func loadTrend(")
    catch = load[load.index("} catch {"):]
    kept = catch[catch.index("if let shown = sentimentTrend, shown.scope == scope {"):]
    kept = kept[:kept.index("} else {")]
    assert "if shown.isBuildingHistory { scheduleTrendPollIfBuilding(scope: scope) }" in kept


def test_exhausted_rechecks_stop_the_spinner_and_its_promise():
    vm = _read(VM)
    poll = _decl_block(vm, "private func scheduleTrendPollIfBuilding(")
    exhausted = poll[poll.index("guard trendPollAttempt < trendPollDelays.count else {"):]
    assert "trendPollExhausted = true" in exhausted[:exhausted.index("}")]
    start = _decl_block(vm, "private func startTrendLoad(")
    head = start[:start.index("let isNewScope")]
    # A tab return / pull restarts the re-checks but must NOT clear a stalled scope's copy.
    assert "trendPollExhausted = stalledScopes.contains(scope)" in head
    assert "trendPollExhausted = false" not in head
    identity = _decl_block(vm, "func handleIdentityChange(")
    assert "trendPollExhausted = false" in identity and "stalledScopes.removeAll()" in identity
    ready = poll[:poll.index("guard trendPollAttempt < trendPollDelays.count else {")]
    assert "stalledScopes.remove(scope)" in ready, "a ready answer clears the stalled copy"
    assert "stalledScopes.insert(scope)" in exhausted[:exhausted.index("}")]
    chart = _read(CHART)
    placeholder = _decl_block(chart, "private var buildingPlaceholder: some View")
    assert "if buildingStalled {" in placeholder
    stalled = placeholder[placeholder.index("if buildingStalled {"):placeholder.index("} else {")]
    assert "ProgressView" not in stalled, "a stalled build does not spin"
    view = _read(VIEW)
    assert "buildingStalled: viewModel.trendPollExhausted" in _strip_comments(view)


def test_rechecks_pause_while_the_tab_is_hidden():
    vm = _read(VM)
    active = _decl_block(vm, "func setTabActive(")
    hidden = active[active.index("if !active {"):active.index("} else if")]
    assert "trendPollTask?.cancel()" in hidden
    assert "startTrendLoad(scope: trend.scope, force: true)" in active
    poll = _decl_block(vm, "private func scheduleTrendPollIfBuilding(")
    assert poll.index("guard isTabActive else { return }") < poll.index("trendPollTask = Task")
    task = _strip_comments(_read(VIEW))
    block = task[task.index(".task(id: isActiveTab) {"):]
    assert block.index("viewModel.setTabActive(isActiveTab)") < block.index("guard isActiveTab else { return }"), \
        "before the guard, so going hidden is reported too"


def test_todays_7d_label_is_centred_on_its_bar_not_between_ticks():
    """Review 2026-10-08: on 7D the newest bar (today) had no weekday under it. Each label was
    `centered: true`, which places it BETWEEN its tick and the next one, and today's tick has
    no next one, so Charts dropped it. Now each 7D tick sits at the day's noon (the middle of
    its `unit: .day` bar) and `dateRow` centres the label on it: no label depends on a neighbour."""
    chart = _read(CHART)
    unsorted = _decl_block(chart, "private var axisDatesUnsorted: [Date]")
    week = unsorted[unsorted.index("case .week:"):unsorted.index("case .month:")]
    assert "bySettingHour: 12, minute: 0, second: 0" in week, "7D ticks at each day's noon"
    assert "(0..<7)" in week and "value: -$0, to: today" in week, "still today and the six days before"


def test_the_chat_is_told_the_window_the_chart_is_drawing():
    """'Ask about this' on 90D was grounded on a fixed 30 days and quoted numbers the card
    did not show. The window rides in `context` (a control token), never `referenceId`."""
    from app.services.chat_context_resolver import updates_trend_window

    opener = _decl_block(_read(VIEW), "private func openUpdatesChat(")
    assert 'context: visibleTrend.map { "window=\\($0.window.days)" }' in opener
    assert "referenceId: tab.chatReferenceId" in opener
    for days in TREND_DAYS:
        assert updates_trend_window(f"window={days}") == days


def test_the_ask_cay_pill_has_an_in_card_tap_target():
    """~29 pt before: on the Insights card a near miss hit the card's own Sources tap. The
    frame must come AFTER the outline (else the capsule stretches) and BEFORE the final
    `.contentShape` (else the hit region stays the small frame)."""
    pill = _read(IOS / "Views" / "Atoms" / "AskCayAIPill.swift")
    assert "static let minHitHeight: CGFloat = 18 + 2 * AppSpacing.sm" in pill
    body = _decl_block(pill, "var body: some View")
    overlay = body.index(".overlay(")
    frame = body.index(".frame(minHeight: Self.minHitHeight)")
    shape = body.index(".contentShape(Rectangle())")
    assert overlay < frame < shape


# ── TestFlight 1.0 (11), 2026-10-05: the window toggle lagged on its first use ────────────
# Each window was its own request: the first tap on 7D / 30D / 90D showed a spinner over the
# previous window's bars and numbers until that window's answer arrived. Now ONE 90-day
# answer per scope serves every window (the backend's 7D / 30D answers are exact cuts of it —
# test_news_sentiment_trend::test_every_window_is_an_exact_cut_of_the_90_day_answer).


def _call_args(src: str, header: str) -> str:
    """The parenthesis-balanced argument list of the first `header(` call, comments stripped."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    open_paren = start + len(header) - 1
    assert src[open_paren] == "(", f"{header!r} must end at its opening parenthesis"
    depth = 0
    for i in range(open_paren, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                return _strip_comments(src[open_paren:i + 1])
    pytest.fail(f"unbalanced parentheses after {header!r}")


def test_one_request_serves_every_window():
    vm = _strip_comments(_read(VM))
    assert vm.count(".getSentimentTrend(") == 1, "the trend is fetched in exactly one place"
    load = _decl_block(_read(VM), "private func loadTrend(")
    assert "let fetchWindow = SentimentTrendWindow.widest" in load
    assert ".getSentimentTrend(scope: scope, days: fetchWindow.days)" in load
    assert "SentimentTrend(dto: response, window: fetchWindow)" in load
    # The cache holds ONE answer per scope, not one per window.
    assert "trendCache[scope]" in _decl_block(_read(VM), "private func startTrendLoad(")
    widest = _read(MODELS)
    assert ("static let widest: SentimentTrendWindow = allCases.max { $0.days < $1.days } ?? .quarter"
            in _decl_block(widest, "enum SentimentTrendWindow"))


def test_a_window_switch_redraws_from_the_held_answer_before_any_request():
    vm = _read(VM)
    tap = _decl_block(vm, "func setTrendWindow(")
    assert "startTrendLoad(scope: scope, force: false)" in tap
    start = _decl_block(vm, "private func startTrendLoad(")
    # A fresh answer redraws and returns; a stale one still redraws FIRST, then refreshes.
    hit = start.index("if !force, let hit = trendCache[scope]")
    assert hit < start.index("present(hit.trend)") < start.index("return") < start.index("trendTask = Task")
    assert start.index("show(source)") < start.index("trendTask = Task")
    for name in ("private func show(", "private func present("):
        block = _decl_block(vm, name)
        assert "apiClient" not in block and "Task" not in block, f"{name} must never wait on a request"


def test_trimming_uses_the_backend_window_rule():
    """`trimmed` must cut exactly what the endpoint would have served for that window:
    today and the N − 1 ET days before it, from the ET day the backend counts in."""
    fn = _decl_block(_read(MODELS), "func trimmed(")
    # Every window is cut, 90D included (`window_slice`: start <= day <= today).
    assert "guard target.days <= window.days else { return self }" in fn
    assert "value: -(target.days - 1)" in fn
    assert "to: calendar.startOfDay(for: today)" in fn
    assert "days.filter { calendar.startOfDay(for: $0.date) >= start }" in fn
    assert ".filter { calendar.startOfDay(for: $0.date) <= end }" in fn
    assert "trackingSinceKey: trackingSinceKey, historyStatus: historyStatus" in fn
    header = _read(MODELS).split("func trimmed(")[1][:300]
    assert "today: Date = SentimentTrendDayParser.etToday()" in header


# ── TestFlight 1.0 (11), 2026-10-05: the card's footer and its "Ask about this" are gone ───


def test_the_tone_card_has_no_ask_button_and_no_scored_by_footer():
    chart = _strip_comments(_read(CHART))
    assert "AskCayAIPill" not in chart and "onAskCay" not in chart
    # Who scored the headlines is still said — to VoiceOver, on the chart — but never as
    # visible card text any more.
    a11y = re.findall(r'\.accessibilityLabel\(([^\n]*)\)', chart)
    assert any("Cay AI scored" in label for label in a11y), "the chart's VoiceOver label names the scorer"
    visible = re.sub(r'\.accessibilityLabel\([^\n]*\)', "", chart)
    assert "Cay AI scored" not in visible
    assert "footer" not in _decl_block(_read(CHART), "var body: some View")
    call = _call_args(_decl_block(_read(VIEW), "var body: some View"), "NewsSentimentTrendChart(")
    assert "onAskCay" not in call and "trend: trend" in call


def test_the_since_date_sits_right_aligned_on_the_legend_row():
    chart = _read(CHART)
    legend = _decl_block(chart, "private var legend: some View")
    assert "ViewThatFits(in: .horizontal)" in legend
    row = legend[legend.index("HStack(spacing: AppSpacing.md)"):legend.index("VStack(")]
    # Legend first, then a Spacer pushing the label to the right edge of the SAME row.
    assert row.index("legendItems") < row.index("Spacer(minLength: AppSpacing.sm)") \
        < row.index("coverageLabel(coverage)")
    # The fallback (the row does not fit) keeps it on the right, on its own line.
    fallback = legend[legend.index("VStack("):]
    assert ".frame(maxWidth: .infinity, alignment: .trailing)" in fallback
    # Data-driven: the scope's first scored day from the backend, never a literal date and
    # never a date guessed from the window's bars.
    text = _decl_block(chart, "private var coverageText: String?")
    assert 'return "since \\(Self.shortDate(since))"' in text
    assert "guard let since = trend.trackingSince else { return nil }" in text
    assert "days.first" not in text
    assert not re.search(r'"since (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)',
                         _strip_comments(chart))


def test_the_coverage_label_shows_only_when_the_chart_is_incomplete():
    """Owner, 2026-10-08: "120+ days" beside the 7D/30D/90D picker read like the chart's period.
    The label now appears only when the selected window cannot be filled — while the history is
    being built, or when the feed has FEWER scored days than the window ("since Sep 26"). A fully
    covered window shows nothing, and the "N+ days" wording is gone."""
    chart = _read(CHART)
    code = _strip_comments(_decl_block(chart, "private var coverageText: String?"))
    gate = "guard trend.trackedDays() < trend.window.days else { return nil }"
    assert gate in code
    assert code.index(gate) < code.index('return "since \\(Self.shortDate(since))"'), "gate before the date"
    assert 'return "filling in 90 days…"' in code, "the building state still explains itself"
    assert "+ days" not in _strip_comments(chart)
    assert "historyReachesRetentionEdge" not in _strip_comments(chart)
    # Why a shown "since" date is always the real first day: every window is shorter than the
    # backend's retention, so a history younger than a window is younger than the edge too.
    models = _read(MODELS)
    kept = re.findall(r"static let retentionDays = (\d+)",
                      _decl_block(models, "struct SentimentTrend: Equatable"))
    assert kept == [str(RETENTION_DAYS)], f"the app's retention ({kept}) must equal the backend's"
    windows = [int(d) for d in re.findall(r"case \.\w+: return (\d+)", _decl_block(models, "var days: Int {"))]
    assert windows and max(windows) < RETENTION_DAYS, windows
