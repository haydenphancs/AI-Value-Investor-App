"""A search says "nothing found" only when a finished search found nothing (2026-12-27).

The search screen drew an empty page for "tsmc" or "coca cola": no rows, no word. The three
add-a-ticker sheets had the word but said it too early and in the wrong case: before the request
had even gone out, while the next letter's search was running, and after a FAILED one.

What is pinned, from the Swift source (no XCTest target), comment-stripped and brace-bound:

1. An answer (or the failure a cancelled request ends in) that the next letter overtook changes
   nothing: not the rows, not the message, not the spinner of the search that replaced it.
2. The search screen names the text a FINISHED search found nothing for, and passes it on.
3. Every sheet: searching from the first letter; failed, then empty, in that order; a failure
   carries its reason.

Every guard has a mutation behind it (in memory only: other sessions read these files).
"""

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_VM = _IOS / "ViewModels/SearchViewModel.swift"
_SECTION = _IOS / "Views/Organisms/SearchResultsSection.swift"
_SCREEN = _IOS / "Views/Screens/SearchView.swift"
_MAGNIFIER = _IOS / "Views/Molecules/TickerSearchSheet.swift"
_TRACKING = _IOS / "Views/Screens/TrackingView.swift"
_UPDATES = _IOS / "Views/Screens/UpdatesView.swift"

_OVERTAKEN = r"(?:guard !Task\.isCancelled else \{ return \}|if Task\.isCancelled \{ return \})"
_SEARCH = "private func performSearchAsync() async"

