"""Emerging Frontiers on iOS: the day badges (card and page), the chart's month labels, the top bar.

Owner, 2026-12-20: "keep the 1.5% today only" (the 1-month line under a green day badge was
red, so the card contradicted itself), then "let's remove the "Fri"" on the cards, and
"remove the 0.04% Fri on the companies. we already have it on the top". For the chart on the theme page, "show 3 month
only, the left, the middle and the right, on the bottom".

The wording is EXECUTED with `xcrun swift -` (there is no XCTest target); the layout traps are
comment-stripped, brace-bounded scans.
"""
import re
import shutil
import subprocess

import pytest

from test_ios_themes_carousel_guards import IOS, TILE, _block_after, _code, _swift_func

MODELS = IOS / "Models/HomeDashboardModels.swift"
DETAIL_MODELS = IOS / "Models/ThemeDetailModels.swift"
REPO = IOS / "Core/Repositories/HomeRepository.swift"
VIEW = IOS / "Views/Screens/ThemeDetailView.swift"
VM = IOS / "ViewModels/ThemeDetailViewModel.swift"
BADGE = IOS / "Views/Atoms/DayChangeBadge.swift"
HOME = IOS / "Views/Screens/HomeDashboardView.swift"
CARD = IOS / "Views/Molecules/ThemePerformanceCard.swift"
CHANGES = IOS / "Views/Molecules/ThemeChangesCard.swift"

