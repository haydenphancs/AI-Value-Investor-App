"""Updates timeline — paging, the paging footer and window enrichment (deep check 2026-12-21).

The JOBY report ("few news, can't load more") plus an adversarial review of the Updates
timeline found these, each pinned below by a guard and broken once by a mutation:

  * a SENTIMENT filter starved enrichment: an un-scored row is hidden by the facet, and the
    window was picked from the VISIBLE list — so nothing hidden was ever scored, and the rows that
    would have matched stayed hidden. The window now comes from the whole feed around the visible
    row's place (by id), keeps the SOURCE filter, and sends a hidden row once per load;
  * a page that added no visible row (a filter hid it, or it only repeated rows) left no new row
    whose `onAppear` could ask for the next one, so paging stopped for good with `hasMorePages`
    still true. One trigger now chains up to `maxChainedPages` pages while a page adds fewer than
    `prefetchThreshold` visible rows, and pauses after `maxFruitlessAutoPages` fruitless pages;
  * a failed page was only `print()`ed — no spinner, no Retry, no end line. The paging state is
    published and drawn by ONE fixed-height footer row (spinner / Retry / end), which also asks for
    the next page from its own `onAppear` (its identity changes after each run), and never offers
    Retry for a refusal while the session restores;
  * the next page waited behind the paid window enrichment (awaited first, up to its 30 s
    timeout). Both now start detached, paging first;
  * a failed pull-to-refresh kept its rows but turned paging off, and the aged merge restarted it
    at offset 50 under 150 rows. The paging is captured with the kept rows and given back on every
    exit that keeps them (never on a refusal, which drops them); the merge's fallback never goes
    below the rows on screen;
  * TODAY / YESTERDAY are fixed at grouping time and a quiet chip was never regrouped after
    midnight. The merge regroups on every exit, and a new local day regroups on a foreground, a
    clock change and a tab return (snapshot rows on a hidden tab excepted);
  * after a window batch, if the reader scrolled outside it, ONE follow-up window runs;
  * the static row-time / section formatters follow the phone's zone and locale
    (`.autoupdatingCurrent`), without pinning Gregorian;
  * the backend's new has_more contract: an empty deeper page with has_more=false ends paging
    (the footer's end line), an error keeps `hasMorePages` and shows Retry.

The pre-commit review of that change (2026-12-21) found three more, pinned by guards 14-16:

  * UPD-2 / F2: the page at offset 500 says has_more=false, but an aged refresh's full page 0 says
    true, and the merge re-armed paging at offset 550 — a 422 behind a Retry that never works. One
    constant (`maxFeedOffset`, pinned to the route's `le`) and one gate (`pageMayFollow`) on EVERY
    `hasMorePages` re-arm, plus the last line in `startPaging` and the page run;
  * UPD-1: that re-arm (and a cached paint clearing a pause, and a run dropped by the aged
    refresh's restart) turned the footer into `.more` with no new identity, so its `onAppear`
    never fired: a spinner forever, nothing in flight. The footer's identity now carries
    `hasMorePages`, the cached paint and the dropped run bump it — never a page from the merge
    itself (an off-screen footer's pages would be paid for);
  * UPD-3: under a SENTIMENT filter an unscored row is hidden, so three pages of fresh (unscored)
    history counted as fruitless and paused under "No matching stories" while most rows were
    never scored. A round there is the page AND a bounded scoring of the rows it hides
    (`scoreUnratedRows`, ≤ 3 paid batches, each row once per load), no page is fetched over an
    unscored backlog, a run is one round, Retry scores too, and the paused copy says rows still
    wait for a sentiment instead of "no matching stories".

Review round 3 (2026-12-21) found three more, pinned by guards 17-19, plus one pin on guard 11:

  * a short page 0 says has_more=false, and under a sentiment filter only its first 20 rows were
    ever scored: the footer hid itself (or said "No older stories"), nothing paged, and the empty
    state said "No stories match your filters" over rows nobody scored. Rows that wait for a score
    (`hiddenRowsAwaitScore`, UNSENT only) now keep the walk going at the end of the feed — a run
    there only scores, bounded by the same pause — a filter change gives the footer a new identity,
    and a window batch's end redraws the footer and, when it gives rows back, asks for the round;
  * a page or window task created under the old token that ran after a cached chip paint set the
    new feed's `isLoadingMore` (a spinner that never stopped, paging refused) or `isEnriching` (the
    post-paint batch skipped). Both now check the token, the task and the chip first;
  * a hidden row was marked sent BEFORE its request, and a request that THREW read like a degraded
    answer, so the rows stayed out for the load and "Keep looking" only paged on. The request now
    reports what it came to (`EnrichOutcome`): a thrown batch is unsent again, a degraded one stays
    sent (never re-sent automatically);
  * (guard 11) a failed deep page — the Market feed's 503 NEWS_UNAVAILABLE included — keeps
    `hasMorePages`, shows Retry, and never writes the feed cache.

Review round 4 (2026-12-21) found two more, pinned by guards 20-21:

  * r4-ios-updates-aged-merge-stuck-spinner: an aged refresh that merged new, unscored rows into an
    ended, sentiment-filtered list turned the footer from "No older stories" into `.more` with its
    identity unchanged — a spinner forever, the new rows never scored. `mergeNewestPage` now says
    whether it changed the rows and `refreshAgedFeed` then gives the footer a new identity (never
    a page or a scoring batch of its own; `hiddenRowsAwaitScore` stays out of the identity: it
    flips while a window batch is out);
  * r4-backend-market-page0-readonly-reads-as-end: two failed page-0 reads make the server answer
    a read-only page of placeholder rows (`raw_0`…) with has_more=false, drawn as "No older
    stories" with no Retry. The footer DERIVES "every row is a placeholder" (the merge's own
    test; never stored, so a tab revisit restored from `feedCache` shows it again) and offers a
    Retry that reloads page 0 (`refresh()`), never a deeper page.

Review round 5 (2026-12-21) found four more, pinned by guards 22-24 and a change to guard 21:

  * r5-ios-updates-4 (guard 21): "every row is a placeholder" is now POSITIVE
    (`NewsArticle.isServerPlaceholder`: empty, `temp_`, `raw_`), so the Store-screenshot fixture's
    `sample_` rows (not enrichable, yet a healthy page) end on "No older stories" again;
  * r5-ios-updates-1 (guard 22): a cold ticker page whose cache write failed is `temp_` rows with
    has_more=TRUE; the footer drew the page-0 reload, but its `onAppear` still started a page at
    offset 50 over the placeholders, whose 503 turned the footer into a deep-page Retry. Neither
    `startPaging` nor the run starts a page over placeholders now;
  * r5-ios-updates-2 (guard 23): an aged refresh that REPLACED the list kept the old list's paused
    walk / failed page; the replace branch (never the prepend) resets the paging progress;
  * r5-contract-enrich-1 (guard 24): a row the server holds is answered bare at once, and the
    visible window re-sent it on every scroll pass (each POST from the account's shared 60/min
    bucket). One strike per sent row a CONCLUSIVE answered pass carried back bare (the row sent
    alone, or another row of the answer summarised — an all-bare batch may be a model outage),
    two separate passes decline it for a few minutes (both window branches); a tap stays
    ungated; never in `feedCache`.

Source scans (there is no XCTest target): comments stripped, each check scoped to its brace-bounded
declaration (.claude/rules/testing.md §3). `MUTATIONS` breaks each property and asserts its guard
fails, several naming the assertion they must fail WITH.
"""

from __future__ import annotations

import functools
import inspect
import re
from pathlib import Path
from typing import Callable

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"

_FILES = {
    "vm": _IOS / "ViewModels/UpdatesViewModel.swift",
    "view": _IOS / "Views/Screens/UpdatesView.swift",
    "models": _IOS / "Models/UpdatesModels.swift",
    # Review #14: the card's summary request (the tap path) is fired by these two molecules.
    "row": _IOS / "Views/Molecules/TimelineRow.swift",
    "card": _IOS / "Views/Molecules/NewsCardView.swift",
}

_CLASS = "final class UpdatesViewModel: ObservableObject"
_LOAD_FEED = "private func loadFeed(for tab: NewsFilterTab, force: Bool, fresh: Bool = false) async"
_IDENTITY = "func handleIdentityChange(isActiveTab: Bool) async"
_SET_ACTIVE = "func setTabActive(_ active: Bool)"
_APPEAR = "func articleDidAppear(_ article: NewsArticle)"
_LOAD_MORE = "private func loadMoreIfNeeded(scope: String, token: UUID) async"
_ENRICH_WINDOW = "private func enrichVisibleWindow(around index: Int, scope: String, token: UUID) async"
_WINDOW_IDS = "private func enrichmentWindowIDs(around index: Int) -> [String]"
_START_WINDOW = "private func startWindowEnrichment(around index: Int, scope: String, token: UUID)"
_FOLLOW_UP = "private func followUpWindowIfMoved(after index: Int, scope: String, token: UUID) async"
_START_ENRICH = "private func startEnrichment(scope: String, token: UUID)"
_FOOTER_APPEAR = "func timelineFooterDidAppear()"
_RETRY = "func retryLoadMore()"
_HEAL = "func sessionDidHeal()"
_RESUME = "private func resumePagingOnReturn()"
_START_PAGING = "private func startPaging(scope: String, token: UUID, automatic: Bool)"
_RESET = "private func resetPagingProgress()"
_FOOTER_STATE = "var timelineFooter: TimelineFooter"
_MERGE_NEWEST = "private func mergeNewestPage(_ response: UpdatesFeedResponse)"
_REGROUP = "func regroupIfLocalDayChanged()"
_GROUP = "private func groupNewsArticles()"
_VIEW_STRUCT = "struct UpdatesView: View"
_FOOTER_ROW = "private var timelineFooterRow: some View"
_FOOTER_STRUCT = "private struct UpdatesTimelineFooter: View"
_FORMATTERS = "private enum UpdatesFormatters"
_GATE = "guard isActiveTab else { return }"
_CACHED = "if !force, let cached = feedCache[scope] {"
_KEPT = "let keptPaging: (offset: Int, hasMore: Bool)? = keepsShownRows ? (loadedOffset, hasMorePages) : nil"
_KEPT_REARM = "hasMorePages = pageMayFollow(keptPaging.hasMore, after: loadedOffset)"
_PAGE_MAY_FOLLOW = "private func pageMayFollow(_ serverSaysMore: Bool?, after offset: Int) -> Bool"
_SCORE = "private func scoreUnratedRows(scope: String, token: UUID) async"
_UNRATED = "private func unratedHiddenRows(unsentOnly: Bool) -> [NewsArticle]"
_REQUEST_ENRICH = "private func requestEnrichment("
_PAUSED_MSG = "private static func pausedMessage(unratedRemain: Bool, hasActiveFilter: Bool) -> String"
_AWAIT_SCORE = "private var hiddenRowsAwaitScore: Bool"
_FILTER_OPTIONS = "@Published var filterOptions: NewsFilterOptions = .default"
_OUTCOME = "private enum EnrichOutcome"
_PAST_BOUND = "if hasMorePages, loadedOffset > maxFeedOffset {"
_START_WALK = "guard hasMorePages || hiddenRowsAwaitScore else { return }"
_WALK_END = "guard hasMorePages || hiddenRowsAwaitScore else { return }"
_LOOP_WALK = ("guard (hasMorePages && loadedOffset <= maxFeedOffset) || hiddenRowsAwaitScore, "
              "!feedRowsArePlaceholders, !isLoadingMore, !isLoading else { return }")
_PAGE_IF = "if hasMorePages, loadedOffset <= maxFeedOffset, !hiddenRowsAwaitScore {"
_STALE_RUN = "guard loadToken == token, !Task.isCancelled, selectedTab?.scope == scope else { return }"
_WINDOW_END = "guard loadToken == token, !markedNow.isEmpty else { return }"
_AGED = "private func refreshAgedFeed(scope: String, token: UUID) async"
_AGED_GUARD = "guard loadToken == token, selectedTab?.scope == scope, !feedIsFromEarlierETDay else { return }"
_AGED_BUMP = "if mergeNewestPage(response) { pageGeneration &+= 1 }"
_PLACEHOLDERS = "private var feedRowsArePlaceholders: Bool"
_PLACEHOLDER_RETURN = "if feedRowsArePlaceholders { return .firstPageUnavailable }"
_RELOAD = "onReload: { Task { await viewModel.refresh() } }"
_NEWS_ARTICLE = "struct NewsArticle: Identifiable, Hashable"
_SERVER_PLACEHOLDER = "var isServerPlaceholder: Bool"
_POSITIVE_PLACEHOLDERS = "!allNewsArticles.isEmpty && allNewsArticles.allSatisfy { $0.isServerPlaceholder }"
_NO_PLACEHOLDER_PAGE = "guard !feedRowsArePlaceholders else { return }"
_BARE_IDS = "private static func bareEnrichedIDs(in response: EnrichUpdatesNewsResponse, sent ids: [String]) -> Set<String>"
_STRIKE = "private func strikeBareWindowRows(_ bare: Set<String>, scope: String)"
_STRIKE_CALL = "strikeBareWindowRows(bare, scope: scope)"
_BARE_IDS_BODY = (
    "{ let sent = Set(ids) var summarised: Set<String> = [] "
    "for dto in response.articles ?? [] where sent.contains(dto.id) { "
    "let processed = dto.aiProcessed ?? false let bullets = dto.summaryBullets ?? [] "
    "if processed || !bullets.isEmpty { summarised.insert(dto.id) } } "
    "return sent.subtracting(summarised) }"
)
_STRIKE_IF = "if loadToken == token, case .merged(_, let bare) = outcome, !bare.isEmpty {"
_DECLINED_NOW = "let declined = Set(windowEnrichDeclined.compactMap { $0.value > now ? $0.key : nil })"
# The visible window's whole branch (review #10): every row it returns passes `!declined`.
_VISIBLE_WINDOW_BODY = (
    "{ guard !visible.isEmpty, index >= 0, index < visible.count else { return [] } "
    "let lower = max(0, index - 2) let upper = min(visible.count, index + enrichLookahead) "
    "return visible[lower..<upper] "
    ".filter { !$0.aiProcessed && $0.isEnrichable && !declined.contains($0.apiId) } "
    ".prefix(enrichBatchSize) .map { $0.apiId } }"
)
# requestEnrichment whole with its log calls masked (review #12).
_LOG_CALL = re.compile(r'Self\.log\.\w+\("(?:[^"\\]|\\.)*"\)')
_REQUEST_BODY = (
    "{ guard !ids.isEmpty else { return .merged(0, bare: []) } do { "
    "let response: EnrichUpdatesNewsResponse = try await apiClient.request( "
    "endpoint: .enrichUpdatesNews(scope: scope, articleIds: ids), responseType: EnrichUpdatesNewsResponse.self ) "
    "guard loadToken == token, selectedTab?.scope == scope else { return .dropped } "
    "let merged = mergeEnrichment(response, scope: scope) "
    "let bare = Self.bareEnrichedIDs(in: response, sent: ids) "
    "let sent = ids.count, bareCount = bare.count LOG return .merged(merged, bare: bare) } catch { "
    "let appError = AppError.from(error) if appError.isCancellation || Task.isCancelled { return .dropped } "
    "let sent = ids.count LOG return .failed } }"
)
# enrichVisibleWindow and EnrichOutcome whole (review #13).
_WINDOW_BODY = (
    "{ guard snapshotSavedAt == nil else { return } "
    "guard loadToken == token, !Task.isCancelled, selectedTab?.scope == scope else { return } "
    "guard !isEnriching else { return } let sentBefore = hiddenEnrichAttempts "
    "let ids = enrichmentWindowIDs(around: index) guard !ids.isEmpty else { return } "
    "let markedNow = hiddenEnrichAttempts.subtracting(sentBefore) isEnriching = true "
    "defer { if loadToken == token { isEnriching = false } } "
    'let outcome = await requestEnrichment(ids: ids, scope: scope, token: token, source: "window") '
    "if loadToken == token, case .merged(_, let bare) = outcome, !bare.isEmpty { strikeBareWindowRows(bare, scope: scope) } "
    "guard loadToken == token, !markedNow.isEmpty else { return } objectWillChange.send() "
    "if case .failed = outcome { hiddenEnrichAttempts.subtract(markedNow) "
    "if !hasMorePages { startPaging(scope: scope, token: token, automatic: true) } } }"
)
_OUTCOME_BODY = (
    "{ case merged(Int, bare: Set<String>) case failed case dropped "
    "var mergedCount: Int { if case .merged(let count, _) = self { return count } return 0 } }"
)
_RESET_TRIPLE = ("hiddenEnrichAttempts.removeAll() windowEnrichStrikes.removeAll() "
                 "windowEnrichDeclined.removeAll()")
# The sentiment-filter branch whole (review #11): every row it returns passed the guard.
_HIDDEN_WINDOW_BODY = (
    "let all = allNewsArticles guard !all.isEmpty else { return [] } var start = 0 "
    "let lowerRow = max(0, index - 2) if lowerRow > 0, lowerRow < visible.count { "
    "let anchorID = visible[lowerRow].id start = all.firstIndex(where: { $0.id == anchorID }) ?? 0 } "
    "var sourceOnly = effective sourceOnly.sentiments = [] let attempted = hiddenEnrichAttempts "
    "let picked: [NewsArticle] = Array( all[start...] .filter { (article: NewsArticle) -> Bool in "
    "guard !article.aiProcessed, article.isEnrichable, !declined.contains(article.apiId), "
    "sourceOnly.matches(article) else { return false } "
    "return effective.matches(article) || !attempted.contains(article.apiId) } "
    ".prefix(enrichBatchSize) ) "
    "hiddenEnrichAttempts.formUnion(picked.filter { !effective.matches($0) }.map { $0.apiId }) "
    "return picked.map { $0.apiId } }"
)
# The strike function up to its log line (review #11): every bare row is struck, none skipped.
_STRIKE_GUARD = "guard declinedNow > 0 else { return }"
_STRIKE_BODY = (
    "{ let now = Date() var declinedNow = 0 "
    "for id in bare where (windowEnrichDeclined[id] ?? .distantPast) <= now { "
    "let strikes = windowEnrichStrikes[id, default: 0] + 1 windowEnrichStrikes[id] = strikes "
    "if strikes >= windowEnrichStrikesToDecline { "
    "windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichDeclineSeconds) "
    "windowEnrichStrikes[id] = nil declinedNow += 1 } else { "
    "windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichCooldownSeconds) } } "
    + _STRIKE_GUARD
)
# Every line of the strike function naming the declined rows, then the strikes (review #10).
_STRIKE_MENTIONS = [
    "for id in bare where (windowEnrichDeclined[id] ?? .distantPast) <= now {",
    "windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichDeclineSeconds)",
    "windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichCooldownSeconds)",
    "let strikes = windowEnrichStrikes[id, default: 0] + 1",
    "windowEnrichStrikes[id] = strikes",
    "windowEnrichStrikes[id] = nil",
]
_TAP = "func summarizeArticle(_ article: NewsArticle)"
_MERGE_ENRICH = "private func mergeEnrichment(_ response: EnrichUpdatesNewsResponse, scope: String) -> Int"
_MERGED_RETURN = "return .merged(merged, bare: bare)"


# ── Scanning helpers (copied from test_ios_updates_instant_paint_guards.py; no shared conftest) ──

def _strip(src: str) -> str:
    """Drop `/* */` blocks, then `//` and `///` tails, keeping line structure.

    The fixes' own comments name `sessionDidHeal()`, `keptPaging`, `hiddenEnrichAttempts` and
    every guard below, so an un-stripped scan would pass on prose.
    """
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join(_cut_line_comment(line) for line in src.splitlines())


#: A one-line string literal, or a `//` that opens a comment (review #18: a `"//"` literal is not
#: one — cutting there deleted the real `{` after it and threw the preview depth count off).
_LINE_TOKENS = re.compile(r'"(?:\\.|[^"\\\n])*"|(?<![:/])//')