# file, type, its search function, the text it searches for, its empty line
_SHEETS = {
    "magnifier": (_MAGNIFIER, "struct TickerLiveSearchSheet: View", "private func debounceSearch(",
                  "debounceSearch(searchText)", 'Text("No results found for'),
    "tracking": (_TRACKING, "struct AddAssetSheet: View", "private func debounceSearch(",
                 "debounceSearch(searchText)", 'Text("No results found for'),
    "updates": (_UPDATES, "struct TickerSearchSheet: View", "private func runSearch(",
                "runSearch(searchText)", 'Text("No results found")'),
}


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(?m)(?<![:\"])//.*$", "", src)


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved: update this guard, do not delete it"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _block(src: str, header: str) -> str:
    assert src.count(header) == 1, f"`{header}` occurs {src.count(header)}x: re-derive this scan"
    start = src.index("{", src.index(header) + len(header) - (1 if header.endswith("{") else 0))
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after `{header}`")


def _lines(src: str) -> list[str]:
    return [line.strip() for line in src.splitlines() if line.strip()]


def _do_and_catch(search: str) -> tuple[list[str], list[str]]:
    """The lines after the request, and those of the catch."""
    assert search.count("} catch {") == 1 and search.count("do {") == 1, "re-derive: not one do/catch"
    at = search.index("} catch {")
    catch = _block(search, "} catch {")[1:-1]
    done = search[search.index("do {"):at]
    return _lines(done[done.index("try await"):]), _lines(catch)


# ── 1. The search screen's ViewModel ─────────────────────────────────────────


def test_an_overtaken_search_changes_nothing_on_the_screen():
    search = _block(_code(_VM), _SEARCH)
    answer, failure = _do_and_catch(search)
    assert re.fullmatch(_OVERTAKEN, answer[1]), (
        "the answer to an older text is drawn over the search that replaced it")
    assert re.fullmatch(_OVERTAKEN, failure[0]), (
        "a cancelled request raises an empty warning box and stops the next search's spinner")
    assert "defer" not in search, "a `defer` runs for the overtaken search too"
    tail = _lines(search[search.index("} catch {"):])
    assert tail[-2:] == ["isLoading = false", "}"], "the spinner must end after the do/catch"


def test_only_a_finished_search_says_what_it_answers():
    vm = _code(_VM)
    assert "@Published private(set) var answeredQuery: String?" in vm
    assert re.findall(r"\banswered(?:Query) = (\w+)", vm) == ["nil", "query", "nil"], (
        "answeredQuery is set by the emptied field (nil), a finished answer, and a failure (nil)")
    answer, failure = _do_and_catch(_block(vm, _SEARCH))
    assert answer[2:4] == ["results = stocks.map(Self.resultItem(from:))", "answeredQuery = query"]
    assert "results = []" in failure and "answeredQuery = nil" in failure, (
        "after a failure the rows of another text stay, or 'nothing found' is claimed")
    assert "self.error = appError.isCancellation ? nil : appError.message" in failure
    assert _lines(_block(vm, "var nothingFoundFor: String?")) == [
        "{", "results.isEmpty ? answeredQuery : nil", "}"]


def test_an_emptied_field_drops_the_search_that_is_still_running():
    vm = _code(_VM)
    sink = vm[vm.index("$searchText"): vm.index(".store(in: &cancellables)")]
    assert _lines(_block(sink, "if trimmed.isEmpty"))[1:-1] == [
        "self.searchTask?.cancel()", "self.results = []", "self.answeredQuery = nil",
        "self.error = nil", "self.isLoading = false", "return",
    ], "a late answer, message or spinner of a text the user deleted comes back"


# ── 2. The search screen ─────────────────────────────────────────────────────


def test_the_screen_draws_the_line_it_is_given():
    section = _block(_code(_SECTION), "struct SearchResultsSection: View")
    assert re.search(r"(?m)^\s*let nothingFoundFor: String\?\s*$", section), (
        "no default: a caller that leaves it out gets the empty page back")
    body = _block(section, "var body: some View")
    line = _block(body, "} else if let nothingFoundFor {")
    assert "Nothing found for “\\(nothingFoundFor)”" in line
    assert body.index("if !items.isEmpty {") < body.index("} else if let nothingFoundFor {")
    call = _code(_SCREEN)
    call = call[call.index("SearchResultsSection("):]
    assert "nothingFoundFor: viewModel.nothingFoundFor," in call[:call.index(")")]


# ── 3. The add-a-ticker sheets ───────────────────────────────────────────────


def _sheet(name: str) -> tuple[str, str, str, str]:
    path, header, function, again, empty = _SHEETS[name]
    sheet = _block(_code(path), header)
    return _block(sheet, function), _block(sheet, "var body: some View"), again, empty


def _check_sheet_search(name: str):
    search, _, _, _ = _sheet(name)
    top = search[:search.index("Task.sleep")]
    assert "searchFailure = nil" in top, "an old failure stays over the next search"
    emptied = _lines(top[top.index("else {"):])[1:4]
    assert emptied == ["searchResults = []", "isSearching = false", "return"], (
        "a deleted text leaves the spinner on")
    assert "isSearching = true" in top, "'No results' is drawn before the request went out"
    assert "defer" not in search, "a `defer` runs for the overtaken search too"
    after_sleep = _lines(search[search.index("Task.sleep"):])
    assert re.fullmatch(_OVERTAKEN, after_sleep[1]), "every letter sends its own request"
    answer, failure = _do_and_catch(search)
    checks = [i for i, line in enumerate(answer) if re.fullmatch(_OVERTAKEN, line)]
    drawn = [i for i, line in enumerate(answer) if line.startswith("searchResults = ")]
    assert checks and drawn and checks[0] < drawn[0], "an older text's answer is drawn"
    assert re.fullmatch(_OVERTAKEN, failure[0]), (
        "the failure a cancelled request ends in puts 'No results' under the next letter")
    assert "searchFailure = AppError.from(error).message" in failure, "a failed search says 'No results'"
    assert len(re.findall(r"isSearching = false", search)) == 2, "once for a deleted text, once at the end"
    assert "isSearching = false" in _lines(search[search.index("} catch {"):])[-3:], (
        "the spinner must end after the do/catch")


def _check_sheet_view(name: str):
    _, body, again, empty = _sheet(name)
    failed = "} else if let searchFailure {"
    branch = _block(body, failed)
    assert "message: searchFailure" in branch and f"onRetry: {{ {again} }}" in branch
    assert body.index(failed) < body.index(empty), "a failed search says 'No results'"
    none = body[:body.index(empty)]
    condition = re.findall(r"\} else if ([^\n{]*) \{", none)[-1]
    waiting = "} else if isSearching && searchResults.isEmpty {"
    assert condition == "searchResults.isEmpty && !isSearching" or (
        condition == "searchResults.isEmpty" and waiting in none
        and none.index(waiting) < none.index(failed)
    ), "'No results' is drawn while the search is still running"


@pytest.mark.parametrize("name", _SHEETS)
def test_a_sheet_searches_from_the_first_letter_and_keeps_its_failure(name):
    _check_sheet_search(name)


@pytest.mark.parametrize("name", _SHEETS)
def test_a_sheet_says_failed_before_it_says_nothing(name):
    _check_sheet_view(name)


# ── Mutations ────────────────────────────────────────────────────────────────

_GUARD = "guard !Task.isCancelled else { return }"
_MUTATIONS = [
    ("late-answer", _VM, "            guard !Task.isCancelled else { return }\n            results = stocks",
     "            results = stocks", test_an_overtaken_search_changes_nothing_on_the_screen),
    ("empty-warning-box", _VM, "            guard !Task.isCancelled else { return }\n            Self.log.error",
     "            Self.log.error", test_an_overtaken_search_changes_nothing_on_the_screen),
    ("spinner-by-defer", _VM, "        isLoading = true\n        error = nil\n",
     "        isLoading = true\n        defer { isLoading = false }\n        error = nil\n",
     test_an_overtaken_search_changes_nothing_on_the_screen),
    ("failure-claims-nothing", _VM, "            answeredQuery = nil\n            let appError",
     "            answeredQuery = query\n            let appError",
     test_only_a_finished_search_says_what_it_answers),
    ("failure-keeps-rows", _VM, "            results = []\n            answeredQuery = nil\n",
     "            answeredQuery = nil\n", test_only_a_finished_search_says_what_it_answers),
    ("nothing-while-unknown", _VM, "results.isEmpty ? answeredQuery : nil",
     "results.isEmpty ? searchText : nil", test_only_a_finished_search_says_what_it_answers),
    ("nothing-over-rows", _VM, "results.isEmpty ? answeredQuery : nil", "answeredQuery",
     test_only_a_finished_search_says_what_it_answers),
    ("ended-session-box", _VM, "appError.isCancellation ? nil : appError.message", "appError.message",
     test_only_a_finished_search_says_what_it_answers),
    ("deleted-text-comes-back", _VM, "                    self.searchTask?.cancel()\n                    self.results",
     "                    self.results", test_an_emptied_field_drops_the_search_that_is_still_running),
    ("deleted-text-spins", _VM, "                    self.isLoading = false\n", "",
     test_an_emptied_field_drops_the_search_that_is_still_running),
    ("line-gone", _SECTION, "} else if let nothingFoundFor {", "} else if let nothingFoundFor, false {",
     test_the_screen_draws_the_line_it_is_given),
    ("line-optional", _SECTION, "    let nothingFoundFor: String?\n", "    var nothingFoundFor: String? = nil\n",
     test_the_screen_draws_the_line_it_is_given),
    ("line-not-passed", _SCREEN, "nothingFoundFor: viewModel.nothingFoundFor,", "nothingFoundFor: nil,",
     test_the_screen_draws_the_line_it_is_given),
]
for _name, (_path, _header, _function, _again, _empty) in _SHEETS.items():
    _cancel = "if Task.isCancelled { return }" if _name == "updates" else _GUARD
    _request = ("searchResults = results\n" if _name == "updates" else "searchResults = found\n")
    _search = lambda n=_name: _check_sheet_search(n)  # noqa: E731
    _view = lambda n=_name: _check_sheet_view(n)  # noqa: E731
    _MUTATIONS += [
        (f"{_name}:late-answer", (_path, _header), f"                {_cancel}\n                {_request}",
         f"                {_request}", _search),
        (f"{_name}:cancelled-is-nothing", (_path, _header),
         f"            }} catch {{\n                {_cancel}\n", "            } catch {\n", _search),
        (f"{_name}:nothing-too-early", (_path, _header), "        isSearching = true\n", "", _search),
        (f"{_name}:failure-silent", (_path, _header),
         "                searchFailure = AppError.from(error).message\n", "", _search),
        (f"{_name}:old-failure-stays", (_path, _header), "        searchFailure = nil\n", "", _search),
        (f"{_name}:spins-forever", (_path, _header), "            }\n            isSearching = false\n",
         "            }\n", _search),
        (f"{_name}:failure-not-drawn", (_path, _header), "} else if let searchFailure {",
         "} else if let searchFailure, false {", _view),
        (f"{_name}:no-way-out", (_path, _header), f"onRetry: {{ {_again} }}", "onRetry: nil", _view),
        (f"{_name}:nothing-while-searching", (_path, _header),
         *(("searchResults.isEmpty && !isSearching", "searchResults.isEmpty") if _name == "updates"
           else ("isSearching && searchResults.isEmpty", "false")), _view),
    ]


@pytest.mark.parametrize("where,old,new,check", [m[1:] for m in _MUTATIONS], ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(monkeypatch, where, old, new, check):
    path, header = where if isinstance(where, tuple) else (where, None)
    real = Path.read_text
    source = real(path, encoding="utf-8")
    part = _block(source, header) if header else source
    assert part.count(old) == 1, (
        f"`{old[:60]!r}` occurs {part.count(old)}x in {header or path.name}: re-derive this mutation")
    mutated = source.replace(part, part.replace(old, new), 1)
    monkeypatch.setattr(
        Path, "read_text",
        lambda self, *a, **k: mutated if Path(self) == path else real(self, *a, **k))
    with pytest.raises(AssertionError):
        check()