HARNESS = r"""
func at(_ iso: String) -> Date { ISO8601DateFormatter().date(from: iso)! }
func check(_ name: String, _ got: String?, _ want: String?) {
    print(got == want ? "ok|\(name)" : "BAD|\(name)|got \(got ?? "nil")|want \(want ?? "nil")")
}
// The printed number and its colour.
check("up", ThemeDayChange.text(1.53), "+1.53%")
check("two decimals, always", ThemeDayChange.text(-1.3), "-1.30%")
check("rounded", ThemeDayChange.text(1.537), "+1.54%")
check("small", ThemeDayChange.text(0.03), "+0.03%")
check("large", ThemeDayChange.text(1234.5), "+1234.50%")
check("down", ThemeDayChange.text(-1.25), "-1.25%")
check("tiny loss", ThemeDayChange.text(-0.004), "+0.00%")
check("zero", ThemeDayChange.text(0), "+0.00%")
check("nil", ThemeDayChange.text(nil), "")
check("nan", ThemeDayChange.text(.nan), "")
check("inf", ThemeDayChange.text(.infinity), "")
for v in [-0.004, -0.00499, -0.005, -0.006, -0.04, -0.05, 0.0, 0.04, 3.0, -3.0, -1e-12] {
    let plus = ThemeDayChange.text(v).hasPrefix("+")
    check("sign of \(v)", "\(ThemeDayChange.readsNonNegative(v))", "\(plus)")
}
// The day it is about, in New York — whatever zone the phone is in.
let fri = "2026-12-18"
func today(_ day: String?, _ now: String) -> String { "\(ThemeDayChange.isToday(day, now: at(now)))" }
check("same day", today(fri, "2026-12-18T20:00:00Z"), "true")
check("late evening ET, next day UTC", today(fri, "2026-12-19T04:30:00Z"), "true")
check("just past midnight ET", today(fri, "2026-12-19T05:30:00Z"), "false")
check("sunday", today(fri, "2026-12-20T17:00:00Z"), "false")
check("a future day", today("2026-12-21", "2026-12-20T17:00:00Z"), "false")
check("nil day", today(nil, "2026-12-20T17:00:00Z"), "false")
check("garbage", today("yesterday", "2026-12-20T17:00:00Z"), "false")
check("empty", today("", "2026-12-20T17:00:00Z"), "false")
// Whose number the page shows: the tapped card's, until the page is reloaded.
let friday = ThemeDayMove(text: "+1.5%", day: fri, isPositive: true)
let page = ThemeDayMove(text: "+1.4%", day: fri, isPositive: true)
let monday = ThemeDayMove(text: "-2.0%", day: "2026-12-21", isPositive: false)
func shown(_ p: ThemeDayMove?, _ c: ThemeDayMove?, _ r: Bool) -> String? { ThemeDayMove.shown(page: p, card: c, reloaded: r)?.text }
check("opens as the card", shown(page, friday, false), "+1.5%")
check("reloaded", shown(page, friday, true), "+1.4%")
check("another day", shown(monday, friday, false), "-2.0%")
check("older server", shown(nil, friday, false), "+1.5%")
check("older server, reloaded", shown(nil, friday, true), "+1.5%")
check("no card number", shown(page, nil, false), "+1.4%")
check("neither", shown(nil, nil, false), nil)
// Three labels under the chart, or none.
func joined(_ d: [String]?) -> String { Labels.labels(d).joined(separator: " / ") }
check("a year", joined(["2025-12-17", "2026-06-18", "2026-12-17"]), "Dec 2025 / Jun 2026 / Dec 2026")
check("first of a month", joined(["2025-12-01", "2026-06-01", "2026-12-01"]), "Dec 2025 / Jun 2026 / Dec 2026")
check("a short chart", joined(["2026-11-17", "2026-12-02", "2026-12-17"]), "Nov 17 / Dec 2 / Dec 17")
check("two", joined(["2025-12-17", "2026-12-17"]), "")
check("one unreadable", joined(["2025-12-17", "x", "2026-12-17"]), "")
check("extra unreadable", joined(["2025-12-17", "x", "2026-06-18", "2026-12-17"]), "")
check("none", joined(nil), "")
// An older backend sends no dates: a full year is worked out from the last session.
func worked(_ end: String?, _ year: Bool) -> String { joined(Labels.yearDates(endingOn: end, hasFullYear: year)) }
check("worked out", worked("2026-12-18", true), "Dec 2025 / Jun 2026 / Dec 2026")
check("month end", worked("2026-08-31", true), "Aug 2025 / Feb 2026 / Aug 2026")
check("leap day", worked("2028-02-29", true), "Feb 2027 / Aug 2027 / Feb 2028")
check("less than a year", worked("2026-12-18", false), "")
check("no last session", worked(nil, true), "")
check("garbage session", worked("soon", true), "")
// Market cap steps where the smaller unit would print 1000.0.
check("T", Cap.marketCap(999.96e9), "1.0T Cap")
check("B", Cap.marketCap(999.94e9), "999.9B Cap")
check("B from M", Cap.marketCap(999.96e6), "1.0B Cap")
check("M", Cap.marketCap(999.94e6), "999.9M Cap")
check("cap nan", Cap.marketCap(.nan), "")
// The note is always about a named, finished day.
check("note", Note(asOf: ThemeReviewDate.parse("2026-12-18")).title, "Why it moved on Dec 18")
check("undated note", Note(asOf: nil).title, "Why it moved")
// Its badge: the number of the note's own day, or none.
func explained(_ note: String?, _ day: String?) -> String? {
    Note(asOf: ThemeReviewDate.parse(note)).explained(ThemeDayMove(text: "+1.51%", day: day, isPositive: true))?.text
}
check("the note's own day", explained("2026-12-18", "2026-12-18"), "+1.51%")
check("next session: on the other card", explained("2026-12-18", "2026-12-21"), nil)
check("an older number", explained("2026-12-18", "2026-12-17"), nil)
check("a number with no day", explained("2026-12-18", nil), nil)
check("an undated note", explained(nil, "2026-12-18"), nil)
check("undated both", explained(nil, nil), nil)
check("no number", Note(asOf: ThemeReviewDate.parse("2026-12-18")).explained(nil)?.text, nil)
// Exactly one of the two cards carries the number, whatever the days are.
for day in ["2026-12-17", "2026-12-18", "2026-12-21"] {
    for note in ["2026-12-18", nil] as [String?] {
        let both = ThemeMovers.isNews(day: day, note: ThemeReviewDate.parse(note)) && explained(note, day) != nil
        check("once only \(day) \(note ?? "-")", "\(both)", "false")
    }
}
// What moved: the two largest each way, by the printed number.
func names(_ m: [ThemeMovers.Mover]) -> String { m.map { "\($0.ticker) \($0.text)" }.joined(separator: ", ") }
let movers = ThemeMovers([("FCX", 0.8), ("MP", 6.1), ("SGML", -3.2), ("DNN", 4.3), ("RIO", -0.07), ("LAC", -9.5), ("PLL", nil)])
check("gains", names(movers.gains), "MP +6.10%, DNN +4.30%")
check("drops", names(movers.drops), "LAC -9.50%, SGML -3.20%")
let odd = ThemeMovers([("A", .nan), ("B", .infinity), ("C", 0), ("D", 0.004), ("E", -0.004), ("", 5)])
check("nothing to name", "\(odd.isEmpty)", "true")
check("empty list", "\(ThemeMovers([]).isEmpty)", "true")
let tied = ThemeMovers([("B", 2.001), ("A", 2.0), ("C", 2.002)])
check("a printed tie goes by ticker", names(tied.gains), "A +2.00%, B +2.00%")
check("one way only", "\(tied.drops.count)", "0")
// …shown only while the numbers are newer than the note.
func news(_ day: String?, _ note: String?) -> String { "\(ThemeMovers.isNews(day: day, note: ThemeReviewDate.parse(note)))" }
check("monday's session, friday's note", news("2026-12-21", "2026-12-18"), "true")
check("the note has caught up", news("2026-12-18", "2026-12-18"), "false")
check("the note is newer", news("2026-12-17", "2026-12-18"), "false")
check("no note yet", news("2026-12-21", nil), "true")
check("no day", news(nil, "2026-12-18"), "false")
check("no day, no note", news(nil, nil), "false")
check("title live", ThemeMovers.title(day: "2026-12-21", now: at("2026-12-21T17:00:00Z"), isOpen: true), "What's moving today")
check("title after the close", ThemeMovers.title(day: "2026-12-21", now: at("2026-12-21T21:30:00Z"), isOpen: false), "What moved today")
check("title after midnight", ThemeMovers.title(day: "2026-12-21", now: at("2026-12-22T06:00:00Z"), isOpen: false), "What moved on Dec 21")
check("yesterday's numbers, market open", ThemeMovers.title(day: "2026-12-21", now: at("2026-12-22T14:31:00Z"), isOpen: true), "What moved on Dec 21")
check("title undated", ThemeMovers.title(day: nil, now: at("2026-12-21T17:00:00Z"), isOpen: true), "What moved")
print("DONE")
"""