def _cut_line_comment(line: str) -> str:
    for m in _LINE_TOKENS.finditer(line):
        if m.group(0) == "//":
            return line[:m.start()]
    return line


def _blank_strings(src: str) -> str:
    """`src` with every one-line string literal's contents blanked, same length and offsets: the
    preview scan counts code braces, never a `{` or `}` inside `Text("{")` (review #18)."""
    return re.sub(r'"(?:\\.|[^"\\\n])*"', lambda m: '"' + " " * (len(m.group(0)) - 2) + '"', src)


def _sources() -> dict[str, str]:
    out = {}
    for key, path in _FILES.items():
        if not path.exists():
            pytest.fail(f"expected file is missing: {path}")
        out[key] = _strip(path.read_text(encoding="utf-8"))
    return out


def _block_at(src: str, idx: int) -> str:
    """The brace-balanced block opened by the first `{` at or after `idx`."""
    open_brace = src.find("{", idx)
    assert open_brace != -1, f"no block opens after offset {idx}"
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace : i + 1]
    raise AssertionError(f"unbalanced braces after offset {idx}")


#: A real preview: the macro at column 0, its header ending in the body's `{` (review #16: a bare
#: substring match let a `"#Preview"` string literal strip the production code after it).
_PREVIEW_HEADER = re.compile(r"(?m)^#Preview\b[^\n]*\{[ \t]*$")


def _drop_previews(src: str) -> str:
    """`src` without its `#Preview { … }` blocks: design-time sample code that never runs in the
    app, which a molecule's preview of the summarizing state legitimately wires (review #15).
    Only a column-0 header whose brace-balanced block ends at the FIRST column-0 `}` after it is
    dropped (a `{` inside a preview string would otherwise carry the bound into the code after
    it); anything else stays in, so the pins read it (fail closed)."""
    code = _blank_strings(src)  # braces are counted on this copy; cuts are made on both
    pos = 0
    while (m := _PREVIEW_HEADER.search(code, pos)) is not None:
        before = code[:m.start()]
        if before.count("{") != before.count("}"):  # review #17: a preview is top-level, never inside
            pos = m.end()                           # a type (a multi-line string holding one is not)
            continue
        brace = code.rindex("{", m.start(), m.end())
        close = code.find("\n}", brace)
        depth, balanced = 0, close != -1
        for i in range(brace, close + 2 if balanced else brace):
            depth += {"{": 1, "}": -1}.get(code[i], 0)
            if depth == 0 and i != close + 1:
                balanced = False  # closes early, or reaches below zero
                break
        if balanced and depth == 0:
            src = src[:m.start()] + src[close + 2:]
            code = code[:m.start()] + code[close + 2:]
            pos = m.start()
        else:
            pos = m.end()
    return src


def _block(src: str, header: str) -> str:
    assert src.count(header) == 1, f"expected exactly one {header!r}, found {src.count(header)}"
    start = src.find(header)
    return _block_at(src, start + len(header))


def _paren_at(src: str, idx: int) -> str:
    open_paren = src.find("(", idx)
    assert open_paren != -1, f"no argument list opens after offset {idx}"
    depth = 0
    for i in range(open_paren, len(src)):
        if src[i] == "(":
            depth += 1
        elif src[i] == ")":
            depth -= 1
            if depth == 0:
                return src[open_paren : i + 1]
    raise AssertionError(f"unbalanced parentheses after offset {idx}")


def _idx(src: str, token: str) -> int:
    at = src.find(token)
    assert at != -1, f"{token!r} not found"
    return at


def _norm(src: str) -> str:
    return " ".join(src.split())


def _in_order(src: str, *tokens: str) -> None:
    positions = [_idx(src, t) for t in tokens]
    assert positions == sorted(positions), f"out of order: {list(zip(tokens, positions))}"


def _int_constant(src: str, name: str) -> int | None:
    """The value of `private let <name>[: TimeInterval] = <a> [* <b> …]` (review #11: reading the
    first integer took `45 * 60` for 45 and `5 * 60` for 5); None when it is anything else."""
    found = re.findall(rf"(?m)^\s*private let {name}(?:: TimeInterval)? = ([0-9_.\s*]+?)\s*$", src)
    if len(found) != 1 or not re.fullmatch(r"[0-9_]+(?:\.0+)?(?:\s*\*\s*[0-9_]+(?:\.0+)?)*", found[0]):
        return None
    value = 1
    for factor in found[0].split("*"):
        value *= int(float(factor.strip().replace("_", "")))
    return value


def _vm(s: dict[str, str]) -> str:
    return _block(s["vm"], _CLASS)


def _fn(s: dict[str, str], header: str) -> str:
    return _block(_vm(s), header)


def _view(s: dict[str, str]) -> str:
    return _block(s["view"], _VIEW_STRUCT)


def _first_guard(block: str) -> str:
    """The condition list of the block's first `guard … else {`."""
    start = _idx(block, "guard ")
    return block[start : block.index(" else {", start)]


def _catch_blocks(src: str) -> list[str]:
    return [_block_at(src, m.start()) for m in re.finditer(r"\bcatch\b[^{]*\{", src)]


def _generic_catch(feed: str) -> str:
    after = feed[_idx(feed, "} catch is CancellationError {"):]
    m = re.search(r"\}\s*catch\s*\{", after[1:])
    assert m, "loadFeed's generic catch moved — this scan has drifted"
    return _block_at(after, m.start() + 1)


def _loop(s: dict[str, str]) -> str:
    load_more = _fn(s, _LOAD_MORE)
    return _block_at(load_more, _idx(load_more, "while true {"))


def _if_blocks(block: str, header: str) -> list[str]:
    return [_block_at(block, m.start()) for m in re.finditer(re.escape(header), block)]


def _closure_after(src: str, token: str) -> str:
    """The trailing closure of the modifier whose argument list holds `token`."""
    return _block_at(src, _idx(src, token))


def _footer_body(s: dict[str, str]) -> str:
    return _block(_block(s["view"], _FOOTER_STRUCT), "var body: some View")


# ── 1. A sentiment filter enriches the rows it hides ─────────────────────────────────

def _check_sentiment_enrich_hidden_rows(s):
    window = _fn(s, _ENRICH_WINDOW)
    _in_order(window, "guard snapshotSavedAt == nil else { return }", "guard !isEnriching else { return }",
              "let ids = enrichmentWindowIDs(around: index)", "isEnriching = true",
              'await requestEnrichment(ids: ids, scope: scope, token: token, source: "window")')
    ids = _fn(s, _WINDOW_IDS)
    split = _idx(ids, "guard !effective.sentiments.isEmpty else {")
    plain = _block_at(ids, split)
    assert "visible[lower..<upper]" in plain, "the unfiltered window no longer follows the visible row"
    hidden = ids[split + len(plain):]
    assert "let all = allNewsArticles" in hidden, (
        "under a sentiment filter the window is picked from the visible list again — un-scored rows are "
        "hidden there, so nothing hidden is ever scored"
    )
    assert "start = all.firstIndex(where: { $0.id == anchorID }) ?? 0" in hidden, (
        "the window's anchor is no longer the visible row's place in the whole feed, by id"
    )
    assert "sourceOnly.sentiments = []" in hidden, (
        "the hidden-row window still applies the sentiment facet — it can never pick an un-scored row"
    )
    assert "sourceOnly.matches(article)" in hidden, "rows the SOURCE filter hides are paid for"
    assert "!attempted.contains(article.apiId)" in hidden and "hiddenEnrichAttempts.formUnion(" in hidden, (
        "a hidden row is re-sent on every pass — a degraded answer is not merged, so it is paid again"
    )
    feed = _fn(s, _LOAD_FEED)
    assert _idx(feed, "hiddenEnrichAttempts.removeAll()") < _idx(feed, _CACHED), (
        "the hidden-row attempts survive a new load"
    )
    appear = _fn(s, _FOOTER_APPEAR)
    facet = _block_at(appear, _idx(appear, "if !effectiveFilterOptions.sentiments.isEmpty {"))
    assert "startWindowEnrichment(" in facet, (
        "a filtered list too short to scroll never scores its hidden rows (no row appears again)"
    )


# ── 2. A page that adds no visible row chains to the next, bounded ───────────────────

def _check_paging_chains_bounded(s):
    load_more = _fn(s, _LOAD_MORE)
    _in_order(load_more, "defer { if loadToken == token { isLoadingMore = false } }", "while true {")
    loop = _loop(s)
    _in_order(loop, "let visibleBefore = newsArticles.count", "let requestedOffset = loadedOffset",
              "offset: requestedOffset", "guard loadedOffset == requestedOffset else {",
              "loadedOffset += dtos.count", "rounds += 1",
              "let addedRows = newsArticles.count - visibleBefore", _WALK_END)
    assert "let addedRows = newsArticles.count - visibleBefore" in loop, (
        "the chain counts appended rows, not VISIBLE ones — a page a filter hides still stops paging"
    )
    chain = loop[loop.rfind("guard "):]
    assert "rounds < maxChainedPages" in chain, "the page chain is unbounded"
    assert "addedRows < prefetchThreshold" in chain, "a page that adds no visible row no longer chains"
    assert "(pageRowCount ?? 0) > 0" in chain, "an empty page chains to the same request again"
    assert "isTabActive" in chain and "!Task.isCancelled" in chain
    pause = _block_at(loop, _idx(loop, "if fruitlessAutoPages >= maxFruitlessAutoPages {"))
    assert "pagingPaused = true" in pause and re.search(r"\breturn\b", pause), (
        "fruitless pages never pause the walk — a filter that hides everything pages to the server's cap"
    )
    vm = _norm(_vm(s))
    assert re.search(r"private let maxChainedPages = 3\b", vm), "the per-trigger page cap moved"
    assert re.search(r"private let maxFruitlessAutoPages = 3\b", vm)


# ── 3. The paging state is published, and a failure is logged, never printed ─────────

def _check_paging_state_published_and_logged(s):
    vm = _vm(s)
    for decl in ("@Published private(set) var hasMorePages", "@Published private(set) var isLoadingMore",
                 "@Published private(set) var loadMoreFailure", "@Published private(set) var pagingPaused",
                 "@Published private(set) var pageGeneration"):
        assert decl in vm, f"`{decl}` is not published — the footer cannot draw the paging state"
    load_more = _fn(s, _LOAD_MORE)
    assert "print(" not in load_more, "loadMoreIfNeeded prints again — a failed page leaves no trace in the log"
    catches = _catch_blocks(load_more)
    assert len(catches) == 1, "loadMoreIfNeeded's catch moved — this scan has drifted"
    catch = catches[0]
    _in_order(catch, "guard loadToken == token else { return }", "let appError = AppError.from(error)",
              "if error is CancellationError || appError.isCancellation { return }",
              "if case .signInRequired = appError {", "Self.log.warning(")
    assert "loadMoreFailure = .retryable" in catch, "a failed page is not recorded for the footer"
    warn = _paren_at(catch, _idx(catch, "Self.log.warning("))
    assert r"\(scope, privacy: .public)" in warn and r"\(requestedOffset, privacy: .public)" in warn
    assert r"\(appError.message)" in warn, (
        "the failure's message is logged public — only the scope and offset are"
    )
    defer_gen = _norm(load_more)
    assert "defer { if rounds > 0 || listRestarted, loadToken == token { pageGeneration &+= 1 } }" in defer_gen, (
        "the footer's identity no longer changes after a page run"
    )


# ── 4. The footer's entry points are gated ───────────────────────────────────────────

def _check_footer_entry_points_gated(s):
    appear = _fn(s, _FOOTER_APPEAR)
    assert "guard isTabActive, snapshotSavedAt == nil, !isLoading, let scope = selectedTab?.scope else { return }" \
        in _norm(appear), "the footer pages a hidden tab, snapshot rows or a page-0 load"
    assert "startPaging(scope: scope, token: token, automatic: true)" in appear
    retry = _fn(s, _RETRY)
    _in_order(retry, "guard isTabActive, snapshotSavedAt == nil", "resetPagingProgress()",
              "startPaging(scope: scope, token: loadToken, automatic: false)")
    start = _fn(s, _START_PAGING)
    cond = _first_guard(start)
    for token in ("isTabActive", "snapshotSavedAt == nil", "loadToken == token", "selectedTab?.scope == scope",
                  "!isLoadingMore", "pagingTask == nil"):
        assert token in cond, f"startPaging no longer checks `{token}`"
    assert re.search(r"!isLoading(?!More)", cond), "startPaging pages during a page-0 load"
    _in_order(start, _START_WALK, "if automatic, pagingPaused || loadMoreFailure != nil { return }", "pagingTask = Task")
    state = _fn(s, _FOOTER_STATE)
    assert _first_guard(state).startswith("guard snapshotSavedAt == nil, !requiresSignIn, !isReconnecting,"), (
        "the footer draws under snapshot rows or the account gate"
    )
    reset = _fn(s, _RESET)
    for token in ("loadMoreFailure = nil", "pagingPaused = false", "fruitlessAutoPages = 0"):
        assert token in reset


# ── 5. One fixed-height footer row, after the sections, reachable under an empty list ─

def _check_footer_row_fixed_height(s):
    view = _view(s)
    body = _block(view, "var body: some View")
    assert body.count("timelineFooterRow") == 1, "the timeline must have exactly ONE footer row"
    at_sections = _idx(body, "newsSections()")
    rows_branch = _block_at(body, body.rfind("} else {", 0, at_sections) + 1)
    assert "timelineFooterRow" not in rows_branch, (
        "the footer lives inside the rows branch — a filter that empties the list hides it with every "
        "page that may still hold the matches"
    )
    _in_order(body[at_sections:], "timelineFooterRow", ".frame(height: 100)")
    row = _block(view, _FOOTER_ROW)
    assert "if state != .hidden {" in row
    for token in ("UpdatesTimelineFooter(", ".id(viewModel.timelineFooterID)",
                  ".onAppear { viewModel.timelineFooterDidAppear() }", "onRetry: { viewModel.retryLoadMore() }"):
        assert token in row, f"the footer row lost `{token}`"
    footer = _block(s["view"], _FOOTER_STRUCT)
    assert "@ScaledMetric(relativeTo: .body) private var height: CGFloat" in footer
    fbody = _footer_body(s)
    zstack_at = fbody.find("{", _idx(fbody, "ZStack"))
    states = _block_at(fbody, zstack_at)
    assert "switch state {" in states
    assert ".frame(height: height)" in fbody[zstack_at + len(states):], (
        "the footer's states are not inside ONE fixed frame — a LazyVStack child that resizes in place "
        "is the 100%-CPU layout hang"
    )
    vm_id = _norm(_vm(s))
    assert ('var timelineFooterID: String { "\\(pageGeneration).\\(isLoading ? 1 : 0).\\(hasMorePages ? 1 : 0)" }'
            in vm_id), (
        "the footer's identity no longer changes after a page run, a page-0 load and a re-arm of paging"
    )


# ── 6. The next page never waits behind the paid enrichment ──────────────────────────

def _check_paging_not_behind_enrichment(s):
    appear = _fn(s, _APPEAR)
    task = _block_at(appear, _idx(appear, "appearWorkTask = Task"))
    assert "await self.enrichVisibleWindow(" not in task, (
        "the scroll pass awaits the paid enrichment again — the next page waits behind a 30 s POST"
    )
    assert "await self.loadMoreIfNeeded(" not in task, "the scroll pass awaits the page run"
    near_end = _block_at(task, _idx(task, "if idx >= self.newsArticles.count - self.prefetchThreshold {"))
    assert "self.startPaging(scope: scope, token: token, automatic: false)" in near_end
    _in_order(task, "self.startPaging(", "self.startWindowEnrichment(around: idx, scope: scope, token: token)")
    feed = _fn(s, _LOAD_FEED)
    for token in ("windowEnrichTask?.cancel()", "pagingTask?.cancel()"):
        assert _idx(feed, token) < _idx(feed, _CACHED), f"a new load leaves the outgoing feed's `{token}`"
    handler = _fn(s, _IDENTITY)
    for token in ("windowEnrichTask?.cancel()", "pagingTask?.cancel()"):
        assert _idx(handler, token) < _idx(handler, _GATE), f"`{token}` runs after the active-tab gate"
    deinit = _fn(s, "deinit")
    assert "windowEnrichTask?.cancel()" in deinit and "pagingTask?.cancel()" in deinit
    start = _fn(s, _START_WINDOW)
    cond = _first_guard(start)
    assert "!isEnriching" in cond and "windowEnrichTask == nil" in cond, (
        "the detached window enrichment is no longer serialised — overlapping batches send the same ids"
    )
    assert "windowEnrichTask = Task" in start


# ── 7. A failed or cancelled reload that keeps its rows keeps their paging ───────────

def _check_kept_rows_keep_paging(s):
    feed = _fn(s, _LOAD_FEED)
    assert _KEPT in feed, "the paging of the kept rows is no longer captured (or captured after the reset)"
    _in_order(feed, "let keepsShownRows = (force || fresh) && shownFeedScope == scope", _KEPT, "loadedOffset = 0")
    cancel = _block_at(feed, _idx(feed, "} catch is CancellationError {") + 1)
    _in_order(cancel, "if loadToken != token { return }", "loadedOffset = keptPaging.offset", "isLoading = false")
    catch = _generic_catch(feed)
    _in_order(catch, "let appError = AppError.from(error)", "if appError.isCancellation, let keptPaging {",
              "if appError.isCancellation {")
    cancelled = _block_at(catch, _idx(catch, "if appError.isCancellation, let keptPaging {"))
    assert "loadedOffset = keptPaging.offset" in cancelled and _KEPT_REARM in cancelled
    refusal_at = _idx(catch, "if case .signInRequired = appError {")
    refusal = _block_at(catch, refusal_at)
    assert "keptPaging" not in refusal, (
        "a refusal restores the paging of rows it drops — the next page lands under the account gate"
    )
    failure = _block_at(catch, catch.index("} else {", refusal_at + len(refusal) - 1) + 1)
    assert "loadedOffset = keptPaging.offset" in failure and _KEPT_REARM in failure, (
        "a failed pull keeps its rows but turns their paging off"
    )
    merge = _fn(s, _MERGE_NEWEST)
    zero = _block_at(merge, _idx(merge, "if loadedOffset == 0 {"))
    assert "loadedOffset = max(dtos.count, allNewsArticles.count)" in zero, (
        "the merge restarts paging below the rows on screen — the next pages are repeats"
    )


# ── 8. TODAY / YESTERDAY follow the phone's day ──────────────────────────────────────

def _check_regroup_on_day_change(s):
    merge = _fn(s, _MERGE_NEWEST)
    _in_order(merge, "defer { applyFiltersAndGroup() }", "let dtos = response.articles ?? []",
              "guard page.contains(where: { $0.isEnrichable }) else { return false }")
    group = _fn(s, _GROUP)
    _in_order(group, "groupedLocalDay = Calendar.current.startOfDay(for: Date())", "for article in newsArticles")
    regroup = _fn(s, _REGROUP)
    _in_order(regroup, "guard let day = groupedLocalDay", "day != Calendar.current.startOfDay(for: Date())",
              "guard isTabActive || snapshotSavedAt == nil else { return }", "applyFiltersAndGroup()")
    active = _fn(s, _SET_ACTIVE)
    assert any("regroupIfLocalDayChanged()" in b for b in _if_blocks(active, "if active {")), (
        "a tab return on a new day keeps yesterday's stories under TODAY"
    )
    view = _view(s)
    foreground = _closure_after(view, "UIApplication.didBecomeActiveNotification")
    _in_order(foreground, "viewModel.refreshFeedIfAged()", "viewModel.regroupIfLocalDayChanged()")
    clock = _closure_after(view, "UIApplication.significantTimeChangeNotification")
    assert "viewModel.regroupIfLocalDayChanged()" in clock


