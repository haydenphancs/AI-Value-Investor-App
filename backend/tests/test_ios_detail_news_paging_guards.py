"""The five detail News tabs (stock, ETF, index, crypto, commodity) page from the SERVER.

Before 2026-12-21 each tab fetched one page of 50 and revealed it ten rows at a time, so the
list ended at 50 stories whatever the feed held, and a thin ticker (JOBY) could never show more
than its first page. The routes now take `offset` and answer `has_more`; one shared value type,
`NewsFeedPager`, holds the paging for all five view models. The same change:

* routes a related-ticker chip by the class the server gave it (`related_ticker_types`): an ETF
  chip opened the equity screen;
* draws the screen's own symbol highlighted and NOT tappable (a crypto pair `BTCUSD` matches a
  `BTC` chip, a commodity pair `GCUSD` a `GC` chip; never stripped for an equity);
* starts `isNewsLoading` TRUE on all five, so a deep link straight to News never flashes
  "No News Available";
* caches only the first page client-side, fences the crypto and ETF reads, and writes a
  successful enrichment into the cached first page;
* maps the new `NEWS_UNAVAILABLE` code to a typed `AppError`;
* (review fixes, same day) sends enrichment in batches of at most `maxEnrichIds` (the routes
  refuse more than 50 ids, the whole batch), stops a run on an answer with nothing summarised,
  and declines a row only after two runs' answers left it bare while summarising others — read
  from the answer itself, never from rows a merge marked (§3b);
* keeps the reader's place when the screen re-appears (an article closed, a push popped): the
  fresh first page is merged on top — on real server ids only, and never moving the next offset
  — and only pull-to-refresh starts the feed over, even one that joins a load in flight (§3c);
* sends no enrichment batch while the screen is gone, and starts the run again on return (§3d).

An empty page still ENDS the feed, even with `has_more` (§3): the backend no longer sends `[]`
with `has_more: true` (it extends its history until the offset is reached or the end is known).

There is no XCTest target: these read the Swift. Every scan strips comments first (string
literals kept) and is brace-bound to the declaration it means. Each guard was mutation-tested by
hand once: break the Swift, watch the test fail, restore.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_SCREENS = ("Ticker", "ETF", "Index", "Crypto", "Commodity")
_ASSET = {"Ticker": ".stock", "ETF": ".etf", "Index": ".index", "Crypto": ".crypto",
          "Commodity": ".commodity"}
_FETCH = {"Ticker": "private func fetchStockNews(_ ticker: String) async {",
          "ETF": "private func fetchETFNews() async {",
          "Crypto": "private func fetchCryptoNews() async {",
          "Index": "private func fetchIndexNews() async {",
          "Commodity": "private func fetchCommodityNews() async {"}
# What pull-to-refresh calls to load the first page again (the stock screen reloads everything).
_REFRESH_LOAD = {"Ticker": "loadTickerData()", "ETF": "await fetchETFNews()",
                 "Crypto": "await fetchCryptoNews()", "Index": "await fetchIndexNews()",
                 "Commodity": "await fetchCommodityNews()"}
_SCREEN_SYMBOL = {"Ticker": "tickerSymbol", "ETF": "etfSymbol", "Index": "indexSymbol",
                  "Crypto": "cryptoSymbol", "Commodity": "commoditySymbol"}
_screens = pytest.mark.parametrize("screen", _SCREENS)


# ── scanning helpers ─────────────────────────────────────────────────────────


def _code(rel: str) -> str:
    """The file without comments; string literals are kept (and never cut at a `//`)."""
    src = (_IOS / rel).read_text(encoding="utf-8")
    return re.sub(r'("(?:[^"\\\n]|\\.)*")|/\*.*?\*/|//[^\n]*',
                  lambda m: m.group(1) or "", src, flags=re.S)


def _bound(src: str, header: str, pair: str = "{}") -> str:
    """The balanced block opened by the first `pair[0]` at or after `header`."""
    at = src.find(header)
    assert at != -1, f"{header!r} not found: this scan has drifted"
    start = src.index(pair[0], at + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == pair[0]) - (src[i] == pair[1])
        if depth == 0:
            return src[start:i + 1]
    pytest.fail(f"unbalanced after {header!r}")


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s)


def _vm(screen: str) -> str:
    return _bound(_code(f"ViewModels/{screen}DetailViewModel.swift"),
                  f"class {screen}DetailViewModel: ObservableObject {{")


def _pager() -> str:
    return _bound(_code("Core/Utilities/NewsFeedPager.swift"), "struct NewsFeedPager {")


def _chip() -> str:
    return _bound(_code("Core/Utilities/NewsFeedPager.swift"), "enum NewsTickerChip {")


def _repository() -> str:
    return _code("Core/Repositories/StockRepository.swift")


# ── 1. the endpoints carry `offset`, sent only past the first page ───────────


@pytest.mark.parametrize("case, key", [
    ("getStockNews", "ticker"), ("getIndexNews", "symbol"), ("getCryptoNews", "symbol"),
    ("getETFNews", "symbol"), ("getCommodityNews", "symbol"),
])
def test_each_news_endpoint_takes_an_offset_sent_only_past_page_zero(case, key):
    src = _code("Core/Services/APIEndpoint.swift")
    assert f"case {case}({key}: String, limit: Int, offset: Int = 0)" in src
    query = _bound(src, "nonisolated var queryParameters: [String: String]? {")
    arm_at = query.find(f".{case}(_, let limit, let offset)")
    assert arm_at != -1, f"{case} does not read its offset"
    arm = query[arm_at: query.find("return q", arm_at)]
    assert 'if offset > 0 { q["offset"] = String(offset) }' in arm, (
        "page 0 must keep its pre-paging request line: offset only when > 0"
    )
    assert re.search(rf'\.{case}\(_, let limit\):\s*return \["limit"', query) is None


# ── 2. the wire fields are optional and really decoded ──────────────────────


def test_has_more_and_offset_are_optional_decoded_vars():
    feed = _bound(_repository(), "struct TickerNewsFeedResponse: nonisolated Codable {")
    # `var` with a default: a `let` with a default is SKIPPED by synthesized Decodable.
    assert "var offset: Int? = nil" in feed and "var hasMore: Bool? = nil" in feed
    assert 'case hasMore = "has_more"' in feed and re.search(r"\bcase offset\b", feed)
    assert not re.search(r"\blet (offset|hasMore)\b", feed)


def test_related_ticker_types_is_decoded_lossily():
    article = _bound(_repository(), "struct StockNewsArticle: nonisolated Codable, Identifiable {")
    assert "var relatedTickerTypes: NewsTickerTypeMap? = nil" in article
    assert 'case relatedTickerTypes = "related_ticker_types"' in article
    lossy = _bound(_repository(), "nonisolated init(from decoder: Decoder) throws {")
    # A non-object is an empty map, a non-string value is skipped: never a failed feed.
    assert "guard let object = try? decoder.container(keyedBy: NewsTickerTypeKey.self) else {" in lossy
    assert "try? object.decode(String.self, forKey: key)" in lossy
    assert "try object.decode" not in lossy


@_screens
def test_every_tab_carries_the_routable_types_onto_its_rows(screen):
    mapper = _bound(_vm(screen), "private func mapApiToUiArticle(_ article: StockNewsArticle)")
    assert "relatedTickerTypes: NewsTickerChip.routableTypes(article.relatedTickerTypes)" in mapper


def test_only_known_non_stock_classes_can_change_a_route():
    routable = _bound(_chip(), "static func routableTypes(_ map: NewsTickerTypeMap?)")
    assert "routable.contains(type)" in routable
    assert 'private static let routable: Set<String> = ["etf", "crypto", "commodity", "index"]' in _chip()


# ── 3. all five view models page through the ONE shared pager ───────────────


@_screens
def test_every_tab_holds_its_feed_in_the_shared_pager(screen):
    vm = _vm(screen)
    assert "@Published private(set) var newsPager = NewsFeedPager()" in vm
    assert "var newsArticles: [TickerNewsArticle] { newsPager.visible }" in vm
    assert "var hasMoreNews: Bool { newsPager.hasMore }" in vm
    for gone in ("allNewsArticles", "newsDisplayCount", "newsPageSize"):
        assert gone not in vm, f"{screen}: a private copy of the paging ({gone}) came back"
    fetch = _bound(vm, _FETCH[screen])
    ok = fetch[: fetch.index("} catch {")]
    assert "limit: NewsFeedPager.serverPageSize" in _flat(ok)
    # The pager decides: a pull-to-refresh starts over, any other load keeps the reader's place.
    assert "self.newsPager.takeFirstPage(response)" in ok
    assert "resetWithFirstPage" not in vm, f"{screen}: a first page that bypasses takeFirstPage"
    merge = _bound(vm, "private func mergeEnrichment(_ enrichedArticles: [StockNewsArticle])")
    assert "newsPager.mergeEnrichment(enrichedArticles)" in merge


@_screens
def test_load_more_asks_the_server_once_the_loaded_rows_are_shown(screen):
    vm = _vm(screen)
    more = _bound(vm, "func loadMoreNews() {")
    assert "switch newsPager.requestNextPage() {" in more
    fetch_arm = more[more.index("case .fetch(let offset, let generation):"): more.index("case .revealed:")]
    assert "await fetchMoreNews(offset: offset, generation: generation)" in fetch_arm
    reveal_arm = more[more.index("case .revealed:"):]
    release = reveal_arm[reveal_arm.index("isLoadingMoreNews = false"):]
    # The sentinel is re-armed only when the throttle releases (a short list asks again).
    assert release.index("newsPager.rearmSentinel()") < release.index("}")

    page = _bound(vm, "private func fetchMoreNews(offset: Int, generation: Int) async {")
    assert f'NewsFeedPager.fetchPage(screen: "{screen}"' in page
    request = _flat(_bound(page, "NewsFeedPager.fetchPage("))  # the trailing request closure
    assert "limit: NewsFeedPager.serverPageSize, offset: offset" in request, (
        "the deeper page must ask the server for its own offset"
    )
    apply_at = page.index("newsPager.apply(outcome, offset: offset, generation: generation)")
    assert apply_at < page.index("guard applied, case .page = outcome else { return }") < page.index(
        "await enrichVisibleArticles()")

    retry = _bound(vm, "func retryMoreNews() {")
    assert "guard newsPager.loadMoreFailure != nil else { return }" in retry
    assert "loadMoreNews()" in retry


def test_the_next_offset_counts_rows_the_server_sent_not_rows_shown():
    pager = _pager()
    reset = _bound(pager, "mutating func resetWithFirstPage(")
    assert "rowsReceived = response.articles.count" in reset
    assert "generation += 1" in reset and "isLoadingMore = false" in reset
    request = _bound(pager, "mutating func requestNextPage() -> NextPage {")
    assert request.index("if articles.count > displayCount {") < request.index("guard serverHasMore else")
    assert "let offset = rowsReceived" in request
    assert "guard offset > 0, offset <= Self.maxOffset else {" in request
    apply = _bound(pager, "mutating func apply(")
    assert "guard generation == self.generation, isLoadingMore else { return false }" in apply
    page_arm = apply[apply.index("case .page(let response):"): apply.index("case .failed(let message):")]
    assert "rowsReceived = offset + response.articles.count" in page_arm
    assert page_arm.index("rowsReceived =") < page_arm.index("append(response.articles.compactMap(map))")


def test_a_failed_page_keeps_the_feed_open_and_an_empty_page_ends_it():
    apply = _bound(_pager(), "mutating func apply(")
    failed = apply[apply.index("case .failed(let message):"): apply.index("case .cancelled:")]
    assert "loadMoreFailure = message" in failed
    assert "serverHasMore" not in failed, "a failure must not read as the end of the feed"
    more = _bound(_pager(), "private static func serverSaysMore(")
    assert "(response.hasMore ?? false)" in more, "a missing has_more (older backend) is false"
    assert "!response.articles.isEmpty" in more and "rowsReceived <= maxOffset" in more


def test_appended_rows_are_deduplicated_by_their_id():
    append = _bound(_pager(), "private mutating func append(_ rows: [TickerNewsArticle]) {")
    assert "seen.insert(row.apiId).inserted" in append
    assert "Set(articles.map(\\.apiId)" in append


def test_a_page_failure_is_routed_through_app_error_and_logged():
    fetch = _bound(_pager(), "static func fetchPage(")
    catch = _bound(fetch, "} catch {")
    assert "let failure = AppError.from(error)" in catch
    assert catch.index("Task.isCancelled || failure.isCancellation") < catch.index("log.error(")
    assert "return .failed(failure.message)" in catch
    assert "localizedDescription" not in catch and "print(" not in fetch


# ── 3b. enrichment goes in capped batches (the routes refuse > 50 ids) ──────
#
# Before paging the list held at most 50 rows, so one request never carried more. Paging lets
# ~550 rows show; a run sent EVERY visible un-enriched id at once, the route answered 400
# INVALID_INPUT for the whole batch, the retry 400'd too, and the deeper rows never got a
# summary on that screen (review 2026-12-21, F1).


def test_an_enrichment_batch_never_exceeds_the_routes_cap():
    from app.schemas.news import MAX_ENRICH_ARTICLE_IDS

    m = re.search(r"static let maxEnrichIds = (\d+)\b", _pager())
    assert m, "NewsFeedPager.maxEnrichIds is gone: the batch cap has drifted"
    assert 0 < int(m.group(1)) <= MAX_ENRICH_ARTICLE_IDS, (
        f"a batch of {m.group(1)} ids is refused whole by the routes (max {MAX_ENRICH_ARTICLE_IDS})"
    )


def test_the_batch_rule_is_capped_and_skips_what_was_sent_or_declined():
    batch = _bound(_pager(), "func nextEnrichBatch(excluding attempted: Set<String>) -> [String] {")
    # Only rows on screen, the lowest first.
    assert "for article in articles.prefix(displayCount).reversed() {" in batch
    cap = batch.index("guard batch.count < Self.maxEnrichIds else { break }")
    assert cap < batch.index("batch.append(id)"), "the cap must stop the loop before an append"
    for cond in ("!article.aiProcessed", "Self.isServerRowId(id)", "!attempted.contains(id)",
                 "!enrichDeclined.contains(id)"):
        assert cond in batch, cond
    server_id = _bound(_pager(), "private static func isServerRowId(_ id: String) -> Bool {")
    assert '!id.isEmpty && !id.hasPrefix("temp_") && !id.hasPrefix("raw_")' in server_id


@_screens
def test_every_tab_sends_capped_batches_and_marks_only_the_batch_sent(screen):
    run = _bound(_vm(screen), "private func enrichVisibleArticles() async {")
    loop = _bound(run, "while !Task.isCancelled {")
    assert "newsArticles.filter" not in loop, f"{screen}: the unbounded id list came back"
    steps = ["let batch = newsPager.nextEnrichBatch(excluding: attempted)",
             "guard !batch.isEmpty else { break }",
             "attempted.formUnion(batch)",
             "articleIds: batch)",
             "newsPager.settleEnrichBatch(batch, answer: answer, "
             f'screen: "{screen}", symbol: {_SCREEN_SYMBOL[screen]})']
    at = [loop.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), f"{screen}: {dict(zip(steps, at))}"
    assert "formUnion(ids)" not in loop, "marking more than the batch sent skips the rest"
    flat = _flat(loop)
    assert re.search(r"let answer = await attemptEnrichment\([^)]*articleIds: batch\) ", flat)
    # Settled from the ANSWER (nil = the batch threw: nothing settled, the run ends).
    assert "guard let answer, newsPager.settleEnrichBatch(batch, answer: answer," in flat
    assert ") else { guard enrichAskedDuringRun else { break } continue }" in flat


@_screens
def test_a_trigger_swallowed_by_a_failed_run_is_taken_before_the_run_stops(screen):
    """Review #7: a reveal or a page that landed while a batch was out returned at the run's
    re-entrancy guard; when that batch then came back with nothing summarised (or threw) the
    run stopped, and the rows the reader had just revealed stayed bare until a trigger that
    may never come (the last scroll). The guard records the trigger; the failed batch then
    goes on, once, to the rows revealed since — never again without a new trigger."""
    vm = _vm(screen)
    assert "private var enrichAskedDuringRun = false" in vm
    run = _bound(vm, "private func enrichVisibleArticles() async {")
    flat = _flat(run)
    assert flat.startswith("{ guard !isEnrichingNews else { enrichAskedDuringRun = true return } "
                           "isEnrichingNews = true defer { isEnrichingNews = false }"), (
        f"{screen}: a trigger that finds a run out is dropped, not recorded"
    )
    loop = _bound(run, "while !Task.isCancelled {")
    reset = loop.find("enrichAskedDuringRun = false")
    assert -1 < reset < loop.index("let batch = newsPager.nextEnrichBatch(excluding: attempted)"), (
        f"{screen}: the flag is not reset as each batch is picked — one old trigger keeps a "
        f"failing run going"
    )
    assert len(re.findall(r"(?<!var )\benrichAskedDuringRun = ", vm)) == 2, (
        f"{screen}: the flag is written outside the guard and the per-batch reset"
    )
    stop = _flat(_bound(loop, "symbol: " + _SCREEN_SYMBOL[screen] + ")\n"))
    assert stop == "{ guard enrichAskedDuringRun else { break } continue }", (
        f"{screen}: a failed batch no longer goes on to rows a swallowed trigger revealed"
    )


@_screens
def test_every_tab_hands_the_answer_itself_to_the_settle(screen):
    """The retry decision and the settle read the ANSWER: a sent row a first-page merge marked
    while the batch was out said "something came back summarised", skipped the retry and
    declined every other row of the batch (review 2026-12-21, round 3)."""
    vm = _vm(screen)
    m = re.search(r"private func attemptEnrichment\([^)]*\) async -> \[StockNewsArticle\]\? \{", vm)
    assert m, f"{screen}: attemptEnrichment must return the server's answer (nil when it threw)"
    fn = _bound(vm, m.group(0))
    assert "var answer: [StockNewsArticle]?" in fn
    request = fn.index("let enrichResponse = try await")
    assert request < fn.index("answer = enrichResponse.articles") < fn.index(
        "mergeEnrichment(enrichResponse.articles)")
    assert "answer = nil" in _bound(fn, "} catch {"), "a batch that threw is not an answer"
    count = fn[fn.index("let enrichedCount"): fn.index("if enrichedCount > 0")]
    assert "NewsFeedPager.summarisedIds(in: enrichResponse.articles, sent: sent).count" in count
    assert "newsPager" not in count and "aiProcessed" not in count, (
        f"{screen}: the count must come from this answer, not from the loaded rows"
    )
    assert "return answer" in fn and fn.rstrip("}").rstrip().endswith("return answer")
    assert not re.search(r"\breturn (true|false)\b", fn)
    assert not re.search(r"\breturn\s*\n", fn), f"{screen}: a bare return in a value function"


_SETTLE = "mutating func settleEnrichBatch("


def test_a_batch_with_nothing_summarised_stops_the_run_and_records_nothing():
    pager = _pager()
    sig = _flat(pager[pager.index(_SETTLE): pager.index(") -> Bool {", pager.index(_SETTLE))])
    assert "_ batch: [String], answer: [StockNewsArticle], screen: String, symbol: String" in sig
    settle = _bound(pager, _SETTLE)
    assert "let summarised = Self.summarisedIds(in: answer, sent: sent)" in settle
    guard_at = settle.index("guard !summarised.isEmpty else {")
    stop = _bound(settle[guard_at:], "else {")
    assert "return false" in stop and "enrichDeclined" not in stop and "enrichStrikes" not in stop, (
        "an outage answer (nothing summarised) must not strike or decline the rows"
    )
    assert "Self.log.warning(" in stop, "the stop is logged, never silent"
    assert guard_at < settle.index("enrichStrikes[id] = strikes") < settle.index("enrichDeclined.insert(id)")
    assert "Self.log.info(" in settle and settle.rstrip("}").rstrip().endswith("return true")


def test_only_this_answer_counts_and_a_row_is_declined_at_the_servers_strike_count():
    """One answer leaving a row bare declined it for good: a rate-limited model still answers
    200 with rows summarised elsewhere (the sweeper, another reader) and the rest bare, and those
    rows then never got a summary on that screen (review 2026-12-21, round 3)."""
    pager = _pager()
    summarised = _bound(pager, "static func summarisedIds(in answer: [StockNewsArticle], sent: Set<String>) -> Set<String> {")
    assert "$0.isEnriched && sent.contains($0.id)" in summarised
    settle = _bound(pager, _SETTLE)
    # Judged from the answer alone: never from the loaded rows (a merge marks those), and a row
    # the answer left out takes no strike.
    assert "articles" not in settle, "the settle must not read the loaded rows"
    assert "let missed = Set(answer.map { $0.id }.filter { sent.contains($0) }).subtracting(summarised)" in settle
    loop = _bound(settle, "for id in missed {")
    assert "let strikes = enrichStrikes[id, default: 0] + 1" in loop
    assert "if strikes >= Self.enrichStrikesToDecline { enrichDeclined.insert(id) }" in loop
    assert "enrichDeclined.formUnion" not in settle, "a whole answer's misses declined at once"
    m = re.search(r"static let enrichStrikesToDecline = (\d+)\b", pager)
    server = (Path(__file__).resolve().parents[1] / "app/services/news_cache_service.py").read_text(encoding="utf-8")
    s = re.search(r"^_UNENRICHABLE_AFTER_FAILURES = (\d+)\b", server, re.M)
    assert m and s, "the client or the server strike count has drifted"
    assert int(m.group(1)) == int(s.group(1)) >= 2, "one bare answer must never decline a row"
    # A row goes in at most one batch per run (`attempted`), so each strike is a separate run.
    for screen in _SCREENS:
        loop = _bound(_bound(_vm(screen), "private func enrichVisibleArticles() async {"),
                      "while !Task.isCancelled {")
        assert loop.index("attempted.formUnion(batch)") < loop.index("articleIds: batch)")
        assert "newsPager.nextEnrichBatch(excluding: attempted)" in loop


def test_declined_rows_are_kept_across_a_merge_and_cleared_by_a_replaced_feed():
    pager = _pager()
    reset = _bound(pager, "mutating func resetWithFirstPage(")
    assert "enrichDeclined = []" in reset and "enrichStrikes = [:]" in reset
    merge = _bound(pager, "mutating func mergeFirstPage(")
    assert "enrichDeclined" not in merge and "enrichStrikes" not in merge
    # Struck in the settle only, cleared by a replacing first page only.
    assert len(re.findall(r"(?<!var )\benrichStrikes(\[id\])? = ", pager)) == 2


# ── 3c. a repeat load keeps the reader's place (review 2026-12-21, F3) ──────
#
# Closing an article (a full-screen cover) or popping a pushed screen runs the screen's `.task`
# again, which loads the first page again. It used to reset the pager: the deeper pages the
# reader had paged in were thrown away and the list fell back to ten rows. Only
# pull-to-refresh starts over now.


def test_only_a_pull_to_refresh_replaces_the_feed():
    pager = _pager()
    take = _bound(pager, "mutating func takeFirstPage(")
    merge_at = take.index("if !startsOverOnNextFirstPage, mergeFirstPage(response, map: map) { return }")
    assert merge_at < take.index("resetWithFirstPage(response, map: map)")
    mark = _bound(pager, "mutating func startOverOnNextFirstPage() {")
    assert "startsOverOnNextFirstPage = true" in mark
    # Kept until a first page REPLACES the feed (a failed pull still starts over next time);
    # a merge never consumes it.
    assert "startsOverOnNextFirstPage = false" in _bound(pager, "mutating func resetWithFirstPage(")
    assert "startsOverOnNextFirstPage" not in _bound(pager, "mutating func mergeFirstPage(")
    # Set by the mark, cleared by a replacing first page, written nowhere else.
    assert len(re.findall(r"(?<!var )startsOverOnNextFirstPage = ", pager)) == 2


def test_a_merged_first_page_keeps_the_deep_pages_and_never_moves_the_offset():
    merge = _bound(_pager(), "mutating func mergeFirstPage(")
    for gone in ("generation", "articles = []", "Self.revealStep", "isLoadingMore", "serverHasMore"):
        assert gone not in merge, f"a merge must keep {gone!r} (a reset's job)"
    # It places the page only when the rows under the new ones ARE the loaded head.
    assert "let at = response.articles.firstIndex(where: { $0.id == anchor })" in merge
    for check in ("below.first?.apiId == anchor", "below.count <= articles.count",
                  "zip(below, articles).allSatisfy({ $0.apiId == $1.apiId })",
                  "seen.insert(row.apiId).inserted"):
        assert check in merge, check
    insert = merge.index("articles.insert(contentsOf: newer, at: 0)")
    assert merge.rfind("return false") < insert, "every refusal must come before the first write"
    tail = merge[insert:]
    assert "displayCount = min(articles.count, displayCount + newer.count)" in tail
    assert "mergeEnrichment(Array(response.articles[at...]))" in tail


def test_the_next_offset_is_moved_only_by_a_reset_and_a_deeper_page():
    """`rowsReceived += at` in the merge skipped stories for good (review 2026-12-21, round 3):
    a deeper page applied after the head grew is already counted in the server's NEW state, and a
    head row the client dropped (no headline) was already counted by the first page — every
    re-appear then pushed the next offset past rows never shown. Unmoved, the next page repeats at
    most the merged rows, and `append` drops a repeat by its id."""
    pager = _pager()
    assert "rowsReceived" not in _bound(pager, "mutating func mergeFirstPage(")
    writes = re.findall(r"(?<!var )\browsReceived\s*[-+*/]?=(?!=)", pager)
    assert len(writes) == 2, f"rowsReceived is written outside the reset and apply: {writes}"
    assert "rowsReceived = response.articles.count" in _bound(pager, "mutating func resetWithFirstPage(")
    assert "rowsReceived = offset + response.articles.count" in _bound(pager, "mutating func apply(")
    # The repeats a later page brings are dropped by id (a row with no id is never matched).
    append = _bound(pager, "private mutating func append(_ rows: [TickerNewsArticle]) {")
    assert "if row.apiId.isEmpty || seen.insert(row.apiId).inserted {" in append


def test_a_merge_anchors_and_compares_only_server_row_ids():
    """During a cache outage every row id is positional (`raw_{i}`, `temp_{i}`): a newer
    fallback page with different stories under the same ids passed every check, merged nothing
    and kept the stale list until a pull (review 2026-12-21, round 3)."""
    merge = _bound(_pager(), "mutating func mergeFirstPage(")
    flat = _flat(merge)
    assert "guard let anchor = articles.first?.apiId, Self.isServerRowId(anchor)," in flat
    assert "below.allSatisfy({ Self.isServerRowId($0.apiId) })" in flat
    assert "guard Self.isServerRowId(row.apiId), seen.insert(row.apiId).inserted else { return false }" in flat
    insert = merge.index("articles.insert(contentsOf: newer, at: 0)")
    for check in ("Self.isServerRowId(anchor)", "below.allSatisfy({ Self.isServerRowId($0.apiId) })",
                  "guard Self.isServerRowId(row.apiId)"):
        assert merge.index(check) < insert, f"{check} must refuse before the first write"
    # A refused merge replaces the feed (a placeholder feed is always replaced).
    take = _bound(_pager(), "mutating func takeFirstPage(")
    assert "if !startsOverOnNextFirstPage, mergeFirstPage(response, map: map) { return }" in take


@_screens
def test_pull_to_refresh_starts_over_and_every_other_load_keeps_the_place(screen):
    vm = _vm(screen)
    refresh = _bound(vm, "func refresh() async {")
    mark = "newsPager.startOverOnNextFirstPage()"
    # Marked right before the first page is loaded again, and by pull-to-refresh ONLY: the
    # load the screen's `.task` runs again on re-appear, and the retries, keep the place.
    at = refresh.find(mark)
    assert -1 < at < refresh.find(_REFRESH_LOAD[screen], at), f"{screen}: refresh must mark first"
    assert vm.count(mark) == 1, f"{screen}: only pull-to-refresh may start the feed over"


def test_a_stock_pull_that_joins_a_load_still_loads_the_news():
    """`loadTickerData()` JOINS a load still in flight, whose news often landed long before its
    slow tabs end: the pull refreshed no news, and its mark waited for the next re-appear to
    throw the reader's deep pages away (review 2026-12-21, round 3). The other four screens
    await their own news load right after marking."""
    vm = _vm("Ticker")
    refresh = _bound(vm, "func refresh() async {")
    steps = ["newsPager.startOverOnNextFirstPage()",
             "let joinsLoad = loadTask.map { !$0.isCancelled } ?? false",
             "loadTickerData()",
             "if joinsLoad, !isNewsLoading {",
             "await loadTask?.value"]
    at = [refresh.find(s) for s in steps]
    assert -1 not in at and at == sorted(at), dict(zip(steps, at))
    # The news load runs only when the pull joined AND no news load is in flight (whose first
    # page takes the mark): never a second request beside it.
    gate = _bound(refresh, "if joinsLoad, !isNewsLoading {")
    assert _flat(gate) == "{ await fetchStockNews(tickerSymbol) }"
    # `joinsLoad` is the coalescer's own join condition.
    load = _bound(vm, "func loadTickerData() {")
    assert "if let existing = loadTask, !existing.isCancelled {" in load
    # The flag the gate reads is raised before the first page is asked for and lowered only
    # after it is placed (or the load failed).
    fetch = _bound(vm, _FETCH["Ticker"])
    assert fetch.index("self.isNewsLoading = true") < fetch.index("try await stockRepository.getStockNews(")
    ok = fetch[: fetch.index("} catch {")]
    assert ok.index("self.newsPager.takeFirstPage(response)") < ok.index("self.isNewsLoading = false")


# ── 3d. no enrichment batch once the screen is gone (review 2026-12-21, round 3) ──
#
# A run is an unstructured task holding the view model, and its loop checked only the tab: a
# reader who flung through deep pages and popped the screen kept paying for every remaining
# 20-id batch. An article's full-screen cover fires the screen's onDisappear too, so the run is
# gated on a visibility flag (not cancelled) and started again when the screen re-appears.


@_screens
def test_every_tab_sends_a_batch_only_while_its_screen_is_on_screen(screen):
    vm = _vm(screen)
    assert "private var isScreenVisible = false" in vm
    appear = _bound(vm, "func screenAppeared() {")
    order = [appear.find(s) for s in ("isScreenVisible = true",
                                       "guard selectedTab == .news else { return }",
                                       "Task { await enrichVisibleArticles() }")]
    assert -1 not in order and order == sorted(order), f"{screen}: the run must start again on return"
    assert _flat(_bound(vm, "func screenDisappeared() {")) == "{ isScreenVisible = false }"
    # Written by the two hooks only.
    assert len(re.findall(r"(?<!var )\bisScreenVisible = ", vm)) == 2
    loop = _bound(_bound(vm, "private func enrichVisibleArticles() async {"), "while !Task.isCancelled {")
    gate = "guard isScreenVisible, attempted.isEmpty || selectedTab == .news else { break }"
    assert gate in loop and loop.index(gate) < loop.index("newsPager.nextEnrichBatch(excluding: attempted)")
    m = re.search(r"private func attemptEnrichment\([^)]*\) async -> \[StockNewsArticle\]\? \{", vm)
    attempt = _bound(vm, m.group(0))
    retry = "guard attempt == 1 || isScreenVisible else { break }"
    assert retry in attempt and attempt.index(retry) < attempt.index("let enrichResponse = try await"), (
        f"{screen}: the retry is a request too"
    )


@_screens
def test_every_screen_reports_its_appear_and_disappear(screen):
    view = _bound(_code(f"Views/Screens/{screen}DetailView.swift"), f"struct {screen}DetailView: View {{")
    def blocks(hook):
        return [_bound(view[m.start():], hook) for m in re.finditer(re.escape(hook), view)]
    # On the screen's own lifecycle hooks (the ones that stop the live price), not a tab's.
    gone = [b for b in blocks(".onDisappear {") if "viewModel.stopLivePriceUpdates()" in b]
    assert len(gone) == 1 and "viewModel.screenDisappeared()" in gone[0], f"{screen}: onDisappear"
    shown = [b for b in blocks(".onAppear {") if "viewModel.screenAppeared()" in b]
    assert len(shown) == 1, f"{screen}: onAppear must report the screen back"
    assert _code(f"Views/Screens/{screen}DetailView.swift").count("viewModel.screenAppeared()") == 1


# ── 4. the screen's own chip: highlighted, not tappable, never pushed ────────


def test_the_own_symbol_chip_is_highlighted_and_not_a_button():
    row = _bound(_code("Views/Molecules/TickerNewsRelatedTickers.swift"),
                 "struct TickerNewsRelatedTickers: View {")
    each = _bound(row, "ForEach(tickers, id: \\.self) {")
    assert "let isOwn = NewsTickerChip.isOwnSymbol(ticker, ownChipSymbol: currentTicker)" in each
    button = each[each.index("if let onTickerTap, !isOwn {"): each.index("} else {")]
    assert "Button(" in button
    plain = _bound(each, "} else {")
    assert "RelatedTickerChip(symbol: ticker, isHighlighted: isOwn)" in plain
    assert "Button(" not in plain


def test_the_news_tab_hands_the_chip_row_the_own_symbol_in_pair_form():
    content = _bound(_code("Views/Organisms/TickerNewsContent.swift"), "struct TickerNewsContent: View {")
    card = _bound(content, "TickerNewsCard(", "()")
    assert "currentTicker: ownChipSymbol," in card
    own = _bound(content, "private var ownChipSymbol: String {")
    assert "NewsTickerChip.ownChipSymbol(currentTicker, assetType: assetType)" in own


def test_a_pair_root_is_matched_only_for_a_coin_or_a_commodity():
    chip = _chip()
    own = _bound(chip, "static func ownChipSymbol(_ screenSymbol: String, assetType: MarketTickerType)")
    assert "case .crypto, .commodity:" in own and "CryptoSymbol.pair(screenSymbol)" in own
    match = _bound(chip, "static func isOwnSymbol(_ chip: String, ownChipSymbol: String?) -> Bool {")
    assert "if candidate == own { return true }" in match
    arms = _bound(match, "switch MarketTickerType.resolve(nil, symbol: own) {")
    strip = arms[arms.index("case .crypto, .commodity:"): arms.index("case .stock, .etf, .index:")]
    assert "pairRoot(candidate) == root" in strip and "!root.isEmpty" in strip
    assert "return false" in arms[arms.index("case .stock, .etf, .index:"):], (
        "an equity, ETF or index symbol must never match by a stripped root (CL is not crude)"
    )
    root = _bound(chip, "private static func pairRoot(_ symbol: String) -> String {")
    assert 'for suffix in ["USDT", "USD"] where symbol.count > suffix.count' in root


def test_a_tap_on_the_own_chip_goes_nowhere():
    selection = _bound(_chip(), "static func selection(")
    assert "!isOwnSymbol(symbol, ownChipSymbol: ownChipSymbol) else { return nil }" in _flat(selection)
    assert 'SearchSelection(symbol: symbol, type: knownType ?? "stock")' in selection


@_screens
def test_every_tab_routes_a_chip_through_the_one_shared_helper(screen):
    tap = _bound(_vm(screen), "func handleNewsTickerTap(_ ticker: String)")
    want = (f"newsPager.tickerSelection( for: ticker, screenSymbol: {_SCREEN_SYMBOL[screen]}, "
            f"assetType: {_ASSET[screen]} )")
    assert _flat(want).replace("( ", "(").replace(" )", ")") in _flat(tap).replace("( ", "(").replace(" )", ")")
    assert 'type: "stock")' not in tap, "the class the server gave the chip is dropped"
    if screen in ("Ticker", "Index"):
        # Their pending navigation is a bare String: the screen pushes the selection instead.
        call = _flat(_bound(_code(f"Views/Screens/{screen}DetailView.swift"), "TickerNewsContent(", "()"))
        assert ("onRelatedTickerTap: { ticker in if let selection = viewModel.handleNewsTickerTap(ticker) "
                "{ selectedSearchResult = selection } }") in call
    else:
        assert "else { return }" in _flat(tap) and "pendingTickerNavigation = selection" in tap


# ── 5. a deep link straight to News starts in the loading state ─────────────


@_screens
def test_news_starts_loading_on_every_tab(screen):
    assert re.search(r"@Published var isNewsLoading: Bool = true\b", _vm(screen)), (
        f"{screen}: news must start loading, or a deep link to News flashes 'No News Available'"
    )


# ── 6. the tab draws a spinner, a retry row, or a re-armable sentinel ───────


def test_the_footer_is_a_retry_row_a_spinner_or_the_sentinel():
    body = _bound(_bound(_code("Views/Organisms/TickerNewsContent.swift"),
                         "struct TickerNewsContent: View {"), "var body: some View {")
    order = [body.find(s) for s in ("if let loadMoreFailureMessage {",
                                     "} else if isLoadingMore {",
                                     "} else if hasMoreNews {")]
    assert -1 not in order and order == sorted(order)
    retry = body[order[0]: order[1]]
    assert "InlineRetryNotice(" in retry and "onRetryLoadMore?()" in retry
    assert ".frame(minHeight: Self.footerRowHeight)" in retry
    spinner = body[order[1]: order[2]]
    assert "ProgressView()" in spinner and ".frame(height: Self.footerRowHeight)" in spinner
    sentinel = _bound(body[order[2]:], "} else if hasMoreNews {")
    # Re-armed by the token while it is really on screen (2026-12-28). A new `.id` per token hoped
    # for a second `onAppear`, which a fast flick did not always bring: the list stopped at 20 or
    # 30 of 50 (test_ios_app_check_2026_12_28_alerts_ios.py holds the rules of that ask).
    assert ".onScrollVisibilityChange(threshold: 0.01) { visible in" in sentinel
    assert "if visible { onLoadMore?() }" in sentinel
    assert ".onChange(of: loadMoreToken)" in body[order[2]:]
    assert body.startswith("{") and "LazyVStack" in _bound(
        _code("Views/Organisms/TickerNewsContent.swift"), "var body: some View {")


@_screens
def test_every_screen_hands_the_paging_state_to_the_news_tab(screen):
    call = _flat(_bound(_code(f"Views/Screens/{screen}DetailView.swift"), "TickerNewsContent(", "()"))
    for arg in (f"assetType: {_ASSET[screen]}",
                "isLoadingMore: viewModel.newsPager.isLoadingMore",
                "loadMoreFailureMessage: viewModel.newsPager.loadMoreFailure",
                "onRetryLoadMore: { viewModel.retryMoreNews() }",
                "loadMoreToken: viewModel.newsPager.sentinelToken"):
        assert arg in call, f"{screen}: {arg}"


# ── 7. the repository: page 0 only, fenced, and kept current by enrichment ──


@pytest.mark.parametrize("sig, key, enrich", [
    ("func getStockNews(ticker: String, limit: Int = 50, offset: Int = 0)", '"news_\\(ticker)"',
     "func enrichStockNews("),
    ("func getCryptoNews(symbol: String, limit: Int = 50, offset: Int = 0)", '"crypto_news_\\(symbol)"',
     "func enrichCryptoNews("),
    ("func getETFNews(symbol: String, limit: Int = 50, offset: Int = 0)", '"etf_news_\\(symbol)"',
     "func enrichETFNews("),
])
def test_only_the_first_page_is_cached_and_every_write_is_fenced(sig, key, enrich):
    repo = _repository()
    fn = _bound(repo, sig)
    assert f"let cacheKey = {key}" in fn
    assert "let isFirstPage = offset <= 0" in fn
    assert "if isFirstPage, let cached: TickerNewsFeedResponse = getCached(cacheKey" in fn
    capture, request = fn.find("let epoch = cacheFence"), fn.find("apiClient.request(")
    assert -1 not in (capture, request) and capture < request
    write = _bound(fn, "if isFirstPage {")
    assert "setCache(cacheKey, value: response, ifEpoch: epoch)" in write
    assert fn.count("setCache(") == 1, "a deeper page must never be cached"
    assert "offset: max(0, offset)" in fn
    merge = _bound(repo, enrich)
    assert f"mergeEnrichmentIntoCachedNews({key}, enriched: response.articles)" in merge


def test_the_cached_first_page_keeps_its_age_when_enrichment_is_merged():
    fn = _bound(_repository(), "private func mergeEnrichmentIntoCachedNews(")
    assert "guard let entry = cache[cacheKey]" in fn, "only an entry still cached may change"
    assert "timestamp: entry.timestamp, maxAge: entry.maxAge" in _flat(fn)
    assert "$0.isEnriched" in fn and "applyingEnrichment(row)" in fn


# ── 8. the error code, the protocol and the time label ───────────────────────


def test_news_unavailable_maps_to_a_typed_retryable_error():
    mapper = _bound(_code("Core/Utilities/AppError.swift"),
                    "private static func mapAPIError(_ error: APIError) -> AppError {")
    branch = _bound(mapper, 'if code == "NEWS_UNAVAILABLE" {')
    assert "return .apiError(code: code, message: message)" in branch


def test_the_protocol_and_its_mock_take_the_offset():
    repo = _repository()
    proto = _bound(repo, "protocol StockRepositoryProtocol")
    assert "func getStockNews(ticker: String, limit: Int, offset: Int) async throws -> TickerNewsFeedResponse" in proto
    mock = _bound(repo, "class MockStockRepository")
    fn = _bound(mock, "func getStockNews(ticker: String, limit: Int, offset: Int)")
    assert "guard offset <= 0 else {" in fn and "hasMore: false" in fn


def test_the_time_label_counts_calendar_days_and_prints_the_year():
    label = _bound(_code("Models/TickerNewsModels.swift"), "static func label(")
    assert "calendar.isDate(date, inSameDayAs: now)" in label
    assert "calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)" in _flat(label)
    assert 'if days <= 1 { return "Yesterday" }' in label
    assert "(sameYear ? dayFormatter : dayYearFormatter)" in label
    assert "DateFormatter()" not in label, "a formatter built per call, per row, per frame"
    labels = _bound(_code("Models/TickerNewsModels.swift"), "enum TickerNewsTimeLabel {")
    assert 'makeFormatter(template: "MMMdyyyy")' in labels
    assert "f.locale = .autoupdatingCurrent" in labels and "f.timeZone = .autoupdatingCurrent" in labels
