"""The app's own App Store rating request (2026-12-18).

There is no XCTest target, so the decision is EXECUTED here: `ReviewPromptPolicy.swift` is
Foundation-only and is piped into `xcrun swift -` with a harness. The wiring around it is pinned by
source scans, comments stripped and each scan bounded to one declaration.

What must hold:
* only Apple's prompt, never a question of ours first and never a reward;
* only a known App Store install, so a TestFlight build cannot use up a version's one ask;
* only after the person closes a finished lesson or a read report themselves.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_POLICY = _IOS / "Core/Utilities/ReviewPromptPolicy.swift"
_SOURCE_POLICY = _IOS / "Core/Utilities/InstallSourcePolicy.swift"
_STORE = _IOS / "Core/Services/ReviewPromptStore.swift"
_MODIFIER = _IOS / "Views/Modifiers/ReviewPromptModifier.swift"
_JOURNEY = _IOS / "Views/Screens/InvestorJourneyView.swift"
_REPORT = _IOS / "Views/Screens/TickerReportView.swift"
_CONTENT = _IOS / "ContentView.swift"
_APP_STATE = _IOS / "Core/State/AppState.swift"


def _code(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in text.splitlines())


def _block(path: Path, header: str, pair: str = "{}") -> str:
    """The balanced `{...}` (or `(...)`) that follows `header`, whitespace collapsed."""
    src = _code(path.read_text())
    assert src.count(header) == 1, f"{path.name}: {header!r} found {src.count(header)} times"
    start = src.index(pair[0], src.index(header) + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += (src[i] == pair[0]) - (src[i] == pair[1])
        if depth == 0:
            return " ".join(src[start:i + 1].split())
    pytest.fail(f"{path.name}: unbalanced after {header!r}")


# ── A. the decision, executed ─────────────────────────────────────────

_HARNESS = r"""
var failures = 0
var cases = 0
func check<T: Equatable>(_ name: String, _ got: T, _ want: T) {
    cases += 1
    if got != want {
        failures += 1
        print("FAIL|\(name)|got=\(String(describing: got))|want=\(String(describing: want))")
    }
}
typealias P = ReviewPromptPolicy
typealias H = ReviewPromptHistory
let now = Date(timeIntervalSince1970: 1_800_000_000)
let day: TimeInterval = 86_400
func ask(_ h: H, version: String = "1.06", source: InstallSource? = .appStore) -> Bool {
    P.shouldAsk(h, now: now, appVersion: version, source: source)
}
let ready = H(moments: 3, days: ["2026-12-01", "2026-12-02"])

// Earned, on an App Store install, never asked before.
check("ready", ask(ready), true)
// Any other install, unknown included, must not spend the ask.
check("prerelease", ask(ready, source: .preRelease), false)
check("development", ask(ready, source: .development), false)
check("unknown", ask(ready, source: nil), false)
// Not earned yet.
check("fresh_install", ask(H()), false)
check("two_moments", ask(H(moments: 2, days: ["a", "b"])), false)
check("one_day", ask(H(moments: 3, days: ["a"])), false)
// Already asked.
func asked(_ gap: TimeInterval, on version: String) -> H {
    H(moments: 3, days: ["a", "b"], lastAskedAt: now.addingTimeInterval(-gap), lastAskedVersion: version)
}
check("same_version_long_ago", ask(asked(400 * day, on: "1.06")), false)
check("new_version_too_soon", ask(asked(119 * day, on: "1.05")), false)
check("new_version_at_the_gap", ask(asked(120 * day, on: "1.05")), true)
check("clock_set_back", ask(asked(-10 * day, on: "1.05")), false)

// Recording: counts up, one entry per day, capped, and a bad stored count cannot go negative.
var h = H()
for d in ["d1", "d1", "d1"] { h = P.recording(h, day: d) }
check("same_day", h, H(moments: 3, days: ["d1"]))
check("same_day_is_not_enough", ask(h), false)
h = P.recording(h, day: "d2")
check("second_day", h, H(moments: 3, days: ["d1", "d2"]))
check("second_day_is_enough", ask(h), true)
check("capped", P.recording(h, day: "d3"), h)
check("negative_count", P.recording(H(moments: -5), day: "d1").moments, 1)

// After an ask the moments are earned again; the date and version stay.
let after = P.asked(now: now, appVersion: "1.06")
check("asked_resets", after, H(moments: 0, days: [], lastAskedAt: now, lastAskedVersion: "1.06"))
check("asked_blocks", ask(after, version: "1.07"), false)

// Sign-out: the next person starts from zero, and the phone's last ask still counts.
check("signed_out", P.endingSession(asked(5 * day, on: "1.05")),
      H(moments: 0, days: [], lastAskedAt: now.addingTimeInterval(-5 * day), lastAskedVersion: "1.05"))

// A report has to be read.
check("read", P.wasRead(openedAt: now.addingTimeInterval(-30), closedAt: now), true)
check("glanced", P.wasRead(openedAt: now.addingTimeInterval(-29), closedAt: now), false)
check("never_loaded", P.wasRead(openedAt: nil, closedAt: now), false)
check("read_clock_back", P.wasRead(openedAt: now.addingTimeInterval(60), closedAt: now), false)

