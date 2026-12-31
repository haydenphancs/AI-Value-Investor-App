"""What Wiser's search finds (whole-app check 2026-12-27, point W3), run for real.

`LearnSearchIndex.swift` holds the rule and `LearnSearchContent.swift` decides what goes in. Both need
Foundation only, so the two shipped files are run under `xcrun swift -` with the program below: over a
few made-up pages, and over every lesson, article, book and core that ships in the app. The app's
stores are stood in for by small ones that hand out that same content. Then once more for each mistake
next to the rule, which the program must notice.

That compiles Swift, so those tests are GATED behind CAYDEX_SWIFT_HARNESS=1 (main session only,
CLAUDE.md Machine safety). The ones above the gate check that the content is read and that each mistake
can still be planted. An ordinary run holds the text of the rule, and the stand-ins against the app, in
`test_ios_app_check_2026_12_28_wiser.py`: whoever changes the rule there runs this file too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_INDEX = _IOS / "Services/LearnSearchIndex.swift"
_CONTENT = _IOS / "Services/LearnSearchContent.swift"

_MOATS = ["Economic Moats", "How Amazon Built Its Moat", "Determining the Strength of the Moat"]
_COINS = ["Bitcoin: Digital Gold?", "Tokenomics 101"]
#: Typed → pages that have to be found, the first one on top. Other pages may stand below.
_FINDS = {
    "compound interest": ["Compound Interest"],
    "compound i": ["Compound Interest"],
    # Plurals and longer forms.
    "balance sheets": ["The Balance Sheet"],
    "income statements": ["The Income Statement"],
    "cash flows": ["Cash Flow is King"],
    "whales": ["Whale Watching"],
    "moats": _MOATS,
    "compounding interest": ["Compound Interest"],
    "short selling": ["Inversion Thinking"],
    "quarterly report": ["Cash Flow is King"],
    "cryptocurrency": _COINS,
    "cryptocurrencies": _COINS,
    # Short ones: "caps", "taxes" and "etfs" are plurals too.
    "small caps": ["Bitcoin: Digital Gold?", "Key Statistics"],
    "market caps": ["Key Statistics"],
    "taxes": ["Plugging the Tax Leak"],
    "etfs": ["ETFs 101", "Navigating the ETF Minefield"],
    "ceos": ["Assessing Management & Dividends", "Decoding Management DNA"],
    # Questions.
    "what is compound interest": ["Compound Interest"],
    "what is a moat": _MOATS,
    "What’s a moat?": _MOATS,
    "risk vs reward": ["Risk and Reward are Linked"],
    "how do dividends work": ["Assessing Management & Dividends", "Key Statistics"],
    # 2026-12-31: a question in other words found nothing, though its topic alone did.
    "tell me about etfs": ["ETFs 101", "Navigating the ETF Minefield"],
    "what was the ftx collapse": ["The FTX Collapse"],
    "what happened to ftx": ["The FTX Collapse"],
    "who was benjamin graham": ["The Intelligent Investor"],
    "why is cash flow important": ["Cash Flow is King"],
    "how to read a balance sheet": ["The Balance Sheet"],
    "balance sheet explained": ["The Balance Sheet"],
    "moat meaning": ["Economic Moats"],
    # What a lesson says, and what an article is about.
    "debt": ["Compound Interest", "The Balance Sheet", "Red Flags"],
    "free cash flow": ["Cash Flow is King"],
    "fear of missing out": ["The FOMO Cycle"],
    "patience": ["Compound Interest", "The FOMO Cycle"],
    "fintech": ["The Future of Digital Finance"],
    "leverage": ["Risk vs. Uncertainty", "The FTX Collapse"],
    "fees": ["The Quality Compounder"],
    # The last word of a core's text, which ends "junk at a huge discount.…": whole, so it counts.
    "discount": ["The Magic Formula: Good Companies at Bargain Prices"],
    # One letter beside a sign.
    "p/e": ["Key Statistics"],
    "p/e ratio": ["Key Statistics"],
    "s&p": ["ETFs 101"],
    "s&p 500": ["ETFs 101"],
    # As they are typed without the sign, or without the space.
    "pe ratio": ["Key Statistics"],
    "sp 500": ["ETFs 101"],
    "sp500": ["ETFs 101"],
    "s&p500": ["ETFs 101"],
}
#: No page is about any of these.
_FINDS_NOTHING = ["p&g", "p&l", "at&t", "r&d", "m&a", "m&t", "compound banana", "openai", "shopify", "spotify",
                  "whatsapp", "zzqqx"]
#: Cores whose text breaks off in the middle of a word. What is left of it is no word.
_NEVER_FINDS = {
    "s&p": ["The Opportunity Hunter"],                 # "down the same s…"
    "sec": ["The Gum Shop and the Broccoli Stand"],    # "$200,000 a year. The sec…"
}

_CATEGORIES = {"blueprints": "The Blueprints", "valueTraps": "Value Traps", "battles": "Battles"}
_LITERAL = r'"((?:[^"\\]|\\.)*)"'


def _said(literal: str) -> str:
    """A Swift string as the app shows it. JSON has the same escapes, and refuses any other."""
    return json.loads(f'"{literal}"')


def _bundled(file: str, rows: str) -> list[dict]:
    return json.loads((_IOS / "Resources" / file).read_text(encoding="utf-8"))[rows]


def _card(card: dict) -> dict:
    """As `JourneyContentStore.makeCard` makes it. The marks around a highlighted word are not read out."""
    text, headline = card["text"].replace("**", ""), card.get("headline")
    if card["type"] == "title":
        return {"title": "" if headline is None else headline, "audioText": text}
    if card["type"] == "completion":
        return {"completionTitle": "You're ready." if headline is None else headline, "completionSubtitle": text}
    return {"audioText": text}


def _books() -> list[dict]:
    cores: dict[int, list[dict]] = {}
    lists = (_IOS / "Models/BooksContent.swift").read_text(encoding="utf-8").split("static let listsByOrder")[1]
    for order, number, title, description in re.findall(
            rf"^        (\d+): \[$|BookCoreChapter\(number: (\d+), title: {_LITERAL}, description: {_LITERAL}\)",
            lists, re.M):
        if order:
            cores[int(order)] = here = []
        else:
            here.append({"number": int(number), "title": _said(title), "description": _said(description)})
    library = (_IOS / "Models/LearnModels.swift").read_text(encoding="utf-8")
    books = []
    for book in library.split("static let sampleData: [LibraryBook] = [")[1].split(" LibraryBook(\n")[1:]:
        order = int(re.search(r"curriculumOrder: (\d+)", book)[1])
        first = {name: _said(re.search(rf"\b{name}: {_LITERAL}", book)[1])
                 for name in ("title", "author", "description")}
        headings = [{"title": _said(title)} for title in re.findall(rf"BookKeyHighlight\(title: {_LITERAL}", book)]
        books.append({**first, "curriculumOrder": order, "keyHighlights": headings, "coreChapters": cores[order]})
    return books


def _shipped() -> dict:
    """What the app's stores hand out on a phone that has only the content of the app itself."""
    headings: list[tuple[str, str]] = []   # a line of a page, and the page

    levels: dict[str, list[dict]] = {}
    lessons = _bundled("Journey/journey_lessons.json", "lessons")
    for lesson in lessons:
        cards = [_card(card) for card in lesson["cards"]]
        levels.setdefault(lesson["level"], []).append({
            "title": lesson["title"], "description": lesson["description"], "category": lesson["category"],
            "cards": cards})
        headlines = [card[key] for card in cards for key in ("title", "completionTitle") if card.get(key)]
        headings += [(line, lesson["title"]) for line in (lesson["description"], *headlines)]

    moves, articles = [], []
    for row in _bundled("MoneyMoves/money_moves.json", "articles"):
        card_line = row["subtitle"] if row.get("cardSubtitle") is None else row["cardSubtitle"]
        parts = {name: [{"title": part["title"]} for part in row[name]] for name in ("keyHighlights", "sections")}
        moves.append({"slug": row["slug"], "title": row["title"], "subtitle": card_line,
                      "category": _CATEGORIES[row["category"]], "estimatedMinutes": row["readTimeMinutes"]})
        articles.append({"slug": row["slug"], "subtitle": row["subtitle"], **parts})
        inside = [part["title"] for part in parts["keyHighlights"] + parts["sections"]]
        headings += [(line, row["title"]) for line in (card_line, row["subtitle"], *inside)]

    books = _books()
    for book in books:
        inside = [part["title"] for part in book["keyHighlights"]]
        headings += [(line, book["title"]) for line in (book["author"], book["description"], *inside)]
    pages = [len(lessons), len(articles), len(books), sum(len(book["coreChapters"]) for book in books)]
    # Neither of these would open: a lesson whose cards are not on the phone, a card without its article.
    levels["mastery"].append({"title": "Zzqqx One", "description": "", "category": "standard"})
    moves.append({"slug": "gone", "title": "Zzqqx Two", "subtitle": "", "category": "Battles", "estimatedMinutes": 5})

    def searches(rows) -> list[dict]:
        return [{"typed": typed, "pages": titles} for typed, titles in rows]

    return {
        "levels": [{"level": {"title": name.capitalize()}, "lessons": rows} for name, rows in levels.items()],
        "moves": moves, "articles": articles, "books": books, "pagesPerList": pages,
        "finds": searches(_FINDS.items()), "findsNothing": _FINDS_NOTHING,
        "neverFinds": searches(_NEVER_FINDS.items()),
        "headings": searches((line, [title]) for line, title in headings),
    }