def _decl(path, anchor: str) -> str:
    code = _code(path)
    return anchor + " " + _block_after(code, anchor)


@pytest.fixture(scope="module")
def swift_output() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable")
    detail = _code(DETAIL_MODELS)
    source = "\n".join([
        "import Foundation",
        _decl(MODELS, "enum ThemeReviewDate"),
        _decl(MODELS, "enum ThemeDayChange"),
        _decl(MODELS, "struct ThemeDayMove"),
        "enum Labels {", _swift_func(detail, "static func labels(_ dates: [String]?)"),
        _swift_func(detail, "static func yearDates(endingOn asOf: String?, hasFullYear: Bool)"), "}",
        "enum Cap {", _swift_func(detail, "static func marketCap(_ cap: Double?)"), "}",
        "struct Note { let asOf: Date?",
        "var title: String " + _block_after(_block_after(detail, "struct ThemeInsight {"), "var title: String"),
        _swift_func(detail, "func explained(_ move: ThemeDayMove?)"), "}",
        _decl(DETAIL_MODELS, "struct ThemeMovers"),
        HARNESS,
    ])
    proc = subprocess.run(["xcrun", "swift", "-"], input=source, text=True,
                          capture_output=True, timeout=240)
    assert "DONE" in proc.stdout, proc.stdout + proc.stderr[-2000:]
    return proc.stdout


def test_every_wording_case(swift_output):
    bad = [l for l in swift_output.splitlines() if l.startswith("BAD")]
    assert bad == []
    assert sum(l.startswith("ok|") for l in swift_output.splitlines()) >= 70


