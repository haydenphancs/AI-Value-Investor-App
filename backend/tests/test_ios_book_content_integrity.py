"""The shipped book text: what the reader draws, and what keeps the narration highlight alive.

Found 2026-12-19 in the live library: "[Getty Images]" drawn (and read aloud) as a section
heading, the Swift type name `ETFDetailView` in another, six cores of Howard Marks's book calling
John Bogle "the author", steps naming a persona and a section the app does not show, and a read
time of 43 minutes beside a 24-minute narration.

The text lives in four places that must move together: documents/Books/**/core N.txt, the aligned
backend/data/book_audio/*.readalong.json, and the two Swift files generated from them. If the
section text and the read-along text differ by one letter or digit, `readAlongBySection`
(BookCoreDetailView.swift) never advances past that block and highlighting is dead for the rest of
the core. `test_every_read_along_block_finds_its_section` runs that same walk over all 97 cores.

Pure source scan + the offline generators writing to tmp_path: no network, no audio, no compiler.
"""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import re
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
_REPO = _BACKEND.parent
_IOS = _REPO / "frontend/ios/ios"
_CONTENT = _IOS / "Models/BooksContent.swift"
_READ_ALONG = _IOS / "Models/BookReadAlong.swift"
_LEARN_MODELS = _IOS / "Models/LearnModels.swift"
_RESEARCH_MODELS = _IOS / "Models/ResearchModels.swift"
_ALERTS_TAB = _IOS / "Views/Organisms/AlertsTabContent.swift"
_SOURCES = _REPO / "documents/Books"

_STR = r'"((?:\\.|[^"\\])*)"'
_STATEMENT = re.compile(r"(?m)^        (?=cores\[\d+\] = |books\[\d+\] = cores)")