#: What `LearnSearchContent` asks the app for.
_APP = r'''
struct Heading: Decodable {
    let title: String
}
struct LessonTopicCard: Decodable {
    let title: String?
    let audioText: String?
    let completionTitle: String?
    let completionSubtitle: String?
}
enum LessonCategory: String, Decodable {
    case standard, crypto
    var badgeText: String? { self == .crypto ? "Crypto" : nil }
}
struct Lesson: Decodable {
    let title: String
    let description: String
    let category: LessonCategory
    let cards: [LessonTopicCard]?
}
struct LevelProgress: Decodable {
    let level: Heading
    let lessons: [Lesson]
}
enum MoneyMoveCategory: String, Decodable {
    case blueprints = "The Blueprints"
    case valueTraps = "Value Traps"
    case battles = "Battles"
    var iconName: String { "" }
}
struct MoneyMove: Decodable {
    let slug: String
    let title: String
    let subtitle: String
    let category: MoneyMoveCategory
    let estimatedMinutes: Int
}
struct MoneyMoveArticle: Decodable {
    let slug: String
    let subtitle: String
    let keyHighlights: [Heading]
    let sections: [Heading]
}
struct BookCoreChapter: Decodable {
    let number: Int
    let title: String
    let description: String
}
struct LibraryBook: Decodable {
    let curriculumOrder: Int
    let title: String
    let author: String
    let description: String
    let keyHighlights: [Heading]
    let coreChapters: [BookCoreChapter]
    static var sampleData: [LibraryBook] { Shipped.content.books }
}
struct Search: Decodable {
    let typed: String
    let pages: [String]
}
struct Shipped: Decodable {
    let levels: [LevelProgress]
    let moves: [MoneyMove]
    let articles: [MoneyMoveArticle]
    let books: [LibraryBook]
    let pagesPerList: [Int]
    let finds: [Search]
    let findsNothing: [String]
    let neverFinds: [Search]
    let headings: [Search]

    static let content: Shipped = Shipped.read()
    static func read() -> Shipped {
        let data = FileManager.default.contents(atPath: "@SHIPPED@") ?? Data()
        return try! JSONDecoder().decode(Shipped.self, from: data)
    }
}
struct JourneyContentStore {
    static let shared = JourneyContentStore()
    func catalogLevels() -> [LevelProgress] { Shipped.content.levels }
    func cards(forLessonTitled title: String) -> [LessonTopicCard]? {
        for level in catalogLevels() {
            for lesson in level.lessons where lesson.title == title { return lesson.cards }
        }
        return nil
    }
    func estimatedMinutes(forLessonTitled title: String) -> Int? {
        guard let cards = cards(forLessonTitled: title) else { return nil }
        return cards.count
    }
}
struct MoneyMovesContentStore {
    static let shared = MoneyMovesContentStore()
    func cards() -> [MoneyMove] { Shipped.content.moves }
    func article(forSlug slug: String) -> MoneyMoveArticle? {
        Shipped.content.articles.first { $0.slug == slug }
    }
}
enum LearnViewModel {
    static func newestFirst(_ cards: [MoneyMove]) -> [MoneyMove] { cards }
}
'''