def test_the_note_names_its_day_and_the_live_card_stands_above_it():
    """Owner, 2026-12-20: "keep both of them showing. and with clear title like why it moved on
    Dec 18". The note is a day old during the next session, so it never says "moving"."""
    card = _code(IOS / "Views/Molecules/ThemeInsightCard.swift")
    assert "Label(insight.title, systemImage: AppSymbols.ai)" in card
    assert "ThemeReviewDate" not in card.split("#Preview")[0], "the day is in the title already"
    # The loaded page's sections (since 2026-12-21 in their own builder: the page's first frame
    # draws the hero over a skeleton, `test_ios_theme_detail_instant_paint_guards.py`).
    page = _block_after(_code(VIEW), "private func liveSections(_ detail: ThemeDetail) -> some View")
    assert "liveSections(detail)" in _block_after(_code(VIEW), "private var content: some View")
    live = page.find("ThemeMovers.isNews(day: move.day, note: detail.insight?.asOf)")
    assert 0 < live < page.find("ThemeTodayCard(") < page.find("ThemeInsightCard(")
    for path in (IOS / "Views").rglob("*.swift"):
        assert "Why it's moving" not in _code(path), path


def test_a_partial_list_never_names_a_biggest_mover():
    """Free is sent five companies: the theme's real biggest mover may be withheld."""
    show = _block_after(_code(DETAIL_MODELS), "func toDisplay() -> ThemeDetail")
    assert "lockedCompanies > 0 ? []" in show and "movers: movers" in show
    today = _code(IOS / "Views/Molecules/ThemeTodayCard.swift")
    assert "companyCount: detail.companies.count + detail.lockedCompanyCount" in _code(VIEW)
    assert ".fill(AppColors.cardBackgroundLight)" in today and "opacity(" not in today
    assert "DayChangeBadge(text: move.text, isPositive: move.isPositive)" in today
    # Owner, 2026-12-20: "during the market hours, we use "moving"". Past tense from the bell,
    # also on a page left open across it.
    title = _block_after(today, "TimelineView(.everyMinute)")
    assert "isOpen: MarketHoursUtil.isRegularSessionOpen()" in title


# ── The card ───────────────────────────────────────────────────────────────────────────

def test_the_card_shows_one_number_and_no_day():
    """Every card is about the same day, so eight times "Fri" said nothing."""
    tile = _code(TILE)
    assert "DayChangeBadge(text: theme.changeText, isPositive: theme.isPositive)" in tile
    assert "changeDay" not in tile
    for gone in ("TintedSparkline", "trendLine", "past month", "theme.trend"):
        assert gone not in tile, f"{gone}: a month's line under a day's number contradicts it"


def test_the_page_shows_the_cards_number_once_and_not_beside_companies():
    """Owner, 2026-12-20: "remove the 0.04% Fri on the companies. we already have it on the top"."""
    view = _code(VIEW)
    assert "DayChangeBadge(" not in view and 'Text("Companies")' in view
    assert "ThemeTodayCard(move: move," in view
    # "Add the badge": on evenings and weekends that card is hidden, so the note carries it.
    assert "move: detail.isEmpty ? nil : insight.explained(shownMove(detail))" in view
    note = _code(IOS / "Views/Molecules/ThemeInsightCard.swift")
    assert "DayChangeBadge(text: move.text, isPositive: move.isPositive)" in _block_after(note, "if let move")
    assert ("ThemeDayMove.shown(page: detail.dayMove, card: cardMove, reloaded: viewModel.reloaded)"
            in _block_after(view, "private func shownMove("))
    # The tapped card's number travels with the tap (beside its hero seed, 2026-12-21).
    home = _code(HOME)
    assert re.search(r"ThemeDetailTarget\(\s*slug: theme\.slug, cardMove: theme\.dayMove,", home)
    assert "ThemeDetailView(slug: target.slug, cardMove: target.cardMove, seed: target.seed)" in home
    load = _block_after(_code(VM), "func load() async")
    assert 0 < load.find("reloaded = detail != nil") < load.find("detail = fresh")
    # Both badges are the one atom, on opaque fills with the ink those fills declare.
    badge = _code(BADGE)
    assert "isPositive ? AppColors.gainFill : AppColors.lossFill" in badge
    assert "AppColors.textOnFill" in badge and "opacity" not in badge