# ── 9. One follow-up window after a batch, never a loop ──────────────────────────────

def _check_window_follow_up_once(s):
    follow = _fn(s, _FOLLOW_UP)
    cond = _first_guard(follow)
    for token in ("!Task.isCancelled", "loadToken == token", "selectedTab?.scope == scope", "isTabActive",
                  "!covered.contains(reached)"):
        assert token in cond, f"the follow-up window no longer checks `{token}`"
    assert "let covered = max(0, index - 2)..<(index + enrichLookahead)" in follow
    assert follow.count("await enrichVisibleWindow(around: reached, scope: scope, token: token)") == 1
    assert not re.search(r"\b(while|for|repeat)\b", follow), "the follow-up loops — it must run ONCE"
    _in_order(_fn(s, _START_WINDOW), "await self?.enrichVisibleWindow(around: index, scope: scope, token: token)",
              "await self?.followUpWindowIfMoved(after: index, scope: scope, token: token)")
    _in_order(_fn(s, _START_ENRICH), "await self?.enrichVisibleWindow(around: 0, scope: scope, token: token)",
              "await self?.followUpWindowIfMoved(after: 0, scope: scope, token: token)")


# ── 10. The static formatters follow the phone ───────────────────────────────────────

def _check_formatters_follow_the_phone(s):
    formatters = _block(s["models"], _FORMATTERS)
    for name in ("static let timeFormatter: DateFormatter", "static let sectionDateFormatter: DateFormatter"):
        made = _block_at(formatters, _idx(formatters, name) + len(name))
        assert "f.timeZone = .autoupdatingCurrent" in made, f"{name} keeps the zone it was created in"
        assert "f.locale = .autoupdatingCurrent" in made, f"{name} keeps the locale it was created in"
        assert "gregorian" not in made.lower(), (
            f"{name} pins Gregorian — its dates would disagree with the Calendar.current that decides TODAY"
        )


# ── 11. The end of the feed vs a failure (backend has_more contract) ─────────────────

def _check_end_vs_failure(s):
    loop = _loop(s)
    _in_order(loop, "hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)", _WALK_END)
    gate = _norm(_fn(s, _PAGE_MAY_FOLLOW))
    assert "serverSaysMore == true" in gate, (
        "a missing has_more means 'more' again — a backend that predates paging loops on its last page"
    )
    for catch in _catch_blocks(_fn(s, _LOAD_MORE)):
        assert "hasMorePages" not in catch, "a failed page ends the feed — it must keep `hasMorePages` and offer Retry"
        # A failed deep page (the Market feed's 503 NEWS_UNAVAILABLE included) is never filed as
        # this scope's paging state: a later cached paint would restore it as the end of the feed.
        assert "feedCache" not in catch, "a failed page writes the feed cache — a cached paint restores it as the end"
    state = _fn(s, _FOOTER_STATE)
    more = _block_at(state, _idx(state, "if walkGoesOn {"))
    assert "guard pagingPaused else { return .more }" in more and "return .paused(" in more
    _in_order(state, "if isLoading || isLoadingMore { return .loading }",
              "if let failure = loadMoreFailure { return .failed(",
              "if walkGoesOn {",
              "return groupedNews.isEmpty ? .hidden : .end")


# ── 12. A tab return pages a short list ──────────────────────────────────────────────

def _check_tab_return_pages(s):
    active = _fn(s, _SET_ACTIVE)
    assert any("resumePagingOnReturn()" in b for b in _if_blocks(active, "if active {")), (
        "rows built behind another tab never page on — their onAppear fired while hidden"
    )
    resume = _fn(s, _RESUME)
    assert "lastAppearedIndex >= newsArticles.count - prefetchThreshold" in _first_guard(resume), (
        "a tab return pages wherever the reader was — not only near the end of the list"
    )
    assert "startPaging(scope: scope, token: loadToken, automatic: true)" in resume


# ── 13. A refusal while the session restores offers no Retry ─────────────────────────

def _check_refusal_offers_no_retry(s):
    fbody = _footer_body(s)
    failed_at = _idx(fbody, "case .failed(let canRetry):")
    if_at = fbody.index("if canRetry {", failed_at)
    yes = _block_at(fbody, if_at)
    yes_end = fbody.index("{", if_at) + len(yes)
    no = _block_at(fbody, fbody.index("else", yes_end))
    assert "onRetry: onRetry" in yes
    assert "onRetry: nil" in no and "onRetry: onRetry" not in no, (
        "a refusal while the session restores offers Retry — that request is refused before it leaves"
    )
    assert ".failed(canRetry: failure == .retryable)" in _fn(s, _FOOTER_STATE), (
        "the footer's Retry no longer depends on the kind of failure"
    )
    catch = _catch_blocks(_fn(s, _LOAD_MORE))[0]
    refusal = _block_at(catch, _idx(catch, "if case .signInRequired = appError {"))
    assert "loadMoreFailure = .signInRequired" in refusal, "a refused page is recorded as retryable"
    _in_order(_fn(s, _HEAL), "guard loadMoreFailure == .signInRequired else { return }", "loadMoreFailure = nil",
              "startPaging(")
    heal = _closure_after(_view(s), "onChange(of: appState.auth.status)")
    assert "if status == .authenticated { viewModel.sessionDidHeal() }" in heal, (
        "nothing asks for a refused page again once the session heals"
    )


# ── 14. Never page past the route's offset bound (review UPD-2 / F2) ────────────────

@functools.lru_cache(maxsize=1)
def _route_bounds() -> tuple[int, int]:
    """`/updates/feed`'s `offset` and `limit` upper bounds (`le`), read off the route itself."""
    from app.api.v1.endpoints import updates as updates_endpoint

    params = inspect.signature(updates_endpoint.get_updates_feed).parameters

    def le(name: str) -> int:
        found = [m.le for m in getattr(params[name].default, "metadata", ()) if getattr(m, "le", None) is not None]
        assert len(found) == 1, f"/updates/feed's `{name}` no longer has exactly one `le` bound: {found}"
        return int(found[0])

    return le("offset"), le("limit")


def _check_offset_bound_gates_every_rearm(s):
    vm = _vm(s)
    flat = _norm(vm)
    bound = re.search(r"private let maxFeedOffset = (\d+)\b", flat)
    assert bound, "the client's offset bound is gone — paging re-arms past the route's `le`"
    offset_le, limit_le = _route_bounds()
    assert int(bound.group(1)) == offset_le, (
        f"the client's offset bound ({bound.group(1)}) drifted from the route's `le` ({offset_le}) — a page "
        "past it is a 422 behind a Retry that never works"
    )
    limit = re.search(r"private let feedLimit = (\d+)\b", flat)
    assert limit and int(limit.group(1)) <= limit_le, "feedLimit asks for more rows than the route accepts"
    gate = _norm(_fn(s, _PAGE_MAY_FOLLOW))
    assert "serverSaysMore == true && offset <= maxFeedOffset" in gate, (
        "the paging gate no longer checks the offset bound"
    )
    for m in re.finditer(r"\bhasMorePages\s*=(?!=)\s*([^\n]+)", vm):
        rhs = m.group(1).strip()
        assert rhs.startswith("false") or rhs.startswith("pageMayFollow("), (
            f"`hasMorePages = {rhs}` re-arms paging without `pageMayFollow` — every re-arm must check the "
            "route's offset bound"
        )
    # The re-arms the review named, each one present and through the gate.
    feed = _fn(s, _LOAD_FEED)
    cached = _block_at(feed, _idx(feed, _CACHED))
    assert "hasMorePages = pageMayFollow(cached.hasMore, after: loadedOffset)" in cached, (
        "the cached paint restores paging without `pageMayFollow`"
    )
    assert feed.count(_KEPT_REARM) == 3, "a kept-rows restore re-arms paging without `pageMayFollow`"
    merge = _fn(s, _MERGE_NEWEST)
    assert merge.count("hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)") == 3, (
        "an aged merge re-arms paging without `pageMayFollow`"
    )
    start = _fn(s, _START_PAGING)
    assert _PAST_BOUND in start, "startPaging asks past the route's offset bound"
    past = _block_at(start, _idx(start, _PAST_BOUND))
    assert "hasMorePages = false" in past, (
        "past the bound startPaging leaves `.more` up with nothing asking — it must end the feed"
    )
    # Ended BEFORE the walk guard reads `hasMorePages`, so past the bound only scoring may run.
    _in_order(start, _PAST_BOUND, _START_WALK, "pagingTask = Task")
    load_more = _fn(s, _LOAD_MORE)
    assert _LOOP_WALK in _norm(load_more), "a page run starts past the route's offset bound"
    assert _PAGE_IF in _loop(s), "a page is asked for past the route's offset bound"


# ── 15. Paging re-armed without a run gives the footer a new identity (review UPD-1) ──

def _check_footer_reasks_on_rearm(s):
    fid = re.search(r"var timelineFooterID: String \{([^\n]*)\}", _vm(s))
    assert fid and "hasMorePages" in fid.group(1), (
        "paging re-armed without a run (an aged refresh's page 0 says has_more) keeps the footer's identity — "
        "a `.more` spinner with nothing asking"
    )
    feed = _fn(s, _LOAD_FEED)
    cached = _block_at(feed, _idx(feed, _CACHED))
    assert "pageGeneration &+= 1" in cached, (
        "a cached paint clears the pause and the failure with no new footer identity — the same chip painted "
        "again sits on `.more` with nothing asking"
    )
    loop = _loop(s)
    drop = _block_at(loop, _idx(loop, "guard loadedOffset == requestedOffset else {"))
    assert "listRestarted = true" in drop and re.search(r"\breturn\b", drop), (
        "a run dropped by an aged refresh's restart leaves the footer's identity unchanged"
    )
    merge = _fn(s, _MERGE_NEWEST)
    assert "startPaging(" not in merge and "loadMoreIfNeeded(" not in merge, (
        "the merge pages on its own — an off-screen footer's pages are paid for; the footer's identity asks"
    )


# ── 16. A sentiment filter judges a page only after scoring it (review UPD-3) ────────

def _check_sentiment_rounds_score_before_judging(s):
    loop = _loop(s)
    assert "let scoresHidden = !effectiveFilterOptions.sentiments.isEmpty" in loop
    page_if = _PAGE_IF
    assert page_if in loop, "a page is fetched over rows that still wait for a score — the unscored backlog only grows"
    assert "offset: requestedOffset" in _block_at(loop, _idx(loop, page_if)), (
        "the page request left the no-backlog branch — a page is fetched over rows that still wait for a score"
    )
    scoring = _block_at(loop, _idx(loop, "if scoresHidden {"))
    assert "await scoreUnratedRows(scope: scope, token: token)" in scoring, (
        "a page is judged before the rows it hides were scored — 'no matching stories' over rows nobody scored"
    )
    _in_order(loop, page_if, "loadedOffset += dtos.count", "await scoreUnratedRows(",
              "let addedRows = newsArticles.count - visibleBefore", "fruitlessAutoPages += 1")
    chain = loop[loop.rfind("guard "):]
    assert "!scoresHidden" in chain, "under a sentiment filter one trigger chains pages AND their paid scoring"
    assert re.search(r"private let maxScoringBatchesPerRound = 3\b", _norm(_vm(s))), "the per-round scoring cap moved"

    score = _fn(s, _SCORE)
    assert "for _ in 0..<maxScoringBatchesPerRound {" in score and not re.search(r"\b(while|repeat)\b", score), (
        "the scoring of hidden rows is unbounded — every batch is a paid call"
    )
    first = _first_guard(score)
    for token in ("!Task.isCancelled", "loadToken == token", "selectedTab?.scope == scope", "isTabActive"):
        assert token in first, f"the scoring no longer checks `{token}`"
    wait = _block_at(score, _idx(score, "if isEnriching {"))
    assert "await windowEnrichTask?.value" in wait and "!isEnriching" in wait, (
        "the scoring sends beside a window batch already out — the same ids paid twice"
    )
    assert "hiddenEnrichAttempts.formUnion(ids)" in score, "a hidden row is paid for again every round"
    assert "guard scored > 0 else {" in score, "a degraded model is paid for batch after batch"
    _in_order(score, "unratedHiddenRows(unsentOnly: true).prefix(enrichBatchSize)", "hiddenEnrichAttempts.formUnion(ids)",
              "isEnriching = true", "await requestEnrichment(", "if loadToken == token { isEnriching = false }",
              "guard scored > 0 else {")
    assert re.search(r"\breturn\b", _block_at(score, _idx(score, "guard scored > 0 else {")))
    unrated = _norm(_fn(s, _UNRATED))
    for token, why in (("guard !effective.sentiments.isEmpty else { return [] }", "without a sentiment filter"),
                       ("sourceOnly.sentiments = []", "the sentiment facet"),
                       ("sourceOnly.matches(article)", "rows the SOURCE filter hides are paid for"),
                       ("article.sentiment == nil", "rows that already have a sentiment"),
                       ("!article.aiProcessed", "rows already enriched"),
                       ("article.isEnrichable", "rows that cannot be enriched"),
                       ("!attempted.contains(article.apiId)", "rows already sent"),
                       ("unsentOnly ? hiddenEnrichAttempts : []", "rows already sent")):
        assert token in unrated, f"the unscored-row backlog no longer leaves out {why} (`{token}`)"
    assert _MERGED_RETURN in _fn(s, _REQUEST_ENRICH), "the scoring cannot tell a degraded batch from a scored one"

    retry = _fn(s, _RETRY)
    facet = _block_at(retry, _idx(retry, "if !effectiveFilterOptions.sentiments.isEmpty {"))
    assert "startWindowEnrichment(" in facet, (
        "'Load older stories' under a sentiment filter only pages — more unscored rows pile under the button"
    )
    _in_order(retry, "startPaging(", "if !effectiveFilterOptions.sentiments.isEmpty {")

    state = _norm(_fn(s, _FOOTER_STATE))
    assert "return .paused(unratedRemain: !unratedHiddenRows(unsentOnly: false).isEmpty)" in state, (
        "the paused footer no longer knows that rows still wait for a score"
    )
    fbody = _footer_body(s)
    paused = fbody[_idx(fbody, "case .paused(let unratedRemain):"):]
    paused = paused[: _idx(paused, "case .end:")]
    assert "Self.pausedMessage(unratedRemain: unratedRemain, hasActiveFilter: hasActiveFilter)" in paused
    msg = _block(_block(s["view"], _FOOTER_STRUCT), _PAUSED_MSG)
    unrated_line = re.search(r'return "([^"]*)"', _block_at(msg, _idx(msg, "if unratedRemain {")))
    assert unrated_line and not re.search(r"\bNo (matching|new)\b", unrated_line.group(1)), (
        "the paused footer says no story matched while rows still wait for a score"
    )
    _in_order(msg, "if unratedRemain {", "No matching stories in the last few pages.")


# ── 17. Unscored rows keep the walk going at the end of the feed (review round 3) ────

def _check_short_feed_scores_hidden_rows(s):
    """ios-updates-sentiment-short-feed-unscored: a short page 0 says has_more=false, and under a
    sentiment filter its unscored rows were scored once (the post-paint window, 20 rows) — then the
    footer hid itself, nothing paged, and the empty state said "No stories match your filters" over
    rows nobody scored."""
    vm = _vm(s)
    awaits = _norm(_block(vm, _AWAIT_SCORE))
    assert "!unratedHiddenRows(unsentOnly: true).isEmpty" in awaits, (
        "the walk waits on rows already SENT — a degraded answer keeps a spinner or a button up for good"
    )
    state = _fn(s, _FOOTER_STATE)
    assert "let walkGoesOn = hasMorePages || hiddenRowsAwaitScore" in state, (
        "the footer ends the walk (No older stories / the empty state) over rows nobody scored"
    )
    empty = _block_at(state, _idx(state, "if groupedNews.isEmpty {"))
    assert "guard hasActiveFeedFilter, walkGoesOn || isLoadingMore || loadMoreFailure != nil" in _norm(empty), (
        "a filtered EMPTY list with unscored rows hides its footer — nothing ever scores them"
    )
    walk = _block_at(state, _idx(state, "if walkGoesOn {"))
    assert "return .more" in walk and "return .paused(" in walk
    start = _fn(s, _START_PAGING)
    assert "hasMorePages" not in _first_guard(start), (
        "startPaging refuses at the end of the feed — unscored rows there are never scored"
    )
    assert _START_WALK in start, "startPaging refuses at the end of the feed — unscored rows there are never scored"
    load_more = _fn(s, _LOAD_MORE)
    assert _LOOP_WALK in _norm(load_more), (
        "a page run refuses at the end of the feed — unscored rows there are never scored"
    )
    loop = _loop(s)
    assert _PAGE_IF in loop, "a page is asked for when none follows"
    # Scoring-only rounds are bounded by the same pause as pages: the end guard comes before it.
    _in_order(loop, "rounds += 1", _WALK_END, "if fruitlessAutoPages >= maxFruitlessAutoPages {",
              "guard !scoresHidden, ")
    assert "guard hasMorePages else { return }" not in loop, (
        "a scoring round at the end of the feed stops the walk before the rows it hides were scored"
    )
    filt = _block(vm, _FILTER_OPTIONS)
    did_set = _block_at(filt, _idx(filt, "didSet"))
    _in_order(did_set, "applyFiltersAndGroup()", "pageGeneration &+= 1")
    # A window batch (the post-paint one, the footer's) can take the whole backlog; its end changes
    # the walk with no published change. It redraws the footer, and rows it gives back at the end
    # of the feed get a round asked for (automatic: the pause bounds it).
    window = _fn(s, _ENRICH_WINDOW)
    after = window[_idx(window, "let outcome = await requestEnrichment("):]
    _in_order(after, _WINDOW_END, "objectWillChange.send()", "if case .failed = outcome {")
    failed = _block_at(after, _idx(after, "if case .failed = outcome {"))
    assert "if !hasMorePages { startPaging(scope: scope, token: token, automatic: true) }" in failed, (
        "rows a failed window gives back at the end of the feed leave a `.more` footer with nothing asking"
    )
    assert "startPaging(" not in after.replace(failed, ""), "a window's end pages on its own outside a give-back"


# ── 18. A run or window started for another feed touches nothing (review round 3) ────

def _check_stale_run_touches_nothing(s):
    """ios-updates-stale-paging-task-sticks-isLoadingMore: a page or window task created under the
    old token, that runs after a cached chip paint, set `isLoadingMore` / `isEnriching` for the new
    feed — a footer spinner that never stopped, paging refused, the post-paint batch skipped."""
    load_more = _fn(s, _LOAD_MORE)
    stale = _first_guard(load_more)
    for token in ("loadToken == token", "!Task.isCancelled", "selectedTab?.scope == scope"):
        assert token in stale, f"a stale page run sets the new feed's paging flag (no `{token}`)"
    _in_order(load_more, _STALE_RUN, "isLoadingMore = true", "loadMoreFailure = nil")
    window = _fn(s, _ENRICH_WINDOW)
    assert _STALE_RUN in window, "a stale window batch takes the new feed's rows and its `isEnriching`"
    _in_order(window, _STALE_RUN, "enrichmentWindowIDs(around: index)", "isEnriching = true")
    assert "defer { if loadToken == token { isEnriching = false } }" in window, (
        "a stale window batch clears the new feed's `isEnriching` — two batches send the same rows"
    )
    assert not re.search(r"defer \{ isEnriching = false \}", window), (
        "a stale window batch clears the new feed's `isEnriching` — two batches send the same rows"
    )


# ── 19. A batch that threw is unsent again; a degraded answer stays sent (review round 3) ─