_PROGRAM = r'''
var failures = 0
var cases = 0
func check<T: Equatable>(_ name: String, _ got: T, _ want: T) {
    cases += 1
    if got != want {
        failures += 1
        print("FAIL|\(name)|got=\(String(describing: got))|want=\(String(describing: want))")
    }
}
func page(_ target: LearnSearchTarget, _ title: String, _ otherText: String = "") -> LearnSearchEntry {
    LearnSearchEntry(hit: LearnSearchHit(target: target, title: title, detail: "", symbol: ""), otherText: otherText)
}
func lesson(_ title: String, _ otherText: String = "") -> LearnSearchEntry {
    page(.lesson(title: title), title, otherText)
}
func titles(_ index: LearnSearchIndex, _ text: String) -> [String] {
    index.hits(for: text).map { $0.title }
}

let wiser = LearnSearchIndex(entries: [
    page(.lesson(title: "Compound Interest"), "Compound Interest", "How small sums grow over the years."),
    page(.lesson(title: "Economic Moats"), "Economic Moats", "The advantages that protect great businesses."),
    page(.lesson(title: "Mr. Market"), "Mr. Market", "Why prices swing."),
    page(.lesson(title: "Tokenomics 101"), "Tokenomics 101", "Supply, demand and unlocks. Crypto"),
    page(.lesson(title: "The Income Statement"), "The Income Statement", "What a company earns."),
    page(.book(curriculumOrder: 8), "The Essays of Warren Buffett", "Lawrence Cunningham. What a moat is worth"),
    page(.moneyMove(slug: "amazon"), "How Amazon Built Its Moat", "The Blueprints"),
    page(.moneyMove(slug: "buffett"), "Warren Buffett's Early Days", "A boy who sold gum"),
    page(.moneyMove(slug: "mcdonalds"), "McDonald’s: The Real Estate Empire", "Rent, not burgers"),
    page(.moneyMove(slug: "cola"), "Coca-Cola vs. PepsiCo", "The cola wars. Battles"),
    page(.core(curriculumOrder: 8, number: 3), "Determining the Strength of the Moat", "One good company or two")
])

// Titles first, in the order the pages came in. The book only mentions a moat, so it comes last
// although it went in before two of them.
let named = ["Economic Moats", "How Amazon Built Its Moat", "Determining the Strength of the Moat"]
let moats = named + ["The Essays of Warren Buffett"]
check("titles_before_mentions", titles(wiser, "moat"), moats)
check("capitals", titles(wiser, "MOAT"), moats)
check("full_width", titles(wiser, "Ｍｏａｔ"), moats)
check("the_same_word_500_times", titles(wiser, String(repeating: "moat ", count: 500)), moats)

// Every typed word has to be there, or to start a word, in any order.
check("both_words", titles(wiser, "compound interest"), ["Compound Interest"])
check("the_other_way_round", titles(wiser, "interest compound"), ["Compound Interest"])
check("half_typed", titles(wiser, "comp int"), ["Compound Interest"])
check("one_word_too_many", titles(wiser, "compound banana"), [])
check("inside_a_word", titles(wiser, "pound"), [])
check("one_word_in_the_title_one_in_the_text", titles(wiser, "moats businesses"), ["Economic Moats"])

// A question asks for its topic. The small words of it say nothing, and alone they only start a title.
check("a_question", ["what is a moat", "What’s a moat?", "how do moats work"].map { titles(wiser, $0) },
      Array(repeating: moats, count: 3))
check("small_words_alone", titles(wiser, "how"), ["How Amazon Built Its Moat"])
check("the_names_nothing", ["th", "the", "The "].map { titles(wiser, $0) }, [[], [], []])
func lostWhileTyping(_ title: String, from first: Int) -> [Int] {
    (first...title.count).filter { !titles(wiser, String(title.prefix($0))).contains(title) }
}
check("a_title_while_it_is_typed", lostWhileTyping("Determining the Strength of the Moat", from: 3), [])
check("a_title_that_starts_with_the", lostWhileTyping("The Income Statement", from: 5), [])

// Two letters start a word on almost every page. In a text they have to be the word.
check("two_letters", titles(wiser, "mo"), named)

// Too little to go on, or nothing there.
check("nothing_typed", titles(wiser, ""), [])
check("spaces", titles(wiser, " \n\t "), [])
check("one_letter", titles(wiser, "m"), [])
check("one_letter_in_spaces", titles(wiser, "  m  "), [])
check("one_letter_in_a_question", titles(wiser, "what is m"), [])
check("only_signs", ["’&–! 🚀", "&", "/", "a&", "/b"].map { titles(wiser, $0) }, [[], [], [], [], []])
check("unknown", titles(wiser, "zzqqx"), [])
check("a_ticker", titles(wiser, "aapl"), [])
check("no_pages", titles(LearnSearchIndex(), "moat"), [])

// Whatever the keyboard makes of an accent, an apostrophe or a hyphen.
check("accents", titles(wiser, "Écönomic"), ["Economic Moats"])
let buffetts = ["buffett's", "buffett’s", "buffett‘s", "buffettʼs", "buffett`s", "buffett´s", "buffetts"]
check("apostrophes", buffetts.map { titles(wiser, $0) },
      Array(repeating: ["The Essays of Warren Buffett", "Warren Buffett's Early Days"], count: 7))
check("a_curly_title", ["mcdonald's", "mcdonald’s", "mcdonalds"].map { titles(wiser, $0) },
      Array(repeating: ["McDonald’s: The Real Estate Empire"], count: 3))
check("hyphens", ["coca cola", "coca-cola", "Coca–Cola"].map { titles(wiser, $0) },
      Array(repeating: ["Coca-Cola vs. PepsiCo"], count: 3))
check("full_stops", ["mr market", "mr. market"].map { titles(wiser, $0) },
      Array(repeating: ["Mr. Market"], count: 2))
check("digits", titles(wiser, "101"), ["Tokenomics 101"])
check("the_badge", titles(wiser, "crypto"), ["Tokenomics 101"])

// A plural or a longer form finds the plain word. Another word that starts the same does not.
let plain = LearnSearchIndex(entries: [
    lesson("Whale"), lesson("Business"), lesson("Company"), lesson("Start"), lesson("Price"), lesson("Sell"),
    lesson("Trade"), lesson("Quarter"), lesson("Cost"), lesson("Open"), lesson("New")
])
let forms = ["whales", "businesses", "companies", "started", "priced", "selling", "trading", "quarterly"]
check("longer_forms", forms.map { titles(plain, $0) },
      [["Whale"], ["Business"], ["Company"], ["Start"], ["Price"], ["Sell"], ["Trade"], ["Quarter"]])
check("another_word", ["costco", "openai", "news", "startup", "s", "es"].map { titles(plain, $0) },
      [[], [], [], [], [], []])
let brief = LearnSearchIndex(entries: [lesson("ETF"), lesson("Tax"), lesson("Law"), lesson("Not"), lesson("On")])
check("short_plurals", ["etfs", "taxes", "laws"].map { titles(brief, $0) }, [["ETF"], ["Tax"], ["Law"]])
check("no_short_plurals", ["notes", "ons", "lawing"].map { titles(brief, $0) }, [[], [], []])

// One or two letters before another word are a word of their own, and so is the letter behind the
// sign of "p/e". The last word may still be growing.
let letters = LearnSearchIndex(entries: [
    lesson("Price and Earnings", "What a share costs"),
    lesson("P/E Explained"),
    lesson("Stock Picking", "An airline, or a stock at a price that is fair"),
    lesson("The S&P 500 Explained", "Which stock enters it"),
    lesson("Value Investing", "Look at the P/E of each stock"),
    lesson("AI and Beyond", "Which stock wins"),
    lesson("Risk and Reward", "AI can be wrong")
])
check("p_e", ["p/e", "P/E", "p/e?"].map { titles(letters, $0) },
      Array(repeating: ["P/E Explained", "Value Investing"], count: 3))
check("p_e_of_a_stock", titles(letters, "stock p/e"), ["Value Investing"])
check("s_and_p", ["s&p", "s&p 500", "S & P 500"].map { titles(letters, $0) },
      Array(repeating: ["The S&P 500 Explained"], count: 3))
check("without_the_sign", ["pe", "PE", "sp 500", "sp500", "SP500", "S&P500"].map { titles(letters, $0) },
      [["P/E Explained", "Value Investing"], ["P/E Explained", "Value Investing"],
       ["The S&P 500 Explained"], ["The S&P 500 Explained"], ["The S&P 500 Explained"],
       ["The S&P 500 Explained"]])
check("names_that_are_no_words", ["p&g", "at&t", "r&d"].map { titles(letters, $0) }, [[], [], []])
check("two_letters_that_are_a_word", titles(letters, "ai"), ["AI and Beyond", "Risk and Reward"])
check("two_letters_before_a_word", titles(letters, "ai stock"), ["AI and Beyond"])
check("still_typing", ["value i", "value inv", "stock pi", "risk/r"].map { titles(letters, $0) },
      [["Value Investing"], ["Value Investing"], ["Stock Picking"], ["Risk and Reward"]])

// A page is listed once, its first copy; one without a title not at all.
let twice = LearnSearchIndex(entries: [
    page(.lesson(title: "Mr. Market"), "Mr. Market", "first"),
    page(.lesson(title: "Mr. Market"), "Mr. Market", "second"),
    page(.moneyMove(slug: "mr-market"), "Mr. Market"),
    page(.moneyMove(slug: "blank"), " — ", "market"),
    page(.moneyMove(slug: "empty"), "", "market")
])
check("once_per_page", twice.hits(for: "market").map { $0.target },
      [LearnSearchTarget.lesson(title: "Mr. Market"), LearnSearchTarget.moneyMove(slug: "mr-market")])
check("the_first_copy", [twice.hits(for: "first").count, twice.hits(for: "second").count], [1, 0])

check("one_sample_per_list", LearnSearchHit.sampleData.map { $0.target.group }, LearnSearchGroup.allCases)
check("four_headings", Set(LearnSearchGroup.allCases.map { $0.title }).count, 4)

// Everything that ships, as the app puts it in.
let pages: [LearnSearchEntry] = LearnSearchContent.entries()
let content = LearnSearchIndex(entries: pages)
func listed(_ group: LearnSearchGroup) -> Int {
    pages.filter { $0.hit.target.group == group }.count
}
check("only_pages_that_open", LearnSearchGroup.allCases.map { listed($0) }, Shipped.content.pagesPerList)

// A row has the title of the page it opens, and every page has its row.
func opens(_ hit: LearnSearchHit) -> String {
    switch hit.target {
    case .lesson(let title): return "lesson \(title): \(hit.title)"
    case .moneyMove(let slug): return "article \(slug): \(hit.title)"
    case .book(let order): return "book \(order): \(hit.title)"
    case .core(let order, let number): return "core \(number) of \(order): \(hit.title)"
    }
}
var rows: [String] = []
for level in Shipped.content.levels {
    for lesson in level.lessons where lesson.cards != nil { rows.append("lesson \(lesson.title): \(lesson.title)") }
}
let articles: Set<String> = Set(Shipped.content.articles.map { $0.slug })
for move in Shipped.content.moves where articles.contains(move.slug) { rows.append("article \(move.slug): \(move.title)") }
for book in Shipped.content.books { rows.append("book \(book.curriculumOrder): \(book.title)") }
for book in Shipped.content.books {
    for core in book.coreChapters { rows.append("core \(core.number) of \(book.curriculumOrder): \(core.title)") }
}
check("every_row_opens_its_page", pages.map { opens($0.hit) }, rows)

var notFound: [String] = []
for search in Shipped.content.finds {
    let found = titles(content, search.typed)
    if found.first != search.pages.first || !Set(found).isSuperset(of: search.pages) {
        notFound.append("\(search.typed): \(found.prefix(6))")
    }
}
check("what_people_type", notFound, [])
check("nothing_about_it", Shipped.content.findsNothing.filter { !content.hits(for: $0).isEmpty }, [])

var wronglyFound: [String] = []
for search in Shipped.content.neverFinds where !Set(titles(content, search.typed)).isDisjoint(with: search.pages) {
    wronglyFound.append(search.typed)
}
check("the_rest_of_a_cut_word", wronglyFound, [])

// Its own title brings a page up before its list folds, and each heading in it finds it.
var folded: [String] = []
for entry in pages {
    let list = content.hits(for: entry.hit.title).filter { $0.target.group == entry.hit.target.group }
    if !list.prefix(5).contains(entry.hit) { folded.append(entry.hit.title) }
}
check("every_title_finds_itself", folded, [])
var lost: [String] = []
for search in Shipped.content.headings where !Set(titles(content, search.typed)).isSuperset(of: search.pages) {
    lost.append("\(search.pages): \(search.typed)")
}
check("every_heading_finds_its_page", lost, [])

// Two letters, or small words alone, list no more than a quarter of it all.
var short: Set<String> = ["the", "you", "and", "of the", "what is a", "how do i", "why are the"]
for entry in pages {
    for word in LearnSearchIndex.words(in: entry.hit.title + " " + entry.otherText) {
        short.insert(String(word.prefix(2)))
    }
}
check("little_typed_lists_little", short.filter { content.hits(for: $0).count > pages.count / 4 }.sorted(), [])
print("DONE|\(failures)|\(cases)")
'''