def test_the_pages_own_number_is_rounded_like_the_cards():
    show = _block_after(_code(DETAIL_MODELS), "func toDisplay() -> ThemeDetail")
    assert "ThemeDayChange.text(changePercent)" in show
    assert "isPositive: ThemeDayChange.readsNonNegative(changePercent)" in show
    assert "day: changeDate" in show and "dayMove: dayMove" in show


def test_the_repository_rounds_before_it_picks_the_colour():
    mapping = _block_after(_code(REPO), "private static func mapThemes(")
    assert "changeText: ThemeDayChange.text(t.changePercent)" in mapping
    assert "isPositive: ThemeDayChange.readsNonNegative(t.changePercent)" in mapping
    assert "changeDay: t.changeDate" in mapping


# ── The chart ──────────────────────────────────────────────────────────────────────────

def test_the_chart_draws_three_labels_only_when_there_are_three():
    card = _code(CARD)
    assert "if performance.chartLabels.count == 3 {" in card
    assert ".chartXScale(domain: 0...max(performance.themeSeries.count - 1, 1))" in card
    labels = _block_after(card, "private var timeLabels: some View")
    for i, side in enumerate(("leading", "center", "trailing")):
        assert f"Text(labels[{i}]).frame(maxWidth: .infinity, alignment: .{side})" in labels


def test_the_returns_line_up_with_the_dates():
    """Owner: "move 1Y to the right. and YTD should be at the middle"."""
    card = _code(CARD)
    side = _block_after(card, "private static func side(_ index: Int, of count: Int)")
    assert "if index == 0 { return .leading }" in side
    assert "return index == count - 1 ? .trailing : .center" in side
    assert "VStack(alignment: side, spacing: 4)" in card
    assert ".frame(maxWidth: .infinity, alignment: Alignment(horizontal: side, vertical: .top))" in card


def test_the_date_is_printed_once():
    """Owner: "Remove the lower one" (two "Dec 18", one card apart). It stays when no note
    above carries a date, or the numbers would have none."""
    card = _code(CARD)
    line = _block_after(card, "private var basisLine: String")
    assert "if showsDate, let asOf = performance.asOf {" in line
    assert "ThemeReviewDate.short" not in card.replace(line, "")
    assert "showsDate: detail.insight?.asOf == nil)" in _code(VIEW)


def test_a_dropped_point_drops_the_labels():
    init = _block_after(_code(DETAIL_MODELS), "init?(dto: ThemePerformanceDTO)")
    assert "themeSeries.count == (dto.themeSeries ?? []).count" in init
    assert "complete ? Self.labels(dates) : []" in init


def test_the_servers_own_dates_win_and_an_empty_list_stays_empty():
    """`[]` is the server refusing to name the days; only a MISSING key is an older backend."""
    init = _block_after(_code(DETAIL_MODELS), "init?(dto: ThemePerformanceDTO)")
    assert "dto.chartDates ?? Self.yearDates(endingOn: dto.asOf, hasFullYear: hasFullYear)" in init
    assert '$0.period == "1Y" && $0.hasTheme' in init


def test_a_theme_title_keeps_to_one_line():
    """"Hack Human Health" wrapped on the small phone and pushed its column out of line."""
    title = _block_after(_code(TILE), "private var textBand: some View").split("Text(theme.count)")[0]
    assert ".lineLimit(1)" in title and ".minimumScaleFactor(" in title


# ── The screen ─────────────────────────────────────────────────────────────────────────

def test_the_back_button_gets_a_bar_before_the_title_reaches_it():
    """It used to float over the hero's title, then over the insight card's icon."""
    view = _code(VIEW)
    body = _block_after(view, "var body: some View")
    assert 0 < body.find("content\n") < body.find("topBar\n") < body.find("backButton\n")
    bar = _block_after(view, "private var topBar: some View")
    assert "if isPastTitle" in bar
    assert ".background(AppColors.background, ignoresSafeAreaEdges: .top)" in bar
    assert "isPastTitle = past" in view and ".scrollPosition(" not in view
    # Measured, because the title and subtitle wrap; the hero's own title steps aside for the bar's.
    text = _block_after(view, "private func heroText(_ face: ThemeHeroFace) -> some View")
    assert "heroTextHeight = $0" in text and ".opacity(isPastTitle ? 0 : 1)" in text
    assert text.index(".padding(AppSpacing.lg)") < text.index("heroTextHeight = $0")