def _check_thrown_batch_is_unsent(s):
    """ios-updates-hidden-attempt-never-retried: a hidden row was marked sent BEFORE its request and
    a thrown request (offline, timeout, 5xx, 429 — maybe never billed) read like a degraded answer,
    so the rows stayed out for the whole load and "Keep looking" only paged on."""
    vm = _vm(s)
    outcome = _block(vm, _OUTCOME)
    for case in ("case merged(Int, bare: Set<String>)", "case failed", "case dropped"):
        assert case in outcome, f"the enrichment outcome lost `{case}`"
    count = _block_at(outcome, _idx(outcome, "var mergedCount: Int"))
    assert "if case .merged(let count, _) = self { return count }" in count and "return 0" in count, (
        "mergedCount no longer reads the merged count — a scored batch reads as one that scored none"
    )
    request = _fn(s, _REQUEST_ENRICH)
    signature = _norm(vm[_idx(vm, _REQUEST_ENRICH):vm.index("{", _idx(vm, _REQUEST_ENRICH))])
    assert signature.endswith("async -> EnrichOutcome"), (
        "requestEnrichment no longer tells a thrown request from a degraded answer"
    )
    catches = _catch_blocks(request)
    assert len(catches) == 1, "requestEnrichment's catch moved — this scan has drifted"
    catch = catches[0]
    assert "if appError.isCancellation || Task.isCancelled { return .dropped }" in catch, (
        "a cancellation (APIClient wraps it into a network error) reads as a thrown request"
    )
    assert ".merged(" not in catch, "a thrown request reads as a degraded answer — its rows are never re-sent"
    _in_order(catch, "return .dropped", "return .failed")
    stale = request[_idx(request, "guard loadToken == token, selectedTab?.scope == scope else"):]
    assert stale.split("\n", 1)[0].rstrip().endswith("{ return .dropped }"), (
        "an answer for a feed no longer on screen reads as merged or thrown"
    )

    score = _fn(s, _SCORE)
    unmark = "if case .failed = outcome, loadToken == token { hiddenEnrichAttempts.subtract(ids) }"
    assert unmark in score, (
        "a scoring batch that threw stays marked sent — its rows are never re-sent this load"
    )
    assert score.count("hiddenEnrichAttempts.subtract(") == 1, "a degraded answer is re-sent automatically"
    _in_order(score, "hiddenEnrichAttempts.formUnion(ids)", "await requestEnrichment(", unmark,
              "let scored = outcome.mergedCount", "guard scored > 0 else {")

    window = _fn(s, _ENRICH_WINDOW)
    after = window[_idx(window, "let outcome = await requestEnrichment("):]
    assert _WINDOW_END in after, "a window batch that threw gives back the rows of a NEWER load"
    _in_order(window, "let sentBefore = hiddenEnrichAttempts", "enrichmentWindowIDs(around: index)",
              "let markedNow = hiddenEnrichAttempts.subtracting(sentBefore)",
              "let outcome = await requestEnrichment(", _WINDOW_END, "if case .failed = outcome {")
    failed = _block_at(after, _idx(after, "if case .failed = outcome {"))
    assert "hiddenEnrichAttempts.subtract(markedNow)" in failed, (
        "a window batch that threw keeps its hidden rows marked sent"
    )
    assert window.count("hiddenEnrichAttempts.subtract(") == 1, "a degraded answer is re-sent automatically"


# ── 20. An aged merge that changed the rows gives the footer a new identity (round 4) ──

def _check_aged_merge_reasks(s):
    """r4-ios-updates-aged-merge-stuck-spinner: a sentiment filter over a list that had ended,
    an aged refresh prepending rows nobody scored — the footer turned `.end` → `.more` with the
    same `.id`, so its `onAppear` never fired again, and nothing else asked."""
    vm = _vm(s)
    assert re.search(r"private func mergeNewestPage\(_ response: UpdatesFeedResponse\)\s*->\s*Bool\s*\{", vm), (
        "mergeNewestPage no longer says whether it changed the rows — the footer's identity cannot follow them"
    )
    merge = _fn(s, _MERGE_NEWEST)
    assert "guard page.contains(where: { $0.isEnrichable }) else { return false }" in merge, (
        "a degraded page (placeholders only) reports a change it did not make"
    )
    overlap_at = _idx(merge, "if overlaps {")
    overlap = _block_at(merge, overlap_at)
    _in_order(overlap, "guard !fresh.isEmpty else { return false }",
              "allNewsArticles = merged.sorted { $0.publishedAt > $1.publishedAt }")
    assert re.search(r"allNewsArticles = merged\.sorted \{[^\n]*\}\s*return true\s*\}$", overlap), (
        "stories prepended by the merge report no change — the footer keeps its identity over unscored rows"
    )
    replace_at = merge.index("else", merge.index("{", overlap_at) + len(overlap))
    replaced = _block_at(merge, replace_at)
    assert re.search(r"allNewsArticles = page\n.*\breturn true\s*\}$", replaced, re.S), (
        "a replaced list reports no change — the footer keeps its identity over unscored rows"
    )
    aged = _fn(s, _AGED)
    assert _AGED_BUMP in aged, (
        "an aged merge that changed the rows keeps the footer's identity — `.end` turns into a `.more` "
        "spinner forever, with nothing asking"
    )
    assert aged.count("mergeNewestPage(") == 1, "refreshAgedFeed merges twice — this scan has drifted"
    _in_order(aged, _AGED_GUARD, _AGED_BUMP, "feedCache[scope] = (allNewsArticles,")
    for paid in ("startPaging(", "loadMoreIfNeeded(", "startEnrichment(", "startWindowEnrichment(",
                 "startPostPaintWork(", "scoreUnratedRows(", "enrichVisibleWindow("):
        assert paid not in aged, (
            f"refreshAgedFeed calls `{paid}` itself — a footer off screen pays for a page or a scoring "
            "batch; the new identity asks only when the reader is there"
        )
    fid = re.search(r"var timelineFooterID: String \{([^\n]*)\}", vm)
    assert fid and "pageGeneration" in fid.group(1), "the footer's identity no longer carries the page generation"
    for flips in ("hiddenRowsAwaitScore", "unratedHiddenRows", "hiddenEnrichAttempts"):
        assert flips not in fid.group(1), (
            f"the footer's identity carries `{flips}` — it flips while a window batch is out and re-fires "
            "`onAppear` mid-flight"
        )


# ── 21. A page 0 of placeholders is not the end of the feed (round 4) ────────────────

def _check_placeholder_page_zero_offers_reload(s):
    """r4-backend-market-page0-readonly-reads-as-end: two failed page-0 reads → the server's
    read-only page (`raw_0`…, has_more=false) → "No older stories" with no Retry, restored by
    every tab revisit from `feedCache`.

    r5-ios-updates-4: the test is POSITIVE — every row carries a server placeholder id
    (`NewsArticle.isServerPlaceholder`: empty, `temp_`, `raw_`). The negative form (no row
    `isEnrichable`) also caught the Store-screenshot fixture's `sample_` rows (a healthy page,
    has_more=false), whose footer then read "Couldn't load older stories. Retry" over marketing
    data instead of "No older stories"."""
    vm = _vm(s)
    test = _norm(_block(vm, _PLACEHOLDERS))
    assert "!allNewsArticles.isEmpty" in test, "an empty feed reads as a degraded page 0"
    assert _POSITIVE_PLACEHOLDERS in test, (
        "the placeholder test is not positive (every row `isServerPlaceholder`) — the `sample_` fixture "
        "feed reads as a degraded page 0"
    )
    assert "isEnrichable" not in test, (
        "the placeholder test reads `isEnrichable` — the `sample_` fixture feed reads as a degraded page 0"
    )
    article = _block(s["models"], _NEWS_ARTICLE)
    ids = _norm(_block(article, _SERVER_PLACEHOLDER))
    for prefix, why in (("apiId.isEmpty", "a row with no id"),
                        ('apiId.hasPrefix("temp_")', "a cold page whose cache write failed"),
                        ('apiId.hasPrefix("raw_")', "the read-only page")):
        assert prefix in ids, f"`isServerPlaceholder` no longer names {why} (`{prefix}`)"
    assert "sample_" not in ids, (
        "`isServerPlaceholder` names the `sample_` fixture rows — the sample feed reads as a degraded page 0"
    )
    assert not re.search(r"\bfeedRowsArePlaceholders\s*=(?!=)", vm), (
        "the placeholder state is stored as a flag — a tab revisit restored from `feedCache` resurrects "
        "\"No older stories\""
    )
    state = _fn(s, _FOOTER_STATE)
    assert _PLACEHOLDER_RETURN in state, (
        "a degraded page 0 (has_more=false) reads as the end — \"No older stories\" with no Retry"
    )
    _in_order(state, "if isLoading || isLoadingMore { return .loading }", _PLACEHOLDER_RETURN,
              "if walkGoesOn {", "return groupedNews.isEmpty ? .hidden : .end")
    empty = _block_at(state, _idx(state, "if groupedNews.isEmpty {"))
    assert "|| feedRowsArePlaceholders" in _norm(_first_guard(empty)), (
        "a filter that hides every placeholder row hides the retry too"
    )
    fbody = _footer_body(s)
    case = fbody[_idx(fbody, "case .firstPageUnavailable:"):_idx(fbody, "case .end:")]
    assert "onRetry: onReload" in case and "onRetry: onRetry" not in case, (
        "the placeholder footer's Retry walks deeper pages — an offset counted over placeholders maps to no row"
    )
    row = _block(_view(s), _FOOTER_ROW)
    assert _RELOAD in _norm(row), "the placeholder footer's Retry no longer reloads page 0"
    reload = _block_at(row, _idx(row, "onReload:"))
    for walk in ("retryLoadMore", "loadMoreIfNeeded", "startPaging"):
        assert walk not in reload, "the placeholder footer's Retry no longer reloads page 0"
    # The merge's own test stays `isEnrichable` (REAL server ids only): a placeholder page never
    # replaces or joins the list.
    merge = _fn(s, _MERGE_NEWEST)
    assert "guard page.contains(where: { $0.isEnrichable }) else { return false }" in merge


# ── 22. No deep page ever leaves over a placeholder page 0 (round 5) ─────────────────

def _check_no_deep_page_over_placeholders(s):
    """r5-ios-updates-1: a cold ticker page whose cache write failed is 50 `temp_` rows with
    has_more=TRUE. The footer drew `.firstPageUnavailable`, but its `onAppear` (and the near-end
    rows) still started a page at offset 50 over the placeholders; that page's 503 turned the
    footer into `.failed`, whose Retry asked offset 50 again — the page-0 reload never appeared.
    `startPaging` (and, as a backstop, the run itself) now refuses over placeholders."""
    start = _fn(s, _START_PAGING)
    assert _NO_PLACEHOLDER_PAGE in start, (
        "startPaging starts a deep page over a placeholder page 0 — an offset counted over `temp_` rows "
        "maps to no row, and its failure hides the page-0 reload"
    )
    first = _first_guard(start)
    assert "loadToken == token" in first and "selectedTab?.scope == scope" in first, (
        "startPaging's token/scope guard moved — this scan has drifted"
    )
    _in_order(start, first, _NO_PLACEHOLDER_PAGE, _START_WALK, "if automatic, pagingPaused",
              "pagingTask = Task")
    load_more = _fn(s, _LOAD_MORE)
    walk = load_more[_idx(load_more, "|| hiddenRowsAwaitScore,") :]
    walk = walk[: walk.index(" else {")]
    assert "!feedRowsArePlaceholders" in walk, (
        "a page run starts over a placeholder page 0 — the backstop of startPaging's guard is gone"
    )
    _in_order(load_more, _STALE_RUN, "!feedRowsArePlaceholders", "isLoadingMore = true",
              "endpoint: .getUpdatesFeed(")
    # The placeholder state stays derived from the rows: a page run is refused for as long as they
    # are on screen, and comes back on its own when a healthy page 0 replaces them.
    assert not re.search(r"\bfeedRowsArePlaceholders\s*=(?!=)", _vm(s)), (
        "the placeholder state is stored as a flag — paging stays refused over a healthy page"
    )


# ── 23. A list the aged refresh replaced starts its walk afresh (round 5) ─────────────

def _check_replaced_list_restarts_paging(s):
    """r5-ios-updates-2: the aged refresh's page 0 that shares no story with the list replaces
    it, but kept the old list's `pagingPaused` / `loadMoreFailure` / `fruitlessAutoPages`: the
    bumped footer read "No matching stories in the last few pages" (or Retry) over a page 0 that
    was never walked, and its automatic ask returned on that stale state. Only the REPLACE branch
    resets: a prepend continues the same walk."""
    merge = _fn(s, _MERGE_NEWEST)
    overlap_at = _idx(merge, "if overlaps {")
    overlap = _block_at(merge, overlap_at)
    replace_at = merge.index("else", merge.index("{", overlap_at) + len(overlap))
    replaced = _block_at(merge, replace_at)
    assert "resetPagingProgress()" in replaced, (
        "a replaced list keeps the old list's paused walk / failed page — its footer and automatic ask "
        "stay on `.paused` / `.failed` over a page 0 nobody walked"
    )
    _in_order(replaced, "allNewsArticles = page", "loadedOffset = dtos.count",
              "hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)", "resetPagingProgress()",
              "return true")
    assert "resetPagingProgress()" not in overlap, (
        "a prepend resets the walk — the same list's pause or failure is forgotten"
    )
    assert merge.count("resetPagingProgress()") == 1, (
        "mergeNewestPage resets the walk outside the replace branch — a prepend forgets the list's pause"
    )
    reset = _norm(_fn(s, _RESET))
    for token in ("loadMoreFailure = nil", "pagingPaused = false", "fruitlessAutoPages = 0"):
        assert token in reset, f"resetPagingProgress no longer clears `{token.split(' ')[0]}` — a replaced list keeps it"


# ── 24. The window stops re-sending a row the server keeps answering bare (round 5) ───