#: The mistakes next to the rule, and next to what goes in. The program must notice each.
_BUGS = {
    "mentions-first": ("return named + mentioned", "return mentioned + named"),
    "one-letter-lists-everything": ("static let minimumLetters = 2", "static let minimumLetters = 1"),
    "one-word-is-enough": ("            guard found else { return false }\n        }\n        return true\n",
                           "            if found { return true }\n        }\n        return false\n"),
    "the-middle-of-a-word": ("words.contains { $0.hasPrefix(word) }", "words.contains { $0.contains(word) }"),
    "an-apostrophe-splits": ("let joined = text.filter { !apostrophes.contains($0) }", "let joined = text"),
    "accents-count": ("[.caseInsensitive, .diacriticInsensitive, .widthInsensitive]", "[.caseInsensitive]"),
    "titles-only": ("let allWords = titleWords.union(Self.pageWords(in: entry.otherText))", "let allWords = titleWords"),
    "a-page-twice": ("guard !titleWords.isEmpty, listed.insert(entry.hit.target).inserted else { continue }",
                     "guard !titleWords.isEmpty else { continue }"),
    "a-row-that-says-nothing": ("guard !titleWords.isEmpty, listed", "guard listed"),
    "no-page-is-stored": ("            rows.append(Row(hit: entry.hit, titleWords: titleWords, allWords: allWords))\n",
                          "            _ = allWords\n"),
    # Plurals and longer forms.
    "only-as-it-stands": ("                || withoutEnding(word).contains { words.contains($0) }\n", ""),
    "an-ending-forgotten": ('("ing", "e"), ', ""),
    "any-longer-word": ("withoutEnding(word).contains { words.contains($0) }",
                        "words.contains { $0.count >= 4 && word.hasPrefix($0) }"),
    "news-is-new": ('stem.count == 3 && word != "news"', "stem.count == 3"),
    "notes-is-not": ('(ending.typed == "es" && stem.hasSuffix("x"))', 'ending.typed == "es"'),
    "taxes-is-no-tax": ('(ending.typed == "s" || (ending.typed == "es" && stem.hasSuffix("x")))', 'ending.typed == "s"'),
    "etfs-is-no-etf": ("guard stem.count >= 4 || isShortPlural else", "guard stem.count >= 4 else"),
    # Small words.
    "a-question-finds-nothing": ("let typed = telling.isEmpty ? all : telling", "let typed = all"),
    "tell-me-is-a-topic": ('"reading", "tell", "understand"', '"reading", "understand"'),
    "how-is-in-every-text": ("} else if !telling.isEmpty,\n                      Self.matches(",
                             "} else if Self.matches("),
    "the-lists-every-title": ('let isThe = typed.allSatisfy { "the".hasPrefix($0) }', "let isThe = false"),
    "a-title-lost-half-typed": ('isThe ? row.titleWords.subtracting(["the"]) : row.titleWords',
                                'row.titleWords.subtracting(["the"])'),
    # Letters beside a sign, and few of them.
    "two-letters-fit-every-text": ("let isShort = letters == Self.minimumLetters", "let isShort = false"),
    "lone-letters-fit-everything": ("word.count <= 2 : lastIsWhole", "false : lastIsWhole"),
    "ai-fits-airline": ("word.count <= 2 : lastIsWhole", "word.count <= 1 : lastIsWhole"),
    "a-sign-starts-a-word": (
        r'let endsInPair = text.range(of: #"\b\w{1,2}[&/]\w\W*$"#, options: .regularExpression) != nil',
        "let endsInPair = false"),
    "risk-reward-flickers": (r'#"\b\w{1,2}[&/]\w\W*$"#', r'#"[&/]\w\W*$"#'),
    "pe-is-no-p-e": ("own.union(words(in: joined))", "own"),
    "sp500-is-one-word": ("let all = Self.words(in: apart)", "let all = Self.words(in: text)"),
    # Where a row leads.
    "the-next-book": (".book(curriculumOrder: book.curriculumOrder)", ".book(curriculumOrder: book.curriculumOrder + 1)"),
    "the-next-core": ("number: core.number)", "number: core.number + 1)"),
    "no-such-article": (".moneyMove(slug: move.slug)", ".moneyMove(slug: move.title)"),
    "no-such-lesson": (".lesson(title: lesson.title)", ".lesson(title: lesson.description)"),
    "an-article-by-its-subtitle": ("                title: move.title,\n", "                title: move.subtitle,\n"),
    "a-core-named-like-its-book": ("                    title: core.title,\n", "                    title: book.title,\n"),
    "the-first-core-only": ("for core in book.coreChapters {\n                let hit",
                            "for core in book.coreChapters.prefix(1) {\n                let hit"),
    # What goes in.
    "the-cut-word-counts": ("otherText: withoutCutWord(core.description)", "otherText: core.description"),
    "a-whole-last-word-dropped": (', text.dropLast().last?.isPunctuation == false else', " else"),
    "a-lesson-by-its-line-only": ("card.audioText, card.completionTitle", "card.completionTitle"),
    "an-article-by-its-line-only": ("article.subtitle] + headings", "article.subtitle]"),
    "the-cards-line-left-out": ("[move.subtitle, category,", "[category,"),
    "a-book-without-its-author": (r'"\(book.author) \(book.description)', r'"\(book.description)'),
    "a-badge-in-one-word-only": ('if lesson.category == .crypto { texts.append("cryptocurrency") }', ""),
    "a-lesson-that-will-not-open": (
        "guard let minutes = store.estimatedMinutes(forLessonTitled: lesson.title) else { continue }",
        "let minutes = store.estimatedMinutes(forLessonTitled: lesson.title) ?? 1"),
}