// What is saved comes back the same.
check("round_trip", try! JSONDecoder().decode(H.self, from: JSONEncoder().encode(after)), after)
print("DONE|\(failures)|\(cases)")
"""
_EXPECTED_CASES = 25


def test_every_policy_case():
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable: Swift cannot be executed on this host")
    src = "\n".join([_SOURCE_POLICY.read_text(), _POLICY.read_text(), _HARNESS])
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=src, text=True,
                              capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as exc:
        pytest.skip(f"could not run swift: {exc}")
    m = re.search(r"DONE\|(\d+)\|(\d+)", proc.stdout)
    assert m, f"stdout:\n{proc.stdout[-2000:]}\nstderr:\n{proc.stderr[-4000:]}"
    assert m.group(1) == "0", proc.stdout
    assert int(m.group(2)) == _EXPECTED_CASES == _HARNESS.count("\ncheck(")


def test_the_policy_stays_executable():
    imports = re.findall(r"^import (\w+)", _code(_POLICY.read_text()), flags=re.M)
    assert imports == ["Foundation"]


# ── B. the wiring ─────────────────────────────────────────────────────


def test_only_two_places_can_ask_ios():
    callers = sorted(p.name for p in _IOS.rglob("*.swift")
                     if re.search(r"\brequestReview\(\)", _code(p.read_text())))
    assert callers == ["AppSettingsView.swift", "ReviewPromptModifier.swift"]


def test_the_prompt_waits_checks_and_claims_before_it_asks():
    body = _block(_MODIFIER, "content.task(id: Moment(trigger: trigger, onActiveTab: isActiveTab))")
    steps = ["guard trigger != handled else { return }", "handled = trigger", "Task.sleep(",
             "!Task.isCancelled", "Self.nothingInFront", "ReviewPromptStore.shared.claimAsk()",
             "else { return }", "requestReview()"]
    at = -1
    for step in steps:
        at = body.find(step, at + 1)
        assert at != -1, f"{step!r} is missing or out of order in {body}"
    front = _block(_MODIFIER, "private static var nothingInFront: Bool")
    assert "!AudioManager.shared.showFullScreenPlayer" in front  # a layer, not a presentation
    assert "applicationState == .active" in front and "presentedViewController == nil" in front


def test_a_yes_is_recorded_before_it_is_returned():
    claim = _block(_STORE, "func claimAsk(now: Date = Date()) -> Bool")
    assert "source: InstallSourceStore.current" in claim
    assert claim.index("ReviewPromptPolicy.asked(") < claim.index("save()") < claim.index("return true")


def test_a_moment_is_taken_once_and_goes_stale():
    take = _block(_STORE, "func takeFreshMoment(now: Date = Date()) -> Bool")
    assert "defer { freshSince = nil }" in take and "<= Self.freshness" in take


def test_only_closing_a_finished_lesson_counts():
    card = _block(_JOURNEY, "LessonTopicCardView", "()")
    close = card[card.index("onDismiss:"):card.index("onCTATapped:")]
    assert "if lessonFinished { ReviewPromptStore.shared.noteMoment() }" in close
    # Ask Cay AI and the call to action also close the lesson, on the way to a chat.
    # Going on to the next lesson counts too; the prompt itself waits until they stop.
    next_lesson = card[card.index("onNextLesson:"):]
    assert "if lessonFinished { ReviewPromptStore.shared.noteMoment() }" in next_lesson
    assert card.count("noteMoment") == 2
    done = card[card.index("onLessonCompleted:"):card.index("onAskAI:")]
    assert "lessonFinished = true" in done
    src = " ".join(_code(_JOURNEY.read_text()).split())
    closed = src[src.index("viewModel.lessonStoryDidClose()"):src.index("takeFreshMoment()")]
    assert "lessonFinished = false if let title = nextLessonTitle {" in closed and "return" in closed
    assert src.count(".reviewPrompt(after: reviewTrigger)") == 1


def test_only_backing_out_of_a_read_report_counts():
    src = " ".join(_code(_REPORT.read_text()).split())
    assert src.count("noteMoment") == 1
    # Two ways out, one function: the arrow, and the swipe from the left edge (2026-12-28).
    assert src.count("leaveReport") == 3
    assert "onBack: leaveReport," in src
    assert ".backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { leaveReport() }" in src
    back = _block(_REPORT, "private func leaveReport()")
    assert "if ReviewPromptPolicy.wasRead(openedAt: reportShownAt, closedAt: Date())" in back
    assert back.index("noteMoment") < back.index("dismiss()")
    # A phone left locked on a report has not been reading it.
    assert "if previous == .background, reportShownAt != nil { reportShownAt = Date() }" in src
    content = " ".join(_code(_CONTENT.read_text()).split())
    assert (".fullScreenCover(item: $selectedReport, onDismiss: { "
            "if ReviewPromptStore.shared.takeFreshMoment() { reviewTrigger += 1 } })") in content
    assert content.count(".reviewPrompt(after: reviewTrigger)") == 1


def test_sign_out_forgets_the_moments():
    assert ("ReviewPromptStore.shared.clearForEndedSession()"
            in _block(_APP_STATE, "private func discardDataForEndedSession()"))


def test_nothing_of_ours_is_shown_around_the_prompt():
    """Apple allows its own prompt only, and a reward for a rating is a removal offence."""
    for path in (_POLICY, _STORE, _MODIFIER):
        shown = " ".join(re.findall(r'"([^"]*)"', _code(path.read_text()))).lower()
        for word in ("enjoy", "love", "stars", "credit", "reward", "free"):
            assert word not in shown, f"{path.name}: {word}"
    modifier = _code(_MODIFIER.read_text()).split("#Preview")[0]
    for ui in (".alert", ".sheet", "Button(", "confirmationDialog"):
        assert ui not in modifier