def _check_window_declines_rows_answered_bare(s):
    """r5-contract-enrich-1: a row the server holds (struck twice, or refused) is answered bare
    at once with no model call, and the visible window re-sent it on EVERY scroll pass — each POST
    spending the account's shared 60/min bucket that page 0, deep pages and reports also use. One
    strike per sent row an ANSWERED pass gave no summary — carried back bare or left out (review
    #6: a held PAIR sent together was never struck, and a row the cleanup deleted came back in
    no answer at all) — two strikes (separate passes) decline it for a few minutes (so a row
    struck during a brief model outage is asked again), in both branches of the window; a tap
    stays ungated; never in `feedCache`."""
    vm = _vm(s)
    flat = _norm(vm)
    assert "private var windowEnrichStrikes: [String: Int] = [:]" in flat, "the window keeps no strikes"
    assert "private var windowEnrichDeclined: [String: Date] = [:]" in flat, "the window keeps no declined rows"
    threshold = _int_constant(vm, "windowEnrichStrikesToDecline")
    assert threshold == 2, (
        "a row is declined after a number of bare answers other than two — one bare answer can come "
        "from a degraded answer that passes"
    )
    expiry = _int_constant(vm, "windowEnrichDeclineSeconds")
    assert expiry is not None and 60 <= expiry <= 1800, (
        "a declined row is never asked again this load (or at once) — a row struck while the model "
        "was briefly down would stay bare until a pull"
    )
    cooldown = _int_constant(vm, "windowEnrichCooldownSeconds")
    assert cooldown is not None and 30 < cooldown < expiry, (
        "the cool-down after a first strike is not longer than the server's 30 s model quota "
        "circuit (and shorter than a decline) — one outage burst of sub-second passes strikes a "
        "row twice and declines it (review #7)"
    )
    outcome = _norm(_block(vm, _OUTCOME))
    assert "case merged(Int, bare: Set<String>)" in outcome, "the enrichment outcome no longer says which rows came back bare"

    request = _fn(s, _REQUEST_ENRICH)
    assert "let bare = Self.bareEnrichedIDs(in: response, sent: ids)" in request and _MERGED_RETURN in request, (
        "requestEnrichment no longer returns which sent rows came back bare"
    )
    _in_order(request, "guard loadToken == token, selectedTab?.scope == scope else { return .dropped }",
              "let merged = mergeEnrichment(response, scope: scope)", "let bare = Self.bareEnrichedIDs(",
              _MERGED_RETURN)
    # Pinned whole, log wording free (review #12): a `guard merged > 0 else { return .merged(0,
    # bare: []) }` before the bare read struck nothing for a degraded answer, and a `try?` request
    # read a thrown batch (offline, 429) as an answered empty one that strikes every sent row.
    assert _LOG_CALL.sub("LOG", _norm(request)) == _REQUEST_BODY, (
        "requestEnrichment's body changed — re-check that a thrown batch never reads as an answer "
        "and every answered batch reports all its bare rows (review #12), then extend this pin"
    )
    bare = _norm(_block(vm, _BARE_IDS))
    # Pinned whole (review #7): a token scan passed with a line that put the left-out rows back
    # into `summarised`. Changing this body on purpose means changing this pin on purpose.
    assert bare == _BARE_IDS_BODY, (
        "the struck set is not exactly the sent rows minus the summarised ones: a sent row the "
        "answer left out takes no strike — a row the server no longer has (the cleanup deleted it) "
        "is re-sent on every pass (review #6) — or rows nobody sent, or summarised rows, take one"
    )

    window = _fn(s, _ENRICH_WINDOW)
    assert _STRIKE_IF in window, (
        "the window strikes on a pass that was not ANSWERED for this load (a thrown, dropped or stale "
        "batch), or only on some answered passes — held rows sent together are never declined and "
        "re-sent on every pass (review #6)"
    )
    _in_order(window, "let outcome = await requestEnrichment(", _STRIKE_IF, _WINDOW_END)
    # Pinned whole (review #7): a re-gate INSIDE the block passed the header check and brought
    # back "a held pair sent together is never struck".
    assert _norm(_block_at(window, _idx(window, _STRIKE_IF))) == "{ " + _STRIKE_CALL + " }", (
        "the window strikes only on some answered passes — held rows sent together are never "
        "declined and re-sent on every pass (review #6)"
    )
    assert vm.count("strikeBareWindowRows(") == 2, (
        "rows are struck outside the window pass (a tap or a scoring batch) — this scan has drifted"
    )
    strike = _norm(_fn(s, _STRIKE))
    for token in ("let strikes = windowEnrichStrikes[id, default: 0] + 1", "windowEnrichStrikes[id] = strikes",
                  "if strikes >= windowEnrichStrikesToDecline {",
                  "windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichDeclineSeconds)",
                  "for id in bare where (windowEnrichDeclined[id] ?? .distantPast) <= now {"):
        assert token in strike, f"the strike rule changed (`{token}`) — a row is declined on one bare answer, or never"
    # EVERY first strike cools down (review #8): during an outage the server still answers the
    # rows it summarised earlier, so a gate on "the answer summarised nothing" let a mixed
    # outage answer strike the rest twice in one burst and decline them for 5 minutes.
    assert ("} else { windowEnrichDeclined[id] = "
            "now.addingTimeInterval(windowEnrichCooldownSeconds) }") in strike, (
        "a first strike no longer cools the row down (or only some do) — one outage burst of "
        "sub-second passes strikes a row twice and declines it (reviews #7, #8)"
    )
    assert "windowEnrichStrikes[id] = nil" in strike, (
        "a declined row keeps its strikes — once its decline ends ONE bare answer declines it again"
    )
    assert "Self.log.info(" in strike, "a row declined for the load leaves no log line"

    ids = _fn(s, _WINDOW_IDS)
    assert _DECLINED_NOW in ids, "the window reads declines that have ended (or none) — a row is out for the load"
    visible_at = _idx(ids, "guard !effective.sentiments.isEmpty else")
    visible = _block_at(ids, visible_at)
    assert "!declined.contains($0.apiId)" in visible, (
        "the visible window re-sends a row the server answered bare twice — every scroll pass spends the "
        "shared request bucket"
    )
    hidden = ids[ids.index(visible, visible_at) + len(visible):]
    assert "!declined.contains(article.apiId)" in hidden, (
        "the sentiment-filter window re-sends a SHOWN row the server answered bare twice"
    )
    # Review #9: the read side, pinned whole. A substring scan passed with a cooling row exempted
    # (`|| windowEnrichStrikes[id] == 1`), which re-sends it inside the outage it is cooling for;
    # review #10: and with a fallback appended to the pinned filter, or a `declined` shadowed.
    assert _norm(visible) == _VISIBLE_WINDOW_BODY, (
        "the visible window's row pick changed — a row that is declined or cooling can be sent "
        "(re-check that every row it returns passes `!declined.contains`)"
    )
    assert ("guard !article.aiProcessed, article.isEnrichable, !declined.contains(article.apiId), "
            "sourceOnly.matches(article) else { return false }") in _norm(hidden), (
        "the sentiment-filter window sends a row that is declined or cooling (a guard exemption)"
    )
    picked_tail = hidden[_idx(hidden, "let picked: [NewsArticle]"):]
    assert re.findall(r"\breturn\b[^\n]*", picked_tail) == [
        "return false }",
        "return effective.matches(article) || !attempted.contains(article.apiId)",
        "return picked.map { $0.apiId }",
    ], "the sentiment-filter window returns more than the rows its guard picked — a declined row can be sent"
    assert len(re.findall(r"\bdeclined\b", ids)) == 3, (
        "`declined` is bound again (or read again) in the window's row pick — a shadowed set lets "
        "a declined or cooling row through"
    )
    assert _norm(hidden) == _HIDDEN_WINDOW_BODY, (
        "the sentiment-filter window's row pick changed — a row that is declined or cooling can be "
        "sent (re-check that every row it returns passes `!declined.contains`) (review #11)"
    )

    tap = _fn(s, _TAP)
    score = _fn(s, _SCORE)
    for token in ("windowEnrichDeclined", "windowEnrichStrikes", "strikeBareWindowRows("):
        assert token not in tap, f"a tap is gated by the window's declined rows (`{token}`) — a tap is intent"
        assert token not in score, f"the scoring batches read the window's strikes (`{token}`) — this scan has drifted"
    # Review #12: the batch sends are the declaration plus three calls — scoring, the window, a
    # tap — and nothing on the window's path calls the (ungated) tap.
    sends = {header: len(re.findall(r"\brequestEnrichment\(", _fn(s, header))) for header in (_SCORE, _ENRICH_WINDOW, _TAP)}
    assert len(re.findall(r"\brequestEnrichment\(", vm)) == 4 and sends == {_SCORE: 1, _ENRICH_WINDOW: 1, _TAP: 1}, (
        f"requestEnrichment is called from somewhere other than the scoring, the window and a tap "
        f"({sends}) — a window pass can send a declined or cooling row"
    )
    assert len(re.findall(r"\bsummarizeArticle\(", vm)) == 1, (
        "the tap path (`summarizeArticle`, which ignores the declined rows) is called from inside the "
        "view model — a scroll pass can send a declined or cooling row through it"
    )

    resets = (vm.count("hiddenEnrichAttempts.removeAll()"), vm.count("windowEnrichStrikes.removeAll()"),
              vm.count("windowEnrichDeclined.removeAll()"))
    assert resets[0] == resets[1] == resets[2], (
        f"the strikes / declined rows are not reset wherever `hiddenEnrichAttempts` is {resets} — a row "
        "declined for one load stays declined in the next"
    )
    for header, what in ((_LOAD_FEED, "a new load or chip"), (_IDENTITY, "a sign-out or account switch")):
        body = _fn(s, header)
        for token in ("windowEnrichStrikes.removeAll()", "windowEnrichDeclined.removeAll()"):
            assert token in body, f"{what} keeps the window's declined rows (`{token}`)"
    feed = _fn(s, _LOAD_FEED)
    _in_order(feed, "windowEnrichDeclined.removeAll()", _CACHED)
    _in_order(feed, "windowEnrichStrikes.removeAll()", _CACHED)
    # Review #11: the three resets run together and unconditionally — a reset wrapped in `if force`
    # keeps one load's declines in the next, and strikes kept across a cached chip paint decline a
    # row on its first bare answer in the new load.
    for header in (_LOAD_FEED, _IDENTITY):
        body = _fn(s, header)
        before = body[:body.index("hiddenEnrichAttempts.removeAll()")] if "hiddenEnrichAttempts.removeAll()" in body else "{{"
        assert _RESET_TRIPLE in _norm(body) and before.count("{") - before.count("}") == 1, (
            f"the window's strikes / declined rows are not reset together with `hiddenEnrichAttempts` "
            f"in {header!r} (a conditional or split reset)"
        )
    for header, neighbours in ((_LOAD_FEED, "isEnriching = false {} resetPagingProgress()"),
                               (_IDENTITY, "isEnriching = false {} summarizingIDs.removeAll()")):
        assert neighbours.format(_RESET_TRIPLE) in _norm(_fn(s, header)), (
            f"the reset triple in {header!r} moved (into a `defer`, a branch or a closure?) — a new "
            "load must start with no strikes and no declined rows (review #12)"
        )
    for line in vm.splitlines():
        if "feedCache" in line:
            assert "windowEnrichDeclined" not in line and "windowEnrichStrikes" not in line, (
                "the window's declined rows are kept in `feedCache`"
            )
    # Every MENTION of the strikes and the decline / cool-down dates is on an allow-list: the
    # strike function's six lines, the window pick's one read, the declarations and exactly one
    # full reset in `loadFeed` and one in `handleIdentityChange`. Listing write syntaxes missed
    # `+= 1`, `removeAll(keepingCapacity:)`, `[id]? =`, an inout helper (review #10): a strike
    # counted twice in one pass, a thrown batch striking, or a cooling row un-cooled and re-sent
    # inside the outage it is cooling for.
    whole = s["vm"]
    strike_raw = _block(whole, _STRIKE)
    ids_raw = _block(whole, _WINDOW_IDS)
    rest = whole.replace(strike_raw, "", 1).replace(ids_raw, "", 1)

    def mentions(src, name):
        return [_norm(line) for line in src.splitlines() if re.search(rf"\b{name}\b", line)]

    assert mentions(strike_raw, "windowEnrichDeclined") + mentions(strike_raw, "windowEnrichStrikes") \
        == _STRIKE_MENTIONS, (
        "the strike function reads or writes the strikes / declined rows differently — re-check that "
        "every first strike cools, the second declines, and a declined row starts from no strikes"
    )
    for where, body in (("the strike function", strike_raw), ("the window's row pick", ids_raw)):
        nows = [_norm(m) for m in re.findall(r"[^\n]*\bnow\s*=(?!=)[^\n]*", body)]
        assert len(nows) == 1 and re.fullmatch(r"let now = (Date\(\)|Date\.now)", nows[0]), (
            f"{where} reads a shifted clock ({nows}) — a cooling row's date is past at once, so it "
            "is sent again (or stored already past)"
        )
    strike_flat = _norm(strike_raw)
    assert strike_flat[: strike_flat.index(_STRIKE_GUARD) + len(_STRIKE_GUARD)] == _STRIKE_BODY, (
        "the strike function's body changed — re-check that every bare row of an answered pass "
        "is struck (rows sent together included, review #6), the first strike cools and the "
        "second declines (review #11)"
    )
    window = _block(whole, _ENRICH_WINDOW)
    assert re.search(r"(?m)^\s*let ids = enrichmentWindowIDs\(around: index\)\s*$", window) \
        and len(re.findall(r"\bids\s*(?:=|\+=)(?!=)", window)) == 1 and "var ids" not in window \
        and re.findall(r"\brequestEnrichment\([^)]*", window) == [
            'requestEnrichment(ids: ids, scope: scope, token: token, source: "window"'], (
        "the window's batch is not exactly the row pick's ids — rows from another source skip "
        "the declined filter (review #11)"
    )
    assert len(re.findall(r"\bstrikeBareWindowRows\b", whole)) == 2, (
        "the strike function is reached from somewhere other than the answered window pass "
        "(a wrapper or a function value) — a thrown batch can strike"
    )
    assert mentions(ids_raw, "windowEnrichDeclined") == [_DECLINED_NOW] and not mentions(ids_raw, "windowEnrichStrikes"), (
        "the window's row pick reads the strikes / declined rows other than through `declined` — a "
        "cooling row (one strike) can be sent again"
    )
    for name, decl in (("windowEnrichDeclined", "private var windowEnrichDeclined: [String: Date] = [:]"),
                       ("windowEnrichStrikes", "private var windowEnrichStrikes: [String: Int] = [:]")):
        found = mentions(rest, name)
        assert found == [decl, f"{name}.removeAll()", f"{name}.removeAll()"], (
            f"`{name}` is mentioned outside the strike function, the window's row pick and the two "
            f"resets: {found} — a strike can be counted twice in one pass (or by a thrown batch), or a "
            f"cooling / declined row un-cooled and sent again; re-check, then extend this allow-list"
        )
        for header in (_LOAD_FEED, _IDENTITY):
            assert _fn(s, header).count(f"{name}.removeAll()") == 1, (
                f"`{name}` is not reset exactly once in {header!r}"
            )
    # Review #12: the lines ahead of the sentiment split too — an early `return` for a stale
    # index there sent the tail rows with no declined filter.
    assert _norm(_fn(s, _WINDOW_IDS)) == ("{ let visible = newsArticles let effective = effectiveFilterOptions "
                          f"let now = Date() {_DECLINED_NOW} guard !effective.sentiments.isEmpty else "
                          f"{_VISIBLE_WINDOW_BODY} {_HIDDEN_WINDOW_BODY}"), (
        "enrichmentWindowIDs changed ahead of its two row picks — a row can be returned that never "
        "passed `!declined.contains` (review #12)"
    )
    # Review #13: the window pass whole — `if case .merged(0, _) = outcome, ids.count > 1 { return }`
    # one line above the pinned strike block skipped the strike for a held pair (review #6 again).
    assert _norm(_fn(s, _ENRICH_WINDOW)) == _WINDOW_BODY, (
        "enrichVisibleWindow changed — re-check that every answered window pass strikes its bare "
        "rows, a thrown one strikes nothing and gives its rows back (review #13), then extend this pin"
    )
    assert _norm(_block(vm, _OUTCOME)) == _OUTCOME_BODY, (
        "EnrichOutcome changed — a helper on it can turn a thrown batch into an answered one "
        "(review #13); re-check, then extend this pin"
    )
    # Review #13: the sends counted over the WHOLE file (an extension sits outside the class
    # block) and by name (a spaced call or a function value escapes `requestEnrichment(`).
    whole_vm = s["vm"]
    assert (len(re.findall(r"\brequestEnrichment\b", whole_vm)), whole_vm.count(".enrichUpdatesNews("),
            _fn(s, _REQUEST_ENRICH).count(".enrichUpdatesNews("),
            len(re.findall(r"\bsummarizeArticle\b", whole_vm))) == (4, 1, 1, 1), (
        "the batch send (requestEnrichment / .enrichUpdatesNews / the tap path) is reached from "
        "somewhere new in UpdatesViewModel.swift — a window pass can send a declined row (review #13)"
    )
    # ...and from the view: the tap path only from a card's summary request, the row's appear
    # only reports the index (review #13: an `.onAppear` tap re-sends held rows every scroll).
    view = s["view"]
    assert re.findall(r"[^\n]*\bsummarizeArticle\b[^\n]*", view) == [
        "                            onRequestSummary: { viewModel.summarizeArticle(article) },"], (
        "UpdatesView reaches the tap path (summarizeArticle, which ignores the declined rows) from "
        "somewhere other than a card's summary request (review #13)"
    )
    assert re.findall(r"[^\n]*\barticleDidAppear\b[^\n]*", view) == [
        "                        .onAppear { viewModel.articleDidAppear(article) }"], (
        "a row's appear does more than report its index (review #13)"
    )
    # Review #15: the view touches the row's summary request only to hand it the tap path — a
    # helper on TimelineRow here (or a stored row's `.task`) can call it on appear.
    assert re.findall(r"[^\n]*\bonRequestSummary\b[^\n]*", _drop_previews(view)) == [
        "                            onRequestSummary: { viewModel.summarizeArticle(article) },"], (
        "UpdatesView uses a row's summary request for more than handing it the tap path (review #15)"
    )
    # Review #14: ...and the card fires that request only from its own tap. The row hands the
    # closure through untouched; the card holds ONE call, inside its Button's action — never
    # from an `.onAppear` / `.task` (an auto-retry there re-sends a held row with no limit).
    assert re.findall(r"[^\n]*\bonRequestSummary\b[^\n]*", _drop_previews(s["row"])) == [
        "    var onRequestSummary: (() -> Void)?",
        "                onRequestSummary: onRequestSummary"], (
        "TimelineRow does more with the summary request than hand it to its card (review #14)"
    )
    card = _drop_previews(s["card"])
    assert re.findall(r"[^\n]*\bonRequestSummary\b[^\n]*", card) == [
        "    var onRequestSummary: (() -> Void)?",
        "        isExpandableStyle && !hasExpandableContent && onRequestSummary != nil",
        "                onRequestSummary?()"], (
        "NewsCardView fires the summary request from somewhere other than its tap (review #14)"
    )
    card_tap = "    var body: some View {\n        Button(action: {"
    assert card.count(card_tap) == 1 and _norm(_block_at(card, card.index(card_tap) + len("    var body: some View {"))) == (
        "{ if isExpandableStyle && hasExpandableContent { withAnimation(.easeInOut(duration: 0.25)) "
        "{ isExpanded.toggle() } } else if canSummarizeOnTap { if !isExpanded { withAnimation("
        ".easeInOut(duration: 0.25)) { isExpanded = true } } onRequestSummary?() } else { onTap?() } }"), (
        "NewsCardView's tap action changed — re-check that the summary request still fires only "
        "on a tap of an un-enriched card (review #14), then extend this pin"
    )