def _program(old: str = "", new: str = "") -> str:
    content = _CONTENT.read_text(encoding="utf-8")
    assert content.count("@MainActor\nenum") == 1
    # Without the mark: a script calls it from outside the main actor.
    source = _INDEX.read_text(encoding="utf-8") + content.replace("@MainActor\nenum", "enum")
    if old:
        assert source.count(old) == 1, f"`{old}` occurs {source.count(old)}x: re-derive this mistake"
        source = source.replace(old, new)
    return source + _APP + _PROGRAM


def test_every_mistake_can_be_planted():
    whole = _program()
    for old, new in _BUGS.values():
        assert _program(old, new) != whole


def test_the_content_is_read_whole():
    """The run is worth what goes into it."""
    shipped = _shipped()
    assert all(now >= then for now, then in zip(shipped["pagesPerList"], (27, 26, 10, 97), strict=True)), (
        shipped["pagesPerList"])
    cores = [core for book in shipped["books"] for core in book["coreChapters"]]
    lessons = [lesson for level in shipped["levels"] for lesson in level["lessons"]]
    titles = {page["title"] for page in lessons + shipped["moves"] + shipped["books"] + cores}
    for typed, wanted in [*_FINDS.items(), *_NEVER_FINDS.items()]:
        assert set(wanted) <= titles, f"{typed}: no such page in the app"

    assert [lesson["title"] for lesson in lessons if not lesson.get("cards")] == ["Zzqqx One"]
    for page in shipped["articles"] + shipped["books"]:
        assert all(page.values()), f"a part of this page was read as empty: {page}"
    last = {core["title"]: core["description"].split()[-1] for core in cores}
    ends = [last[title] for title in (*_NEVER_FINDS["s&p"], *_NEVER_FINDS["sec"], *_FINDS["discount"])]
    assert ends == ["s…", "sec…", "discount.…"], "these texts break off elsewhere now: search for another word"