def test_the_bar_comes_as_the_title_touches_it_and_never_at_rest():
    view = _code(VIEW)
    size = lambda name: re.search(rf"static let {name}: CGFloat = (\d+)", view).group(0)
    source = "\n".join([
        "import Foundation", "enum AppSpacing { static let lg: CGFloat = 16 }", "enum Page {",
        size("heroHeight"), size("topBarHeight"),
        _swift_func(view, "static func titleReachesBar(textHeight: CGFloat, topInset: CGFloat)"), "}",
        "print(Page.titleReachesBar(textHeight: 92, topInset: 59))",   # one line each
        "print(Page.titleReachesBar(textHeight: 126, topInset: 59))",  # a wrapped title
        "print(Page.titleReachesBar(textHeight: 92, topInset: 20))",   # a home-button phone
        "print(Page.titleReachesBar(textHeight: 290, topInset: 59))",  # accessibility text
        "print(Page.titleReachesBar(textHeight: 0, topInset: 59))",    # not measured yet
    ])
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable")
    out = subprocess.run(["xcrun", "swift", "-"], input=source, text=True,
                         capture_output=True, timeout=240)
    assert out.stdout.split() == ["113.0", "79.0", "152.0", "1.0", "205.0"], out.stderr[-1500:]


def test_the_hero_photo_cannot_push_the_title_out():
    # One hero for the live page and its frame-0 stand-in (the tapped card's seed, 2026-12-21).
    hero = _block_after(_code(VIEW), "private func hero(_ face: ThemeHeroFace) -> some View")
    assert "ZStack" not in hero, "a `.fill` photo in a ZStack sizes the hero to itself"
    order = [hero.find(x) for x in (".background(heroBackground(face))", ".clipped()",
                                    ".overlay(alignment: .bottomLeading) { heroText(face) }")]
    assert -1 not in order and order == sorted(order)
    assert ".black.opacity(0.78)" in hero


def test_the_page_refreshes_itself():
    view, vm = _code(VIEW), _code(VM)
    pull = _block_after(view, ".refreshable")
    steps = ["isPulling = true", "await viewModel.refresh()", "isPulling = false"]
    assert [pull.index(x) for x in steps] == sorted(pull.index(x) for x in steps)
    # The system spinner is behind the Dynamic Island on this screen: ours must be drawn.
    assert "if isPulling" in _block_after(view, "var refreshSpinner") and view.count("refreshSpinner") == 2
    active = _block_after(view, "UIApplication.didBecomeActiveNotification)")
    assert "viewModel.loadIfStale()" in active
    assert "guard appState.auth.status == .authenticated else { return }" in active
    stale = _block_after(vm, "func loadIfStale(")
    assert "guard !isLoading, detail != nil || errorMessage != nil else { return }" in stale


def test_an_empty_reload_keeps_the_list_unless_the_plan_changed():
    vm = _code(VM)
    load = _block_after(vm, "func load() async")
    assert 0 < load.find("Self.lostCompanies(fresh, current: current)") < load.find("detail = fresh")
    lost = _block_after(vm, "private static func lostCompanies(")
    assert load.count("showsEarlierNumbers = ") == 3, "a failed reload must say so, a good one clear it"
    assert "if viewModel.showsEarlierNumbers {" in _code(VIEW)
    assert "guard fresh.isEmpty, !current.isEmpty else { return false }" in lost
    assert "return current.isLocked == fresh.isLocked" in lost


def test_a_stock_without_a_name_is_printed_once():
    assert "Text(change.title)" in _code(CHANGES)
    assert 'name == ticker ? ticker : "\\(name) · \\(ticker)"' in _code(DETAIL_MODELS)