GUARDS: dict[str, Callable[[dict[str, str]], None]] = {
    "sentiment_enrich_hidden_rows": _check_sentiment_enrich_hidden_rows,
    "paging_chains_bounded": _check_paging_chains_bounded,
    "paging_state_published_and_logged": _check_paging_state_published_and_logged,
    "footer_entry_points_gated": _check_footer_entry_points_gated,
    "footer_row_fixed_height": _check_footer_row_fixed_height,
    "paging_not_behind_enrichment": _check_paging_not_behind_enrichment,
    "kept_rows_keep_paging": _check_kept_rows_keep_paging,
    "regroup_on_day_change": _check_regroup_on_day_change,
    "window_follow_up_once": _check_window_follow_up_once,
    "formatters_follow_the_phone": _check_formatters_follow_the_phone,
    "end_vs_failure": _check_end_vs_failure,
    "tab_return_pages": _check_tab_return_pages,
    "refusal_offers_no_retry": _check_refusal_offers_no_retry,
    "offset_bound_gates_every_rearm": _check_offset_bound_gates_every_rearm,
    "footer_reasks_on_rearm": _check_footer_reasks_on_rearm,
    "sentiment_rounds_score_before_judging": _check_sentiment_rounds_score_before_judging,
    "short_feed_scores_hidden_rows": _check_short_feed_scores_hidden_rows,
    "stale_run_touches_nothing": _check_stale_run_touches_nothing,
    "thrown_batch_is_unsent": _check_thrown_batch_is_unsent,
    "aged_merge_reasks": _check_aged_merge_reasks,
    "placeholder_page_zero_offers_reload": _check_placeholder_page_zero_offers_reload,
    "no_deep_page_over_placeholders": _check_no_deep_page_over_placeholders,
    "replaced_list_restarts_paging": _check_replaced_list_restarts_paging,
    "window_declines_rows_answered_bare": _check_window_declines_rows_answered_bare,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_guard_holds_on_the_real_source(name):
    GUARDS[name](_sources())


# ── Mutations: each guard must fail on the bug it names ──────────────────────────────

def _sub(pattern: str, repl: str, flags: int = re.S) -> Callable[[str], str]:
    def mutate(src: str) -> str:
        out, n = re.subn(pattern, repl, src, count=1, flags=flags)
        assert n == 1, f"mutation pattern {pattern!r} did not match"
        return out
    return mutate


def _within(header: str, pattern: str, repl: str, flags: int = re.S) -> Callable[[str], str]:
    """Substitute ONCE inside the brace block of `header` (which must be unique)."""
    def mutate(src: str) -> str:
        assert src.count(header) == 1, f"mutation header {header!r} is not unique"
        start = src.find(header) + len(header)
        open_brace = src.find("{", start)
        block = _block_at(src, start)
        new_block, n = re.subn(pattern, repl, block, count=1, flags=flags)
        assert n == 1, f"mutation pattern {pattern!r} did not match inside {header!r}"
        return src[:open_brace] + new_block + src[open_brace + len(block):]
    return mutate


def _chain(*mutations: Callable[[str], str]) -> Callable[[str], str]:
    def mutate(src: str) -> str:
        for m in mutations:
            src = m(src)
        return src
    return mutate


_E = re.escape

MUTATIONS: list[tuple] = [
    # ── 1. sentiment filter ──
    ("hidden-from-visible", "sentiment_enrich_hidden_rows", "vm",
     _within(_WINDOW_IDS, _E("let all = allNewsArticles"), "let all = newsArticles"), "visible list again"),
    ("anchor-not-by-id", "sentiment_enrich_hidden_rows", "vm",
     _within(_WINDOW_IDS, _E("start = all.firstIndex(where: { $0.id == anchorID }) ?? 0"), "start = lowerRow"),
     "by id"),
    ("facet-kept", "sentiment_enrich_hidden_rows", "vm",
     _within(_WINDOW_IDS, r"sourceOnly\.sentiments = \[\]\n", ""), "can never pick"),
    ("hidden-resent", "sentiment_enrich_hidden_rows", "vm",
     _within(_WINDOW_IDS, r"hiddenEnrichAttempts\.formUnion\([^\n]*\n", ""), "re-sent on every pass"),
    ("attempts-survive-load", "sentiment_enrich_hidden_rows", "vm",
     _within(_LOAD_FEED, r"hiddenEnrichAttempts\.removeAll\(\)\n", ""), "not found"),
    ("footer-never-scores", "sentiment_enrich_hidden_rows", "vm",
     _within(_FOOTER_APPEAR, r"startWindowEnrichment\(", "_ = ("), "never scores its hidden rows"),
    ("window-unserialised", "sentiment_enrich_hidden_rows", "vm",
     _within(_ENRICH_WINDOW, r"guard !isEnriching else \{ return \}\n", ""), "not found"),
    # ── 2. chained paging ──
    ("chain-unbounded", "paging_chains_bounded", "vm",
     _within(_LOAD_MORE, r"rounds < maxChainedPages,\s*", ""), "unbounded"),
    ("chain-counts-appended", "paging_chains_bounded", "vm",
     _within(_LOAD_MORE, _E("let addedRows = newsArticles.count - visibleBefore"), "let addedRows = fresh.count"),
     "not found"),
    ("never-chains", "paging_chains_bounded", "vm",
     _within(_LOAD_MORE, _E("addedRows < prefetchThreshold"), "addedRows < 0"), "no longer chains"),
    ("empty-page-chains", "paging_chains_bounded", "vm",
     _within(_LOAD_MORE, _E("(pageRowCount ?? 0) > 0, "), ""), "same request again"),
    ("fruitless-never-pauses", "paging_chains_bounded", "vm",
     _within(_LOAD_MORE, r"pagingPaused = true\n", ""), "never pause"),
    ("cap-raised", "paging_chains_bounded", "vm",
     _sub(_E("private let maxChainedPages = 3"), "private let maxChainedPages = 30"), "cap moved"),
    ("flag-defer-dropped", "paging_chains_bounded", "vm",
     _within(_LOAD_MORE, r"defer \{ if loadToken == token \{ isLoadingMore = false \} \}\n", ""), "not found"),
    # ── 3. published + logged ──
    ("print-again", "paging_state_published_and_logged", "vm",
     _within(_LOAD_MORE, r"(Self\.log\.warning\()", 'print("x")\n                \\1'), "prints again"),
    ("message-public", "paging_state_published_and_logged", "vm",
     _within(_LOAD_MORE, _E(r"failed: \(appError.message)"), r"failed: \\(appError.message, privacy: .public)"),
     "logged public"),
    ("has-more-unpublished", "paging_state_published_and_logged", "vm",
     _sub(r"@Published private\(set\) var hasMorePages", "private var hasMorePages"), "not published"),
    ("failure-not-recorded", "paging_state_published_and_logged", "vm",
     _within(_LOAD_MORE, r"loadMoreFailure = \.retryable\n", ""), "not recorded"),
    ("generation-frozen", "paging_state_published_and_logged", "vm",
     _within(_LOAD_MORE, r"defer \{ if rounds > 0[^\n]*\n", ""), "identity no longer changes"),
    # ── 4. entry points ──
    ("footer-pages-snapshot", "footer_entry_points_gated", "vm",
     _within(_FOOTER_APPEAR, _E("snapshotSavedAt == nil, "), ""), "snapshot rows"),
    ("retry-on-hidden-tab", "footer_entry_points_gated", "vm",
     _within(_RETRY, _E("guard isTabActive, "), "guard "), "not found"),
    ("retry-keeps-pause", "footer_entry_points_gated", "vm",
     _within(_RETRY, r"resetPagingProgress\(\)\n", ""), "not found"),
    ("auto-ignores-failure", "footer_entry_points_gated", "vm",
     _within(_START_PAGING, r"if automatic, pagingPaused \|\| loadMoreFailure != nil \{ return \}\n", ""),
     "not found"),
    ("paging-untracked", "footer_entry_points_gated", "vm",
     _within(_START_PAGING, _E("pagingTask == nil "), "true "), "pagingTask == nil"),
    ("footer-under-gate", "footer_entry_points_gated", "vm",
     _within(_FOOTER_STATE, _E("guard snapshotSavedAt == nil, !requiresSignIn, "), "guard "), "account gate"),
    # ── 5. the footer row (view) ──
    ("footer-resizes", "footer_row_fixed_height", "view",
     _within(_FOOTER_STRUCT, r"\.frame\(height: height\)\n", ""), "ONE fixed frame"),
    ("footer-no-identity", "footer_row_fixed_height", "view",
     _sub(r"\.id\(viewModel\.timelineFooterID\)\n\s*", ""), ".id(viewModel.timelineFooterID)"),
    ("footer-no-trigger", "footer_row_fixed_height", "view",
     _sub(r"\.onAppear \{ viewModel\.timelineFooterDidAppear\(\) \}\n", ""), "timelineFooterDidAppear"),
    ("footer-in-rows-branch", "footer_row_fixed_height", "view",
     _chain(_sub(r"\n[ ]*timelineFooterRow\n", "\n"),
            _sub(r"(\n[ ]*newsSections\(\)\n)", r"\1                                    timelineFooterRow\n")),
     "inside the rows branch"),
    ("footer-identity-frozen", "footer_row_fixed_height", "vm",
     _sub(r'var timelineFooterID: String \{[^\n]*\}', 'var timelineFooterID: String { "footer" }'),
     "identity no longer changes"),
    # ── 6. paging before enrichment ──
    ("paging-awaits-enrichment", "paging_not_behind_enrichment", "vm",
     _within(_APPEAR, _E("self.startWindowEnrichment(around: idx, scope: scope, token: token)"),
             "await self.enrichVisibleWindow(around: idx, scope: scope, token: token)"), "awaits the paid enrichment"),
    ("enrichment-first", "paging_not_behind_enrichment", "vm",
     _within(_APPEAR, r"(if idx >= self\.newsArticles\.count - self\.prefetchThreshold \{.*?\n            \}\n)(.*?)"
                      r"(self\.startWindowEnrichment\([^\n]*\n)", r"\3\2\1"), "out of order"),
    ("window-task-survives-load", "paging_not_behind_enrichment", "vm",
     _within(_LOAD_FEED, r"windowEnrichTask\?\.cancel\(\)\n", ""), "not found"),
    ("paging-task-survives-identity", "paging_not_behind_enrichment", "vm",
     _within(_IDENTITY, r"pagingTask\?\.cancel\(\)\n", ""), "not found"),
    ("window-task-overlaps", "paging_not_behind_enrichment", "vm",
     _within(_START_WINDOW, _E("!isEnriching, "), ""), "no longer serialised"),
    # ── 7. kept rows keep their paging ──
    ("pull-fail-drops-paging", "kept_rows_keep_paging", "vm",
     _within(_LOAD_FEED, r"(expireSnapshotIfStale\(\)\s*)if let keptPaging \{.*?\}\n", r"\1"), "turns their paging off"),
    ("refusal-restores", "kept_rows_keep_paging", "vm",
     _within(_LOAD_FEED, r"(if keepsShownRows \{ dropShownRows\(\) \}\n)",
             r"\1                if let keptPaging { loadedOffset = keptPaging.offset }\n"), "rows it drops"),
    ("cancel-drops-paging", "kept_rows_keep_paging", "vm",
     _within(_LOAD_FEED, r"(if loadToken != token \{ return \}\s*)if let keptPaging \{.*?\}\n", r"\1"), "not found"),
    ("url-cancel-drops-paging", "kept_rows_keep_paging", "vm",
     _within(_LOAD_FEED, r"if appError\.isCancellation, let keptPaging \{.*?\}\n", ""), "not found"),
    ("captured-after-reset", "kept_rows_keep_paging", "vm",
     _within(_LOAD_FEED, _E("keepsShownRows ? (loadedOffset, hasMorePages) : nil"), "keepsShownRows ? (0, false) : nil"),
     "no longer captured"),
    ("merge-below-screen", "kept_rows_keep_paging", "vm",
     _within(_MERGE_NEWEST, _E("loadedOffset = max(dtos.count, allNewsArticles.count)"), "loadedOffset = dtos.count"),
     "below the rows on screen"),
    # ── 8. regroup ──
    ("quiet-merge-no-regroup", "regroup_on_day_change", "vm",
     _within(_MERGE_NEWEST, r"defer \{ applyFiltersAndGroup\(\) \}\n", ""), "not found"),
    ("day-not-recorded", "regroup_on_day_change", "vm",
     _within(_GROUP, r"groupedLocalDay = [^\n]*\n", ""), "not found"),
    ("regroups-hidden-snapshot", "regroup_on_day_change", "vm",
     _within(_REGROUP, r"guard isTabActive \|\| snapshotSavedAt == nil else \{ return \}\n", ""), "not found"),
    ("tab-return-no-regroup", "regroup_on_day_change", "vm",
     _within(_SET_ACTIVE, r"regroupIfLocalDayChanged\(\)\n", ""), "under TODAY"),
    ("foreground-no-regroup", "regroup_on_day_change", "view",
     _sub(r"(viewModel\.refreshFeedIfAged\(\)\n)\s*viewModel\.regroupIfLocalDayChanged\(\)\n", r"\1"), "not found"),
    # ── 9. follow-up ──
    ("follow-up-any-feed", "window_follow_up_once", "vm",
     _within(_FOLLOW_UP, _E("loadToken == token, "), ""), "loadToken == token"),
    ("follow-up-always", "window_follow_up_once", "vm",
     _within(_FOLLOW_UP, _E("!covered.contains(reached)"), "true"), "!covered.contains(reached)"),
    ("follow-up-loops", "window_follow_up_once", "vm",
     _within(_FOLLOW_UP, r"(await enrichVisibleWindow\(around: reached[^\n]*\n)", r"while true {\n\1}\n"),
     "it must run ONCE"),
    ("no-follow-up", "window_follow_up_once", "vm",
     _within(_START_WINDOW, r"await self\?\.followUpWindowIfMoved\([^\n]*\n", ""), "not found"),
    ("post-paint-no-follow-up", "window_follow_up_once", "vm",
     _within(_START_ENRICH, r"await self\?\.followUpWindowIfMoved\([^\n]*\n", ""), "not found"),
    # ── 10. formatters ──
    ("frozen-zone", "formatters_follow_the_phone", "models",
     _within(_FORMATTERS, r"f\.timeZone = \.autoupdatingCurrent\n", ""), "keeps the zone"),
    ("frozen-locale", "formatters_follow_the_phone", "models",
     _within(_FORMATTERS, r"(sectionDateFormatter.*?)f\.locale = \.autoupdatingCurrent\n", r"\1"),
     "keeps the locale"),
    ("forced-gregorian", "formatters_follow_the_phone", "models",
     _within(_FORMATTERS, r'(f\.dateFormat = "MMM d, yyyy"\n)', r"\1        f.calendar = Calendar(identifier: .gregorian)\n"),
     "pins Gregorian"),
    # ── 11. end vs failure ──
    ("failure-ends-feed", "end_vs_failure", "vm",
     _within(_LOAD_MORE, r"(loadMoreFailure = \.retryable\n)", r"\1                    hasMorePages = false\n"),
     "ends the feed"),
    ("missing-means-more", "end_vs_failure", "vm",
     _within(_PAGE_MAY_FOLLOW, _E("serverSaysMore == true"), "serverSaysMore != false"), "predates paging"),
    ("end-drawn-as-more", "end_vs_failure", "vm",
     _within(_FOOTER_STATE, _E("return groupedNews.isEmpty ? .hidden : .end"), "return .more"), "not found"),
    ("failure-not-drawn", "end_vs_failure", "vm",
     _within(_FOOTER_STATE, r"if let failure = loadMoreFailure \{[^\n]*\n", ""), "not found"),
    # ── 12. tab return ──
    ("return-no-page", "tab_return_pages", "vm",
     _within(_SET_ACTIVE, r"resumePagingOnReturn\(\)\n", ""), "never page on"),
    ("return-pages-anywhere", "tab_return_pages", "vm",
     _within(_RESUME, _E("lastAppearedIndex >= newsArticles.count - prefetchThreshold"), "true"),
     "only near the end"),
    # ── 13. refusal ──
    ("refusal-offers-retry", "refusal_offers_no_retry", "view",
     _within(_FOOTER_STRUCT, _E("onRetry: nil"), "onRetry: onRetry"), "refused before it leaves"),
    ("refusal-is-retryable", "refusal_offers_no_retry", "vm",
     _within(_LOAD_MORE, _E("loadMoreFailure = .signInRequired"), "loadMoreFailure = .retryable"),
     "recorded as retryable"),
    ("can-retry-always", "refusal_offers_no_retry", "vm",
     _within(_FOOTER_STATE, _E(".failed(canRetry: failure == .retryable)"), ".failed(canRetry: true)"),
     "kind of failure"),
    ("heal-not-wired", "refusal_offers_no_retry", "view",
     _sub(r"if status == \.authenticated \{ viewModel\.sessionDidHeal\(\) \}\n", ""), "session heals"),
    # ── 14. offset bound (UPD-2 / F2) ──
    ("rearm-ungated", "offset_bound_gates_every_rearm", "vm",
     _within(_MERGE_NEWEST,
             _E("if response.hasMore == true { hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset) }"),
             "if response.hasMore == true { hasMorePages = true }"), "without `pageMayFollow`"),
    ("cached-restore-ungated", "offset_bound_gates_every_rearm", "vm",
     _within(_LOAD_FEED, _E("hasMorePages = pageMayFollow(cached.hasMore, after: loadedOffset)"),
             "hasMorePages = cached.hasMore"), "without `pageMayFollow`"),
    ("kept-restore-ungated", "offset_bound_gates_every_rearm", "vm",
     _within(_LOAD_FEED, _E(_KEPT_REARM), "hasMorePages = keptPaging.hasMore"), "without `pageMayFollow`"),
    ("page-rearm-ungated", "offset_bound_gates_every_rearm", "vm",
     _within(_LOAD_MORE, _E("hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)"),
             "hasMorePages = response.hasMore ?? false"), "without `pageMayFollow`"),
    ("gate-ignores-offset", "offset_bound_gates_every_rearm", "vm",
     _within(_PAGE_MAY_FOLLOW, _E(" && offset <= maxFeedOffset"), ""), "no longer checks the offset bound"),
    ("bound-drifts", "offset_bound_gates_every_rearm", "vm",
     _sub(_E("private let maxFeedOffset = 500"), "private let maxFeedOffset = 550"), "drifted"),
    ("bound-gone", "offset_bound_gates_every_rearm", "vm",
     _sub(_E("private let maxFeedOffset = 500"), "private let maxFeedOffset = Int.max"), "bound is gone"),
    ("start-past-bound", "offset_bound_gates_every_rearm", "vm",
     _within(_START_PAGING, r"if hasMorePages, loadedOffset > maxFeedOffset \{.*?\n        \}\n", ""),
     "startPaging asks past"),
    ("start-past-bound-keeps-more", "offset_bound_gates_every_rearm", "vm",
     _within(_START_PAGING, r"(if hasMorePages, loadedOffset > maxFeedOffset \{\s*)hasMorePages = false\n", r"\1"),
     "nothing asking"),
    ("start-bound-after-walk", "offset_bound_gates_every_rearm", "vm",
     _within(_START_PAGING, r"(if hasMorePages, loadedOffset > maxFeedOffset \{.*?\n        \}\n)(.*?)"
                           r"(guard hasMorePages \|\| hiddenRowsAwaitScore else \{ return \}\n)", r"\3\2\1"),
     "out of order"),
    ("loop-past-bound", "offset_bound_gates_every_rearm", "vm",
     _within(_LOAD_MORE, _E("(hasMorePages && loadedOffset <= maxFeedOffset)"), "hasMorePages"),
     "page run starts past"),
    ("page-past-bound", "offset_bound_gates_every_rearm", "vm",
     _within(_LOAD_MORE, _E("if hasMorePages, loadedOffset <= maxFeedOffset, "), "if hasMorePages, "),
     "page is asked for past"),
    # ── 15. the footer asks again on a re-arm (UPD-1) ──
    ("rearm-same-identity", "footer_reasks_on_rearm", "vm",
     _sub(_E(r'.\(hasMorePages ? 1 : 0)"'), '"'), "keeps the footer's identity"),
    ("cached-paint-same-identity", "footer_reasks_on_rearm", "vm",
     _within(_LOAD_FEED, r"pageGeneration &\+= 1\n", ""), "same chip painted"),
    ("restart-drop-silent", "footer_reasks_on_rearm", "vm",
     _within(_LOAD_MORE, r"listRestarted = true\n", ""), "aged refresh's restart"),
    ("restart-not-bumped", "paging_state_published_and_logged", "vm",
     _within(_LOAD_MORE, _E("if rounds > 0 || listRestarted, "), "if rounds > 0, "), "identity no longer changes"),
    ("merge-pages-offscreen", "footer_reasks_on_rearm", "vm",
     _within(_MERGE_NEWEST, r"(defer \{ applyFiltersAndGroup\(\) \}\n)",
             r"\1        if let scope = selectedTab?.scope { startPaging(scope: scope, token: loadToken, automatic: true) }\n"),
     "pages on its own"),
    # ── 16. a sentiment filter scores before it judges (UPD-3) ──
    ("page-over-backlog", "sentiment_rounds_score_before_judging", "vm",
     _within(_LOAD_MORE, _E(", !hiddenRowsAwaitScore {"), " {"),
     "still wait for a score"),
    ("judged-before-scoring", "sentiment_rounds_score_before_judging", "vm",
     _within(_LOAD_MORE, r"await scoreUnratedRows\(scope: scope, token: token\)\n", ""), "before the rows it hides"),
    ("sentiment-chains", "sentiment_rounds_score_before_judging", "vm",
     _within(_LOAD_MORE, _E("guard !scoresHidden, "), "guard "), "chains pages AND"),
    ("scoring-cap-raised", "sentiment_rounds_score_before_judging", "vm",
     _sub(_E("private let maxScoringBatchesPerRound = 3"), "private let maxScoringBatchesPerRound = 30"),
     "scoring cap moved"),
    ("scoring-unbounded", "sentiment_rounds_score_before_judging", "vm",
     _within(_SCORE, _E("for _ in 0..<maxScoringBatchesPerRound {"), "while true {"), "unbounded"),
    ("scoring-hidden-tab", "sentiment_rounds_score_before_judging", "vm",
     _within(_SCORE, r", isTabActive\n(\s*else \{ return \})", r"\n\1"), "`isTabActive`"),
    ("scoring-doubles-window", "sentiment_rounds_score_before_judging", "vm",
     _within(_SCORE, r"_ = await windowEnrichTask\?\.value\n", ""), "paid twice"),
    ("scoring-resends", "sentiment_rounds_score_before_judging", "vm",
     _within(_SCORE, r"hiddenEnrichAttempts\.formUnion\(ids\)\n", ""), "paid for again every round"),
    ("scoring-ignores-outage", "sentiment_rounds_score_before_judging", "vm",
     _within(_SCORE, _E("guard scored > 0 else {"), "if scored < 0 {"), "batch after batch"),
    ("unrated-source-hidden", "sentiment_rounds_score_before_judging", "vm",
     _within(_UNRATED, r"\s*&& sourceOnly\.matches\(article\)", ""), "SOURCE filter hides"),
    ("unrated-resends", "sentiment_rounds_score_before_judging", "vm",
     _within(_UNRATED, _E("unsentOnly ? hiddenEnrichAttempts : []"), "[]"), "rows already sent"),
    ("merge-count-lost", "sentiment_rounds_score_before_judging", "vm",
     _within(_REQUEST_ENRICH, _E(_MERGED_RETURN), "return .merged(ids.count, bare: bare)"), "degraded batch"),
    ("retry-pages-only", "sentiment_rounds_score_before_judging", "vm",
     _within(_RETRY, r"startWindowEnrichment\(", "_ = ("), "only pages"),
    ("paused-ignores-unrated", "sentiment_rounds_score_before_judging", "vm",
     _within(_FOOTER_STATE, _E("return .paused(unratedRemain: !unratedHiddenRows(unsentOnly: false).isEmpty)"),
             "return .paused(unratedRemain: false)"), "no longer knows"),
    ("paused-claims-no-match", "sentiment_rounds_score_before_judging", "view",
     _within(_FOOTER_STRUCT, _E('"Some older stories don\'t have a sentiment yet."'),
             '"No matching stories in the last few pages."'), "says no story matched"),
    # ── 17. unscored rows keep the walk going at the end of the feed ──
    ("footer-ignores-backlog", "short_feed_scores_hidden_rows", "vm",
     _within(_FOOTER_STATE, _E("let walkGoesOn = hasMorePages || hiddenRowsAwaitScore"), "let walkGoesOn = hasMorePages"),
     "over rows nobody scored"),
    ("empty-footer-ignores-backlog", "short_feed_scores_hidden_rows", "vm",
     _within(_FOOTER_STATE, _E("guard hasActiveFeedFilter, walkGoesOn ||"), "guard hasActiveFeedFilter, hasMorePages ||"),
     "hides its footer"),
    ("backlog-counts-sent", "short_feed_scores_hidden_rows", "vm",
     _within(_AWAIT_SCORE, _E("unsentOnly: true"), "unsentOnly: false"), "already SENT"),
    ("start-needs-page", "short_feed_scores_hidden_rows", "vm",
     _within(_START_PAGING, _E(_START_WALK), "guard hasMorePages else { return }"), "refuses at the end"),
    ("start-first-guard-needs-page", "short_feed_scores_hidden_rows", "vm",
     _within(_START_PAGING, _E("!isLoadingMore, !isLoading, pagingTask == nil"),
             "hasMorePages, !isLoadingMore, !isLoading, pagingTask == nil"), "refuses at the end"),
    ("run-needs-page", "short_feed_scores_hidden_rows", "vm",
     _within(_LOAD_MORE, _E(" || hiddenRowsAwaitScore,"), ","), "page run refuses at the end"),
    ("page-past-end", "short_feed_scores_hidden_rows", "vm",
     _within(_LOAD_MORE, _E("if hasMorePages, loadedOffset <= maxFeedOffset, "), "if loadedOffset <= maxFeedOffset, "),
     "when none follows"),
    ("end-before-scoring", "short_feed_scores_hidden_rows", "vm",
     _within(_LOAD_MORE, _E(_WALK_END), "guard hasMorePages else { return }"), "not found"),
    ("scoring-rounds-unpaused", "short_feed_scores_hidden_rows", "vm",
     _within(_LOAD_MORE, r"(\n[ ]*guard hasMorePages \|\| hiddenRowsAwaitScore else \{ return \}\n)(.*?)"
                         r"(\n[ ]*guard !scoresHidden, )", r"\n\2\1\3"),
     "out of order"),
    ("filter-change-same-identity", "short_feed_scores_hidden_rows", "vm",
     _within(_FILTER_OPTIONS, r"pageGeneration &\+= 1\n", ""), "not found"),
    ("window-end-no-redraw", "short_feed_scores_hidden_rows", "vm",
     _within(_ENRICH_WINDOW, r"objectWillChange\.send\(\)\n", ""), "not found"),
    ("window-giveback-no-ask", "short_feed_scores_hidden_rows", "vm",
     _within(_ENRICH_WINDOW, r"if !hasMorePages \{ startPaging\([^\n]*\n", ""), "nothing asking"),
    ("window-giveback-asks-manually", "short_feed_scores_hidden_rows", "vm",
     _within(_ENRICH_WINDOW, _E("token: token, automatic: true) }"), "token: token, automatic: false) }"),
     "nothing asking"),
    ("window-end-always-pages", "short_feed_scores_hidden_rows", "vm",
     _within(_ENRICH_WINDOW, r"(objectWillChange\.send\(\)\n)",
             r"\1        startPaging(scope: scope, token: token, automatic: true)\n"),
     "pages on its own"),
    # ── 18. a stale run or window touches nothing ──
    ("stale-run-sets-flag", "stale_run_touches_nothing", "vm",
     _within(_LOAD_MORE, _E("guard loadToken == token, !Task.isCancelled, "), "guard !Task.isCancelled, "),
     "no `loadToken == token`"),
    ("cancelled-run-sets-flag", "stale_run_touches_nothing", "vm",
     _within(_LOAD_MORE, _E("loadToken == token, !Task.isCancelled, selectedTab"), "loadToken == token, selectedTab"),
     "no `!Task.isCancelled`"),
    ("other-chip-run-sets-flag", "stale_run_touches_nothing", "vm",
     _within(_LOAD_MORE, _E("!Task.isCancelled, selectedTab?.scope == scope else"), "!Task.isCancelled else"),
     "no `selectedTab?.scope == scope`"),
    ("flag-before-stale-check", "stale_run_touches_nothing", "vm",
     _within(_LOAD_MORE, r"(guard loadToken == token, !Task\.isCancelled, selectedTab\?\.scope == scope else "
                         r"\{ return \}\n)(.*?isLoadingMore = true\n)", r"\2\1"),
     "no `loadToken == token`"),
    ("stale-window-marks", "stale_run_touches_nothing", "vm",
     _within(_ENRICH_WINDOW, _E(_STALE_RUN) + r"\n", ""), "takes the new feed's rows"),
    ("stale-window-clears-flag", "stale_run_touches_nothing", "vm",
     _within(_ENRICH_WINDOW, _E("defer { if loadToken == token { isEnriching = false } }"),
             "defer { isEnriching = false }"), "clears the new feed's"),
    # ── 19. a thrown batch is unsent; a degraded one stays sent ──
    ("thrown-stays-sent", "thrown_batch_is_unsent", "vm",
     _within(_SCORE, r"if case \.failed = outcome, loadToken == token \{ hiddenEnrichAttempts\.subtract\(ids\) \}\n", ""),
     "never re-sent this load"),
    ("degraded-resent", "thrown_batch_is_unsent", "vm",
     _within(_SCORE, _E("let scored = outcome.mergedCount"),
             "let scored = outcome.mergedCount\n            if scored == 0 { hiddenEnrichAttempts.subtract(ids) }"),
     "re-sent automatically"),
    ("unmark-newer-load", "thrown_batch_is_unsent", "vm",
     _within(_SCORE, _E("if case .failed = outcome, loadToken == token {"), "if case .failed = outcome {"),
     "never re-sent this load"),
    ("thrown-reads-degraded", "thrown_batch_is_unsent", "vm",
     _within(_REQUEST_ENRICH, r"return \.failed\n", "return .merged(0)\n"), "reads as a degraded answer"),
    ("cancel-reads-thrown", "thrown_batch_is_unsent", "vm",
     _within(_REQUEST_ENRICH, _E(" || Task.isCancelled"), ""), "wraps it into a network error"),
    ("stale-answer-reads-merged", "thrown_batch_is_unsent", "vm",
     _within(_REQUEST_ENRICH, _E("selectedTab?.scope == scope else { return .dropped }"),
             "selectedTab?.scope == scope else { return .merged(0) }"), "no longer on screen"),
    ("window-thrown-stays-sent", "thrown_batch_is_unsent", "vm",
     _within(_ENRICH_WINDOW, r"hiddenEnrichAttempts\.subtract\(markedNow\)\n", ""),
     "keeps its hidden rows marked"),
    ("window-unmark-newer-load", "thrown_batch_is_unsent", "vm",
     _within(_ENRICH_WINDOW, _E(_WINDOW_END), "guard !markedNow.isEmpty else { return }"), "NEWER load"),
    ("window-unmarks-visible", "thrown_batch_is_unsent", "vm",
     _within(_ENRICH_WINDOW, _E("hiddenEnrichAttempts.subtract(markedNow)"), "hiddenEnrichAttempts.subtract(ids)"),
     "keeps its hidden rows marked"),
    ("outcome-collapsed", "thrown_batch_is_unsent", "vm",
     _within(_OUTCOME, r"var mergedCount: Int \{.*?\n        \}\n", "var mergedCount: Int { 0 }\n"),
     "no longer reads the merged count"),
    # ── 11 (round 3). a failed page never files the feed's paging ──
    ("failure-caches-end", "end_vs_failure", "vm",
     _within(_LOAD_MORE, r"(loadMoreFailure = \.retryable\n)",
             r"\1                    feedCache[scope] = (allNewsArticles, insightSummary, loadedOffset, false)\n"),
     "writes the feed cache"),
    # ── 20. an aged merge that changed the rows gives the footer a new identity (round 4) ──
    ("aged-merge-same-identity", "aged_merge_reasks", "vm",
     _within(_AGED, _E(_AGED_BUMP), "_ = mergeNewestPage(response)"), "spinner forever"),
    ("merge-prepend-says-unchanged", "aged_merge_reasks", "vm",
     _within(_MERGE_NEWEST, r"(allNewsArticles = merged\.sorted \{[^\n]*\}\n\s*)return true", r"\1return false"),
     "stories prepended"),
    ("merge-replace-says-unchanged", "aged_merge_reasks", "vm",
     _within(_MERGE_NEWEST, r"(allNewsArticles = page\n.*?)return true", r"\1return false"), "replaced list"),
    ("degraded-merge-says-changed", "aged_merge_reasks", "vm",
     _within(_MERGE_NEWEST, _E("$0.isEnrichable }) else { return false }"), "$0.isEnrichable }) else { return true }"),
     "did not make"),
    ("aged-merge-pages-itself", "aged_merge_reasks", "vm",
     _within(_AGED, r"(if mergeNewestPage\(response\) \{ pageGeneration &\+= 1 \}\n)",
             r"\1            startPaging(scope: scope, token: token, automatic: true)\n"), "off screen pays"),
    ("aged-merge-scores-itself", "aged_merge_reasks", "vm",
     _within(_AGED, r"(if mergeNewestPage\(response\) \{ pageGeneration &\+= 1 \}\n)",
             r"\1            startEnrichment(scope: scope, token: token)\n"), "off screen pays"),
    ("footer-id-awaits-score", "aged_merge_reasks", "vm",
     _sub(_E(r'.\(hasMorePages ? 1 : 0)"'), r'.\\(hasMorePages ? 1 : 0).\\(hiddenRowsAwaitScore ? 1 : 0)"'),
     "mid-flight"),
    # ── 21. a page 0 of placeholders is not the end of the feed (round 4) ──
    ("placeholders-read-as-end", "placeholder_page_zero_offers_reload", "vm",
     _within(_FOOTER_STATE, _E(_PLACEHOLDER_RETURN) + r"\n", ""), "reads as the end"),
    ("placeholders-after-walk", "placeholder_page_zero_offers_reload", "vm",
     _within(_FOOTER_STATE, r"\n([ ]*if feedRowsArePlaceholders \{ return \.firstPageUnavailable \}\n)(.*?)"
                           r"([ ]*return groupedNews\.isEmpty \? \.hidden : \.end)", r"\n\2\1\3"),
     "out of order"),
    ("placeholder-test-wrong", "placeholder_page_zero_offers_reload", "vm",
     _within(_PLACEHOLDERS, _E("$0.isServerPlaceholder"), "$0.aiProcessed"), "not positive"),
    ("placeholder-test-negative", "placeholder_page_zero_offers_reload", "vm",
     _within(_PLACEHOLDERS, _E("allNewsArticles.allSatisfy { $0.isServerPlaceholder }"),
             "!allNewsArticles.contains(where: { $0.isEnrichable })"), "not positive"),
    ("sample-is-placeholder", "placeholder_page_zero_offers_reload", "models",
     _within(_SERVER_PLACEHOLDER, _E('|| apiId.hasPrefix("raw_")'),
             '|| apiId.hasPrefix("raw_") || apiId.hasPrefix("sample_")'), "names the `sample_` fixture rows"),
    ("temp-not-placeholder", "placeholder_page_zero_offers_reload", "models",
     _within(_SERVER_PLACEHOLDER, _E(' || apiId.hasPrefix("temp_")'), ""), "cache write failed"),
    ("placeholder-empty-feed", "placeholder_page_zero_offers_reload", "vm",
     _within(_PLACEHOLDERS, _E("!allNewsArticles.isEmpty && "), ""), "empty feed"),
    ("placeholder-flag-stored", "placeholder_page_zero_offers_reload", "vm",
     _within(_LOAD_FEED, r"(hasMorePages = pageMayFollow\(response\.hasMore, after: loadedOffset\)\n)",
             r"\1            feedRowsArePlaceholders = !articles.contains(where: { $0.isEnrichable })\n"),
     "stored as a flag"),
    ("placeholder-hidden-by-filter", "placeholder_page_zero_offers_reload", "vm",
     _within(_FOOTER_STATE, _E(" || feedRowsArePlaceholders"), ""), "hides the retry"),
    ("placeholder-retry-walks", "placeholder_page_zero_offers_reload", "view",
     _within(_FOOTER_STRUCT, r"(case \.firstPageUnavailable:.*?)onRetry: onReload", r"\1onRetry: onRetry"),
     "walks deeper pages"),
    ("placeholder-reload-pages", "placeholder_page_zero_offers_reload", "view",
     _sub(_E(_RELOAD), "onReload: { viewModel.retryLoadMore() }"), "reloads page 0"),
    # ── 22. no deep page over a placeholder page 0 (round 5) ──
    ("deep-page-over-placeholders", "no_deep_page_over_placeholders", "vm",
     _within(_START_PAGING, _E(_NO_PLACEHOLDER_PAGE) + r"\n", ""), "startPaging starts a deep page"),
    ("placeholder-guard-after-walk", "no_deep_page_over_placeholders", "vm",
     _within(_START_PAGING, r"(\n[ ]*guard !feedRowsArePlaceholders else \{ return \})(.*?)(\n[ ]*if automatic, pagingPaused)",
             r"\2\1\3"), "out of order"),
    ("run-over-placeholders", "no_deep_page_over_placeholders", "vm",
     _within(_LOAD_MORE, _E("!feedRowsArePlaceholders, "), ""), "backstop"),
    # ── 23. a replaced list starts its walk afresh (round 5) ──
    ("replace-keeps-stale-paging", "replaced_list_restarts_paging", "vm",
     _within(_MERGE_NEWEST, r"\n[ ]*resetPagingProgress\(\)\n", "\n"), "keeps the old list's"),
    ("prepend-resets-walk", "replaced_list_restarts_paging", "vm",
     _within(_MERGE_NEWEST, r"(guard !fresh\.isEmpty else \{ return false \}\n)", r"\1            resetPagingProgress()\n"),
     "a prepend resets the walk"),
    ("reset-keeps-fruitless", "replaced_list_restarts_paging", "vm",
     _within(_RESET, r"\n[ ]*fruitlessAutoPages = 0", ""), "no longer clears `fruitlessAutoPages`"),
    # ── 24. the window declines a row answered bare in two passes (round 5) ──
    ("declined-visible-resent", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E(" && !declined.contains($0.apiId)"), ""), "every scroll pass spends"),
    ("declined-hidden-resent", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("!declined.contains(article.apiId),"), ""), "SHOWN row"),
    ("declined-survive-load", "window_declines_rows_answered_bare", "vm",
     _within(_LOAD_FEED, r"windowEnrichDeclined\.removeAll\(\)\n", ""), "not reset wherever"),
    ("strikes-survive-identity", "window_declines_rows_answered_bare", "vm",
     _within(_IDENTITY, r"windowEnrichStrikes\.removeAll\(\)\n", ""), "not reset wherever"),
    ("decline-on-first-bare", "window_declines_rows_answered_bare", "vm",
     _sub(_E("private let windowEnrichStrikesToDecline = 2"), "private let windowEnrichStrikesToDecline = 1"),
     "other than two"),
    ("strike-threshold-bypassed", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, _E("if strikes >= windowEnrichStrikesToDecline {"), "if strikes >= 1 {"), "strike rule changed"),
    ("strike-stale-pass", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("if loadToken == token, case .merged(_"), "if case .merged(_"),
     "not ANSWERED"),
    ("strike-held-pair-gated", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("case .merged(_, let bare) = outcome, !bare.isEmpty {"),
             "case .merged(let merged, let bare) = outcome, !bare.isEmpty, merged > 0 || ids.count == 1 {"),
     "held rows sent together"),
    ("strike-only-when-merged", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("case .merged(_, let bare) = outcome, !bare.isEmpty {"),
             "case .merged(let merged, let bare) = outcome, !bare.isEmpty, merged > 0 {"),
     "held rows sent together"),
    ("strike-regated-in-block", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E(_STRIKE_CALL),
             "if bare.count < ids.count || ids.count == 1 { " + _STRIKE_CALL + " }"),
     "held rows sent together"),
    ("cooldown-only-on-all-bare", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, r"\} else \{(\s*windowEnrichDeclined\[id\] = now\.addingTimeInterval\(windowEnrichCooldownSeconds\))",
             r"} else if bare.count > 1 {\1"),
     "or only some do"),
    ("left-out-put-back", "window_declines_rows_answered_bare", "vm",
     _within(_BARE_IDS, _E("return sent.subtracting(summarised)"),
             "summarised.formUnion(sent.subtracting((response.articles ?? []).map { $0.id }))\n"
             "        return sent.subtracting(summarised)"),
     "left out takes no strike"),
    ("cooldown-dropped", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, r"\} else \{\s*windowEnrichDeclined\[id\] = now\.addingTimeInterval\(windowEnrichCooldownSeconds\)\s*\}",
             "}"),
     "no longer cools the row down"),
    ("cooldown-inside-the-circuit", "window_declines_rows_answered_bare", "vm",
     _sub(_E("private let windowEnrichCooldownSeconds: TimeInterval = 60"),
          "private let windowEnrichCooldownSeconds: TimeInterval = 20"),
     "30 s model quota circuit"),
    ("cooling-row-resent-visible", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E(".filter { !$0.aiProcessed && $0.isEnrichable && !declined.contains($0.apiId) }"),
             ".filter { !$0.aiProcessed && $0.isEnrichable && (!declined.contains($0.apiId) || windowEnrichStrikes[$0.apiId] == 1) }"),
     "a row that is declined or cooling"),
    ("cooling-row-resent-hidden", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("!declined.contains(article.apiId),"),
             "(!declined.contains(article.apiId) || windowEnrichStrikes[article.apiId] == 1),"),
     "a row that is declined or cooling"),
    ("uncool-after-mixed-answer", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("strikeBareWindowRows(bare, scope: scope)\n        }"),
             "strikeBareWindowRows(bare, scope: scope)\n        }\n"
             "        if case .merged(let merged, _) = outcome, merged > 0 {\n"
             "            for id in ids where windowEnrichStrikes[id] == 1 { windowEnrichDeclined[id] = nil }\n"
             "        }"),
     "mentioned outside the strike function"),
    ("uncool-by-remove-value", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("strikeBareWindowRows(bare, scope: scope)\n        }"),
             "strikeBareWindowRows(bare, scope: scope)\n        }\n"
             "        for id in ids { windowEnrichDeclined.removeValue(forKey: id) }"),
     "mentioned outside the strike function"),
    ("strike-on-thrown-batch", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("if case .failed = outcome {"),
             "if case .failed = outcome {\n            for id in ids { windowEnrichStrikes[id, default: 0] += 1 }"),
     "mentioned outside the strike function"),
    ("uncool-keeping-capacity", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("strikeBareWindowRows(bare, scope: scope)\n        }"),
             "strikeBareWindowRows(bare, scope: scope)\n        }\n"
             "        windowEnrichDeclined.removeAll(keepingCapacity: true)"),
     "mentioned outside the strike function"),
    ("empty-window-fallback", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E(".map { $0.apiId }\n        }"),
             ".map { $0.apiId } + visible[lower..<upper].filter { !$0.aiProcessed && declined.contains($0.apiId) }"
             ".prefix(1).map { $0.apiId }\n        }"),
     "visible window's row pick changed"),
    ("hidden-appends-declined", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("return picked.map { $0.apiId }"),
             "return picked.map { $0.apiId } + all.filter { declined.contains($0.apiId) }.prefix(1).map { $0.apiId }"),
     "returns more than the rows its guard picked"),
    ("declined-shadowed", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("var sourceOnly = effective"),
             "let declined = Set<String>()\n        var sourceOnly = effective"),
     "is bound again"),
    ("clock-shifted-at-read", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("let now = Date()"), "let now = Date().addingTimeInterval(windowEnrichCooldownSeconds)"),
     "reads a shifted clock"),
    ("strike-regate-multi-bare", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, _E("let now = Date()"), "guard bare.count == 1 else { return }\n        let now = Date()"),
     "strike function's body changed"),
    ("strike-threshold-shadowed", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, _E("var declinedNow = 0"), "var declinedNow = 0\n        let windowEnrichStrikesToDecline = 3"),
     "strike function's body changed"),
    ("hidden-fallback-before-picked", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("var sourceOnly = effective"),
             "if start >= all.count - 1 { return all.suffix(enrichBatchSize).filter { !$0.aiProcessed }.map { $0.apiId } }\n"
             "        var sourceOnly = effective"),
     "sentiment-filter window's row pick changed"),
    ("picked-topped-up", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, r"(\.prefix\(enrichBatchSize\)\s*\))(\s*\n\s*hiddenEnrichAttempts\.formUnion)",
             r"\1 + all[..<start].filter { !$0.aiProcessed && $0.isEnrichable }.prefix(1)\2"),
     "sentiment-filter window's row pick changed"),
    ("window-ids-topped-up", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("let ids = enrichmentWindowIDs(around: index)"),
             "let ids = enrichmentWindowIDs(around: index) + unratedHiddenRows(unsentOnly: false).prefix(2).map { $0.apiId }"),
     "batch is not exactly the row pick's ids"),
    ("cooldown-longer-than-decline", "window_declines_rows_answered_bare", "vm",
     _within(_CLASS, _E("windowEnrichCooldownSeconds: TimeInterval = 60"), "windowEnrichCooldownSeconds: TimeInterval = 45 * 60"),
     "cool-down after a first strike"),
    ("threshold-arithmetic", "window_declines_rows_answered_bare", "vm",
     _within(_CLASS, _E("windowEnrichStrikesToDecline = 2"), "windowEnrichStrikesToDecline = 2 + 1"),
     "other than two"),
    ("window-regate-before-strike", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E('source: "window")\n'),
             'source: "window")\n        if case .merged(0, _) = outcome, ids.count > 1 { return }\n'),
     "enrichVisibleWindow changed"),
    ("outcome-helper-strikes-thrown", "window_declines_rows_answered_bare", "vm",
     _within(_OUTCOME, _E("    case dropped\n"),
             "    case dropped\n    func struckIfThrown(_ ids: [String]) -> EnrichOutcome { if case .failed = self { return .merged(0, bare: Set(ids)) }; return self }\n"),
     "EnrichOutcome changed"),
    ("extension-sender", "window_declines_rows_answered_bare", "vm",
     lambda src: src + "\nextension UpdatesViewModel {\n    func warmRow(_ id: String, scope: String, token: UUID) async { _ = await requestEnrichment(ids: [id], scope: scope, token: token, source: \"window\") }\n}\n",
     "reached from somewhere new"),
    ("row-appear-requests-summary", "window_declines_rows_answered_bare", "row",
     _sub(r"(\.overlay\(alignment: \.topLeading\) \{ rail \})",
          r"\1\n            .onAppear { if article.summaryBullets.isEmpty && !isSummarizing { onRequestSummary?() } }"),
     "TimelineRow does more with the summary request"),
    ("card-unavailable-retries", "window_declines_rows_answered_bare", "card",
     _sub(r"(        \.frame\(maxWidth: \.infinity, alignment: \.leading\))(\n    \}\n\})",
          r"\1\n        .task { onRequestSummary?() }\2"),
     "fires the summary request from somewhere other than its tap"),
    ("card-action-retries-on-a-timer", "window_declines_rows_answered_bare", "card",
     _sub(r"(\n                onRequestSummary\?\(\)\n)",
          r"\n                Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { _ in\1                }\n"),
     "tap action changed"),
    ("view-row-extension-autosummarizes", "window_declines_rows_answered_bare", "view",
     lambda src: _sub(r"(isSummarizing: viewModel\.summarizingIDs\.contains\(article\.apiId\)\n                        \)\n)",
                      r"\1                        .summarizesWhenShown()\n")(src)
     + "\nprivate extension TimelineRow {\n    func summarizesWhenShown() -> some View {\n        onAppear {\n"
       "            if article.summaryBullets.isEmpty, !isSummarizing { onRequestSummary?() }\n        }\n    }\n}\n",
     "summary request for more than handing it the tap path"),
    ("view-preview-decoy-hides-extension", "window_declines_rows_answered_bare", "view",
     lambda src: _sub(r"(isSummarizing: viewModel\.summarizingIDs\.contains\(article\.apiId\)\n                        \)\n)",
                      r"\1                        .summarizesWhenShown()\n")(src)
     + "\nprivate let summaryHintTag = \"#Preview\"\nprivate extension TimelineRow {\n"
       "    func summarizesWhenShown() -> some View {\n        onAppear {\n"
       "            if article.summaryBullets.isEmpty, !isSummarizing { onRequestSummary?() }\n        }\n    }\n}\n",
     "summary request for more than handing it the tap path"),
    ("view-multiline-decoy-hides-extension", "window_declines_rows_answered_bare", "view",
     lambda src: _sub(r"(isSummarizing: viewModel\.summarizingIDs\.contains\(article\.apiId\)\n                        \)\n)",
                      r"\1                        .summarizesWhenShown()\n")(src)
     + "\nprivate extension TimelineRow {\n    static let summaryHintDoc = \"\"\"\n#Preview {\n\"\"\"\n"
       "    func summarizesWhenShown() -> some View {\n        onAppear {\n"
       "            if article.summaryBullets.isEmpty, !isSummarizing { onRequestSummary?() }\n        }\n    }\n}\n",
     "summary request for more than handing it the tap path"),
    ("view-appear-taps", "window_declines_rows_answered_bare", "view",
     _sub(r"(\.onAppear \{ viewModel\.articleDidAppear\(article\))( \})", r"\1; viewModel.summarizeArticle(article)\2"),
     "tap path"),
    ("window-ids-stale-index-return", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("        guard !effective.sentiments.isEmpty else {"),
             "        if index >= visible.count, let last = visible.last, !last.aiProcessed, last.isEnrichable { return [last.apiId] }\n"
             "        guard !effective.sentiments.isEmpty else {"),
     "enrichmentWindowIDs changed ahead of its two row picks"),
    ("request-degraded-strikes-nothing", "window_declines_rows_answered_bare", "vm",
     _within(_REQUEST_ENRICH, _E("let bare = Self.bareEnrichedIDs(in: response, sent: ids)"),
             "guard merged > 0 else { return .merged(0, bare: []) }\n            let bare = Self.bareEnrichedIDs(in: response, sent: ids)"),
     "requestEnrichment's body changed"),
    ("request-thrown-reads-answered", "window_declines_rows_answered_bare", "vm",
     _within(_REQUEST_ENRICH, r"let response: EnrichUpdatesNewsResponse = try await (apiClient\.request\((?:[^()]|\([^()]*\))*\))",
             r"let response: EnrichUpdatesNewsResponse = (try? await \1) ?? EnrichUpdatesNewsResponse(scope: scope, articles: [])"),
     "requestEnrichment's body changed"),
    ("window-falls-back-to-tap", "window_declines_rows_answered_bare", "vm",
     _within(_ENRICH_WINDOW, _E("let ids = enrichmentWindowIDs(around: index)\n"),
             "let ids = enrichmentWindowIDs(around: index)\n        if ids.isEmpty, newsArticles.indices.contains(index) { summarizeArticle(newsArticles[index]) }\n"),
     "tap path"),
    ("follow-up-sends-directly", "window_declines_rows_answered_bare", "vm",
     _within(_FOLLOW_UP, r"\A(\{\n)", r"\1        _ = await requestEnrichment(ids: newsArticles.prefix(2).map { $0.apiId }, scope: scope, token: token, source: \"window\")\n"),
     "called from somewhere other than"),
    ("reset-triple-only-on-force", "window_declines_rows_answered_bare", "vm",
     _within(_LOAD_FEED, _E("hiddenEnrichAttempts.removeAll()\n        windowEnrichStrikes.removeAll()\n        windowEnrichDeclined.removeAll()"),
             "if force {\n            hiddenEnrichAttempts.removeAll()\n            windowEnrichStrikes.removeAll()\n            windowEnrichDeclined.removeAll()\n        }"),
     "not reset together"),
    ("reset-triple-deferred", "window_declines_rows_answered_bare", "vm",
     _within(_IDENTITY, _E("hiddenEnrichAttempts.removeAll()\n        windowEnrichStrikes.removeAll()\n        windowEnrichDeclined.removeAll()\n        summarizingIDs.removeAll()"),
             "summarizingIDs.removeAll()\n        hiddenEnrichAttempts.removeAll()\n        windowEnrichStrikes.removeAll()\n        windowEnrichDeclined.removeAll()"),
     "reset triple in"),
    ("reset-only-on-force", "window_declines_rows_answered_bare", "vm",
     _within(_LOAD_FEED, _E("windowEnrichStrikes.removeAll()\n        windowEnrichDeclined.removeAll()"),
             "if force {\n            windowEnrichStrikes.removeAll()\n            windowEnrichDeclined.removeAll()\n        }"),
     "not reset together"),
    ("strike-counted-twice", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, _E("windowEnrichStrikes[id] = strikes"), "windowEnrichStrikes[id] = strikes + 1"),
     "strike function reads or writes"),
    ("left-out-not-struck", "window_declines_rows_answered_bare", "vm",
     _within(_BARE_IDS, _E("return sent.subtracting(summarised)"),
             "return Set((response.articles ?? []).map { $0.id }).intersection(sent).subtracting(summarised)"),
     "no longer has"),
    ("decline-for-the-load", "window_declines_rows_answered_bare", "vm",
     _within(_WINDOW_IDS, _E("$0.value > now ? $0.key : nil"), "$0.key"), "a row is out for the load"),
    ("decline-keeps-strikes", "window_declines_rows_answered_bare", "vm",
     _within(_STRIKE, r"\n[ ]*windowEnrichStrikes\[id\] = nil", ""), "keeps its strikes"),
    ("decline-never-ends", "window_declines_rows_answered_bare", "vm",
     _sub(_E("private let windowEnrichDeclineSeconds: TimeInterval = 300"),
          "private let windowEnrichDeclineSeconds: TimeInterval = 86400"), "never asked again"),
    ("strike-summarised-rows", "window_declines_rows_answered_bare", "vm",
     _within(_BARE_IDS, _E("if processed || !bullets.isEmpty {"), "if processed {"), "summarised rows"),
    ("strike-unsent-rows", "window_declines_rows_answered_bare", "vm",
     _within(_BARE_IDS, _E("return sent.subtracting(summarised)"),
             "return sent.union((response.articles ?? []).map { $0.id }).subtracting(summarised)"),
     "rows nobody sent"),
    ("bare-not-returned", "window_declines_rows_answered_bare", "vm",
     _within(_REQUEST_ENRICH, _E(_MERGED_RETURN), "return .merged(merged, bare: [])"), "which sent rows came back bare"),
    ("tap-gated", "window_declines_rows_answered_bare", "vm",
     _within(_TAP, r"(guard !summarizingIDs\.contains\(article\.apiId\) else \{ return \}\n)",
             r"\1        guard !windowEnrichDeclined.contains(article.apiId) else { return }\n"), "a tap is gated"),
    ("strike-in-scoring", "window_declines_rows_answered_bare", "vm",
     _within(_SCORE, r"(let scored = outcome\.mergedCount\n)",
             r"\1            if case .merged(_, let bare) = outcome { strikeBareWindowRows(bare, scope: scope) }\n"),
     "struck outside the window pass"),
    ("declined-cached", "window_declines_rows_answered_bare", "vm",
     _within(_MERGE_ENRICH, _E("feedCache[scope] = (allNewsArticles, "),
             "feedCache[scope] = (allNewsArticles.filter { !windowEnrichDeclined.contains($0.apiId) }, "),
     "kept in `feedCache`"),
]