def _unescape(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def _statements(path: Path):
    """(order, core, swift) for every `cores[N] = ...`. The closing `books[N] = cores` names the order."""
    pending: list[tuple[int, str]] = []
    for part in _STATEMENT.split(path.read_text()):
        if core := re.match(r"cores\[(\d+)\] = ", part):
            pending.append((int(core[1]), part))
        elif book := re.match(r"books\[(\d+)\] = cores", part):
            yield from ((int(book[1]), n, text) for n, text in pending)
            pending = []
    assert not pending, f"{path.name}: cores after the last `books[N] = cores`"


def _load_content() -> dict:
    out = {}
    for order, num, text in _statements(_CONTENT):
        sections, steps = [], []
        for chunk in text.split("CoreChapterSection(")[1:]:
            kind = re.search(r"type: \.(\w+)", chunk)[1]
            if kind == "actionPlan":
                steps += [(_unescape(a), _unescape(b)) for a, b in
                          re.findall(rf"title: {_STR},\s*description: {_STR}", chunk)]
                sections.append((kind, None))
            else:
                sections.append((kind, _unescape(re.search(rf"\.text\({_STR}\)", chunk)[1])))
        out[order, num] = {
            "title": _unescape(re.search(rf"chapterTitle: {_STR}", text)[1]),
            "author": _unescape(re.search(rf"bookAuthor: {_STR}", text)[1]),
            "sections": sections,
            "steps": steps,
        }
    return out


def _load_read_along() -> dict:
    out = {}
    for order, num, text in _statements(_READ_ALONG):
        out[order, num] = [
            (chunk.startswith("isHeading: true"),
             [_unescape(s) for s in re.findall(rf"ReadAlongSentence\(text: {_STR}", chunk)])
            for chunk in text.split("ReadAlongBlock(")[1:]
        ]
    return out


CONTENT = _load_content()
READ_ALONG = _load_read_along()


def _all_text():
    """(core, kind, text) for every string of a core the reader can see."""
    for core, c in CONTENT.items():
        yield core, "title", c["title"]
        for kind, text in c["sections"]:
            if text is not None:
                yield core, kind, text
        for name, description in c["steps"]:
            yield core, "step", name
            yield core, "step", description


def _hits(pattern: str, kinds=None) -> list:
    rx = re.compile(pattern)
    return [(core, kind, text[max(0, m.start() - 40):m.end() + 40])
            for core, kind, text in _all_text() if kinds is None or kind in kinds
            for m in rx.finditer(text)]


def test_the_parser_sees_the_whole_library():
    """Every scan below is worthless if the parser silently reads nothing."""
    assert set(CONTENT) == set(READ_ALONG)
    assert {order for order, _ in CONTENT} == set(range(1, 11))
    assert len(CONTENT) >= 90
    assert all(len(c["sections"]) >= 5 for c in CONTENT.values())
    assert sum(len(c["steps"]) for c in CONTENT.values()) >= 90


# ── the narration highlight ──────────────────────────────────────────────────

def _key(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def _matched(sections, blocks) -> list[tuple[int, int]]:
    """`readAlongBySection` (BookCoreDetailView.swift), as written there."""
    out, b = [], 0
    for i, (_, text) in enumerate(sections):
        if b >= len(blocks) or text is None:
            continue
        if _key(text) == _key(" ".join(blocks[b][1])):
            out.append((i, b))
            b += 1
    return out


def test_every_read_along_block_finds_its_section():
    broken = {core: f"{len(_matched(CONTENT[core]['sections'], blocks))} of {len(blocks)}"
              for core, blocks in READ_ALONG.items()
              if len(_matched(CONTENT[core]["sections"], blocks)) != len(blocks)}
    assert not broken, f"highlighting stops part-way through these cores: {broken}"


def test_a_matched_block_is_styled_like_its_section():
    """The matched read-along block decides the style on screen, not the section."""
    wrong = [(core, CONTENT[core]["sections"][i][1]) for core, blocks in READ_ALONG.items()
             for i, b in _matched(CONTENT[core]["sections"], blocks)
             if blocks[b][0] != (CONTENT[core]["sections"][i][0] == "heading")]
    assert not wrong, wrong


def test_one_changed_letter_kills_the_rest_of_the_core():
    """Why the two files must be edited together: the walk stops, it does not skip."""
    blocks = READ_ALONG[10, 7]
    sections = list(CONTENT[10, 7]["sections"])
    at = _matched(sections, blocks)[2][0]
    sections[at] = (sections[at][0], sections[at][1] + " x")
    assert len(_matched(sections, blocks)) == 2


# ── what the reader sees ─────────────────────────────────────────────────────

def test_no_paragraph_is_shared_by_two_cores():
    seen: dict[str, set] = {}
    for core, c in CONTENT.items():
        for kind, text in c["sections"]:
            if kind == "paragraph" and len(text) > 80:
                seen.setdefault(_key(text), set()).add(core)
    shared = {tuple(sorted(cores)) for cores in seen.values() if len(cores) > 1}
    assert not shared, f"cores sharing a paragraph: {shared}"


def test_the_named_author_is_the_books_author():
    named = [(core, m[1]) for core, kind, text in _all_text()
             for m in re.finditer(r"[Tt]he author, ((?:[A-Z][\w.]* ?)+)", text)]
    assert len(named) >= 4, "the scan stopped matching"
    wrong = [(core, name, CONTENT[core]["author"]) for core, name in named
             if name.split()[-1] != CONTENT[core]["author"].split()[-1]]
    assert not wrong, wrong


def test_no_heading_is_a_placeholder_or_a_sentence():
    assert not _hits(r"^\[[^\]]*\]$")
    assert not _hits(r"[.!?][\"”’']*$", kinds={"heading"})


@pytest.mark.parametrize("what, pattern", [
    ("a doubled word", r"\b(\w+)\s+\1\b"),
    ("a space before punctuation", r"\s[,;:!?]|\s\.(?![.\d])"),
    ("two spaces", r"\S {2,}\S"),
    ("a comma running into a full stop", r",\.|,,"),
    ("a stray asterisk", r"\*"),
    ("a Swift view name", r"\b[A-Z]\w*View\b"),
])
def test_no_garbled_text(what, pattern):
    assert not _hits(pattern), what


def test_no_sentence_runs_into_the_next():
    """`sleep.Adjust`."""
    assert not _hits(r"[a-z][.!?][A-Z]")


def test_steps_name_what_the_app_shows():
    assert not _hits(r"Persona\b"), "the app names agents by method, never by investor"
    assert not _hits(r"Alerts & Upcoming Events")
    agents = re.findall(r"using the ([A-Z][\w ]+?) agent", " ".join(t for _, k, t in _all_text() if k == "step"))
    shown = set(re.findall(r'name: "The ([^"]+)"', _RESEARCH_MODELS.read_text()))
    assert agents and set(agents) <= shown, (agents, shown)


@pytest.mark.parametrize("label", [
    r"[Cc]hat [Tt]ab\b", r"Caydex AI\b", r"Caydex agent", r"Diversification Score", r"[Ss]creening tool",
    r"Whale Tracking", r"Contrarian Agent", r"Hedge Fund activity", r"(?:Pros and Cons|\"?[Cc]ons\"?) list",
    r"Fair Value\W* Corridor",
])
def test_no_step_names_a_screen_the_app_does_not_have(label):
    """2026-12-19: 17 steps sent the reader to a tab, list or tool that is not in the app."""
    assert not _hits(label)


def test_nothing_is_left_loose_under_the_action_plan():
    """A step broken over two lines is no step: the app draws it as a stray heading and paragraph, and
    the narration, which stops at that heading, never says it."""
    loose = []
    for core, c in CONTENT.items():
        kinds = [(k, t) for k, t in c["sections"] if k != "actionPlan"]
        at = next((i for i, (k, t) in enumerate(kinds) if k == "heading" and re.search(r"action\s+plan", t, re.I)), None)
        if at is not None:
            loose += [(core, t[:60]) for _, t in kinds[at + 1:]]
            assert c["steps"], core
    assert not loose, loose


@pytest.mark.parametrize("claim", [
    r"(?<!re)sell (?:it|them|the stock) immediately", r"[Hh]it \"?Market Buy", r"[Bb]uy the panic",
    r"[Yy]ou (?:will |can )?guarantee you will outperform", r"can't lose\.", r"won't lose money\.",
    r"confetti (?:explode|when you (?:buy|execute))",
])
def test_no_flat_order_to_trade_and_no_promise(claim):
    assert not _hits(claim)


def test_the_alerts_section_a_step_points_at_exists():
    steps = [t for _, k, t in _all_text() if k == "step" and "tap Alerts" in t]
    assert len(steps) == 1
    section = re.search(r'tap Alerts, and review the "([^"]+)" section', steps[0])[1]
    code = re.sub(r"//[^\n]*", "", _ALERTS_TAB.read_text())
    assert f'title: "{section}"' in code


# ── the read time ────────────────────────────────────────────────────────────

def test_the_read_time_comes_from_the_generated_table():
    src = re.sub(r"//[^\n]*", "", _LEARN_MODELS.read_text())
    book = src[src.index("struct LibraryBook: Identifiable {"):]
    body = re.search(r"var formattedReadTime: String \{(.*?)\n    \}", book, re.S)[1]
    assert "Self.readMinutesByOrder[curriculumOrder]" in body
    table = re.search(r"readMinutesByOrder: \[Int: Int\] = \[(.*?)\n    \]", _CONTENT.read_text(), re.S)[1]
    minutes = {int(a): int(b) for a, b in re.findall(r"(?m)^\s*(\d+): (\d+),", table)}
    assert set(minutes) == {order for order, _ in CONTENT}
    for order, shown in minutes.items():
        words = sum(len(t.split()) for (o, _), _, t in _all_text() if o == order)
        # Not exact: the generator also counts each "Core N:" line and the step headings.
        assert abs(shown - words / 150) <= 1, (order, shown, words)


# Each book's newest narration revision and the `lastUpdated` that went with it. A new recording
# (`render_book_cores.py --assemble --revision N`) fails the test below until that book's date moves
# with it; then update its pair here.
_REVISION_DATE = {order: (3, (2026, 12, 20)) for order in range(1, 11)}


def test_the_updated_date_moves_with_each_new_recording():
    """Books 6-10 read "Updated 2025" over their December 2026 rewrite and -r3 recordings
    (2026-12-21). The date is typed by hand and the label shows the year alone, so a re-recording in
    a later year would keep the old year unless something asks for the move: this does."""
    src = re.sub(r"//[^\n]*", "", _LEARN_MODELS.read_text())
    dated = {int(o): (int(y), int(m), int(d)) for o, y, m, d in re.findall(
        r"curriculumOrder: (\d+),.*?lastUpdated: Calendar\.current\.date\(from: DateComponents\("
        r"year: (\d+), month: (\d+), day: (\d+)\)\)!", src, flags=re.S)}
    assert sorted(dated) == sorted({order for order, _ in CONTENT}) == list(range(1, 11)), dated
    for order, (revision, date) in _REVISION_DATE.items():
        manifest = json.loads(next((_BACKEND / "data/book_audio").glob(f"{order}_*.manifest.json")).read_text())
        assert manifest["revision"] == revision, (
            f"book {order} is now at revision {manifest['revision']}: move its `lastUpdated` in "
            f"Models/LearnModels.swift to the day of that recording, then pin ({manifest['revision']}, date) here")
        assert dated[order] == date, f"book {order}'s `lastUpdated` moved without its pin here: {dated[order]}"


def test_an_authors_title_is_current():
    """Greg Abel became Berkshire's CEO on 2026-01-01; Warren Buffett stays Chairman. The page said
    "Chairman & CEO" in December 2026."""
    src = re.sub(r"//[^\n]*", "", _LEARN_MODELS.read_text())
    titles = dict(re.findall(r'BookAuthor\(\s*name: "([^"]+)",\s*title: "([^"]+)"', src))
    assert len(titles) == 10, titles
    assert titles["Warren Buffett"] == "Chairman, Berkshire Hathaway"
    assert not [t for t in titles.values() if re.search(r"\bCEO\b", t)], titles


# ── the generator ────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def generators():
    sys.path.insert(0, str(_BACKEND / "scripts"))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            yield (importlib.import_module("gen_books_swift"),
                   importlib.import_module("gen_book_read_along"))
    finally:
        sys.path.pop(0)


def test_the_shipped_swift_is_what_the_sources_generate(generators, monkeypatch, tmp_path):
    """A hand edit to the Swift alone is undone, and can break the match, at the next regeneration."""
    if not _SOURCES.is_dir():
        pytest.skip("documents/Books is not in this checkout")
    books, read_along = generators
    monkeypatch.setattr(books, "BD", _SOURCES)
    monkeypatch.setattr(books, "OUT", tmp_path / "BooksContent.swift")
    monkeypatch.setattr(read_along, "OUT", tmp_path / "BookReadAlong.swift")
    books.main()
    read_along.main()
    for shipped in (_CONTENT, _READ_ALONG):
        assert (tmp_path / shipped.name).read_text() == shipped.read_text(), (
            f"{shipped.name} differs from its sources: edit documents/Books and "
            f"data/book_audio/*.readalong.json, then regenerate"
        )


@pytest.mark.parametrize("line, heading", [
    ("The Cigar Butt Strategy", True),
    ('The "Fee" Audit', True),
    ('The "Net-Net"', True),                    # a title may end in a quoted word
    ("Final Words:", True),
    ('It is called the "Net-Net."', False),
    ("It is called the “Net-Net.”", False),
    ("He said 'stop.'\"", False),               # nested closing quotes
    ('Why "now?"', False),
    ("Plain sentence.", False),
    ('"”’', False),                             # nothing but quotes
    ("", False),
])
def test_is_short_heading(generators, line, heading):
    assert generators[0].is_short_heading(line) is heading


def test_parse_core_drops_placeholder_lines_only(generators, tmp_path):
    source = tmp_path / "core 1.txt"
    source.write_text(
        "[image]\nCore 1: A Title\nFirst Heading\n[Getty Images]\n  [image]  \n[]\n"
        "Ask Cay about [Stock] and [Reason X] today.\n[Ticker] is a [Company] you know.\n"
    )
    title, sections, action, _, words, _ = generators[0].parse_core(source)
    assert title == "A Title"
    assert sections == [
        ("heading", "First Heading"),
        ("paragraph", "Ask Cay about [Stock] and [Reason X] today."),
        ("paragraph", "[Ticker] is a [Company] you know."),
    ]
    assert action == []
    assert words == 4 + 2 + 8 + 6