_SWIFT_ONLY = pytest.mark.skipif(
    os.environ.get("CAYDEX_SWIFT_HARNESS") != "1",
    reason="Swift compile, main session only (CLAUDE.md Machine safety); set CAYDEX_SWIFT_HARNESS=1",
)


def _failures(program: str, folder: Path) -> int:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    shipped = folder / "shipped.json"
    shipped.write_text(json.dumps(_shipped()), encoding="utf-8")
    program = program.replace("@SHIPPED@", str(shipped))
    ran = subprocess.run(["xcrun", "swift", "-"], input=program, text=True, capture_output=True, timeout=240)
    done = re.search(r"^DONE\|(\d+)\|(\d+)$", ran.stdout, re.M)
    assert done, f"did not run:\n{ran.stdout[-2000:]}\n{ran.stderr[-4000:]}"
    assert int(done[2]) == _PROGRAM.count("\ncheck("), "a case did not run"
    print(ran.stdout)
    return int(done[1])


@_SWIFT_ONLY
def test_the_search_finds_what_it_should(tmp_path):
    assert _failures(_program(), tmp_path) == 0


@_SWIFT_ONLY
@pytest.mark.parametrize("bug", _BUGS)
def test_a_mistake_is_noticed(bug, tmp_path):
    assert _failures(_program(*_BUGS[bug]), tmp_path) > 0