_MUTATION_ROWS = [m if len(m) == 5 else (*m, None) for m in MUTATIONS]


@pytest.mark.parametrize("label,guard,key,mutate,message", _MUTATION_ROWS, ids=[m[0] for m in _MUTATION_ROWS])
def test_every_guard_kills_its_mutation(label, guard, key, mutate, message):
    sources = _sources()
    mutated = dict(sources)
    mutated[key] = mutate(sources[key])
    assert mutated[key] != sources[key], f"mutation {label!r} changed nothing"
    with pytest.raises(AssertionError, match=re.escape(message) if message else None):
        GUARDS[guard](mutated)


#: Review #14: the only files that may name the Updates tap path, the row-appear report or the
#: batch-enrich send. Any other view or ViewModel holding them escapes guard 24, which reads
#: only `_FILES`. The news detail page sends one article once per visit (`hasRequestedEnrichment`).
_SEND_NAMES = {
    "summarizeArticle": {"ViewModels/UpdatesViewModel.swift", "Views/Screens/UpdatesView.swift"},
    "articleDidAppear": {"ViewModels/UpdatesViewModel.swift", "Views/Screens/UpdatesView.swift"},
    "onRequestSummary": {"Views/Screens/UpdatesView.swift", "Views/Molecules/TimelineRow.swift",
                         "Views/Molecules/NewsCardView.swift"},
    "enrichUpdatesNews": {"ViewModels/UpdatesViewModel.swift", "ViewModels/NewsDetailViewModel.swift",
                          "Core/Services/APIEndpoint.swift"},
}


def _send_name_strays(texts: dict[str, str]) -> list[tuple[str, str]]:
    """(file, name) for every comment-stripped mention outside the name's allowed files."""
    return sorted((rel, name) for rel, src in texts.items() for name, allowed in _SEND_NAMES.items()
                  if rel not in allowed and re.search(rf"\b{name}\b", _drop_previews(_strip(src))))


def test_only_the_known_files_reach_the_updates_sends():
    texts = {p.relative_to(_IOS).as_posix(): p.read_text(encoding="utf-8")
             for p in sorted(_IOS.rglob("*.swift"))}
    assert len(texts) > 300, "the iOS tree was not found"
    assert _send_name_strays(texts) == [], (
        "a new file reaches the Updates tap path / row-appear report / batch-enrich send — guard 24 "
        "does not read it, so a non-tap trigger there re-sends held rows (review #14)"
    )
    # The scan is live: a view outside the list that summarises on appear is caught, and its
    # comment-only mention is not.
    planted = {**texts, "Views/Molecules/WatchRow.swift":
               "struct WatchRow: View {\n    // calls summarizeArticle on tap\n"
               "    var body: some View { Text(\"x\").onAppear { vm.summarizeArticle(a) } }\n}\n"}
    assert _send_name_strays(planted) == [("Views/Molecules/WatchRow.swift", "summarizeArticle")]
    commented = {**texts, "Views/Molecules/WatchRow.swift": "// summarizeArticle is the tap path\n"}
    assert _send_name_strays(commented) == []


def test_a_preview_may_wire_the_summary_request():
    """Review #15: a molecule's `#Preview` of the summarizing state passes `onRequestSummary: {}`;
    that sample code never runs in the app, so guard 24 holds — and the same line in the body
    still fails it."""
    sources = _sources()
    card_preview = sources["card"].replace(
        "#Preview {", "#Preview {\n    NewsCardView(headline: \"x\", sourceName: \"y\", style: .expandable,"
        " isSummarizing: true, onRequestSummary: {})", 1)
    row_preview = sources["row"].replace(
        "#Preview {", "#Preview {\n    TimelineRow(article: .sampleData[0], onRequestSummary: {})", 1)
    assert card_preview != sources["card"] and row_preview != sources["row"]
    GUARDS["window_declines_rows_answered_bare"]({**sources, "card": card_preview, "row": row_preview})
    assert _send_name_strays({"Views/Molecules/Other.swift":
                              "#Preview {\n    NewsCardView(onRequestSummary: {})\n}\n"}) == []
    # Review #16: only a real preview is dropped — a `"#Preview"` literal hides nothing after it.
    decoy = 'let tag = "#Preview"\nstruct X: View {\n    var body: some View { Text("").onAppear { vm.summarizeArticle(a) } }\n}\n'
    assert _send_name_strays({"Views/Molecules/Other.swift": decoy}) == [("Views/Molecules/Other.swift", "summarizeArticle")]
    assert _drop_previews("#Preview(\"Dark\") {\n    A()\n}\nlet b = 1\n") == "\nlet b = 1\n"
    # ...and a preview whose string holds a `{` is kept whole rather than swallowing what follows.
    unbalanced = ('#Preview {\n    Text("{")\n}\nstruct X: View {\n'
                  '    var body: some View { Text("").onAppear { vm.summarizeArticle(a) } }\n}\n')
    assert _send_name_strays({"Views/Molecules/Other.swift": unbalanced}) == [
        ("Views/Molecules/Other.swift", "summarizeArticle")]
    # ...and a column-0 `#Preview {` inside a multi-line string of a type hides nothing (review #17).
    in_string = ('struct WatchRow: View {\n    static let doc = """\n#Preview {\n"""\n'
                 '    var body: some View { Text("").onAppear { vm.summarizeArticle(a) } }\n}\n')
    assert _send_name_strays({"Views/Molecules/WatchRow.swift": in_string}) == [
        ("Views/Molecules/WatchRow.swift", "summarizeArticle")]
    # ...and a `"//"` literal above a preview neither hides a code brace nor keeps the preview
    # (review #18), while a preview whose string holds a `{` is dropped whole.
    slashes = ('struct X {\n    func f(_ t: String) -> Bool { if t.hasPrefix("//") { return true }; return false }\n}\n'
               '#Preview {\n    NewsCardView(onRequestSummary: {})\n    Text("{")\n}\n')
    assert _send_name_strays({"Views/Organisms/NewsFeedSection.swift": _strip(slashes)}) == []
    assert _strip('let a = "//x" // note\nlet b = "https://e.com"\n') == 'let a = "//x" \nlet b = "https://e.com"'
    # ...and one whose `}` is indented never takes the next type's column-0 `}` as its end.
    indented = ('#Preview {\n    A()\n    }\nstruct X: View {\n'
                '    var body: some View { Text("").onAppear { vm.summarizeArticle(a) } }\n}\n')
    assert _send_name_strays({"Views/Molecules/Other.swift": indented}) == [
        ("Views/Molecules/Other.swift", "summarizeArticle")]
    body = sources["card"].replace("    var body: some View {",
                                   "    var x: Int { let _ = onRequestSummary; return 0 }\n    var body: some View {", 1)
    with pytest.raises(AssertionError, match="other than its tap"):
        GUARDS["window_declines_rows_answered_bare"]({**sources, "card": body})


def test_the_window_constants_are_read_as_values():
    """CONTROL (review #11): an equivalent spelling of a constant passes — `5 * 60` is 300 —
    and an unreadable one fails rather than being half-read."""
    sources = _sources()
    vm = sources["vm"]
    for old, new in (("windowEnrichDeclineSeconds: TimeInterval = 300", "windowEnrichDeclineSeconds: TimeInterval = 5 * 60"),
                     ("windowEnrichCooldownSeconds: TimeInterval = 60", "windowEnrichCooldownSeconds: TimeInterval = 60.0")):
        assert vm.count(old) == 1, f"control drifted: {old!r}"
        GUARDS["window_declines_rows_answered_bare"]({**sources, "vm": vm.replace(old, new)})
    assert _int_constant("    private let x: TimeInterval = 5 * 60\n", "x") == 300
    assert _int_constant("    private let x = 2 + 1\n", "x") is None
    assert _int_constant("    private let x: TimeInterval = 1_800\n", "x") == 1800


def test_every_guard_has_a_mutation():
    covered = {row[1] for row in MUTATIONS}
    assert covered == set(GUARDS), f"guards with no mutation: {sorted(set(GUARDS) - covered)}"


def test_mutation_labels_are_unique():
    labels = [row[0] for row in MUTATIONS]
    assert len(labels) == len(set(labels)), "two mutation rows share a label"


def test_the_comment_stripper_actually_strips():
    """The CONTROL: guarded tokens written only in comments must vanish."""
    prose = (
        "// viewModel.sessionDidHeal()  hiddenEnrichAttempts.formUnion(\n"
        "/// let keptPaging: (offset: Int, hasMore: Bool)? = keepsShownRows\n"
        "/* defer { applyFiltersAndGroup() }\n"
        "   f.timeZone = .autoupdatingCurrent */\n"
        'let url = "https://example.com"  // timelineFooterRow\n'
    )
    code = _strip(prose)
    for token in ("sessionDidHeal", "hiddenEnrichAttempts", "keptPaging", "applyFiltersAndGroup",
                  "autoupdatingCurrent", "timelineFooterRow"):
        assert token not in code, f"{token!r} survived the stripper"
    assert "https://example.com" in code, "the stripper ate a URL literal"
    assert len(code.splitlines()) == len(prose.splitlines())


def test_the_block_bound_actually_bounds():
    """The CONTROL for `_block`: a token in the NEXT function must not be read as this one's."""
    src = "func a() {\n    let x = 1\n}\nfunc b() {\n    pagingTask?.cancel()\n}\n"
    assert "pagingTask?.cancel()" not in _block(src, "func a()")
    assert "pagingTask?.cancel()" in _block(src, "func b()")
